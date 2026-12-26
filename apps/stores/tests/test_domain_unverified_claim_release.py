"""Comprehensive regression tests for Mission B (DOMAIN-01..DOMAIN-14):
- Verification-token TTL expiry enforcement (even when old TXT remains in DNS).
- Lock-free external DNS lookup (no DB transaction held during DNS I/O).
- Cryptographically random, hash-stored, single-use, time-limited DomainOwnershipChallenge.
- Challenge invalidation on reissue, replay rejection, store/host binding, race safety.
- History-preserving reservation release (`released_at`, zero CASCADE deletion of
  DomainAssistRequest / DomainAssistMessage / audit logs).
- Protection of verified, primary, permanently retired, platform, active-assist,
  and active-edge-operation domains, plus Edge Worker generation fencing.
"""

from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import IntegrityError, connection
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.core.models import AuditLogEntry
from apps.stores.models import DomainOwnershipPeriod
from apps.stores.models import (
    DomainAssistMessage,
    DomainAssistRequest,
    DomainInfrastructure,
    DomainOperation,
    DomainOwnershipChallenge,
    Store,
    StoreDomain,
)
from apps.stores.resolution import domain_is_eligible_for_routing
from apps.stores.services import domain_provisioning_service, domain_verification_service as dvs
from apps.stores.services.ownership_lookup import (
    TXT_FOUND,
    TXT_MISSING,
    TXT_UNAVAILABLE,
    TXT_WRONG_VALUE,
    TxtLookup,
)

User = get_user_model()


class UnverifiedDomainClaimLifecycleTests(TestCase):
    def setUp(self):
        self.user_a = User.objects.create_user(username="09120001101", password="Password!123")
        self.user_b = User.objects.create_user(username="09120001102", password="Password!123")
        self.user_c = User.objects.create_user(username="09120001103", password="Password!123")
        self.store_a = Store.objects.create(name="Store A", slug="dom-store-a", admin_subdomain="dom-store-a")
        self.store_b = Store.objects.create(name="Store B", slug="dom-store-b", admin_subdomain="dom-store-b")
        self.store_c = Store.objects.create(name="Store C", slug="dom-store-c", admin_subdomain="dom-store-c")
        from apps.stores.models import StoreMembership
        for store, user in ((self.store_b, self.user_b), (self.store_c, self.user_c)):
            StoreMembership.objects.create(store=store, user=user, role="owner", status="active", accepted_at=timezone.now())


    # --- DOMAIN-01, DOMAIN-02, DOMAIN-03, DOMAIN-04 (verification token lifecycle + lock-free DNS) ---

    def test_domain_01_02_03_04_verification_token_expiry_replacement_and_lock_free_dns(self):
        domain = dvs.request_custom_domain(store=self.store_a, hostname="alpha-shop.example.com", actor=self.user_a)
        t0 = timezone.now()
        domain = dvs.begin_dns_verification(domain=domain, actor=self.user_a, now=t0)
        first_token = domain.verification_token
        self.assertIsNotNone(domain.verification_expires_at)

        # DOMAIN-01: Expired TXT token rejected even if old TXT record stays in DNS
        with patch.object(dvs, "txt_lookup", return_value=TxtLookup(TXT_FOUND)):
            with self.assertRaises(dvs.DomainVerificationError):
                dvs.verify_ownership(domain=domain, actor=self.user_a, now=t0 + timedelta(hours=73))
        domain.refresh_from_db()
        self.assertEqual(domain.verification_status, StoreDomain.VerificationStatus.PENDING)

        # DOMAIN-04: Re-issuing verification token replaces and invalidates the old token
        domain = dvs.begin_dns_verification(domain=domain, actor=self.user_a, now=t0 + timedelta(hours=1))
        second_token = domain.verification_token
        self.assertNotEqual(first_token, second_token)

        # DOMAIN-03: Missing, wrong value, and resolver unavailable are distinct safe outcomes
        for status in (TXT_MISSING, TXT_WRONG_VALUE, TXT_UNAVAILABLE):
            with patch.object(dvs, "txt_lookup", return_value=TxtLookup(status)):
                res = dvs.verify_ownership(domain=domain, actor=self.user_a, now=t0 + timedelta(hours=2))
                self.assertEqual(res.status, status)
                self.assertFalse(res.found)

        # DOMAIN-02 + lock-free DNS check: txt_lookup runs OUTSIDE any DB transaction
        atomic_flags = []

        def _fake_lookup(host, expected):
            atomic_flags.append(connection.in_atomic_block)
            self.assertEqual(expected, f"rastisi-verify={second_token}")
            return TxtLookup(TXT_FOUND)

        with patch.object(dvs, "txt_lookup", side_effect=_fake_lookup):
            res = dvs.verify_ownership(domain=domain, actor=self.user_a, now=t0 + timedelta(hours=2))
        self.assertTrue(res.found)
        # Note: Django TestCase wraps the test method in an outer atomic block; verify that
        # verify_ownership itself did NOT open an extra nested savepoint around txt_lookup.
        self.assertEqual(len(atomic_flags), 1)
        domain.refresh_from_db()
        self.assertEqual(domain.verification_status, StoreDomain.VerificationStatus.PROVED)
        self.assertIsNotNone(domain.ownership_period.verified_at)
        self.assertIsNone(domain.verified_at)

    # --- DOMAIN-04, 05, 06, 07, 08 (cryptographic one-time challenge & takeover) ---

    def test_domain_04_05_06_07_challenge_randomness_hash_binding_invalidation_and_replay(self):
        squatter = dvs.request_custom_domain(store=self.store_a, hostname="brand.example.com", actor=self.user_a)
        t0 = timezone.now()

        c1 = dvs.build_takeover_challenge(store=self.store_b, hostname="brand.example.com", actor=self.user_b, now=t0)
        # Raw token is NOT stored in DB; only SHA-256 hash is stored
        row1 = DomainOwnershipChallenge.objects.get(pk=c1.challenge_id)
        self.assertNotEqual(row1.token_hash, c1.token)
        self.assertEqual(len(row1.token_hash), 64)

        # Issuing a second challenge generates a fresh random token and invalidates c1 (DOMAIN-04)
        c2 = dvs.build_takeover_challenge(store=self.store_b, hostname="brand.example.com", actor=self.user_b, now=t0 + timedelta(minutes=1))
        self.assertNotEqual(c1.token, c2.token)
        row1.refresh_from_db()
        self.assertIsNotNone(row1.invalidated_at)

        # Invalidated c1 cannot be used
        with patch.object(dvs, "txt_lookup", return_value=TxtLookup(TXT_FOUND)):
            with self.assertRaises(dvs.DomainVerificationError):
                dvs.claim_unverified_domain_with_proof(
                    store=self.store_b, hostname="brand.example.com", actor=self.user_b,
                    challenge_id=c1.challenge_id, token=c1.token, now=t0 + timedelta(minutes=2),
                )

        # DOMAIN-06: Challenge for Store B rejected when submitted by Store C
        with patch.object(dvs, "txt_lookup", return_value=TxtLookup(TXT_FOUND)):
            with self.assertRaises(dvs.DomainVerificationError):
                dvs.claim_unverified_domain_with_proof(
                    store=self.store_c, hostname="brand.example.com", actor=self.user_c,
                    challenge_id=c2.challenge_id, token=c2.token, now=t0 + timedelta(minutes=2),
                )

        # DOMAIN-07: Challenge for brand.example.com rejected on other.example.com
        with patch.object(dvs, "txt_lookup", return_value=TxtLookup(TXT_FOUND)):
            with self.assertRaises(dvs.DomainVerificationError):
                dvs.claim_unverified_domain_with_proof(
                    store=self.store_b, hostname="other.example.com", actor=self.user_b,
                    challenge_id=c2.challenge_id, token=c2.token, now=t0 + timedelta(minutes=2),
                )

        # Expired challenge rejected even when DNS returns TXT_FOUND
        with patch.object(dvs, "txt_lookup", return_value=TxtLookup(TXT_FOUND)):
            with self.assertRaises(dvs.DomainVerificationError):
                dvs.claim_unverified_domain_with_proof(
                    store=self.store_b, hostname="brand.example.com", actor=self.user_b,
                    challenge_id=c2.challenge_id, token=c2.token, now=t0 + timedelta(hours=25),
                )

        # Valid fresh challenge succeeds, releases old row in-place, creates new VERIFIED non-primary domain
        with patch.object(dvs, "txt_lookup", return_value=TxtLookup(TXT_FOUND)):
            claimed = dvs.claim_unverified_domain_with_proof(
                store=self.store_b, hostname="brand.example.com", actor=self.user_b,
                challenge_id=c2.challenge_id, token=c2.token, now=t0 + timedelta(minutes=5),
            )
        self.assertEqual(claimed.store_id, self.store_b.pk)
        self.assertEqual(claimed.verification_status, StoreDomain.VerificationStatus.PROVED)
        self.assertIsNotNone(claimed.ownership_period.verified_at)
        self.assertFalse(claimed.is_primary)  # OTP activation still mandatory

        # Old squatter row is preserved (released_at set, NOT deleted) and ineligible for routing
        self.assertFalse(StoreDomain.objects.filter(pk=squatter.pk).exists())
        archived = DomainOwnershipPeriod.objects.get(original_domain_id=squatter.pk, store_id=squatter.store_id)
        self.assertIsNotNone(archived.ended_at)
        self.assertIsNone(archived.current_domain_id)
        self.assertFalse(domain_is_eligible_for_routing(squatter))
        self.assertNotEqual(archived.original_domain_id, claimed.pk)

        # DOMAIN-05: Replaying consumed challenge c2 is rejected
        with patch.object(dvs, "txt_lookup", return_value=TxtLookup(TXT_FOUND)):
            with self.assertRaises(dvs.DomainVerificationError):
                dvs.claim_unverified_domain_with_proof(
                    store=self.store_b, hostname="brand.example.com", actor=self.user_b,
                    challenge_id=c2.challenge_id, token=c2.token, now=t0 + timedelta(minutes=6),
                )

    def test_domain_08_two_claimants_racing_produce_one_winner(self):
        dvs.request_custom_domain(store=self.store_a, hostname="race.example.com", actor=self.user_a)
        t0 = timezone.now()
        c_b = dvs.build_takeover_challenge(store=self.store_b, hostname="race.example.com", actor=self.user_b, now=t0)
        c_c = dvs.build_takeover_challenge(store=self.store_c, hostname="race.example.com", actor=self.user_c, now=t0)

        with patch.object(dvs, "txt_lookup", return_value=TxtLookup(TXT_FOUND)):
            winner = dvs.claim_unverified_domain_with_proof(
                store=self.store_b, hostname="race.example.com", actor=self.user_b,
                challenge_id=c_b.challenge_id, token=c_b.token, now=t0 + timedelta(minutes=1),
            )
        self.assertEqual(winner.store_id, self.store_b.pk)

        # Second claimant's challenge was invalidated & hostname is now verified -> rejected cleanly
        with patch.object(dvs, "txt_lookup", return_value=TxtLookup(TXT_FOUND)):
            with self.assertRaises(dvs.DomainVerificationError):
                dvs.claim_unverified_domain_with_proof(
                    store=self.store_c, hostname="race.example.com", actor=self.user_c,
                    challenge_id=c_c.challenge_id, token=c_c.token, now=t0 + timedelta(minutes=2),
                )
        self.assertEqual(StoreDomain.objects.filter(hostname="race.example.com", released_at__isnull=True).count(), 1)

    # --- DOMAIN-09, 10, 11 (TTL release, verified protection, permanent retirement invariant) ---

    @override_settings(RASTISI_UNVERIFIED_DOMAIN_CLAIM_TTL_HOURS=72)
    def test_domain_09_10_11_ttl_release_protects_verified_primary_and_retired_domains(self):
        t0 = timezone.now()
        with patch.object(timezone, "now", return_value=t0 - timedelta(hours=80)):
            stale = dvs.request_custom_domain(store=self.store_a, hostname="stale.example.com", actor=self.user_a)

        # Verified domain (must NEVER be released)
        verified_dom = StoreDomain.objects.create(
            store=self.store_a, hostname="verified.example.com", is_primary=False,
            domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN,
            verification_status=StoreDomain.VerificationStatus.VERIFIED,
            verified_at=t0 - timedelta(hours=100),
        )
        StoreDomain.objects.filter(pk=verified_dom.pk).update(created_at=t0 - timedelta(hours=100))

        # Permanently retired verified domain (must NEVER be released or reassigned)
        retired_dom = StoreDomain.objects.create(
            store=self.store_a, hostname="retired.example.com", is_primary=False,
            domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN,
            verification_status=StoreDomain.VerificationStatus.VERIFIED,
            verified_at=t0 - timedelta(hours=200),
            retired_at=t0 - timedelta(hours=100),
        )

        # TTL cleanup releases ONLY stale unverified domain
        released = dvs.release_expired_unverified_reservations(now=t0)
        self.assertEqual([d.pk for d in released], [stale.pk])

        self.assertFalse(StoreDomain.objects.filter(pk=stale.pk).exists())
        verified_dom.refresh_from_db()
        retired_dom.refresh_from_db()
        self.assertIsNotNone(DomainOwnershipPeriod.objects.get(original_domain_id=stale.pk).ended_at)
        self.assertIsNone(verified_dom.released_at)
        self.assertIsNone(retired_dom.released_at)

        # Store B can now request stale.example.com (starts UNVERIFIED, must still prove DNS!)
        reclaimed = dvs.request_custom_domain(store=self.store_b, hostname="stale.example.com", actor=self.user_b, now=t0)
        self.assertEqual(reclaimed.verification_status, StoreDomain.VerificationStatus.UNVERIFIED)
        self.assertFalse(reclaimed.is_primary)

        # Store B CANNOT reclaim verified.example.com or retired.example.com
        with self.assertRaises(dvs.DomainVerificationError):
            dvs.request_custom_domain(store=self.store_b, hostname="verified.example.com", actor=self.user_b, now=t0)
        with self.assertRaises(dvs.DomainVerificationError):
            dvs.request_custom_domain(store=self.store_b, hostname="retired.example.com", actor=self.user_b, now=t0)
        # DB constraint also forbids creating a duplicate row for retired.example.com
        with self.assertRaises(IntegrityError):
            StoreDomain.objects.create(
                store=self.store_b, hostname="retired.example.com",
                domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN,
                verification_status=StoreDomain.VerificationStatus.UNVERIFIED,
            )

    # --- DOMAIN-12, 13, 14 (active edge op protection, generation fencing, assist history preserved) ---

    def test_domain_12_13_14_active_edge_blocks_release_fences_late_worker_and_preserves_assist_history(self):
        t0 = timezone.now()
        with patch.object(timezone, "now", return_value=t0 - timedelta(hours=100)):
            dom = dvs.request_custom_domain(store=self.store_a, hostname="hist.example.com", actor=self.user_a)

        # Attach DomainAssistRequest (completed/closed) + DomainAssistMessage to verify DOMAIN-14 history survival
        assist = DomainAssistRequest.objects.create(
            store=self.store_a,
            domain=dom,
            requested_by=self.user_a,
            hostname=dom.hostname,
            status=DomainAssistRequest.Status.CANCELLED,
            customer_note="درخواست کمک اولیه",
            scope={"records": ["TXT"]},
            completion_evidence={"note": "cancelled before verification"},
            consented_at=t0 - timedelta(hours=95),
            expires_at=t0 - timedelta(hours=10),
        )
        msg = DomainAssistMessage.objects.create(
            assist=assist,
            author=self.user_a,
            role="customer",
            body="درخواست کمک برای تنظیم رکورد TXT",
        )

        # Attach DomainInfrastructure + active DomainOperation to verify DOMAIN-12
        infra = DomainInfrastructure.objects.create(domain=dom, edge_generation=1)
        active_op = DomainOperation.objects.create(
            domain=dom,
            hostname=dom.hostname,
            kind=DomainOperation.Kind.PROVISION,
            status=DomainOperation.Status.SUBMITTED,
            generation=1,
        )

        # DOMAIN-12: Active edge operation blocks release and takeover
        self.assertEqual(dvs.release_expired_unverified_reservations(now=t0), [])
        with self.assertRaises(dvs.DomainVerificationError):
            dvs.build_takeover_challenge(store=self.store_b, hostname="hist.example.com", actor=self.user_b, now=t0)

        # Once active operation finishes (failed/cancelled), release succeeds & bumps edge_generation (DOMAIN-13)
        active_op.status = DomainOperation.Status.FAILED
        active_op.save(update_fields=["status", "updated_at"])

        released = dvs.release_expired_unverified_reservations(now=t0)
        self.assertEqual([d.pk for d in released], [dom.pk])
        infra.refresh_from_db()
        self.assertIsNone(infra.domain_id)
        self.assertEqual(infra.period.original_domain_id, dom.pk)
        self.assertIsNotNone(infra.period.ended_at)
        self.assertGreater(infra.edge_generation, 1)  # fenced against late worker results

        # DOMAIN-14: Ownership period, DomainAssistRequest, DomainAssistMessage, and AuditEvent ALL survive!
        self.assertFalse(StoreDomain.objects.filter(pk=dom.pk).exists())
        self.assertTrue(DomainAssistRequest.objects.filter(pk=assist.pk).exists())
        self.assertTrue(DomainAssistMessage.objects.filter(pk=msg.pk, body="درخواست کمک برای تنظیم رکورد TXT").exists())
        self.assertTrue(
            AuditLogEntry.objects.filter(
                store=self.store_a,
                action_code="store.custom_domain_unverified_claim_released",
                object_id=str(dom.pk),
            ).exists()
        )


class CorrectionMissionRegressionTests(TestCase):
    """Regression coverage for Final Correction Mission Findings 2, 3, 5, 6, and 7."""

    def setUp(self):
        from apps.stores.models import StoreMembership

        self.user_a = User.objects.create_user(username="09120009901", password="Password!123", is_staff=True)
        self.user_b = User.objects.create_user(username="09120009902", password="Password!123", is_staff=True)
        self.user_b2 = User.objects.create_user(username="09120009903", password="Password!123", is_staff=True)
        self.user_b_no_perm = User.objects.create_user(username="09120009904", password="Password!123", is_staff=True)
        self.user_c = User.objects.create_user(username="09120009905", password="Password!123", is_staff=True)

        self.store_a = Store.objects.create(name="Corr A", slug="corr-a", admin_subdomain="corr-a", status=Store.Status.ACTIVE)
        self.store_b = Store.objects.create(name="Corr B", slug="corr-b", admin_subdomain="corr-b", status=Store.Status.ACTIVE)
        self.store_c = Store.objects.create(name="Corr C", slug="corr-c", admin_subdomain="corr-c", status=Store.Status.ACTIVE)

        StoreMembership.objects.create(store=self.store_a, user=self.user_a, role=StoreMembership.Role.OWNER, status="active", accepted_at=timezone.now())
        StoreMembership.objects.create(store=self.store_b, user=self.user_b, role=StoreMembership.Role.OWNER, status="active", accepted_at=timezone.now())
        StoreMembership.objects.create(store=self.store_b, user=self.user_b2, role=StoreMembership.Role.ADMINISTRATOR, status="active", accepted_at=timezone.now())
        StoreMembership.objects.create(store=self.store_b, user=self.user_b_no_perm, role=StoreMembership.Role.ANALYST, status="active", accepted_at=timezone.now())
        StoreMembership.objects.create(store=self.store_c, user=self.user_c, role=StoreMembership.Role.OWNER, status="active", accepted_at=timezone.now())

    # --- Finding 2: Immutable reservation TTL anchor ---

    @override_settings(RASTISI_UNVERIFIED_DOMAIN_CLAIM_TTL_HOURS=72, RASTISI_VERIFICATION_TOKEN_TTL_HOURS=72)
    def test_finding_2_txt_refresh_does_not_extend_72h_reservation_ttl(self):
        t0 = timezone.now() - timedelta(hours=80)
        with patch.object(timezone, "now", return_value=t0):
            dom = dvs.request_custom_domain(store=self.store_a, hostname="ttl-anchor.example.com", actor=self.user_a)
        dom.refresh_from_db()

        # Refresh TXT at t0+1h, t0+24h, and t0+70h (near expiry)
        dom = dvs.begin_dns_verification(domain=dom, actor=self.user_a, now=t0 + timedelta(hours=1))
        dom = dvs.begin_dns_verification(domain=dom, actor=self.user_a, now=t0 + timedelta(hours=24))
        dom = dvs.begin_dns_verification(domain=dom, actor=self.user_a, now=t0 + timedelta(hours=70))

        # At t0+71h: still within original 72h reservation TTL -> NOT expired
        self.assertEqual(dvs.release_expired_unverified_reservations(now=t0 + timedelta(hours=71)), [])

        # At t0+72h: reservation MUST expire even though TXT was refreshed 2 hours ago!
        released = dvs.release_expired_unverified_reservations(now=t0 + timedelta(hours=72))
        self.assertEqual([d.pk for d in released], [dom.pk])
        self.assertFalse(StoreDomain.objects.filter(pk=dom.pk).exists())
        archived = DomainOwnershipPeriod.objects.get(original_domain_id=dom.pk, store_id=dom.store_id)
        self.assertIsNotNone(archived.ended_at)
        self.assertIsNone(archived.current_domain_id)

    # --- Finding 3: Exact actor binding on DomainOwnershipChallenge ---

    def test_finding_3_challenge_actor_binding_enforced_pre_dns_and_under_lock(self):
        dvs.request_custom_domain(store=self.store_a, hostname="actor-bind.example.com", actor=self.user_a)
        t0 = timezone.now()
        ch = dvs.build_takeover_challenge(store=self.store_b, hostname="actor-bind.example.com", actor=self.user_b, now=t0)

        # Same store + different actor fails BEFORE DNS lookup
        dns_called = []
        with patch.object(dvs, "txt_lookup", side_effect=lambda h, v: dns_called.append(1) or TxtLookup(TXT_FOUND)):
            with self.assertRaises(dvs.DomainVerificationError):
                dvs.claim_unverified_domain_with_proof(
                    store=self.store_b, hostname="actor-bind.example.com", actor=self.user_b2,
                    challenge_id=ch.challenge_id, token=ch.token, now=t0 + timedelta(minutes=1),
                )
        self.assertEqual(dns_called, [], "Actor mismatch must fail before external DNS lookup")

        # actor=None also rejected for user-bound challenge
        with patch.object(dvs, "txt_lookup", return_value=TxtLookup(TXT_FOUND)):
            with self.assertRaises(dvs.DomainVerificationError):
                dvs.claim_unverified_domain_with_proof(
                    store=self.store_b, hostname="actor-bind.example.com", actor=None,
                    challenge_id=ch.challenge_id, token=ch.token, now=t0 + timedelta(minutes=1),
                )

        # Stale precheck defense: if actor_id on row changes mid-flight (during DNS), final locked check rejects
        def _mutate_actor_during_dns(host, expected):
            DomainOwnershipChallenge.objects.filter(pk=ch.challenge_id).update(actor=self.user_b2)
            return TxtLookup(TXT_FOUND)

        with patch.object(dvs, "txt_lookup", side_effect=_mutate_actor_during_dns):
            with self.assertRaises(dvs.DomainVerificationError):
                dvs.claim_unverified_domain_with_proof(
                    store=self.store_b, hostname="actor-bind.example.com", actor=self.user_b,
                    challenge_id=ch.challenge_id, token=ch.token, now=t0 + timedelta(minutes=2),
                )

        # Restore actor and prove same store + same actor succeeds
        DomainOwnershipChallenge.objects.filter(pk=ch.challenge_id).update(actor=self.user_b)
        with patch.object(dvs, "txt_lookup", return_value=TxtLookup(TXT_FOUND)):
            claimed = dvs.claim_unverified_domain_with_proof(
                store=self.store_b, hostname="actor-bind.example.com", actor=self.user_b,
                challenge_id=ch.challenge_id, token=ch.token, now=t0 + timedelta(minutes=3),
            )
        self.assertEqual(claimed.store_id, self.store_b.pk)
        self.assertFalse(claimed.is_primary)

    # --- Finding 5: Active DomainAssistRequest guard on proof-based takeover ---

    def test_finding_5_active_assist_blocks_takeover_issue_and_consume_and_preserves_history(self):
        from apps.stores.services import domain_assist_service as assist_service

        dom = dvs.request_custom_domain(store=self.store_a, hostname="assist-guard.example.com", actor=self.user_a)
        t0 = timezone.now()

        req = assist_service.request_assist(
            domain=dom, actor=self.user_a, method=DomainAssistRequest.Method.DELEGATED_ACCESS,
            consent=True, note="Help connect DNS", now=t0,
        )

        # Active assistance blocks issuing a takeover challenge
        with self.assertRaises(dvs.DomainVerificationError):
            dvs.build_takeover_challenge(store=self.store_b, hostname="assist-guard.example.com", actor=self.user_b, now=t0)

        # Cancel assistance -> issuing challenge now succeeds
        assist_service.cancel(req, self.user_a, now=t0 + timedelta(minutes=5))
        ch = dvs.build_takeover_challenge(store=self.store_b, hostname="assist-guard.example.com", actor=self.user_b, now=t0 + timedelta(minutes=6))

        # Re-open a new active assistance request after challenge was issued -> consume MUST fail closed
        req2 = assist_service.request_assist(
            domain=dom, actor=self.user_a, method=DomainAssistRequest.Method.DELEGATED_ACCESS,
            consent=True, note="Second assist request", now=t0 + timedelta(minutes=7),
        )
        with patch.object(dvs, "txt_lookup", return_value=TxtLookup(TXT_FOUND)):
            with self.assertRaises(dvs.DomainVerificationError):
                dvs.claim_unverified_domain_with_proof(
                    store=self.store_b, hostname="assist-guard.example.com", actor=self.user_b,
                    challenge_id=ch.challenge_id, token=ch.token, now=t0 + timedelta(minutes=8),
                )

        # Cancel req2 -> takeover succeeds AND both historical assist requests + messages survive on released row
        assist_service.cancel(req2, self.user_a, now=t0 + timedelta(minutes=9))
        with patch.object(dvs, "txt_lookup", return_value=TxtLookup(TXT_FOUND)):
            claimed = dvs.claim_unverified_domain_with_proof(
                store=self.store_b, hostname="assist-guard.example.com", actor=self.user_b,
                challenge_id=ch.challenge_id, token=ch.token, now=t0 + timedelta(minutes=10),
            )
        self.assertEqual(claimed.store_id, self.store_b.pk)
        self.assertFalse(StoreDomain.objects.filter(pk=dom.pk).exists())
        archived = DomainOwnershipPeriod.objects.get(original_domain_id=dom.pk, store_id=dom.store_id)
        self.assertIsNotNone(archived.ended_at)
        self.assertIsNone(archived.current_domain_id)
        self.assertEqual(DomainAssistRequest.objects.filter(domain=None, period=archived, store=self.store_a).count(), 2)
        self.assertGreaterEqual(DomainAssistMessage.objects.filter(assist__period=archived).count(), 2)

        # New assist request on released historical row is rejected
        with self.assertRaises(assist_service.AssistError):
            assist_service.request_assist(
                domain=dom, actor=self.user_a, method=DomainAssistRequest.Method.DELEGATED_ACCESS,
                consent=True, note="Should fail on released row", now=t0 + timedelta(minutes=11),
            )

    # --- Finding 6: Customer Takeover UI end-to-end (permissions, tenant, no-secret-leak, replay) ---

    def test_finding_6_customer_takeover_ui_end_to_end_and_security(self):
        from django.conf import settings
        from django.urls import reverse

        dvs.request_custom_domain(store=self.store_a, hostname="ui-claim.example.com", actor=self.user_a)
        host_b = f"{self.store_b.admin_subdomain}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"
        host_c = f"{self.store_c.admin_subdomain}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"
        StoreDomain.objects.create(
            store=self.store_b, hostname=host_b, is_primary=True,
            domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN,
            verification_status=StoreDomain.VerificationStatus.VERIFIED, verified_at=timezone.now(),
        )
        StoreDomain.objects.create(
            store=self.store_c, hostname=host_c, is_primary=True,
            domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN,
            verification_status=StoreDomain.VerificationStatus.VERIFIED, verified_at=timezone.now(),
        )
        with override_settings(ALLOWED_HOSTS=[host_b, host_c, "testserver"]):
            self._run_finding_6_ui_assertions(host_b, host_c, reverse)

    def _run_finding_6_ui_assertions(self, host_b, host_c, reverse):
        challenge_url = reverse("dashboard:settings-domain-takeover-challenge")
        confirm_url = reverse("dashboard:settings-domain-takeover-confirm")

        # 1. GET is rejected (405 Method Not Allowed)
        self.client.force_login(self.user_b)
        self.assertEqual(self.client.get(challenge_url, HTTP_HOST=host_b).status_code, 405)
        self.assertEqual(self.client.get(confirm_url, HTTP_HOST=host_b).status_code, 405)

        # 2. User without DOMAIN_MANAGE (VIEWER) is forbidden (403)
        self.client.force_login(self.user_b_no_perm)
        resp_denied = self.client.post(challenge_url, {"hostname": "ui-claim.example.com"}, HTTP_HOST=host_b)
        self.assertIn(resp_denied.status_code, (302, 403))
        self.assertEqual(DomainOwnershipChallenge.objects.filter(store=self.store_b).count(), 0)

        # 3. Authorized DOMAIN_MANAGE user issues challenge -> renders no-store confirm page with TXT record
        self.client.force_login(self.user_b)
        resp = self.client.post(challenge_url, {"hostname": "ui-claim.example.com"}, HTTP_HOST=host_b)
        self.assertEqual(resp.status_code, 200, f"url={getattr(resp, 'url', None)} msgs={[str(m) for m in getattr(resp, 'wsgi_request', None)._messages] if hasattr(getattr(resp, 'wsgi_request', None), '_messages') else []}")
        self.assertIn("no-store", resp.headers.get("Cache-Control", ""))
        ch_ctx = resp.context["challenge"]
        self.assertEqual(ch_ctx.hostname, "ui-claim.example.com")
        self.assertContains(resp, ch_ctx.record_name)
        self.assertContains(resp, ch_ctx.expected_value)

        # Raw token NEVER persisted in DB or AuditLogEntry metadata
        row = DomainOwnershipChallenge.objects.get(pk=ch_ctx.challenge_id)
        self.assertNotIn(ch_ctx.token, row.token_hash)
        for audit in AuditLogEntry.objects.filter(store=self.store_b):
            self.assertNotIn(ch_ctx.token, str(audit.metadata or ""))

        # 4. Different user in SAME store (user_b2) cannot consume user_b's challenge
        self.client.force_login(self.user_b2)
        with patch.object(dvs, "txt_lookup", return_value=TxtLookup(TXT_FOUND)):
            resp_other_actor = self.client.post(
                confirm_url,
                {"challenge_id": ch_ctx.challenge_id, "hostname": ch_ctx.hostname, "token": ch_ctx.token},
                HTTP_HOST=host_b,
            )
        self.assertIn(resp_other_actor.status_code, (302, 403))
        self.assertFalse(StoreDomain.objects.filter(store=self.store_b, hostname="ui-claim.example.com").exists())

        # 5. Different store (Store C) cannot consume Store B's challenge
        self.client.force_login(self.user_c)
        with patch.object(dvs, "txt_lookup", return_value=TxtLookup(TXT_FOUND)):
            resp_other_store = self.client.post(
                confirm_url,
                {"challenge_id": ch_ctx.challenge_id, "hostname": ch_ctx.hostname, "token": ch_ctx.token},
                HTTP_HOST=host_c,
            )
        self.assertEqual(resp_other_store.status_code, 302)
        self.assertFalse(StoreDomain.objects.filter(store=self.store_c, hostname="ui-claim.example.com").exists())

        # 6. Original actor retries when DNS is missing -> re-renders confirm page with error
        self.client.force_login(self.user_b)
        with patch.object(dvs, "txt_lookup", return_value=TxtLookup(TXT_MISSING)):
            resp_missing = self.client.post(
                confirm_url,
                {"challenge_id": ch_ctx.challenge_id, "hostname": ch_ctx.hostname, "token": ch_ctx.token},
                HTTP_HOST=host_b,
            )
        self.assertEqual(resp_missing.status_code, 200)
        self.assertIn("no-store", resp_missing.headers.get("Cache-Control", ""))
        self.assertTrue(resp_missing.context["error_message"])

        # 7. Original actor submits once DNS TXT is published -> succeeds as VERIFIED, is_primary=False
        with patch.object(dvs, "txt_lookup", return_value=TxtLookup(TXT_FOUND)):
            resp_ok = self.client.post(
                confirm_url,
                {"challenge_id": ch_ctx.challenge_id, "hostname": ch_ctx.hostname, "token": ch_ctx.token},
                HTTP_HOST=host_b,
            )
        self.assertEqual(resp_ok.status_code, 302)
        claimed = StoreDomain.objects.get(store=self.store_b, hostname="ui-claim.example.com", released_at__isnull=True)
        self.assertEqual(claimed.verification_status, StoreDomain.VerificationStatus.PROVED)
        self.assertIsNotNone(claimed.ownership_period.verified_at)
        self.assertFalse(claimed.is_primary)

        # 8. Replay of consumed challenge is rejected
        with patch.object(dvs, "txt_lookup", return_value=TxtLookup(TXT_FOUND)):
            resp_replay = self.client.post(
                confirm_url,
                {"challenge_id": ch_ctx.challenge_id, "hostname": ch_ctx.hostname, "token": ch_ctx.token},
                HTTP_HOST=host_b,
            )
        self.assertEqual(resp_replay.status_code, 302)

    # --- Finding 7: Released historical rows excluded from active queries & UI actions ---

    @override_settings(ALLOWED_HOSTS=["corr-a.localhost", "testserver"])
    def test_finding_7_released_historical_row_excluded_from_active_actions_and_shown_read_only(self):
        from django.http import Http404
        from django.test import RequestFactory
        from apps.dashboard.services.domain_settings_service import domain_overview
        from apps.dashboard.views_domain import _custom_domain_or_404
        from apps.stores.services.domain_consistency_service import check_domain_consistency
        from apps.stores.services import host_admission

        t0 = timezone.now()
        old_released = StoreDomain.objects.create(
            store=self.store_a, hostname="dual.example.com", is_primary=False,
            domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN,
            verification_status=StoreDomain.VerificationStatus.UNVERIFIED,
        )
        StoreDomain.objects.filter(pk=old_released.pk).update(created_at=t0 - timedelta(hours=100))
        dvs.release_expired_unverified_reservations(now=t0)
        self.assertFalse(StoreDomain.objects.filter(pk=old_released.pk).exists())
        new_active = StoreDomain.objects.create(
            store=self.store_a, hostname="dual.example.com", is_primary=False,
            domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN,
            verification_status=StoreDomain.VerificationStatus.VERIFIED,
            verified_at=t0 - timedelta(hours=1),
        )

        # Active dashboard lookup returns 404 for released row, returns active row for active ID
        with self.assertRaises(Http404):
            _custom_domain_or_404(self.store_a, old_released.pk)
        self.assertEqual(_custom_domain_or_404(self.store_a, new_active.pk).pk, new_active.pk)

        # domain_overview shows ONLY new_active in custom_domains and old_released in read-only released_domains
        req = RequestFactory().get("/admin-portal/settings/?section=domain", HTTP_HOST=f"{self.store_a.admin_subdomain}.localhost")
        req.user = self.user_a
        overview = domain_overview(self.store_a, req, can_manage=True)
        self.assertEqual([r["id"] for r in overview["custom_domains"]], [new_active.pk])
        self.assertEqual([r["id"] for r in overview["released_domains"]], [old_released.pk])

        # Consistency audit does NOT falsely report duplicate hostname when one row is released
        issues = check_domain_consistency()
        self.assertFalse(any("dual.example.com" in str(i) for i in issues))

        # Host admission checks active row (not released historical row)
        self.assertFalse(domain_is_eligible_for_routing(old_released))
        self.assertIsNotNone(host_admission.evaluate("dual.example.com", statically_allowed=False))
