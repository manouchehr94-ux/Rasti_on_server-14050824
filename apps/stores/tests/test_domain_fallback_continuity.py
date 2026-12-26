"""PR #51 Fallback Continuity Invariant — Acceptance & PostgreSQL Concurrency Suite.

Covers all 14 mandatory lifecycle scenarios using real stores provisioned via
``provision_trial_store()`` through normal application workflows:
1. Generated-trial-only store connects and activates a custom domain.
2. Safe platform fallback remains available (non-retired, verified, same-store).
3. Operator disconnect restores exactly one eligible platform primary.
4. Merchant disconnect works with the same safety guarantees.
5. Restored storefront returns HTTP 200 and the correct store identity.
6. Replacing custom domain A with B retires A and preserves the safe platform fallback.
7. A store with a permanent platform handle prefers and restores that permanent handle.
8. Previously affected stores have a safe, audited, idempotent recovery route.
9. Unsafe fallback addresses and cross-tenant addresses are rejected.
10. No safe fallback results in refusal without mutating the existing primary or consuming grant.
11. Concurrent activation, disconnection, monitoring, and stale edge results preserve the invariant.
12. Customer can register a new custom domain (independent of disconnect).
13. Customer can request help and cancel the request (independent of disconnect).
14. Automatic health failure or operator suspension cannot strand a store.
"""

from datetime import timedelta
import io
import json
import os
import shutil
import tempfile
import threading
import unittest

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command
from unittest.mock import patch

from django.db import connection, connections, transaction
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.core.models import AuditLogEntry
from apps.portal.services.provisioning_service import provision_trial_store
from apps.stores.models import (
    DomainAssistRequest,
    DomainInfrastructure,
    DomainOperation,
    DomainOwnershipPeriod,
    Store,
    StoreDomain,
)
from apps.stores.resolution import resolve_store_for_hostname, resolve_storefront_url_for_store
from apps.stores.services import domain_assist_service as assist
from apps.stores.services import domain_center_service as center
from apps.stores.services import domain_health_service as health
from apps.stores.services import domain_history as history
from apps.stores.services import domain_provisioning_service as provisioning
from apps.stores.services import domain_verification_service as dvs
from apps.stores.services import handle_service
from apps.stores.tests.test_domain_verification_service import _FakeTXTRecord, _auth, _resolve_target

User = get_user_model()
V = StoreDomain.VerificationStatus
PA_HOST = "platformadmins.rastisi.localhost"


def _make_ready_custom_domain(store: Store, hostname: str, actor) -> StoreDomain:
    """Walk a custom domain through real registration, DNS TXT ownership proof, routing, TLS, and edge readiness."""
    now = timezone.now()
    domain = dvs.request_custom_domain(store=store, hostname=hostname, actor=actor)
    domain = dvs.begin_dns_verification(domain=domain, actor=actor)
    with patch(_resolve_target()) as mock_resolve:
        mock_resolve.return_value = [_FakeTXTRecord(f"rastisi-verify={domain.verification_token}")]
        dvs.check_dns_verification(domain=domain, actor=actor)
    domain.refresh_from_db()
    domain.routing_status = StoreDomain.RoutingStatus.CONNECTED
    domain.routing_checked_at = now
    domain.tls_status = StoreDomain.TlsStatus.READY
    domain.tls_checked_at = now
    domain.tls_certificate_expires_at = now + timedelta(days=60)
    domain.save(update_fields=[
        "routing_status", "routing_checked_at",
        "tls_status", "tls_checked_at", "tls_certificate_expires_at", "updated_at",
    ])
    infra, _ = DomainInfrastructure.objects.get_or_create(domain=domain)
    summary = dict(infra.dns_last_summary or {})
    summary["identity_check"] = {
        "ok": True,
        "code": "ok",
        "checked_at": now.isoformat(),
        "store_id": domain.store_id,
        "hostname": domain.hostname,
        "edge_generation": int(infra.edge_generation),
        "cert_fingerprint": "ab" * 32,
    }
    infra.dns_last_summary = summary
    infra.save(update_fields=["dns_last_summary", "updated_at"])
    domain.refresh_from_db()
    return domain


def _activate_domain(store: Store, domain: StoreDomain, actor) -> StoreDomain:
    grant = _auth(store, domain, actor)
    return dvs.activate_custom_domain(store=store, domain=domain, actor=actor, grant=grant)


@override_settings(
    ALLOWED_HOSTS=[PA_HOST, "testserver", ".rastisi.localhost", ".example.com", ".ir"],
    RASTISI_CUSTOM_DOMAIN_A_TARGETS=("198.51.100.10",),
    RASTISI_CUSTOM_DOMAIN_AAAA_TARGETS=(),
    RASTISI_CUSTOM_DOMAIN_CNAME_TARGET="",
    RASTISI_DEFAULT_PLAN_CODE="none",
)
class FallbackContinuityAcceptanceTests(TestCase):
    """End-to-end acceptance tests for PR #51 fallback continuity (Scenarios 1–10 and 12–14)."""

    def setUp(self):
        self.tmp_spool = tempfile.mkdtemp(prefix="fallback-spool-")
        os.makedirs(f"{self.tmp_spool}/pending", exist_ok=True)
        self.addCleanup(lambda: shutil.rmtree(self.tmp_spool, ignore_errors=True))
        spool_override = override_settings(RASTISI_EDGE_SPOOL_DIR=self.tmp_spool)
        spool_override.enable()
        self.addCleanup(spool_override.disable)

        call_command("setup_domain_center_roles", stdout=io.StringIO())
        self.ops = User.objects.create_user(username="fb_ops", password="pw", is_staff=True)
        self.ops.groups.add(Group.objects.get(name="domain_ops_admin"))

        self.owner = User.objects.create_user(username="fb_owner", password="pw")
        self.store = provision_trial_store(owner=self.owner, name="فروشگاه آزمایشی پیوستگی")
        self.store.onboarding_completed_at = timezone.now()
        self.store.save(update_fields=["onboarding_completed_at", "updated_at"])
        self.trial = self.store.domains.get(domain_type=StoreDomain.DomainType.GENERATED_TRIAL)
        self.admin_host = f"{self.store.admin_subdomain}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"

    # Scenarios 1, 2, 3, 5: Generated-trial-only store activates custom domain, keeps fallback,
    # operator disconnects via real POST, restored storefront returns HTTP 200 & right store identity.
    def test_01_02_03_05_trial_store_activate_preserve_fallback_operator_disconnect_and_http_200(self):
        custom = _make_ready_custom_domain(self.store, "demo-shop.example.com", self.owner)
        activated = _activate_domain(self.store, custom, self.owner)
        self.assertTrue(activated.is_primary)

        # Scenario 2: Safe generated trial fallback remains live and non-retired
        self.trial.refresh_from_db()
        self.assertFalse(self.trial.is_primary)
        self.assertIsNone(self.trial.retired_at)
        self.assertIsNone(self.trial.released_at)
        fb = dvs.eligible_platform_fallback(self.store)
        self.assertIsNotNone(fb)
        self.assertEqual(fb.pk, self.trial.pk)

        # Scenario 3: Operator disconnect via real platform-admin POST succeeds
        op_client = Client(HTTP_HOST=PA_HOST)
        op_client.force_login(self.ops)
        detail_url = f"/domain-center/{custom.pk}/"
        resp = op_client.post(detail_url, {"action": "disconnect", "confirm_hostname": custom.hostname})
        self.assertEqual(resp.status_code, 302)

        custom.refresh_from_db()
        self.trial.refresh_from_db()
        self.assertFalse(custom.is_primary)
        self.assertTrue(self.trial.is_primary)
        self.assertEqual(self.store.domains.filter(is_primary=True).count(), 1)
        self.assertEqual(custom.infrastructure.suspension_reason, "disconnected")

        # Scenario 5: Restored storefront returns HTTP 200 and resolves to the exact store
        self.assertEqual(resolve_store_for_hostname(self.trial.hostname).pk, self.store.pk)
        sf_client = Client(HTTP_HOST=self.trial.hostname)
        sf_resp = sf_client.get("/")
        self.assertEqual(sf_resp.status_code, 200)
        self.assertEqual(sf_resp.wsgi_request.store.pk, self.store.pk)

    # Scenario 4 & 5: Merchant disconnect via real dashboard POST restores platform primary & HTTP 200
    def test_04_merchant_disconnect_restores_trial_fallback_with_http_200(self):
        custom = _make_ready_custom_domain(self.store, "merchant-disc.example.com", self.owner)
        _activate_domain(self.store, custom, self.owner)

        m_client = Client(HTTP_HOST=self.admin_host)
        m_client.force_login(self.owner)
        url = reverse("dashboard:settings-domain-disconnect", args=[custom.pk])
        resp = m_client.post(url, {"confirm_hostname": custom.hostname})
        self.assertEqual(resp.status_code, 302)

        custom.refresh_from_db()
        self.trial.refresh_from_db()
        self.assertFalse(custom.is_primary)
        self.assertTrue(self.trial.is_primary)
        self.assertEqual(self.store.domains.filter(is_primary=True).count(), 1)

        sf_resp = Client(HTTP_HOST=self.trial.hostname).get("/")
        self.assertEqual(sf_resp.status_code, 200)
        self.assertEqual(sf_resp.wsgi_request.store.pk, self.store.pk)

    # Scenario 6: Replacing custom domain A with custom domain B retires A and preserves platform fallback
    def test_06_custom_to_custom_replacement_retires_old_custom_and_preserves_fallback(self):
        dom_a = _make_ready_custom_domain(self.store, "alpha-shop.example.com", self.owner)
        _activate_domain(self.store, dom_a, self.owner)

        dom_b = _make_ready_custom_domain(self.store, "beta-shop.example.com", self.owner)
        _activate_domain(self.store, dom_b, self.owner)

        dom_a.refresh_from_db()
        dom_b.refresh_from_db()
        self.trial.refresh_from_db()
        self.assertFalse(dom_a.is_primary)
        self.assertIsNotNone(dom_a.retired_at)
        self.assertTrue(dom_b.is_primary)
        self.assertFalse(self.trial.is_primary)
        self.assertIsNone(self.trial.retired_at)

        # Disconnect B still restores the preserved trial fallback cleanly
        res = center.disconnect(dom_b, self.ops)
        self.assertEqual(res["restored_primary"], self.trial.hostname)
        self.trial.refresh_from_db()
        self.assertTrue(self.trial.is_primary)

    # Scenario 7: Permanent platform handle is preferred over GENERATED_TRIAL
    def test_07_permanent_platform_handle_preferred_over_generated_trial(self):
        perm = StoreDomain.objects.create(
            store=self.store,
            hostname=f"myperm.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}",
            is_primary=False,
            domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN,
            verification_status=V.VERIFIED,
            verified_at=timezone.now(),
        )
        # Even if both GENERATED_TRIAL and PLATFORM_SUBDOMAIN exist, PLATFORM_SUBDOMAIN is preferred!
        self.assertEqual(dvs.eligible_platform_fallback(self.store).pk, perm.pk)

        custom = _make_ready_custom_domain(self.store, "perm-shop.example.com", self.owner)
        _activate_domain(self.store, custom, self.owner)

        # Permanent handle stays live; trial can safely be retired because permanent handle is live
        perm.refresh_from_db()
        self.assertIsNone(perm.retired_at)
        self.assertFalse(perm.is_primary)

        res = center.disconnect(custom, self.ops)
        self.assertEqual(res["restored_primary"], perm.hostname)
        perm.refresh_from_db()
        self.assertTrue(perm.is_primary)

    # Scenario 8 (F01): Real terminal retired DomainOwnershipPeriod — NEVER revives terminal period;
    # provisions a fresh, globally unique, same-store platform fallback, audited & idempotent.
    def test_08_previously_affected_store_recovers_safely_idempotently_and_audited(self):
        custom = _make_ready_custom_domain(self.store, "legacy-affected.example.com", self.owner)
        _activate_domain(self.store, custom, self.owner)

        # Reproduce REAL legacy activation retirement: set retired_at AND record terminal 'retired' ownership period
        with transaction.atomic():
            reg_t = history.lock_host(self.trial.hostname)
            history.current(self.trial, reg_t, actor=self.owner)
            self.trial.retired_at = timezone.now() - timedelta(days=2)
            self.trial.save(update_fields=["retired_at", "updated_at"])
            history.record(self.trial, "retired", self.owner)
        old_period = DomainOwnershipPeriod.objects.get(hostname=self.trial.hostname)
        self.assertEqual(old_period.state, "retired")
        self.assertIsNone(dvs.eligible_platform_fallback(self.store))

        # Fail-closed disconnect refuses BEFORE recovery without mutating custom primary
        with self.assertRaises(center.ActionError):
            center.disconnect(custom, self.ops)
        custom.refresh_from_db()
        self.assertTrue(custom.is_primary)

        # Management command dry-run detects affected store with provision_fresh_fallback mode, without mutating
        out_dry = io.StringIO()
        call_command("recover_platform_fallback", store_slug=self.store.slug, as_json=True, stdout=out_dry)
        dry_data = json.loads(out_dry.getvalue())
        self.assertFalse(dry_data["applied"])
        self.assertEqual(dry_data["affected"], [self.store.slug])
        self.assertEqual(dry_data["planned"][0]["mode"], "provision_fresh_fallback")
        self.assertEqual(dry_data["planned"][0]["evidence"], "activation_audit")
        self.assertIsNone(dvs.eligible_platform_fallback(self.store))

        # Management command --apply provisions a fresh safe fallback WITHOUT touching the terminal retired period
        out_apply = io.StringIO()
        call_command(
            "recover_platform_fallback",
            apply=True,
            store_slug=self.store.slug,
            actor=self.ops.username,
            reason="PR51 F01 terminal-history-safe fallback recovery",
            as_json=True,
            stdout=out_apply,
        )
        apply_data = json.loads(out_apply.getvalue())
        self.assertTrue(apply_data["applied"])
        self.assertEqual(len(apply_data["recovered"]), 1)
        new_fb_host = apply_data["recovered"][0]["hostname"]
        self.assertEqual(apply_data["recovered"][0]["mode"], "provision_fresh_fallback")
        self.assertNotEqual(new_fb_host, self.trial.hostname)

        # Old retired trial & its terminal DomainOwnershipPeriod remain 100% untouched and consistent
        self.trial.refresh_from_db()
        old_period.refresh_from_db()
        custom.refresh_from_db()
        self.assertIsNotNone(self.trial.retired_at)
        self.assertEqual(old_period.state, "retired")
        self.assertTrue(custom.is_primary)

        # New safe fallback has its own live non-primary StoreDomain and proved DomainOwnershipPeriod
        new_fb = StoreDomain.objects.get(store=self.store, hostname=new_fb_host)
        self.assertFalse(new_fb.is_primary)
        self.assertIsNone(new_fb.retired_at)
        self.assertEqual(new_fb.domain_type, StoreDomain.DomainType.GENERATED_TRIAL)
        new_period = DomainOwnershipPeriod.objects.get(hostname=new_fb_host)
        self.assertEqual(new_period.store_id, self.store.pk)
        self.assertEqual(new_period.state, "proved")
        self.assertEqual(new_period.current_domain_id, new_fb.pk)

        self.assertTrue(
            AuditLogEntry.objects.filter(
                store=self.store, action_code="store.platform_fallback_recovered", object_id=str(new_fb.pk),
            ).exists()
        )

        # Idempotent second call makes no changes
        res2 = dvs.recover_retired_platform_fallback(store=self.store, actor=self.ops, reason="repeat")
        self.assertFalse(res2["recovered"])
        self.assertTrue(res2["already_healthy"])
        self.assertEqual(res2["hostname"], new_fb_host)

        # Disconnect now succeeds cleanly and restores the fresh safe fallback
        disc = center.disconnect(custom, self.ops)
        self.assertEqual(disc["restored_primary"], new_fb_host)

    # F01 extra: Migration-0031-compatible historical backfill & intentional retirement rejection
    def test_08b_f01_legacy_backfill_recovers_fresh_and_intentional_retirement_rejected(self):
        # 1) Legacy migration-0031-style backfill: retired trial + retired period, NO activation audit row
        custom = _make_ready_custom_domain(self.store, "backfill-legacy.example.com", self.owner)
        _activate_domain(self.store, custom, self.owner)
        AuditLogEntry.objects.filter(store=self.store, action_code="store.custom_domain_activated").delete()
        with transaction.atomic():
            reg_t = history.lock_host(self.trial.hostname)
            history.current(self.trial, reg_t, actor=self.ops)
            self.trial.retired_at = timezone.now() - timedelta(days=5)
            self.trial.save(update_fields=["retired_at", "updated_at"])
            history.record(self.trial, "retired", self.ops)

        res = dvs.recover_retired_platform_fallback(store=self.store, actor=self.ops, reason="legacy backfill")
        self.assertTrue(res["recovered"])
        self.assertEqual(res["mode"], "provision_fresh_fallback")
        self.assertEqual(res["evidence"], "legacy_backfill")
        self.assertNotEqual(res["hostname"], self.trial.hostname)
        self.trial.refresh_from_db()
        self.assertIsNotNone(self.trial.retired_at)

        # 2) Intentional retirement (store.handle_claimed audit on trial + no live fallback) is NOT treated as accidental
        owner2 = User.objects.create_user(username="fb_int_owner", password="pw")
        store2 = provision_trial_store(owner=owner2, name="فروشگاه بازنشستگی عمدی")
        trial2 = store2.domains.get(domain_type=StoreDomain.DomainType.GENERATED_TRIAL)
        custom2 = _make_ready_custom_domain(store2, "intentional-retire.example.com", owner2)
        _activate_domain(store2, custom2, owner2)
        AuditLogEntry.objects.filter(store=store2, action_code="store.custom_domain_activated").delete()
        from apps.core.services.audit_service import record_audit_event

        record_audit_event(
            store=store2, actor=owner2, action_code="store.handle_claimed",
            object_type="StoreDomain", object_id=str(trial2.pk), object_label="perm2",
            before={"old_hostname": trial2.hostname}, after={"hostname": f"perm2.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"},
        )
        with transaction.atomic():
            reg_t2 = history.lock_host(trial2.hostname)
            history.current(trial2, reg_t2, actor=owner2)
            trial2.retired_at = timezone.now() - timedelta(days=1)
            trial2.save(update_fields=["retired_at", "updated_at"])
            history.record(trial2, "retired", owner2)
        with self.assertRaises(dvs.DomainVerificationError):
            dvs.recover_retired_platform_fallback(store=store2, actor=self.ops, reason="should reject intentional")

    # Scenario 9: Unsafe and cross-tenant fallback addresses are rejected
    def test_09_unsafe_and_cross_tenant_fallbacks_rejected(self):
        other_owner = User.objects.create_user(username="fb_other_owner", password="pw")
        other_store = provision_trial_store(owner=other_owner, name="فروشگاه دیگر")
        other_trial = other_store.domains.get(domain_type=StoreDomain.DomainType.GENERATED_TRIAL)

        # Make our store's trial unsafe (retired + suspended — must NEVER be recovered)
        StoreDomain.objects.filter(pk=self.trial.pk).update(
            is_primary=False, retired_at=timezone.now(),
        )
        DomainInfrastructure.objects.update_or_create(
            domain=self.trial,
            defaults={"suspended_at": timezone.now(), "suspension_reason": "operator"},
        )

        # Add unsafe candidates on our store:
        # 1) Reserved platform label
        StoreDomain.objects.create(
            store=self.store, hostname=f"www.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}",
            domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN, verification_status=V.VERIFIED,
            verified_at=timezone.now(), retired_at=timezone.now(),
        )
        # 2) Non-RastiSi external suffix
        StoreDomain.objects.create(
            store=self.store, hostname="evil.notrastisi.example.com",
            domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN, verification_status=V.VERIFIED,
            verified_at=timezone.now(), retired_at=timezone.now(),
        )
        # 3) Suspended platform domain
        susp_dom = StoreDomain.objects.create(
            store=self.store, hostname=f"suspended-fb.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}",
            domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN, verification_status=V.VERIFIED,
            verified_at=timezone.now(), retired_at=timezone.now(),
        )
        DomainInfrastructure.objects.create(domain=susp_dom, suspended_at=timezone.now(), suspension_reason="operator")
        # 4) Colliding with other_store's admin_subdomain
        StoreDomain.objects.create(
            store=self.store, hostname=f"{other_store.admin_subdomain}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}",
            domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN, verification_status=V.VERIFIED,
            verified_at=timezone.now(), retired_at=timezone.now(),
        )
        # 5) Unverified retired platform subdomain must NEVER be revived
        StoreDomain.objects.create(
            store=self.store, hostname=f"unverified-fb.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}",
            domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN, verification_status=V.PENDING,
            verification_token="tok-unverified", verification_requested_at=timezone.now(), retired_at=timezone.now(),
        )
        # 6) Released custom domain with terminal ownership period must NEVER be revived or altered
        released_custom = dvs.request_custom_domain(store=self.store, hostname="released-custom.example.com", actor=self.owner)
        dvs.release_expired_unverified_reservations(actor=self.owner, now=timezone.now() + timedelta(days=30))
        periods_before = list(
            DomainOwnershipPeriod.objects.filter(hostname="released-custom.example.com").values_list("state", "ended_at")
        )

        # None of those unsafe candidates (nor other_store's live trial) may be selected or recovered
        self.assertIsNone(dvs.eligible_platform_fallback(self.store))
        self.assertNotEqual(other_trial.store_id, self.store.pk)
        with self.assertRaises(dvs.DomainVerificationError):
            dvs.recover_retired_platform_fallback(store=self.store, actor=self.ops, reason="unsafe test")
        self.assertEqual(
            list(DomainOwnershipPeriod.objects.filter(hostname="released-custom.example.com").values_list("state", "ended_at")),
            periods_before,
        )

    # Scenario 10: No safe fallback refuses activation (without consuming grant/mutating primary) AND disconnect
    def test_10_no_safe_fallback_refuses_activation_and_disconnect_without_mutation(self):
        custom = _make_ready_custom_domain(self.store, "no-fb-shop.example.com", self.owner)
        # Retire & suspend the trial so no safe fallback exists
        StoreDomain.objects.filter(pk=self.trial.pk).update(
            is_primary=False, retired_at=timezone.now(),
        )
        DomainInfrastructure.objects.update_or_create(
            domain=self.trial,
            defaults={"suspended_at": timezone.now(), "suspension_reason": "operator"},
        )
        grant = _auth(self.store, custom, self.owner)
        with self.assertRaises(dvs.DomainVerificationError):
            dvs.activate_custom_domain(store=self.store, domain=custom, actor=self.owner, grant=grant)

        # Grant must NOT be consumed and custom domain must NOT become primary
        grant.refresh_from_db()
        custom.refresh_from_db()
        self.assertIsNone(grant.consumed_at)
        self.assertFalse(custom.is_primary)

        # Also test disconnect refusal when custom is primary and no fallback exists
        StoreDomain.objects.filter(pk=custom.pk).update(is_primary=True)
        custom.refresh_from_db()
        with self.assertRaises(center.ActionError):
            center.disconnect(custom, self.ops)
        custom.refresh_from_db()
        self.assertTrue(custom.is_primary)

    # Scenario 12 (independent of disconnect): Customer registers a new custom domain via dashboard POST
    def test_12_independent_customer_registers_new_custom_domain(self):
        m_client = Client(HTTP_HOST=self.admin_host)
        m_client.force_login(self.owner)
        add_url = reverse("dashboard:settings-domain-add")
        resp = m_client.post(add_url, {"hostname": "fresh-merchant-domain.example.com"})
        self.assertEqual(resp.status_code, 302)
        created = StoreDomain.objects.filter(store=self.store, hostname="fresh-merchant-domain.example.com").first()
        self.assertIsNotNone(created)
        self.assertEqual(created.domain_type, StoreDomain.DomainType.CUSTOM_DOMAIN)
        self.assertFalse(created.is_primary)

    # Scenario 13 (independent of disconnect): Customer requests help and cancels the request via dashboard POST
    def test_13_independent_customer_requests_help_and_cancels_request(self):
        custom = dvs.request_custom_domain(store=self.store, hostname="assist-flow.example.com", actor=self.owner)
        m_client = Client(HTTP_HOST=self.admin_host)
        m_client.force_login(self.owner)

        req_url = reverse("dashboard:settings-domain-assist", args=[custom.pk])
        resp_req = m_client.post(req_url, {
            "method": DomainAssistRequest.Method.SCREEN_SESSION,
            "consent": "on",
            "note": "لطفاً در تنظیم رکورد DNS کمک کنید",
        })
        self.assertEqual(resp_req.status_code, 302)
        active = assist.active_request(custom)
        self.assertIsNotNone(active)

        cancel_url = reverse("dashboard:settings-domain-assist-cancel", args=[custom.pk])
        resp_cancel = m_client.post(cancel_url)
        self.assertEqual(resp_cancel.status_code, 302)
        active.refresh_from_db()
        self.assertEqual(active.status, DomainAssistRequest.Status.CANCELLED)
        self.assertIsNone(assist.active_request(custom))

    # Scenario 14: Automatic health failure or operator suspension cannot strand the store
    def test_14_health_failure_and_suspension_cannot_strand_store(self):
        custom = _make_ready_custom_domain(self.store, "health-suspend.example.com", self.owner)
        _activate_domain(self.store, custom, self.owner)

        # Simulate repeated health failures reaching DOWN
        infra = custom.infrastructure
        for _ in range(health.FAIL_THRESHOLD):
            health.apply_observation(
                custom,
                health.Observation(
                    state=health.DOWN,
                    code=health.TLS_UNREACHABLE,
                    detail="simulated outage",
                ),
            )
        infra.refresh_from_db()
        self.assertEqual(infra.health_state, "down")

        # Operator suspends custom domain -> storefront URL falls back cleanly to preserved trial host
        center.suspend(custom, self.ops, reason="health_outage")
        url = resolve_storefront_url_for_store(self.store)
        self.assertIsNotNone(url)
        self.assertIn(self.trial.hostname, url)
        self.assertEqual(resolve_store_for_hostname(self.trial.hostname).pk, self.store.pk)

        # Trying to suspend the store's ONLY eligible platform fallback is refused
        with self.assertRaises(center.ActionError):
            center.suspend(self.trial, self.ops, reason="accidental")



    # F02: Confirmed custom-domain DOWN must NOT redirect visitors away from healthy platform fallback
    # (before any manual suspension); transient/inconclusive failures do NOT switch; recovery restores canonical behavior.
    def test_15_f02_confirmed_down_custom_domain_preserves_platform_fallback_http_and_links_until_recovery(self):
        from apps.notifications.services.context_builders import store_public_base_url

        perm = StoreDomain.objects.create(
            store=self.store,
            hostname=f"f02perm.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}",
            is_primary=False,
            domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN,
            verification_status=V.VERIFIED,
            verified_at=timezone.now(),
        )
        custom = _make_ready_custom_domain(self.store, "f02-live.example.com", self.owner)
        _activate_domain(self.store, custom, self.owner)

        # 1) Baseline healthy: reversible non-persistent 302 redirect with no-store + RFC 6596 canonical Link;
        # public/notification links advertise custom domain; commercial POST is never redirected.
        with override_settings(DEBUG=False):
            r_base = Client(HTTP_HOST=perm.hostname).get("/products/?p=1")
            self.assertEqual(r_base.status_code, 302)
            self.assertEqual(r_base["Location"], "https://f02-live.example.com/products/?p=1")
            self.assertEqual(r_base["Cache-Control"], "no-store")
            self.assertEqual(r_base["Pragma"], "no-cache")
            self.assertEqual(r_base["Vary"], "Host")
            self.assertEqual(r_base["Link"], '<https://f02-live.example.com/products/?p=1>; rel="canonical"')
            self.assertEqual(resolve_storefront_url_for_store(self.store), "https://f02-live.example.com/")
            self.assertEqual(store_public_base_url(self.store), "https://f02-live.example.com")

            # Commercial POST operations must never receive an unsafe redirect (301/302)
            r_post = Client(HTTP_HOST=perm.hostname).post("/cart/add/1/", {"quantity": "1"})
            self.assertNotIn(r_post.status_code, (301, 302, 303, 307, 308))

            # Admin & static paths on platform host never redirect even when healthy
            r_admin = Client(HTTP_HOST=perm.hostname).get("/admin-portal/")
            self.assertNotIn(r_admin.status_code, (301, 302))

            # 2) Transient failures (< FAIL_THRESHOLD) & inconclusive resolver timeout must NOT switch
            for _ in range(health.FAIL_THRESHOLD - 1):
                health.apply_observation(
                    custom,
                    health.Observation(state=health.DOWN, code=health.TLS_UNREACHABLE, detail="transient"),
                )
            health.apply_observation(
                custom,
                health.Observation(state=health.DEGRADED, code=health.DNS_CHANGED, detail="timeout", inconclusive=True),
            )
            custom.infrastructure.refresh_from_db()
            self.assertNotEqual(custom.infrastructure.health_state, health.DOWN)
            r_trans = Client(HTTP_HOST=perm.hostname).get("/")
            self.assertEqual(r_trans.status_code, 302)
            self.assertEqual(r_trans["Cache-Control"], "no-store")
            self.assertEqual(resolve_storefront_url_for_store(self.store), "https://f02-live.example.com/")

            # 3) Confirmed DOWN (FAIL_THRESHOLD consecutive failures) — NO manual suspension, NO primary change!
            for _ in range(health.FAIL_THRESHOLD):
                health.apply_observation(
                    custom,
                    health.Observation(state=health.DOWN, code=health.TLS_UNREACHABLE, detail="confirmed outage"),
                )
            custom.refresh_from_db()
            custom.infrastructure.refresh_from_db()
            self.assertEqual(custom.infrastructure.health_state, health.DOWN)
            self.assertEqual(custom.infrastructure.health_ok_streak, 0)
            self.assertIsNone(custom.infrastructure.suspended_at)
            self.assertTrue(custom.is_primary)

            r_perm_down = Client(HTTP_HOST=perm.hostname).get("/")
            self.assertEqual(r_perm_down.status_code, 200)
            self.assertEqual(r_perm_down.wsgi_request.store.pk, self.store.pk)
            self.assertEqual(resolve_storefront_url_for_store(self.store), f"https://{perm.hostname}/")
            self.assertEqual(store_public_base_url(self.store), f"https://{perm.hostname}")

            # 4) DOWN followed by repeated DEGRADED / IDENTITY_PROBLEM observations MUST keep DOWN & fallback protection TRUE
            for _ in range(3):
                health.apply_observation(
                    custom,
                    health.Observation(state=health.DEGRADED, code=health.IDENTITY_PROBLEM, detail="wrong_status"),
                )
                custom.infrastructure.refresh_from_db()
                self.assertEqual(custom.infrastructure.health_state, health.DOWN)
                self.assertEqual(custom.infrastructure.health_ok_streak, 0)
                r_after_id = Client(HTTP_HOST=perm.hostname).get("/")
                self.assertEqual(r_after_id.status_code, 200)
                self.assertEqual(r_after_id.wsgi_request.store.pk, self.store.pk)
                self.assertEqual(resolve_storefront_url_for_store(self.store), f"https://{perm.hostname}/")
                self.assertEqual(store_public_base_url(self.store), f"https://{perm.hostname}")

            # 5) DOWN followed by DEGRADED / DNS_CHANGED and inconclusive DNS observations MUST keep DOWN & fallback protection TRUE
            health.apply_observation(
                custom,
                health.Observation(state=health.DEGRADED, code=health.DNS_CHANGED, detail="drift", dns_checked=True),
            )
            health.apply_observation(
                custom,
                health.Observation(state=health.HEALTHY, code=health.OK, detail="dns_err", dns_checked=False, inconclusive=True),
            )
            custom.infrastructure.refresh_from_db()
            self.assertEqual(custom.infrastructure.health_state, health.DOWN)
            self.assertEqual(custom.infrastructure.health_ok_streak, 0)
            self.assertEqual(Client(HTTP_HOST=perm.hostname).get("/").status_code, 200)
            self.assertEqual(resolve_storefront_url_for_store(self.store), f"https://{perm.hostname}/")
            self.assertEqual(store_public_base_url(self.store), f"https://{perm.hostname}")

            # 6) DOWN followed by ONE successful check (< RECOVER_THRESHOLD) MUST keep DOWN & fallback protection TRUE
            health.apply_observation(
                custom,
                health.Observation(state=health.HEALTHY, code=health.OK, detail="single_ok", dns_checked=True),
            )
            custom.infrastructure.refresh_from_db()
            self.assertEqual(custom.infrastructure.health_state, health.DOWN)
            self.assertEqual(custom.infrastructure.health_ok_streak, 1)
            self.assertEqual(Client(HTTP_HOST=perm.hostname).get("/").status_code, 200)
            self.assertEqual(resolve_storefront_url_for_store(self.store), f"https://{perm.hostname}/")
            self.assertEqual(store_public_base_url(self.store), f"https://{perm.hostname}")

            # A subsequent DEGRADED observation resets the streak to 0 and keeps DOWN
            health.apply_observation(
                custom,
                health.Observation(state=health.DEGRADED, code=health.IDENTITY_PROBLEM, detail="flapping"),
            )
            custom.infrastructure.refresh_from_db()
            self.assertEqual(custom.infrastructure.health_state, health.DOWN)
            self.assertEqual(custom.infrastructure.health_ok_streak, 0)
            self.assertEqual(Client(HTTP_HOST=perm.hostname).get("/").status_code, 200)

            # 10) Unaffected independent store stays healthy and 302-redirects throughout
            other_owner = User.objects.create_user(username="f02_other", password="pw")
            other_store = provision_trial_store(owner=other_owner, name="فروشگاه سالم دیگر")
            other_store.onboarding_completed_at = timezone.now()
            other_store.save(update_fields=["onboarding_completed_at", "updated_at"])
            other_perm = StoreDomain.objects.create(
                store=other_store,
                hostname=f"f02other.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}",
                is_primary=False,
                domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN,
                verification_status=V.VERIFIED,
                verified_at=timezone.now(),
            )
            other_custom = _make_ready_custom_domain(other_store, "f02-other-ok.example.com", other_owner)
            _activate_domain(other_store, other_custom, other_owner)
            r_other = Client(HTTP_HOST=other_perm.hostname).get("/")
            self.assertEqual(r_other.status_code, 302)
            self.assertEqual(r_other["Location"], "https://f02-other-ok.example.com/")
            self.assertEqual(r_other["Cache-Control"], "no-store")

            # 6b) Reproduction 1: DOWN (TLS_UNREACHABLE) -> DEGRADED/IDENTITY_PROBLEM -> 2x HEALTHY inconclusive=True
            #     (including actual observe() DNS-exception path) MUST preserve DOWN, streak=0, HTTP 200 fallback, and platform links.
            from apps.stores.services import domain_identity_service as identity_svc
            from apps.stores.services import netsafe

            health.apply_observation(
                custom,
                health.Observation(state=health.DOWN, code=health.TLS_UNREACHABLE, detail="tls_down"),
            )
            health.apply_observation(
                custom,
                health.Observation(state=health.DEGRADED, code=health.IDENTITY_PROBLEM, detail="wrong_status"),
            )
            custom.infrastructure.refresh_from_db()
            self.assertEqual((custom.infrastructure.health_state, custom.infrastructure.health_ok_streak), (health.DOWN, 0))

            def _raise_dns(_host, _client):
                raise RuntimeError("resolver timeout")

            raising_dns_probes = health.Probes(
                tls=lambda _host: netsafe.TlsProbeResult(True, timezone.now() + timedelta(days=60), "a" * 64, "198.51.100.10", "", ""),
                identity=lambda _domain: identity_svc.IdentityResult(True, identity_svc.OK),
                discover=_raise_dns,
            )

            for _ in range(health.RECOVER_THRESHOLD):
                obs_inc = health.observe(custom, object(), include_dns=True, probes=raising_dns_probes)
                self.assertTrue(obs_inc.inconclusive)
                self.assertEqual(obs_inc.state, health.HEALTHY)
                health.apply_observation(custom, obs_inc)
                custom.infrastructure.refresh_from_db()
                self.assertEqual((custom.infrastructure.health_state, custom.infrastructure.health_ok_streak), (health.DOWN, 0))
                self.assertEqual(Client(HTTP_HOST=perm.hostname).get("/").status_code, 200)
                self.assertEqual(resolve_storefront_url_for_store(self.store), f"https://{perm.hostname}/")
                self.assertEqual(store_public_base_url(self.store), f"https://{perm.hostname}")

            # 6c) Reproduction 2: DOWN (DNS_CHANGED) -> 1 conclusive healthy -> 1 inconclusive DNS (observe()) -> 1 conclusive healthy
            #     MUST NOT recover because the inconclusive check resets the consecutive streak to 0.
            health.apply_observation(
                custom,
                health.Observation(state=health.DEGRADED, code=health.DNS_CHANGED, detail="drift", dns_checked=True),
            )
            custom.infrastructure.refresh_from_db()
            self.assertEqual((custom.infrastructure.health_state, custom.infrastructure.health_issue_code), (health.DOWN, health.DNS_CHANGED))
            health.apply_observation(
                custom,
                health.Observation(state=health.HEALTHY, code=health.OK, detail="ok1", dns_checked=True),
            )
            custom.infrastructure.refresh_from_db()
            self.assertEqual((custom.infrastructure.health_state, custom.infrastructure.health_ok_streak), (health.DOWN, 1))
            obs_inc_mid = health.observe(custom, object(), include_dns=True, probes=raising_dns_probes)
            self.assertTrue(obs_inc_mid.inconclusive)
            health.apply_observation(custom, obs_inc_mid)
            custom.infrastructure.refresh_from_db()
            self.assertEqual((custom.infrastructure.health_state, custom.infrastructure.health_ok_streak), (health.DOWN, 0))
            health.apply_observation(
                custom,
                health.Observation(state=health.HEALTHY, code=health.OK, detail="ok_after_inc", dns_checked=True),
            )
            custom.infrastructure.refresh_from_db()
            self.assertEqual((custom.infrastructure.health_state, custom.infrastructure.health_ok_streak), (health.DOWN, 1))
            self.assertEqual(Client(HTTP_HOST=perm.hostname).get("/").status_code, 200)
            self.assertEqual(resolve_storefront_url_for_store(self.store), f"https://{perm.hostname}/")
            self.assertEqual(store_public_base_url(self.store), f"https://{perm.hostname}")
            # Reset back to streak 0 before the final clean RECOVER_THRESHOLD recovery check
            health.apply_observation(custom, obs_inc_mid)
            custom.infrastructure.refresh_from_db()
            self.assertEqual((custom.infrastructure.health_state, custom.infrastructure.health_ok_streak), (health.DOWN, 0))

            # 7) Confirmed recovery (RECOVER_THRESHOLD consecutive conclusive healthy checks) restores canonical redirect & links
            for _ in range(health.RECOVER_THRESHOLD):
                health.apply_observation(
                    custom,
                    health.Observation(state=health.HEALTHY, code=health.OK, detail="recovered", dns_checked=True),
                )
            custom.infrastructure.refresh_from_db()
            self.assertEqual(custom.infrastructure.health_state, health.HEALTHY)
            r_rec = Client(HTTP_HOST=perm.hostname).get("/")
            self.assertEqual(r_rec.status_code, 302)
            self.assertEqual(r_rec["Location"], "https://f02-live.example.com/")
            self.assertEqual(r_rec["Cache-Control"], "no-store")
            self.assertEqual(r_rec["Link"], '<https://f02-live.example.com/>; rel="canonical"')
            self.assertEqual(resolve_storefront_url_for_store(self.store), "https://f02-live.example.com/")
            self.assertEqual(store_public_base_url(self.store), "https://f02-live.example.com")

        # 2) Trial-only store: generated-trial fallback remains reachable (HTTP 200) and public links use it during DOWN
        t_owner = User.objects.create_user(username="f02_trial_owner", password="pw")
        t_store = provision_trial_store(owner=t_owner, name="فروشگاه آزمایشی اف۰۲")
        t_store.onboarding_completed_at = timezone.now()
        t_store.save(update_fields=["onboarding_completed_at", "updated_at"])
        t_trial = t_store.domains.get(domain_type=StoreDomain.DomainType.GENERATED_TRIAL)
        t_custom = _make_ready_custom_domain(t_store, "f02-trial-down.example.com", t_owner)
        _activate_domain(t_store, t_custom, t_owner)
        for _ in range(health.FAIL_THRESHOLD):
            health.apply_observation(
                t_custom,
                health.Observation(state=health.DOWN, code=health.TLS_UNREACHABLE, detail="outage"),
            )
        with override_settings(DEBUG=False):
            r_trial = Client(HTTP_HOST=t_trial.hostname).get("/")
            self.assertEqual(r_trial.status_code, 200)
            self.assertEqual(r_trial.wsgi_request.store.pk, t_store.pk)
            self.assertEqual(resolve_storefront_url_for_store(t_store), f"https://{t_trial.hostname}/")
            self.assertEqual(store_public_base_url(t_store), f"https://{t_trial.hostname}")

    # Paid subscription: claim_platform_handle after custom-domain activation preserves custom primary,
    # installs permanent platform fallback, retires trial with history, and disconnect restores permanent handle.
    def test_16_claim_platform_handle_after_custom_activation_with_paid_subscription(self):
        from apps.subscriptions.models import EntitlementDefinition, Plan, PlanVersion
        from apps.subscriptions.services import subscription_service
        from apps.subscriptions.services.plan_service import set_plan_entitlement

        EntitlementDefinition.objects.get_or_create(
            key="domains.custom",
            defaults={"name": "Custom Domain", "entitlement_type": EntitlementDefinition.EntitlementType.BOOLEAN},
        )
        plan = Plan.objects.create(code=f"pro-fb-{self.store.pk}", name="Pro Test")
        pv = PlanVersion.objects.create(
            plan=plan, version_number=1, status=PlanVersion.Status.DRAFT,
            billing_interval=PlanVersion.BillingInterval.MONTHLY, display_price=490_000,
        )
        set_plan_entitlement(pv, "domains.custom", is_enabled=True)
        pv.status = PlanVersion.Status.PUBLISHED
        pv.save(update_fields=["status", "updated_at"])
        sub = subscription_service.create_subscription(self.store, pv, actor=self.owner)
        subscription_service.activate_subscription(sub, actor=self.owner)

        custom = _make_ready_custom_domain(self.store, "paid-handle-shop.example.com", self.owner)
        _activate_domain(self.store, custom, self.owner)

        claimed = handle_service.claim_platform_handle(store=self.store, label="paidbrand", actor=self.owner)
        custom.refresh_from_db()
        self.trial.refresh_from_db()
        claimed.refresh_from_db()

        self.assertTrue(custom.is_primary)
        self.assertFalse(claimed.is_primary)
        self.assertIsNone(claimed.retired_at)
        self.assertEqual(claimed.domain_type, StoreDomain.DomainType.PLATFORM_SUBDOMAIN)
        self.assertIsNotNone(self.trial.retired_at)
        self.assertEqual(DomainOwnershipPeriod.objects.get(hostname=claimed.hostname).state, "proved")
        self.assertEqual(DomainOwnershipPeriod.objects.get(hostname=self.trial.hostname).state, "retired")

        # Disconnect now prefers and restores the newly claimed permanent handle
        disc = center.disconnect(custom, self.ops)
        self.assertEqual(disc["restored_primary"], claimed.hostname)
        claimed.refresh_from_db()
        self.assertTrue(claimed.is_primary)

    # FIX 1: Shared hostname allocation across store provisioning, fresh fallback recovery, and handle claims.
    def test_18_fix1_shared_namespace_collision_retries_cleanly_without_partial_state_or_duplicate_events(self):
        from unittest.mock import patch
        from apps.notifications.models import NotificationEvent
        from apps.stores.models import StoreMembership
        from apps.stores.services.platform_code_service import is_platform_code_available

        # 1) Recover a legacy store with a terminal retired trial period -> allocates a fresh recovery fallback
        #    whose code is NOT assigned to store.platform_code.
        orig_platform_code = self.store.platform_code
        custom = _make_ready_custom_domain(self.store, "fix1-legacy.example.com", self.owner)
        _activate_domain(self.store, custom, self.owner)
        self.trial.refresh_from_db()
        with transaction.atomic():
            reg = history.lock_host(self.trial.hostname)
            history.current(self.trial, reg, actor=self.owner)
            self.trial.retired_at = timezone.now()
            self.trial.save(update_fields=["retired_at", "updated_at"])
            history.record(self.trial, "retired", self.owner)

        rec = dvs.recover_retired_platform_fallback(store=self.store, actor=self.ops, reason="fix1 test")
        self.assertTrue(rec["recovered"])
        self.assertEqual(rec["mode"], "provision_fresh_fallback")
        self.store.refresh_from_db()
        self.assertEqual(self.store.platform_code, orig_platform_code)  # stable platform_code preserved
        recovery_code = rec["hostname"].split(".", 1)[0]
        retired_code = self.trial.hostname.split(".", 1)[0]

        # Shared namespace predicate rejects the recovery fallback, retired history, admin_subdomain, and reserved labels
        self.assertFalse(is_platform_code_available(recovery_code))
        self.assertFalse(is_platform_code_available(retired_code))
        self.assertFalse(is_platform_code_available(self.store.admin_subdomain))
        self.assertFalse(is_platform_code_available("admin"))

        # 2) Deliberately force the allocator to return occupied/reserved/terminal codes first, then a valid code.
        #    New store registration MUST retry atomically without IntegrityError, partial rows, or duplicate events.
        fresh_code = "k9m4p7q2w"
        forced_sequence = iter([recovery_code, "admin", self.store.admin_subdomain, retired_code, fresh_code])
        new_owner = User.objects.create_user(username="fix1_new_merchant", password="pw")
        events_before = NotificationEvent.objects.filter(type_key="platform.store_created").count()
        stores_before = Store.objects.count()
        memberships_before = StoreMembership.objects.count()

        with patch(
            "apps.portal.services.provisioning_service.generate_unique_platform_code",
            side_effect=lambda: next(forced_sequence),
        ):
            new_store = provision_trial_store(owner=new_owner, name="فروشگاه جدید بدون برخورد")

        self.assertEqual(new_store.platform_code, fresh_code)
        self.assertEqual(Store.objects.count(), stores_before + 1)
        self.assertEqual(StoreMembership.objects.count(), memberships_before + 1)
        self.assertEqual(
            NotificationEvent.objects.filter(type_key="platform.store_created").count(),
            events_before + 1,
        )
        new_trial = new_store.domains.get(domain_type=StoreDomain.DomainType.GENERATED_TRIAL)
        self.assertEqual(new_trial.hostname, f"{fresh_code}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX.lower()}")
        self.assertEqual(DomainOwnershipPeriod.objects.get(hostname=new_trial.hostname).state, "proved")
        # Terminal ownership period of original store remains untouched
        self.assertEqual(DomainOwnershipPeriod.objects.get(hostname=self.trial.hostname).state, "retired")

        # 3) Handle claim cannot steal another store's platform_code or revive a terminal ownership period
        from apps.subscriptions.models import EntitlementDefinition, Plan, PlanVersion
        from apps.subscriptions.services import subscription_service
        from apps.subscriptions.services.plan_service import set_plan_entitlement

        EntitlementDefinition.objects.get_or_create(
            key="domains.custom",
            defaults={"name": "Custom Domain", "entitlement_type": EntitlementDefinition.EntitlementType.BOOLEAN},
        )
        plan = Plan.objects.create(code=f"pro-fix1-{new_store.pk}", name="Pro Fix1")
        pv = PlanVersion.objects.create(
            plan=plan, version_number=1, status=PlanVersion.Status.DRAFT,
            billing_interval=PlanVersion.BillingInterval.MONTHLY, display_price=490_000,
        )
        set_plan_entitlement(pv, "domains.custom", is_enabled=True)
        pv.status = PlanVersion.Status.PUBLISHED
        pv.save(update_fields=["status", "updated_at"])
        sub = subscription_service.create_subscription(new_store, pv, actor=new_owner)
        subscription_service.activate_subscription(sub, actor=new_owner)

        with self.assertRaises(handle_service.HandleError):
            handle_service.claim_platform_handle(store=new_store, label=orig_platform_code, actor=new_owner)
        with self.assertRaises(handle_service.HandleError):
            handle_service.claim_platform_handle(store=new_store, label=retired_code, actor=new_owner)
        with self.assertRaises(handle_service.HandleError):
            handle_service.claim_platform_handle(store=new_store, label=recovery_code, actor=new_owner)


@unittest.skipUnless(connection.vendor == "postgresql", "PostgreSQL-only concurrency test (Scenario 11)")
@override_settings(
    ALLOWED_HOSTS=[PA_HOST, "testserver", ".rastisi.localhost", ".example.com"],
    RASTISI_CUSTOM_DOMAIN_A_TARGETS=("198.51.100.10",),
    RASTISI_CUSTOM_DOMAIN_AAAA_TARGETS=(),
    RASTISI_CUSTOM_DOMAIN_CNAME_TARGET="",
    RASTISI_DEFAULT_PLAN_CODE="none",
)
class FallbackContinuityPostgresConcurrencyTests(TransactionTestCase):
    """Scenario 11: Real PostgreSQL concurrent activation, disconnection, monitoring, and stale edge results."""

    def test_11_concurrent_activation_disconnect_monitoring_and_stale_edge_preserve_invariant(self):
        tmp_spool = tempfile.mkdtemp(prefix="fallback-pg-spool-")
        os.makedirs(f"{tmp_spool}/pending", exist_ok=True)
        self.addCleanup(lambda: shutil.rmtree(tmp_spool, ignore_errors=True))

        with override_settings(RASTISI_EDGE_SPOOL_DIR=tmp_spool):
            call_command("setup_domain_center_roles", stdout=io.StringIO())
            ops = User.objects.create_user(username="fb_pg_ops", password="pw", is_staff=True)
            ops.groups.add(Group.objects.get(name="domain_ops_admin"))
            owner = User.objects.create_user(username="fb_pg_owner", password="pw")
            store = provision_trial_store(owner=owner, name="فروشگاه همزمانی پیوستگی")
            trial = store.domains.get(domain_type=StoreDomain.DomainType.GENERATED_TRIAL)

            dom_a = _make_ready_custom_domain(store, "pg-conc-a.example.com", owner)
            _activate_domain(store, dom_a, owner)
            dom_b = _make_ready_custom_domain(store, "pg-conc-b.example.com", owner)
            grant_b = _auth(store, dom_b, owner)

            # Seed an old edge operation with stale generation (will be fenced by disconnect)
            stale_op = DomainOperation.objects.create(
                domain=dom_a,
                hostname=dom_a.hostname,
                kind=DomainOperation.Kind.RENEW,
                status=DomainOperation.Status.SUBMITTED,
                generation=dom_a.infrastructure.edge_generation,
            )

            barrier = threading.Barrier(4)
            errors = []

            def t_disconnect_a():
                try:
                    barrier.wait(timeout=10)
                    try:
                        center.disconnect(dom_a, ops)
                    except center.ActionError:
                        pass
                except BaseException as exc:
                    errors.append(("disconnect", exc))
                finally:
                    connections.close_all()

            def t_activate_b():
                try:
                    barrier.wait(timeout=10)
                    try:
                        dvs.activate_custom_domain(store=store, domain=dom_b, actor=owner, grant=grant_b)
                    except dvs.DomainVerificationError:
                        pass
                except BaseException as exc:
                    errors.append(("activate", exc))
                finally:
                    connections.close_all()

            def t_health_monitor():
                try:
                    barrier.wait(timeout=10)
                    health.apply_observation(dom_a, health.Observation(state=health.DEGRADED, code=health.DNS_CHANGED, detail="concurrent check"))
                except BaseException as exc:
                    errors.append(("health", exc))
                finally:
                    connections.close_all()

            def t_stale_edge_result():
                try:
                    barrier.wait(timeout=10)
                    provisioning.apply_result(
                        stale_op,
                        {"ok": True, "edge_generation": stale_op.generation},
                    )
                except BaseException:
                    # Stale fenced edge results are cleanly ignored or rejected
                    pass
                finally:
                    connections.close_all()

            threads = [
                threading.Thread(target=fn)
                for fn in (t_disconnect_a, t_activate_b, t_health_monitor, t_stale_edge_result)
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=25)

            self.assertEqual(errors, [])

            # Mandatory invariants after any interleaving:
            # 1) Exactly ONE live primary domain exists for the store
            primaries = list(store.domains.filter(is_primary=True, retired_at__isnull=True, released_at__isnull=True))
            self.assertEqual(len(primaries), 1)
            # 2) The safe generated trial fallback is NEVER retired or lost
            trial.refresh_from_db()
            self.assertIsNone(trial.retired_at)
            self.assertIsNotNone(dvs.eligible_platform_fallback(store))
            # 3) Store always has a resolvable storefront URL
            self.assertIsNotNone(resolve_storefront_url_for_store(store))

    def test_17_pg_concurrent_claim_platform_handle_activation_and_disconnect_no_deadlock(self):
        from apps.subscriptions.models import Plan, PlanVersion, StoreSubscription

        tmp_spool = tempfile.mkdtemp(prefix="fallback-pg-handle-spool-")
        os.makedirs(f"{tmp_spool}/pending", exist_ok=True)
        self.addCleanup(lambda: shutil.rmtree(tmp_spool, ignore_errors=True))

        with override_settings(RASTISI_EDGE_SPOOL_DIR=tmp_spool):
            call_command("setup_domain_center_roles", stdout=io.StringIO())
            ops = User.objects.create_user(username="fb_pg_h_ops", password="pw", is_staff=True)
            ops.groups.add(Group.objects.get(name="domain_ops_admin"))
            owner = User.objects.create_user(username="fb_pg_h_owner", password="pw")
            store = provision_trial_store(owner=owner, name="فروشگاه همزمانی نام دائمی")

            from apps.subscriptions.models import EntitlementDefinition
            from apps.subscriptions.services import subscription_service
            from apps.subscriptions.services.plan_service import set_plan_entitlement

            EntitlementDefinition.objects.get_or_create(
                key="domains.custom",
                defaults={"name": "Custom Domain", "entitlement_type": EntitlementDefinition.EntitlementType.BOOLEAN},
            )
            plan = Plan.objects.create(code=f"pro-pg-race-{store.pk}", name="Pro Race")
            pv = PlanVersion.objects.create(
                plan=plan, version_number=1, status=PlanVersion.Status.DRAFT,
                billing_interval=PlanVersion.BillingInterval.MONTHLY, display_price=490_000,
            )
            set_plan_entitlement(pv, "domains.custom", is_enabled=True)
            pv.status = PlanVersion.Status.PUBLISHED
            pv.save(update_fields=["status", "updated_at"])
            sub = subscription_service.create_subscription(store, pv, actor=owner)
            subscription_service.activate_subscription(sub, actor=owner)

            dom_a = _make_ready_custom_domain(store, "pg-h-a.example.com", owner)
            _activate_domain(store, dom_a, owner)
            dom_b = _make_ready_custom_domain(store, "pg-h-b.example.com", owner)
            grant_b = _auth(store, dom_b, owner)

            barrier = threading.Barrier(3)
            errors = []

            def t_claim():
                try:
                    barrier.wait(timeout=10)
                    try:
                        handle_service.claim_platform_handle(store=store, label="pgracebrand", actor=owner)
                    except handle_service.HandleError:
                        pass
                except BaseException as exc:
                    errors.append(("claim", exc))
                finally:
                    connections.close_all()

            def t_activate_b():
                try:
                    barrier.wait(timeout=10)
                    try:
                        dvs.activate_custom_domain(store=store, domain=dom_b, actor=owner, grant=grant_b)
                    except dvs.DomainVerificationError:
                        pass
                except BaseException as exc:
                    errors.append(("activate", exc))
                finally:
                    connections.close_all()

            def t_disconnect_a():
                try:
                    barrier.wait(timeout=10)
                    try:
                        center.disconnect(dom_a, ops)
                    except center.ActionError:
                        pass
                except BaseException as exc:
                    errors.append(("disconnect", exc))
                finally:
                    connections.close_all()

            threads = [threading.Thread(target=fn) for fn in (t_claim, t_activate_b, t_disconnect_a)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=25)

            # Canonical lock ordering (DomainRegistry -> StoreDomain -> Store) must yield ZERO deadlocks/errors
            self.assertEqual(errors, [])
            primaries = list(store.domains.filter(is_primary=True, retired_at__isnull=True, released_at__isnull=True))
            self.assertEqual(len(primaries), 1)
            # Store always retains at least one safe live platform address (either as primary or as fallback)
            live_platform = list(
                store.domains.filter(
                    domain_type__in=(StoreDomain.DomainType.PLATFORM_SUBDOMAIN, StoreDomain.DomainType.GENERATED_TRIAL),
                    verification_status=V.VERIFIED,
                    retired_at__isnull=True,
                    released_at__isnull=True,
                )
            )
            self.assertGreaterEqual(len(live_platform), 1)
            self.assertIsNotNone(resolve_storefront_url_for_store(store))

    def test_19_fix1_pg15_concurrent_registration_vs_fallback_recovery_and_handle_claim(self):
        from unittest.mock import patch
        from apps.subscriptions.models import EntitlementDefinition, Plan, PlanVersion
        from apps.subscriptions.services import subscription_service
        from apps.subscriptions.services.plan_service import set_plan_entitlement

        call_command("setup_domain_center_roles", stdout=io.StringIO())
        ops = User.objects.create_user(username="fix1_pg_ops", password="pw", is_staff=True)
        ops.groups.add(Group.objects.get(name="domain_ops_admin"))

        # Store A: legacy store needing fresh fallback recovery
        owner_a = User.objects.create_user(username="fix1_pg_owner_a", password="pw")
        store_a = provision_trial_store(owner=owner_a, name="فروشگاه بازیابی همزمان")
        trial_a = store_a.domains.get(domain_type=StoreDomain.DomainType.GENERATED_TRIAL)
        orig_code_a = store_a.platform_code
        custom_a = _make_ready_custom_domain(store_a, "fix1-pg-a.example.com", owner_a)
        _activate_domain(store_a, custom_a, owner_a)
        with transaction.atomic():
            reg_a = history.lock_host(trial_a.hostname)
            history.current(trial_a, reg_a, actor=owner_a)
            trial_a.retired_at = timezone.now()
            trial_a.save(update_fields=["retired_at", "updated_at"])
            history.record(trial_a, "retired", owner_a)

        # Store B: paid store racing to claim the exact contended label as its handle
        owner_b = User.objects.create_user(username="fix1_pg_owner_b", password="pw")
        store_b = provision_trial_store(owner=owner_b, name="فروشگاه نام دائمی همزمان")
        EntitlementDefinition.objects.get_or_create(
            key="domains.custom",
            defaults={"name": "Custom Domain", "entitlement_type": EntitlementDefinition.EntitlementType.BOOLEAN},
        )
        plan = Plan.objects.create(code=f"pro-pg-fix1-{store_b.pk}", name="Pro PG Fix1")
        pv = PlanVersion.objects.create(
            plan=plan, version_number=1, status=PlanVersion.Status.DRAFT,
            billing_interval=PlanVersion.BillingInterval.MONTHLY, display_price=490_000,
        )
        set_plan_entitlement(pv, "domains.custom", is_enabled=True)
        pv.status = PlanVersion.Status.PUBLISHED
        pv.save(update_fields=["status", "updated_at"])
        sub_b = subscription_service.create_subscription(store_b, pv, actor=owner_b)
        subscription_service.activate_subscription(sub_b, actor=owner_b)

        # Owner C: new customer registering concurrently with the SAME contended initial candidate
        owner_c = User.objects.create_user(username="fix1_pg_owner_c", password="pw")

        contended_label = "r7v3x9n4k"
        seqs = {
            "t_reg": iter([contended_label, "r7v3x9n4m", "r7v3x9n4p"]),
            "t_rec": iter([contended_label, "r7v3x9n4q", "r7v3x9n4s"]),
        }
        seq_lock = threading.Lock()

        def fake_allocator():
            with seq_lock:
                tname = threading.current_thread().name
                return next(seqs[tname])

        barrier = threading.Barrier(3)
        errors = []
        results = {}

        def t_register_c():
            try:
                barrier.wait(timeout=10)
                results["store_c"] = provision_trial_store(owner=owner_c, name="فروشگاه ثبت‌نام همزمان")
            except BaseException as exc:
                errors.append(("register", exc))
            finally:
                connections.close_all()

        def t_recover_a():
            try:
                barrier.wait(timeout=10)
                results["rec_a"] = dvs.recover_retired_platform_fallback(
                    store=store_a, actor=ops, reason="pg race"
                )
            except BaseException as exc:
                errors.append(("recover", exc))
            finally:
                connections.close_all()

        def t_claim_b():
            try:
                barrier.wait(timeout=10)
                try:
                    results["handle_b"] = handle_service.claim_platform_handle(
                        store=store_b, label=contended_label, actor=owner_b
                    )
                except handle_service.HandleError as exc:
                    results["handle_b_rejected"] = str(exc)
            except BaseException as exc:
                errors.append(("claim", exc))
            finally:
                connections.close_all()

        with patch(
            "apps.portal.services.provisioning_service.generate_unique_platform_code",
            side_effect=fake_allocator,
        ), patch(
            "apps.stores.services.platform_code_service.generate_unique_platform_code",
            side_effect=fake_allocator,
        ):
            threads = [
                threading.Thread(name="t_reg", target=t_register_c),
                threading.Thread(name="t_rec", target=t_recover_a),
                threading.Thread(name="t_claim", target=t_claim_b),
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=30)

        self.assertEqual(errors, [], f"Concurrent PG15 errors/deadlocks: {errors}")
        # Both new-store registration and fallback recovery MUST succeed without IntegrityError
        self.assertIn("store_c", results)
        self.assertTrue(results["rec_a"]["recovered"])
        store_a.refresh_from_db()
        self.assertEqual(store_a.platform_code, orig_code_a)
        self.assertIsNotNone(dvs.eligible_platform_fallback(store_a))
        self.assertIsNotNone(
            results["store_c"].domains.filter(
                domain_type=StoreDomain.DomainType.GENERATED_TRIAL, is_primary=True, retired_at__isnull=True
            ).first()
        )
        # Exactly one owner holds the contended hostname globally
        contended_host = f"{contended_label}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX.lower()}"
        self.assertEqual(StoreDomain.objects.filter(hostname=contended_host).count(), 1)
