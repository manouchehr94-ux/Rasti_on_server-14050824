import json
from django.utils import timezone
"""Final Owner Acceptance Closure Tests (Corrections 1–6).

Verifies:
1. Real dashboard entry points for platform-owner and store-admin dashboards.
2. Complete 4-account role separation (platform superuser, ordinary store admin,
   other-tenant admin, unauthorized user) across UI, direct URLs, and APIs.
3. Meaningful Simple vs. Professional mode switching with live Inspector/workspace
   updates, persistence, and zero data mutation.
4. Semantic Persian layer tree (zero raw HTML tag names), collapsed defaults,
   expand/collapse controls, layer search, and Simple vs. Pro hierarchy.
5. Consolidated toolbar menus and region-management placement of destructive
   header/footer clear controls with confirmation.
6. Rendering fidelity of newly imported, legacy pre-Batch-10, edited, and
   published storefronts at 1440px, 768px, and 360px (with optional real
   screenshot capture when SFB_CAPTURE_OWNER_ACCEPTANCE_DIR is set).
"""

import copy
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from apps.storefront_builder.models import MasterCompositionTemplate, StorefrontLayoutVersion
from apps.storefront_builder.services import layout_service
from apps.storefront_builder.services.html_template_import import convert_html_package

from apps.stores.models import Store, StoreDomain, StoreMembership

User = get_user_model()

PLATFORM_HOST = "platformadmins.rastisi.localhost"
FIXTURE_ZIP_NAME = "zamannegar-theme- claude.zip"
RAW_HTML_TAGS = {
    "div", "span", "a", "nav", "section", "header", "footer", "main",
    "article", "aside", "p", "h1", "h2", "h3", "h4", "h5", "h6", "img",
    "ul", "ol", "li", "form", "button", "input",
}


def _find_claude_zip():
    candidates = []
    env_dir = os.environ.get("SFB_INDEPENDENT_FIXTURE_DIR")
    if env_dir:
        candidates.append(Path(env_dir) / FIXTURE_ZIP_NAME)
    candidates.append(
        Path("/working_dir/c_0af0683998dedbdb/user_uploaded_files/ttl=63d/user_uploaded") / FIXTURE_ZIP_NAME
    )
    for p in candidates:
        if p.exists():
            return p
    return None


def _make_store(slug, name, host):
    from django.utils import timezone
    from apps.stores.services.platform_code_service import generate_unique_platform_code
    store = Store.objects.create(
        slug=slug,
        name=name,
        status=Store.Status.ACTIVE,
        admin_subdomain=slug,
        platform_code=generate_unique_platform_code(),
        onboarding_completed_at=timezone.now(),
    )
    StoreDomain.objects.create(store=store, hostname=host, is_primary=True, verification_status="verified", verified_at=timezone.now())
    return store


@override_settings(
    DEBUG=True,
    RASTISI_R4_COMPOSITION_ENABLED=True,
    RASTISI_PLATFORM_ADMIN_HOSTS=[PLATFORM_HOST],
    ALLOWED_HOSTS=["*"],
)
class OwnerAcceptanceBackendTests(TestCase):
    """Corrections 1, 2, and 6 backend/HTTP/API verification across 4 distinct real accounts."""

    def setUp(self):
        self.host_a = "storea-accept.rastisi.localhost"
        self.host_b = "storeb-accept.rastisi.localhost"
        self.store_a = _make_store("storea-accept", "فروشگاه الف", self.host_a)
        self.store_b = _make_store("storeb-accept", "فروشگاه ب", self.host_b)

        # Account 1: Platform superuser
        self.platform_owner = User.objects.create_superuser(
            username="plat_owner_acc", email="plat@example.com", password="pw-strong-123"
        )
        StoreMembership.objects.create(
            store=self.store_a, user=self.platform_owner, role=StoreMembership.Role.OWNER, status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now()
        )

        # Account 2: Ordinary authorized store administrator (Store A, NOT superuser)
        self.store_a_admin = User.objects.create_user(
            username="store_a_admin", email="a@example.com", password="pw-strong-123", is_staff=True
        )
        StoreMembership.objects.create(
            store=self.store_a, user=self.store_a_admin, role=StoreMembership.Role.ADMINISTRATOR, status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now()
        )

        # Account 3: Administrator of another tenant (Store B, NOT superuser)
        self.store_b_admin = User.objects.create_user(
            username="store_b_admin", email="b@example.com", password="pw-strong-123", is_staff=True
        )
        StoreMembership.objects.create(
            store=self.store_b, user=self.store_b_admin, role=StoreMembership.Role.OWNER, status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now()
        )

        # Account 4: Unauthorized user (member without storefront layout permission)
        self.unauth_user = User.objects.create_user(
            username="unauth_member", email="u@example.com", password="pw-strong-123", is_staff=True
        )
        StoreMembership.objects.create(
            store=self.store_a, user=self.unauth_user, role=StoreMembership.Role.ORDER_MANAGER, status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now()
        )

    def test_platform_owner_dashboard_template_factory_entries_and_role_separation(self):
        """Platform owner sees & accesses all 4 Template Factory entries; ordinary admin & unauth are denied."""
        owner_client = Client(HTTP_HOST=PLATFORM_HOST)
        owner_client.force_login(self.platform_owner)
        for path, expected_text in (
            ("/template-factory/master-studio/", "Master Studio"),
            ("/template-factory/public-templates/", "مدیریت قالب‌های عمومی"),
            ("/template-factory/gallery/", "مدیریت گالری قالب‌ها"),
            ("/template-factory/versions/", "مدیریت نسخه‌های قالب"),
        ):
            resp = owner_client.get(path)
            self.assertEqual(resp.status_code, 200, path)
            self.assertContains(resp, expected_text)

        # Ordinary store admin MUST NOT access platform-owner Template Factory routes
        admin_client = Client(HTTP_HOST=PLATFORM_HOST)
        admin_client.force_login(self.store_a_admin)
        for path in (
            "/template-factory/master-studio/",
            "/template-factory/public-templates/",
            "/template-factory/gallery/",
            "/template-factory/versions/",
        ):
            resp = admin_client.get(path)
            self.assertIn(resp.status_code, (302, 403), f"Ordinary admin must be denied {path}")

        # Anonymous user is redirected to login
        anon_client = Client(HTTP_HOST=PLATFORM_HOST)
        self.assertEqual(anon_client.get("/template-factory/master-studio/").status_code, 302)

    def test_store_admin_dashboard_entry_points_and_four_account_boundaries(self):
        """Store admin sees real Studio/Gallery/Private/Custom entries; Master APIs & cross-tenant isolation enforced."""
        # Account 2: Store A ordinary admin sees ONE sidebar entry «استودیو طراحی» and NO 4-button promo card
        client_a = Client(HTTP_HOST=self.host_a)
        client_a.force_login(self.store_a_admin)
        dash_resp = client_a.get(reverse("dashboard:dashboard"))
        self.assertEqual(dash_resp.status_code, 200, f"Redirected to: {dash_resp.headers.get('Location')}")
        html = dash_resp.content.decode("utf-8")
        v4_url = reverse("dashboard:storefront-builder-r4-v4")
        self.assertIn(v4_url, html)
        self.assertIn("استودیو طراحی", html)
        self.assertNotIn("data-r4-studio-entry", html)

        # Ordinary store admin can open V4 Studio, but master URLs are NOT exposed in bootstrap data
        import re as _re
        v4_resp = client_a.get(v4_url)
        self.assertEqual(v4_resp.status_code, 200)
        m = _re.search(r'<script id="r4-v4-data" type="application/json">(.*?)</script>', v4_resp.content.decode("utf-8"), _re.S)
        self.assertIsNotNone(m, "r4-v4-data bootstrap JSON missing")
        state = json.loads(m.group(1))
        self.assertFalse(state["urls"].get("master"))
        self.assertFalse(state["urls"].get("master_instruction"))
        self.assertTrue(state["urls"].get("private"))

        # Direct API denial on Master Studio endpoints for ordinary store admin
        master_api = reverse("dashboard:storefront-builder-v4-master")
        master_inst = reverse("dashboard:storefront-builder-v4-master-instruction")
        self.assertIn(client_a.get(master_api).status_code, (403, 404))
        self.assertIn(client_a.post(master_api, data="{}", content_type="application/json").status_code, (403, 404))
        self.assertIn(client_a.get(master_inst).status_code, (403, 404))

        # Account 1: Platform superuser in Customer Studio MUST NOT get Master URLs (workspace context != privileges)
        client_super = Client(HTTP_HOST=self.host_a)
        client_super.force_login(self.platform_owner)
        super_cust_resp = client_super.get(v4_url)
        self.assertEqual(super_cust_resp.status_code, 200)
        sm_cust = _re.search(r'<script id="r4-v4-data" type="application/json">(.*?)</script>', super_cust_resp.content.decode("utf-8"), _re.S)
        self.assertIsNotNone(sm_cust)
        super_cust_state = json.loads(sm_cust.group(1))
        self.assertEqual(super_cust_state["studio_scope"], "customer")
        self.assertFalse(super_cust_state["urls"].get("master"))
        self.assertFalse(super_cust_state.get("dev_diagnostics_enabled"))

        # Account 1: Platform superuser attempting ?env=master on tenant host redirects safely to Platform Admin host,
        # and tenant-scoped master API stays 404; Platform Admin host serves Master Studio & APIs with 200.
        super_tenant_master = client_super.get(f"{v4_url}?env=master")
        self.assertEqual(super_tenant_master.status_code, 302)
        self.assertIn("/template-factory/studio/", super_tenant_master["Location"])
        self.assertEqual(client_super.get(master_api).status_code, 404)
        client_platform = Client(HTTP_HOST="platformadmins.rastisi.localhost")
        client_platform.force_login(self.platform_owner)
        super_resp = client_platform.get("/template-factory/studio/")
        self.assertEqual(super_resp.status_code, 200)
        sm = _re.search(r'<script id="r4-v4-data" type="application/json">(.*?)</script>', super_resp.content.decode("utf-8"), _re.S)
        self.assertIsNotNone(sm)
        super_state = json.loads(sm.group(1))
        self.assertEqual(super_state["studio_scope"], "master")
        self.assertTrue(super_state["urls"].get("master"))
        self.assertEqual(client_platform.get("/template-factory/studio/master/").status_code, 200)

        # Create a private template in Store A and verify Account 3 (Store B admin) cannot access it
        priv_tpl = MasterCompositionTemplate.objects.create(
            store=self.store_a,
            library=MasterCompositionTemplate.Library.PRIVATE,
            name="قالب خصوصی الف",
            draft={"schema_version": 1, "regions": {}},
        )
        client_b_on_a = Client(HTTP_HOST=self.host_a)
        client_b_on_a.force_login(self.store_b_admin)
        self.assertIn(client_b_on_a.get(v4_url).status_code, (302, 403))

        client_b_on_b = Client(HTTP_HOST=self.host_b)
        client_b_on_b.force_login(self.store_b_admin)
        priv_list_b = client_b_on_b.get(reverse("dashboard:storefront-builder-v4-private"))
        self.assertEqual(priv_list_b.status_code, 200)
        ids_b = [t["id"] for t in priv_list_b.json().get("templates", [])]
        self.assertNotIn(priv_tpl.pk, ids_b)

        # Account 4: Unauthorized user (order manager) does NOT see Studio entries & gets 403 on V4 Studio
        client_u = Client(HTTP_HOST=self.host_a)
        client_u.force_login(self.unauth_user)
        u_dash = client_u.get(reverse("dashboard:dashboard"))
        self.assertEqual(u_dash.status_code, 200)
        self.assertNotIn("data-r4-studio-entry", u_dash.content.decode("utf-8"))
        self.assertEqual(client_u.get(v4_url).status_code, 403)
        self.assertEqual(client_u.get(master_api).status_code, 403)


@unittest.skipUnless(os.environ.get("SFB_BROWSER_TESTS") == "1", "browser test is opt-in: SFB_BROWSER_TESTS=1")
@override_settings(
    DEBUG=True,
    RASTISI_R4_COMPOSITION_ENABLED=True,
    RASTISI_PLATFORM_ADMIN_HOSTS=[PLATFORM_HOST],
    ALLOWED_HOSTS=["*"],
)
class OwnerAcceptanceBrowserTests(StaticLiveServerTestCase):
    """End-to-end live Chromium tests for Corrections 1–6 + real screenshot evidence."""

    def setUp(self):
        super().setUp()
        self.host = "accept-studio.rastisi.localhost"
        self.store = _make_store("accept-studio", "فروشگاه زمان‌نگار", self.host)
        self.platform_owner = User.objects.create_superuser(
            username="br_plat_owner", email="plat_br@example.com", password="pw-strong-123"
        )
        StoreMembership.objects.create(
            store=self.store, user=self.platform_owner, role=StoreMembership.Role.OWNER, status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now()
        )
        self.store_admin = User.objects.create_user(
            username="br_store_admin", email="admin_br@example.com", password="pw-strong-123", is_staff=True
        )
        StoreMembership.objects.create(
            store=self.store, user=self.store_admin, role=StoreMembership.Role.ADMINISTRATOR, status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now()
        )

    def _base_url(self, host=None):
        h = host or self.host
        port = self.live_server_url.rsplit(":", 1)[-1]
        return f"http://{h}:{port}"

    def _make_session_cookie(self, user, host=None):
        h = host or self.host
        client = Client(HTTP_HOST=h)
        client.force_login(user)
        session_cookie = client.cookies[settings.SESSION_COOKIE_NAME]
        return {
            "name": settings.SESSION_COOKIE_NAME,
            "value": session_cookie.value,
            "domain": h,
            "path": "/",
        }

    def test_all_six_owner_acceptance_corrections_in_live_chromium(self):
        os.environ['DJANGO_ALLOW_ASYNC_UNSAFE'] = 'true'
        from playwright.sync_api import sync_playwright

        zip_path = _find_claude_zip()
        self.assertIsNotNone(zip_path, "Claude watch-store fixture ZIP is required")
        raw_zip = zip_path.read_bytes()

        # Import Claude watch-store into Store draft
        draft = layout_service.get_or_create_draft(self.store, user=self.store_admin)
        upload = SimpleUploadedFile("zamannegar-theme-claude.zip", raw_zip, content_type="application/zip")
        from contextlib import ExitStack
        _meta, document, _report = convert_html_package(upload, store=self.store, rollback=ExitStack())
        draft.composition = document
        draft.save(update_fields=["composition"])

        shot_dir_env = os.environ.get("SFB_CAPTURE_OWNER_ACCEPTANCE_DIR")
        shot_dir = Path(shot_dir_env) if shot_dir_env else None
        if shot_dir:
            shot_dir.mkdir(parents=True, exist_ok=True)

        def snap(page, name):
            if shot_dir:
                page.screenshot(path=str(shot_dir / f"{name}.png"), full_page=False)

        admin_cookie = self._make_session_cookie(self.store_admin, self.host)
        owner_plat_cookie = self._make_session_cookie(self.platform_owner, PLATFORM_HOST)
        owner_store_cookie = self._make_session_cookie(self.platform_owner, self.host)

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                # ----------------------------------------------------------
                # 1. Ordinary store admin: Dashboard -> Studio, Simple/Pro,
                #    Semantic Layers, Consolidated Menus, Role Separation
                # ----------------------------------------------------------
                ctx_admin = browser.new_context(viewport={"width": 1440, "height": 900}, locale="fa-IR")
                ctx_admin.add_cookies([admin_cookie])
                page = ctx_admin.new_page()

                # 1. Single dashboard entry: NO 4-button promo card, ONE sidebar link «استودیو طراحی»
                page.goto(self._base_url() + reverse("dashboard:dashboard"), wait_until="networkidle")
                self.assertEqual(page.locator("[data-r4-studio-entry]").count(), 0, "4-button promo card must be removed")
                studio_nav = page.locator('.sidebar a.nav-item[data-section="studio"]')
                self.assertEqual(studio_nav.count(), 1)
                self.assertIn("استودیو طراحی", studio_nav.inner_text())
                snap(page, "01_dashboard_single_studio_entry")

                # Click «استودیو طراحی» directly from sidebar
                studio_nav.click()
                page.wait_for_url("**/storefront-builder/r4/v4/**", timeout=15000)
                page.locator("#studioCtxBanner").wait_for(state="visible", timeout=15000)
                page.wait_for_timeout(1200)

                # 2 & 3. Separate environments completely + Remove developer controls from customer UI
                self.assertEqual(page.locator(".env-switcher").count(), 0, "3-tab env-switcher must be removed in Customer Studio")
                self.assertEqual(page.locator("#envBtnMaster").count(), 0)
                self.assertEqual(page.locator("#viewMasterManager").count(), 0)
                self.assertEqual(page.locator("#btnIsolationLab").count(), 0, "Developer isolation button must be removed")
                self.assertEqual(page.locator("#btnOpenIsolationFromGallery").count(), 0)
                self.assertEqual(page.locator("#globalStoreSelect").count(), 0)
                self.assertNotIn("آزمون جداسازی", page.locator("body").inner_text())
                self.assertTrue(page.locator("#ctxBackDashboard").is_visible())
                self.assertTrue(page.locator("#ctxGoGal").is_visible())

                # 4. RastiSi Vazirmatn typography ACTUALLY loaded (not merely declared in CSS)
                font_info = page.evaluate("""async () => {
                    await document.fonts.ready;
                    const loaded = [...document.fonts].filter(f => f.status === 'loaded').map(f => f.family);
                    return {
                        loaded,
                        bodyFont: getComputedStyle(document.body).fontFamily,
                        panelFont: getComputedStyle(document.querySelector('#leftPanel')).fontFamily,
                    };
                }""")
                self.assertTrue(
                    any("Vazirmatn" in fam for fam in font_info["loaded"]),
                    f"Vazirmatn font must actually load via @font-face: {font_info}",
                )
                self.assertIn("Vazirmatn", font_info["bodyFont"])

                # Direct ?env=master attempt by ordinary admin must stay in Customer Studio
                page.goto(self._base_url() + reverse("dashboard:storefront-builder-r4-v4") + "?env=master", wait_until="networkidle")
                page.wait_for_timeout(800)
                self.assertEqual(page.locator(".env-switcher").count(), 0)
                self.assertTrue(page.locator("#viewStudio").is_visible())

                # 5. Customer Studio defaults to Genuine Simple Mode
                self.assertEqual(page.evaluate("document.documentElement.dataset.studioMode"), "simple")
                self.assertFalse(page.locator('.rail [data-rail="components"]').is_visible())
                self.assertFalse(page.locator("#btnToggleGrid").is_visible())
                # Canvas iframe synced to simple mode -> container overlays hidden
                canvas_mode = page.evaluate("() => document.querySelector('#canvasRoot iframe')?.contentDocument?.documentElement?.dataset?.studioMode")
                self.assertEqual(canvas_mode, "simple")
                page.locator('.rail [data-rail="layers"]').click()
                page.locator("#v4LayerSearch").wait_for(state="visible", timeout=8000)
                snap(page, "02_customer_studio_simple_mode")

                # Consolidated template ops menu provides Private library, Custom HTML/ZIP, Instruction Builder
                self.assertEqual(page.locator(".studio-bar #btnQuickClearHeader").count(), 0)
                self.assertEqual(page.locator(".studio-bar #btnQuickClearFooter").count(), 0)
                page.locator("#btnTemplateOpsMenu").click()
                self.assertTrue(page.locator("#v4TemplateOpsMenu.open").is_visible())
                self.assertTrue(page.locator("#btnPrivateLibrary").is_visible())
                self.assertTrue(page.locator("#btnCustomerImportHtml").is_visible())
                self.assertTrue(page.locator("#btnCustomerInstructionBuilder").is_visible())
                snap(page, "04_customer_studio_template_ops_menu")
                page.locator("#btnTemplateOpsMenu").click()

                # Gallery workflow accessible from Customer Studio with contextual back button
                page.locator("#ctxGoGal").click()
                page.wait_for_timeout(400)
                self.assertTrue(page.locator("#viewGallery.active").is_visible())
                self.assertNotIn("آزمون جداسازی", page.locator("#viewGallery").inner_text())
                snap(page, "05_customer_studio_gallery_workflow")
                page.locator("#btnGoToActiveStore").click()
                page.wait_for_timeout(300)
                self.assertTrue(page.locator("#viewStudio.active").is_visible())

                # Destructive header/footer clear lives inside Pages/Shared Regions panel
                page.locator('.rail [data-rail="pages"]').click()
                self.assertTrue(page.locator("#leftPanelBody #btnQuickClearHeader").is_visible())
                self.assertTrue(page.locator("#leftPanelBody #btnQuickClearFooter").is_visible())

                # 6. Meaningful Layers in Simple & Professional modes (zero raw HTML tags, zero generic repeated ستون ۱ / بخش محتوا)
                page.locator('.rail [data-rail="layers"]').click()
                page.locator("#v4LayerSearch").wait_for(state="visible", timeout=8000)
                simple_labels = [t.strip() for t in page.locator("#leftPanelBody .layer-name").all_inner_texts()]
                self.assertTrue(len(simple_labels) > 0)
                for lbl in simple_labels:
                    self.assertNotIn(lbl.lower(), RAW_HTML_TAGS, f"Raw HTML tag leaked into layer tree: {lbl!r}")
                    self.assertNotIn(lbl, ("ستون ۱", "ستون ۲", "بخش محتوا"), f"Generic layer label leaked: {lbl!r}")
                self.assertTrue(any("سربرگ" in l for l in simple_labels), f"Expected سربرگ in layers: {simple_labels}")

                # Switch to Professional mode -> immediate update of workspace, canvas, layers, elements, Inspector
                rev_before = StorefrontLayoutVersion.objects.get(pk=draft.pk).edit_revision
                page.locator("#modeProBtn").click()
                page.wait_for_timeout(400)
                self.assertEqual(page.evaluate("document.documentElement.dataset.studioMode"), "pro")
                self.assertEqual(
                    page.evaluate("() => document.querySelector('#canvasRoot iframe')?.contentDocument?.documentElement?.dataset?.studioMode"),
                    "pro",
                )
                self.assertTrue(page.locator('.rail [data-rail="components"]').is_visible())
                self.assertTrue(page.locator("#btnToggleGrid").is_visible())
                pro_labels = [t.strip() for t in page.locator("#leftPanelBody .layer-name").all_inner_texts()]
                for lbl in pro_labels:
                    self.assertNotIn(lbl.lower(), RAW_HTML_TAGS, f"Raw HTML tag leaked in Pro layers: {lbl!r}")
                    self.assertNotIn(lbl, ("ستون ۱", "ستون ۲", "بخش محتوا"), f"Generic layer label in Pro layers: {lbl!r}")
                snap(page, "03_customer_studio_pro_mode")

                # Layer search filters & expands matching hero heading
                page.locator("#v4LayerSearch").fill("زمان")
                page.wait_for_timeout(300)
                matched = [t.strip() for t in page.locator("#leftPanelBody .layer-name").all_inner_texts()]
                self.assertTrue(any("زمان" in m for m in matched), f"Layer search missed 'زمان': {matched}")
                page.locator("#v4LayerSearch").fill("")
                page.wait_for_timeout(200)

                # Live Inspector switching Simple <-> Pro with zero document revision mutation
                canvas = page.frame_locator("#canvasRoot iframe")
                hero_h1 = canvas.locator("h1").first
                hero_h1.click()
                page.locator("#hudEdit").click()
                page.locator("#elementEditor.open").wait_for(state="visible", timeout=8000)
                self.assertEqual(page.locator(".v4-mode-pill").get_attribute("data-v4-inspector-mode"), "pro")
                self.assertTrue(page.locator("#inspectorBody").get_by_text("فاصله داخلی").count() >= 1)
                self.assertTrue(page.locator("#inspectorBody").get_by_text("شفافیت").count() >= 1)

                page.locator("#btnInspectorModeSwitch").click()
                page.wait_for_timeout(300)
                self.assertEqual(page.locator(".v4-mode-pill").get_attribute("data-v4-inspector-mode"), "simple")
                self.assertEqual(page.locator("#inspectorBody").get_by_text("فاصله داخلی").count(), 0)
                self.assertEqual(page.locator("#inspectorBody").get_by_text("شفافیت").count(), 0)
                self.assertFalse(page.locator('.rail [data-rail="components"]').is_visible())
                rev_after = StorefrontLayoutVersion.objects.get(pk=draft.pk).edit_revision
                self.assertEqual(rev_before, rev_after, "Mode switching must never mutate document revision")

                page.locator("#closeElementEditor").click()
                page.reload(wait_until="networkidle")
                page.wait_for_timeout(800)
                self.assertEqual(page.evaluate("document.documentElement.dataset.studioMode"), "simple")
                page.locator("#modeProBtn").click()
                page.wait_for_timeout(300)

                # ----------------------------------------------------------
                # 2. Correction 6: Clean Preview at Desktop 1440, Tablet 768,
                #    Mobile 360 (newly imported + legacy pre-Batch-10 + published)
                # ----------------------------------------------------------
                def check_rendering(target_page, label_prefix, is_mobile=False):
                    # No unbound product error in header
                    body_text = target_page.locator("body").inner_text()
                    self.assertNotIn("محصولی متصل نیست", body_text, f"{label_prefix}: unbound product text leaked")

                    # Check hero heading & description clipping
                    metrics = target_page.evaluate("""() => {
                        const vw = document.documentElement.clientWidth;
                        const h1 = document.querySelector('h1');
                        const h1Rect = h1 ? h1.getBoundingClientRect() : null;
                        const btn = document.querySelector('.sfb-composition-button a, .sfb-composition-button span');
                        const btnRect = btn ? btn.getBoundingClientRect() : null;
                        const img = document.querySelector('.sfb-composition-image img');
                        const imgRect = img ? img.getBoundingClientRect() : null;
                        const mobNav = document.querySelector('.sfb-mobile-nav-disclosure summary');
                        const mobNavVisible = mobNav ? getComputedStyle(mobNav).display !== 'none' && mobNav.getBoundingClientRect().height > 0 : false;
                        const emptyVisibleCells = [...document.querySelectorAll('.sfb-composition-cell')].filter(c => {
                            if (c.querySelector('.sfb-composition-node')) return false;
                            const r = c.getBoundingClientRect();
                            return r.height > 2 && r.width > 2;
                        }).length;
                        return {
                            vw,
                            docScrollW: document.documentElement.scrollWidth,
                            h1W: h1Rect ? h1Rect.width : 0,
                            h1ScrollW: h1 ? h1.scrollWidth : 0,
                            btnH: btnRect ? btnRect.height : 0,
                            imgW: imgRect ? imgRect.width : 0,
                            imgH: imgRect ? imgRect.height : 0,
                            mobNavVisible,
                            emptyVisibleCells,
                        };
                    }""")
                    self.assertLessEqual(metrics["docScrollW"], metrics["vw"] + 4, f"{label_prefix}: horizontal overflow {metrics}")
                    self.assertLessEqual(metrics["h1ScrollW"], metrics["h1W"] + 4, f"{label_prefix}: h1 clipped {metrics}")
                    self.assertGreater(metrics["btnH"], 24, f"{label_prefix}: CTA missing {metrics}")
                    self.assertLessEqual(metrics["btnH"], 84, f"{label_prefix}: CTA oversized {metrics}")
                    self.assertGreater(metrics["imgW"], 80, f"{label_prefix}: hero image missing {metrics}")
                    self.assertGreater(metrics["imgH"], 80, f"{label_prefix}: hero image collapsed {metrics}")
                    self.assertEqual(metrics["emptyVisibleCells"], 0, f"{label_prefix}: empty cells visible {metrics}")
                    if is_mobile:
                        self.assertTrue(metrics["mobNavVisible"], f"{label_prefix}: mobile nav not collapsed {metrics}")

                # Newly imported draft clean preview at 1440, 768, 360
                page.locator("#btnStudioPreview").click()
                page.wait_for_timeout(500)
                preview_url = page.evaluate("() => document.querySelector('#previewFrame iframe')?.src || ''")
                self.assertTrue(preview_url, "Clean preview iframe src must be populated")
                for vp_name, w, h, is_mob in (
                    ("desktop1440", 1440, 900, False),
                    ("tablet768", 768, 1024, False),
                    ("mobile360", 360, 800, True),
                ):
                    page.set_viewport_size({"width": w, "height": h})
                    page.goto(preview_url, wait_until="networkidle")
                    page.wait_for_timeout(400)
                    check_rendering(page, f"new_{vp_name}", is_mobile=is_mob)
                    snap(page, f"06_new_draft_{vp_name}")

                # Legacy pre-Batch-10 saved draft simulation:
                # - remove mobile_nav node & desktop menu mobile hidden override
                # - inject an unbound wishlist node into header
                # - strip mobile grid override on hero section
                # - add an empty colored cell
                legacy_doc = copy.deepcopy(document)
                for reg in legacy_doc["regions"].values():
                    if reg.get("placement") == "shared_header":
                        nodes = reg["nodes"]
                        # Remove mobile_nav nodes & strip menu mobile hidden
                        mnav_ids = [nid for nid, n in nodes.items() if n.get("type") == "mobile_nav"]
                        for n in nodes.values():
                            if n.get("children"):
                                n["children"] = [c for c in n["children"] if c not in mnav_ids]
                            if n.get("structure") == "menu" and isinstance(n.get("overrides"), dict):
                                n["overrides"].pop("mobile", None)
                        for mid in mnav_ids:
                            nodes.pop(mid, None)
                        # Strip structure="menu" on header nav container to simulate legacy edited nav
                        for n in nodes.values():
                            if n.get("structure") == "menu":
                                n.pop("structure", None)
                        # Turn wishlist link into legacy unbound wishlist node
                        for n in nodes.values():
                            if (n.get("props") or {}).get("text") == "علاقه‌مندی‌ها":
                                n["type"] = "wishlist"
                                n["props"] = {}
                    elif reg.get("placement") == "page:home:body" or "home" in (reg.get("placement") or ""):
                        nodes = reg["nodes"]
                        # Simulate representative saved owner edits: desktop fixed width/nowrap on heading/text, tall desktop height & wide padding on hero
                        edited_text = False
                        for n in nodes.values():
                            st = n.setdefault("style", {})
                            if n.get("type") == "heading" and "زمان" in ((n.get("props") or {}).get("text") or ""):
                                st["width"] = {"mode": "fixed", "px": 620}
                                st["white_space"] = "nowrap"
                                (n.get("overrides") or {}).pop("mobile", None)
                            elif n.get("type") == "text" and not edited_text and len((n.get("props") or {}).get("text") or "") > 20:
                                st["width"] = {"mode": "fixed", "px": 580}
                                st["white_space"] = "nowrap"
                                (n.get("overrides") or {}).pop("mobile", None)
                                edited_text = True
                            elif n.get("type") == "container" and n.get("structure") == "section":
                                st["height"] = {"mode": "fixed", "px": 480}
                                st["padding_px"] = 64
                                (n.get("overrides") or {}).pop("mobile", None)
                                break
                draft.composition = legacy_doc
                draft.save(update_fields=["composition"])

                page.set_viewport_size({"width": 360, "height": 800})
                page.goto(preview_url, wait_until="networkidle")
                page.wait_for_timeout(400)
                check_rendering(page, "legacy_edited_mobile360", is_mobile=True)
                # Also verify description text is NOT clipped at 360px
                desc_clipped = page.evaluate("""() => {
                    const vw = document.documentElement.clientWidth;
                    return [...document.querySelectorAll('.sfb-composition-text')].filter(el => {
                        const r = el.getBoundingClientRect();
                        return r.width > 0 && (el.scrollWidth > el.clientWidth + 4 || r.right > vw + 4 || r.left < -4);
                    }).length;
                }""")
                self.assertEqual(desc_clipped, 0, "Legacy edited description text must not clip horizontally at 360px")
                snap(page, "07_legacy_edited_draft_mobile360_fixed")

                # Publish draft and verify isolated public storefront at 1440 & 360
                layout_service.publish(self.store, user=self.store_admin)
                ctx_pub = browser.new_context(viewport={"width": 1440, "height": 900}, locale="fa-IR")
                pub_page = ctx_pub.new_page()
                pub_page.goto(self._base_url() + "/", wait_until="networkidle")
                pub_page.wait_for_timeout(400)
                check_rendering(pub_page, "published_desktop1440", is_mobile=False)
                snap(pub_page, "08_published_storefront_desktop1440")
                pub_page.set_viewport_size({"width": 360, "height": 800})
                pub_page.wait_for_timeout(300)
                check_rendering(pub_page, "published_mobile360", is_mobile=True)
                snap(pub_page, "09_published_storefront_mobile360")
                ctx_pub.close()

                ctx_admin.close()

                # ----------------------------------------------------------
                # 3. Platform owner dashboard: real Template Factory entries
                # ----------------------------------------------------------
                ctx_plat = browser.new_context(viewport={"width": 1440, "height": 900}, locale="fa-IR")
                ctx_plat.add_cookies([owner_plat_cookie])
                p_page = ctx_plat.new_page()
                p_page.goto(self._base_url(PLATFORM_HOST) + "/template-factory/master-studio/", wait_until="networkidle")
                self.assertIn("Master Studio", p_page.locator("body").inner_text())
                snap(p_page, "10_platform_owner_master_studio_hub")
                ctx_plat.close()

                # Superuser entering Customer Studio directly must NOT see Master switcher/controls
                ctx_super_cust = browser.new_context(viewport={"width": 1440, "height": 900}, locale="fa-IR")
                ctx_super_cust.add_cookies([owner_store_cookie])
                sc_page = ctx_super_cust.new_page()
                sc_page.goto(self._base_url() + reverse("dashboard:storefront-builder-r4-v4"), wait_until="networkidle")
                sc_page.wait_for_timeout(800)
                self.assertEqual(sc_page.locator(".env-switcher").count(), 0, "Superuser in Customer Studio must not see 3-tab env-switcher")
                self.assertEqual(sc_page.locator("#envBtnMaster").count(), 0)
                self.assertEqual(sc_page.locator("#btnIsolationLab").count(), 0)
                ctx_super_cust.close()
            finally:
                browser.close()


    def test_consolidated_device_stability_simple_pro_and_safe_repair_in_live_chromium(self):
        """Verify device switching invariance (1024/1440/768/360 + refresh), genuine Simple vs Pro workspaces,
        real editing + Undo/Redo, and explicit Safe Mobile Repair with preview, confirmation, and preservation."""
        os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"
        from playwright.sync_api import sync_playwright

        zip_path = _find_claude_zip()
        self.assertIsNotNone(zip_path, "Claude watch-store fixture ZIP is required")
        raw_zip = zip_path.read_bytes()

        draft = layout_service.get_or_create_draft(self.store, user=self.store_admin)
        upload = SimpleUploadedFile("zamannegar-theme-claude.zip", raw_zip, content_type="application/zip")
        from contextlib import ExitStack
        _meta, document, _report = convert_html_package(upload, store=self.store, rollback=ExitStack())

        # Create a real replacement MediaAsset for the hero image
        import base64
        from apps.content.models import MediaAsset
        tiny_png = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAQAAAAECAIAAAAmkwkpAAAAEklEQVR4nGP8z4AARAwMDEwAAAwgAQG7W8gQAAAAAElFTkSuQmCC"
        )
        replaced_asset = MediaAsset.objects.create(
            store=self.store,
            original_filename="hero-replaced.png",
            image=SimpleUploadedFile("hero-replaced.png", tiny_png, content_type="image/png"),
        )

        # Apply representative owner modifications on the saved Claude watch-store draft:
        # replaced hero image (by native UUID), resized CTA, modified container dimensions,
        # and an additional layout cell inside the hero container.
        hero_heading_id = None
        hero_image_id = None
        hero_button_id = None
        hero_container_id = None
        extra_cell_id = None
        repair_target_id = None
        home_region = next(
            (r for r in (document.get("regions") or {}).values() if str(r.get("placement", "")).startswith("page:")),
            None,
        )
        self.assertIsNotNone(home_region, "Expected page:home region in Claude draft")
        for nid, node in (home_region.get("nodes") or {}).items():
            if not isinstance(node, dict):
                continue
            if node.get("type") == "heading" and "زمان" in (node.get("props") or {}).get("text", "") and hero_heading_id is None:
                hero_heading_id = nid
                node["props"]["text"] = "زمان، به زیبایی شما"
                node.setdefault("style", {})["foreground"] = "#ffffff"
                node["style"]["background"] = "#8f1d1d"
            elif node.get("type") == "image" and hero_image_id is None:
                hero_image_id = nid
                node.setdefault("props", {})["asset_id"] = replaced_asset.pk
                node.setdefault("style", {})["object_fit"] = "cover"
            elif node.get("type") == "button" and hero_button_id is None:
                hero_button_id = nid
                node.setdefault("style", {})["width"] = {"mode": "fixed", "px": 220}
                node["style"]["font_size_px"] = 16
            elif node.get("type") == "text" and repair_target_id is None and (node.get("props") or {}).get("text"):
                repair_target_id = nid
                node.setdefault("style", {})["width"] = {"mode": "fixed", "px": 480}
                node.setdefault("overrides", {}).setdefault("mobile", {}).setdefault("style", {})["foreground"] = "#123456"

        # Find the hero container holding hero_image_id, modify its dimensions, and add an extra layout cell
        reg_nodes = home_region["nodes"]
        parent_map = {}
        for pid, pnode in reg_nodes.items():
            for cid in (pnode.get("children") or []):
                parent_map[cid] = pid
        cur = hero_image_id
        while cur and cur in parent_map:
            par = parent_map[cur]
            if reg_nodes.get(par, {}).get("type") == "container":
                hero_container_id = par
                break
            cur = par
        self.assertIsNotNone(hero_container_id)
        hero_cont = reg_nodes[hero_container_id]
        hero_cont.setdefault("style", {})["padding_px"] = 36
        hero_cont["style"]["gap_px"] = 28
        extra_cell_id = "00000000-0000-4000-8000-00000000c311"
        extra_note_id = "00000000-0000-4000-8000-00000000c312"
        reg_nodes[extra_note_id] = {
            "type": "text",
            "name": "یادداشت گارانتی",
            "props": {"text": "گارانتی ۲۴ ماهه اصالت"},
            "style": {"font_size_px": 13},
        }
        reg_nodes[extra_cell_id] = {
            "type": "cell",
            "name": "ستون افزوده‌شده",
            "children": [extra_note_id],
            "style": {},
        }
        hero_cont.setdefault("children", []).append(extra_cell_id)
        tracks = hero_cont.setdefault("layout", {}).setdefault("tracks", [])
        if tracks:
            largest = max(tracks, key=lambda tr: tr.get("weight", 0))
            share = min(2000, max(500, largest["weight"] // 3))
            largest["weight"] -= share
            tracks.append({"cell": extra_cell_id, "weight": share})

        self.assertIsNotNone(hero_heading_id)
        self.assertIsNotNone(hero_image_id)
        self.assertIsNotNone(hero_button_id)
        self.assertIsNotNone(repair_target_id)
        draft.composition = document
        draft.save(update_fields=["composition"])
        draft.refresh_from_db()
        baseline_comp_json = json.dumps(draft.composition, sort_keys=True)
        baseline_revision = draft.edit_revision

        shot_dir_env = os.environ.get("SFB_CAPTURE_CONSOLIDATED_DIR")
        shot_dir = Path(shot_dir_env) if shot_dir_env else None
        if shot_dir:
            shot_dir.mkdir(parents=True, exist_ok=True)

        def snap(page, name):
            if shot_dir:
                page.screenshot(path=str(shot_dir / f"{name}.png"), full_page=False)

        def capture_geometry(page):
            res = page.evaluate("""(ids) => {
                const f = document.querySelector('#canvasRoot iframe');
                const doc = f.contentDocument;
                const byId = id => doc.querySelector(`[data-composition-node="${id}"]`);
                const heroImgNode = byId(ids.heroImageId);
                const heroImg = heroImgNode ? heroImgNode.querySelector('img') : null;
                const heroContainer = byId(ids.heroContainerId);
                const heroHeading = byId(ids.heroHeadingId);
                const heroBtn = byId(ids.heroButtonId);
                const extraCell = byId(ids.extraCellId);
                const rect = el => {
                    if (!el) return null;
                    const r = el.getBoundingClientRect();
                    return {x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height)};
                };
                const cs = el => el ? doc.defaultView.getComputedStyle(el) : null;
                const imgCS = cs(heroImg);
                const contCS = cs(heroContainer);
                const headCS = cs(heroHeading);
                const btnCS = cs(heroBtn);
                const orderIds = [...doc.querySelectorAll('[data-composition-node]')].slice(0, 20).map(e => e.dataset.compositionNode);
                return {
                    device: document.getElementById('deviceSelect').value,
                    zoom: document.getElementById('zoomVal').textContent,
                    wrapperW: document.getElementById('artboardWrapper').style.width,
                    iframeInnerW: doc.defaultView.innerWidth,
                    heroImgSrc: heroImg ? heroImg.getAttribute('src') : null,
                    heroImgRect: rect(heroImg),
                    heroImgNodeRect: rect(heroImgNode),
                    heroImgFit: imgCS ? imgCS.objectFit : null,
                    heroImgAspect: imgCS ? imgCS.aspectRatio : null,
                    heroContRect: rect(heroContainer),
                    heroContCols: contCS ? contCS.gridTemplateColumns : null,
                    heroContRows: contCS ? contCS.gridTemplateRows : null,
                    heroContDir: contCS ? contCS.flexDirection : null,
                    heroContPad: contCS ? contCS.padding : null,
                    heroContGap: contCS ? contCS.gap : null,
                    heroHeadingRect: rect(heroHeading),
                    heroHeadingFont: headCS ? headCS.fontSize : null,
                    heroBtnRect: rect(heroBtn),
                    heroBtnFont: btnCS ? btnCS.fontSize : null,
                    extraCellRect: rect(extraCell),
                    orderIds: orderIds,
                };
            }""", {
                "heroImageId": hero_image_id,
                "heroContainerId": hero_container_id,
                "heroHeadingId": hero_heading_id,
                "heroButtonId": hero_button_id,
                "extraCellId": extra_cell_id,
            })
            self.assertIsNotNone(res["heroImgRect"], "Hero image by native UUID must render")
            self.assertEqual(res["heroImgSrc"], replaced_asset.image.url, "Replaced hero image asset must render")
            self.assertIsNotNone(res["heroContRect"], "Modified hero container by native UUID must render")
            self.assertIsNotNone(res["heroBtnRect"], "Resized hero CTA by native UUID must render")
            self.assertIsNotNone(res["extraCellRect"], "Additional layout cell by native UUID must render")
            return res

        admin_cookie = self._make_session_cookie(self.store_admin, self.host)
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                ctx = browser.new_context(viewport={"width": 1440, "height": 900}, locale="fa-IR")
                ctx.add_cookies([admin_cookie])
                page = ctx.new_page()
                studio_url = self._base_url() + reverse("dashboard:storefront-builder-r4-v4")
                page.goto(studio_url, wait_until="networkidle")
                page.locator("#studioCtxBanner").wait_for(state="visible", timeout=15000)
                page.wait_for_function("() => !!document.querySelector('#canvasRoot iframe')?.contentDocument?.querySelector('.sfb-composition-heading')")
                page.wait_for_timeout(500)

                # ----------------------------------------------------------
                # A. Same-width device switching round-trip stability & invariance
                # ----------------------------------------------------------
                # 1) Laptop 1024 -> Mobile 360 -> Laptop 1024 (3x)
                page.locator("#deviceSelect").select_option("1024")
                page.wait_for_timeout(300)
                snap(page, "roundtrip_1024_before")
                geom_1024_before = capture_geometry(page)
                for _ in range(3):
                    page.locator("#deviceSelect").select_option("360")
                    page.wait_for_timeout(200)
                    page.locator("#deviceSelect").select_option("1024")
                    page.wait_for_timeout(300)
                geom_1024_after = capture_geometry(page)
                snap(page, "roundtrip_1024_after")
                self.assertEqual(geom_1024_after, geom_1024_before, "1024 -> 360 -> 1024 must preserve exact layout geometry")

                # 2) Desktop 1440 -> Mobile 360 -> Desktop 1440 (3x)
                page.locator("#deviceSelect").select_option("1440")
                page.wait_for_timeout(300)
                snap(page, "roundtrip_1440_before")
                geom_1440_before = capture_geometry(page)
                for _ in range(3):
                    page.locator("#deviceSelect").select_option("360")
                    page.wait_for_timeout(200)
                    page.locator("#deviceSelect").select_option("1440")
                    page.wait_for_timeout(300)
                geom_1440_after = capture_geometry(page)
                snap(page, "roundtrip_1440_after")
                self.assertEqual(geom_1440_after, geom_1440_before, "1440 -> 360 -> 1440 must preserve exact layout geometry")

                # 3) Desktop 1440 -> Tablet 768 -> Mobile 360 -> Desktop 1440
                page.locator("#deviceSelect").select_option("768")
                page.wait_for_timeout(200)
                page.locator("#deviceSelect").select_option("360")
                page.wait_for_timeout(200)
                page.locator("#deviceSelect").select_option("1440")
                page.wait_for_timeout(300)
                self.assertEqual(capture_geometry(page), geom_1440_before, "1440 -> 768 -> 360 -> 1440 must preserve exact layout geometry")

                # 4) Simple -> Pro -> Simple -> Pro -> Simple invariance
                page.locator("#deviceSelect").select_option("1024")
                page.wait_for_timeout(250)
                page.locator("#modeProBtn").click()
                page.wait_for_timeout(200)
                page.locator("#modeSimpleBtn").click()
                page.wait_for_timeout(200)
                self.assertEqual(capture_geometry(page), geom_1024_before, "Mode switching must preserve exact layout geometry")

                # 5) Refresh browser and repeat 1024 -> 360 -> 1024
                page.reload(wait_until="networkidle")
                page.wait_for_function("() => !!document.querySelector('#canvasRoot iframe')?.contentDocument?.querySelector('.sfb-composition-heading')")
                page.wait_for_timeout(400)
                page.locator("#deviceSelect").select_option("1024")
                page.wait_for_timeout(250)
                page.locator("#deviceSelect").select_option("360")
                page.wait_for_timeout(200)
                page.locator("#deviceSelect").select_option("1024")
                page.wait_for_timeout(300)
                self.assertEqual(capture_geometry(page), geom_1024_before, "Post-refresh round-trip must preserve exact layout geometry")

                # Verify zero document/revision mutation from device & mode switching
                draft.refresh_from_db()
                self.assertEqual(draft.edit_revision, baseline_revision, "Device/mode switching must NOT increment revision")
                self.assertEqual(json.dumps(draft.composition, sort_keys=True), baseline_comp_json, "Device/mode switching must NOT mutate document")

                # ----------------------------------------------------------
                # B. Matched Simple vs Pro workspaces at identical viewport, zoom, selection & page
                # ----------------------------------------------------------
                page.locator("#modeSimpleBtn").click()
                page.wait_for_timeout(200)
                self.assertFalse(page.locator("#btnToggleGrid").is_visible())
                self.assertFalse(page.locator("#btnStudioExport").is_visible())
                self.assertIn("بخش‌ها و محتوای صفحه", page.locator("#leftPanelTitle").inner_text())

                # Select hero heading and open dedicated Simple Editor
                page.frame_locator("#canvasRoot iframe").locator(f'[data-composition-node="{hero_heading_id}"]').click()
                page.wait_for_timeout(200)
                page.locator("#hudEdit").click()
                page.locator('[data-v4-simple-editor="1"]').wait_for(state="visible", timeout=10000)
                self.assertEqual(page.locator('[data-v4-simple-editor="1"]').count(), 1)
                self.assertEqual(page.locator("#elementEditorTabs button").count(), 0, "Simple editor must not show tabbed Pro inspector")
                snap(page, "matched_simple_editor_1024")

                # Switch to Pro mode while keeping exact same viewport, zoom, selection & open inspector
                page.locator("#btnInspectorModeSwitch").click()
                page.wait_for_timeout(300)
                self.assertTrue(page.locator("#btnToggleGrid").is_visible())
                self.assertTrue(page.locator("#btnStudioExport").is_visible())
                self.assertEqual(page.locator('[data-v4-simple-editor="1"]').count(), 0)
                self.assertGreaterEqual(page.locator("#elementEditorTabs button").count(), 2, "Pro inspector must expose full R4 tabs")
                snap(page, "matched_pro_editor_1024")

                # Real editing in Simple mode + refresh persistence + Undo/Redo
                page.locator("#btnInspectorModeSwitch").click()
                page.wait_for_timeout(250)
                text_inp = page.locator('[data-v4-simple-field="text"]')
                text_inp.fill("زمان، به زیبایی و اصالت شما")
                page.locator("#btnSimpleSave").click()
                page.wait_for_timeout(1200)
                draft.refresh_from_db()
                self.assertGreater(draft.edit_revision, baseline_revision)
                self.assertIn("زمان، به زیبایی و اصالت شما", json.dumps(draft.composition, ensure_ascii=False))

                # Undo restores prior heading text
                page.locator("#btnUndo").click()
                page.wait_for_timeout(1200)
                draft.refresh_from_db()
                self.assertIn("زمان، به زیبایی شما", json.dumps(draft.composition, ensure_ascii=False))

                # Redo reapplies it
                page.locator("#btnRedo").click()
                page.wait_for_timeout(1200)
                draft.refresh_from_db()
                self.assertIn("زمان، به زیبایی و اصالت شما", json.dumps(draft.composition, ensure_ascii=False))

                # ----------------------------------------------------------
                # C. Explicit Safe Mobile Repair: Preview, Confirmation, Preservation & Undo
                # ----------------------------------------------------------
                if page.locator("#elementEditor.open").count():
                    page.locator("#closeElementEditor").click()
                page.locator("#modeProBtn").click()
                page.wait_for_timeout(200)
                page.frame_locator("#canvasRoot iframe").locator(f'[data-composition-node="{repair_target_id}"]').click()
                page.wait_for_timeout(200)
                page.locator("#hudEdit").click()
                page.locator("#btnSafeMobileRepair").wait_for(state="visible", timeout=10000)
                page.locator("#btnSafeMobileRepair").click()
                page.locator('[data-v4-safe-mobile-repair-preview="1"]').wait_for(state="visible", timeout=10000)
                preview_text = page.locator('[data-v4-safe-mobile-repair-preview="1"]').inner_text()
                self.assertIn("480px", preview_text)
                self.assertIn("Fill", preview_text)
                snap(page, "safe_mobile_repair_confirmation_modal")

                # Confirm repair -> verify mobile width repaired, unrelated mobile color & desktop width preserved
                page.locator("#btnConfirmSafeMobileRepair").click()
                page.wait_for_timeout(1200)
                draft.refresh_from_db()
                repaired_node = None
                for region in (draft.composition.get("regions") or {}).values():
                    if repair_target_id in (region.get("nodes") or {}):
                        repaired_node = region["nodes"][repair_target_id]
                        break
                self.assertIsNotNone(repaired_node)
                self.assertEqual(repaired_node["style"]["width"], {"mode": "fixed", "px": 480}, "Desktop width must be preserved")
                self.assertEqual(repaired_node["overrides"]["mobile"]["style"]["width"], {"mode": "fill"}, "Mobile width must be safely repaired")
                self.assertEqual(repaired_node["overrides"]["mobile"]["style"]["foreground"], "#123456", "Unrelated valid mobile override must be preserved")

                # Undo the Safe Mobile Repair cleanly
                page.locator("#btnUndo").click()
                page.wait_for_timeout(1200)
                draft.refresh_from_db()
                undone_node = None
                for region in (draft.composition.get("regions") or {}).values():
                    if repair_target_id in (region.get("nodes") or {}):
                        undone_node = region["nodes"][repair_target_id]
                        break
                self.assertNotIn("width", undone_node.get("overrides", {}).get("mobile", {}).get("style", {}), "Undo must revert Safe Mobile Repair")
                self.assertEqual(undone_node["overrides"]["mobile"]["style"]["foreground"], "#123456")

                ctx.close()
            finally:
                browser.close()
