"""Real-browser (Playwright + Chromium) end-to-end test for Master Studio HTML/ZIP
import, stale-slot reset, node editing, reload persistence, Undo/Redo,
diagnostics modal, Gallery publication, and isolated Store installation.

Opt-in: ``SFB_BROWSER_TESTS=1 python manage.py test apps.storefront_builder.tests.test_html_master_browser``.
"""

from io import BytesIO
import os
from pathlib import Path
import tempfile
import unittest
import zipfile

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.catalog.models import Category, Product, Vendor
from apps.content.models import MediaAsset
from apps.core.models import ShopSettings
from apps.stores.models import Store, StoreMembership
from apps.stores.services.platform_code_service import generate_unique_platform_code

from ..models import MasterCompositionTemplate
from ..services import layout_service
from .test_html_template_import import make_valid_png_bytes

try:  # pragma: no cover
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None

os.environ.setdefault("DJANGO_ALLOW_ASYNC_UNSAFE", "true")
MASTER_HOST = f"html-ui-master.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"
CUSTOMER_HOST = f"html-ui-customer.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"
BROWSER_CANDIDATES = (
    os.environ.get("SFB_BROWSER_PATH", ""),
    "/usr/bin/chromium",
    "/opt/pw-browsers/chromium-1194/chrome-linux/chrome",
)


def _browser_path():
    for path in BROWSER_CANDIDATES:
        if path and Path(path).exists():
            return path
    return None


@unittest.skipUnless(os.environ.get("SFB_BROWSER_TESTS") == "1", "browser test is opt-in: SFB_BROWSER_TESTS=1")
@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
@override_settings(
    DEBUG=True,
    RASTISI_R4_COMPOSITION_ENABLED=True,
    ALLOWED_HOSTS=[MASTER_HOST, CUSTOMER_HOST, ".localhost", "127.0.0.1"],
)
class HtmlMasterStudioBrowserTests(StaticLiveServerTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        executable = _browser_path()
        if not executable:
            raise unittest.SkipTest("No Chromium binary available")
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(
            executable_path=executable, args=["--no-sandbox", "--disable-gpu", "--no-proxy-server", f"--host-resolver-rules=MAP {MASTER_HOST} 127.0.0.1, MAP {CUSTOMER_HOST} 127.0.0.1"],
        )

    @classmethod
    def tearDownClass(cls):
        try:
            cls.browser.close()
        finally:
            cls.pw.stop()
            super().tearDownClass()

    def _make_store(self, name, slug, product_name, price, *, superuser=False):
        user = get_user_model().objects.create_user(slug, password="pw", is_staff=superuser, is_superuser=superuser)
        store = Store.objects.create(
            name=name, slug=slug, admin_subdomain=slug, status=Store.Status.ACTIVE,
            platform_code=generate_unique_platform_code(),
        )
        ShopSettings.provision_for(store)
        StoreMembership.objects.create(
            store=store, user=user, role=StoreMembership.Role.OWNER,
            status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now(),
        )
        vendor = Vendor.objects.create(store=store, name=f"فروشنده {slug}", slug=f"v-{slug}")
        category = Category.objects.create(store=store, name=f"دسته {slug}", slug=f"c-{slug}", is_active=True)
        product = Product.objects.create(
            store=store, vendor=vendor, category=category,
            name=product_name, slug=f"p-{slug}", sku=f"SKU-{slug.upper()}",
            price=price, stock=10, status=Product.Status.ACTIVE,
        )
        draft = layout_service.get_or_create_draft(store, user=user)
        return store, user, product, draft

    def _write_zip(self, directory: Path, filename: str, *, with_slot: bool) -> str:
        buf = BytesIO()
        png = make_valid_png_bytes(width=8, height=8, rgb=(70, 120, 210))
        slot_html = (
            '<article class="product-card" data-product-slot="0">'
            '<div data-r4-element="product_title"></div>'
            '<div data-r4-element="product_price"></div>'
            '<button data-r4-element="add_to_cart">خرید</button>'
            '</article>'
        ) if with_slot else ""
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("site/styles.css", ".hero{padding:20px;background-color:#f8fafc;}")
            zf.writestr("site/assets/hero.png", png)
            zf.writestr(
                "site/index.html",
                '<!doctype html><html lang="fa" dir="rtl"><head><title>قالب مرورگر HTML</title>'
                '<link rel="stylesheet" href="styles.css"></head><body>'
                '<script>window.__htmlImportExecuted = true;</script>'
                '<header><a class="store-logo" href="/">فروشگاه مرورگر</a></header>'
                '<main><section class="hero"><img src="assets/hero.png" alt="بنر">'
                '<h1>تیتر اولیه مرورگر</h1></section>'
                f'{slot_html}</main><footer><p>پاورقی مرورگر</p></footer></body></html>',
            )
        target = directory / filename
        target.write_bytes(buf.getvalue())
        return str(target)

    def test_master_studio_html_import_edit_undo_redo_diagnostics_gallery_and_install(self):
        self.master_store, self.admin_user, self.master_product, _ = self._make_store(
            "مستر مرورگر", "html-ui-master", "محصول مستر مرورگر", 200000, superuser=True,
        )
        self.cust_store, self.cust_user, self.cust_product, self.cust_draft = self._make_store(
            "مشتری مرورگر", "html-ui-customer", "محصول واقعی مشتری", 350000, superuser=False,
        )

        # Authenticate Django test client to transfer session cookie to Playwright
        admin_client = Client(HTTP_HOST=MASTER_HOST)
        admin_client.force_login(self.admin_user)
        session_cookie = admin_client.cookies[settings.SESSION_COOKIE_NAME].value

        port = self.live_server_url.rsplit(":", 1)[1]
        base_master_url = f"http://{MASTER_HOST}:{port}"
        editor_path = reverse("dashboard:storefront-builder-r4-v4")

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            zip_with_slot = self._write_zip(tmp, "commercial.zip", with_slot=True)
            zip_no_slot = self._write_zip(tmp, "basic.zip", with_slot=False)

            ctx = self.browser.new_context(viewport={"width": 1440, "height": 900})
            ctx.add_cookies([{
                "name": settings.SESSION_COOKIE_NAME,
                "value": session_cookie,
                "domain": MASTER_HOST,
                "path": "/",
            }])
            page = ctx.new_page()
            page.goto(base_master_url + editor_path, wait_until="networkidle")

            # 1. Switch to Master Studio environment & open HTML/ZIP import modal
            page.locator('[data-env="master"]').click()
            page.locator('#btnImportTemplateHtml').click()
            page.locator('#masterHtmlImportFile').wait_for(state="visible")

            # 2. Upload commercial.zip & run preflight
            page.locator('#masterHtmlImportFile').set_input_files(zip_with_slot)
            page.get_by_role("button", name="بررسی بسته و شناسایی عناصر").click()
            page.locator('#masterHtmlSlotsBox select').wait_for(state="visible")

            # 3. Change file after preflight -> verify stale product-slot pickers are cleared
            page.locator('#masterHtmlImportFile').set_input_files(zip_no_slot)
            self.assertEqual(page.locator('#masterHtmlSlotsBox select').count(), 0)

            # 4. Re-upload commercial.zip, re-run preflight, map slot 0, and import
            page.locator('#masterHtmlImportFile').set_input_files(zip_with_slot)
            page.get_by_role("button", name="بررسی بسته و شناسایی عناصر").click()
            slot_select = page.locator('#masterHtmlSlotsBox select').first
            slot_select.wait_for(state="visible")
            slot_select.select_option(str(self.master_product.pk))

            page.get_by_role("button", name="تبدیل و ورود به Master Studio").click()
            page.wait_for_url("**?master=*", timeout=15000)

            # 5. Verify imported script NEVER executed in authenticated Studio
            self.assertIsNone(page.evaluate("() => window.__htmlImportExecuted"))

            # 6. Select imported heading inside canvas iframe, edit text, save, reload, verify persistence
            canvas_frame = page.frame_locator("#canvasFrame")
            heading = canvas_frame.locator('h1:has-text("تیتر اولیه مرورگر")').first
            heading.wait_for(state="visible", timeout=15000)
            heading.click()

            text_input = page.locator('#inspectorPanel input[type="text"], #inspectorPanel textarea').first
            text_input.wait_for(state="visible")
            text_input.fill("تیتر ویرایش‌شده در مرورگر")
            page.locator('#inspectorPanel button:has-text("اعمال")').first.click()
            canvas_frame.locator('h1:has-text("تیتر ویرایش‌شده در مرورگر")').first.wait_for(state="visible", timeout=10000)

            page.reload(wait_until="networkidle")
            canvas_frame = page.frame_locator("#canvasFrame")
            canvas_frame.locator('h1:has-text("تیتر ویرایش‌شده در مرورگر")').first.wait_for(state="visible", timeout=15000)

            # 7. Verify Undo and Redo in Studio
            page.locator('#btnUndo').click()
            canvas_frame.locator('h1:has-text("تیتر اولیه مرورگر")').first.wait_for(state="visible", timeout=10000)
            page.locator('#btnRedo').click()
            canvas_frame.locator('h1:has-text("تیتر ویرایش‌شده در مرورگر")').first.wait_for(state="visible", timeout=10000)

            # 8. Open Master list and verify persisted "گزارش تبدیل HTML" diagnostics modal
            page.locator('[data-env="master"]').click()
            diag_btn = page.get_by_role("button", name="گزارش تبدیل HTML").first
            diag_btn.wait_for(state="visible", timeout=10000)
            diag_btn.click()
            page.locator('#modalBody').wait_for(state="visible")
            self.assertIn("رسانه‌های واردشده: 1", page.locator('#modalBody').inner_text())
            page.locator('#modalClose').click()
            ctx.close()

        # 9. Publish Master template to Gallery and install into isolated Customer Store
        template = MasterCompositionTemplate.objects.latest("pk")
        rev = template.revision
        pub_resp = admin_client.post(
            reverse("dashboard:storefront-builder-v4-master"),
            {"action": "publish", "id": template.pk, "revision": rev, "gallery": True},
            content_type="application/json",
        )
        self.assertEqual(pub_resp.status_code, 200, pub_resp.content)
        release = template.releases.get()

        cust_client = Client(HTTP_HOST=CUSTOMER_HOST)
        cust_client.force_login(self.cust_user)
        self.cust_draft.refresh_from_db()
        install_resp = cust_client.post(
            reverse("dashboard:storefront-builder-v4-master-gallery", args=[release.pk]),
            {
                "draft_id": self.cust_draft.pk,
                "base_revision": self.cust_draft.edit_revision,
                "confirm_replace": True,
                "replace_composition": True,
                "product_ids": [self.cust_product.pk],
            },
            content_type="application/json",
        )
        self.assertEqual(install_resp.status_code, 200, install_resp.content)

        self.cust_draft.refresh_from_db()
        dest_asset_ids = {
            n["props"]["asset_id"]
            for r in self.cust_draft.composition["regions"].values()
            for n in r["nodes"].values()
            if n["type"] == "image"
        }
        self.assertEqual(len(dest_asset_ids), 1)
        self.assertEqual(MediaAsset.objects.get(pk=next(iter(dest_asset_ids))).store_id, self.cust_store.pk)
        dest_product_ids = {
            n["product_id"]
            for r in self.cust_draft.composition["regions"].values()
            for n in r["nodes"].values()
            if "product_id" in n
        }
        self.assertEqual(dest_product_ids, {self.cust_product.pk})
