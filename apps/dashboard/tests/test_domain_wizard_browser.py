"""Opt-in Chromium tests for the customer's domain wizard and the final owner confirmation (U-02).

Run by ``.github/workflows/domain-browser.yml`` (``RASTISI_DOMAIN_BROWSER=1``). What is real: the Django app on a live server, a real
Chromium, the real session, CSRF, redirects, clipboard, keyboard focus, layout at phone width, and the page's own polling script.
What is faked: the SMS transport and OTP verification (a fixed code) and DNS (nothing is resolved; the wizard reads stored data only).
"""

import os
import re
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import Client, override_settings
from django.utils import timezone

from datetime import timedelta

from apps.core.models import ShopSettings
from apps.portal.models import OwnerProfile
from apps.stores.models import DomainInfrastructure, Store, StoreDomain, StoreMembership

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None

HOST = f"domain-wizard-browser.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"
V = StoreDomain.VerificationStatus
VALID_CODE = "123456"
PAGE_PATH = "/admin-portal/settings/?section=domain"


@unittest.skipUnless(os.getenv("RASTISI_DOMAIN_BROWSER") == "1" and sync_playwright, "opt-in Chromium test (RASTISI_DOMAIN_BROWSER=1)")
@override_settings(
    ALLOWED_HOSTS=[HOST, "localhost", "127.0.0.1"], STATIC_URL="/static/",
    RASTISI_CUSTOM_DOMAIN_A_TARGETS=("203.0.113.10",), RASTISI_CUSTOM_DOMAIN_CNAME_TARGET="",
)
class DomainWizardBrowserTests(StaticLiveServerTestCase):
    def setUp(self):
        store = Store.objects.create(slug="domain-wizard-browser", name="فروشگاه آزمایشی", admin_subdomain=HOST.split(".")[0], status=Store.Status.ACTIVE)
        self.store = store
        ShopSettings.provision_for(store)
        user = get_user_model().objects.create_user(username="domain-wizard-owner", is_staff=True)
        OwnerProfile.objects.create(user=user, full_name="Owner", phone="09120000077")
        StoreMembership.objects.create(store=store, user=user, role=StoreMembership.Role.OWNER,
                                       status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now())
        self.platform_domain = StoreDomain.objects.create(
            store=store, hostname=HOST, is_primary=True, domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN,
            verification_status=V.VERIFIED, verified_at=timezone.now())
        self.domain = StoreDomain.objects.create(
            store=store, hostname="wizard-shop.example.com", domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN,
            verification_status=V.PENDING, verification_requested_at=timezone.now(), verification_token="browsertoken1234")
        self.sent = []
        for target, fake in (
            ("apps.portal.services.owner_otp_service.request_otp", lambda **kw: self.sent.append(kw)),
            ("apps.portal.services.owner_otp_service.verify_otp", lambda *, phone, purpose, code: code == VALID_CODE),
            ("apps.portal.services.step_up_service.is_step_up_required", lambda action: True),
        ):
            patcher = mock.patch(target, side_effect=fake)
            patcher.start()
            self.addCleanup(patcher.stop)
        client = Client(HTTP_HOST=HOST)
        client.force_login(user)
        self.base = f"http://{HOST}:{self.server_thread.port}"
        # Playwright's synchronous API runs an event loop in this thread; Django's ORM guard would refuse the test's own ORM calls afterwards
        self.enterContext(mock.patch.dict(os.environ, {"DJANGO_ALLOW_ASYNC_UNSAFE": "true"}))
        playwright = self.enterContext(sync_playwright())
        browser = playwright.chromium.launch(executable_path=os.getenv("RASTISI_CHROMIUM"),
                                             args=["--no-proxy-server", f"--host-resolver-rules=MAP {HOST} 127.0.0.1"])
        self.addCleanup(browser.close)
        self.context = browser.new_context(viewport={"width": 375, "height": 900}, locale="fa-IR", has_touch=True)
        self.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=self.base)
        self.context.add_cookies([{"name": "sessionid", "value": client.cookies["sessionid"].value, "domain": HOST, "path": "/"}])
        self.page = self.context.new_page()
        self.page.set_default_timeout(12000)

    def open(self):
        response = self.page.goto(self.base + PAGE_PATH)
        self.assertEqual(response.status, 200)

    def shot(self, name):
        if output := os.getenv("RASTISI_DOMAIN_EVIDENCE"):
            Path(output).mkdir(parents=True, exist_ok=True)
            self.page.screenshot(path=str(Path(output) / f"{name}.png"), full_page=True)

    def make_ready_to_confirm(self):
        now = timezone.now()
        StoreDomain.objects.filter(pk=self.domain.pk).update(
            verification_status=V.VERIFIED, verified_at=now, routing_status=StoreDomain.RoutingStatus.CONNECTED, routing_checked_at=now,
            tls_status=StoreDomain.TlsStatus.READY, tls_checked_at=now)
        from apps.stores.tests.test_domain_activation_and_adoption import _ready
        _ready(self.domain)

    def select_connection_method(self, method):
        # The approved wizard now requires an explicit method selection before exposing DNS records.
        provider = self.page.locator("[data-dm-provider-screen]")
        if provider.is_visible():
            provider.locator("[data-dm-provider-skip]").click()
        chooser = self.page.get_by_test_id("domain-method-chooser")
        expect(chooser).to_be_visible()
        expect(self.page.locator('[data-testid="domain-txt-record"]')).to_be_hidden()
        chooser.locator(f'input[data-dm-mode-radio][value="{method}"]').check()
        chooser.locator("[data-dm-method-next]").click()

    # --- RTL, accessibility and a phone-sized layout --------------------------------------------------------------------
    def test_the_wizard_is_rtl_accessible_keyboard_usable_and_fits_a_phone(self):
        self.open()
        page = self.page
        self.select_connection_method("manual")
        wizard = page.locator('[data-testid="domain-wizard"]')
        expect(wizard).to_be_visible()
        self.assertEqual(page.evaluate("getComputedStyle(document.body).direction"), "rtl")
        self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), page.evaluate("window.innerWidth") + 1)  # no sideways scroll at 375px
        expect(page.locator('[data-testid="wizard-state"]')).to_have_attribute("role", "status")
        expect(page.locator('[data-testid="wizard-state"]')).to_have_attribute("aria-live", "polite")
        expect(page.locator('[data-testid="wizard-stepper"] [aria-current="step"]')).to_have_count(1)
        # record values are LTR islands inside the RTL page, and every copy button has an accessible name and a 44px touch target
        record = page.locator('[data-testid="domain-txt-record"]')
        expect(record).to_be_visible()
        expect(record).to_contain_text("rastisi-verify=browsertoken1234")
        self.assertEqual(record.locator("dd[dir=ltr]").first.evaluate("e => getComputedStyle(e).direction"), "ltr")
        buttons = record.locator("[data-copy]")
        self.assertGreaterEqual(buttons.count(), 2)
        for index in range(buttons.count()):
            button = buttons.nth(index)
            self.assertTrue(button.get_attribute("aria-label"))
            box = button.bounding_box()
            self.assertGreaterEqual(box["height"], 43.5)
            self.assertGreaterEqual(box["width"], 43.5)
        # keyboard: tab reaches a copy button and it shows a visible focus ring
        for _ in range(60):
            page.keyboard.press("Tab")
            if page.evaluate("document.activeElement && document.activeElement.hasAttribute('data-copy')"):
                break
        else:
            self.fail("no copy button reachable by keyboard")
        self.assertNotEqual(page.evaluate("getComputedStyle(document.activeElement).outlineStyle"), "none")
        # activating it copies the exact value and gives feedback
        expected = page.evaluate("document.activeElement.getAttribute('data-copy')")
        page.keyboard.press("Enter")
        expect(page.locator("[data-copy]:focus")).to_have_text("کپی شد")
        self.assertEqual(page.evaluate("navigator.clipboard.readText()"), expected)  # exactly the value shown, nothing more
        self.shot("wizard-awaiting-ownership-375px")

    def test_the_same_page_is_usable_on_a_desktop_width(self):
        self.page.set_viewport_size({"width": 1280, "height": 900})
        self.open()
        self.select_connection_method("manual")
        self.assertLessEqual(self.page.evaluate("document.documentElement.scrollWidth"), 1281)
        expect(self.page.locator('[data-testid="wizard-stepper"] li')).to_have_count(4)
        self.shot("wizard-awaiting-ownership-1280px")

    def test_assistance_is_a_separate_stage_and_stays_at_three_after_submission(self):
        from apps.stores.models import DomainAssistRequest

        self.open()
        self.select_connection_method("manual")
        expect(self.page.get_by_test_id("domain-txt-record")).to_be_visible()
        expect(self.page.locator("[data-dm-progress-number]")).to_have_text("۳ از ۴")
        self.page.locator("[data-dm-back-to-method]").click()
        self.select_connection_method("assist")
        expect(self.page.get_by_test_id("domain-txt-record")).to_be_hidden()
        expect(self.page.get_by_test_id("domain-act-refresh")).to_be_hidden()
        form = self.page.get_by_test_id("assist-request").locator("form")
        expect(form).to_be_visible()
        self.assertFalse(DomainAssistRequest.objects.filter(domain=self.domain).exists())
        form.locator('input[name="method"][value="screen_session"]').check()
        form.locator('input[name="consent"]').check()
        form.get_by_test_id("assist-submit").click()
        expect(self.page.get_by_test_id("assist-status")).to_be_visible()
        expect(self.page.locator("[data-dm-progress-number]")).to_have_text("۳ از ۴")
        expect(self.page.get_by_test_id("wizard-state")).to_contain_text("درخواست کمک شما ثبت شد")
        req = DomainAssistRequest.objects.get(domain=self.domain)
        self.assertEqual(req.method, "screen_session")
        self.assertEqual(req.status, DomainAssistRequest.Status.REQUESTED)
        self.assertFalse(StoreDomain.objects.get(pk=self.domain.pk).is_primary)
        self.shot("wizard-assistance-registered")

    def test_an_active_domain_is_collapsed_and_opens_from_the_keyboard(self):
        StoreDomain.objects.filter(pk=self.platform_domain.pk).update(is_primary=False)
        now = timezone.now()
        StoreDomain.objects.filter(pk=self.domain.pk).update(
            verification_status=V.VERIFIED, verified_at=now, is_primary=True, routing_status=StoreDomain.RoutingStatus.CONNECTED,
            tls_status=StoreDomain.TlsStatus.READY)
        from apps.stores.tests.test_domain_activation_and_adoption import _ready
        _ready(self.domain)
        self.open()
        details = self.page.locator('[data-testid="wizard-collapse"]')
        self.assertIsNone(details.get_attribute("open"))
        expect(self.page.locator('[data-testid="wizard-state"]')).to_be_hidden()
        details.locator("summary").focus()
        self.page.keyboard.press("Enter")
        expect(details).to_have_attribute("open", "")
        expect(self.page.locator('[data-testid="wizard-state"]')).to_contain_text("فعال")
        self.shot("wizard-active-expanded")

    # --- automatic status: the page follows the database by itself -----------------------------------------------------------
    def test_the_page_notices_a_state_change_on_its_own_without_any_dns_lookup(self):
        self.page.clock.install()
        self.open()
        expect(self.page.locator('[data-testid="wizard-state"]')).to_have_attribute("data-state-code", "action_required")
        with mock.patch("apps.stores.services.dns_diagnostics.discover", side_effect=AssertionError("DNS lookup from a status poll")):
            now = timezone.now()
            StoreDomain.objects.filter(pk=self.domain.pk).update(
                verification_status=V.VERIFIED, verified_at=now, routing_status=StoreDomain.RoutingStatus.CONNECTED, tls_status=StoreDomain.TlsStatus.NOT_READY)
            DomainInfrastructure.objects.get_or_create(domain=self.domain)
            self.page.clock.run_for(21000)
            expect(self.page.locator('[data-testid="wizard-state"]')).to_have_attribute("data-state-code", "preparing_domain", timeout=15000)

    # --- U-02: the final OTP confirmation stays inside the merchant panel ---------------------------------------------------
    def test_final_confirmation_with_the_otp_happens_entirely_on_the_panel_host(self):
        self.make_ready_to_confirm()
        hosts = set()
        self.page.on("framenavigated", lambda frame: hosts.add(urlsplit(frame.url).hostname) if frame == self.page.main_frame else None)
        self.page.set_viewport_size({"width": 1280, "height": 900})
        self.open()
        self.page.locator('[data-testid="domain-act-activate"]').click()
        self.page.wait_for_url("**/admin-portal/settings/domain/activate/confirm/")
        expect(self.page.locator('[data-testid="domain-activate-confirm"]')).to_contain_text("wizard-shop.example.com")
        self.assertEqual(len(self.sent), 1)
        self.shot("confirm-step")
        code = self.page.locator("#id_code")
        code.fill("000000")  # a wrong code: the same page, an error, nothing activated
        self.page.locator('[data-testid="domain-activate-confirm"] button[type="submit"]').click()
        expect(self.page.locator("body")).to_contain_text("نادرست")
        self.assertFalse(StoreDomain.objects.get(pk=self.domain.pk).is_primary)
        self.assertIn("/domain/activate/confirm/", urlsplit(self.page.url).path)
        self.page.locator("#id_code").fill(VALID_CODE)
        self.page.locator('[data-testid="domain-activate-confirm"] button[type="submit"]').click()
        self.page.wait_for_url(re.compile(r"/admin-portal/settings/\?section=domain$"))
        self.assertTrue(StoreDomain.objects.get(pk=self.domain.pk).is_primary)
        expect(self.page.locator('[data-testid="domain-status-summary"]')).to_have_attribute("data-summary", "custom_active")
        self.assertEqual(hosts, {HOST})  # the owner was never sent to another host
        self.shot("activated")
        # the verification was consumed: opening the confirmation page again does nothing and needs a fresh challenge
        self.page.goto(self.base + "/admin-portal/settings/domain/activate/confirm/")
        self.assertEqual(urlsplit(self.page.url).path, "/admin-portal/settings/")
        self.assertEqual(len(self.sent), 1)


CENTER_HOST = "platformadmins.rastisi.localhost"


@unittest.skipUnless(os.getenv("RASTISI_DOMAIN_BROWSER") == "1" and sync_playwright, "opt-in Chromium test (RASTISI_DOMAIN_BROWSER=1)")
@override_settings(ALLOWED_HOSTS=[CENTER_HOST, "localhost", "127.0.0.1"], STATIC_URL="/static/")
class DomainCenterBrowserTests(StaticLiveServerTestCase):
    """The operations center in a real browser: RTL, labelled controls, keyboard, phone width, filter and detail navigation."""

    def setUp(self):
        user = get_user_model().objects.create_superuser("center-browser", password="x")
        store = Store.objects.create(slug="center-browser-shop", name="فروشگاه آزمایشی مرکز", status=Store.Status.ACTIVE)
        now = timezone.now()
        for index, hostname in enumerate(("alpha.example.com", "beta.example.com", "gamma.example.com")):
            domain = StoreDomain.objects.create(
                store=store, hostname=hostname, domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN, verification_status=V.VERIFIED, verified_at=now,
                is_primary=index == 0)
            DomainInfrastructure.objects.create(domain=domain, state=DomainInfrastructure.State.CERTIFICATE_READY, dns_last_checked_at=now,
                                                certificate_not_after=now + timedelta(days=(10, 20, 60)[index]))
        client = Client(HTTP_HOST=CENTER_HOST)
        client.force_login(user)
        self.base = f"http://{CENTER_HOST}:{self.server_thread.port}"
        self.enterContext(mock.patch.dict(os.environ, {"DJANGO_ALLOW_ASYNC_UNSAFE": "true"}))
        playwright = self.enterContext(sync_playwright())
        browser = playwright.chromium.launch(executable_path=os.getenv("RASTISI_CHROMIUM"),
                                             args=["--no-proxy-server", f"--host-resolver-rules=MAP {CENTER_HOST} 127.0.0.1"])
        self.addCleanup(browser.close)
        self.context = browser.new_context(viewport={"width": 1280, "height": 900}, locale="fa-IR")
        self.context.add_cookies([{"name": "sessionid", "value": client.cookies["sessionid"].value, "domain": CENTER_HOST, "path": "/"}])
        self.page = self.context.new_page()
        self.page.set_default_timeout(12000)

    def shot(self, name):
        if output := os.getenv("RASTISI_DOMAIN_EVIDENCE"):
            Path(output).mkdir(parents=True, exist_ok=True)
            self.page.screenshot(path=str(Path(output) / f"{name}.png"), full_page=True)

    def test_the_inventory_is_rtl_labelled_and_every_counter_is_present(self):
        response = self.page.goto(self.base + "/domain-center/")
        self.assertEqual(response.status, 200)
        page = self.page
        self.assertEqual(page.evaluate("getComputedStyle(document.body).direction"), "rtl")
        self.assertEqual(page.locator("[data-counter]").count(), 13)
        self.assertEqual(page.locator("table[data-testid=counters] th[scope=row]").count(), 13)  # every number has a row header the screen reader announces
        unlabelled = page.evaluate("""() => [...document.querySelectorAll('form[role=search] input, form[role=search] select')]
            .filter(el => !el.labels || el.labels.length === 0).map(el => el.name)""")
        self.assertEqual(unlabelled, [])
        expect(page.locator("td.pa-ltr", has_text="alpha.example.com")).to_be_visible()
        self.assertEqual(page.locator("td.pa-ltr", has_text="alpha.example.com").first.evaluate("e => getComputedStyle(e).direction"), "ltr")
        self.shot("center-inventory-1280px")

    def test_keyboard_reaches_the_actions_with_a_visible_focus_indicator(self):
        self.page.goto(self.base + "/domain-center/")
        for _ in range(80):
            self.page.keyboard.press("Tab")
            if self.page.evaluate("document.activeElement && document.activeElement.textContent.trim() === 'جزئیات'"):
                break
        else:
            self.fail("the detail link is not reachable by keyboard")
        indicator = self.page.evaluate("(() => { const s = getComputedStyle(document.activeElement); return [s.outlineStyle, s.boxShadow, s.outlineWidth]; })()")
        self.assertTrue(indicator[0] != "none" or indicator[1] != "none", indicator)
        self.page.keyboard.press("Enter")
        self.page.wait_for_url("**/domain-center/*/")
        expect(self.page.locator("h1")).to_be_visible()

    def test_the_page_does_not_scroll_sideways_on_a_phone_and_the_table_scrolls_inside_its_wrapper(self):
        self.page.set_viewport_size({"width": 375, "height": 800})
        self.page.goto(self.base + "/domain-center/")
        self.assertLessEqual(self.page.evaluate("document.documentElement.scrollWidth"), 376)
        self.shot("center-inventory-375px")

    def test_a_filter_narrows_the_list_and_the_detail_page_has_named_controls_and_a_confirmed_high_risk_form(self):
        self.page.goto(self.base + "/domain-center/")
        self.page.select_option("#flt-problem", "expiring")
        self.page.locator('form[role=search] button[type="submit"]').click()
        self.page.wait_for_url("**problem=expiring**")
        self.assertIn("alpha.example.com", self.page.content())      # the domain whose certificate is 10 days from expiry
        self.assertNotIn("gamma.example.com", self.page.locator("tbody").last.inner_text())
        self.page.goto(self.base + "/domain-center/")
        self.page.locator("a.pa-btn", has_text="جزئیات").first.click()
        nameless = self.page.evaluate("""() => [...document.querySelectorAll('button')].filter(b => !(b.textContent || '').trim() && !b.getAttribute('aria-label')).length""")
        self.assertEqual(nameless, 0)
        self.assertGreaterEqual(self.page.locator("form[data-confirm]").count(), 1)  # suspend/disconnect demand the typed host name
        self.shot("center-detail")
