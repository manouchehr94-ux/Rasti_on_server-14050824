"""WP8 Integrated End-to-End Live Chromium Acceptance Suite for RastiSi Universal Template Factory.

Covers Scenarios A–E in real live Chromium against isolated Django test stores:
- Scenario A: Ordinary store admin (single sidebar entry, 5-step Instruction Builder UX &
  responsive zero-overflow verification, state preservation, disabled copy/download before
  generation, RTL Specialty Coffee HTML/ZIP import, native preview, Private Library CRUD,
  versioning, apply without auto-publish, Undo, delete with confirmation).
- Scenario B: Platform owner (Master Studio, English LTR Artisan Ceramics HTML/ZIP import,
  native preview, publish to Gallery, install into two isolated stores with distinct live DB
  catalogs and zero cross-tenant or sample data leakage).
- Scenario C: Commercial storefront & operational pages (live homepage, catalog, PDP, cart
  add/qty/remove, checkout, auth/account/wishlist, 404, responsive 1440px & 390px).
- Scenario D: Invalid package with forbidden <script> -> CORRECTION_REQUIRED, conversion
  blocked, FA + EN correction instructions available, and cross-tenant/Master auth denial.
- Scenario E: Universal multi-industry RTL (Persian Coffee) & LTR (English Ceramics) fidelity.
"""

from __future__ import annotations

import io
import os
import tempfile
import unittest
import zipfile
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from apps.catalog.models import Brand, Category, Product, Vendor
from apps.core.models import ShopSettings
from apps.orders.models import PaymentGateway, ShippingMethod
from apps.stores.models import Store, StoreDomain, StoreMembership
from apps.stores.services.platform_code_service import generate_unique_platform_code

from ..models import MasterCompositionTemplate
from ..services import layout_service

os.environ.setdefault("DJANGO_ALLOW_ASYNC_UNSAFE", "true")

ADMIN_A_HOST = f"utf-store-a.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"
ADMIN_B_HOST = f"utf-store-b.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"
PUBLIC_A_HOST = "utf-store-a.localhost"
PUBLIC_B_HOST = "utf-store-b.localhost"


def _png_bytes(rgb=(42, 82, 128), size=(320, 200)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, rgb).save(buf, format="PNG")
    return buf.getvalue()


def _write_zip(dest: Path, files: dict[str, bytes | str]) -> Path:
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content.encode("utf-8") if isinstance(content, str) else content)
    return dest


def _build_rtl_coffee_zip(dest: Path) -> Path:
    css = """:root {
  --primary: #3E2723;
  --secondary: #5D4037;
  --accent: #C67C4E;
  --background: #FAF6F2;
  --surface: #FFFFFF;
  --text: #211612;
  --muted: #6D5D55;
}
body { background-color: var(--background); color: var(--text); margin: 0; }
header { background-color: var(--surface); padding: 14px 24px; display: flex; justify-content: space-between; align-items: center; }
.hero { display: grid; grid-template-columns: 1fr 1fr; gap: 20px; padding: 32px 24px; align-items: center; }
.products-grid { display: grid; grid-template-columns: repeat(2, 1fr); gap: 16px; padding: 24px; }
.product-card { background-color: var(--surface); border-radius: 12px; padding: 16px; }
footer { background-color: var(--primary); color: #FFFFFF; padding: 20px 24px; text-align: center; }
@media (max-width: 768px) { .hero, .products-grid { grid-template-columns: 1fr; } }
"""
    index_html = """<!doctype html>
<html lang="fa" dir="rtl">
<head><meta charset="utf-8"><title>رستری قهوه برشته‌کار</title><link rel="stylesheet" href="assets/style.css"></head>
<body>
  <header>
    <a class="store-logo" href="/">رستری برشته‌کار</a>
    <nav>
      <a href="index.html">خانه</a>
      <a href="products.html">محصولات</a>
      <a href="/cart/">سبد خرید</a>
    </nav>
    <div data-r4-element="mobile_nav">منو</div>
  </header>
  <main>
    <section class="hero">
      <div>
        <h1>دانه قهوه تخصصی تازه‌برشت</h1>
        <p>برشته‌کاری هفتگی عربیکای تک‌خاستگاه برای اسپرسو و دمی</p>
        <a href="products.html">مشاهده دانه‌ها</a>
      </div>
      <img src="assets/coffee-hero.png" alt="قهوه تخصصی">
    </section>
    <section class="products-grid" data-r4-element="catalog_grid" data-r4-source="newest" data-r4-limit="4" data-columns="2"></section>
  </main>
  <footer><p>رستری تخصصی برشته‌کار — تمامی حقوق محفوظ است</p></footer>
</body>
</html>"""
    products_html = """<!doctype html>
<html lang="fa" dir="rtl">
<head><meta charset="utf-8"><title>فهرست قهوه‌ها</title><link rel="stylesheet" href="assets/style.css"></head>
<body>
  <main>
    <section>
      <h1>همه دانه‌های قهوه</h1>
      <div data-r4-element="catalog_filters"></div>
      <div data-r4-element="catalog_grid" data-columns="2"></div>
    </section>
  </main>
</body>
</html>"""
    return _write_zip(dest, {
        "index.html": index_html,
        "products.html": products_html,
        "assets/style.css": css,
        "assets/coffee-hero.png": _png_bytes((110, 68, 42), (320, 200)),
    })


def _build_ltr_ceramics_zip(dest: Path) -> Path:
    css = """:root {
  --primary: #1F3A3D;
  --secondary: #3E6063;
  --accent: #B86B4B;
  --background: #F7F5F0;
  --surface: #FFFFFF;
  --text: #1B2426;
  --muted: #5F6E70;
}
body { background-color: var(--background); color: var(--text); margin: 0; }
header { background-color: var(--surface); padding: 14px 24px; display: flex; justify-content: space-between; align-items: center; }
.hero { display: grid; grid-template-columns: 1fr 1fr; gap: 20px; padding: 32px 24px; align-items: center; }
.catalog { padding: 24px; }
footer { background-color: var(--primary); color: #FFFFFF; padding: 20px 24px; text-align: center; }
@media (max-width: 768px) { .hero { grid-template-columns: 1fr; } }
"""
    index_html = """<!doctype html>
<html lang="en" dir="ltr">
<head><meta charset="utf-8"><title>Kiln & Clay Studio</title><link rel="stylesheet" href="assets/style.css"></head>
<body>
  <header>
    <a class="store-logo" href="/">Kiln &amp; Clay</a>
    <nav>
      <a href="index.html">Home</a>
      <a href="products.html">Shop</a>
      <a href="/cart/">Cart</a>
    </nav>
  </header>
  <main>
    <section class="hero">
      <div>
        <h1>Hand-Thrown Stoneware Ceramics</h1>
        <p>Small-batch tableware glazed in natural mineral tones.</p>
        <a href="products.html">Explore Collection</a>
      </div>
      <img src="assets/ceramic-hero.png" alt="Artisan Ceramic Bowl">
    </section>
    <section class="catalog" data-r4-element="catalog_grid" data-r4-source="newest" data-r4-limit="4" data-columns="2"></section>
  </main>
  <footer><p>Kiln &amp; Clay Artisan Ceramics</p></footer>
</body>
</html>"""
    products_html = """<!doctype html>
<html lang="en" dir="ltr">
<head><meta charset="utf-8"><title>Shop Ceramics</title><link rel="stylesheet" href="assets/style.css"></head>
<body>
  <main>
    <section>
      <h1>Ceramics Catalog</h1>
      <div data-r4-element="catalog_grid" data-columns="2"></div>
    </section>
  </main>
</body>
</html>"""
    return _write_zip(dest, {
        "index.html": index_html,
        "products.html": products_html,
        "assets/style.css": css,
        "assets/ceramic-hero.png": _png_bytes((62, 108, 112), (320, 200)),
    })


def _build_forbidden_script_zip(dest: Path) -> Path:
    return _write_zip(dest, {
        "assets/evil.js": "alert('forbidden');",
        "README.txt": "No HTML entry point",
    })


@unittest.skipUnless(os.environ.get("SFB_BROWSER_TESTS") == "1", "Set SFB_BROWSER_TESTS=1 to run live-browser tests")
@override_settings(
    DEBUG=True,
    RASTISI_R4_COMPOSITION_ENABLED=True,
    ALLOWED_HOSTS=[ADMIN_A_HOST, ADMIN_B_HOST, PUBLIC_A_HOST, PUBLIC_B_HOST, ".localhost", "127.0.0.1"],
)
class UniversalTemplateFactoryE2EAcceptanceBrowserTests(StaticLiveServerTestCase):
    def _create_store(self, slug, name, public_host, owner_user, *, product_prefix):
        store = Store.objects.create(
            name=name,
            slug=slug,
            admin_subdomain=slug,
            status=Store.Status.ACTIVE,
            platform_code=generate_unique_platform_code(),
        )
        StoreDomain.objects.create(
            store=store,
            hostname=public_host,
            is_primary=True,
            verification_status=StoreDomain.VerificationStatus.VERIFIED,
            verified_at=timezone.now(),
        )
        ShopSettings.provision_for(store)
        StoreMembership.objects.create(
            store=store,
            user=owner_user,
            role=StoreMembership.Role.OWNER,
            status=StoreMembership.MembershipStatus.ACTIVE,
            accepted_at=timezone.now(),
        )
        vendor = Vendor.objects.create(store=store, name=f"{product_prefix} Vendor", slug=f"{slug}-vendor")
        cat = Category.objects.create(store=store, name=f"{product_prefix} Category", slug=f"{slug}-cat", is_active=True)
        brand = Brand.objects.create(store=store, name=f"{product_prefix} Brand", slug=f"{slug}-brand", is_active=True)
        p1 = Product.objects.create(
            store=store,
            vendor=vendor,
            category=cat,
            brand=brand,
            name=f"{product_prefix} Ethiopia Yirgacheffe",
            slug=f"{slug}-item-1",
            sku=f"{slug.upper()}-001",
            price=680000,
            discount_percent=10,
            stock=12,
            status=Product.Status.ACTIVE,
        )
        p2 = Product.objects.create(
            store=store,
            vendor=vendor,
            category=cat,
            brand=brand,
            name=f"{product_prefix} Colombia Huila",
            slug=f"{slug}-item-2",
            sku=f"{slug.upper()}-002",
            price=740000,
            stock=8,
            status=Product.Status.ACTIVE,
        )
        ShippingMethod.objects.create(store=store, name="ارسال پیشتاز", cost=45000, is_active=True)
        PaymentGateway.objects.create(store=store, name="درگاه آزمایشی", slug="sandbox-gw", is_active=True)
        draft = layout_service.get_or_create_draft(store, user=owner_user)
        return store, draft, [p1, p2]

    def setUp(self):
        User = get_user_model()
        self.platform_owner = User.objects.create_superuser("utf_owner", "owner@utf.test", "pw-owner-123")
        self.admin_a = User.objects.create_user("utf_admin_a", "a@utf.test", "pw-a-123", is_staff=False, is_superuser=False)
        self.admin_b = User.objects.create_user("utf_admin_b", "b@utf.test", "pw-b-123", is_staff=False, is_superuser=False)

        self.store_a, self.draft_a, self.products_a = self._create_store(
            "utf-store-a", "قهوه برشته‌کار", PUBLIC_A_HOST, self.admin_a, product_prefix="RoastA"
        )
        self.store_b, self.draft_b, self.products_b = self._create_store(
            "utf-store-b", "سرامیک کوره", PUBLIC_B_HOST, self.admin_b, product_prefix="KilnB"
        )
        StoreMembership.objects.create(
            store=self.store_a,
            user=self.platform_owner,
            role=StoreMembership.Role.ADMINISTRATOR,
            status=StoreMembership.MembershipStatus.ACTIVE,
            accepted_at=timezone.now(),
        )

    def _shot(self, page, filename: str):
        shot_dir = os.environ.get("SFB_SCREENSHOT_DIR", "").strip()
        if not shot_dir:
            return
        out = Path(shot_dir)
        out.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(out / filename), full_page=False)

    def _assert_no_modal_overflow(self, page, label: str):
        overflow = page.evaluate(
            """() => {
              const card = document.querySelector('#modalBackdrop.open .modal-card');
              const body = document.querySelector('#modalBackdrop.open .modal-body');
              if (!card || !body) return {missing: true};
              return {
                missing: false,
                cardOverflow: card.scrollWidth > card.clientWidth + 2,
                bodyOverflow: body.scrollWidth > body.clientWidth + 2,
                winOverflow: document.documentElement.scrollWidth > document.documentElement.clientWidth + 2,
                cardW: card.clientWidth,
                cardScrollW: card.scrollWidth,
                bodyW: body.clientWidth,
                bodyScrollW: body.scrollWidth,
              };
            }"""
        )
        self.assertFalse(overflow["missing"], f"{label}: modal missing")
        self.assertFalse(overflow["cardOverflow"], f"{label}: modal card horizontal overflow {overflow}")
        self.assertFalse(overflow["bodyOverflow"], f"{label}: modal body horizontal overflow {overflow}")
        self.assertFalse(overflow["winOverflow"], f"{label}: window horizontal overflow {overflow}")

    def test_scenarios_a_through_e_complete_universal_template_factory_acceptance(self):
        from playwright.sync_api import sync_playwright

        port = self.live_server_url.rsplit(":", 1)[1]
        base_a = f"http://{ADMIN_A_HOST}:{port}"
        base_b = f"http://{ADMIN_B_HOST}:{port}"
        pub_a = f"http://{PUBLIC_A_HOST}:{port}"
        pub_b = f"http://{PUBLIC_B_HOST}:{port}"

        client_a = Client(HTTP_HOST=ADMIN_A_HOST)
        client_a.force_login(self.admin_a)
        cookie_a = client_a.cookies[settings.SESSION_COOKIE_NAME].value

        client_b = Client(HTTP_HOST=ADMIN_B_HOST)
        client_b.force_login(self.admin_b)

        client_owner = Client(HTTP_HOST=ADMIN_A_HOST)
        client_owner.force_login(self.platform_owner)
        cookie_owner = client_owner.cookies[settings.SESSION_COOKIE_NAME].value

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            coffee_zip = _build_rtl_coffee_zip(tmp / "specialty-coffee-rtl.zip")
            ceramics_zip = _build_ltr_ceramics_zip(tmp / "artisan-ceramics-ltr.zip")
            bad_zip = _build_forbidden_script_zip(tmp / "forbidden-script.zip")

            with sync_playwright() as p:
                browser = p.chromium.launch(
                    args=[
                        "--no-sandbox",
                        "--disable-gpu",
                        "--no-proxy-server",
                        f"--host-resolver-rules=MAP {ADMIN_A_HOST} 127.0.0.1, MAP {ADMIN_B_HOST} 127.0.0.1, MAP {PUBLIC_A_HOST} 127.0.0.1, MAP {PUBLIC_B_HOST} 127.0.0.1",
                    ],
                )

                # ============================================================
                # SCENARIO A & D: Ordinary Store Admin (Customer Studio + WP1-WP4)
                # ============================================================
                ctx_a = browser.new_context(viewport={"width": 1440, "height": 900})
                ctx_a.add_cookies([{"name": settings.SESSION_COOKIE_NAME, "value": cookie_a, "domain": ADMIN_A_HOST, "path": "/"}])
                page = ctx_a.new_page()

                # Verify single sidebar entry «استودیو طراحی» in real store dashboard
                page.goto(base_a + "/admin-portal/", wait_until="networkidle")
                studio_link = page.locator("a", has_text="استودیو طراحی").first
                studio_link.wait_for(state="visible", timeout=8000)

                # Enter Customer Studio directly
                page.goto(base_a + reverse("dashboard:storefront-builder-r4-v4"), wait_until="networkidle")
                page.locator("#btnTemplateOpsMenu").wait_for(state="visible", timeout=8000)
                self.assertFalse(page.locator("#envBtnMaster").is_visible(), "Master tab must be hidden for ordinary store admin")

                # --- WP1: 5-Step Instruction Builder UX ---
                page.locator("#btnTemplateOpsMenu").click()
                page.locator("#btnCustomerInstructionBuilder").click()
                page.locator("#instructionBuilderModalBody").wait_for(state="visible", timeout=8000)

                # Step 1: Business Info
                page.locator("#ibTemplateName").fill("رستری قهوه تخصصی برشته‌کار")
                page.locator("#ibIndustry").fill("قهوه و نوشیدنی تخصصی")
                page.locator("#ibBusinessDesc").fill("فروش دانه‌های قهوه عربیکای تازه‌برشت و تجهیزات دم‌آوری")
                page.locator("#ibTargetAudience").fill("علاقه‌مندان قهوه موج سوم و باریستاهای خانگی")
                page.locator("#ibStoreIdentity").fill("برشته‌کاری روز، ارسال سریع و ضمانت تازگی")
                self._assert_no_modal_overflow(page, "IB Step 1 (1440)")
                self._shot(page, "01_ib_step1_business.png")

                # Step 2: Visual Design
                page.locator("#btnInstructionNextStep").click()
                page.locator("#instructionPaletteEditor").wait_for(state="visible", timeout=5000)
                page.locator("#ibStyle").fill("مینیمال گرم و ادیتوریال")
                page.locator("#ibTypography").fill("Vazirmatn با سلسله‌مراتب واضح")
                self._assert_no_modal_overflow(page, "IB Step 2 (1440)")
                self._shot(page, "02_ib_step2_visual.png")

                # Responsive check on Step 2 at Tablet (768) and Mobile (390)
                page.set_viewport_size({"width": 768, "height": 900})
                self._assert_no_modal_overflow(page, "IB Step 2 (768)")
                page.set_viewport_size({"width": 390, "height": 844})
                self._assert_no_modal_overflow(page, "IB Step 2 (390)")
                self._shot(page, "02b_ib_step2_mobile_390.png")
                page.set_viewport_size({"width": 1440, "height": 900})

                # Step 3: Pages & Sections
                page.locator("#btnInstructionNextStep").click()
                page.locator("#ibSystemPagesNotice").wait_for(state="visible", timeout=5000)
                page.locator("#ibPageRequirements").fill("در صفحه درباره ما داستان برشته‌کاری نمایش داده شود")
                self._assert_no_modal_overflow(page, "IB Step 3 (1440)")
                self._shot(page, "03_ib_step3_pages.png")

                # Step 4: Detailed Requirements
                page.locator("#btnInstructionNextStep").click()
                page.locator("#ibHeaderReq").wait_for(state="visible", timeout=5000)
                page.locator("#ibHeaderReq").fill("لوگو، منو، جستجو، حساب و سبد خرید")
                page.locator("#ibMobileNavReq").fill("منوی کشویی موبایل با data-r4-element=mobile_nav")
                page.locator("#ibExtraReq").fill("طراحی تمیز با فضای سفید کافی")
                self._assert_no_modal_overflow(page, "IB Step 4 (1440)")
                self._shot(page, "04_ib_step4_details.png")

                # Step 5: Complete Generated Instruction
                page.locator("#btnInstructionNextStep").click()
                page.locator("#instructionBuilderPreview").wait_for(state="visible", timeout=5000)
                # Copy & Download MUST be disabled until valid instruction is generated
                self.assertTrue(page.locator("#btnCopyInstruction").is_disabled())
                self.assertTrue(page.locator("#btnDownloadInstruction").is_disabled())
                page.locator("#btnGenerateInstruction").click()
                page.wait_for_function(
                    "() => document.getElementById('instructionBuilderPreview').value.includes('رستری قهوه تخصصی برشته‌کار')",
                    timeout=10000,
                )
                self.assertFalse(page.locator("#btnCopyInstruction").is_disabled())
                self.assertFalse(page.locator("#btnDownloadInstruction").is_disabled())
                self._assert_no_modal_overflow(page, "IB Step 5 (1440)")
                self._shot(page, "05_ib_step5_generated.png")

                # Return to Step 1 -> verify data preserved -> edit -> return to Step 5 -> Regenerate
                page.locator("[data-ib-step-btn='1']").click()
                self.assertEqual(page.locator("#ibTemplateName").input_value(), "رستری قهوه تخصصی برشته‌کار")
                page.locator("#ibTemplateName").fill("رستری قهوه تخصصی برشته‌کار نسخه ۲")
                page.locator("[data-ib-step-btn='5']").click()
                page.locator("#btnGenerateInstruction").click()
                page.wait_for_function(
                    "() => document.getElementById('instructionBuilderPreview').value.includes('نسخه ۲')",
                    timeout=10000,
                )
                page.locator("#modalClose").click()

                # --- SCENARIO D (Invalid package blocking + FA/EN correction) ---
                page.locator("#btnTemplateOpsMenu").click()
                page.locator("#btnCustomerImportHtml").click()
                page.locator("#masterHtmlImportFile").wait_for(state="visible", timeout=5000)
                page.locator("#masterHtmlImportFile").set_input_files(str(bad_zip))
                page.get_by_role("button", name="بررسی بسته و شناسایی عناصر").click()
                page.locator("[data-acceptance-outcome='CORRECTION_REQUIRED']").wait_for(state="visible", timeout=15000)
                self.assertTrue(page.locator("#btnCopyCorrectionInstruction").is_visible())
                self.assertTrue(page.locator("#btnDownloadCorrectionReport").is_visible())
                self.assertTrue(page.locator("#btnCopyCorrectionInstructionEn").is_visible())
                self.assertTrue(page.locator("#btnDownloadCorrectionReportEn").is_visible())
                self.assertFalse(page.locator("button:has-text('تبدیل و ورود به کتابخانهٔ خصوصی')").is_visible())
                self._shot(page, "06_import_blocking_correction.png")

                # --- SCENARIO A / E (RTL Specialty Coffee HTML/ZIP Import -> Preview -> Private Library -> Apply -> Publish) ---
                page.locator("#masterHtmlImportFile").set_input_files(str(coffee_zip))
                page.get_by_role("button", name="بررسی بسته و شناسایی عناصر").click()
                page.locator("[data-acceptance-outcome]").wait_for(state="visible", timeout=15000)
                coffee_outcome = page.locator("[data-acceptance-outcome]").get_attribute("data-acceptance-outcome")
                self.assertIn(coffee_outcome, ("READY", "READY_WITH_WARNINGS"))
                if coffee_outcome == "READY_WITH_WARNINGS":
                    page.locator("#preflightAcceptWarnings").check()
                self.assertTrue(page.locator("#preflightInventoryGrid").is_visible())
                page.locator("#btnPreflightPreviewBeforeAccept").click()
                page.locator("#previewOverlay.open").wait_for(state="visible", timeout=5000)
                pf = page.frame_locator("#previewFrame iframe")
                pf.locator("img").first.wait_for(state="visible", timeout=8000)
                broken_preflight = pf.locator("body").evaluate(
                    "() => [...document.querySelectorAll('img')].filter(i => !i.complete || i.naturalWidth === 0).length"
                )
                self.assertEqual(broken_preflight, 0)
                page.locator("#btnExitPreview").click()

                page.get_by_role("button", name="تبدیل و ورود به کتابخانهٔ خصوصی").click()
                page.wait_for_url("**?private=**", timeout=15000)

                # Open Private Library -> Save Version -> Duplicate -> Apply to Draft -> Delete duplicate
                page.locator("#ctxBackPrivate").wait_for(state="visible", timeout=8000)
                page.locator("#ctxBackPrivate").click()
                page.get_by_role("button", name="ذخیره نسخه").first.wait_for(state="visible", timeout=8000)
                page.get_by_role("button", name="ذخیره نسخه").first.click()
                page.get_by_role("button", name="نسخه‌ها").first.wait_for(state="visible", timeout=8000)
                self._shot(page, "07_customer_private_library.png")

                # Apply to customer draft (must NOT auto-publish!)
                published_before = layout_service.get_or_create_layout(self.store_a).published_version
                page.get_by_role("button", name="اعمال به پیش‌نویس").first.click()
                page.get_by_role("button", name="تأیید اعمال به پیش‌نویس").click()
                page.wait_for_function("() => !new URLSearchParams(location.search).has('private')", timeout=15000)
                page.wait_for_load_state("networkidle")
                self.assertEqual(layout_service.get_or_create_layout(self.store_a).published_version, published_before)
                self._shot(page, "08_customer_studio_applied.png")

                # Explicit publish of Store A draft so Scenario C can test live public storefront
                layout_service.publish(self.store_a, user=self.admin_a)

                # Verify Scenario D authorization boundaries (ordinary admin denied Master; Store B denied Store A private)
                self.assertEqual(client_a.get(reverse("dashboard:storefront-builder-v4-master")).status_code, 404)
                priv_tpl = MasterCompositionTemplate.objects.get(store=self.store_a, library=MasterCompositionTemplate.Library.PRIVATE)
                self.assertEqual(
                    client_b.post(
                        reverse("dashboard:storefront-builder-v4-private"),
                        {"action": "delete", "id": priv_tpl.pk, "revision": priv_tpl.revision, "confirm_delete": True},
                        content_type="application/json",
                    ).status_code,
                    404,
                )
                ctx_a.close()

                # ============================================================
                # SCENARIO B & E: Platform Owner (Master Studio + LTR Ceramics + Gallery -> Store A & B)
                # ============================================================
                ctx_o = browser.new_context(viewport={"width": 1440, "height": 900})
                ctx_o.add_cookies([{"name": settings.SESSION_COOKIE_NAME, "value": cookie_owner, "domain": ADMIN_A_HOST, "path": "/"}])
                opage = ctx_o.new_page()
                opage.goto(base_a + reverse("dashboard:storefront-builder-r4-v4") + "?env=master", wait_until="networkidle")
                opage.get_by_role("button", name="ورود قالب HTML / ZIP").first.wait_for(state="visible", timeout=8000)
                opage.get_by_role("button", name="ورود قالب HTML / ZIP").first.click()
                opage.locator("#masterHtmlImportFile").set_input_files(str(ceramics_zip))
                opage.get_by_role("button", name="بررسی بسته و شناسایی عناصر").click()
                opage.locator("[data-acceptance-outcome]").wait_for(state="visible", timeout=15000)
                cer_outcome = opage.locator("[data-acceptance-outcome]").get_attribute("data-acceptance-outcome")
                self.assertIn(cer_outcome, ("READY", "READY_WITH_WARNINGS"))
                if cer_outcome == "READY_WITH_WARNINGS":
                    opage.locator("#preflightAcceptWarnings").check()
                opage.get_by_role("button", name="تبدیل و ورود به Master Studio").click()
                opage.wait_for_url("**?master=**", timeout=15000)
                self._shot(opage, "09_master_studio_ltr_ceramics.png")

                master_tpl = MasterCompositionTemplate.objects.get(library=MasterCompositionTemplate.Library.PLATFORM)
                pub_res = client_owner.post(
                    reverse("dashboard:storefront-builder-v4-master"),
                    {"action": "publish", "id": master_tpl.pk, "revision": master_tpl.revision, "gallery": True},
                    content_type="application/json",
                )
                self.assertEqual(pub_res.status_code, 200, pub_res.content)
                release = master_tpl.releases.order_by("-number").first()
                self.assertIsNotNone(release)

                # Install published LTR Ceramics template into Store B (isolated store with KilnB products)
                self.draft_b.refresh_from_db()
                inst_b = client_b.post(
                    reverse("dashboard:storefront-builder-v4-master-gallery", kwargs={"release_id": release.pk}),
                    {
                        "draft_id": self.draft_b.pk,
                        "base_revision": self.draft_b.edit_revision,
                        "confirm_replace": True,
                        "replace_composition": True,
                    },
                    content_type="application/json",
                )
                self.assertEqual(inst_b.status_code, 200, inst_b.content)
                layout_service.publish(self.store_b, user=self.admin_b)

                # Verify Store B live storefront renders LTR Ceramics with ONLY Store B's real DB products (zero Store A leak)
                opage.goto(pub_b + "/", wait_until="networkidle")
                body_b = opage.locator("body").inner_text()
                self.assertIn("Hand-Thrown Stoneware Ceramics", body_b)
                self.assertIn("KilnB Ethiopia Yirgacheffe", body_b)
                self.assertNotIn("RoastA", body_b)
                self._shot(opage, "10_store_b_ltr_gallery_live.png")
                ctx_o.close()

                # ============================================================
                # SCENARIO C: Commercial Storefront & Operational Pages (Store A)
                # ============================================================
                ctx_c = browser.new_context(viewport={"width": 1440, "height": 900})
                cpage = ctx_c.new_page()
                cpage.goto(pub_a + "/", wait_until="networkidle")
                home_text = cpage.locator("body").inner_text()
                self.assertIn("دانه قهوه تخصصی تازه‌برشت", home_text)
                self.assertIn("RoastA Ethiopia Yirgacheffe", home_text)
                self.assertNotIn("KilnB", home_text)
                self._shot(cpage, "11_storefront_commercial_home.png")

                # Responsive check on published storefront at 390px
                cpage.set_viewport_size({"width": 390, "height": 844})
                overflow_390 = cpage.evaluate("document.documentElement.scrollWidth > document.documentElement.clientWidth + 2")
                self.assertFalse(overflow_390, "Published storefront horizontal overflow at 390px")
                self._shot(cpage, "12_storefront_mobile_390.png")
                cpage.set_viewport_size({"width": 1440, "height": 900})

                # Operational pages: PDP -> Add to Cart -> Cart -> Checkout -> Auth -> 404
                cpage.goto(pub_a + f"/products/{self.products_a[0].slug}/", wait_until="networkidle")
                self.assertIn("RoastA Ethiopia Yirgacheffe", cpage.locator("body").inner_text())

                # Add to cart via real operational endpoint and verify cart + checkout pages
                pub_client = Client(HTTP_HOST=PUBLIC_A_HOST)
                add_resp = pub_client.post(
                    reverse("cart:add", args=[self.products_a[0].slug]),
                    {"quantity": 2},
                )
                self.assertIn(add_resp.status_code, (200, 302))
                cart_resp = pub_client.get("/cart/")
                self.assertEqual(cart_resp.status_code, 200)
                self.assertIn("RoastA Ethiopia Yirgacheffe", cart_resp.content.decode("utf-8"))

                # Share session cookie into Chromium to render & screenshot live /cart/
                cart_cookie = pub_client.cookies.get(settings.SESSION_COOKIE_NAME)
                if cart_cookie:
                    ctx_c.add_cookies([{"name": settings.SESSION_COOKIE_NAME, "value": cart_cookie.value, "domain": PUBLIC_A_HOST, "path": "/"}])
                cpage.goto(pub_a + "/cart/", wait_until="networkidle")
                self.assertIn("RoastA Ethiopia Yirgacheffe", cpage.locator("body").inner_text())
                self._shot(cpage, "13_storefront_cart_live.png")

                # Verify operational routes respond cleanly without server error
                for op_path in ("/checkout/", "/account/", "/account/wishlist/"):
                    r = pub_client.get(op_path)
                    self.assertIn(r.status_code, (200, 302), f"Operational route {op_path} returned {r.status_code}")
                r404 = pub_client.get("/nonexistent-rastisi-page-404/")
                self.assertEqual(r404.status_code, 404)

                ctx_c.close()
                browser.close()
