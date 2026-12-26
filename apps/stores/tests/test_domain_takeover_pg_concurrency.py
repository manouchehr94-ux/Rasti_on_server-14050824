"""Real PostgreSQL multi-connection concurrency tests for proof-based domain takeover,
TTL reservation release, challenge reissue, and active DomainAssistRequest serialization
(Findings 4 & 5).

Every test uses TransactionTestCase + independent threads + separate PostgreSQL
connections + threading.Barrier(2) so both database transactions genuinely overlap.
"""

from datetime import timedelta
import threading
import unittest
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.test import TransactionTestCase
from django.utils import timezone

from apps.stores.models import DomainOwnershipPeriod
from apps.stores.models import (
    DomainAssistRequest,
    DomainOwnershipChallenge,
    Store,
    StoreDomain,
)
from apps.stores.services import domain_assist_service as assist_service
from apps.stores.services import domain_verification_service as dvs
from apps.stores.services.ownership_lookup import TXT_FOUND, TxtLookup

User = get_user_model()


@unittest.skipUnless(
    connection.vendor == "postgresql",
    "Real multi-connection row-lock concurrency tests require PostgreSQL (run in security_pg CI tier).",
)
class DomainTakeoverPostgresConcurrencyTests(TransactionTestCase):
    def setUp(self):
        super().setUp()
        self.user_a = User.objects.create_user(username="09120008801", password="Password!123")
        self.user_b = User.objects.create_user(username="09120008802", password="Password!123")
        self.user_c = User.objects.create_user(username="09120008803", password="Password!123")
        self.store_a = Store.objects.create(name="PG Store A", slug="pg-dom-a", admin_subdomain="pg-dom-a", status=Store.Status.ACTIVE)
        self.store_b = Store.objects.create(name="PG Store B", slug="pg-dom-b", admin_subdomain="pg-dom-b", status=Store.Status.ACTIVE)
        self.store_c = Store.objects.create(name="PG Store C", slug="pg-dom-c", admin_subdomain="pg-dom-c", status=Store.Status.ACTIVE)
        from apps.stores.models import StoreMembership
        for store, user in ((self.store_b, self.user_b), (self.store_c, self.user_c)):
            StoreMembership.objects.create(store=store, user=user, role="owner", status="active", accepted_at=timezone.now())


    def _run_concurrent(self, fn1, fn2):
        from .ownership_race import race

        outcomes = race([fn1, fn2])
        return ([None if isinstance(x, BaseException) else x for x in outcomes],
                [x if isinstance(x, BaseException) else None for x in outcomes])

    def test_two_stores_concurrent_takeover_has_exactly_one_winner_and_no_deadlock(self):
        squatter = dvs.request_custom_domain(store=self.store_a, hostname="pg-race.example.com", actor=self.user_a)
        t0 = timezone.now()
        c_b = dvs.build_takeover_challenge(store=self.store_b, hostname="pg-race.example.com", actor=self.user_b, now=t0)
        c_c = dvs.build_takeover_challenge(store=self.store_c, hostname="pg-race.example.com", actor=self.user_c, now=t0)

        barrier = threading.Barrier(2)

        def _sync_lookup(host, expected):
            barrier.wait(timeout=15)
            return TxtLookup(TXT_FOUND)

        with patch.object(dvs, "txt_lookup", side_effect=_sync_lookup):
            results, errors = self._run_concurrent(
                lambda: dvs.claim_unverified_domain_with_proof(
                    store=self.store_b, hostname="pg-race.example.com", actor=self.user_b,
                    challenge_id=c_b.challenge_id, token=c_b.token, now=t0 + timedelta(minutes=1),
                ),
                lambda: dvs.claim_unverified_domain_with_proof(
                    store=self.store_c, hostname="pg-race.example.com", actor=self.user_c,
                    challenge_id=c_c.challenge_id, token=c_c.token, now=t0 + timedelta(minutes=1),
                ),
            )

        winners = [r for r in results if r is not None]
        rejections = [e for e in errors if e is not None]
        self.assertEqual(len(winners), 1, f"Expected 1 winner, got results={results}, errors={errors}")
        self.assertEqual(len(rejections), 1)
        self.assertIsInstance(rejections[0], dvs.DomainVerificationError)

        # Exactly 1 active row (verified, non-primary) + 1 preserved released row
        active = list(StoreDomain.objects.filter(hostname="pg-race.example.com", released_at__isnull=True))
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0].pk, winners[0].pk)
        self.assertFalse(active[0].is_primary)
        self.assertFalse(StoreDomain.objects.filter(pk=squatter.pk).exists())
        archived = DomainOwnershipPeriod.objects.get(original_domain_id=squatter.pk, store_id=squatter.store_id)
        self.assertIsNotNone(archived.ended_at)
        self.assertIsNone(archived.current_domain_id)
        # No active challenges remain
        self.assertEqual(
            DomainOwnershipChallenge.objects.filter(
                hostname="pg-race.example.com", consumed_at__isnull=True, invalidated_at__isnull=True,
            ).count(),
            0,
        )

    def test_same_challenge_concurrent_consume_has_exactly_one_winner(self):
        dvs.request_custom_domain(store=self.store_a, hostname="pg-replay.example.com", actor=self.user_a)
        t0 = timezone.now()
        c_b = dvs.build_takeover_challenge(store=self.store_b, hostname="pg-replay.example.com", actor=self.user_b, now=t0)

        barrier = threading.Barrier(2)

        def _sync_lookup(host, expected):
            barrier.wait(timeout=15)
            return TxtLookup(TXT_FOUND)

        with patch.object(dvs, "txt_lookup", side_effect=_sync_lookup):
            results, errors = self._run_concurrent(
                lambda: dvs.claim_unverified_domain_with_proof(
                    store=self.store_b, hostname="pg-replay.example.com", actor=self.user_b,
                    challenge_id=c_b.challenge_id, token=c_b.token, now=t0 + timedelta(minutes=1),
                ),
                lambda: dvs.claim_unverified_domain_with_proof(
                    store=self.store_b, hostname="pg-replay.example.com", actor=self.user_b,
                    challenge_id=c_b.challenge_id, token=c_b.token, now=t0 + timedelta(minutes=1),
                ),
            )

        self.assertEqual(len([r for r in results if r is not None]), 1)
        rejections = [e for e in errors if e is not None]
        self.assertEqual(len(rejections), 1)
        self.assertIsInstance(rejections[0], dvs.DomainVerificationError)
        self.assertEqual(StoreDomain.objects.filter(hostname="pg-replay.example.com", released_at__isnull=True).count(), 1)

    def test_challenge_reissue_races_safely_with_challenge_consumption(self):
        dvs.request_custom_domain(store=self.store_a, hostname="pg-reissue.example.com", actor=self.user_a)
        t0 = timezone.now()
        c_b = dvs.build_takeover_challenge(store=self.store_b, hostname="pg-reissue.example.com", actor=self.user_b, now=t0)

        barrier = threading.Barrier(2)

        def _consume():
            def _sync_lookup(host, expected):
                barrier.wait(timeout=15)
                return TxtLookup(TXT_FOUND)

            with patch.object(dvs, "txt_lookup", side_effect=_sync_lookup):
                return dvs.claim_unverified_domain_with_proof(
                    store=self.store_b, hostname="pg-reissue.example.com", actor=self.user_b,
                    challenge_id=c_b.challenge_id, token=c_b.token, now=t0 + timedelta(minutes=1),
                )

        def _reissue():
            barrier.wait(timeout=15)
            return dvs.build_takeover_challenge(
                store=self.store_b, hostname="pg-reissue.example.com", actor=self.user_b, now=t0 + timedelta(minutes=1),
            )

        results, errors = self._run_concurrent(_consume, _reissue)
        # Exactly one succeeds, the other gets a clean DomainVerificationError (no deadlock/IntegrityError)
        self.assertEqual(len([r for r in results if r is not None]), 1, f"results={results}, errors={errors}")
        rejections = [e for e in errors if e is not None]
        self.assertEqual(len(rejections), 1)
        self.assertIsInstance(rejections[0], dvs.DomainVerificationError)

    def test_ttl_release_races_safely_with_proof_based_takeover(self):
        dom = dvs.request_custom_domain(store=self.store_a, hostname="pg-ttl.example.com", actor=self.user_a)
        t0 = timezone.now()
        StoreDomain.objects.filter(pk=dom.pk).update(created_at=t0 - timedelta(hours=80))
        c_b = dvs.build_takeover_challenge(store=self.store_b, hostname="pg-ttl.example.com", actor=self.user_b, now=t0)

        barrier = threading.Barrier(2)

        def _takeover():
            def _sync_lookup(host, expected):
                barrier.wait(timeout=15)
                return TxtLookup(TXT_FOUND)

            with patch.object(dvs, "txt_lookup", side_effect=_sync_lookup):
                return dvs.claim_unverified_domain_with_proof(
                    store=self.store_b, hostname="pg-ttl.example.com", actor=self.user_b,
                    challenge_id=c_b.challenge_id, token=c_b.token, now=t0 + timedelta(minutes=1),
                )

        def _ttl_release():
            barrier.wait(timeout=15)
            return dvs.release_expired_unverified_reservations(now=t0 + timedelta(minutes=1))

        results, errors = self._run_concurrent(_takeover, _ttl_release)
        # Neither thread may deadlock or raise IntegrityError
        for err in errors:
            if err is not None:
                self.assertIsInstance(err, dvs.DomainVerificationError)
        self.assertFalse(StoreDomain.objects.filter(pk=dom.pk).exists())
        archived = DomainOwnershipPeriod.objects.get(original_domain_id=dom.pk, store_id=dom.store_id)
        self.assertIsNotNone(archived.ended_at)
        self.assertIsNone(archived.current_domain_id)
        # At most 1 active row for pg-ttl.example.com
        self.assertLessEqual(
            StoreDomain.objects.filter(hostname="pg-ttl.example.com", released_at__isnull=True).count(),
            1,
        )

    def test_assist_creation_races_safely_with_proof_based_takeover(self):
        dom = dvs.request_custom_domain(store=self.store_a, hostname="pg-assist.example.com", actor=self.user_a)
        t0 = timezone.now()
        c_b = dvs.build_takeover_challenge(store=self.store_b, hostname="pg-assist.example.com", actor=self.user_b, now=t0)

        barrier = threading.Barrier(2)

        def _takeover():
            def _sync_lookup(host, expected):
                barrier.wait(timeout=15)
                return TxtLookup(TXT_FOUND)

            with patch.object(dvs, "txt_lookup", side_effect=_sync_lookup):
                return dvs.claim_unverified_domain_with_proof(
                    store=self.store_b, hostname="pg-assist.example.com", actor=self.user_b,
                    challenge_id=c_b.challenge_id, token=c_b.token, now=t0 + timedelta(minutes=1),
                )

        def _create_assist():
            barrier.wait(timeout=15)
            return assist_service.request_assist(
                domain=dom,
                actor=self.user_a,
                method=DomainAssistRequest.Method.DELEGATED_ACCESS,
                consent=True,
                note="Need help with DNS",
                now=t0 + timedelta(minutes=1),
            )

        results, errors = self._run_concurrent(_takeover, _create_assist)
        # Mutually exclusive: either assist won (takeover failed closed) OR takeover won (assist rejected on released row)
        takeover_ok = results[0] is not None
        assist_ok = results[1] is not None
        self.assertNotEqual(takeover_ok, assist_ok, f"Both succeeded or both failed! results={results}, errors={errors}")
        if takeover_ok:
            self.assertIsInstance(errors[1], assist_service.AssistError)
            self.assertEqual(DomainAssistRequest.objects.filter(domain=dom, status__in=DomainAssistRequest.ACTIVE_STATUSES).count(), 0)
        else:
            self.assertIsInstance(errors[0], dvs.DomainVerificationError)
            dom.refresh_from_db()
            self.assertIsNone(dom.released_at)
            self.assertEqual(DomainAssistRequest.objects.filter(domain=dom, status__in=DomainAssistRequest.ACTIVE_STATUSES).count(), 1)

    def source(self):
        self.host = "transition.example.com"
        self.dom = dvs.request_custom_domain(store=self.store_a, hostname=self.host, actor=self.user_a)
        self.challenge = dvs.build_takeover_challenge(store=self.store_b, hostname=self.host, actor=self.user_b)
        return self.dom

    def reclaim(self):
        return dvs.claim_unverified_domain_with_proof(
            store=self.store_b, hostname=self.host, actor=self.user_b,
            challenge_id=self.challenge.challenge_id, token=self.challenge.token,
        )

    def test_verify_vs_reclaim(self):
        dom = dvs.begin_dns_verification(domain=self.source(), actor=self.user_a)
        barrier = threading.Barrier(2)

        def lookup(*args):
            self.assertFalse(connection.in_atomic_block)
            barrier.wait(timeout=15)
            return TxtLookup(TXT_FOUND)

        with patch.object(dvs, "txt_lookup", side_effect=lookup):
            results, errors = self._run_concurrent(
                self.reclaim, lambda: dvs.verify_ownership(domain=dom, actor=self.user_a))
        self.assertEqual(sum(r is not None for r in results), 1, errors)
        self.assertIsInstance(next(e for e in errors if e), dvs.DomainVerificationError)
        current = StoreDomain.objects.get(hostname=self.host)
        self.assertEqual(current.verification_status, "proved")
        self.assertEqual(current.store_id, (self.store_b if results[0] else self.store_a).pk)

    def test_cleanup_vs_reclaim(self):
        from apps.stores.models import DomainInfrastructure
        from apps.stores.services import domain_center_service as center

        dom = self.source()
        DomainInfrastructure.objects.create(domain=dom, edge_generation=9, suspended_at=timezone.now(),
            suspension_reason="disconnected", dns_last_summary={"pending_edge_cleanup": {
                "edge_generation": 9, "status": "pending_enqueue"}})
        with patch.object(dvs, "txt_lookup", return_value=TxtLookup(TXT_FOUND)):
            results, errors = self._run_concurrent(self.reclaim, center.process_pending_edge_cleanups)
        self.assertIsInstance(errors[0], dvs.DomainVerificationError)
        self.assertIsNone(errors[1])
        self.assertEqual(results[1]["checked"], 1)
        self.assertEqual(StoreDomain.objects.get(hostname=self.host).pk, dom.pk)

    def owner(self):
        from apps.stores.models import StoreMembership

        StoreMembership.objects.create(store=self.store_a, user=self.user_a, role="owner", status="active", accepted_at=timezone.now())
        return self.source()

    def test_owner_transfer_vs_grant_approval(self):
        from django.contrib.sessions.middleware import SessionMiddleware
        from django.test import RequestFactory
        from apps.portal.services import step_up_service
        from apps.stores.models import DomainActivationGrant
        from apps.stores.services.ownership_transfer_service import initiate_transfer, accept_transfer

        dom = self.owner()
        transfer = initiate_transfer(store=self.store_a, initiated_by=self.user_a, target_phone="09120008805")
        request = RequestFactory().get("/")
        SessionMiddleware(lambda r: None).process_request(request)
        request.session.save()
        request.user = self.user_a
        step_up_service._mark_verified(request, action=dvs.ACTIVATION_STEP_UP_ACTION,
                                       target=dvs.activation_step_up_target(self.store_a, dom))
        _, errors = self._run_concurrent(lambda: accept_transfer(transfer=transfer),
            lambda: dvs.issue_activation_grant(request, store=self.store_a, domain=dom, actor=self.user_a))
        self.assertIsNone(errors[0])
        if errors[1]:
            self.assertIsInstance(errors[1], dvs.DomainVerificationError)
        self.assertFalse(DomainActivationGrant.objects.filter(domain=dom, revoked_at=None).exists())

    def test_activation_vs_reclaim(self):
        from apps.stores.models import DomainActivationGrant

        dom = self.owner()
        grant = DomainActivationGrant.objects.create(store=self.store_a, domain=dom, actor=self.user_a,
            hostname=self.host, reference=dvs.GRANT_REFERENCE_OTP, expires_at=timezone.now()+timedelta(minutes=5))
        with patch.object(dvs, "txt_lookup", return_value=TxtLookup(TXT_FOUND)):
            results, errors = self._run_concurrent(self.reclaim,
                lambda: dvs.activate_custom_domain(store=self.store_a, actor=self.user_a, domain=dom, grant=grant))
        self.assertIsNone(errors[0])
        self.assertIsInstance(errors[1], dvs.DomainVerificationError)
        grant.refresh_from_db()
        self.assertIsNotNone(grant.revoked_at)
        self.assertIsNone(grant.domain_id)
        self.assertEqual(grant.period.original_domain_id, dom.pk)
        with self.assertRaises(dvs.DomainVerificationError):
            dvs.activate_custom_domain(store=self.store_b, actor=self.user_b, domain=results[0], grant=grant)

    def test_opposite_order(self):
        hosts = ["z.example.com", "a.example.com"]

        @transaction.atomic
        def lock(keys):
            return [r.hostname for r in dvs.history.lock_hosts(keys)]

        results, errors = self._run_concurrent(lambda: lock(hosts), lambda: lock(reversed(hosts)))
        self.assertEqual(errors, [None, None])
        self.assertEqual(results, [sorted(hosts)] * 2)

    def test_unseen_registry(self):
        @transaction.atomic
        def lock():
            return dvs.history.lock_host("UNSEEN.example.com.").pk

        results, errors = self._run_concurrent(lock, lock)
        self.assertEqual(errors, [None, None])
        self.assertEqual(results[0], results[1])

    def test_expiry_vs_next_period(self):
        self.source()
        now = timezone.now() + timedelta(days=4)
        results, errors = self._run_concurrent(lambda: dvs.release_expired_unverified_reservations(now=now),
            lambda: dvs.request_custom_domain(store=self.store_b, hostname=self.host, actor=self.user_b, now=now))
        self.assertEqual(errors, [None, None])
        self.assertEqual(results[1].ownership_period.generation, 2)
        self.assertEqual(StoreDomain.objects.get(hostname=self.host).store_id, self.store_b.pk)

    def test_old_remove_completion_vs_next_generation(self):
        from apps.stores.models import DomainInfrastructure, DomainOperation
        from apps.stores.services.domain_provisioning_service import apply_result

        dom = self.source()
        DomainInfrastructure.objects.create(domain=dom, edge_generation=10)
        op = DomainOperation.objects.create(domain=dom, hostname=self.host, generation=10, kind="remove",
                                            status="cancelled", period=dom.ownership_period)
        def late():
            apply_result(op, {"op_id": str(op.operation_id), "status": "succeeded"})

        with patch.object(dvs, "txt_lookup", return_value=TxtLookup(TXT_FOUND)):
            results, errors = self._run_concurrent(self.reclaim, late)
        self.assertEqual(errors, [None, None])
        late()
        op.refresh_from_db()
        self.assertIsNone(op.domain_id)
        self.assertEqual(op.status, "cancelled")
        self.assertEqual(results[0].ownership_period.generation, 2)
        self.assertFalse(DomainInfrastructure.objects.filter(domain=results[0], state="removed").exists())
