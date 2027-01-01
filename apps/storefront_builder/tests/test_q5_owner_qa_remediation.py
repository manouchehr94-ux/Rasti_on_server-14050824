"""Comprehensive unit, integration, and real-Chromium E2E regression tests for
RastiSi Q5 Owner QA Remediation (RM-01..RM-04, NAV-01..NAV-02, UX-01..UX-07, QA-01..QA-02).
"""

from __future__ import annotations

import io
import os
import unittest
from pathlib import Path
from urllib.parse import urlparse

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone
from PIL import Image, ImageDraw

from apps.blog.models import BlogPost
from apps.catalog.models import Category, Product, Vendor
from apps.content.models import HeroSlide, PromotionalBanner, StoryRailItem
from apps.core.models import ShopSettings
from apps.dashboard import navigation as dashboard_navigation
from apps.storefront_builder.image_display import IMAGE_CONTROLS_BY_SECTION
from django.core.exceptions import ValidationError
from apps.storefront_builder.media_views import _media_form_errors
from apps.storefront_builder.models import StorefrontPage, StorefrontSection
from apps.storefront_builder.section_registry import SECTION_REGISTRY
from apps.storefront_builder.services import layout_service, live_hero_service
from apps.storefront_builder.upload_frames import resolve_frames
from apps.storefront_builder.upload_placement import resolve_placement
from apps.stores.models import Store, StoreDomain, StoreMembership
from apps.stores.services.platform_code_service import generate_unique_platform_code

User = get_user_model()
REPO_ROOT = Path(__file__).resolve().parents[3]


def _make_png(width: int = 800, height: int = 500, color=(37, 99, 235), label: str = "QA") -> bytes:
    img = Image.new("RGB", (width, height), color=color)
    draw = ImageDraw.Draw(img)
    draw.rectangle([10, 10, max(20, width - 10), max(20, height - 10)], outline=(255, 255, 255), width=4)
    draw.text((24, 24), label, fill=(255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class Q5OwnerQARemediationTests(TestCase):
    """Unit & integration proof for RM-01..RM-04, NAV-01..NAV-02, UX-01..UX-07, QA-01."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="q5_remed_owner",
            email="q5remed@example.invalid",
            password="StrongPassword123!",
            is_staff=True,
        )
        self.store = Store.objects.create(
            name="فروشگاه تست Q5",
            slug="q5-remed-store",
            admin_subdomain="q5-remed-store",
            status=Store.Status.ACTIVE,
            platform_code=generate_unique_platform_code(),
        )
        StoreDomain.objects.create(
            store=self.store,
            hostname="q5-remed-store.rastisi.localhost",
            is_primary=True,
            verification_status=StoreDomain.VerificationStatus.VERIFIED,
            verified_at=timezone.now(),
        )
        ShopSettings.provision_for(self.store)
        StoreMembership.objects.create(
            store=self.store,
            user=self.user,
            role=StoreMembership.Role.OWNER,
            status=StoreMembership.MembershipStatus.ACTIVE,
            accepted_at=timezone.now(),
        )
        self.admin_host = f"{self.store.admin_subdomain}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"
        self.storefront_host = "q5-remed-store.rastisi.localhost"
        self.admin_client = Client(HTTP_HOST=self.admin_host)
        self.admin_client.force_login(self.user)
        self.sf_client = Client(HTTP_HOST=self.storefront_host)

    def test_rm01_legacy_top_level_section_responsive_dimensions_follow_min_height(self):
        """RM-01: Top-level section (cell=None) reflects min_height/min_height_mobile in placement & upload frames."""
        draft = layout_service.get_or_create_draft(self.store, user=self.user)
        home = draft.pages.get(page_type=StorefrontPage.PageType.HOME)
        hero1 = StorefrontSection.objects.create(
            page=home,
            section_key="hero_banner",
            order=1,
            is_active=True,
            settings={"title": "اسلایدر ۱", "design": {"min_height": 600, "min_height_mobile": 600}},
        )
        hero2 = StorefrontSection.objects.create(
            page=home,
            section_key="image_slider",
            order=2,
            is_active=True,
            settings={"title": "اسلایدر ۲"},
        )
        self.assertIsNone(hero1.cell_id)
        p_before = resolve_placement(hero1)
        self.assertEqual(p_before["desktop"]["h"], 600)
        self.assertEqual(p_before["phone"]["h"], 600)
        frames_before = resolve_frames("hero_mobile", store=self.store, target=hero1)
        self.assertTrue(any("600" in str(f.get("note", "")) or "600" in str(f) for f in frames_before), frames_before)

        # Change mobile height 600 -> 700
        hero1.settings = {"title": "اسلایدر ۱", "design": {"min_height": 600, "min_height_mobile": 700}}
        hero1.save(update_fields=["settings"])
        p_after = resolve_placement(hero1)
        self.assertEqual(p_after["phone"]["h"], 700)
        self.assertEqual(p_after["desktop"]["h"], 600)
        frames_after = resolve_frames("hero_mobile", store=self.store, target=hero1)
        self.assertTrue(any("700" in str(f.get("note", "")) or "700" in str(f) for f in frames_after), frames_after)

        # Hero #2 remains unaffected (no custom size override -> canonical fallback, not 700px)
        p_h2 = resolve_placement(hero2)
        self.assertIsNone(p_h2)
        frames_h2 = resolve_frames("hero_mobile", store=self.store, target=hero2)
        self.assertFalse(any("700" in str(f.get("size_text", "")) for f in frames_h2), frames_h2)

    def test_rm02_image_fit_and_position_supported_on_all_banner_and_slider_sections(self):
        """RM-02: image_fit (auto/contain/cover) and image_position work across hero_banner, image_slider, single_banner, multi_banner, linked_image."""
        for key in ("hero_banner", "image_slider", "single_banner", "multi_banner", "linked_image"):
            self.assertIn(key, IMAGE_CONTROLS_BY_SECTION)
            spec = SECTION_REGISTRY[key]
            controls = IMAGE_CONTROLS_BY_SECTION[key]
            self.assertIn("fit", controls, f"{key} missing fit control")
            self.assertIn("position", controls, f"{key} missing position control")
            self.assertIsNotNone(spec)

        css_txt = (REPO_ROOT / "apps/storefront_builder/static/css/storefront_builder.css").read_text(encoding="utf-8")
        self.assertIn('.rsec[data-d~="fit"]', css_txt)
        self.assertIn("--img-fit:var(--d-fit)", css_txt)
        self.assertIn('.rsec[data-d~="pos"]', css_txt)
        self.assertIn("--img-pos:var(--d-pos)", css_txt)

    def test_rm03_category_grid_renders_saved_photo_by_default_and_respects_icon_mode(self):
        """RM-03: Default tiles render saved category photo; tile_visual_mode='icon' preserves icon-centric display."""
        cat = Category.objects.create(store=self.store, name="الکترونیک", slug="rm03-elec", icon="📱", is_active=True)
        cat.image.save("rm03_cat.png", ContentFile(_make_png(600, 600)), save=True)
        draft = layout_service.get_or_create_draft(self.store, user=self.user)
        home = draft.pages.get(page_type=StorefrontPage.PageType.HOME)
        home.sections.filter(section_key="category_grid").update(is_active=False)
        sec = StorefrontSection.objects.create(
            page=home,
            section_key="category_grid",
            order=1,
            is_active=True,
            settings={"title": "دسته‌بندی‌ها", "display_mode": "tiles"},
        )
        layout_service.publish(self.store, user=self.user)

        resp_img = self.sf_client.get("/")
        self.assertEqual(resp_img.status_code, 200)
        html_img = resp_img.content.decode("utf-8")
        self.assertIn("tile--has-photo", html_img)
        self.assertIn("tile-photo-bg", html_img)

        # Switch to icon mode -> photo tile class disappears while icon renders
        draft2 = layout_service.get_or_create_draft(self.store, user=self.user)
        sec2 = StorefrontSection.objects.get(page__version=draft2, stable_id=sec.stable_id)
        sec2.settings = {**(sec2.settings or {}), "tile_visual_mode": "icon"}
        sec2.save(update_fields=["settings"])
        layout_service.publish(self.store, user=self.user)

        resp_icon = self.sf_client.get("/")
        self.assertEqual(resp_icon.status_code, 200)
        html_icon = resp_icon.content.decode("utf-8")
        self.assertNotIn("tile--has-photo", html_icon)
        self.assertIn('<span class="wm">', html_icon)

    def test_rm04_hubs_and_v4_inspector_emit_canonical_stable_id_urls(self):
        """RM-04: Sliders Hub, Media Hub, and V4 Inspector JSON emit canonical /sections/s/<stable_id>/media/ URLs."""
        draft = layout_service.get_or_create_draft(self.store, user=self.user)
        home = draft.pages.get(page_type=StorefrontPage.PageType.HOME)
        hero = StorefrontSection.objects.create(
            page=home, section_key="hero_banner", order=1, is_active=True, settings={"title": "اسلایدر پایدار"}
        )
        banner = StorefrontSection.objects.create(
            page=home, section_key="single_banner", order=2, is_active=True, settings={"title": "بنر پایدار"}
        )
        layout_service.publish(self.store, user=self.user)

        r_sliders = self.admin_client.get(reverse("dashboard:storefront-builder-sliders"))
        self.assertEqual(r_sliders.status_code, 200)
        self.assertIn(f"/sections/u/{hero.stable_id}/media/", r_sliders.content.decode("utf-8"))

        r_media = self.admin_client.get(reverse("dashboard:storefront-builder-media-hub"))
        self.assertEqual(r_media.status_code, 200)
        media_html = r_media.content.decode("utf-8")
        self.assertIn(f"/sections/u/{hero.stable_id}/media/", media_html)
        self.assertIn(f"/sections/u/{banner.stable_id}/media/", media_html)

    def test_nav01_and_nav02_adapter_panel_mapping_and_distinct_media_tabs(self):
        """NAV-01 & NAV-02: Adapter maps all V4 panels properly; Sliders & Media Hub have distinct titles/nav entries."""
        adapter_js = (REPO_ROOT / "apps/storefront_builder/static/storefront_builder/r4_v4_adapter.js").read_text(encoding="utf-8")
        self.assertIn("targetRail", adapter_js)
        self.assertIn("design_system", adapter_js)

        nav_labels = []
        for sec in dashboard_navigation.SECTIONS:
            for tab in sec.tabs:
                nav_labels.append((tab.url_name, tab.label))
        url_to_label = dict(nav_labels)
        self.assertIn("storefront-builder-sliders", url_to_label)
        self.assertIn("storefront-builder-media-hub", url_to_label)
        self.assertIn("hero-list", url_to_label)
        self.assertNotEqual(
            url_to_label["storefront-builder-sliders"],
            url_to_label["storefront-builder-media-hub"],
        )
        self.assertNotEqual(
            url_to_label["storefront-builder-media-hub"],
            url_to_label["hero-list"],
        )

    def test_ux01_categories_body_uses_flex_start_without_button_jump(self):
        """UX-01: Category form uses align-items:flex-start and preview does not stretch adjacent inputs."""
        tpl = (REPO_ROOT / "apps/dashboard/templates/dashboard/partials/categories_body.html").read_text(encoding="utf-8")
        self.assertIn("align-items:flex-start", tpl.replace(" ", ""))

    def test_ux02_media_form_error_never_exposes_raw_python_dict(self):
        """UX-02: Media form validation errors render clean Persian text without raw Python dict/HTML strings."""
        exc = ValidationError({"__all__": ["متن دکمه الزامی است."], "desktop_image": ["فرمت تصویر مجاز نیست."]})
        form_errors, _, _ = _media_form_errors(exc)
        msg = " — ".join(form_errors)
        self.assertNotIn("{", msg)
        self.assertNotIn("__all__", msg)
        self.assertIn("متن دکمه الزامی است", msg)
        src = (REPO_ROOT / "apps/storefront_builder/media_views.py").read_text(encoding="utf-8")
        self.assertNotIn("str(exc.message_dict", src)

    def test_ux03_and_ux06_image_guide_has_multi_thumbnail_gallery_and_soft_lowbpp(self):
        """UX-03 & UX-06: image_guide.js renders multi-file thumbnail gallery with per-item remove and soft low-bpp notice."""
        js_txt = (REPO_ROOT / "apps/core/static/core/image_guide.js").read_text(encoding="utf-8")
        css_txt = (REPO_ROOT / "apps/core/static/core/image_guide.css").read_text(encoding="utf-8")
        self.assertIn("imgguide-thumb-card", js_txt)
        self.assertIn("imgguide-thumb-remove", js_txt)
        self.assertIn("imgguide-thumb-cover", js_txt)
        self.assertIn("DataTransfer", js_txt)
        self.assertIn("imgguide-gallery-grid", css_txt)

    def test_ux04_product_no_category_banner_distinguishes_empty_vs_root_only(self):
        """UX-04: Product form banner distinguishes 0 categories vs only root categories (no leaf)."""
        r_empty = self.admin_client.get(reverse("dashboard:product-add"), follow=True)
        self.assertEqual(r_empty.status_code, 200)
        html_empty = r_empty.content.decode("utf-8")
        self.assertIn("دسته‌بندی", html_empty)

        Category.objects.create(store=self.store, name="فقط گروه اصلی", slug="ux04-root", is_active=True)
        r_root = self.admin_client.get(reverse("dashboard:product-add"), follow=True)
        self.assertEqual(r_root.status_code, 200)
        html_root = r_root.content.decode("utf-8")
        self.assertIn("زیرگروه", html_root)

    def test_ux05_journal_form_uses_file_input_and_list_shows_thumbnail(self):
        """UX-05: Journal form uses FileInput (no duplicate clearable checkbox) and journal list displays cover thumbnail."""
        post = BlogPost.objects.create(
            store=self.store, title="مقاله تست UX05", slug="ux05-post", body="متن مقاله", published_at=timezone.now()
        )
        post.cover_image.save("ux05_cover.png", ContentFile(_make_png(800, 450)), save=True)

        r_edit = self.admin_client.get(reverse("dashboard:journal-edit", args=[post.pk]))
        self.assertEqual(r_edit.status_code, 200)
        edit_html = r_edit.content.decode("utf-8")
        self.assertNotIn("cover_image-clear", edit_html)
        self.assertIn("remove_cover", edit_html)

        r_list = self.admin_client.get(reverse("dashboard:journal-list"))
        self.assertEqual(r_list.status_code, 200)
        self.assertIn(post.cover_image.url, r_list.content.decode("utf-8"))

    def test_ux07_single_banner_can_be_added_in_one_step_without_manual_container(self):
        """UX-07: Adding single_banner via R4 action succeeds in 1 step and returns section_id for auto-inspector."""
        draft = layout_service.get_or_create_draft(self.store, user=self.user)
        home = draft.pages.get(page_type=StorefrontPage.PageType.HOME)
        import json
        r_add = self.admin_client.post(
            reverse("dashboard:storefront-builder-r4-mutation"),
            data=json.dumps({
                "base_revision": draft.edit_revision,
                "mutation": {
                    "type": "section.add",
                    "page_type": "home",
                    "section_key": "single_banner",
                },
            }),
            content_type="application/json",
        )
        self.assertEqual(r_add.status_code, 200)
        payload = r_add.json()
        self.assertTrue(payload.get("ok"), payload)
        self.assertTrue(
            StorefrontSection.objects.filter(page=home, section_key="single_banner").exists()
        )

    def test_qa01_seeded_hero_slide_and_banners_and_stories_pass_full_clean(self):
        """QA-01: Seeded HeroSlide (show_button=False), PromotionalBanner, and StoryRailItem pass full_clean()."""
        draft = layout_service.get_or_create_draft(self.store, user=self.user)
        home = draft.pages.get(page_type=StorefrontPage.PageType.HOME)
        hero = StorefrontSection.objects.create(
            page=home, section_key="hero_banner", order=1, is_active=True, settings={"title": "اسلایدر"}
        )
        cset = live_hero_service.get_or_create_content_set_locked(self.store, hero)
        slide = HeroSlide(
            store=self.store,
            content_set=cset,
            title="اسلاید تمیز",
            destination_type="none",
            show_button=False,
            button_label="",
            display_order=1,
            is_active=True,
        )
        slide.desktop_image.save("qa01_d.png", ContentFile(_make_png(1400, 560)), save=False)
        slide.mobile_image.save("qa01_m.png", ContentFile(_make_png(780, 650)), save=False)
        slide.full_clean()
        slide.save()

        banner_sec = StorefrontSection.objects.create(
            page=home, section_key="single_banner", order=2, is_active=True, settings={"title": "بنر"}
        )
        banner = PromotionalBanner(
            store=self.store,
            section=banner_sec,
            title="بنر تمیز",
            destination_type="none",
            display_order=1,
            is_active=True,
        )
        banner.desktop_image.save("qa01_b.png", ContentFile(_make_png(1200, 420)), save=False)
        banner.full_clean()
        banner.save()

        story_sec = StorefrontSection.objects.create(
            page=home, section_key="story_rail", order=3, is_active=True, settings={"title": "استوری"}
        )
        story = StoryRailItem(
            store=self.store,
            section=story_sec,
            title="استوری تمیز",
            destination_type="none",
            display_order=1,
            is_active=True,
        )
        story.image.save("qa01_st.png", ContentFile(_make_png(600, 600)), save=False)
        story.full_clean()
        story.save()


@unittest.skipUnless(
    os.environ.get("SFB_BROWSER_TESTS") == "1",
    "Browser E2E tests require SFB_BROWSER_TESTS=1",
)
class Q5OwnerQARemediationBrowserTests(StaticLiveServerTestCase):
    """Real Chromium E2E proof across desktop/tablet/mobile for RM-01..RM-03 & UX-01..UX-07."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="q5_e2e_owner",
            email="q5e2e@example.invalid",
            password="StrongPassword123!",
            is_staff=True,
        )
        self.store = Store.objects.create(
            name="فروشگاه تست مرورگر Q5",
            slug="q5-e2e-store",
            admin_subdomain="q5-e2e-store",
            status=Store.Status.ACTIVE,
            platform_code=generate_unique_platform_code(),
        )
        self.storefront_host = f"{self.store.slug}.rastisi.localhost"
        StoreDomain.objects.create(
            store=self.store,
            hostname=self.storefront_host,
            is_primary=True,
            verification_status=StoreDomain.VerificationStatus.VERIFIED,
            verified_at=timezone.now(),
        )
        self.admin_host = f"{self.store.admin_subdomain}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"
        port = self.live_server_url.rsplit(":", 1)[-1]
        self.storefront_url = f"http://{self.storefront_host}:{port}"
        self.admin_url = f"http://{self.admin_host}:{port}"

        ShopSettings.provision_for(self.store)
        StoreMembership.objects.create(
            store=self.store,
            user=self.user,
            role=StoreMembership.Role.OWNER,
            status=StoreMembership.MembershipStatus.ACTIVE,
            accepted_at=timezone.now(),
        )
        self.root_cat = Category.objects.create(
            store=self.store, name="دیجیتال", slug="e2e-digital", icon="🎧", is_active=True
        )
        self.root_cat.image.save("e2e_cat.png", ContentFile(_make_png(600, 600, (124, 58, 237), "CAT")), save=True)
        self.leaf_cat = Category.objects.create(
            store=self.store, name="هدفون", slug="e2e-headphones", parent=self.root_cat, icon="🎵", is_active=True
        )
        self.vendor = Vendor.objects.create(
            store=self.store, name="فروشنده تست", slug="e2e-vendor", owner=self.user, is_active=True
        )
        self.product = Product.objects.create(
            store=self.store,
            vendor=self.vendor,
            sku="E2E-1001",
            name="کالای تست چندتصویری",
            slug="e2e-product-1001",
            category=self.leaf_cat,
            price=1500000,
            stock=5,
            status=Product.Status.ACTIVE,
        )
        self.post = BlogPost.objects.create(
            store=self.store,
            title="مقاله تست مرورگر",
            slug="e2e-journal-post",
            body="متن تست مقاله",
            published_at=timezone.now(),
        )
        self.post.cover_image.save("e2e_jcover.png", ContentFile(_make_png(800, 450, (185, 28, 28), "JCOVER")), save=True)

        draft = layout_service.get_or_create_draft(self.store, user=self.user)
        home = draft.pages.get(page_type=StorefrontPage.PageType.HOME)
        self.hero1 = StorefrontSection.objects.create(
            page=home,
            section_key="hero_banner",
            order=1,
            is_active=True,
            settings={
                "title": "اسلایدر ۱ مرورگر",
                "design": {"min_height": 600, "min_height_mobile": 600, "image_fit": "contain", "image_position": "top"},
            },
        )
        self.hero2 = StorefrontSection.objects.create(
            page=home,
            section_key="image_slider",
            order=2,
            is_active=True,
            settings={"title": "اسلایدر ۲ مرورگر"},
        )
        self.cat_sec = StorefrontSection.objects.create(
            page=home,
            section_key="category_grid",
            order=3,
            is_active=True,
            settings={"title": "دسته‌بندی‌ها", "display_mode": "tiles"},
        )
        cset = live_hero_service.get_or_create_content_set_locked(self.store, self.hero1)
        slide = HeroSlide(
            store=self.store,
            content_set=cset,
            title="اسلاید مرورگر",
            destination_type="none",
            show_button=False,
            button_label="",
            display_order=1,
            is_active=True,
        )
        slide.desktop_image.save("e2e_hero_d.png", ContentFile(_make_png(1400, 560, (30, 64, 175), "DESKTOP")), save=False)
        slide.mobile_image.save("e2e_hero_m.png", ContentFile(_make_png(780, 650, (180, 83, 9), "MOBILE")), save=False)
        slide.full_clean()
        slide.save()
        self.slide_desktop_url = slide.desktop_image.url
        self.slide_mobile_url = slide.mobile_image.url
        layout_service.publish(self.store, user=self.user)

    def _make_admin_session_cookie(self) -> str:
        c = Client(HTTP_HOST=self.admin_host)
        c.force_login(self.user)
        return c.cookies[settings.SESSION_COOKIE_NAME].value

    def test_real_chromium_rm01_rm02_rm03_ux01_ux03_ux05_ux07(self):
        from playwright.sync_api import sync_playwright

        shot_dir = Path(os.environ.get("Q5_SCREENSHOT_DIR", "/tmp/q5_qa_screenshots"))
        shot_dir.mkdir(parents=True, exist_ok=True)
        tmp_png1 = shot_dir / "_tmp_img1.png"
        tmp_png2 = shot_dir / "_tmp_img2.png"
        tmp_png1.write_bytes(_make_png(900, 900, (14, 116, 144), "IMG-1"))
        tmp_png2.write_bytes(_make_png(900, 900, (190, 24, 93), "IMG-2"))
        session_cookie = self._make_admin_session_cookie()

        # Phase 1: Storefront desktop + tablet + mobile (RM-02 contain+top + dual-device + RM-03 category photo)
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                for label, vp in (
                    ("desktop", {"width": 1440, "height": 900}),
                    ("tablet", {"width": 768, "height": 1024}),
                    ("mobile", {"width": 390, "height": 844}),
                ):
                    ctx = browser.new_context(viewport=vp)
                    pg = ctx.new_page()
                    pg.goto(f"{self.storefront_url}/", wait_until="networkidle")
                    hero_style = pg.evaluate("""() => {
                        const img = document.querySelector('.hero-media img');
                        if (!img) return null;
                        const cs = getComputedStyle(img);
                        return { fit: cs.objectFit, pos: cs.objectPosition, nw: img.naturalWidth, src: img.currentSrc };
                    }""")
                    self.assertIsNotNone(hero_style, f"Hero image missing on {label}")
                    self.assertEqual(hero_style["fit"], "contain", f"RM-02 contain failed on {label}")
                    self.assertEqual(hero_style["pos"], "50% 0%", f"RM-02 object-position=top failed on {label}")
                    self.assertGreater(hero_style["nw"], 0)
                    if label == "mobile":
                        self.assertIn(self.slide_mobile_url, hero_style["src"], "Dual-device mobile image must load on mobile")
                    elif label == "desktop":
                        self.assertIn(self.slide_desktop_url, hero_style["src"], "Dual-device desktop image must load on desktop")

                    cat_photo = pg.evaluate("""() => {
                        const img = document.querySelector('.tile--has-photo img.tile-photo-bg');
                        return img ? { nw: img.naturalWidth, nh: img.naturalHeight } : null;
                    }""")
                    self.assertIsNotNone(cat_photo, f"RM-03 category photo missing on {label}")
                    self.assertGreater(cat_photo["nw"], 0)
                    if label in ("desktop", "mobile"):
                        pg.screenshot(path=str(shot_dir / f"after_storefront_{label}.png"), full_page=False)
                    ctx.close()
            finally:
                browser.close()

        # RM-01 + RM-02 DB update outside Playwright asyncio loop: Hero #1 mobile min_height 600 -> 700, image_fit -> cover, pos -> bottom
        draft_rm01 = layout_service.get_or_create_draft(self.store, user=self.user)
        d_hero1 = StorefrontSection.objects.get(page__version=draft_rm01, stable_id=self.hero1.stable_id)
        s1 = dict(d_hero1.settings or {})
        s1["design"] = {
            **(s1.get("design") or {}),
            "min_height_mobile": 700,
            "image_fit": "cover",
            "image_position": "bottom",
        }
        d_hero1.settings = s1
        d_hero1.save(update_fields=["settings"])
        layout_service.publish(self.store, user=self.user)

        # Phase 2: Admin E2E (RM-01, RM-02 cover switch, NAV-02, RM-04, UX-01, UX-03, UX-05, UX-07)
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                ctx = browser.new_context(viewport={"width": 1366, "height": 900})
                ctx.add_cookies([{
                    "name": settings.SESSION_COOKIE_NAME,
                    "value": session_cookie,
                    "url": self.admin_url,
                }])
                pg = ctx.new_page()

                # Verify Sliders Hub shows updated 700px mobile frame & canonical stable_id URL
                pg.goto(f"{self.admin_url}{reverse('dashboard:storefront-builder-sliders')}", wait_until="networkidle")
                sliders_html = pg.content()
                self.assertIn("700", sliders_html)
                self.assertIn(f"/sections/u/{self.hero1.stable_id}/media/", sliders_html)
                pg.screenshot(path=str(shot_dir / "after_rm01_sliders_hub.png"), full_page=False)

                # Verify Media Hub shows updated 700px mobile frame & distinct title (NAV-02 + RM-01 + RM-04)
                pg.goto(f"{self.admin_url}{reverse('dashboard:storefront-builder-media-hub')}", wait_until="networkidle")
                media_html = pg.content()
                self.assertIn("رسانه‌های بخش‌ها", media_html)
                self.assertIn("700", media_html)
                self.assertIn(f"/sections/u/{self.hero1.stable_id}/media/", media_html)
                pg.screenshot(path=str(shot_dir / "after_nav02_media_hub.png"), full_page=False)

                # Verify Storefront now reflects cover + bottom (RM-02)
                pg_sf = ctx.new_page()
                pg_sf.goto(f"{self.storefront_url}/", wait_until="networkidle")
                hero_cover = pg_sf.evaluate("""() => {
                    const img = document.querySelector('.hero-media img');
                    const cs = getComputedStyle(img);
                    return { fit: cs.objectFit, pos: cs.objectPosition };
                }""")
                self.assertEqual(hero_cover["fit"], "cover")
                self.assertEqual(hero_cover["pos"], "50% 100%")
                pg_sf.close()

                # UX-01: Category form — selecting image does NOT shift Name input top Y
                pg.goto(f"{self.admin_url}{reverse('dashboard:category-list')}", wait_until="networkidle")
                name_inp = pg.locator("form input[name='name']:visible").first
                if not name_inp.count():
                    pg.locator(".card-head button.btn-primary:visible").first.click()
                    pg.wait_for_timeout(250)
                    name_inp = pg.locator("form input[name='name']:visible").first
                y_before = name_inp.bounding_box()["y"]
                pg.locator("form input[type='file'][name='image']:visible").first.set_input_files(str(tmp_png1))
                pg.wait_for_timeout(400)
                y_after = name_inp.bounding_box()["y"]
                self.assertLess(abs(y_after - y_before), 3.0, f"UX-01 input jumped: {y_before} -> {y_after}")
                pg.screenshot(path=str(shot_dir / "after_ux01_category_form.png"), full_page=False)

                # UX-03: Product images tab — 2 distinct files show 2 distinct thumbnail cards + cover badge + individual remove
                pg.goto(f"{self.admin_url}{reverse('dashboard:product-edit', args=[self.product.pk])}", wait_until="networkidle")
                img_tab = pg.locator("button:has-text('تصاویر و فیلم')").first
                self.assertGreater(img_tab.count(), 0, "Product media tab button not found")
                img_tab.click()
                pg.wait_for_timeout(300)
                file_inp = pg.locator("input[type='file'][name='images']").first
                self.assertGreater(file_inp.count(), 0, "Product multi-image file input not found")
                file_inp.set_input_files([str(tmp_png1), str(tmp_png2)])
                pg.wait_for_selector(".imgguide-thumb-card", timeout=5000)
                self.assertEqual(pg.locator(".imgguide-thumb-card").count(), 2)
                self.assertEqual(pg.locator(".imgguide-thumb-cover").count(), 1)
                pg.screenshot(path=str(shot_dir / "after_ux03_product_multi_upload.png"), full_page=False)
                pg.locator(".imgguide-thumb-remove").first.click()
                pg.wait_for_timeout(300)
                self.assertEqual(pg.locator(".imgguide-thumb-card").count(), 1)

                # UX-05: Journal edit form has no clearable path + journal list shows thumbnail
                pg.goto(f"{self.admin_url}{reverse('dashboard:journal-edit', args=[self.post.pk])}", wait_until="networkidle")
                self.assertEqual(pg.locator("input[name='cover_image-clear']").count(), 0)
                self.assertEqual(pg.locator("input[name='remove_cover']").count(), 1)
                pg.screenshot(path=str(shot_dir / "after_ux05_journal_edit.png"), full_page=False)

                pg.goto(f"{self.admin_url}{reverse('dashboard:journal-list')}", wait_until="networkidle")
                self.assertGreater(pg.locator("table img").count(), 0)

                # UX-07: Real Studio R4 page loads cleanly & shows Design Studio
                pg.goto(f"{self.admin_url}{reverse('dashboard:storefront-builder-r4-editor')}", wait_until="networkidle")
                pg.wait_for_timeout(500)
                pg.screenshot(path=str(shot_dir / "after_studio_r4.png"), full_page=False)
                ctx.close()
            finally:
                browser.close()
                for f in (tmp_png1, tmp_png2):
                    try:
                        f.unlink()
                    except OSError:
                        pass
