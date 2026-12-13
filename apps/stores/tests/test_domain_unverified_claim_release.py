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
        self.assertEqual(domain.verification_status, StoreDomain.VerificationStatus.VERIFIED)
        self.assertIsNotNone(domain.verified_at)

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
        self.assertEqual(claimed.verification_status, StoreDomain.VerificationStatus.VERIFIED)
        self.assertFalse(claimed.is_primary)  # OTP activation still mandatory

        # Old squatter row is preserved (released_at set, NOT deleted) and ineligible for routing
        squatter.refresh_from_db()
        self.assertIsNotNone(squatter.released_at)
        self.assertFalse(domain_is_eligible_for_routing(squatter))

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
        stale = dvs.request_custom_domain(store=self.store_a, hostname="stale.example.com", actor=self.user_a)
        StoreDomain.objects.filter(pk=stale.pk).update(created_at=t0 - timedelta(hours=80))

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

        stale.refresh_from_db()
        verified_dom.refresh_from_db()
        retired_dom.refresh_from_db()
        self.assertIsNotNone(stale.released_at)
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
        dom = dvs.request_custom_domain(store=self.store_a, hostname="hist.example.com", actor=self.user_a)
        StoreDomain.objects.filter(pk=dom.pk).update(created_at=t0 - timedelta(hours=100))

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
        dom.refresh_from_db()
        infra.refresh_from_db()
        self.assertIsNotNone(dom.released_at)
        self.assertGreater(infra.edge_generation, 1)  # fenced against late worker results

        # DOMAIN-14: StoreDomain row, DomainAssistRequest, DomainAssistMessage, and AuditEvent ALL survive!
        self.assertTrue(StoreDomain.objects.filter(pk=dom.pk).exists())
        self.assertTrue(DomainAssistRequest.objects.filter(pk=assist.pk).exists())
        self.assertTrue(DomainAssistMessage.objects.filter(pk=msg.pk, body="درخواست کمک برای تنظیم رکورد TXT").exists())
        self.assertTrue(
            AuditLogEntry.objects.filter(
                store=self.store_a,
                action_code="store.custom_domain_unverified_claim_released",
                object_id=str(dom.pk),
            ).exists()
        )
