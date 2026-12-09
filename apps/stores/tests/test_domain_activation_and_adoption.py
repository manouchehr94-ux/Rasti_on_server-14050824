"""P1-R05 / P1-R06: activation authorization and safe adoption of existing, manually provisioned domains.

``ThermCoPattern`` below is SYNTHETIC: a verified, primary custom domain that is listed in the static ALLOWED_HOSTS and whose
Nginx/TLS was set up by hand (no DomainInfrastructure row). It is not read from, and never touches, any real store.
"""

import io
import json
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.core.models import AuditLogEntry
from apps.stores.models import DomainInfrastructure, DomainOperation, Store, StoreDomain
from apps.stores.resolution import resolve_storefront_url_for_store
from apps.stores.services import domain_reconciliation_service as recon
from apps.stores.services import edge_spool
from apps.stores.services.domain_verification_service import (
    ActivationAuthorization, DomainVerificationError, activate_custom_domain,
)
from apps.stores.tests.test_dynamic_host_admission import add_domain, make_store, sitemap

V = StoreDomain.VerificationStatus
LEGACY_HOST = "thermco-like.example.com"


def _ready(domain, **extra):
    now = timezone.now()
    StoreDomain.objects.filter(pk=domain.pk).update(
        routing_status=StoreDomain.RoutingStatus.CONNECTED, routing_checked_at=now,
        tls_status=StoreDomain.TlsStatus.READY, tls_checked_at=now, tls_certificate_expires_at=now + timedelta(days=60), **extra,
    )
    domain.refresh_from_db()
    return domain


class ActivationAuthorizationTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="owner-act", password="x-Strong-pass-1")
        self.other_user = get_user_model().objects.create_user(username="other-act", password="x-Strong-pass-1")
        self.store = Store.objects.create(name="Act", slug="act-store", status=Store.Status.ACTIVE)
        self.other_store = Store.objects.create(name="Act2", slug="act-store-2", status=Store.Status.ACTIVE)
        self.trial = StoreDomain.objects.create(
            store=self.store, hostname="act-store.rastisi.ir", is_primary=True, domain_type=StoreDomain.DomainType.GENERATED_TRIAL,
            verification_status=V.VERIFIED, verified_at=timezone.now(),
        )
        self.domain = _ready(add_domain(self.store, "shop.example.com"))

    def auth(self, **kw):
        base = dict(kind="owner_step_up", actor_id=self.user.pk, store_public_id=str(self.store.public_id), hostname="shop.example.com", reference="t")
        base.update(kw)
        return ActivationAuthorization(**base)

    def activate(self, authorization, domain=None, store=None):
        return activate_custom_domain(store=store or self.store, domain=domain or self.domain, actor=self.user, authorization=authorization)

    def assertNotActivated(self):
        self.domain.refresh_from_db()
        self.assertFalse(self.domain.is_primary)
        self.trial.refresh_from_db()
        self.assertTrue(self.trial.is_primary)

    def test_a_call_without_authorization_is_refused(self):
        with self.assertRaises(DomainVerificationError):
            activate_custom_domain(store=self.store, domain=self.domain, actor=self.user)
        with self.assertRaises(DomainVerificationError):
            self.activate(None)
        self.assertNotActivated()

    def test_forged_or_unknown_authorization_kinds_are_refused(self):
        for bad in (self.auth(kind="scheduled_task"), self.auth(kind="provisioning_agent"), self.auth(kind="")):
            with self.subTest(kind=bad.kind), self.assertRaises(DomainVerificationError):
                self.activate(bad)
        with self.assertRaises(DomainVerificationError):
            self.activate({"kind": "owner_step_up"})
        self.assertNotActivated()

    def test_authorization_is_bound_to_store_hostname_and_actor(self):
        for label, bad in (
            ("hostname", self.auth(hostname="other.example.com")),
            ("store", self.auth(store_public_id=str(self.other_store.public_id))),
            ("actor", self.auth(actor_id=self.other_user.pk)),
            ("no actor", self.auth(actor_id=None)),
        ):
            with self.subTest(label), self.assertRaises(DomainVerificationError):
                self.activate(bad)
        self.assertNotActivated()

    def test_state_is_re_read_under_lock_not_taken_from_the_callers_stale_object(self):
        stale = StoreDomain.objects.get(pk=self.domain.pk)  # looks verified, active, not retired
        cases = {
            "retired": lambda: StoreDomain.objects.filter(pk=stale.pk).update(retired_at=timezone.now()),
            "unverified": lambda: StoreDomain.objects.filter(pk=stale.pk).update(verification_status=V.FAILED, verified_at=None),
            "readiness lost": lambda: StoreDomain.objects.filter(pk=stale.pk).update(tls_status=StoreDomain.TlsStatus.NOT_READY),
            "readiness expired": lambda: StoreDomain.objects.filter(pk=stale.pk).update(tls_checked_at=timezone.now() - timedelta(days=1)),
        }
        original = StoreDomain.objects.values().get(pk=stale.pk)
        for label, mutate in cases.items():
            with self.subTest(label):
                StoreDomain.objects.filter(pk=stale.pk).update(
                    retired_at=None, verification_status=V.VERIFIED, verified_at=original["verified_at"],
                    tls_status=StoreDomain.TlsStatus.READY, tls_checked_at=timezone.now(),
                )
                mutate()
                with self.assertRaises(DomainVerificationError):
                    self.activate(self.auth(), domain=stale)
                self.assertFalse(StoreDomain.objects.get(pk=stale.pk).is_primary)
        for status in (Store.Status.SUSPENDED, Store.Status.CLOSED):
            with self.subTest(status):
                StoreDomain.objects.filter(pk=stale.pk).update(
                    retired_at=None, verification_status=V.VERIFIED, verified_at=original["verified_at"],
                    tls_status=StoreDomain.TlsStatus.READY, tls_checked_at=timezone.now(),
                )
                Store.objects.filter(pk=self.store.pk).update(status=status)
                with self.assertRaises(DomainVerificationError):
                    self.activate(self.auth(), domain=stale)
        Store.objects.filter(pk=self.store.pk).update(status=Store.Status.ACTIVE)
        self.assertNotActivated()

    def test_a_domain_of_another_store_cannot_be_activated_with_a_valid_looking_authorization(self):
        foreign = _ready(add_domain(self.other_store, "foreign.example.com"))
        with self.assertRaises(DomainVerificationError):
            activate_custom_domain(
                store=self.store, domain=foreign, actor=self.user,
                authorization=self.auth(hostname="foreign.example.com"),
            )
        foreign.refresh_from_db()
        self.assertFalse(foreign.is_primary)

    def test_success_for_both_human_kinds_records_who_authorized(self):
        self.activate(self.auth(reference="step-up"))
        self.domain.refresh_from_db()
        self.assertTrue(self.domain.is_primary)
        entry = AuditLogEntry.objects.filter(store=self.store, action_code="store.custom_domain_activated").latest("pk")
        self.assertIn("owner_step_up", entry.after_summary)
        self.assertIn("step-up", entry.after_summary)
        StoreDomain.objects.filter(pk=self.domain.pk).update(is_primary=False)
        self.activate(self.auth(kind="platform_staff"))
        self.assertEqual(StoreDomain.objects.filter(store=self.store, is_primary=True).count(), 1)

    def test_repeated_activation_is_idempotent_and_keeps_exactly_one_primary(self):
        self.activate(self.auth())
        self.activate(self.auth())
        self.assertEqual(list(StoreDomain.objects.filter(store=self.store, is_primary=True).values_list("hostname", flat=True)), ["shop.example.com"])

    def test_activation_never_queues_edge_work(self):
        self.activate(self.auth())
        self.assertEqual(DomainOperation.objects.count(), 0)


@override_settings(
    ALLOWED_HOSTS=["testserver", LEGACY_HOST, "www." + LEGACY_HOST], RASTISI_ADMIN_DOMAIN_SUFFIX="rastisi.ir",
    RASTISI_CUSTOM_DOMAIN_A_TARGETS=("203.0.113.10",),
)
class ThermCoPatternAdoptionTests(TestCase):
    def setUp(self):
        self.store = make_store("thermco-like")
        self.primary = _ready(add_domain(self.store, LEGACY_HOST, primary=True))  # hand-provisioned, no infrastructure row
        self.alias = _ready(add_domain(self.store, "www." + LEGACY_HOST, primary=False))  # operational alias, never activated
        self.never = add_domain(self.store, "idle.example.com", primary=False)
        self.waiting = add_domain(self.store, "waiting.example.com", verified=False)
        self.retired = add_domain(self.store, "old.example.com", primary=False, retired_at=timezone.now())

    def classes(self):
        return {f.hostname: f.classification for f in recon.reconcile() if f.store_slug.startswith("thermco")}

    def snapshot(self):
        return (
            list(StoreDomain.objects.order_by("pk").values()), list(Store.objects.order_by("pk").values()),
            DomainInfrastructure.objects.count(), DomainOperation.objects.count(), AuditLogEntry.objects.count(),
        )

    def test_classification_matrix(self):
        self.assertEqual(self.classes(), {
            LEGACY_HOST: recon.ACTIVE_PRIMARY, "www." + LEGACY_HOST: recon.LEGACY_OPERATIONAL, "idle.example.com": recon.VERIFIED_NEVER_ACTIVATED,
            "waiting.example.com": recon.AWAITING_OWNERSHIP, "old.example.com": recon.RETIRED,
        })

    def test_inconsistent_records_are_reported_as_invalid_or_review(self):
        bad_store = make_store("thermco-bad")
        bad = add_domain(bad_store, "bad.example.com", verified=False)
        StoreDomain.objects.filter(pk=bad.pk).update(is_primary=True)  # primary but never verified
        suspended = make_store("thermco-susp")
        sd = _ready(add_domain(suspended, "susp.example.com", primary=True))
        Store.objects.filter(pk=suspended.pk).update(status=Store.Status.SUSPENDED)
        self.assertEqual(self.classes()["bad.example.com"], recon.INVALID)
        self.assertEqual(self.classes()["susp.example.com"], recon.REVIEW)
        self.assertTrue(sd.pk)

    def test_reconciliation_is_read_only_deterministic_and_never_touches_the_edge(self):
        before = self.snapshot()
        with mock.patch.object(edge_spool, "submit_job", side_effect=AssertionError("edge touched")):
            first = [f.as_dict() for f in recon.reconcile()]
            second = [f.as_dict() for f in recon.reconcile()]
            out = io.StringIO()
            call_command("reconcile_custom_domains", "--json", stdout=out)
        self.assertEqual(first, second)
        self.assertEqual(self.snapshot(), before)
        data = json.loads(out.getvalue())
        self.assertGreaterEqual(data["summary"][recon.ACTIVE_PRIMARY], 1)
        thermco = next(d for d in data["domains"] if d["hostname"] == LEGACY_HOST)
        self.assertTrue(thermco["statically_allowed"])
        self.assertFalse(thermco["adopted"])

    def test_adoption_is_dry_run_unless_applied_and_never_promotes_retires_or_issues(self):
        before = self.snapshot()
        out = io.StringIO()
        call_command("reconcile_custom_domains", "--adopt", "www." + LEGACY_HOST, stdout=out)
        self.assertIn("dry run", out.getvalue())
        self.assertEqual(self.snapshot(), before)

        with mock.patch.object(edge_spool, "submit_job", side_effect=AssertionError("edge touched")):
            call_command("reconcile_custom_domains", "--adopt", "www." + LEGACY_HOST, "--note", "reviewed", "--apply", stdout=io.StringIO())
        self.alias.refresh_from_db()
        self.primary.refresh_from_db()
        infra = DomainInfrastructure.objects.get(domain=self.alias)
        self.assertEqual((infra.state, infra.manual_config_detected, infra.adoption_note), (DomainInfrastructure.State.NOT_PROVISIONED, True, "reviewed"))
        self.assertIsNotNone(infra.adopted_at)
        self.assertFalse(self.alias.is_primary)   # never promoted
        self.assertTrue(self.primary.is_primary)  # existing primary untouched
        self.assertIsNone(self.alias.retired_at)  # never retired
        self.assertEqual(DomainOperation.objects.count(), 0)
        self.assertEqual(infra.certificate_fingerprint_sha256, "")  # no certificate work
        self.assertTrue(AuditLogEntry.objects.filter(action_code="store.custom_domain_adopted").exists())

    def test_adoption_is_idempotent_and_reversible(self):
        for _ in range(2):
            recon.adopt(domain=self.alias, note="n")
        self.assertEqual(AuditLogEntry.objects.filter(action_code="store.custom_domain_adopted").count(), 1)
        self.assertTrue(recon.unadopt(domain=self.alias))
        self.assertFalse(recon.unadopt(domain=self.alias))
        self.assertIsNone(DomainInfrastructure.objects.get(domain=self.alias).adopted_at)
        self.assertEqual(self.classes()["www." + LEGACY_HOST], recon.LEGACY_OPERATIONAL)

    def test_only_active_or_legacy_operational_domains_can_be_adopted(self):
        for domain in (self.never, self.waiting, self.retired):
            with self.subTest(domain.hostname), self.assertRaises(recon.AdoptionError):
                recon.adopt(domain=domain, note="")
        with self.assertRaises(CommandError):
            call_command("reconcile_custom_domains", "--adopt", "idle.example.com", "--apply", stdout=io.StringIO())
        with self.assertRaises(CommandError):
            call_command("reconcile_custom_domains", "--adopt", "nosuch.example.com", "--apply", stdout=io.StringIO())
        with self.assertRaises(CommandError):
            call_command("reconcile_custom_domains", "--adopt", "a.example.com", "--unadopt", "b.example.com", stdout=io.StringIO())

    def test_existing_primary_keeps_serving_in_every_rollout_stage(self):
        stages = (
            dict(RASTISI_DYNAMIC_HOST_ADMISSION_ENABLED=False),
            dict(RASTISI_DYNAMIC_HOST_ADMISSION_ENABLED=True),
            dict(RASTISI_DYNAMIC_HOST_ADMISSION_ENABLED=True, RASTISI_ENFORCE_ACTIVATION_FOR_STATIC_CUSTOM_HOSTS=True),
        )
        for stage in stages:
            with self.subTest(stage), override_settings(**stage):
                response = sitemap(self.client, LEGACY_HOST)
                self.assertEqual(response.status_code, 200)
                self.assertIn("product-thermco-like", response.content.decode())
                with override_settings(DEBUG=False):
                    self.assertEqual(resolve_storefront_url_for_store(self.store), f"https://{LEGACY_HOST}/")
                self.assertEqual(self.client.get("/admin-portal/", HTTP_HOST=LEGACY_HOST).status_code, 404)  # admin never on a storefront host
                admin_host = f"{self.store.admin_subdomain}.rastisi.ir"
                with override_settings(ALLOWED_HOSTS=["testserver", LEGACY_HOST, ".rastisi.ir"]):
                    self.assertNotEqual(self.client.get("/admin-portal/", HTTP_HOST=admin_host).status_code, 400)

    def test_unactivated_legacy_alias_is_held_in_strict_mode_until_adopted(self):
        strict = dict(RASTISI_DYNAMIC_HOST_ADMISSION_ENABLED=True, RASTISI_ENFORCE_ACTIVATION_FOR_STATIC_CUSTOM_HOSTS=True)
        alias = "www." + LEGACY_HOST
        with override_settings(**strict):
            self.assertEqual(sitemap(self.client, alias).status_code, 503)
            recon.adopt(domain=self.alias, note="reviewed")
            self.assertEqual(sitemap(self.client, alias).status_code, 200)
            recon.unadopt(domain=self.alias)
            self.assertEqual(sitemap(self.client, alias).status_code, 503)
        with override_settings(RASTISI_DYNAMIC_HOST_ADMISSION_ENABLED=True):
            self.assertEqual(sitemap(self.client, alias).status_code, 200)  # default rollout: behaviour unchanged

    def test_existing_data_is_unchanged_by_the_whole_exercise(self):
        before = self.snapshot()
        call_command("reconcile_custom_domains", stdout=io.StringIO())
        call_command("reconcile_custom_domains", "--json", stdout=io.StringIO())
        self.assertEqual(self.snapshot(), before)
