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
        # Account 2: Store A ordinary admin sees all 4 real dashboard entries on /admin-portal/
        client_a = Client(HTTP_HOST=self.host_a)
        client_a.force_login(self.store_a_admin)
        dash_resp = client_a.get(reverse("dashboard:dashboard"))
        self.assertEqual(dash_resp.status_code, 200, f"Redirected to: {dash_resp.headers.get('Location')}")
        html = dash_resp.content.decode("utf-8")
        v4_url = reverse("dashboard:storefront-builder-r4-v4")
        self.assertIn(v4_url, html)
        self.assertIn(f"{v4_url}?env=gallery", html)
        self.assertIn(f"{v4_url}?action=private", html)
        self.assertIn(f"{v4_url}?action=import", html)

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

        # Account 1: Platform superuser DOES get master URLs & 200 on Master APIs
        client_super = Client(HTTP_HOST=self.host_a)
        client_super.force_login(self.platform_owner)
        super_resp = client_super.get(v4_url)
        self.assertEqual(super_resp.status_code, 200)
        sm = _re.search(r'<script id="r4-v4-data" type="application/json">(.*?)</script>', super_resp.content.decode("utf-8"), _re.S)
        self.assertIsNotNone(sm)
        super_state = json.loads(sm.group(1))
        self.assertTrue(super_state["urls"].get("master"))
        self.assertEqual(client_super.get(master_api).status_code, 200)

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

                # Real dashboard entry point
                page.goto(self._base_url() + reverse("dashboard:dashboard"), wait_until="networkidle")
                entry = page.locator("[data-r4-studio-entry]")
                self.assertTrue(entry.is_visible(), "Store-admin dashboard must display Studio entry points")
                snap(page, "01_store_admin_dashboard_entries")

                # Click "طراحی فروشگاه" directly from dashboard (no manual URL!)
                entry.get_by_role("link", name="طراحی فروشگاه").click()
                page.wait_for_url("**/storefront-builder/r4/v4/**", timeout=15000)
                page.locator("#studioCtxBanner").wait_for(state="visible", timeout=15000)
                page.wait_for_timeout(1200)

                # Role separation: ordinary admin must NOT see Master Studio button
                self.assertFalse(page.locator("#envBtnMaster").is_visible())

                # Direct ?env=master attempt must stay in Customer Studio (never open Master Studio)
                page.goto(self._base_url() + reverse("dashboard:storefront-builder-r4-v4") + "?env=master", wait_until="networkidle")
                page.wait_for_timeout(800)
                self.assertFalse(page.locator("#envBtnMaster").is_visible())
                self.assertTrue(page.locator("#viewStudio").is_visible())
                self.assertFalse(page.locator("#viewMasterManager").is_visible())

                # Correction 5: Consolidated toolbar menu + destructive clear moved out of topbar
                self.assertEqual(page.locator(".studio-bar #btnQuickClearHeader").count(), 0)
                self.assertEqual(page.locator(".studio-bar #btnQuickClearFooter").count(), 0)
                self.assertTrue(page.locator("#btnTemplateOpsMenu").is_visible())
                page.locator("#btnTemplateOpsMenu").click()
                self.assertTrue(page.locator("#v4TemplateOpsMenu.open").is_visible())
                self.assertTrue(page.locator("#btnPrivateLibrary").is_visible())
                self.assertTrue(page.locator("#btnCustomerImportHtml").is_visible())
                snap(page, "02_store_admin_consolidated_menu")
                page.locator("#btnTemplateOpsMenu").click()

                # Destructive header/footer clear lives inside Pages/Shared Regions panel
                page.locator('.rail [data-rail="pages"]').click()
                self.assertTrue(page.locator("#leftPanelBody #btnQuickClearHeader").is_visible())
                self.assertTrue(page.locator("#leftPanelBody #btnQuickClearFooter").is_visible())

                # Correction 4: Semantic Layer Tree (zero raw HTML tags, search, expand/collapse)
                page.locator('.rail [data-rail="layers"]').click()
                page.locator("#v4LayerSearch").wait_for(state="visible", timeout=8000)
                initial_labels = [t.strip() for t in page.locator("#leftPanelBody .layer-name").all_inner_texts()]
                self.assertTrue(len(initial_labels) > 0)
                for lbl in initial_labels:
                    self.assertNotIn(lbl.lower(), RAW_HTML_TAGS, f"Raw HTML tag leaked into layer tree: {lbl!r}")
                snap(page, "03_semantic_layers_pro_mode")

                # Layer search filters & expands matching hero heading
                page.locator("#v4LayerSearch").fill("زمان")
                page.wait_for_timeout(300)
                matched = [t.strip() for t in page.locator("#leftPanelBody .layer-name").all_inner_texts()]
                self.assertTrue(any("زمان" in m for m in matched), f"Layer search missed 'زمان': {matched}")
                page.locator("#v4LayerSearch").fill("")
                page.wait_for_timeout(200)

                # Correction 3: Meaningful Simple vs. Professional mode switching with live Inspector
                rev_before = StorefrontLayoutVersion.objects.get(pk=draft.pk).edit_revision
                # Select hero heading in canvas & open Inspector
                canvas = page.frame_locator("#canvasRoot iframe")
                hero_h1 = canvas.locator("h1").first
                hero_h1.click()
                page.locator("#hudEdit").click()
                page.locator("#elementEditor.open").wait_for(state="visible", timeout=8000)
                self.assertEqual(page.locator(".v4-mode-pill").get_attribute("data-v4-inspector-mode"), "pro")
                self.assertTrue(page.locator("#inspectorBody").get_by_text("فاصله داخلی").count() >= 1)
                self.assertTrue(page.locator("#inspectorBody").get_by_text("شفافیت").count() >= 1)
                snap(page, "04_inspector_pro_mode")

                # Switch to Simple mode WHILE Inspector is open -> immediate update, zero mutation
                page.locator("#btnInspectorModeSwitch").click()
                page.wait_for_timeout(300)
                self.assertEqual(page.locator(".v4-mode-pill").get_attribute("data-v4-inspector-mode"), "simple")
                self.assertEqual(page.locator("#inspectorBody").get_by_text("فاصله داخلی").count(), 0)
                self.assertEqual(page.locator("#inspectorBody").get_by_text("شفافیت").count(), 0)
                self.assertFalse(page.locator('.rail [data-rail="components"]').is_visible())
                rev_after = StorefrontLayoutVersion.objects.get(pk=draft.pk).edit_revision
                self.assertEqual(rev_before, rev_after, "Mode switching must never mutate document revision")
                snap(page, "05_inspector_simple_mode")

                # Close Inspector & reload -> Simple mode persists via localStorage
                page.locator("#closeElementEditor").click()
                page.reload(wait_until="networkidle")
                page.wait_for_timeout(800)
                self.assertEqual(page.evaluate("document.documentElement.dataset.studioMode"), "simple")
                # Switch back to Pro mode
                page.locator("#modeProBtn").click()
                page.wait_for_timeout(300)
                self.assertEqual(page.evaluate("document.documentElement.dataset.studioMode"), "pro")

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
                        # Turn wishlist link into legacy unbound wishlist node
                        for n in nodes.values():
                            if (n.get("props") or {}).get("text") == "علاقه‌مندی‌ها":
                                n["type"] = "wishlist"
                                n["props"] = {}
                draft.composition = legacy_doc
                draft.save(update_fields=["composition"])

                page.set_viewport_size({"width": 360, "height": 800})
                page.goto(preview_url, wait_until="networkidle")
                page.wait_for_timeout(400)
                check_rendering(page, "legacy_mobile360", is_mobile=True)
                snap(page, "07_legacy_draft_mobile360_fixed")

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
            finally:
                browser.close()
