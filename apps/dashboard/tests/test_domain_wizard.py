"""Phase 4: the customer's domain wizard inside the merchant panel.

The wizard is pure presentation over stored data: these tests also prove that rendering it performs no DNS lookup and no edge access,
that a provider is never named as a fact without HIGH evidence, that LOW (owner-reported) evidence never reaches a customer and that a
failure of the wizard cannot take the settings page down.
"""

import re
from datetime import timedelta
from unittest import mock

from django.conf import settings
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.dashboard.services import domain_wizard_service as wiz
from apps.dashboard.tests.test_permission_enforcement import PermissionEnforcementTestCase
from apps.stores.models import DomainInfrastructure, Store, StoreDomain
from apps.stores.services import dns_diagnostics as dd

V = StoreDomain.VerificationStatus
OURS = "203.0.113.10"
HOST = f"wiz-a.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"
TARGETS = dict(RASTISI_CUSTOM_DOMAIN_A_TARGETS=(OURS,), RASTISI_CUSTOM_DOMAIN_CNAME_TARGET="")


def summary(*, ns=(), a=(), aaaa=(), cname=(), issues=()):
    return {"zone": "example.com", "ns": list(ns), "a": list(a), "aaaa": list(aaaa), "cname": list(cname), "signed": False,
            "issues": [{"code": c, "severity": s, "detail": ""} for c, s in issues]}


@override_settings(**TARGETS)
class WizardServiceTests(TestCase):
    def setUp(self):
        self.store = Store.objects.create(name="W", slug="wiz-store", status=Store.Status.ACTIVE)

    def domain(self, hostname="shop.example.com", **kw):
        fields = dict(store=self.store, hostname=hostname, domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN)
        fields.update(kw)
        return StoreDomain.objects.create(**fields)

    def infra(self, domain, **kw):
        return DomainInfrastructure.objects.create(domain=domain, **kw)

    def test_a_fresh_domain_shows_the_ownership_record_with_exact_values_and_nothing_about_routing_yet(self):
        d = self.domain(verification_status=V.PENDING, verification_requested_at=timezone.now(), verification_token="abc123")
        out = wiz.build(d, can_manage=True)
        self.assertEqual(out["state"]["code"], "action_required")
        self.assertEqual([s["key"] for s in out["steps"]], ["ownership"])  # one step at a time
        record = out["steps"][0]["records"][0]
        self.assertEqual((record["type"], record["action"]), ("TXT", "create"))
        self.assertIn("rastisi-verify=abc123", record["value"])
        self.assertEqual([s["state"] for s in out["stepper"]], ["done", "current", "todo", "todo"])
        self.assertFalse(out["collapsed"])

    def test_after_verification_the_routing_record_for_this_exact_target_is_next(self):
        d = self.domain(verification_status=V.VERIFIED, verified_at=timezone.now())
        out = wiz.build(d, can_manage=True)
        self.assertEqual([s["key"] for s in out["steps"]], ["routing"])
        self.assertEqual([(r["type"], r["value"]) for r in out["steps"][0]["records"]], [("A", OURS)])
        self.assertEqual([s["state"] for s in out["stepper"]], ["done", "done", "current", "todo"])

    def test_a_wrong_existing_record_is_an_update_naming_the_current_value_never_delete_everything(self):
        d = self.domain(verification_status=V.VERIFIED, verified_at=timezone.now(), routing_status=StoreDomain.RoutingStatus.NOT_CONNECTED)
        self.infra(d, dns_last_summary=summary(ns=["a.ns.example"], a=["198.51.100.7"], issues=[(dd.A_INCORRECT, "error")]), dns_last_checked_at=timezone.now())
        out = wiz.build(d, can_manage=True)
        record = out["steps"][0]["records"][0]
        self.assertEqual((record["action"], record["value"], record["replaces"]), ("update", OURS, "198.51.100.7"))
        self.assertFalse(out["name_server_note"])  # changing name servers is never a default recommendation

    def test_a_published_but_still_spreading_record_asks_for_nothing(self):
        d = self.domain(verification_status=V.PENDING, verification_requested_at=timezone.now(), verification_token="abc123")
        self.infra(d, dns_last_summary=summary(ns=["a.ns.example"], issues=[(dd.PROPAGATION_PENDING, "warning")]), dns_last_checked_at=timezone.now())
        out = wiz.build(d, can_manage=True)
        self.assertEqual(out["state"]["code"], "checking")
        self.assertEqual(out["steps"], [])
        self.assertFalse(out["state"]["action_required"])

    def test_an_active_domain_is_collapsed_and_every_step_is_done(self):
        d = self.domain(verification_status=V.VERIFIED, verified_at=timezone.now(), is_primary=True,
                        routing_status=StoreDomain.RoutingStatus.CONNECTED, tls_status=StoreDomain.TlsStatus.READY)
        out = wiz.build(d, can_manage=True)
        self.assertEqual(out["state"]["code"], "active")
        self.assertTrue(out["collapsed"])
        self.assertEqual({s["state"] for s in out["stepper"]}, {"done"})
        self.assertEqual(out["steps"], [])

    def test_a_member_without_manage_permission_sees_the_status_but_never_a_record_value(self):
        d = self.domain(verification_status=V.PENDING, verification_requested_at=timezone.now(), verification_token="abc123")
        out = wiz.build(d, can_manage=False)
        self.assertEqual(out["steps"], [])
        self.assertNotIn("abc123", repr(out))

    def test_the_provider_is_a_fact_only_with_high_evidence_a_probability_with_medium_and_invisible_with_low(self):
        d = self.domain(verification_status=V.VERIFIED, verified_at=timezone.now())
        cases = (
            (["ada.ns.cloudflare.com", "bob.ns.cloudflare.com"], "fact", "کلودفلر"),
            (["ns1.parspack.co", "ns2.parspack.co"], "likely", "پارس‌پک"),
            (["rock.parspack.net", "tundra.parspack.net"], "none", ""),    # owner-reported evidence: never shown to a customer
            (["ns1.shop-owner.example"], "none", ""),
        )
        for ns, certainty, name in cases:
            with self.subTest(ns):
                DomainInfrastructure.objects.filter(domain=d).delete()
                self.infra(d, dns_last_summary=summary(ns=ns), dns_last_checked_at=timezone.now())
                out = wiz.build(d, can_manage=True)
                self.assertEqual(out["provider"]["certainty"], certainty)
                self.assertIn(name, out["provider"]["text"])
                if certainty == "likely":
                    self.assertIn("به نظر می‌رسد", out["provider"]["text"])
                self.assertFalse(out["guide"]["provider_specific"])  # no provider-specific guide exists: the page says so
                self.assertIn("هنوز تأیید نشده", out["guide"]["note"])

    def test_timing_reports_last_and_next_check_and_the_monitor_flag(self):
        d = self.domain(verification_status=V.PENDING, verification_requested_at=timezone.now(), verification_token="abc123")
        now = timezone.now()
        self.infra(d, dns_monitor_state="waiting", dns_last_checked_at=now - timedelta(minutes=2), dns_next_check_at=now + timedelta(minutes=3), dns_check_attempts=2)
        with override_settings(RASTISI_DNS_MONITOR_ENABLED=True):
            timing = wiz.build(d, can_manage=True, now=now)["timing"]
        self.assertEqual((timing["automatic"], timing["attempts"], timing["expired"]), (True, 2, False))
        self.assertEqual(timing["last_checked_at"], now - timedelta(minutes=2))
        self.assertEqual(timing["next_check_at"], now + timedelta(minutes=3))
        with override_settings(RASTISI_DNS_MONITOR_ENABLED=False):
            self.assertFalse(wiz.build(d, can_manage=True, now=now)["timing"]["automatic"])

    def test_an_expired_monitor_is_support_required_not_the_customers_fault(self):
        d = self.domain(verification_status=V.PENDING, verification_requested_at=timezone.now(), verification_token="abc123")
        self.infra(d, dns_monitor_state="expired", dns_last_checked_at=timezone.now())
        out = wiz.build(d, can_manage=True)
        self.assertEqual(out["state"]["code"], "support_required")
        self.assertTrue(out["state"]["offer_assistance"])

    def test_rendering_never_touches_dns_or_the_edge(self):
        d = self.domain(verification_status=V.VERIFIED, verified_at=timezone.now())
        with mock.patch("apps.stores.services.dns_diagnostics.discover", side_effect=AssertionError("DNS lookup during render")), \
                mock.patch("socket.getaddrinfo", side_effect=AssertionError("resolver used during render")), \
                mock.patch("socket.create_connection", side_effect=AssertionError("network used during render")):
            self.assertIsNotNone(wiz.build(d, can_manage=True))
            self.assertIn("state", wiz.status_payload(d))

    def test_the_routing_record_is_not_asked_for_before_ownership_is_proven(self):
        d = self.domain(verification_status=V.PENDING, verification_requested_at=timezone.now(), verification_token="abc123")
        self.infra(d, dns_last_summary=summary(ns=["a.ns.example"], issues=[(dd.PROPAGATION_PENDING, "warning")]), dns_last_checked_at=timezone.now())
        self.assertEqual(wiz.build(d, can_manage=True)["steps"], [])

    def test_a_broken_snapshot_degrades_to_the_plain_plan_and_a_crash_returns_none(self):
        d = self.domain(verification_status=V.PENDING, verification_requested_at=timezone.now(), verification_token="abc123")
        self.infra(d, dns_last_summary={"zone": "x", "issues": [{"nope": 1}, "garbage", None], "ns": "not-a-list"})
        self.assertIsNotNone(wiz.build(d, can_manage=True))
        with mock.patch.object(wiz.plan_mod, "build_connection_plan", side_effect=RuntimeError("boom")):
            self.assertIsNone(wiz.build(d, can_manage=True))

    def test_the_status_payload_has_no_secrets(self):
        d = self.domain(verification_status=V.PENDING, verification_requested_at=timezone.now(), verification_token="supersecrettoken")
        payload = wiz.status_payload(d)
        self.assertNotIn("supersecrettoken", repr(payload))
        self.assertEqual(set(payload), {"state", "verification", "routing", "tls", "active", "last_checked_at", "next_check_at", "infra"})


@override_settings(ALLOWED_HOSTS=[HOST, "testserver"], **TARGETS)
class WizardPageTests(PermissionEnforcementTestCase):
    def setUp(self):
        super().setUp()
        StoreDomain.objects.create(store=self.store, hostname=HOST, is_primary=True, domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN,
                                   verification_status=V.VERIFIED, verified_at=timezone.now())
        self.store.admin_subdomain = HOST.split(".")[0]
        self.store.save(update_fields=["admin_subdomain"])
        self.client = Client(HTTP_HOST=HOST)
        self.domain = StoreDomain.objects.create(
            store=self.store, hostname="wizard.example.com", domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN,
            verification_status=V.PENDING, verification_requested_at=timezone.now(), verification_token="tok-wizard-1",
        )

    def page(self):
        return self.client.get("/admin-portal/settings/?section=domain")

    def test_the_page_renders_the_wizard_with_copy_buttons_stepper_and_a_live_region(self):
        self._login(self.owner)
        html = self.page().content.decode()
        for marker in ('data-testid="domain-wizard"', 'data-testid="wizard-stepper"', 'data-testid="wizard-state"', 'role="status"',
                       'aria-live="polite"', 'aria-current="step"', 'data-testid="domain-txt-record"', "rastisi-verify=tok-wizard-1"):
            self.assertIn(marker, html)
        self.assertGreaterEqual(len(re.findall(r'data-copy="[^"]+" aria-label="کپی', html)), 2)  # host and value, each with an accessible name
        self.assertIn("هنوز تأیید نشده", html)  # the generic guide says it is generic
        self.assertIn(reverse("dashboard:settings-domain-status", args=[self.domain.id]), html)
        for value in re.findall(r'<bdi>([^<]+)</bdi>', html):
            self.assertNotIn("<", value)

    def test_a_member_without_the_permission_cannot_poll_and_never_receives_the_token(self):
        self._login(self.analyst)
        polled = self.client.get(reverse("dashboard:settings-domain-status", args=[self.domain.id]))
        self.assertIn(polled.status_code, (302, 403))
        self.assertNotIn("tok-wizard-1", polled.content.decode())
        self.assertNotIn("tok-wizard-1", self.page().content.decode())

    def test_the_status_endpoint_is_get_only_tenant_scoped_uncached_and_free_of_lookups(self):
        self._login(self.owner)
        url = reverse("dashboard:settings-domain-status", args=[self.domain.id])
        with mock.patch("apps.stores.services.dns_diagnostics.discover", side_effect=AssertionError("DNS lookup")):
            res = self.client.get(url)
        self.assertEqual(res.status_code, 200)
        self.assertIn("no-store", res["Cache-Control"])
        self.assertEqual(res.json()["state"], "action_required")
        self.assertNotIn("tok-wizard-1", res.content.decode())
        self.assertEqual(self.client.post(url).status_code, 405)
        other = Store.objects.create(name="Other", slug="wiz-other", status=Store.Status.ACTIVE)
        foreign = StoreDomain.objects.create(store=other, hostname="foreign.example.com", domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN)
        self.assertEqual(self.client.get(reverse("dashboard:settings-domain-status", args=[foreign.id])).status_code, 404)

    def test_a_wizard_failure_falls_back_to_the_legacy_block_instead_of_breaking_the_page(self):
        self._login(self.owner)
        with mock.patch.object(wiz.plan_mod, "build_connection_plan", side_effect=RuntimeError("boom")):
            res = self.page()
        self.assertEqual(res.status_code, 200)
        html = res.content.decode()
        self.assertNotIn('<section class="domain-wizard"', html)  # (the page's script mentions the test id; the markup is what matters)
        self.assertIn('data-testid="domain-txt-record"', html)  # the legacy record block still renders
