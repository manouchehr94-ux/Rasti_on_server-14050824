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
from django.db import close_old_connections, connection, connections
from django.test import TransactionTestCase
from django.utils import timezone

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

    def _run_concurrent(self, fn1, fn2):
        """Execute fn1 and fn2 in two separate threads with independent DB connections."""
        results = [None, None]
        errors = [None, None]

        def _worker(idx, fn):
            close_old_connections()
            try:
                results[idx] = fn()
            except Exception as exc:  # noqa: BLE001
                errors[idx] = exc
            finally:
                connections.close_all()

        t1 = threading.Thread(target=_worker, args=(0, fn1))
        t2 = threading.Thread(target=_worker, args=(1, fn2))
        t1.start()
        t2.start()
        t1.join(timeout=30)
        t2.join(timeout=30)
        self.assertFalse(t1.is_alive(), "Thread 1 deadlocked or timed out")
        self.assertFalse(t2.is_alive(), "Thread 2 deadlocked or timed out")
        return results, errors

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
        squatter.refresh_from_db()
        self.assertIsNotNone(squatter.released_at)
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
        dom.refresh_from_db()
        self.assertIsNotNone(dom.released_at)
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
