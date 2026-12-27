from unittest.mock import patch

from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from apps.stores.models import Store, StoreDomain
from apps.stores.services import domain_verification_service as service


class OwnershipTests(TestCase):
    def setUp(self):
        self.a, self.b = [
            Store.objects.create(name=name, slug=name, admin_subdomain=name, status="active")
            for name in ("alpha", "beta")
        ]
        from django.contrib.auth import get_user_model
        from apps.stores.models import StoreMembership
        self.owner = get_user_model().objects.create_user(username="beta-owner")
        StoreMembership.objects.create(store=self.b, user=self.owner, role="owner", status="active", accepted_at=timezone.now())
        self.host = "brand.example.com"

    def test_database_uniqueness_includes_released_rows(self):
        StoreDomain.objects.create(store=self.a, hostname=self.host)
        with self.assertRaises(IntegrityError), transaction.atomic():
            StoreDomain.objects.create(store=self.b, hostname=self.host.upper()+".", released_at=timezone.now())

    def test_proof_does_not_publish_to_legacy_resolver(self):
        d = service.request_custom_domain(store=self.a, hostname=self.host, actor=None)
        d = service.begin_dns_verification(domain=d, actor=None)
        with patch.object(service, "txt_lookup", return_value=service.TxtLookup(service.TXT_FOUND)):
            service.verify_ownership(domain=d, actor=None)
        d.refresh_from_db()
        self.assertNotEqual(d.verification_status, "verified")

    def test_four_generations_are_isolated_and_immutable(self):
        from datetime import timedelta
        from django.core.exceptions import ValidationError
        from apps.stores.models import DomainOwnershipPeriod, DomainOwnershipEvent, DomainRegistry

        now = timezone.now()
        old_ids = []
        for i, store in enumerate([self.a, self.b] + [
            Store.objects.create(name=n, slug=n, admin_subdomain=n, status="active") for n in ("gamma", "delta")
        ], 1):
            d = service.request_custom_domain(store=store, hostname=self.host.upper()+".", actor=None,
                                              now=now + timedelta(days=4*i))
            old_ids.append(d.pk)
            self.assertEqual(d.ownership_period.generation, i)
            self.assertEqual(StoreDomain.objects.filter(hostname=self.host).count(), 1)
            self.assertEqual(DomainOwnershipPeriod.objects.filter(hostname=self.host, ended_at=None).count(), 1)
        self.assertEqual(len(set(old_ids)), 4)
        self.assertEqual(DomainRegistry.objects.get(hostname=self.host).generation, 4)
        first = DomainOwnershipPeriod.objects.get(original_domain_id=old_ids[0])
        self.assertEqual(first.store_id, self.a.pk)
        self.assertFalse(d.store.ownership_periods.filter(pk=first.pk).exists())
        with self.assertRaises(IntegrityError), transaction.atomic():
            DomainOwnershipPeriod.objects.filter(pk=first.pk).update(store=self.b)
        with self.assertRaises(IntegrityError), transaction.atomic():
            DomainOwnershipEvent.objects.filter(period=first).update(actor_id=123)
        with self.assertRaises(ValidationError):
            first.events.all().delete()
        with self.assertRaises(IntegrityError), transaction.atomic():
            DomainRegistry.objects.filter(hostname=self.host).update(generation=1)

    def test_failure_after_detach_is_atomic_and_replay_proof_is_preserved(self):
        from apps.stores.models import DomainOwnershipChallenge
        source = service.request_custom_domain(store=self.a, hostname=self.host, actor=None)
        challenge = service.build_takeover_challenge(store=self.b, hostname=self.host, actor=self.owner)
        args = dict(store=self.b, hostname=self.host, actor=self.owner, token=challenge.token, challenge_id=challenge.challenge_id)
        with patch.object(service, "txt_lookup", return_value=service.TxtLookup(service.TXT_FOUND)):
            with patch.object(service.history, "proof", side_effect=RuntimeError("inject")), self.assertRaises(RuntimeError):
                service.claim_unverified_domain_with_proof(**args)
            self.assertEqual(StoreDomain.objects.get(hostname=self.host).pk, source.pk)
            self.assertIsNone(DomainOwnershipChallenge.objects.get(pk=challenge.challenge_id).consumed_at)
            d = service.claim_unverified_domain_with_proof(**args)
            with self.assertRaises(service.DomainVerificationError):
                service.claim_unverified_domain_with_proof(**args)
        evidence = DomainOwnershipChallenge.objects.get(pk=challenge.challenge_id)
        self.assertEqual(evidence.source_period.original_domain_id, source.pk)
        self.assertEqual(evidence.consumed_period.current_domain_id, d.pk)
        self.assertNotEqual(source.pk, d.pk)
        self.assertNotIn(challenge.token, str(list(evidence.consumed_period.events.values())))

    def test_idna_and_stale_challenge_after_dns(self):
        from datetime import timedelta
        host = "BÜCHER.example.com."
        source = service.request_custom_domain(store=self.a, hostname=host, actor=None)
        self.assertEqual(source.hostname, "xn--bcher-kva.example.com")
        challenge = service.build_takeover_challenge(store=self.b, hostname=host, actor=self.owner)

        def race(*args):
            service.release_expired_unverified_reservations(now=timezone.now()+timedelta(days=5))
            service.request_custom_domain(store=self.a, hostname=host, actor=None)
            return service.TxtLookup(service.TXT_FOUND)

        with patch.object(service, "txt_lookup", side_effect=race), self.assertRaises(service.DomainVerificationError):
            service.claim_unverified_domain_with_proof(store=self.b, hostname=host, actor=self.owner,
                                                      challenge_id=challenge.challenge_id, token=challenge.token)
        self.assertEqual(StoreDomain.objects.get(hostname=source.hostname).store_id, self.a.pk)

    def test_owner_lost_during_lookup_cannot_consume(self):
        from apps.stores.models import StoreMembership
        original = service.request_custom_domain(store=self.a, hostname=self.host, actor=None)
        challenge = service.build_takeover_challenge(store=self.b, hostname=self.host, actor=self.owner)

        def revoke(*args):
            StoreMembership.objects.filter(user=self.owner).update(role="administrator")
            return service.TxtLookup(service.TXT_FOUND)

        with patch.object(service, "txt_lookup", side_effect=revoke), self.assertRaises(service.DomainVerificationError):
            service.claim_unverified_domain_with_proof(store=self.b, hostname=self.host, actor=self.owner,
                challenge_id=challenge.challenge_id, token=challenge.token)
        self.assertEqual(StoreDomain.objects.get(hostname=self.host).pk, original.pk)

    def test_archived_assist_cannot_authorize_provider_or_lose_messages(self):
        from datetime import timedelta
        from django.db.models import ProtectedError
        from apps.core.models import AuditLogEntry
        from apps.stores.models import DomainAssistMessage, DomainAssistRequest
        from apps.stores.services import domain_assist_service as assist, domain_provider_connection as provider

        original = service.request_custom_domain(store=self.a, hostname=self.host, actor=None)
        audit = AuditLogEntry.objects.get(action_code="store.custom_domain_requested", store=self.a)
        t = timezone.now()
        journal = {"journal": [{"attempt_id": "original", "status": "committed"}]}
        req = DomainAssistRequest.objects.create(domain=original, store=self.a, hostname=self.host, status="completed",
            consented_at=t, expires_at=t, completion_evidence=journal)
        msg = DomainAssistMessage.objects.create(assist=req, role="customer", body="private")
        new = service.request_custom_domain(store=self.b, hostname=self.host, actor=self.owner, now=t+timedelta(days=5))
        with self.assertRaises(provider.ProviderUnavailable):
            provider._bound_domain(req)
        req.refresh_from_db()
        self.assertIsNone(req.domain_id)
        self.assertEqual(req.period.original_domain_id, original.pk)
        self.assertEqual(req.completion_evidence, journal)
        self.assertEqual(req.consented_at, t)
        self.assertEqual(req.messages.get().pk, msg.pk)
        self.assertEqual(req.messages.get().body, "private")
        self.assertIsNone(assist.latest_request(new))
        audit.refresh_from_db()
        self.assertEqual((audit.store_id, str(audit.object_id)), (self.a.pk, str(original.pk)))
        with self.assertRaises(ProtectedError):
            req.delete()
        with self.assertRaises(ProtectedError):
            self.a.delete()

    def test_submitted_remove_without_terminal_evidence_blocks_reuse(self):
        from datetime import timedelta
        from apps.stores.models import DomainOperation

        original = service.request_custom_domain(store=self.a, hostname=self.host, actor=None)
        t = timezone.now()
        DomainOperation.objects.create(domain=original, kind="remove", status="cancelled", hostname=self.host,
            attempt=1, submitted_at=t, expires_at=t+timedelta(minutes=1))
        with self.assertRaises(service.DomainVerificationError):
            service.request_custom_domain(store=self.b, hostname=self.host, actor=self.owner, now=t+timedelta(days=5))
        self.assertEqual(StoreDomain.objects.get(hostname=self.host).pk, original.pk)
