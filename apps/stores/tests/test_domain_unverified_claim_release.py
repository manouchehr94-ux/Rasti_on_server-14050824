"""Tests for Mission D: secure release and proof-based takeover of unverified custom-domain claims."""

from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.core.models import AuditLogEntry
from apps.stores.models import DomainAssistRequest, Store, StoreDomain
from apps.stores.services import domain_verification_service as dvs
from apps.stores.services.ownership_lookup import TXT_MISSING, TXT_UNAVAILABLE, TXT_WRONG_VALUE, TxtLookup

User = get_user_model()
HOST = "legit-shop.example.org"


class UnverifiedClaimReleaseAndTakeoverTests(TestCase):
    def setUp(self):
        self.squatter_user = User.objects.create_user(username="squatter", password="x")
        self.owner_user = User.objects.create_user(username="owner", password="x")
        self.squatter_store = Store.objects.create(name="Squatter", slug="squatter-store", status=Store.Status.ACTIVE)
        self.owner_store = Store.objects.create(name="Owner", slug="owner-store", status=Store.Status.ACTIVE)

    # --- 1. Grace-period TTL expiry release ---

    @override_settings(RASTISI_UNVERIFIED_DOMAIN_CLAIM_TTL_HOURS=72)
    def test_fresh_unverified_claim_cannot_be_overwritten_without_proof(self):
        t0 = timezone.now()
        dvs.request_custom_domain(store=self.squatter_store, hostname=HOST, actor=self.squatter_user, now=t0)
        with self.assertRaises(dvs.DomainVerificationError):
            dvs.request_custom_domain(
                store=self.owner_store, hostname=HOST, actor=self.owner_user, now=t0 + timedelta(hours=71, minutes=59),
            )
        self.assertEqual(StoreDomain.objects.get(hostname=HOST).store_id, self.squatter_store.pk)

    @override_settings(RASTISI_UNVERIFIED_DOMAIN_CLAIM_TTL_HOURS=72)
    def test_stale_unverified_claim_is_released_after_ttl_with_audit(self):
        t0 = timezone.now()
        stale = dvs.request_custom_domain(store=self.squatter_store, hostname=HOST, actor=self.squatter_user, now=t0)
        StoreDomain.objects.filter(pk=stale.pk).update(created_at=t0 - timedelta(hours=73))

        reclaimed = dvs.request_custom_domain(store=self.owner_store, hostname=HOST, actor=self.owner_user, now=t0)
        self.assertEqual(reclaimed.store_id, self.owner_store.pk)
        self.assertEqual(reclaimed.verification_status, StoreDomain.VerificationStatus.UNVERIFIED)
        self.assertFalse(reclaimed.is_primary)
        self.assertEqual(StoreDomain.objects.filter(hostname=HOST).count(), 1)

        release_audit = AuditLogEntry.objects.filter(
            store=self.squatter_store, action_code="store.custom_domain_unverified_claim_released", object_label=HOST,
        ).first()
        self.assertIsNotNone(release_audit)
        self.assertEqual(release_audit.metadata["reason"], "stale_unverified_claim_expired")
        self.assertEqual(release_audit.metadata["released_for_store_id"], self.owner_store.pk)

        req_audit = AuditLogEntry.objects.filter(
            store=self.owner_store, action_code="store.custom_domain_requested", object_label=HOST,
        ).first()
        self.assertIsNotNone(req_audit)
        self.assertTrue(req_audit.metadata.get("reclaimed_stale_unverified"))

    @override_settings(RASTISI_UNVERIFIED_DOMAIN_CLAIM_TTL_HOURS=0)
    def test_ttl_zero_disables_automatic_expiry_release(self):
        t0 = timezone.now()
        stale = dvs.request_custom_domain(store=self.squatter_store, hostname=HOST, actor=self.squatter_user, now=t0)
        StoreDomain.objects.filter(pk=stale.pk).update(created_at=t0 - timedelta(days=30))
        with self.assertRaises(dvs.DomainVerificationError):
            dvs.request_custom_domain(store=self.owner_store, hostname=HOST, actor=self.owner_user, now=t0)

    @override_settings(RASTISI_UNVERIFIED_DOMAIN_CLAIM_TTL_HOURS=72)
    def test_stale_unverified_claim_with_active_assist_is_not_auto_released(self):
        t0 = timezone.now()
        stale = dvs.request_custom_domain(store=self.squatter_store, hostname=HOST, actor=self.squatter_user, now=t0)
        StoreDomain.objects.filter(pk=stale.pk).update(created_at=t0 - timedelta(days=10))
        DomainAssistRequest.objects.create(
            store=self.squatter_store,
            domain=stale,
            hostname=HOST,
            requested_by=self.squatter_user,
            method=DomainAssistRequest.Method.DELEGATED_ACCESS,
            status=DomainAssistRequest.Status.IN_PROGRESS,
            consented_at=t0,
            expires_at=t0 + timedelta(days=3),
        )
        with self.assertRaises(dvs.DomainVerificationError):
            dvs.request_custom_domain(store=self.owner_store, hostname=HOST, actor=self.owner_user, now=t0)
        self.assertEqual(StoreDomain.objects.get(hostname=HOST).store_id, self.squatter_store.pk)

    @override_settings(RASTISI_UNVERIFIED_DOMAIN_CLAIM_TTL_HOURS=1)
    def test_verified_claim_is_never_released_regardless_of_age(self):
        t0 = timezone.now()
        verified = StoreDomain.objects.create(
            store=self.squatter_store,
            hostname=HOST,
            domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN,
            verification_status=StoreDomain.VerificationStatus.VERIFIED,
            verified_at=t0 - timedelta(days=30),
        )
        StoreDomain.objects.filter(pk=verified.pk).update(created_at=t0 - timedelta(days=30))
        with self.assertRaises(dvs.DomainVerificationError):
            dvs.request_custom_domain(store=self.owner_store, hostname=HOST, actor=self.owner_user, now=t0)
        self.assertEqual(StoreDomain.objects.get(hostname=HOST).store_id, self.squatter_store.pk)

    @override_settings(RASTISI_UNVERIFIED_DOMAIN_CLAIM_TTL_HOURS=1)
    def test_retired_claim_is_never_released_regardless_of_age(self):
        t0 = timezone.now()
        retired = StoreDomain.objects.create(
            store=self.squatter_store,
            hostname=HOST,
            domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN,
            verification_status=StoreDomain.VerificationStatus.UNVERIFIED,
            retired_at=t0 - timedelta(days=10),
        )
        StoreDomain.objects.filter(pk=retired.pk).update(created_at=t0 - timedelta(days=30))
        with self.assertRaises(dvs.DomainVerificationError):
            dvs.request_custom_domain(store=self.owner_store, hostname=HOST, actor=self.owner_user, now=t0)
        self.assertEqual(StoreDomain.objects.get(hostname=HOST).store_id, self.squatter_store.pk)

    # --- 2. Immediate proof-based DNS TXT takeover ---

    def test_rightful_owner_can_take_over_fresh_unverified_claim_with_dns_txt_proof(self):
        dvs.request_custom_domain(store=self.squatter_store, hostname=HOST, actor=self.squatter_user)
        challenge = dvs.build_takeover_challenge(store=self.owner_store, hostname=HOST)
        self.assertEqual(challenge["record_name"], f"_rastisi-verify.{HOST}")
        self.assertEqual(challenge["record_type"], "TXT")
        self.assertTrue(challenge["record_value"].startswith(dvs.TAKEOVER_VALUE_PREFIX))

        # Different stores get different HMAC challenge values
        other_store = Store.objects.create(name="Other", slug="other-store", status=Store.Status.ACTIVE)
        other_challenge = dvs.build_takeover_challenge(store=other_store, hostname=HOST)
        self.assertNotEqual(challenge["record_value"], other_challenge["record_value"])

        # Missing / wrong / unavailable TXT all fail without touching the claim
        for bad_status in (TXT_MISSING, TXT_WRONG_VALUE, TXT_UNAVAILABLE):
            with patch.object(dvs, "txt_lookup", return_value=TxtLookup(bad_status)):
                with self.assertRaises(dvs.DomainVerificationError):
                    dvs.claim_unverified_domain_with_proof(store=self.owner_store, hostname=HOST, actor=self.owner_user)
            self.assertEqual(StoreDomain.objects.get(hostname=HOST).store_id, self.squatter_store.pk)

        # Matching TXT record transfers ownership immediately as VERIFIED (not primary yet)
        with patch.object(dvs, "_txt_records_match", side_effect=lambda h, val: h == HOST and val == challenge["record_value"]):
            taken = dvs.claim_unverified_domain_with_proof(store=self.owner_store, hostname=HOST, actor=self.owner_user)

        self.assertEqual(taken.store_id, self.owner_store.pk)
        self.assertEqual(taken.verification_status, StoreDomain.VerificationStatus.VERIFIED)
        self.assertIsNotNone(taken.verified_at)
        self.assertFalse(taken.is_primary, "takeover verifies ownership only; activation still requires OTP confirmation")
        self.assertEqual(StoreDomain.objects.filter(hostname=HOST).count(), 1)

        # Both stores have audit records
        prev_audit = AuditLogEntry.objects.filter(
            store=self.squatter_store, action_code="store.custom_domain_unverified_claim_taken_over", object_label=HOST,
        ).first()
        self.assertIsNotNone(prev_audit)
        self.assertEqual(prev_audit.metadata["method"], "dns_txt_proof")
        self.assertEqual(prev_audit.metadata["taken_over_by_store_id"], self.owner_store.pk)

        new_audit = AuditLogEntry.objects.filter(
            store=self.owner_store, action_code="store.custom_domain_verified", object_label=HOST,
        ).first()
        self.assertIsNotNone(new_audit)
        self.assertTrue(new_audit.metadata.get("proof_based_takeover"))

    def test_proof_based_takeover_strictly_refuses_verified_domain(self):
        StoreDomain.objects.create(
            store=self.squatter_store,
            hostname=HOST,
            domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN,
            verification_status=StoreDomain.VerificationStatus.VERIFIED,
            verified_at=timezone.now(),
        )
        with self.assertRaises(dvs.DomainVerificationError):
            dvs.build_takeover_challenge(store=self.owner_store, hostname=HOST)
        with patch.object(dvs, "_txt_records_match", return_value=True):
            with self.assertRaises(dvs.DomainVerificationError):
                dvs.claim_unverified_domain_with_proof(store=self.owner_store, hostname=HOST, actor=self.owner_user)
        self.assertEqual(StoreDomain.objects.get(hostname=HOST).store_id, self.squatter_store.pk)

    def test_proof_based_takeover_refuses_same_store_or_unclaimed_domain(self):
        with self.assertRaises(dvs.DomainVerificationError):
            dvs.build_takeover_challenge(store=self.owner_store, hostname=HOST)
        dvs.request_custom_domain(store=self.owner_store, hostname=HOST, actor=self.owner_user)
        with self.assertRaises(dvs.DomainVerificationError):
            dvs.build_takeover_challenge(store=self.owner_store, hostname=HOST)
