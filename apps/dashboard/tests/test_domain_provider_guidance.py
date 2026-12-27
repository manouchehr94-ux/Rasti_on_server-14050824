"""Provider-specific customer guidance (Persian): data integrity and honesty, the wizard's choice of guide, manual provider selection,
the support-ticket text, and the revocation prompt of an assisted connection. No guide, link or screenshot may be shipped without evidence."""

import re
from datetime import timedelta
from urllib.parse import urlparse

from django.conf import settings
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.core.models import AuditLogEntry
from apps.dashboard.services import domain_wizard_service as wiz
from apps.dashboard.tests.test_permission_enforcement import PermissionEnforcementTestCase
from apps.stores.models import DomainAssistRequest, DomainInfrastructure, Store, StoreDomain
from apps.stores.services import domain_provider_guides as guides

V = StoreDomain.VerificationStatus
OURS = "203.0.113.10"
HOST = f"guide-a.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"
TARGETS = dict(RASTISI_CUSTOM_DOMAIN_A_TARGETS=(OURS,), RASTISI_CUSTOM_DOMAIN_CNAME_TARGET="")
OFFICIAL_HOSTS = {"cloudflare": {"developers.cloudflare.com"}}


class GuideDataTests(SimpleTestCase):
    def test_every_required_provider_has_a_guide_and_can_be_chosen(self):
        for code in ("cloudflare", "parspack", "iranserver", "mihanwebhost", "unknown"):
            self.assertIn(code, guides.GUIDES)
            self.assertIn(code, guides.CHOICE_CODES)
        self.assertEqual(len(guides.CHOICES), 5)

    def test_a_guide_claims_to_be_verified_only_with_dated_official_sources(self):
        for code, guide in guides.GUIDES.items():
            with self.subTest(code=code):
                self.assertIn(guide.status, guides.STATUSES)
                self.assertTrue(guide.name_fa and guide.steps and guide.troubleshooting and guide.status_note)
                if guide.status == guides.VERIFIED:
                    self.assertTrue(guide.sources)
                    for source in guide.sources:
                        self.assertTrue(source.url.startswith("https://") and source.reviewed_on)
                        self.assertIn(urlparse(source.url).hostname, OFFICIAL_HOSTS[code])
                else:
                    self.assertEqual(guide.sources, ())       # nothing is cited that was not read
                    self.assertEqual(guide.panel_url, "")      # no panel address is claimed without evidence
                    self.assertFalse(guide.panel_url_verified)

    def test_today_only_cloudflare_has_a_verified_guide_and_the_others_say_so(self):
        verified = [c for c, g in guides.GUIDES.items() if g.status == guides.VERIFIED]
        self.assertEqual(verified, ["cloudflare"])
        for code in ("parspack", "iranserver", "mihanwebhost"):
            self.assertEqual(guides.GUIDES[code].status, guides.PENDING)
            self.assertIn("هنوز بررسی و ثبت نشده", guides.GUIDES[code].status_note)

    def test_no_screenshot_ships_without_source_permission_and_review_date(self):
        for code, guide in guides.GUIDES.items():
            for shot in guide.screenshots:
                self.assertTrue(shot.source_url and shot.permission and shot.reviewed_on, code)
        self.assertEqual(sum(len(g.screenshots) for g in guides.GUIDES.values()), 0)     # none was legitimately obtained

    def test_links_are_https_and_only_to_the_provider_site_for_unverified_guides(self):
        for guide in guides.GUIDES.values():
            for url in (guide.site_url, guide.panel_url):
                if url:
                    self.assertTrue(url.startswith("https://"))
        self.assertEqual(guides.GUIDES["cloudflare"].panel_url, "https://dash.cloudflare.com/")

    def test_the_provider_choice_rules(self):
        self.assertEqual(guides.effective_code(customer_choice="iranserver", detected_code="cloudflare", detected_confidence="high"), ("iranserver", "customer"))
        self.assertEqual(guides.effective_code(detected_code="cloudflare", detected_confidence="high"), ("cloudflare", "detected"))
        self.assertEqual(guides.effective_code(detected_code="parspack", detected_confidence="medium"), ("parspack", "detected"))
        self.assertEqual(guides.effective_code(detected_code="parspack", detected_confidence="low"), ("unknown", "none"))      # owner-reported evidence never selects a guide
        self.assertEqual(guides.effective_code(detected_code="aws_route53", detected_confidence="medium"), ("unknown", "none"))  # no guide for it
        self.assertEqual(guides.effective_code(customer_choice="not-a-provider"), ("unknown", "none"))
        self.assertEqual(guides.effective_code(), ("unknown", "none"))

    def test_the_support_ticket_contains_exactly_the_records_and_nothing_else(self):
        records = [
            {"action": "create", "type": "TXT", "host": "_rastisi-verify.shop", "host_full": "_rastisi-verify.shop.example.com", "value": "rastisi-verify=abc"},
            {"action": "update", "type": "A", "host": "shop", "host_full": "shop.example.com", "value": OURS},
        ]
        text = guides.support_ticket_text("shop.example.com", records)
        for needle in ("shop.example.com", "_rastisi-verify.shop", "rastisi-verify=abc", OURS, "TXT", "A", "اصلاح", "افزودن"):
            self.assertIn(needle, text)
        self.assertNotIn("password", text.lower())
        self.assertEqual(guides.build_view(hostname="x.example.com", customer_choice="", detected_code="", detected_confidence="", records=[])["ticket_text"], "")

    def test_the_view_for_an_unknown_provider_is_generic_and_has_the_manual_chooser(self):
        view = guides.build_view(hostname="x.example.com", customer_choice="", detected_code="", detected_confidence="", records=[])
        self.assertEqual((view["code"], view["status"], view["verified"], view["how"]), ("unknown", "generic", False, "none"))
        self.assertEqual([c["code"] for c in view["choices"]], ["cloudflare", "parspack", "iranserver", "mihanwebhost", "unknown"])


@override_settings(**TARGETS)
class WizardGuideTests(TestCase):
    def setUp(self):
        self.store = Store.objects.create(name="G", slug="guide-store", status=Store.Status.ACTIVE)
        self.domain = StoreDomain.objects.create(
            store=self.store, hostname="shop.example.com", domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN,
            verification_status=V.PENDING, verification_requested_at=timezone.now(), verification_token="abc123")

    def infra(self, ns, **kw):
        return DomainInfrastructure.objects.create(
            domain=self.domain, dns_last_checked_at=timezone.now(),
            dns_last_summary={"zone": "example.com", "ns": ns, "a": [], "aaaa": [], "cname": [], "signed": False, "issues": [{"code": "txt_missing", "severity": "error", "detail": ""}]}, **kw)

    def guide(self):
        return wiz.build(StoreDomain.objects.get(pk=self.domain.pk), can_manage=True)["provider_guide"]

    def test_cloudflare_name_servers_select_the_verified_cloudflare_guide_with_the_exact_records(self):
        self.infra(["ada.ns.cloudflare.com", "bob.ns.cloudflare.com"])
        g = self.guide()
        self.assertEqual((g["code"], g["how"], g["verified"]), ("cloudflare", "detected", True))
        self.assertEqual(len(g["sources"]), 3)
        self.assertEqual(g["panel_url"], "https://dash.cloudflare.com/")
        self.assertEqual([(f["type"], f["name"], f["full_name"], f["value"]) for f in g["field_map"]],
                         [("TXT", "_rastisi-verify.shop", "_rastisi-verify.shop.example.com", "rastisi-verify=abc123")])
        self.assertIn("rastisi-verify=abc123", g["ticket_text"])

    def test_parspack_by_third_party_evidence_gets_the_honest_pending_guide(self):
        self.infra(["ns1.parspack.co", "ns2.parspack.co"])
        g = self.guide()
        self.assertEqual((g["code"], g["verified"], g["status"]), ("parspack", False, "pending_official_documentation"))
        self.assertEqual(g["sources"], [])
        self.assertEqual(g["panel_url"], "")
        self.assertEqual(g["site_url"], "https://parspack.com")

    def test_owner_reported_name_servers_never_select_a_guide(self):
        self.infra(["rock.parspack.net", "tundra.parspack.net"])
        g = self.guide()
        self.assertEqual((g["code"], g["how"]), ("unknown", "none"))
        self.assertEqual(g["site_url"], "")

    def test_a_choice_by_the_customer_wins_over_detection_and_over_nothing(self):
        self.infra(["ada.ns.cloudflare.com"], customer_provider_code="mihanwebhost")
        self.assertEqual((self.guide()["code"], self.guide()["how"]), ("mihanwebhost", "customer"))

    def test_a_domain_that_was_never_checked_still_gets_the_chooser_and_the_generic_guide(self):
        g = self.guide()
        self.assertEqual((g["code"], g["status"]), ("unknown", "generic"))
        self.assertTrue(g["steps"] and g["troubleshooting"])

    def test_a_member_without_manage_permission_gets_no_guide_and_no_record(self):
        self.assertIsNone(wiz.build(self.domain, can_manage=False)["provider_guide"])

    def test_no_automation_is_offered_or_mentioned_to_customers(self):
        self.infra(["ada.ns.cloudflare.com"])
        blob = repr(wiz.build(self.domain, can_manage=True)).lower()
        for word in ("automation", "api token", "اتصال خودکار با api", "provider_automation"):
            self.assertNotIn(word, blob)


@override_settings(ALLOWED_HOSTS=[HOST, "testserver"], **TARGETS)
class GuidePageTests(PermissionEnforcementTestCase):
    def setUp(self):
        super().setUp()
        StoreDomain.objects.create(store=self.store, hostname=HOST, is_primary=True, domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN,
                                   verification_status=V.VERIFIED, verified_at=timezone.now())
        self.store.admin_subdomain = HOST.split(".")[0]
        self.store.save(update_fields=["admin_subdomain"])
        self.client = Client(HTTP_HOST=HOST)
        self.domain = StoreDomain.objects.create(
            store=self.store, hostname="guide.example.com", domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN,
            verification_status=V.PENDING, verification_requested_at=timezone.now(), verification_token="tok-guide-1")

    def page(self):
        return self.client.get("/admin-portal/settings/?section=domain").content.decode()

    def test_the_page_shows_the_guide_with_the_chooser_the_copy_buttons_and_the_ticket(self):
        self._login(self.owner)
        html = self.page()
        for marker in ('data-testid="provider-guide"', 'data-testid="provider-chooser"', 'data-testid="provider-field-map"',
                       'data-testid="provider-troubleshooting"', 'data-testid="provider-ticket-text"', "rastisi-verify=tok-guide-1"):
            self.assertIn(marker, html)
        self.assertGreaterEqual(len(re.findall(r'data-copy="[^"]+" aria-label="کپی (?:نام|مقدار|نام کامل)', html)), 3)
        self.assertNotIn("اتصال خودکار", html)

    def test_the_customer_can_choose_the_provider_and_the_matching_guide_is_shown(self):
        self._login(self.owner)
        url = reverse("dashboard:settings-domain-provider", args=[self.domain.id])
        self.assertEqual(self.client.post(url, {"provider": "cloudflare"}).status_code, 302)
        self.assertEqual(DomainInfrastructure.objects.get(domain=self.domain).customer_provider_code, "cloudflare")
        html = self.page()
        self.assertIn('data-provider="cloudflare"', html)
        self.assertIn("https://dash.cloudflare.com/", html)
        self.assertIn("developers.cloudflare.com", html)
        self.assertTrue(AuditLogEntry.objects.filter(action_code="store.custom_domain_provider_selected").exists())
        self.client.post(url, {"provider": ""})
        self.assertEqual(DomainInfrastructure.objects.get(domain=self.domain).customer_provider_code, "")

    def test_an_invalid_provider_is_refused_and_changes_nothing(self):
        self._login(self.owner)
        url = reverse("dashboard:settings-domain-provider", args=[self.domain.id])
        self.client.post(url, {"provider": "<script>"})
        self.assertFalse(DomainInfrastructure.objects.filter(domain=self.domain).exclude(customer_provider_code="").exists())

    def test_a_member_without_the_permission_cannot_choose_and_cannot_choose_for_another_store(self):
        self._login(self.analyst)
        url = reverse("dashboard:settings-domain-provider", args=[self.domain.id])
        self.assertIn(self.client.post(url, {"provider": "cloudflare"}).status_code, (302, 403))
        self.assertFalse(DomainInfrastructure.objects.filter(domain=self.domain, customer_provider_code="cloudflare").exists())
        other = Store.objects.create(name="Other", slug="guide-other", status=Store.Status.ACTIVE)
        foreign = StoreDomain.objects.create(store=other, hostname="foreign.example.com", domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN)
        self._login(self.owner)
        self.assertEqual(self.client.post(reverse("dashboard:settings-domain-provider", args=[foreign.id]), {"provider": "cloudflare"}).status_code, 404)

    def test_choosing_requires_post(self):
        self._login(self.owner)
        self.assertEqual(self.client.get(reverse("dashboard:settings-domain-provider", args=[self.domain.id])).status_code, 405)


@override_settings(ALLOWED_HOSTS=[HOST, "testserver"], **TARGETS)
class RevocationPromptTests(PermissionEnforcementTestCase):
    def setUp(self):
        super().setUp()
        StoreDomain.objects.create(store=self.store, hostname=HOST, is_primary=True, domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN,
                                   verification_status=V.VERIFIED, verified_at=timezone.now())
        self.store.admin_subdomain = HOST.split(".")[0]
        self.store.save(update_fields=["admin_subdomain"])
        self.client = Client(HTTP_HOST=HOST)
        self.domain = StoreDomain.objects.create(
            store=self.store, hostname="revoke.example.com", domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN,
            verification_status=V.PENDING, verification_requested_at=timezone.now(), verification_token="tok-revoke-1")
        now = timezone.now()
        self.req = DomainAssistRequest.objects.create(
            store=self.store, domain=self.domain, hostname=self.domain.hostname, requested_by=self.owner,
            method=DomainAssistRequest.Method.DELEGATED_ACCESS, status=DomainAssistRequest.Status.COMPLETED, scope=[],
            consented_at=now - timedelta(days=1), expires_at=now + timedelta(days=1), closed_at=now,
            external_access=DomainAssistRequest.ExternalAccess.REVOCATION_REQUIRED)

    def test_a_closed_request_with_an_unconfirmed_external_access_asks_the_customer_to_revoke_and_confirm(self):
        self._login(self.owner)
        html = self.client.get("/admin-portal/settings/?section=domain").content.decode()
        self.assertIn('data-testid="assist-revocation-pending"', html)
        self.assertIn(reverse("dashboard:settings-domain-assist-access-revoked", args=[self.domain.id]), html)

    def test_confirming_records_the_customers_statement_and_removes_the_prompt(self):
        self._login(self.owner)
        url = reverse("dashboard:settings-domain-assist-access-revoked", args=[self.domain.id])
        self.assertEqual(self.client.post(url).status_code, 302)
        self.req.refresh_from_db()
        self.assertEqual(self.req.external_access, DomainAssistRequest.ExternalAccess.REVOKED_CONFIRMED)
        self.assertNotIn('data-testid="assist-revocation-pending"', self.client.get("/admin-portal/settings/?section=domain").content.decode())

    def test_only_a_member_with_the_permission_can_confirm_and_a_get_does_nothing(self):
        url = reverse("dashboard:settings-domain-assist-access-revoked", args=[self.domain.id])
        self._login(self.analyst)
        self.assertIn(self.client.post(url).status_code, (302, 403))
        self.req.refresh_from_db()
        self.assertEqual(self.req.external_access, DomainAssistRequest.ExternalAccess.REVOCATION_REQUIRED)
        self._login(self.owner)
        self.assertEqual(self.client.get(url).status_code, 405)
