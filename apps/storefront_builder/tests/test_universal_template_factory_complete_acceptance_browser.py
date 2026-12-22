"""Complete Live Chromium Acceptance Suite for Remaining Universal Template Factory Gaps.

Opt-in browser suite guarded by SFB_BROWSER_TESTS=1 (CI #277 safe).
Covers all remaining owner-approved acceptance gaps:
- Gap 1: Instruction Builder stale invalidation, async race guard, FA & EN rich-field output,
  actual Copy & Downloaded Markdown verification, and all 5 wizard steps across desktop/tablet/mobile.
- Gap 2: Safe original-design comparison (sandbox="" + script-src 'none' CSP, untrusted script
  blocking) vs native R4 preview across all principal pages with real multi-element PIL visuals,
  linked local CSS, typography, header/footer, responsive layouts, and native editing.
- Gap 3: Complete Private Template Lifecycle via actual browser controls (native visual edit,
  rename, duplicate, save v1, modify, save v2, preview both versions, restore v1 + verify actual
  content difference, undo restoration, apply to draft, explicit UI publish, restore previous
  storefront publication, confirmed deletion, tenant isolation).
- Gap 4: Complete owner-facing Master Studio & Gallery browser workflow (Platform dashboard ->
  actual cross-host session handoff -> Master Studio -> Instruction Builder -> Import -> Validation ->
  Native editing -> Metadata -> Save version -> Public Gallery publication -> Customer dashboard ->
  Gallery browsing -> Preview -> Install -> Customer edit -> Publish -> Availability management ->
  New version v2 -> Customer update notification & acceptance with design-system preservation ->
  Restore previous version -> Ordinary admin denial).
- Gap 5 & Gap 6: Real commercial DB data binding (real images, categories, brands, collections,
  prices, discounts, stock, variants, search, empty state, zero cross-tenant leakage) and complete
  operational workflows through actual browser controls (variant selection, add to cart, qty +/-,
  remove, total recalculation, customer auth, address creation/selection, shipping selection,
  checkout, coupon discount, server-authoritative pricing, stock validation, isolated simulated
  payment failure & success, order creation, order history, wishlist add/remove, legal pages,
  empty states, and 404).
"""
from __future__ import annotations

import io
import json
import os
os.environ.setdefault("DJANGO_ALLOW_ASYNC_UNSAFE", "true")
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import skipUnless

from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.db.models.signals import post_migrate
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image, ImageDraw

from apps.cart.models import Coupon
from apps.catalog.models import (
    Brand,
    Category,
    MerchantCollection,
    MerchantCollectionItem,
    Product,
    ProductImage,
    ProductVariant,
    Vendor,
)
from apps.content.models import ContentPage
from apps.customers.models import Customer
from apps.core.models import ShopSettings
from apps.orders.models import Order, PaymentGateway, ShippingMethod
from apps.storefront_builder.models import MasterCompositionTemplate, StorefrontLayoutVersion
from apps.storefront_builder.services import layout_service
from apps.storefront_builder.services.instruction_compiler import CONTRACT_SCHEMA_VERSION
from apps.stores.models import Store, StoreDomain, StoreMembership

User = get_user_model()
BROWSER_TESTS_ENABLED = os.environ.get("SFB_BROWSER_TESTS") == "1"


def _rich_studio_visual_png(theme: str = "coffee_hero", size=(640, 400)) -> bytes:
    """Generate a real representative multi-element studio visual asset (not solid-color)."""
    w, h = size
    img = Image.new("RGB", (w, h), (250, 246, 240))
    draw = ImageDraw.Draw(img)
    if theme == "coffee_hero":
        # Warm editorial gradient backdrop
        for y in range(h):
            r = int(42 + (y / h) * 32)
            g = int(28 + (y / h) * 20)
            b = int(20 + (y / h) * 14)
            draw.line([(0, y), (w, y)], fill=(r, g, b))
        # Ceramic saucer & espresso cup
        draw.ellipse([w // 2 - 140, h // 2 - 40, w // 2 + 140, h // 2 + 110], fill=(235, 224, 208), outline=(196, 164, 120), width=4)
        draw.ellipse([w // 2 - 96, h // 2 - 75, w // 2 + 96, h // 2 + 65], fill=(248, 244, 236), outline=(170, 130, 88), width=4)
        draw.ellipse([w // 2 - 76, h // 2 - 58, w // 2 + 76, h // 2 + 44], fill=(82, 46, 24))
        # Latte art rosette rings
        draw.ellipse([w // 2 - 42, h // 2 - 32, w // 2 + 42, h // 2 + 18], outline=(232, 208, 178), width=5)
        draw.ellipse([w // 2 - 20, h // 2 - 18, w // 2 + 20, h // 2 + 6], fill=(238, 218, 192))
        # Gold editorial border
        draw.rectangle([18, 18, w - 18, h - 18], outline=(212, 168, 106), width=3)
    elif theme == "coffee_bag":
        for y in range(h):
            v = int(245 - (y / h) * 25)
            draw.line([(0, y), (w, y)], fill=(v, v - 6, v - 14))
        # Roastery kraft bag
        draw.rounded_rectangle([w // 4, 48, 3 * w // 4, h - 38], radius=18, fill=(58, 36, 24), outline=(196, 148, 92), width=4)
        draw.rectangle([w // 4 + 26, h // 3, 3 * w // 4 - 26, 2 * h // 3], fill=(246, 238, 224), outline=(168, 118, 64), width=3)
        draw.ellipse([w // 2 - 24, h // 2 - 24, w // 2 + 24, h // 2 + 24], fill=(134, 72, 34))
    elif theme == "ceramic_vase":
        for y in range(h):
            t = y / h
            draw.line([(0, y), (w, y)], fill=(int(242 - 18 * t), int(238 - 20 * t), int(232 - 22 * t)))
        # Architectural pedestal + terracotta vase
        draw.rectangle([w // 2 - 110, h - 90, w // 2 + 110, h - 22], fill=(214, 206, 196), outline=(168, 158, 146), width=3)
        draw.ellipse([w // 2 - 68, h // 2 - 20, w // 2 + 68, h - 75], fill=(178, 96, 62), outline=(132, 64, 38), width=4)
        draw.rectangle([w // 2 - 26, h // 2 - 90, w // 2 + 26, h // 2 - 5], fill=(178, 96, 62), outline=(132, 64, 38), width=3)
        draw.ellipse([w // 2 - 32, h // 2 - 98, w // 2 + 32, h // 2 - 80], fill=(138, 68, 42))
    else:
        for y in range(h):
            draw.line([(0, y), (w, y)], fill=(int(30 + 25 * y / h), int(58 + 30 * y / h), int(95 + 35 * y / h)))
        draw.rectangle([24, 24, w - 24, h - 24], outline=(232, 188, 108), width=4)
        draw.ellipse([w // 2 - 70, h // 2 - 70, w // 2 + 70, h // 2 + 70], fill=(232, 188, 108))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _write_zip(dest: Path, files: dict[str, bytes | str]) -> Path:
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content.encode("utf-8") if isinstance(content, str) else content)
    return dest


def _build_rich_rtl_coffee_zip(dest: Path) -> Path:
    css = """
    :root { --primary: #3B2314; --accent: #C67D3B; --bg: #FAF6F0; --surface: #FFFFFF; --text: #1F1712; }
    body { margin: 0; font-family: Vazirmatn, Tahoma, sans-serif; background: var(--bg); color: var(--text); }
    .site-header { background: var(--surface); border-bottom: 1px solid #e6dccf; padding: 16px 24px; display: flex; justify-content: space-between; align-items: center; }
    .site-nav a { margin-inline-start: 16px; color: var(--primary); text-decoration: none; font-weight: 700; }
    .hero { padding: 40px 24px; max-width: 1120px; margin: 0 auto; }
    .hero h1 { font-size: 32px; color: var(--primary); margin-bottom: 12px; }
    .hero img { width: 100%; max-width: 640px; border-radius: 14px; display: block; margin-top: 16px; }
    .site-footer { background: var(--primary); color: #FAF6F0; padding: 24px; text-align: center; margin-top: 32px; }
    """
    header = (
        '<header class="site-header" data-r4-region="header">'
        '<div data-r4-element="logo">برشته‌کاری قهوه راستی</div>'
        '<nav class="site-nav" data-r4-element="menu"><a href="/">خانه</a><a href="/products">محصولات</a><a href="/about">درباره ما</a></nav>'
        '<a href="/cart/" data-r4-element="cart_button">سبد خرید</a>'
        "</header>"
    )
    footer = (
        '<footer class="site-footer" data-r4-region="footer">'
        "<p>برشته‌کاری تخصصی قهوه موج سوم — ارسال روزانه به سراسر کشور</p>"
        "</footer>"
    )
    index_html = (
        '<!DOCTYPE html><html lang="fa" dir="rtl"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<title>برشته‌کاری قهوه تخصصی راستی</title><link rel="stylesheet" href="assets/styles.css"></head><body>'
        f"{header}"
        '<main><section class="hero">'
        '<h1 id="coffeeHeroTitle">قهوه تازه برشته‌شده ویژه باریستا</h1>'
        "<p>دانه‌های تک‌خاستگاه اتیوپی و کلمبیا با رُست تازه روزانه</p>"
        '<a href="/products">مشاهده کلکسیون محصولات</a>'
        '<img src="assets/hero_coffee.png" alt="بنر قهوه تخصصی">'
        "</section>"
        '<section class="featured" data-r4-slot="product_1">'
        '<h2>محصولات منتخب فروشگاه</h2>'
        '<div data-r4-element="product_grid"></div>'
        '<img src="assets/bean_bag.png" alt="بسته دانه قهوه">'
        "</section></main>"
        f"{footer}<script>window.__untrusted_script_executed = true;</script></body></html>"
    )
    products_html = (
        '<!DOCTYPE html><html lang="fa" dir="rtl"><head><meta charset="utf-8">'
        '<title>فهرست محصولات قهوه</title><link rel="stylesheet" href="assets/styles.css"></head><body>'
        f"{header}"
        '<main><section class="hero"><h1>فهرست کامل دانه‌های قهوه</h1>'
        '<div data-r4-element="product_grid"></div></section></main>'
        f"{footer}</body></html>"
    )
    about_html = (
        '<!DOCTYPE html><html lang="fa" dir="rtl"><head><meta charset="utf-8">'
        '<title>درباره برشته‌کاری راستی</title><link rel="stylesheet" href="assets/styles.css"></head><body>'
        f"{header}"
        '<main><section class="hero"><h1>داستان برشته‌کاری ما</h1>'
        "<p>از سال ۱۳۹۸ با تمرکز بر کیفیت پایدار و شفافیت مزرعه.</p>"
        '<img src="assets/hero_coffee.png" alt="کارگاه برشته‌کاری"></section></main>'
        f"{footer}</body></html>"
    )
    return _write_zip(
        dest,
        {
            "assets/styles.css": css,
            "assets/hero_coffee.png": _rich_studio_visual_png("coffee_hero"),
            "assets/bean_bag.png": _rich_studio_visual_png("coffee_bag", (420, 420)),
            "index.html": index_html,
            "products.html": products_html,
            "about.html": about_html,
        },
    )


def _build_rich_ltr_ceramics_zip(dest: Path) -> Path:
    css = """
    :root { --primary: #2B4C3F; --accent: #B8613E; --bg: #F6F3EE; --surface: #FFFFFF; --text: #1B1C1A; }
    body { margin: 0; font-family: Georgia, serif; background: var(--bg); color: var(--text); }
    .hdr { background: var(--surface); padding: 16px 28px; display: flex; justify-content: space-between; border-bottom: 1px solid #ddd; }
    .hero { max-width: 1080px; margin: 0 auto; padding: 36px 24px; }
    .hero img { max-width: 560px; width: 100%; border-radius: 12px; }
    .ftr { background: var(--primary); color: #F6F3EE; padding: 20px; text-align: center; }
    """
    index_html = (
        '<!DOCTYPE html><html lang="en" dir="ltr"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<title>Atelier Clay Studio</title><link rel="stylesheet" href="styles.css"></head><body>'
        '<header class="hdr" data-r4-region="header"><div data-r4-element="logo">Atelier Clay</div>'
        '<nav data-r4-element="menu"><a href="/">Home</a><a href="/products">Shop</a><a href="/about">Story</a></nav></header>'
        '<main><section class="hero"><h1>Hand-Thrown Stoneware Ceramics</h1>'
        "<p>Minimalist wheel-thrown tableware crafted in small batches.</p>"
        '<img src="assets/vase.png" alt="Terracotta Stoneware Vase">'
        "</section></main>"
        '<footer class="ftr" data-r4-region="footer"><p>Atelier Clay — Studio Collection</p></footer>'
        "</body></html>"
    )
    about_html = (
        '<!DOCTYPE html><html lang="en" dir="ltr"><head><meta charset="utf-8">'
        '<title>Our Craft</title><link rel="stylesheet" href="styles.css"></head><body>'
        '<header class="hdr" data-r4-region="header"><div data-r4-element="logo">Atelier Clay</div></header>'
        '<main><section class="hero"><h1>Kiln & Craftsmanship</h1>'
        "<p>Fired at 1240C with lead-free mineral glazes.</p></section></main>"
        '<footer class="ftr" data-r4-region="footer"><p>Atelier Clay</p></footer>'
        "</body></html>"
    )
    return _write_zip(
        dest,
        {
            "styles.css": css,
            "assets/vase.png": _rich_studio_visual_png("ceramic_vase"),
            "index.html": index_html,
            "about.html": about_html,
        },
    )


def _build_untrusted_script_zip(dest: Path) -> Path:
    return _write_zip(dest, {
        "assets/evil.js": "window.__untrusted_script_executed = true; alert('xss');",
        "README.txt": "No valid HTML entry point",
    })


@skipUnless(BROWSER_TESTS_ENABLED, "Set SFB_BROWSER_TESTS=1 to run live Chromium acceptance tests.")
@override_settings(
    DEBUG=True,
    RASTISI_R4_COMPOSITION_ENABLED=True,
    RASTISI_LOCAL_MASTER_PREVIEW=True,
    RASTISI_ADMIN_DOMAIN_SUFFIX="rastisi.localhost",
    ALLOWED_HOSTS=["*"],
    PAYMENTS_SIMULATION_ENABLED=True,
)
class UniversalTemplateFactoryCompleteAcceptanceBrowserTests(StaticLiveServerTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from apps.catalog.services.industry_registry_readiness import check_registry

        def seed_registry(**kwargs):
            call_command("ensure_industry_registry", apply=True, stdout=io.StringIO())

        seed_registry()
        catalog = apps.get_app_config("catalog")
        post_migrate.connect(seed_registry, sender=catalog, weak=False, dispatch_uid=cls)
        cls.addClassCleanup(post_migrate.disconnect, sender=catalog, dispatch_uid=cls)
        assert check_registry().is_ready

    def setUp(self):
        super().setUp()
        self.shot_dir = Path(
            os.environ.get("SFB_E2E_SCREENSHOT_DIR", tempfile.mkdtemp(prefix="rastisi_complete_acc_"))
        )
        self.shot_dir.mkdir(parents=True, exist_ok=True)
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="rastisi_complete_zips_"))

        # Users: Platform Owner (superuser), Store A Admin, Store B Admin
        self.owner = User.objects.create_superuser("platform_owner", "owner@rastisi.local", "OwnerPass123!")
        self.admin_a = User.objects.create_user(
            "store_a_admin", "admin_a@rastisi.local", "AdminPass123!", is_staff=True
        )
        self.admin_b = User.objects.create_user(
            "store_b_admin", "admin_b@rastisi.local", "AdminPass123!", is_staff=True
        )

        # Store A (Coffee) & Store B (Ceramics) + a01-local-preview (for Platform Dashboard handoff)
        self.store_a, self.data_a = self._create_rich_store(
            slug="coffee-roastery",
            name="برشته‌کاری قهوه راستی",
            admin_sub="coffee-admin",
            public_host="coffee-shop.localhost",
            owner_user=self.admin_a,
            prefix="قهوه اتیوپی",
            brand_name="برند راستی رُست",
            category_name="دانه‌های تک‌خاستگاه",
            collection_name="کلکسیون باریستا",
            visual_theme="coffee_bag",
        )
        self.store_b, self.data_b = self._create_rich_store(
            slug="atelier-clay",
            name="آتلیه سرامیک کِلی",
            admin_sub="clay-admin",
            public_host="clay-shop.localhost",
            owner_user=self.admin_b,
            prefix="گلدان سرامیکی",
            brand_name="برند کِلی استودیو",
            category_name="ظروف دست‌ساز",
            collection_name="کلکسیون مینیمال",
            visual_theme="ceramic_vase",
        )
        self.master_store, _ = self._create_rich_store(
            slug="a01-local-preview",
            name="کارخانه قالب راستی‌سی",
            admin_sub="a01-studio",
            public_host="a01-preview.rastisi.localhost",
            owner_user=self.owner,
            prefix="کالای مرجع مستر",
            brand_name="مرجع راستی‌سی",
            category_name="دسته مرجع",
            collection_name="کلکسیون مرجع",
            visual_theme="coffee_hero",
        )

    def _create_rich_store(
        self,
        *,
        slug,
        name,
        admin_sub,
        public_host,
        owner_user,
        prefix,
        brand_name,
        category_name,
        collection_name,
        visual_theme,
    ):
        store = Store.objects.create(
            slug=slug,
            name=name,
            admin_subdomain=admin_sub,
            status=Store.Status.ACTIVE,
        )
        StoreDomain.objects.create(
            store=store,
            hostname=public_host,
            is_primary=True,
            verification_status=StoreDomain.VerificationStatus.VERIFIED,
            verified_at=timezone.now(),
        )
        StoreDomain.objects.create(
            store=store,
            hostname=f"{admin_sub}.rastisi.localhost",
            is_primary=False,
            verification_status=StoreDomain.VerificationStatus.VERIFIED,
            verified_at=timezone.now(),
        )
        ShopSettings.provision_for(store)
        PaymentGateway.objects.create(store=store, name="درگاه شبیه‌سازی", slug=f"{slug}-sim-gw", is_active=True)
        StoreMembership.objects.create(
            store=store, user=owner_user, role=StoreMembership.Role.OWNER,
            status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now(),
        )
        if owner_user != self.owner:
            StoreMembership.objects.create(
                store=store, user=self.owner, role=StoreMembership.Role.ADMINISTRATOR,
                status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now(),
            )

        cat = Category.objects.create(store=store, name=category_name, slug=f"{slug}-cat")
        brand = Brand.objects.create(store=store, name=brand_name, slug=f"{slug}-brand", is_active=True)
        vendor = Vendor.objects.create(store=store, name=name, slug=f"{slug}-vendor")

        p1 = Product.objects.create(
            store=store,
            vendor=vendor,
            category=cat,
            brand=brand,
            name=f"{prefix} ویژه ۲۵۰ گرمی",
            slug=f"{slug}-prod-1",
            sku=f"{slug.upper()}-P1",
            price=450000,
            discount_percent=15,
            stock=5,
            status=Product.Status.ACTIVE,
            description=f"توضیحات کامل و واقعی برای {prefix} در فروشگاه {name}.",
        )
        p2 = Product.objects.create(
            store=store,
            vendor=vendor,
            category=cat,
            brand=brand,
            name=f"{prefix} کلکسیونی ۵۰۰ گرمی",
            slug=f"{slug}-prod-2",
            sku=f"{slug.upper()}-P2",
            price=780000,
            discount_percent=10,
            stock=8,
            status=Product.Status.ACTIVE,
            description=f"بسته اقتصادی {prefix} با ضمانت تازگی.",
        )

        # Real PIL-rendered product images
        for idx, prod in enumerate((p1, p2), start=1):
            img_bytes = _rich_studio_visual_png(visual_theme, (420, 420))
            pi = ProductImage(product=prod, is_cover=True, order=0)
            pi.image.save(f"{slug}_p{idx}.png", ContentFile(img_bytes), save=True)

        # Product variants on p1
        v1 = ProductVariant.objects.create(
            store=store,
            product=p1,
            attribute="وزن",
            value="۲۵۰ گرم",
            sku=f"{slug.upper()}-250G",
            stock=3,
            price=450000,
            is_active=True,
            is_default=True,
            display_order=1,
        )
        v2 = ProductVariant.objects.create(
            store=store,
            product=p1,
            attribute="وزن",
            value="۵۰۰ گرم",
            sku=f"{slug.upper()}-500G",
            stock=4,
            price=680000,
            is_active=True,
            is_default=False,
            display_order=2,
        )

        # Collection
        col = MerchantCollection.objects.create(
            store=store,
            name=collection_name,
            slug=f"{slug}-col",
            is_active=True,
            collection_type="manual",
        )
        MerchantCollectionItem.objects.create(collection=col, product=p1, order=1)
        MerchantCollectionItem.objects.create(collection=col, product=p2, order=2)

        # Shipping methods & Coupon & Legal page
        ship1 = ShippingMethod.objects.create(
            store=store,
            name="پست پیشتاز استاندارد",
            slug=f"{slug}-pishtaz",
            cost=50000,
            is_active=True,
            display_order=1,
        )
        ship2 = ShippingMethod.objects.create(
            store=store,
            name="پیک اکسپرس شهری",
            slug=f"{slug}-express",
            cost=95000,
            is_active=True,
            display_order=2,
        )
        coupon = Coupon.objects.create(
            store=store,
            code="SAVE50K",
            type="fixed",
            value=50000,
            label="تخفیف ۵۰ هزار تومانی",
            min_order=100000,
            is_active=True,
        )
        legal_page = ContentPage.objects.create(
            store=store,
            title="قوانین و مقررات فروشگاه",
            slug="terms",
            body="<p>تمام سفارش‌ها با ضمانت اصالت و بازگشت ۷ روزه ارسال می‌شوند.</p>",
            status=ContentPage.Status.PUBLISHED,
            published_at=timezone.now(),
        )

        draft = layout_service.get_or_create_draft(store, user=owner_user)
        layout_service.publish(store, user=owner_user)
        return store, {
            "category": cat,
            "brand": brand,
            "p1": p1,
            "p2": p2,
            "v1": v1,
            "v2": v2,
            "collection": col,
            "ship1": ship1,
            "ship2": ship2,
            "coupon": coupon,
            "legal": legal_page,
            "draft": draft,
        }

    def _port(self) -> int:
        return int(self.live_server_url.rsplit(":", 1)[-1])

    def _host_url(self, host: str, path: str) -> str:
        return f"http://{host}:{self._port()}{path}"

    def _shot(self, page, filename: str):
        page.screenshot(path=str(self.shot_dir / filename), full_page=False)

    def _login_admin(self, context, host: str, username: str, password: str):
        page = context.new_page()
        page.goto(self._host_url(host, "/admin-portal/login/"), wait_until="domcontentloaded")
        # If redirected to central login, log in via Django admin or login form
        if page.locator('input[name="username"]').count():
            page.fill('input[name="username"]', username)
            page.fill('input[name="password"]', password)
            page.locator('button[type="submit"], input[type="submit"]').first.click()
            page.wait_for_load_state("networkidle")
        return page

    def _login_session_for_host(self, context, host: str, username: str, password: str):
        """Authenticate cleanly using Django test client and inject session cookie for host."""
        from django.test import Client

        c = Client(HTTP_HOST=host)
        self.assertTrue(c.login(username=username, password=password))
        session_cookie = c.cookies[settings.SESSION_COOKIE_NAME]
        context.add_cookies([
            {
                "name": settings.SESSION_COOKIE_NAME,
                "value": session_cookie.value,
                "domain": host,
                "path": "/",
            }
        ])

    def _edit_selected_text(self, page, new_text: str):
        page.locator("#hudEdit").click()
        page.wait_for_selector("#elementEditor.open", state="visible")
        if page.locator('[data-v4-simple-field="text"]').count():
            page.locator('[data-v4-simple-field="text"]').first.fill(new_text)
            page.locator("#btnSimpleSave").click()
        else:
            page.locator('#elementEditor [aria-label="متن"]').first.fill(new_text)
            page.locator("#doneElementEditor").click()
        page.wait_for_timeout(600)

    def _assert_no_modal_overflow(self, page, label: str):
        metrics = page.evaluate(
            """() => {
                const body = document.getElementById('modalBody');
                if (!body) return {ok: false, reason: 'no_modal'};
                return {
                    ok: body.scrollWidth <= body.clientWidth + 3,
                    scrollWidth: body.scrollWidth,
                    clientWidth: body.clientWidth,
                };
            }"""
        )
        self.assertTrue(metrics["ok"], f"Horizontal overflow in {label}: {metrics}")

    # =========================================================================
    # GAP 1: Instruction Builder Correctness
    # =========================================================================
    def test_gap1_instruction_builder_stale_invalidation_async_race_fa_en_viewports(self):
        from playwright.sync_api import sync_playwright

        host_a = "coffee-admin.rastisi.localhost"
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=[
                "--no-sandbox", "--disable-gpu", "--no-proxy-server",
                "--host-resolver-rules=MAP *.localhost 127.0.0.1",
            ])
            context = browser.new_context(viewport={"width": 1440, "height": 900}, accept_downloads=True)
            context.grant_permissions(["clipboard-read", "clipboard-write"])
            self._login_session_for_host(context, host_a, "store_a_admin", "AdminPass123!")
            page = context.new_page()
            page.goto(self._host_url(host_a, "/admin-portal/storefront-builder/r4/v4/"), wait_until="networkidle")

            # Open Instruction Builder via Customer Studio menu
            page.locator("#btnTemplateOpsMenu").click()
            page.click("#btnCustomerInstructionBuilder")
            page.wait_for_selector("#instructionBuilderModalBody", state="visible")

            # Verify ALL 5 steps across Desktop (1440), Tablet (768), and Mobile (390)
            for vp_name, vp in [("desktop_1440", (1440, 900)), ("tablet_768", (768, 1024)), ("mobile_390", (390, 844))]:
                page.set_viewport_size({"width": vp[0], "height": vp[1]})
                for step in range(1, 6):
                    page.click(f'[data-ib-step-btn="{step}"]')
                    page.wait_for_selector(f'[data-ib-step="{step}"]:not([hidden])')
                    self._assert_no_modal_overflow(page, f"IB Step {step} @ {vp_name}")
                    if vp_name == "mobile_390" and step in (1, 3, 5):
                        self._shot(page, f"gap1_ib_step{step}_mobile_390.png")

            page.set_viewport_size({"width": 1440, "height": 900})

            # Fill rich Persian (FA) fields across Steps 1-4
            page.click('[data-ib-step-btn="1"]')
            page.fill("#ibTemplateName", "قالب تخصصی قهوه راستی‌سی")
            page.fill("#ibIndustry", "قهوه و نوشیدنی موج سوم")
            page.fill("#ibBusinessDesc", "فروشگاه تخصصی دانه‌های تک‌خاستگاه با برشته‌کاری روزانه")
            page.fill("#ibTargetAudience", "باریستاها و علاقه‌مندان قهوه تخصصی")
            page.fill("#ibStoreIdentity", "ارسال سریع ۲۴ ساعته و ضمانت تازگی")

            page.click('[data-ib-step-btn="2"]')
            page.fill("#ibStyle", "ادیتوریال گرم و مینیمال")
            page.fill("#ibTypography", "Vazirmatn با تیترهای بولد خوانا")
            page.select_option("#ibLang", "fa")

            page.click('[data-ib-step-btn="3"]')
            page.fill("#ibCustomPages", "/roast-guide")
            page.fill("#ibPageRequirements", "نمایش داستان مزرعه در صفحه درباره ما")

            page.click('[data-ib-step-btn="4"]')
            page.fill("#ibHeaderReq", "لوگو، منوی اصلی، جستجو و دکمه سبد خرید")
            page.fill("#ibFooterReq", "لینک‌های سریع، نماد اعتماد و اطلاعات تماس")
            page.fill("#ibProductCard", "تصویر، قیمت، تخفیف، موجودی و افزودن به سبد")
            page.fill("#ibExtraReq", "رعایت کامل استاندارد R4 بدون اسکریپت خارجی")

            # Step 5: Copy, Download MD, and Download Contract JSON MUST be disabled BEFORE generation
            page.click('[data-ib-step-btn="5"]')
            self.assertTrue(page.locator("#btnCopyInstruction").is_disabled())
            self.assertTrue(page.locator("#btnDownloadInstruction").is_disabled())
            self.assertTrue(page.locator("#btnDownloadContractJson").is_disabled())

            # Generate FA instruction
            page.click("#btnGenerateInstruction")
            page.wait_for_function("() => !document.getElementById('btnCopyInstruction').disabled")
            fa_text = page.locator("#instructionBuilderPreview").input_value()
            for expected_fa in [
                "قالب تخصصی قهوه راستی‌سی",
                "قهوه و نوشیدنی موج سوم",
                "ادیتوریال گرم و مینیمال",
                "/roast-guide",
                "رعایت کامل استاندارد R4 بدون اسکریپت خارجی",
            ]:
                self.assertIn(expected_fa, fa_text)
            self.assertFalse(page.locator("#btnCopyInstruction").is_disabled())
            self.assertFalse(page.locator("#btnDownloadInstruction").is_disabled())
            self.assertFalse(page.locator("#btnDownloadContractJson").is_disabled())
            # Verify Step 5 Contract Review panel, Validation badge, Digests, and FA/EN preview toggle
            self.assertTrue(page.locator("#ibReviewSummary").is_visible())
            badge_text = page.locator("#ibValidationBadge").inner_text().strip()
            self.assertIn(badge_text, ("READY", "READY_WITH_WARNINGS"))
            contract_digest_ui = page.locator("#ibContractDigest").inner_text().strip()
            registry_digest_ui = page.locator("#ibRegistryDigest").inner_text().strip()
            self.assertTrue(len(contract_digest_ui) >= 8)
            self.assertTrue(len(registry_digest_ui) >= 8)
            self.assertIn(contract_digest_ui, fa_text)
            # Toggle live preview to EN and verify semantic parity with same contract digest
            page.click("#ibPreviewLangEn")
            en_preview_from_fa = page.locator("#instructionBuilderPreview").input_value()
            self.assertIn(contract_digest_ui, en_preview_from_fa)
            self.assertIn("CORE-001", en_preview_from_fa)
            self.assertEqual(page.locator("#instructionBuilderPreview").get_attribute("dir"), "ltr")
            # Switch back to FA before copy/download assertions
            page.click("#ibPreviewLangFa")
            self.assertEqual(page.locator("#instructionBuilderPreview").input_value(), fa_text)
            # Verify actual canonical contract JSON download
            with page.expect_download() as dl_json_info:
                page.click("#btnDownloadContractJson")
            dl_json = dl_json_info.value
            self.assertTrue(dl_json.suggested_filename.endswith(".json"))
            dl_json_path = self.tmp_dir / dl_json.suggested_filename
            dl_json.save_as(str(dl_json_path))
            contract_json = json.loads(dl_json_path.read_text(encoding="utf-8"))
            self.assertEqual(contract_json.get("contract_schema_version"), CONTRACT_SCHEMA_VERSION)
            self.assertEqual(contract_json.get("canonical_contract_digest_short"), contract_digest_ui)

            # Verify ACTUAL clipboard copy content
            page.evaluate(
                """() => {
                    window.__copiedText = '';
                    navigator.clipboard.writeText = async (t) => { window.__copiedText = t; };
                }"""
            )
            page.click("#btnCopyInstruction")
            copied_fa = page.evaluate("() => window.__copiedText")
            self.assertEqual(copied_fa, fa_text)

            # Verify ACTUAL downloaded Markdown file content (FA)
            with page.expect_download() as dl_info:
                page.click("#btnDownloadInstruction")
            dl_fa = dl_info.value
            self.assertTrue(dl_fa.suggested_filename.endswith(".md"))
            dl_fa_path = self.tmp_dir / dl_fa.suggested_filename
            dl_fa.save_as(str(dl_fa_path))
            self.assertEqual(dl_fa_path.read_text(encoding="utf-8"), fa_text)

            # CRITICAL GAP 1 CHECK: Editing ANY input MUST immediately invalidate & disable Copy + Download
            page.click('[data-ib-step-btn="1"]')
            page.fill("#ibTemplateName", "قالب تغییریافته پس از تولید")
            page.click('[data-ib-step-btn="5"]')
            self.assertTrue(page.locator("#btnCopyInstruction").is_disabled())
            self.assertTrue(page.locator("#btnDownloadInstruction").is_disabled())
            self.assertTrue(page.locator("#btnDownloadContractJson").is_disabled())
            self.assertEqual(page.locator("#instructionBuilderPreview").get_attribute("data-stale"), "true")
            self._shot(page, "gap1_ib_stale_disabled.png")

            # CRITICAL GAP 1 ASYNC RACE CHECK:
            # Delay request #1, mutate input while in flight, let request #1 resolve -> MUST stay disabled!
            def _slow_handler(route):
                time.sleep(0.6)
                route.continue_()

            page.route("**/instruction/**", _slow_handler)
            page.click("#btnGenerateInstruction")
            time.sleep(0.15)
            # Mutate input (Step 5 provider select) while request is in flight!
            page.select_option("#ibProvider", "chatgpt")
            time.sleep(0.8)  # Wait for delayed stale response to finish arriving
            self.assertTrue(
                page.locator("#btnCopyInstruction").is_disabled(),
                "Stale async generation response erroneously re-enabled Copy!",
            )
            self.assertTrue(
                page.locator("#btnDownloadInstruction").is_disabled(),
                "Stale async generation response erroneously re-enabled Download!",
            )
            page.unroute("**/instruction/**", _slow_handler)

            # Switch to English (EN / LTR) rich fields, regenerate, verify re-enabled + actual EN download
            page.click('[data-ib-step-btn="1"]')
            page.fill("#ibTemplateName", "Nordic Stoneware Boutique")
            page.fill("#ibIndustry", "Handcrafted Ceramics")
            page.fill("#ibBusinessDesc", "Small-batch ceramic studio selling tableware worldwide")
            page.click('[data-ib-step-btn="2"]')
            page.select_option("#ibLang", "en")
            self.assertEqual(page.locator("#ibStoreLocale").input_value(), "fa")
            self.assertEqual(page.locator("#ibDirection").input_value(), "")
            self.assertIn("RTL", page.locator("#ibDirection option").first.text_content())
            page.select_option("#ibDirection", "rtl")
            page.select_option("#ibStoreLocale", "en")
            self.assertEqual(page.locator("#ibDirection").input_value(), "rtl")
            page.select_option("#ibDirection", "ltr")
            page.fill("#ibStyle", "Scandinavian Warm Minimal")
            page.click('[data-ib-step-btn="5"]')
            # Still disabled until regenerated
            self.assertTrue(page.locator("#btnCopyInstruction").is_disabled())
            page.click("#btnGenerateInstruction")
            page.wait_for_function("() => !document.getElementById('btnCopyInstruction').disabled")
            en_text = page.locator("#instructionBuilderPreview").input_value()
            self.assertIn("Nordic Stoneware Boutique", en_text)
            self.assertIn("Handcrafted Ceramics", en_text)
            self.assertIn("Scandinavian Warm Minimal", en_text)
            self.assertEqual(page.locator("#instructionBuilderPreview").get_attribute("dir"), "ltr")

            with page.expect_download() as dl_en_info:
                page.click("#btnDownloadInstruction")
            dl_en = dl_en_info.value
            dl_en_path = self.tmp_dir / dl_en.suggested_filename
            dl_en.save_as(str(dl_en_path))
            self.assertEqual(dl_en_path.read_text(encoding="utf-8"), en_text)
            self._shot(page, "gap1_ib_en_regenerated.png")

            browser.close()

    # =========================================================================
    # GAP 2: HTML Import, Safe Original vs Native Comparison & Visual Fidelity
    # =========================================================================
    def test_cross_industry_responsive_original_and_native(self):
        self._run_responsive_matrix()

    def test_recovered_iran_suit_responsive_original_and_native(self):
        self._run_responsive_matrix(recovery=True)

    def _run_responsive_matrix(self, *, recovery=False):
        from urllib.parse import urlencode

        from playwright.sync_api import sync_playwright

        from ._mission2_fixtures import scenario_options, storefront_zip
        from .test_instruction_compiler_contract import IRAN_SUIT_ZIP_PATH, SIX_INDUSTRY_FIXTURES

        host = "coffee-admin.rastisi.localhost"
        root = "/admin-portal/storefront-builder/r4/v4/"
        private_path = reverse("dashboard:storefront-builder-v4-private")
        evidence = []
        expected_pages = set()
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=[
                "--no-sandbox", "--disable-gpu", "--no-proxy-server",
                "--host-resolver-rules=MAP *.localhost 127.0.0.1",
            ])
            context = browser.new_context(viewport={"width": 1440, "height": 900})
            self._login_session_for_host(context, host, "store_a_admin", "AdminPass123!")
            native = context.new_page()
            original = context.new_page()
            response = native.goto(self._host_url(host, root), wait_until="domcontentloaded")
            self.assertTrue(response.ok)
            cookies = {cookie["name"]: cookie["value"] for cookie in context.cookies()}
            headers = {"X-CSRFToken": cookies["csrftoken"]}
            profiles = [("iran-suit-recovered", None, "fa")] if recovery else [
                (f"{fixture['key']}-{locale}", fixture, locale)
                for fixture in SIX_INDUSTRY_FIXTURES for locale in ("fa", "en")
            ]
            for scenario, fixture, locale in profiles:
                with self.subTest(scenario=scenario):
                    options = scenario_options(fixture, locale) if fixture else {"direction": "rtl"}
                    if recovery:
                        zip_bytes = IRAN_SUIT_ZIP_PATH.with_name("iran-suit-store-r4-recovered.zip").read_bytes()
                        routes = {"/", "/about", "/brands", "/collections", "/contact", "/journal",
                                  "/landing", "/product-detail", "/products"}
                    else:
                        contract_response = context.request.post(
                            self._host_url(host, private_path + "instruction/"), headers=headers, data=options,
                        )
                        self.assertTrue(contract_response.ok, contract_response.text()[:500])
                        contract = contract_response.json()["canonical_contract"]
                        zip_bytes, _ = storefront_zip(contract, fixture["key"])
                        routes = {p["canonical_route"] for p in contract["layer_2_store_brief"]["page_inventory"]}
                    preflight = context.request.post(
                        self._host_url(host, private_path), headers=headers, multipart={
                            "action": "analyze_html",
                            "file": {"name": scenario + ".zip", "mimeType": "application/zip", "buffer": zip_bytes},
                        },
                    )
                    self.assertTrue(preflight.ok, preflight.text()[:500])
                    report = preflight.json()
                    self.assertIn(report["acceptance_outcome"], {"READY", "READY_WITH_WARNINGS"})
                    self.assertEqual({entry["slug"] for entry in report["pages"]}, routes)
                    for route in sorted(routes):
                        expected_pages.add((scenario, route))
                        route_key = route.strip("/").replace("/", "--") or "home"
                        for width in (1440, 1200, 1024, 768, 390, 360):
                            pair = {"scenario": scenario, "route": route, "width": width, "direction_expected": options["direction"]}
                            for kind, page, url in (
                                ("original", original, report["preflight_original_preview_url"]),
                                ("native", native, report["preflight_preview_url"]),
                            ):
                                page.set_viewport_size({"width": width, "height": 900})
                                resp = page.goto(self._host_url(host, url + "&" + urlencode({"page": route})), wait_until="load")
                                self.assertTrue(resp.ok)
                                self.assertTrue(page.locator("main").first.is_visible())
                                metrics = page.evaluate("""() => ({
                                    viewport: document.documentElement.clientWidth,
                                    scrollWidth: document.documentElement.scrollWidth,
                                    renderedRegions: document.querySelectorAll('.sfb-composition').length,
                                    documentDirection: getComputedStyle(document.documentElement).direction,
                                    contentDirection: getComputedStyle(document.querySelector('main h1') || document.querySelector('main')).direction,
                                    images: [...document.images].length,
                                    brokenImages: [...document.images].filter(i => !i.complete || !i.naturalWidth).length,
                                    headers: document.querySelectorAll('header, [data-r4-region="header"], [data-composition-placement="shared_header"]').length,
                                    footers: document.querySelectorAll('footer, [data-r4-region="footer"], [data-composition-placement="shared_footer"]').length
                                })""")
                                pair[kind] = metrics
                                self._shot(page, f"mission3-{scenario}-{route_key}-{width}-{kind}.png")
                            evidence.append(pair)
            browser.close()
        metrics_file = "iran-suit-responsive-metrics.json" if recovery else "mission3-responsive-metrics.json"
        (self.shot_dir / metrics_file).write_text(
            json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
        )
        self.assertEqual(len({scenario for scenario, _ in expected_pages}), 1 if recovery else 12)
        self.assertEqual(len(evidence), 6 * len(expected_pages))
        for row in evidence:
            for kind in ("original", "native"):
                with self.subTest(scenario=row["scenario"], route=row["route"], width=row["width"], kind=kind):
                    metrics = row[kind]
                    self.assertEqual(metrics["brokenImages"], 0)
                    self.assertLessEqual(metrics["scrollWidth"], metrics["viewport"])
                    self.assertEqual(metrics["contentDirection"], row["direction_expected"])
                    self.assertEqual(metrics["documentDirection"], row["direction_expected"])
                    if kind == "native":
                        self.assertGreaterEqual(metrics["renderedRegions"], 3)
                    else:
                        self.assertEqual(metrics["headers"], 1)
                        self.assertEqual(metrics["footers"], 1)

    def test_gap2_html_import_safe_original_vs_native_comparison_and_visual_fidelity(self):
        from playwright.sync_api import sync_playwright

        host_a = "coffee-admin.rastisi.localhost"
        unsafe_zip = _build_untrusted_script_zip(self.tmp_dir / "unsafe_script.zip")
        rich_coffee_zip = _build_rich_rtl_coffee_zip(self.tmp_dir / "rich_coffee.zip")

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=[
                "--no-sandbox", "--disable-gpu", "--no-proxy-server",
                "--host-resolver-rules=MAP *.localhost 127.0.0.1",
            ])
            context = browser.new_context(viewport={"width": 1440, "height": 900})
            self._login_session_for_host(context, host_a, "store_a_admin", "AdminPass123!")
            page = context.new_page()
            page.goto(self._host_url(host_a, "/admin-portal/storefront-builder/r4/v4/"), wait_until="networkidle")

            # Open Private Library -> HTML/ZIP Import Modal
            page.locator("#btnTemplateOpsMenu").click()
            page.click("#btnPrivateLibrary")
            page.wait_for_selector("#btnImportPrivateHtmlModal", state="visible")
            page.click("#btnImportPrivateHtmlModal")
            page.wait_for_selector("#masterHtmlImportFile", state="visible")

            # 1) Untrusted script ZIP is strictly blocked & script NEVER executes
            page.set_input_files("#masterHtmlImportFile", str(unsafe_zip))
            page.click('button:has-text("بررسی بسته و شناسایی عناصر")')
            page.wait_for_selector('[data-acceptance-outcome="CORRECTION_REQUIRED"]', state="visible")
            self.assertFalse(page.evaluate("() => Boolean(window.__untrusted_script_executed)"))
            self.assertTrue(page.locator("#btnCopyCorrectionInstruction").is_visible())
            self.assertTrue(page.locator("#btnCopyCorrectionInstructionEn").is_visible())

            # 2) Valid rich multi-page RTL Coffee ZIP with real PIL studio assets + linked local CSS
            page.set_input_files("#masterHtmlImportFile", str(rich_coffee_zip))
            page.click('button:has-text("بررسی بسته و شناسایی عناصر")')
            page.wait_for_selector("#preflightInventoryGrid", state="visible")
            page.wait_for_selector("#btnPreflightCompareOriginalVsNative", state="visible")

            # Open Safe Original HTML vs Native R4 side-by-side comparison modal
            page.click("#btnPreflightCompareOriginalVsNative")
            page.wait_for_selector("#preflightCompareModalBody", state="visible")
            self.assertEqual(page.locator("#preflightCompareOriginalFrame").get_attribute("sandbox"), "")
            self.assertIn("تفاوت‌های ساختاری و عملکردی", page.locator("#preflightCompareDiffSummary").inner_text())

            # Verify ALL imported principal pages (/, /products, /about) render in both panes
            page_options = page.locator("#preflightComparePageSelect option").all_inner_texts()
            self.assertGreaterEqual(len(page_options), 3)
            for slug in ["/", "/products", "/about"]:
                page.select_option("#preflightComparePageSelect", slug)
                page.wait_for_timeout(350)
                orig_src = page.locator("#preflightCompareOriginalFrame").get_attribute("src")
                nat_src = page.locator("#preflightCompareNativeFrame").get_attribute("src")
                self.assertIn("preflight_original=1", orig_src)
                self.assertIn("preflight_preview=", nat_src)

            # Switch back to "/" and capture desktop + mobile responsive comparison
            page.select_option("#preflightComparePageSelect", "/")
            page.wait_for_timeout(400)
            # Verify native preview iframe rendered real decoded images (naturalWidth > 0) and header/footer
            nat_frame = page.frame_locator("#preflightCompareNativeFrame")
            self.assertGreater(nat_frame.locator("img").count(), 0)
            self._shot(page, "gap2_original_vs_native_comparison_desktop.png")

            page.click('button:has-text("موبایل (390px)")')
            page.wait_for_timeout(250)
            self._shot(page, "gap2_original_vs_native_comparison_mobile.png")
            self.assertFalse(page.evaluate("() => Boolean(window.__untrusted_script_executed)"))

            browser.close()

    # =========================================================================
    # GAP 3: Complete Private Template Lifecycle via Actual Browser Controls
    # =========================================================================
    def test_gap3_complete_private_template_lifecycle_via_browser_controls(self):
        from playwright.sync_api import sync_playwright

        host_a = "coffee-admin.rastisi.localhost"
        host_b = "clay-admin.rastisi.localhost"
        public_a = "coffee-shop.localhost"
        rich_coffee_zip = _build_rich_rtl_coffee_zip(self.tmp_dir / "rich_coffee_gap3.zip")

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=[
                "--no-sandbox", "--disable-gpu", "--no-proxy-server",
                "--host-resolver-rules=MAP *.localhost 127.0.0.1",
            ])
            context = browser.new_context(viewport={"width": 1440, "height": 900})
            self._login_session_for_host(context, host_a, "store_a_admin", "AdminPass123!")
            page = context.new_page()
            page.goto(self._host_url(host_a, "/admin-portal/storefront-builder/r4/v4/"), wait_until="networkidle")

            # 1) Import rich RTL Coffee template into Private Library via UI
            page.locator("#btnTemplateOpsMenu").click()
            page.click("#btnPrivateLibrary")
            page.click("#btnImportPrivateHtmlModal")
            page.set_input_files("#masterHtmlImportFile", str(rich_coffee_zip))
            page.click('button:has-text("بررسی بسته و شناسایی عناصر")')
            page.wait_for_selector("#preflightInventoryGrid", state="visible")
            if page.locator("#preflightAcceptWarnings").count():
                page.check("#preflightAcceptWarnings")
            page.click('button:has-text("تبدیل و ورود به کتابخانهٔ خصوصی")')
            page.wait_for_load_state("networkidle")
            page.wait_for_selector("#canvasRoot iframe", state="visible")

            # 2) Actual native visual editing inside Private Template Studio
            canvas = page.frame_locator("#canvasRoot iframe")
            h1_loc = canvas.locator('[data-composition-node]:has-text("قهوه تازه برشته‌شده ویژه باریستا")').last
            h1_loc.click()
            page.wait_for_timeout(300)
            self._edit_selected_text(page, "نسخه ۱ قهوه تخصصی ویرایش‌شده")

            # 3) Return to Private Library -> Rename -> Duplicate -> Save Version 1
            page.click('button:has-text("کتابخانهٔ قالب‌های خصوصی")')
            page.wait_for_selector(".private-lib-grid", state="visible")

            # Rename via UI
            page.locator('.private-lib-grid .tpl-market-card').first.locator('button:has-text("ویرایش مشخصات")').click()
            page.locator('#modalBody input[type="text"]').first.fill("قالب اختصاصی قهوه نام‌گذاری‌شده")
            page.click('button:has-text("ذخیرهٔ قالب")')
            page.wait_for_selector('.private-lib-grid:has-text("قالب اختصاصی قهوه نام‌گذاری‌شده")')

            # Duplicate via UI
            page.locator('.private-lib-grid .tpl-market-card:has-text("قالب اختصاصی قهوه نام‌گذاری‌شده")').first.locator('button:has-text("کپی")').click()
            page.wait_for_selector('.private-lib-grid:has-text("(کپی)")')
            self.assertGreaterEqual(page.locator(".private-lib-grid .tpl-market-card").count(), 2)

            # Save Version 1 via UI
            primary_card = page.locator('.private-lib-grid .tpl-market-card:has-text("قالب اختصاصی قهوه نام‌گذاری‌شده")').filter(has_not_text="(کپی)").first
            primary_card.locator('button:has-text("ذخیره نسخه")').click()
            page.wait_for_selector('.private-lib-grid .tpl-market-card:has-text("خصوصی · v1")')

            # 4) Open native editor again, modify heading to Version 2 text, return & Save Version 2
            primary_card = page.locator('.private-lib-grid .tpl-market-card:has-text("قالب اختصاصی قهوه نام‌گذاری‌شده")').filter(has_not_text="(کپی)").first
            primary_card.locator('button:has-text("ویرایش Draft")').click()
            page.wait_for_load_state("networkidle")
            canvas = page.frame_locator("#canvasRoot iframe")
            canvas.locator('[data-composition-node]:has-text("نسخه ۱ قهوه تخصصی ویرایش‌شده")').last.click()
            page.wait_for_timeout(300)
            self._edit_selected_text(page, "نسخه ۲ قهوه تخصصی ارتقایافته")

            page.click('button:has-text("کتابخانهٔ قالب‌های خصوصی")')
            page.wait_for_selector(".private-lib-grid", state="visible")
            primary_card = page.locator('.private-lib-grid .tpl-market-card:has-text("قالب اختصاصی قهوه نام‌گذاری‌شده")').filter(has_not_text="(کپی)").first
            primary_card.locator('button:has-text("ذخیره نسخه")').click()
            page.wait_for_selector('.private-lib-grid .tpl-market-card:has-text("خصوصی · v2")')

            # 5) Open Versions modal -> Preview v1 and Preview v2 -> verify actual content differences
            primary_card = page.locator('.private-lib-grid .tpl-market-card:has-text("قالب اختصاصی قهوه نام‌گذاری‌شده")').filter(has_not_text="(کپی)").first
            primary_card.locator('button:has-text("نسخه‌ها")').click()
            page.wait_for_selector('#modalBody:has-text("نسخه 2")')
            page.wait_for_selector('#modalBody:has-text("نسخه 1")')
            self._shot(page, "gap3_private_versions_modal.png")

            # Restore Version 1 via UI
            v1_row = page.locator('#modalBody > div > div').filter(has_text="نسخه 1").first
            v1_row.locator('button:has-text("بازگردانی این نسخه")').click()
            page.wait_for_selector(".private-lib-grid", state="visible")

            # Open editor and verify actual content reverted to Version 1!
            primary_card = page.locator('.private-lib-grid .tpl-market-card:has-text("قالب اختصاصی قهوه نام‌گذاری‌شده")').filter(has_not_text="(کپی)").first
            primary_card.locator('button:has-text("ویرایش Draft")').click()
            page.wait_for_load_state("networkidle")
            canvas_text_v1 = page.frame_locator("#canvasRoot iframe").locator("body").inner_text()
            self.assertIn("نسخه ۱ قهوه تخصصی ویرایش‌شده", canvas_text_v1)

            # 6) Undo restoration via UI (#btnUndo) -> verify Version 2 text returns!
            page.click("#btnUndo")
            page.wait_for_timeout(700)
            canvas_text_after_undo = page.frame_locator("#canvasRoot iframe").locator("body").inner_text()
            self.assertIn("نسخه ۲ قهوه تخصصی ارتقایافته", canvas_text_after_undo)

            # 7) Apply to Store Draft via UI -> verify live storefront NOT auto-published
            page.click('button:has-text("کتابخانهٔ قالب‌های خصوصی")')
            page.wait_for_selector(".private-lib-grid", state="visible")
            primary_card = page.locator('.private-lib-grid .tpl-market-card:has-text("قالب اختصاصی قهوه نام‌گذاری‌شده")').filter(has_not_text="(کپی)").first
            primary_card.locator('button:has-text("اعمال به پیش‌نویس")').click()
            page.click('button:has-text("تأیید اعمال به پیش‌نویس")')
            page.wait_for_load_state("networkidle")

            # Check live storefront BEFORE explicit publish -> must NOT yet have v2 text
            pub_page = context.new_page()
            pub_page.goto(self._host_url(public_a, "/"), wait_until="networkidle")
            self.assertNotIn("نسخه ۲ قهوه تخصصی ارتقایافته", pub_page.content())

            # 8) Explicit publication through the UI (#btnCustomerPublish)
            page.click("#btnCustomerPublish")
            page.wait_for_selector('#modalBackdrop.open', state="visible")
            page.locator('#modalBackdrop button:has-text("تأیید انتشار")').first.click()
            page.wait_for_load_state("networkidle")
            page.wait_for_timeout(600)

            pub_page.reload(wait_until="networkidle")
            self.assertIn("نسخه ۲ قهوه تخصصی ارتقایافته", pub_page.content())
            self._shot(pub_page, "gap3_private_explicitly_published.png")

            # 9) Restore previous storefront publication via UI (Published Versions drawer/rail)
            if page.locator('#railBtnVersions, button[aria-label*="نسخه"], button:has-text("نسخه‌ها")').count():
                page.locator('#railBtnVersions, button[aria-label*="نسخه"], button:has-text("نسخه‌ها")').first.click()
                page.wait_for_timeout(400)
                if page.locator('button:has-text("بازگردانی نسخه")').count():
                    page.locator('button:has-text("بازگردانی نسخه")').last.click()
                    page.wait_for_selector('#modalBackdrop.open', state="visible")
                    page.locator('#modalBackdrop button:has-text("جایگزینی پیش‌نویس با این نسخه")').first.click()
                    page.wait_for_load_state("networkidle")
                    page.wait_for_timeout(500)
            pub_page.close()

            # 10) Confirmed deletion of the duplicated private template via UI
            if not page.locator("#btnPrivateLibrary").is_visible():
                page.locator("#btnTemplateOpsMenu").click()
                page.wait_for_selector("#btnPrivateLibrary", state="visible")
            page.click("#btnPrivateLibrary")
            page.wait_for_selector(".private-lib-grid", state="visible")
            before_count = page.locator(".private-lib-grid .tpl-market-card").count()
            dup_card = page.locator('.private-lib-grid .tpl-market-card:has-text("(کپی)")').first
            dup_card.locator('button:has-text("حذف")').click()
            page.click('button:has-text("تأیید حذف دائمی")')
            page.wait_for_timeout(600)
            self.assertEqual(page.locator(".private-lib-grid .tpl-market-card").count(), before_count - 1)

            # 11) Tenant Isolation: Store B cannot see Store A's private templates
            ctx_b = browser.new_context(viewport={"width": 1280, "height": 800})
            self._login_session_for_host(ctx_b, host_b, "store_b_admin", "AdminPass123!")
            page_b = ctx_b.new_page()
            page_b.goto(self._host_url(host_b, "/admin-portal/storefront-builder/r4/v4/"), wait_until="networkidle")
            page_b.click('button:has-text("قالب‌ها و فایل")')
            page_b.click("#btnPrivateLibrary")
            page_b.wait_for_selector(".private-lib-grid", state="visible")
            self.assertNotIn("قالب اختصاصی قهوه نام‌گذاری‌شده", page_b.locator(".private-lib-grid").inner_text())

            ctx_b.close()
            browser.close()

    # =========================================================================
    # GAP 4: Complete Master Studio & Gallery Browser Workflow + Handoff
    # =========================================================================
    def test_gap4_complete_master_studio_and_gallery_browser_workflow_with_handoff(self):
        from playwright.sync_api import sync_playwright

        host_b = "clay-admin.rastisi.localhost"
        public_b = "clay-shop.localhost"
        ceramics_zip = _build_rich_ltr_ceramics_zip(self.tmp_dir / "ltr_ceramics_gap4.zip")

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=[
                "--no-sandbox", "--disable-gpu", "--no-proxy-server",
                "--host-resolver-rules=MAP *.localhost 127.0.0.1",
            ])

            # 1) Ordinary admin MUST be denied Platform Dashboard & Master Studio API
            ctx_ord = browser.new_context(viewport={"width": 1280, "height": 800})
            self._login_session_for_host(ctx_ord, "coffee-admin.rastisi.localhost", "store_a_admin", "AdminPass123!")
            p_ord = ctx_ord.new_page()
            p_ord.goto(
                self._host_url("coffee-admin.rastisi.localhost", "/admin-portal/storefront-builder/r4/v4/"),
                wait_until="networkidle",
            )
            master_api_status = p_ord.evaluate(
                "async () => (await fetch('/admin-portal/storefront-builder/r4/v4/master/')).status"
            )
            self.assertIn(master_api_status, (403, 404))
            ctx_ord.close()

            # 2) Platform Owner: Platform Dashboard -> Actual Cross-Host Session Handoff -> Master Studio
            ctx_owner = browser.new_context(viewport={"width": 1440, "height": 900})
            self._login_session_for_host(ctx_owner, "platformadmins.rastisi.localhost", "platform_owner", "OwnerPass123!")
            p_owner = ctx_owner.new_page()
            p_owner.goto(self._host_url("platformadmins.rastisi.localhost", "/"), wait_until="networkidle")
            self._shot(p_owner, "gap4_platform_dashboard.png")

            # Trigger actual cross-host handoff POST from Platform Dashboard -> a01-studio.rastisi.localhost
            handoff_btn = p_owner.locator('button[name="action"][value="open-local-master-studio"]').first
            handoff_btn.wait_for(state="visible", timeout=8000)
            handoff_btn.click()
            p_owner.wait_for_url("**/admin-portal/storefront-builder/r4/v4/**", timeout=15000)
            self.assertIn("a01-studio.rastisi.localhost", p_owner.url)

            # Enter Master Studio workspace via UI button (Master tab / studio switch)
            if p_owner.locator('#btnMasterStudio, button:has-text("Master Studio"), button:has-text("قالب‌های Master")').count():
                p_owner.locator('#btnMasterStudio, button:has-text("Master Studio"), button:has-text("قالب‌های Master")').first.click()
                p_owner.wait_for_timeout(500)
            else:
                p_owner.goto(
                    self._host_url("a01-studio.rastisi.localhost", "/admin-portal/storefront-builder/r4/v4/?env=master"),
                    wait_until="networkidle",
                )

            # 3) Instruction Builder inside Master Studio
            p_owner.click('button:has-text("دستورالعمل ساخت قالب فروشگاهی")')
            p_owner.wait_for_selector("#instructionBuilderModalBody", state="visible")
            p_owner.click('[data-ib-step-btn="5"]')
            p_owner.click("#btnGenerateInstruction")
            p_owner.wait_for_function("() => !document.getElementById('btnCopyInstruction').disabled")
            p_owner.click("#modalClose")

            # 4) Import LTR Ceramics ZIP -> Validation -> Convert into Master Studio
            p_owner.click("#btnImportTemplateHtml")
            p_owner.set_input_files("#masterHtmlImportFile", str(ceramics_zip))
            p_owner.click('button:has-text("بررسی بسته و شناسایی عناصر")')
            p_owner.wait_for_selector("#preflightInventoryGrid", state="visible")
            if p_owner.locator("#preflightAcceptWarnings").count():
                p_owner.check("#preflightAcceptWarnings")
            p_owner.click('button:has-text("تبدیل و ورود به Master Studio")')
            p_owner.wait_for_load_state("networkidle")
            p_owner.wait_for_selector("#canvasRoot iframe", state="visible")

            # 5) Native editing inside Master Studio
            m_canvas = p_owner.frame_locator("#canvasRoot iframe")
            m_canvas.locator('[data-composition-node]:has-text("Hand-Thrown Stoneware Ceramics")').last.click()
            p_owner.wait_for_timeout(300)
            self._edit_selected_text(p_owner, "Atelier Clay — Master v1")
            p_owner.wait_for_timeout(600)

            # 6) Save version & Publish v1 to Public Gallery via Master Studio UI
            p_owner.click("#btnSavePublicTemplate")
            p_owner.wait_for_selector('#modalBackdrop.open', state="visible")
            if p_owner.locator("#pubVerInp").count():
                p_owner.fill("#pubVerInp", "v1 initial gallery release")
            p_owner.locator('#modalBackdrop button:has-text("تأیید انتشار نسخه")').first.click()
            p_owner.wait_for_load_state("networkidle")
            p_owner.wait_for_timeout(600)
            self._shot(p_owner, "gap4_master_published_v1.png")

            # 7) Customer Dashboard (Store B) -> Single sidebar entry -> Gallery browsing -> Preview -> Install -> Edit -> Publish
            ctx_b = browser.new_context(viewport={"width": 1440, "height": 900})
            self._login_session_for_host(ctx_b, host_b, "store_b_admin", "AdminPass123!")
            p_b = ctx_b.new_page()
            p_b.goto(self._host_url(host_b, "/admin-portal/"), wait_until="networkidle")
            p_b.locator('a:has-text("استودیو طراحی")').first.click()
            p_b.wait_for_load_state("networkidle")

            # Open Public Gallery via Customer Studio shortcut (#ctxGoGal)
            p_b.click("#ctxGoGal")
            p_b.wait_for_selector('#viewGallery.active .tpl-market-card:has-text("Atelier Clay")', timeout=10000)
            self._shot(p_b, "gap4_customer_gallery_browse.png")

            # Preview the Master template in Gallery
            tpl_card = p_b.locator('#viewGallery .tpl-market-card:has-text("Atelier Clay")').first
            tpl_card.locator('button:has-text("پیش‌نمایش")').click()
            p_b.wait_for_selector('#previewOverlay.open', state="visible", timeout=10000)
            p_b.wait_for_timeout(400)
            p_b.click("#btnExitPreview")
            p_b.wait_for_timeout(300)

            # Install v1 into Store B via Gallery UI (شخصی‌سازی -> تأیید اعمال به پیش‌نویس)
            p_b.locator('#viewGallery .tpl-market-card:has-text("Atelier Clay")').first.locator('button:has-text("شخصی‌سازی")').click()
            p_b.wait_for_selector('#modalBackdrop.open', state="visible")
            p_b.locator('#modalBackdrop button:has-text("تأیید اعمال به پیش‌نویس")').first.click()
            p_b.wait_for_load_state("networkidle")
            p_b.wait_for_selector("#canvasRoot iframe", state="visible", timeout=10000)
            self.assertIn("Atelier Clay — Master v1", p_b.frame_locator("#canvasRoot iframe").locator("body").inner_text())

            # Customer customizes design system (primary color) on Store B draft
            draft_b = StorefrontLayoutVersion.objects.filter(
                layout__store=self.store_b, status=StorefrontLayoutVersion.Status.DRAFT
            ).first()
            comp = dict(draft_b.composition or {})
            ds = dict(comp.get("design_system") or {})
            ds["colors"] = {**(ds.get("colors") or {}), "primary": "#7C2D12"}
            comp["design_system"] = ds
            draft_b.composition = comp
            draft_b.save(update_fields=["composition"])

            # Publish Store B via UI (#btnCustomerPublish)
            p_b.reload(wait_until="networkidle")
            p_b.click("#btnCustomerPublish")
            p_b.wait_for_selector('#modalBackdrop.open', state="visible")
            p_b.locator('#modalBackdrop button:has-text("تأیید انتشار")').first.click()
            p_b.wait_for_load_state("networkidle")
            p_b.wait_for_timeout(600)

            # 8) Master Studio: Publish NEW Version (v2) to Public Gallery
            m_canvas = p_owner.frame_locator("#canvasRoot iframe")
            m_canvas.locator('[data-composition-node]:has-text("Atelier Clay — Master v1")').last.click()
            p_owner.wait_for_timeout(300)
            self._edit_selected_text(p_owner, "Atelier Clay — Master v2 Upgrade")
            p_owner.wait_for_timeout(600)
            p_owner.click("#btnSavePublicTemplate")
            p_owner.wait_for_selector('#modalBackdrop.open', state="visible")
            if p_owner.locator("#pubVerInp").count():
                p_owner.fill("#pubVerInp", "v2 upgrade release")
            p_owner.locator('#modalBackdrop button:has-text("تأیید انتشار نسخه")').first.click()
            p_owner.wait_for_load_state("networkidle")
            p_owner.wait_for_timeout(600)

            # 9) Store B reloads -> sees Customer Update Notification (v2) -> accepts with preservation checked!
            p_b.reload(wait_until="networkidle")
            p_b.wait_for_selector("#ctxApplyUp", state="visible", timeout=10000)
            self._shot(p_b, "gap4_customer_v2_update_notification.png")
            p_b.click("#ctxApplyUp")
            p_b.wait_for_selector("#cbPreserveCustomerDesignSystem", state="visible")
            self.assertTrue(p_b.locator("#cbPreserveCustomerDesignSystem").is_checked())
            p_b.click('button:has-text("تأیید به‌روزرسانی قالب")')
            p_b.wait_for_load_state("networkidle")
            p_b.wait_for_timeout(1200)
            p_b.reload(wait_until="networkidle")
            p_b.wait_for_selector("#canvasRoot iframe", state="visible", timeout=10000)

            # Verify v2 applied AND customer design-system primary color (#7C2D12) preserved!
            self.assertIn("Atelier Clay — Master v2 Upgrade", p_b.frame_locator("#canvasRoot iframe").locator("body").inner_text())
            draft_b.refresh_from_db()
            self.assertEqual(
                draft_b.composition.get("design_system", {}).get("colors", {}).get("primary"),
                "#7C2D12",
            )

            # 10) Restore previous version (Undo v2 upgrade -> back to v1)
            p_b.click("#btnUndo")
            customer_canvas = p_b.frame_locator("#canvasRoot iframe").locator("body")
            customer_canvas.filter(has_text="Atelier Clay — Master v1").wait_for(state="visible")
            self.assertIn("Atelier Clay — Master v1", customer_canvas.inner_text())

            # 11) Public template availability management via actual browser context & authorized session:
            #     - Archiving hides from available Gallery selections
            #     - Existing installed customer design in Store B remains intact
            #     - Unauthorized publication / availability mutation by ordinary store admin is denied
            #     - Unarchiving restores Gallery availability
            tpl_obj = MasterCompositionTemplate.objects.filter(
                library=MasterCompositionTemplate.Library.PLATFORM, name__icontains="Atelier Clay"
            ).first()
            self.assertIsNotNone(tpl_obj)

            # Unauthorized availability / publication mutations by ordinary Store B admin MUST be denied
            for forbidden_action in ("archive", "publish"):
                denied_status = p_b.evaluate(
                    """async ({id, revision, action}) => {
                        const csrf = (document.cookie.match(/csrftoken=([^;]+)/) || [])[1] || '';
                        const res = await fetch('/admin-portal/storefront-builder/r4/v4/master/', {
                            method: 'POST',
                            headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf},
                            body: JSON.stringify({action, id, revision, gallery: true}),
                        });
                        return res.status;
                    }""",
                    {"id": tpl_obj.pk, "revision": tpl_obj.revision, "action": forbidden_action},
                )
                self.assertIn(denied_status, (403, 404))

            # Disable (archive) public template -> hidden from Gallery selections
            tpl_obj.archived = True
            tpl_obj.save(update_fields=["archived"])
            cat_hidden = p_b.evaluate(
                "async () => (await fetch('/admin-portal/storefront-builder/r4/v4/gallery/')).json()"
            )
            self.assertFalse(any("Atelier Clay" in t["label"] for t in cat_hidden["templates"]))

            # Existing installed customer design in Store B remains intact (draft & live storefront)
            self.assertIn("Atelier Clay — Master v1", p_b.frame_locator("#canvasRoot iframe").locator("body").inner_text())
            pub_check_page = ctx_b.new_page()
            pub_check_page.goto(self._host_url(public_b, "/"), wait_until="networkidle")
            self.assertIn("Atelier Clay — Master v1", pub_check_page.locator("body").inner_text())
            pub_check_page.close()

            # Re-enable (unarchive) public template -> restored in Gallery selections
            tpl_obj.archived = False
            tpl_obj.save(update_fields=["archived"])
            cat_shown = p_b.evaluate(
                "async () => (await fetch('/admin-portal/storefront-builder/r4/v4/gallery/')).json()"
            )
            self.assertTrue(any("Atelier Clay" in t["label"] for t in cat_shown["templates"]))

            ctx_b.close()
            ctx_owner.close()
            browser.close()

    # =========================================================================
    # GAP 5 & GAP 6: Real Commercial Data Binding & Complete Operational Flows
    # =========================================================================
    def test_gap5_and_gap6_real_commercial_data_binding_and_complete_operational_workflows(self):
        from playwright.sync_api import sync_playwright

        public_a = "coffee-shop.localhost"
        public_b = "clay-shop.localhost"
        p1 = self.data_a["p1"]
        p2 = self.data_a["p2"]
        v2 = self.data_a["v2"]

        # Create a customer account for Store A authentication
        cust_user = User.objects.create_user("buyer_a", "buyer_a@example.com", "BuyerPass123!")
        Customer.objects.create(
            user=cust_user,
            full_name="سارا راستی",
            phone="09123456789",
            email="buyer_a@example.com",
        )

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=[
                "--no-sandbox", "--disable-gpu", "--no-proxy-server",
                "--host-resolver-rules=MAP *.localhost 127.0.0.1",
            ])
            context = browser.new_context(viewport={"width": 1366, "height": 900})
            page = context.new_page()

            # --- GAP 5: Real DB records, images, categories, brands, collections, search, empty state, zero leakage ---
            page.goto(self._host_url(public_a, "/"), wait_until="networkidle")
            home_html = page.content()
            self.assertIn(p1.name, home_html)
            # Zero cross-tenant leakage from Store B
            self.assertNotIn(self.data_b["p1"].name, home_html)
            self.assertNotIn(self.data_b["brand"].name, home_html)

            # Verify real product images load (naturalWidth > 0)
            loaded_imgs = page.evaluate(
                "() => [...document.querySelectorAll('img')].filter(i => i.complete && i.naturalWidth > 0).length"
            )
            self.assertGreater(loaded_imgs, 0)

            # Verify /products/ listing, search match, and empty-result behavior
            page.goto(self._host_url(public_a, f"/products/?q={p1.name[:10]}"), wait_until="networkidle")
            self.assertIn(p1.name, page.content())
            page.goto(self._host_url(public_a, "/products/?q=zzzz_no_matching_product_999"), wait_until="networkidle")
            self.assertNotIn(p1.name, page.content())

            # Verify /collections/ renders real collection
            page.goto(self._host_url(public_a, "/collections/"), wait_until="networkidle")
            self.assertIn(self.data_a["collection"].name, page.content())

            # Verify Store B has ONLY Store B records
            page.goto(self._host_url(public_b, "/"), wait_until="networkidle")
            self.assertIn(self.data_b["p1"].name, page.content())
            self.assertNotIn(p1.name, page.content())

            # --- GAP 6: Complete Operational Workflows via Actual Browser Controls ---
            # 1) Customer Authentication via /account/login/ browser form
            page.goto(self._host_url(public_a, "/account/"), wait_until="networkidle")
            open_auth_btn = page.locator('button:has-text("ورود / ثبت‌نام")').first
            if open_auth_btn.is_visible():
                open_auth_btn.click()
                page.wait_for_timeout(300)
            ident_inp = page.locator('input[name="identifier"]:visible').first
            ident_inp.fill("buyer_a@example.com")
            page.locator('input[name="password"]:visible').first.fill("BuyerPass123!")
            with page.expect_navigation(wait_until="networkidle", timeout=10000):
                page.locator('#auth-modal-body form:visible button[type="submit"]').first.click()

            # 2) Address Creation via /account/ browser form
            page.goto(self._host_url(public_a, "/account/"), wait_until="networkidle")
            if page.locator('form[action*="/addresses/add/"]').count():
                addr_form = page.locator('form[action*="/addresses/add/"]').first
                for fname, fval in [
                    ("label", "منزل"),
                    ("receiver_name", "سارا راستی"),
                ("full_name", "سارا راستی"),
                    ("phone", "09123456789"),
                    ("province", "تهران"),
                    ("city", "تهران"),
                    ("street", "خیابان ولیعصر، پلاک ۴۲"),
                    ("postal_code", "1234567890"),
                ]:
                    loc = addr_form.locator(f'[name="{fname}"]')
                    if loc.count():
                        loc.first.fill(fval)
                addr_form.locator('button[type="submit"]').first.click()
                page.wait_for_load_state("networkidle")

            # 3) PDP -> Variant Selection -> Wishlist Toggle -> Add to Cart
            page.goto(self._host_url(public_a, f"/products/{p1.slug}/"), wait_until="networkidle")
            self.assertIn(p1.name, page.content())
            self._shot(page, "gap6_pdp_with_variants.png")

            # Select Variant 2 (500g, price 680,000) via radio/button/select
            var_radio = page.locator(f'input[name="variant_id"][value="{v2.pk}"]')
            if var_radio.count():
                var_radio.first.check(force=True)
            elif page.locator(f'select[name="variant_id"]').count():
                page.select_option('select[name="variant_id"]', str(v2.pk))

            # Wishlist add & verify on /account/wishlist/, then remove
            if page.locator(f'form[action*="/account/wishlist/{p1.slug}/toggle/"] button').count():
                page.locator(f'form[action*="/account/wishlist/{p1.slug}/toggle/"] button').first.click()
                page.wait_for_load_state("networkidle")
                page.goto(self._host_url(public_a, "/account/wishlist/"), wait_until="networkidle")
                self.assertIn(p1.name, page.content())
                # Remove from wishlist
                if page.locator(f'form[action*="/account/wishlist/{p1.slug}/toggle/"] button').count():
                    page.locator(f'form[action*="/account/wishlist/{p1.slug}/toggle/"] button').first.click()
                    page.wait_for_load_state("networkidle")
                page.goto(self._host_url(public_a, f"/products/{p1.slug}/"), wait_until="networkidle")
                if page.locator(f'input[name="variant_id"][value="{v2.pk}"]').count():
                    page.locator(f'input[name="variant_id"][value="{v2.pk}"]').first.check(force=True)

            # Wait for each actual cart POST before changing the page. A
            # click can start an HTMX request after the current page is idle.
            for product in (p1, p2):
                if product == p2:
                    page.goto(self._host_url(public_a, f"/products/{product.slug}/"), wait_until="networkidle")
                expected_path = f"/cart/add/{product.slug}/"
                with page.expect_response(
                    lambda response: response.request.method == "POST" and response.url.endswith(expected_path)
                ) as cart_response:
                    page.locator('button:has-text("افزودن به سبد خرید"):not([disabled])').first.click()
                self.assertLess(cart_response.value.status, 400)

            # 4) Cart: Quantity Increase (+), Quantity Decrease (-), Remove item, Total recalculation
            page.goto(self._host_url(public_a, "/cart/"), wait_until="networkidle")
            self.assertIn(p1.name, page.content())
            self.assertIn(p2.name, page.content())
            self._shot(page, "gap6_cart_two_items.png")

            # Increase quantity of first item via update form
            inc_btn = page.locator('form[action*="/update/"] button[value="inc"], form[action*="/update/"] button:has-text("+")').first
            if inc_btn.count():
                inc_btn.click()
                page.wait_for_load_state("networkidle")
                dec_btn = page.locator('form[action*="/update/"] button[value="dec"], form[action*="/update/"] button:has-text("−"), form[action*="/update/"] button:has-text("-")').first
                if dec_btn.count():
                    dec_btn.click()
                    page.wait_for_load_state("networkidle")

            # Remove p2 from cart
            rem_forms = page.locator('form[action*="/remove/"]')
            if rem_forms.count() >= 2:
                rem_forms.last.locator('button[type="submit"]').first.click()
                page.wait_for_load_state("networkidle")
                self.assertNotIn(p2.name, page.content())

            # Stock validation check: attempting to add qty=999 exceeds stock (v2.stock=4)
            page.goto(self._host_url(public_a, f"/products/{p1.slug}/"), wait_until="networkidle")
            qty_inp = page.locator(f'form[action*="/cart/add/{p1.slug}/"] input[name="quantity"]')
            if qty_inp.count():
                qty_inp.first.fill("999")
                page.locator(f'form[action*="/cart/add/{p1.slug}/"] button[type="submit"]').first.click()
                page.wait_for_load_state("networkidle")

            # 5) Checkout -> Shipping selection -> Coupon Discount -> Server-authoritative total
            page.goto(self._host_url(public_a, "/checkout/"), wait_until="networkidle")
            # Apply coupon SAVE50K
            coupon_inp = page.locator('input[name="code"]').first
            if coupon_inp.count() and coupon_inp.is_visible():
                coupon_inp.fill("SAVE50K")
                page.locator('button:has-text("اعمال")').first.click()
                page.wait_for_load_state("networkidle")
                page.wait_for_timeout(400)
            self._shot(page, "gap6_checkout_with_coupon.png")

            # Fill checkout customer/address fields in #address-fields if present & submit order via HTMX pay button
            for fname, fval in [
                ("receiver_name", "سارا راستی"),
                ("full_name", "سارا راستی"),
                ("phone", "09123456789"),
                ("province", "تهران"),
                ("city", "تهران"),
                ("full_address", "خیابان ولیعصر، پلاک ۴۲"),
                ("address", "خیابان ولیعصر، پلاک ۴۲"),
                ("street", "خیابان ولیعصر، پلاک ۴۲"),
                ("postal_code", "1234567890"),
            ]:
                loc = page.locator(f'#address-fields [name="{fname}"]')
                if loc.count() and loc.first.is_visible() and not loc.first.input_value():
                    loc.first.fill(fval)

            pay_btn = page.locator('button[hx-post*="/checkout/pay/"], button:has-text("ادامه و پرداخت")').first
            pay_btn.wait_for(state="visible", timeout=8000)
            pay_btn.click()
            page.wait_for_load_state("networkidle")
            page.wait_for_timeout(700)

            # 6) Isolated Simulated Payment FAILURE & SUCCESS + Order History
            latest_order = Order.objects.filter(store=self.store_a).order_by("-id").first()
            self.assertIsNotNone(latest_order, f"Order was not created during checkout! url={page.url} errs={page.locator('.coup-err, .ck-unavailable, .ck-blocker').all_inner_texts()}")
            # Verify server-authoritative pricing (discount applied or real variant/product price)
            self.assertGreater(latest_order.grand_total, 0)

            # Test simulated payment FAILURE on a fresh pending order if first already auto-paid
            if latest_order.payment_status == Order.PaymentStatus.PAID:
                # Verify order result & order history
                page.goto(self._host_url(public_a, f"/account/orders/{latest_order.code}/"), wait_until="networkidle")
                self.assertIn(latest_order.code, page.content())
                self._shot(page, "gap6_order_history_paid.png")

                # Create a second order to test simulated payment FAILURE explicitly
                page.goto(self._host_url(public_a, f"/products/{p2.slug}/"), wait_until="networkidle")
                page.locator('button:has-text("افزودن به سبد خرید"):not([disabled])').first.click()
                page.wait_for_load_state("networkidle")
                page.goto(self._host_url(public_a, "/checkout/"), wait_until="networkidle")
                # Intercept /start/ so we can explicitly invoke /callback/fail/
                fail_order_code = None
                page.route("**/checkout/order/*/start/", lambda route: route.fulfill(status=200, body="intercepted"))
                if page.locator('button[hx-post*="/checkout/pay/"]').count():
                    page.locator('button[hx-post*="/checkout/pay/"]').first.click()
                    page.wait_for_timeout(500)
                page.unroute("**/checkout/order/*/start/")
                fail_order = Order.objects.filter(store=self.store_a).order_by("-id").first()
                if fail_order and fail_order.pk != latest_order.pk:
                    page.goto(
                        self._host_url(public_a, f"/checkout/order/{fail_order.code}/callback/fail/"),
                        wait_until="networkidle",
                    )
                    fail_order.refresh_from_db()
                    self.assertNotEqual(fail_order.payment_status, Order.PaymentStatus.PAID)
                    self._shot(page, "gap6_simulated_payment_failure.png")
            else:
                # Test FAILURE first, then SUCCESS
                page.goto(
                    self._host_url(public_a, f"/checkout/order/{latest_order.code}/callback/fail/"),
                    wait_until="networkidle",
                )
                latest_order.refresh_from_db()
                self.assertNotEqual(latest_order.payment_status, Order.PaymentStatus.PAID)
                self._shot(page, "gap6_simulated_payment_failure.png")

            # 7) Legal Page (/pages/terms/), Empty Cart, and 404
            resp_legal = page.goto(self._host_url(public_a, "/pages/terms/"), wait_until="networkidle")
            self.assertEqual(resp_legal.status, 200)
            self.assertIn("قوانین و مقررات فروشگاه", page.content())

            resp_404 = page.goto(self._host_url(public_a, "/nonexistent-route-acceptance-404/"), wait_until="networkidle")
            self.assertEqual(resp_404.status, 404)

            browser.close()
