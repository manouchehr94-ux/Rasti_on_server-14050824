"""Batch 10 live-server Chromium Playwright acceptance tests:
- 6 viewports (1440, 1200, 1024, 768, 390, 360px) in both RTL and LTR.
- Zero unintended horizontal overflow, zero clipped hero heading/description/button.
- Responsive font-size cascade (Desktop -> Tablet -> Mobile) and compact mobile nav disclosure.
- Real isolated catalog product cards vs design-time samples + Design System inheritance on /cart/ and /account/login/.
- Studio 360px toolbar clamping inside artboard, device-scoped Inspector persistence across reload,
  non-destructive cross-device overrides, override reset, and Undo/Redo.
"""

from contextlib import ExitStack
import io
import os
import unittest
import zipfile

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from apps.catalog.models import Brand, Category, Product, ProductImage, Vendor
from apps.core.models import ShopSettings
from apps.stores.models import Store, StoreDomain, StoreMembership
from apps.stores.services.platform_code_service import generate_unique_platform_code

from ..services import html_template_import, layout_service

os.environ.setdefault("DJANGO_ALLOW_ASYNC_UNSAFE", "true")
CUSTOMER_HOST = f"b10-resp-store.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"
STOREFRONT_HOST = "b10-resp-store.localhost"
VIEWPORTS = (1440, 1200, 1024, 768, 390, 360)


def _png_bytes(color=(180, 140, 80), size=(640, 480)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _build_responsive_zip(*, direction="rtl", lang="fa"):
    is_rtl = direction == "rtl"
    brand_title = "گالری زمان" if is_rtl else "Chrono Atelier"
    hero_title = "زمان، به زیبایی شکوهمند کلاسیک" if is_rtl else "Timeless Craftsmanship For Every Moment"
    hero_desc = (
        "ساعت‌های اصیل با ضمانت اصالت و طراحی ماندگار برای استفاده روزمره و رسمی."
        if is_rtl
        else "Authentic timepieces engineered with precision and enduring character for daily and formal wear."
    )
    cta_label = "مشاهده مجموعه" if is_rtl else "Explore Collection"
    nav_labels = (
        ("خانه", "مردانه", "زنانه", "برندها", "تماس با ما")
        if is_rtl
        else ("Home", "Men", "Women", "Brands", "Contact")
    )
    html = f"""<!doctype html>
<html lang="{lang}" dir="{direction}">
<head>
  <meta charset="utf-8">
  <title>{brand_title}</title>
  <link rel="stylesheet" href="styles.css">
</head>
<body>
  <header class="site-header" data-r4-region="shared_header">
    <div class="header-inner">
      <a class="brand" href="/">{brand_title}</a>
      <nav class="main-nav">
        <a href="/">{nav_labels[0]}</a>
        <a href="/products/">{nav_labels[1]}</a>
        <a href="/products/">{nav_labels[2]}</a>
        <a href="/products/">{nav_labels[3]}</a>
        <a href="/contact/">{nav_labels[4]}</a>
      </nav>
      <div class="mobile-nav-wrap">
        <button class="mobile-menu-btn" data-r4-element="mobile_nav" aria-label="Menu">☰</button>
      </div>
    </div>
  </header>

  <main>
    <section class="hero" data-r4-region="home_start">
      <div class="hero-copy">
        <h1 class="hero-title">{hero_title}</h1>
        <p class="hero-desc">{hero_desc}</p>
        <a class="btn hero-cta" href="/products/">{cta_label}</a>
      </div>
      <div class="hero-media">
        <img class="hero-img" src="assets/hero.png" alt="{brand_title}">
      </div>
    </section>

    <section class="products-sec" data-r4-region="home_end">
      <div class="catalog-wrap" data-r4-element="catalog_grid"></div>
    </section>
  </main>
</body>
</html>"""

    css = """
:root { --bg: #f6f3ee; --ink: #1a1816; --accent: #8b6a3e; }
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--ink); font-family: sans-serif; }
.site-header { background: #171513; color: #f6f3ee; padding: 14px 24px; }
.header-inner { display: flex; align-items: center; justify-content: space-between; gap: 16px; max-width: 1280px; margin: 0 auto; }
.brand { color: #d4b078; font-size: 20px; font-weight: 700; text-decoration: none; }
.main-nav { display: flex; gap: 18px; }
.main-nav a { color: #f6f3ee; text-decoration: none; font-size: 14px; }
.mobile-nav-wrap { display: none; }
.hero { display: grid; grid-template-columns: 1fr 1fr; gap: 32px; align-items: center; padding: 48px 32px; max-width: 1280px; margin: 0 auto; }
.hero-title { font-size: 52px; line-height: 1.2; margin: 0 0 16px; }
.hero-desc { font-size: 16px; line-height: 1.7; margin: 0 0 24px; }
.hero-cta { display: inline-block; background: var(--accent); color: #fff; padding: 10px 22px; border-radius: 8px; text-decoration: none; font-size: 15px; }
.hero-img { width: 100%; aspect-ratio: 4 / 3; object-fit: cover; border-radius: 12px; display: block; }
.products-sec { padding: 36px 24px; max-width: 1280px; margin: 0 auto; }
.catalog-wrap { display: grid; grid-template-columns: repeat(3, 1fr); gap: 20px; }

@media (max-width: 1023px) {
  .hero { grid-template-columns: 1fr; padding: 32px 24px; }
  .hero-title { font-size: 40px; }
  .catalog-wrap { grid-template-columns: repeat(2, 1fr); }
}

@media (max-width: 767px) {
  .site-header { padding: 10px 14px; }
  .main-nav { display: none; }
  .mobile-nav-wrap { display: block; }
  .hero { grid-template-columns: 1fr; padding: 20px 14px; gap: 16px; }
  .hero-title { font-size: 30px; }
  .hero-desc { font-size: 14px; }
  .catalog-wrap { grid-template-columns: repeat(2, 1fr); gap: 12px; }
}
"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("index.html", html)
        zf.writestr("styles.css", css)
        zf.writestr("assets/hero.png", _png_bytes((40, 56, 72), (800, 600)))
    return buf.getvalue()


@unittest.skipUnless(os.environ.get("SFB_BROWSER_TESTS") == "1", "Set SFB_BROWSER_TESTS=1 to run live-browser tests")
@override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True, ALLOWED_HOSTS=[CUSTOMER_HOST, STOREFRONT_HOST, ".localhost", "127.0.0.1"])
class Batch10ResponsiveFidelityBrowserTests(StaticLiveServerTestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("b10-merchant", is_staff=False, is_superuser=False)
        self.store = Store.objects.create(
            name="B10 Responsive Store",
            slug="b10-resp-store",
            admin_subdomain="b10-resp-store",
            status=Store.Status.ACTIVE,
            platform_code=generate_unique_platform_code(),
        )
        StoreDomain.objects.create(store=self.store, hostname=STOREFRONT_HOST, is_primary=True, verification_status=StoreDomain.VerificationStatus.VERIFIED, verified_at=timezone.now())
        ShopSettings.provision_for(self.store)
        StoreMembership.objects.create(
            store=self.store,
            user=self.user,
            role=StoreMembership.Role.OWNER,
            status=StoreMembership.MembershipStatus.ACTIVE,
            accepted_at=timezone.now(),
        )
        self.draft = layout_service.get_or_create_draft(self.store, user=self.user)

        cat = Category.objects.create(store=self.store, name="ساعت کلاسیک", slug="classic-watches")
        brand = Brand.objects.create(store=self.store, name="آوریلیا", slug="aurelia")
        vendor = Vendor.objects.create(store=self.store, name="زمان‌نگار", slug="zamannegar")
        for idx, (name, slug, price, discount) in enumerate(
            [
                ("آوریلیا کلاسیک گلد", "aurelia-gold", 54000000, 10),
                ("نورمان استیل نیلی", "norman-blue", 36800000, 0),
                ("هلوتیا رز مینیمال", "helvetia-rose", 34500000, 10),
                ("ساعت اسپرت بلک مت", "sport-matte", 21400000, 0),
            ],
            start=1,
        ):
            prod = Product.objects.create(
                store=self.store,
                vendor=vendor,
                name=name,
                slug=slug,
                sku=f"B10-W-{idx:03d}",
                brand=brand,
                category=cat,
                price=price,
                discount_percent=discount,
                stock=5 + idx,
                status=Product.Status.ACTIVE,
            )
            ProductImage.objects.create(
                product=prod,
                image=SimpleUploadedFile(f"{slug}.png", _png_bytes((120 + idx * 20, 95, 65), (400, 400)), content_type="image/png"),
                alt=name,
                is_cover=True,
                order=0,
            )

    def _apply_zip_to_draft(self, zip_bytes, filename):
        upload = SimpleUploadedFile(filename, zip_bytes, content_type="application/zip")
        _meta, comp, _report = html_template_import.convert_html_package(upload, store=self.store, rollback=ExitStack())
        self.draft.refresh_from_db()
        self.draft.composition = comp
        self.draft.save(update_fields=["composition"])
        return comp

    def _auth_client_and_base(self):
        client = Client(HTTP_HOST=CUSTOMER_HOST)
        client.force_login(self.user)
        session_cookie = client.cookies[settings.SESSION_COOKIE_NAME].value
        port = self.live_server_url.rsplit(":", 1)[1]
        base = f"http://{CUSTOMER_HOST}:{port}"
        return client, session_cookie, base

    def _get_clean_preview_url(self, page, studio_url):
        page.set_viewport_size({"width": 1440, "height": 900})
        page.goto(studio_url, wait_until="networkidle")
        page.locator("#btnStudioPreview").wait_for(state="visible", timeout=10000)
        page.locator("#btnStudioPreview").click()
        page.wait_for_timeout(500)
        url = page.evaluate("() => document.querySelector('#previewFrame iframe')?.src || ''")
        self.assertTrue(url, "Clean preview iframe src should be populated")
        return url

    def _probe_clean_preview(self, page, width):
        page.set_viewport_size({"width": width, "height": 900})
        page.wait_for_timeout(200)
        return page.evaluate(
            """() => {
              const docEl = document.documentElement;
              const overflowX = Math.max(0, Math.round(docEl.scrollWidth - docEl.clientWidth));
              const h1 = document.querySelector('.sfb-composition-heading, h1');
              const p = document.querySelector('.sfb-composition-text, section p');
              const cta = [...document.querySelectorAll('.sfb-composition-button, .sfb-composition-link, a, button')].find(el => /مشاهده مجموعه|Explore Collection/.test((el.textContent || '').trim()));
              const isVis = (el) => {
                if (!el) return false;
                for (let n = el; n; n = n.parentElement) {
                  const cs = getComputedStyle(n);
                  if (cs.display === 'none' || cs.visibility === 'hidden') return false;
                }
                const r = el.getBoundingClientRect();
                return r.width > 0 && r.height > 0;
              };
              const rectOf = (el) => {
                if (!el) return null;
                const r = el.getBoundingClientRect();
                return { left: Math.round(r.left), right: Math.round(r.right), width: Math.round(r.width), height: Math.round(r.height) };
              };
              const imgs = [...document.querySelectorAll('img')].filter(isVis);
              const brokenImgs = imgs.filter(img => !img.complete || img.naturalWidth === 0).length;
              const navLinks = [...document.querySelectorAll('[data-composition-structure="menu"] .sfb-composition-menu_item, [data-composition-structure="menu"] .sfb-composition-link')].filter(isVis).length;
              const mnavSummary = document.querySelector('.sfb-mobile-nav-trigger, [data-sfb-mobile-nav-toggle], summary');
              const catalogEl = document.querySelector('[data-catalog-source]');
              const productCards = [...document.querySelectorAll('[data-catalog-source] > *')].filter(isVis);
              return {
                width: docEl.clientWidth,
                overflowX,
                h1Font: h1 ? parseFloat(getComputedStyle(h1).fontSize) : 0,
                h1Rect: rectOf(h1),
                pRect: rectOf(p),
                ctaRect: rectOf(cta),
                ctaVisible: isVis(cta),
                ctaText: cta ? (cta.textContent || '').trim() : '',
                productLinks: [...document.querySelectorAll('[data-catalog-source] a[href]')].map(a => a.getAttribute('href') || ''),
                brokenImgs,
                visibleImgCount: imgs.length,
                visibleNavLinks: navLinks,
                mobileNavVisible: isVis(mnavSummary),
                catalogSource: catalogEl ? catalogEl.getAttribute('data-catalog-source') : '',
                productCardCount: productCards.length,
              };
            }"""
        )

    def test_rtl_and_ltr_six_viewports_clean_preview_and_commercial_pages(self):
        from playwright.sync_api import sync_playwright

        client, session_cookie, base = self._auth_client_and_base()
        studio_url = base + reverse("dashboard:storefront-builder-r4-v4")

        with sync_playwright() as p:
            browser = p.chromium.launch(
                args=[
                    "--no-sandbox",
                    "--disable-gpu",
                    "--no-proxy-server",
                    f"--host-resolver-rules=MAP {CUSTOMER_HOST} 127.0.0.1",
                ],
            )
            ctx = browser.new_context(viewport={"width": 1440, "height": 900})
            ctx.add_cookies([{"name": settings.SESSION_COOKIE_NAME, "value": session_cookie, "domain": CUSTOMER_HOST, "path": "/"}])
            page = ctx.new_page()

            for direction, lang in (("rtl", "fa"), ("ltr", "en")):
                self._apply_zip_to_draft(_build_responsive_zip(direction=direction, lang=lang), f"theme_{direction}.zip")
                preview_url = self._get_clean_preview_url(page, studio_url)
                page.goto(preview_url, wait_until="networkidle")

                for width in VIEWPORTS:
                    m = self._probe_clean_preview(page, width)
                    tag = f"{direction}@{width}"
                    self.assertEqual(m["overflowX"], 0, f"{tag}: unexpected horizontal overflow: {m}")
                    self.assertEqual(m["brokenImgs"], 0, f"{tag}: broken images detected: {m}")
                    self.assertGreaterEqual(m["visibleImgCount"], 2, f"{tag}: expected hero + product images")
                    self.assertIsNotNone(m["h1Rect"], f"{tag}: missing h1")
                    self.assertGreaterEqual(m["h1Rect"]["left"], -1, f"{tag}: h1 clipped on left: {m}")
                    self.assertLessEqual(m["h1Rect"]["right"], width + 1, f"{tag}: h1 clipped on right: {m}")
                    self.assertIsNotNone(m["pRect"], f"{tag}: missing hero description")
                    self.assertGreaterEqual(m["pRect"]["left"], -1, f"{tag}: p clipped on left: {m}")
                    self.assertLessEqual(m["pRect"]["right"], width + 1, f"{tag}: p clipped on right: {m}")
                    self.assertIsNotNone(m["ctaRect"], f"{tag}: missing hero CTA")
                    self.assertTrue(m["ctaVisible"], f"{tag}: hero CTA not visible: {m}")
                    self.assertGreaterEqual(m["ctaRect"]["left"], -1, f"{tag}: hero CTA clipped on left: {m}")
                    self.assertLessEqual(m["ctaRect"]["right"], width + 1, f"{tag}: hero CTA clipped on right: {m}")
                    self.assertLessEqual(m["ctaRect"]["height"], 60, f"{tag}: CTA too tall: {m}")
                    self.assertTrue(m["ctaText"], f"{tag}: CTA text missing")
                    self.assertTrue(any("/product" in href or "aurelia-gold" in href for href in m["productLinks"]), f"{tag}: product cards missing PDP links: {m['productLinks']}")

                    # Responsive typography cascade
                    if width >= 1024:
                        self.assertAlmostEqual(m["h1Font"], 52.0, delta=1.0, msg=f"{tag}: desktop h1 font")
                        self.assertGreaterEqual(m["visibleNavLinks"], 4, f"{tag}: desktop nav should be visible")
                        self.assertFalse(m["mobileNavVisible"], f"{tag}: mobile nav should be hidden on desktop")
                    elif width >= 768:
                        self.assertAlmostEqual(m["h1Font"], 40.0, delta=1.0, msg=f"{tag}: tablet h1 font")
                    else:
                        self.assertAlmostEqual(m["h1Font"], 30.0, delta=1.0, msg=f"{tag}: mobile h1 font")
                        self.assertEqual(m["visibleNavLinks"], 0, f"{tag}: desktop nav must hide on mobile")
                        self.assertTrue(m["mobileNavVisible"], f"{tag}: mobile nav toggle must show on mobile")

                    # Real isolated catalog products
                    self.assertEqual(m["catalogSource"], "store-preview", f"{tag}: expected real store-preview catalog")
                    self.assertGreaterEqual(m["productCardCount"], 4, f"{tag}: expected 4 deterministic catalog cards")

                # Verify mobile nav disclosure opens real store links at 360px
                page.set_viewport_size({"width": 360, "height": 900})
                page.wait_for_timeout(150)
                toggle = page.locator(".sfb-mobile-nav-trigger, [data-sfb-mobile-nav-toggle], details summary").first
                toggle.click()
                page.wait_for_timeout(150)
                mobile_links = page.evaluate(
                    """() => [...document.querySelectorAll('.sfb-mobile-nav-panel a, .sfb-mobile-nav a, details a')]
                    .map(a => a.getAttribute('href') || '')"""
                )
                self.assertTrue(any("/products" in href for href in mobile_links), f"{direction}: mobile nav missing catalog link: {mobile_links}")
                self.assertTrue(any("/cart" in href for href in mobile_links), f"{direction}: mobile nav missing cart link: {mobile_links}")

            # Verify standard commercial pages on the tenant storefront host return 200 and render storefront shell
            sf_client = Client(HTTP_HOST=STOREFRONT_HOST)
            for path in (reverse("cart:detail"), reverse("catalog:product-list"), reverse("customers:account")):
                resp = sf_client.get(path, follow=True)
                self.assertEqual(resp.status_code, 200, f"{path} failed to load")
                self.assertIn(b"<html", resp.content.lower())

            browser.close()

    def test_studio_360_toolbar_clamping_device_inspector_persistence_reset_and_undo_redo(self):
        from playwright.sync_api import sync_playwright

        self._apply_zip_to_draft(_build_responsive_zip(direction="rtl", lang="fa"), "studio_rtl.zip")
        _, session_cookie, base = self._auth_client_and_base()
        studio_url = base + reverse("dashboard:storefront-builder-r4-v4")

        with sync_playwright() as p:
            browser = p.chromium.launch(
                args=[
                    "--no-sandbox",
                    "--disable-gpu",
                    "--no-proxy-server",
                    f"--host-resolver-rules=MAP {CUSTOMER_HOST} 127.0.0.1",
                ],
            )
            ctx = browser.new_context(viewport={"width": 1440, "height": 900})
            ctx.add_cookies([{"name": settings.SESSION_COOKIE_NAME, "value": session_cookie, "domain": CUSTOMER_HOST, "path": "/"}])
            page = ctx.new_page()
            page.goto(studio_url, wait_until="networkidle")
            page.locator("#canvasRoot iframe").wait_for(state="visible", timeout=10000)

            # Switch Studio viewport to Mobile (360px)
            page.locator("#deviceSelect").select_option("360")
            page.wait_for_timeout(800)

            # Click hero heading inside the Studio canvas iframe
            frame = page.frame_locator("#canvasRoot iframe")
            h1_node = frame.locator(".sfb-composition-heading").first
            h1_node.wait_for(state="visible", timeout=8000)
            h1_node.click()
            page.wait_for_timeout(500)

            # Verify floating toolbar stays clamped inside the 360px artboard
            bounds = page.evaluate(
                """() => {
                  const iframe = document.querySelector('#canvasRoot iframe');
                  const tb = document.querySelector('.hud-toolbar');
                  if (!iframe || !tb || !tb.classList.contains('is-visible')) return null;
                  const fr = iframe.getBoundingClientRect();
                  const tr = tb.getBoundingClientRect();
                  return {
                    frameLeft: Math.round(fr.left),
                    frameRight: Math.round(fr.right),
                    frameWidth: Math.round(fr.width),
                    tbLeft: Math.round(tr.left),
                    tbRight: Math.round(tr.right),
                    tbWidth: Math.round(tr.width),
                  };
                }"""
            )
            self.assertIsNotNone(bounds, "Expected Studio iframe and visible .hud-toolbar")
            self.assertLessEqual(bounds["frameWidth"], 365)
            self.assertGreaterEqual(bounds["tbLeft"], bounds["frameLeft"] - 2, f"Toolbar escaped left: {bounds}")
            self.assertLessEqual(bounds["tbRight"], bounds["frameRight"] + 2, f"Toolbar escaped right: {bounds}")

            # Switch to Pro mode to test full device-scoped R4 Inspector controls
            page.locator("#modeProBtn").click()
            page.wait_for_timeout(150)
            # Open Element Editor from floating toolbar
            page.locator(".hud-toolbar button", has_text="ویرایش").first.click()
            page.wait_for_timeout(300)

            # Verify Inspector shows Mobile device scope banner
            scope_banner = page.locator("[data-v4-device-scope]")
            scope_banner.wait_for(state="visible", timeout=5000)
            self.assertEqual(scope_banner.get_attribute("data-v4-device-scope"), "mobile")

            # Edit Mobile font_size_px via Inspector and verify cross-device preservation + reload persistence
            page.get_by_role("tab", name="ظاهر و تایپوگرافی").click()
            page.wait_for_timeout(150)
            font_input = page.locator("input[aria-label='اندازه متن']").first
            font_input.wait_for(state="visible", timeout=5000)
            font_input.fill("26")
            page.locator("#doneElementEditor").click()
            page.wait_for_timeout(900)

            def _find_heading():
                self.draft.refresh_from_db()
                for region in (self.draft.composition.get("regions") or {}).values():
                    for node in (region.get("nodes") or {}).values():
                        if node.get("type") == "heading":
                            return node
                return None

            h1_saved = _find_heading()
            self.assertIsNotNone(h1_saved)
            self.assertEqual(h1_saved["style"].get("font_size_px"), 52)
            self.assertEqual(h1_saved["overrides"]["tablet"]["style"].get("font_size_px"), 40)
            self.assertEqual(h1_saved["overrides"]["mobile"]["style"].get("font_size_px"), 26)

            # Reload Studio and verify Mobile override persistence
            page.reload(wait_until="networkidle")
            page.locator("#canvasRoot iframe").wait_for(state="visible", timeout=10000)
            page.locator("#deviceSelect").select_option("360")
            page.wait_for_timeout(800)
            page.frame_locator("#canvasRoot iframe").locator(".sfb-composition-heading").first.click()
            page.wait_for_timeout(400)
            page.locator(".hud-toolbar button", has_text="ویرایش").first.click()
            page.wait_for_timeout(300)
            page.get_by_role("tab", name="ظاهر و تایپوگرافی").click()
            page.wait_for_timeout(150)
            persisted_val = page.locator("input[aria-label='اندازه متن']").first.input_value()
            self.assertEqual(persisted_val, "26")

            # Reset mobile overrides via Inspector button
            reset_btn = page.locator("[data-v4-reset-override='1']").first
            reset_btn.wait_for(state="visible", timeout=4000)
            reset_btn.click()
            page.wait_for_timeout(900)

            h1_saved = _find_heading()
            self.assertEqual(h1_saved["style"].get("font_size_px"), 52)
            self.assertEqual(h1_saved["overrides"]["tablet"]["style"].get("font_size_px"), 40)
            self.assertNotIn("font_size_px", (h1_saved.get("overrides", {}).get("mobile", {}).get("style") or {}))

            # Undo restores mobile font_size_px=26; Redo removes it again
            page.locator("#btnUndo").click()
            page.wait_for_timeout(900)
            h1_saved = _find_heading()
            self.assertEqual(h1_saved["overrides"]["mobile"]["style"].get("font_size_px"), 26)

            page.locator("#btnRedo").click()
            page.wait_for_timeout(900)
            h1_saved = _find_heading()
            self.assertNotIn("font_size_px", (h1_saved.get("overrides", {}).get("mobile", {}).get("style") or {}))

            browser.close()
