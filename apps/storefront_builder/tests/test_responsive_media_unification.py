"""Comprehensive Unit, Integration, and Security Tests for the RastiSi Unified Responsive Media System.

Covers Sections 12, 13, 16.1, 16.2, G01-G12, and AC01-AC31:
- Deterministic desktop/mobile/tablet selection table (both, desktop-only, mobile-only, empty)
- Single Source of Truth (ResponsiveMediaSpec) across templates, R4 layouts, Draft vs. Published
- Ratio/dimension zero-contradiction (eliminating 1.3:1 vs 900x750 = 1.2:1 mismatch)
- EXIF orientation-aware dimension measurement
- Smart non-blocking warnings vs. blocking server validation errors (fake ext, corrupt, SVG, oversized)
- Full CRUD & media removal rules (cannot remove the last remaining image; can remove desktop if mobile exists & vice versa)
- Unified upload form rendering (dual-card, single-card, copy dimensions, collapsed 'راهنمای بیشتر تصاویر' by default)
- Storefront rendering of all 4 responsive modes with safe fallback attributes (data-rm-mode)
- Tenant isolation for media specs and media CRUD endpoints
"""

from __future__ import annotations

import io
import json
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.template import Context, Template
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from apps.content.models import HeroSlide, PromotionalBanner
from apps.core.image_specs import SPECS
from apps.storefront_builder.models import StorefrontLayout, StorefrontSection
from apps.storefront_builder.responsive_media import (
    evaluate_image_compatibility,
    read_effective_image_dimensions,
    resolve_responsive_media_spec,
    resolve_responsive_pair,
)
from apps.storefront_builder.services.layout_service import ensure_default_published_layout, get_or_create_draft, publish
from apps.stores.models import Store, StoreMembership

User = get_user_model()
HOST_A = "rmtesta.rastisi.localhost"
HOST_B = "rmtestb.rastisi.localhost"


def _make_png(w=1920, h=766, color=(30, 64, 175), name="img.png"):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, format="PNG")
    return SimpleUploadedFile(name, buf.getvalue(), content_type="image/png")


def _clear_test_and_rate_limit_caches():
    """Q3-05: Clear both default cache and dedicated RASTISI_RATE_LIMIT_CACHE_ALIAS at test boundaries
    without weakening or raising the real 20-publish operational rate limit."""
    from django.conf import settings
    from django.core.cache import cache, caches

    cache.clear()
    rl_alias = getattr(settings, "RASTISI_RATE_LIMIT_CACHE_ALIAS", "default")
    if rl_alias in caches:
        caches[rl_alias].clear()


def _make_jpeg_with_exif_orientation(w=1200, h=800, orientation=6):
    buf = io.BytesIO()
    img = Image.new("RGB", (w, h), (10, 120, 90))
    exif = img.getexif()
    exif[274] = orientation  # 6 = 90 deg CW -> effective dimensions become (h, w)
    img.save(buf, format="JPEG", exif=exif)
    buf.seek(0)
    return buf


class ResponsiveMediaUnitTests(SimpleTestCase):
    """Section 16.1 — Deterministic selection, ratio consistency, EXIF orientation, and compatibility evaluation."""

    def test_static_logo_and_favicon_guides_do_not_query_store_layout(self):
        from unittest.mock import patch
        from apps.core.templatetags.image_guide import _resolve_unified_spec
        store = SimpleNamespace(pk=17)
        request = SimpleNamespace(store=store)
        with patch("apps.storefront_builder.responsive_media._store_layout_meta") as lookup:
            for key in ("shop_logo", "favicon"):
                spec = _resolve_unified_spec(key, {"request": request})
                self.assertEqual(spec.recommended_width, SPECS[key].recommended[0])
                self.assertEqual(spec.recommended_height, SPECS[key].recommended[1])
                self.assertEqual(spec.store_id, 17)
                self.assertEqual(spec.source, "static_spec")
            lookup.assert_not_called()

    def test_selection_table_both_desktop_mobile_and_empty(self):
        both = SimpleNamespace(desktop_image_url="/m/d.png", mobile_image_url="/m/m.png")
        sel = resolve_responsive_pair(both)
        self.assertEqual(sel.mode, "both")
        self.assertEqual(sel.effective_desktop_url, "/m/d.png")
        self.assertEqual(sel.effective_mobile_url, "/m/m.png")
        self.assertEqual(sel.desktop_fit, "cover")
        self.assertEqual(sel.mobile_fit, "cover")
        self.assertEqual(sel.tablet_source, "desktop")

        d_only = SimpleNamespace(desktop_image_url="/m/d.png", mobile_image_url="")
        sel = resolve_responsive_pair(d_only)
        self.assertEqual(sel.mode, "desktop_only")
        self.assertEqual(sel.effective_desktop_url, "/m/d.png")
        self.assertEqual(sel.effective_mobile_url, "/m/d.png")
        self.assertEqual(sel.desktop_fit, "cover")
        self.assertEqual(sel.mobile_fit, "contain")
        self.assertEqual(sel.tablet_source, "desktop")

        m_only = SimpleNamespace(desktop_image_url="", mobile_image_url="/m/m.png")
        sel = resolve_responsive_pair(m_only)
        self.assertEqual(sel.mode, "mobile_only")
        self.assertEqual(sel.effective_desktop_url, "/m/m.png")
        self.assertEqual(sel.effective_mobile_url, "/m/m.png")
        self.assertEqual(sel.desktop_fit, "contain")
        self.assertEqual(sel.mobile_fit, "cover")
        self.assertEqual(sel.tablet_source, "mobile_fallback")

        empty = SimpleNamespace(desktop_image_url="", mobile_image_url="")
        sel = resolve_responsive_pair(empty)
        self.assertEqual(sel.mode, "empty")
        self.assertFalse(sel.has_any)

    def test_hero_mobile_ratio_matches_recommended_dimensions_no_contradiction(self):
        spec = resolve_responsive_media_spec("hero_mobile")
        self.assertIsNotNone(spec)
        self.assertEqual((spec.recommended_width, spec.recommended_height), (900, 750))
        self.assertAlmostEqual(spec.aspect_ratio, 900 / 750, places=4)
        self.assertEqual(spec.aspect_ratio_label, "6:5")

    def test_exif_orientation_swaps_effective_dimensions(self):
        buf = _make_jpeg_with_exif_orientation(1200, 800, orientation=6)
        dims = read_effective_image_dimensions(buf)
        self.assertEqual(dims, (800, 1200))

    def test_compatibility_ok_and_non_blocking_warnings(self):
        mobile_spec = resolve_responsive_media_spec("hero_mobile")
        # Compatible mobile image (900x750) -> OK
        res_ok = evaluate_image_compatibility(900, 750, mobile_spec)
        self.assertEqual(res_ok["status"], "ok")
        self.assertEqual(res_ok["reasons"], [])

        # Slight rounding difference (910x750) -> still OK (no noisy warning)
        res_minor = evaluate_image_compatibility(910, 750, mobile_spec)
        self.assertEqual(res_minor["status"], "ok")

        # Wide desktop banner (1920x766) used as fallback on mobile -> Yellow warning with mobile dimensions
        res_warn = evaluate_image_compatibility(1920, 766, mobile_spec, is_fallback=True)
        self.assertEqual(res_warn["status"], "warn")
        self.assertTrue(any("موبایل" in r and "۹۰۰" in r and "۷۵۰" in r for r in res_warn["reasons"]))

        # Low-res image on desktop -> Yellow warning
        desktop_spec = resolve_responsive_media_spec("hero_desktop")
        res_low = evaluate_image_compatibility(640, 256, desktop_spec)
        self.assertEqual(res_low["status"], "warn")
        self.assertTrue(any("دسکتاپ" in r for r in res_low["reasons"]))

    def test_guide_tag_renders_collapsed_more_guide_copy_button_and_rtl_dimensions(self):
        html = Template('{% load image_guide %}{% image_guide "hero_desktop" "desktop_image" %}').render(Context({}))
        self.assertIn("عرض ۱۹۲۰ × ارتفاع ۷۶۶ پیکسل", html)
        self.assertIn('data-copy-dim="1920×766"', html)
        self.assertIn("کپی ابعاد", html)
        self.assertIn('aria-expanded="false">راهنمای بیشتر تصاویر</button>', html)
        self.assertIn('<div class="imgguide-spec-body" hidden>', html)

    def test_all_10_registered_hero_styles_match_css_contract(self):
        """RM-01: Every HERO_STYLE_CHOICES key in section_registry.py resolves to its exact CSS-pinned ratio."""
        from apps.storefront_builder.section_registry import HERO_STYLE_CHOICES
        from apps.storefront_builder.upload_frames import HERO_VARIANT_SPECS

        self.assertEqual(set(HERO_STYLE_CHOICES), set(HERO_VARIANT_SPECS.keys()))

        # Specific RM-01 proof: clean_slider mobile default MUST be 0.64:1 (not 1.2:1)
        clean = SimpleNamespace(section_key="hero_banner", settings={"hero_style": "clean_slider"})
        clean_d = resolve_responsive_media_spec("hero_desktop", sections=[clean])
        clean_m = resolve_responsive_media_spec("hero_mobile", sections=[clean])
        self.assertAlmostEqual(clean_d.aspect_ratio, 2.18, places=2)
        self.assertAlmostEqual(clean_m.aspect_ratio, 0.64, places=2)
        self.assertFalse(clean_m.is_approximate)

        # Custom valid slider_ratio / slider_ratio_mobile on clean_slider override defaults
        custom = SimpleNamespace(section_key="hero_banner", settings={"hero_style": "clean_slider", "slider_ratio": "1.78", "slider_ratio_mobile": "1.0"})
        self.assertAlmostEqual(resolve_responsive_media_spec("hero_desktop", sections=[custom]).aspect_ratio, 1.78, places=2)
        invalid_sr = SimpleNamespace(section_key="hero_banner", settings={"hero_style": "clean_slider", "slider_ratio": "1.6"})
        self.assertAlmostEqual(resolve_responsive_media_spec("hero_desktop", sections=[invalid_sr]).aspect_ratio, 2.18, places=2)
        self.assertAlmostEqual(resolve_responsive_media_spec("hero_mobile", sections=[custom]).aspect_ratio, 1.0, places=2)

        # poster_wide: 1.89:1 desktop, 1.6:1 mobile (exact)
        poster = SimpleNamespace(section_key="hero_banner", settings={"hero_style": "poster_wide"})
        self.assertAlmostEqual(resolve_responsive_media_spec("hero_desktop", sections=[poster]).aspect_ratio, 1.89, places=2)
        self.assertAlmostEqual(resolve_responsive_media_spec("hero_mobile", sections=[poster]).aspect_ratio, 1.6, places=2)

        # atelier_triptych: 0.68:1 arch frame (3 arches -> width_share 0.31)
        atelier = SimpleNamespace(section_key="hero_banner", settings={"hero_style": "atelier_triptych"})
        atelier_d = resolve_responsive_media_spec("hero_desktop", sections=[atelier])
        self.assertAlmostEqual(atelier_d.aspect_ratio, 0.68, places=2)
        self.assertLess(atelier_d.recommended_width, 800)

        # duo_carousel: 0.95:1 desktop, 1:1 mobile
        duo = SimpleNamespace(section_key="hero_banner", settings={"hero_style": "duo_carousel"})
        self.assertAlmostEqual(resolve_responsive_media_spec("hero_desktop", sections=[duo]).aspect_ratio, 0.95, places=2)
        self.assertAlmostEqual(resolve_responsive_media_spec("hero_mobile", sections=[duo]).aspect_ratio, 1.0, places=2)

        # split_open: contain policy by default; split_ratio adjusts width share
        split_wide = SimpleNamespace(section_key="hero_banner", settings={"hero_style": "split_open", "split_ratio": "image_wide"})
        split_narrow = SimpleNamespace(section_key="hero_banner", settings={"hero_style": "split_open", "split_ratio": "text_wide"})
        sw = resolve_responsive_media_spec("hero_desktop", sections=[split_wide])
        sn = resolve_responsive_media_spec("hero_desktop", sections=[split_narrow])
        self.assertEqual(sw.rendering_policy, "contain")
        self.assertGreater(sw.recommended_width, sn.recommended_width)

    def test_mosaic5_and_panel4_slot_level_banner_geometry(self):
        """RM-02: Multi-banner variants compute per-slot width & ratio, including mosaic-5 distinct slot 1 vs 2..5."""
        from apps.storefront_builder.section_registry import MULTI_BANNER_KNOWN_LAYOUT_VARIANTS
        from apps.storefront_builder.upload_frames import BANNER_VARIANT_SPECS

        # Every known multi-banner variant is covered (11 in BANNER_VARIANT_SPECS + mosaic-5 per-slot)
        self.assertEqual(set(MULTI_BANNER_KNOWN_LAYOUT_VARIANTS), set(BANNER_VARIANT_SPECS.keys()) | {"mosaic-5"})

        mosaic = SimpleNamespace(section_key="multi_banner", settings={"layout_variant": "mosaic-5"})
        slot0_d = resolve_responsive_media_spec("banner_desktop", sections=[mosaic], slot_index=0)
        slot1_d = resolve_responsive_media_spec("banner_desktop", sections=[mosaic], slot_index=1)
        slot2_d = resolve_responsive_media_spec("banner_desktop", sections=[mosaic], slot_index=2)
        slot0_m = resolve_responsive_media_spec("banner_mobile", sections=[mosaic], slot_index=0)
        slot1_m = resolve_responsive_media_spec("banner_mobile", sections=[mosaic], slot_index=1)

        # Slot 1 is tall portrait on desktop (0.67:1) and wide on mobile (1.4:1)
        self.assertAlmostEqual(slot0_d.aspect_ratio, 0.67, places=2)
        self.assertAlmostEqual(slot0_m.aspect_ratio, 1.4, places=2)
        # Slots 2 & 4 are wide landscape on desktop (1.83:1) and square on mobile (1:1)
        self.assertAlmostEqual(slot1_d.aspect_ratio, 1.83, places=2)
        self.assertAlmostEqual(slot1_m.aspect_ratio, 1.0, places=2)
        # Slots 3 & 5 are 1.22:1 on desktop
        self.assertAlmostEqual(slot2_d.aspect_ratio, 1.22, places=2)

        # panel-4 uses square contain thumbnail (width_share ~0.13, not full section width)
        panel = SimpleNamespace(section_key="multi_banner", settings={"layout_variant": "panel-4"})
        panel_d = resolve_responsive_media_spec("banner_desktop", sections=[panel])
        self.assertEqual(panel_d.rendering_policy, "contain")
        self.assertAlmostEqual(panel_d.aspect_ratio, 1.0, places=1)
        self.assertLess(panel_d.recommended_width, 400)


@override_settings(ALLOWED_HOSTS=[HOST_A, HOST_B, "testserver"])
class ResponsiveMediaIntegrationAndSecurityTests(TestCase):
    """Section 16.2 & Section 12 — Mobile-only, desktop-only, removal guards, R4 draft/published, storefront, tenant isolation."""

    def setUp(self):
        self.store = Store.objects.get(slug="akhlaghi")
        self.store.admin_subdomain = HOST_A.split(".")[0]
        self.store.save(update_fields=["admin_subdomain"])
        self.owner = User.objects.create_user(username="09127915501", password="pass12345", is_staff=True)
        StoreMembership.objects.create(
            store=self.store, user=self.owner, role=StoreMembership.Role.OWNER,
            status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now(),
        )
        self.client = Client(HTTP_HOST=HOST_A)
        self.client.force_login(self.owner)

        self.layout = ensure_default_published_layout(self.store)
        self.draft_version = get_or_create_draft(self.store, user=self.owner)
        home_page = self.draft_version.pages.filter(page_type="home").first() or self.draft_version.pages.first()
        self.hero_section = StorefrontSection.objects.filter(
            page__version=self.draft_version, section_key__in=("hero_banner", "image_slider")
        ).first() or StorefrontSection.objects.create(
            page=home_page, section_key="hero_banner", order=0, is_active=True, settings={}
        )
        self.banner_section = StorefrontSection.objects.filter(
            page__version=self.draft_version, section_key__in=("single_banner", "multi_banner")
        ).first() or StorefrontSection.objects.create(
            page=home_page, section_key="single_banner", order=1, is_active=True, settings={}
        )

    def test_hero_slide_mobile_only_desktop_only_and_empty_validation(self):
        # Empty -> rejected
        empty = HeroSlide(store=self.store, title="خالی")
        with self.assertRaises(ValidationError):
            empty.full_clean()

        # Mobile-only -> accepted!
        m_only = HeroSlide(store=self.store, title="فقط موبایل", mobile_image=_make_png(900, 750, name="m.png"))
        m_only.full_clean()
        m_only.save()
        self.assertEqual(m_only.responsive_mode, "mobile_only")
        self.assertTrue(m_only.has_any_image)
        self.assertEqual(m_only.effective_desktop_url, m_only.mobile_image_url)
        self.assertEqual(m_only.primary_image_url, m_only.mobile_image_url)

        # Desktop-only -> accepted!
        d_only = HeroSlide(store=self.store, title="فقط دسکتاپ", desktop_image=_make_png(1920, 766, name="d.png"))
        d_only.full_clean()
        d_only.save()
        self.assertEqual(d_only.responsive_mode, "desktop_only")
        self.assertEqual(d_only.effective_mobile_url, d_only.desktop_image_url)

    def test_banner_mobile_only_and_removal_guard_via_r4_media_endpoint(self):
        if not self.banner_section:
            self.skipTest("No banner section in default draft layout")
        add_url = reverse("dashboard:storefront-builder-section-media-add", args=[self.banner_section.pk, "banners"])
        # 1. Create mobile-only banner
        resp = self.client.post(
            add_url,
            {"title": "بنر موبایل", "mobile_image": _make_png(800, 800, name="bm.png"), "is_active": "on", "destination_type": "none"},
            HTTP_HX_REQUEST="true", HTTP_HX_R4_INLINE="1",
        )
        self.assertEqual(resp.status_code, 200)
        banner = PromotionalBanner.objects.filter(section=self.banner_section, title="بنر موبایل").first()
        self.assertIsNotNone(banner)
        self.assertEqual(banner.responsive_mode, "mobile_only")

        # 2. Attempting to remove the last remaining mobile image must be blocked!
        edit_url = reverse("dashboard:storefront-builder-section-media-edit", args=[self.banner_section.pk, "banners", banner.pk])
        resp_block = self.client.post(
            edit_url,
            {"title": "بنر موبایل", "remove_mobile": "on", "is_active": "on", "destination_type": "none"},
            HTTP_HX_REQUEST="true", HTTP_HX_R4_INLINE="1",
        )
        self.assertIn("تصویر الزامی است", resp_block.content.decode())
        banner.refresh_from_db()
        self.assertTrue(banner.has_mobile_image)

        # 3. Adding desktop image and removing mobile image succeeds (switching mobile-only -> desktop-only)
        resp_swap = self.client.post(
            edit_url,
            {"title": "بنر دسکتاپ", "desktop_image": _make_png(1200, 900, name="bd.png"), "remove_mobile": "on", "is_active": "on", "destination_type": "none"},
            HTTP_HX_REQUEST="true", HTTP_HX_R4_INLINE="1",
        )
        self.assertEqual(resp_swap.status_code, 200)
        banner.refresh_from_db()
        self.assertEqual(banner.responsive_mode, "desktop_only")

    def test_invalid_file_blocked_by_server_while_non_ideal_ratio_allowed(self):
        add_url = reverse("dashboard:hero-add")
        # Fake PNG (SVG payload) -> blocked by server
        fake = SimpleUploadedFile("bad.png", b"<svg><script>alert(1)</script></svg>", content_type="image/png")
        resp_bad = self.client.post(add_url, {"title": "بد", "desktop_image": fake, "is_active": "on", "destination_type": "none"})
        self.assertEqual(resp_bad.status_code, 200)
        self.assertFalse(HeroSlide.objects.filter(store=self.store, title="بد").exists())

        # Non-ideal square image on desktop hero -> allowed (warning is non-blocking!)
        resp_ok = self.client.post(add_url, {"title": "مربعی", "desktop_image": _make_png(600, 600, name="sq.png"), "is_active": "on", "destination_type": "none"})
        self.assertEqual(resp_ok.status_code, 302)
        self.assertTrue(HeroSlide.objects.filter(store=self.store, title="مربعی").exists())

    def test_draft_vs_published_spec_separation(self):
        if not self.hero_section:
            self.skipTest("No hero section in default draft layout")
        # Publish current layout first
        publish(self.store, user=self.owner)
        pub_spec_before = resolve_responsive_media_spec("hero_desktop", store=self.store, mode="published")

        # Create a fresh draft after publishing and mutate its hero slider_ratio without publishing
        new_draft = get_or_create_draft(self.store, user=self.owner)
        draft_hero = StorefrontSection.objects.filter(
            page__version=new_draft, section_key__in=("hero_banner", "image_slider")
        ).first()
        self.assertIsNotNone(draft_hero)
        settings = dict(draft_hero.settings or {})
        settings["hero_style"] = "clean_slider"
        settings["slider_ratio"] = "1.78"
        draft_hero.settings = settings
        draft_hero.save(update_fields=["settings"])

        draft_spec = resolve_responsive_media_spec("hero_desktop", store=self.store, mode="draft")
        pub_spec_after = resolve_responsive_media_spec("hero_desktop", store=self.store, mode="published")

        self.assertAlmostEqual(draft_spec.aspect_ratio, 1.78, places=2)
        self.assertEqual(pub_spec_after.aspect_ratio, pub_spec_before.aspect_ratio)

    def test_storefront_renders_mobile_only_and_desktop_only_slides_safely(self):
        HeroSlide.objects.filter(store=self.store).delete()
        HeroSlide.objects.create(store=self.store, section=self.hero_section, title="فقط موبایل", mobile_image=_make_png(900, 750, name="mo.png"), is_active=True)
        HeroSlide.objects.create(store=self.store, section=self.hero_section, title="فقط دسکتاپ", desktop_image=_make_png(1920, 766, name="do.png"), is_active=True)
        publish(self.store, user=self.owner)

        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode()
        self.assertIn('data-rm-mode="mobile_only"', html)
        self.assertIn('data-rm-mode="desktop_only"', html)

    def test_tenant_isolation_blocks_cross_store_media_access(self):
        other_store = Store.objects.create(name="فروشگاه دیگر", slug="other-rm-store", admin_subdomain=HOST_B.split(".")[0])
        ensure_default_published_layout(other_store)
        other_draft = get_or_create_draft(other_store)
        other_home = other_draft.pages.filter(page_type="home").first() or other_draft.pages.first()
        other_hero = StorefrontSection.objects.filter(
            page__version=other_draft, section_key__in=("hero_banner", "image_slider")
        ).first() or StorefrontSection.objects.create(
            page=other_home, section_key="hero_banner", order=0, is_active=True, settings={}
        )
        # Owner of store A cannot access store B's section media form
        url = reverse("dashboard:storefront-builder-section-media-add", args=[other_hero.pk, "hero-slides"])
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 404)


    def test_rm05_dashboard_replacement_clears_stale_media_asset_and_restores_on_error(self):
        """RM-05: Replacing an asset-backed HeroSlide/PromotionalBanner in Dashboard clears old MediaAsset FK."""
        from apps.content.models import MediaAsset

        old_asset = MediaAsset.objects.create(
            store=self.store,
            image=_make_png(1920, 766, color=(200, 10, 10), name="old_asset.png"),
            original_filename="old_asset.png",
        )
        slide = HeroSlide.objects.create(
            store=self.store, title="دارای دارایی", desktop_asset=old_asset, is_active=True
        )
        old_url = slide.effective_desktop_url
        self.assertIn(old_asset.image.name, old_url)

        edit_url = reverse("dashboard:hero-edit", args=[slide.pk])
        # 1. Invalid file upload must NOT lose the existing MediaAsset
        fake = SimpleUploadedFile("bad.png", b"<svg>xss</svg>", content_type="image/png")
        resp_bad = self.client.post(edit_url, {"title": "دارای دارایی", "desktop_image": fake, "is_active": "on", "destination_type": "none"})
        self.assertEqual(resp_bad.status_code, 200)
        slide.refresh_from_db()
        self.assertEqual(slide.desktop_asset_id, old_asset.pk)
        self.assertEqual(slide.effective_desktop_url, old_url)

        # 2. Valid new file upload MUST clear desktop_asset so effective_desktop_url serves the new file!
        resp_ok = self.client.post(
            edit_url,
            {"title": "جایگزین‌شده", "desktop_image": _make_png(1920, 766, color=(10, 200, 10), name="new_legacy.png"), "is_active": "on", "destination_type": "none"},
        )
        self.assertEqual(resp_ok.status_code, 302)
        slide.refresh_from_db()
        self.assertIsNone(slide.desktop_asset_id)
        self.assertNotEqual(slide.effective_desktop_url, old_url)
        self.assertTrue(slide.desktop_image.name)
        # Old shared MediaAsset row itself is preserved intact (never destructively deleted!)
        self.assertTrue(MediaAsset.objects.filter(pk=old_asset.pk).exists())

    def test_rm06_rollback_guard_blocks_atomically_on_mobile_only_without_data_loss(self):
        """RM-06: Creating & publishing a mobile-only record causes atomic rollback block with zero data mutation."""
        from io import StringIO
        from django.core.management import call_command
        from apps.storefront_builder.responsive_media import audit_rollback_compatibility

        HeroSlide.objects.filter(store=self.store).delete()
        PromotionalBanner.objects.filter(store=self.store).delete()

        # Initially safe
        self.assertTrue(audit_rollback_compatibility()["rollback_safe"])

        # Create & publish a mobile-only slide
        slide = HeroSlide.objects.create(
            store=self.store, section=self.hero_section, title="فقط موبایل رول‌بک",
            mobile_image=_make_png(900, 750, name="rb_m.png"), is_active=True,
        )
        publish(self.store, user=self.owner)

        # Audit must detect blocker and command must exit(2) atomically without deleting/modifying data
        report = audit_rollback_compatibility()
        self.assertFalse(report["rollback_safe"])
        self.assertGreaterEqual(report["blocker_count"], 1)
        out, err = StringIO(), StringIO()
        with self.assertRaises(SystemExit) as cm:
            call_command("check_responsive_media_rollback", stdout=out, stderr=err)
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("ROLLBACK BLOCKED ATOMICALLY", err.getvalue())
        # Record is completely untouched
        self.assertTrue(HeroSlide.objects.filter(pk=slide.pk).exists())

        # Adding desktop image makes rollback safe again (exit 0)
        for s in HeroSlide.objects.filter(store=self.store):
            if not s.has_desktop_image:
                s.desktop_image = _make_png(1920, 766, name="rb_d.png")
                s.save()
        self.assertTrue(audit_rollback_compatibility()["rollback_safe"])

    def test_rm03_multiple_image_guides_reuse_request_cached_layout_meta(self):
        """RM-03: Rendering multiple {% image_guide %} tags on one request does not re-query layout/sections."""
        from django.test import RequestFactory

        req = RequestFactory().get("/")
        req.store = self.store
        tpl = Template(
            '{% load image_guide %}'
            '{% image_guide "hero_desktop" "desktop_image" "" "1" %}'
            '{% image_guide "hero_mobile" "mobile_image" "" "1" %}'
            '{% image_guide "banner_desktop" "b_d" "" "1" %}'
            '{% image_guide "banner_mobile" "b_m" "" "1" %}'
        )
        # First render warms request._rm_layout_meta (<= 2 queries total for all 4 guides!)
        with self.assertNumQueries(2):
            html = tpl.render(Context({"request": req}))
        self.assertIn("hero_desktop", html)
        self.assertIn("hero_mobile", html)
        # Second render on same request uses cached meta -> 0 DB queries!
        with self.assertNumQueries(0):
            tpl.render(Context({"request": req}))

    def test_rm_f01_python_contain_cover_extreme_multiframe_evaluation(self):
        """RM-F01: Verify exact reviewer reproducer (1800x600 in 1:1 contain -> warn) plus cover, fallback, extreme & multi-frame."""
        from apps.storefront_builder.responsive_media import ResponsiveMediaSpec, evaluate_image_compatibility

        # Exact reviewer reproducer: 1800x600, rec 900x900, min 600x600, desktop, frame 1:1, contain, is_fallback=False
        from dataclasses import replace
        base_spec = resolve_responsive_media_spec("hero_desktop")
        contain_spec = replace(
            base_spec,
            device_type="desktop", recommended_width=900, recommended_height=900,
            minimum_width=600, minimum_height=600, aspect_ratio=1.0, aspect_ratio_label="1:1",
            rendering_policy="contain", fallback_policy="safe_contain",
            geometry_type="fixed", is_approximate=False,
            frames=[{"ratio": 1.0, "fit": "contain", "shape": "rect", "free": False, "zoom": 1.0}],
        )
        res_repro = evaluate_image_compatibility(1800, 600, contain_spec, is_fallback=False)
        self.assertEqual(res_repro["status"], "warn")
        self.assertTrue(res_repro["reasons"])

        # Ideal 900x900 in 1:1 contain -> ok
        self.assertEqual(evaluate_image_compatibility(900, 900, contain_spec, is_fallback=False)["status"], "ok")

        # Extreme ratio 5:1 -> warn
        self.assertEqual(evaluate_image_compatibility(2500, 500, contain_spec, is_fallback=False)["status"], "warn")

        # Multi-frame where frame 2 mismatches -> warn
        mf_spec = ResponsiveMediaSpec(
            **{
                **contain_spec.as_dict(),
                "rendering_policy": "cover",
                "frames": [
                    {"ratio": 2.5, "fit": "cover", "shape": "rect", "free": False, "zoom": 1.0},
                    {"ratio": 1.0, "fit": "cover", "shape": "rect", "free": False, "zoom": 1.0},
                ],
            }
        )
        self.assertEqual(evaluate_image_compatibility(2500, 1000, mf_spec, is_fallback=False)["status"], "warn")

    def test_rm_f02_shared_dashboard_uses_published_context_and_mosaic_active_slots(self):
        """RM-F02: Shared dashboard hero form resolves against Published when Draft differs; Mosaic slots track active items only."""
        from apps.storefront_builder.media_views import _resolve_banner_slot_index
        from apps.storefront_builder import section_registry

        # 1. Publish clean_slider with valid slider_ratio "2.18", then change Draft to valid "3.2"
        draft = get_or_create_draft(self.store, user=self.owner)
        hero = StorefrontSection.objects.filter(
            page__version=draft, section_key__in=("hero_banner", "image_slider")
        ).first()
        self.assertIsNotNone(hero)
        clean_pub = section_registry.get_definition(hero.section_key).validate_settings({"hero_style": "clean_slider", "slider_ratio": "2.18"})
        hero.settings = {**(hero.settings or {}), **clean_pub}
        hero.save(update_fields=["settings"])
        publish(self.store, user=self.owner)

        draft2 = get_or_create_draft(self.store, user=self.owner)
        hero2 = StorefrontSection.objects.filter(
            page__version=draft2, section_key__in=("hero_banner", "image_slider")
        ).first()
        clean_draft = section_registry.get_definition(hero2.section_key).validate_settings({"hero_style": "clean_slider", "slider_ratio": "3.2"})
        hero2.settings = {**(hero2.settings or {}), **clean_draft}
        hero2.save(update_fields=["settings"])

        # Shared dashboard hero-add form must reflect Published (2.18 -> 1920x881), NOT Draft (3.2 -> 1920x600)
        resp_shared = self.client.get(reverse("dashboard:hero-add"))
        self.assertEqual(resp_shared.status_code, 200)
        html_shared = resp_shared.content.decode()
        self.assertIn("۸۸۱", html_shared)

        # R4 Draft section media form must reflect Draft (3.2 -> 1920x600)
        resp_r4 = self.client.get(reverse("dashboard:storefront-builder-section-media-add", args=[hero2.pk, "hero-slides"]))
        self.assertEqual(resp_r4.status_code, 200)
        html_r4 = resp_r4.content.decode()
        self.assertIn("۶۰۰", html_r4)

        # 2. Mosaic-5 active vs inactive banner slot resolution
        home = draft2.pages.filter(page_type="home").first() or draft2.pages.first()
        mb = StorefrontSection.objects.create(
            page=home, section_key="multi_banner", order=99, is_active=True,
            settings={"layout_variant": "mosaic-5"},
        )
        b_inactive = PromotionalBanner.objects.create(store=self.store, section=mb, title="غیرفعال", display_order=0, is_active=False)
        b_active_1 = PromotionalBanner.objects.create(store=self.store, section=mb, title="فعال ۱", display_order=1, is_active=True)
        b_active_2 = PromotionalBanner.objects.create(store=self.store, section=mb, title="فعال ۲", display_order=2, is_active=True)
        self.assertIsNone(_resolve_banner_slot_index(mb, "banners", b_inactive))
        self.assertEqual(_resolve_banner_slot_index(mb, "banners", b_active_1), 0)
        self.assertEqual(_resolve_banner_slot_index(mb, "banners", b_active_2), 1)
        self.assertEqual(_resolve_banner_slot_index(mb, "banners", None), 2)

    def test_rm_f03_parametric_real_render_all_10_hero_styles_and_12_banner_variants(self):
        """RM-F03: Parametric real HTTP render of storefront '/' across all 10 HERO_STYLE_CHOICES & 12 MULTI_BANNER variants."""
        from apps.storefront_builder import section_registry

        # Test all 10 hero styles via real save + publish + HTTP GET /
        for item in section_registry.HERO_STYLE_CHOICES:
            style_key = item[0] if isinstance(item, (tuple, list)) else str(item)
            with self.subTest(hero_style=style_key):
                _clear_test_and_rate_limit_caches()
                draft = get_or_create_draft(self.store, user=self.owner)
                hero = StorefrontSection.objects.filter(
                    page__version=draft, section_key__in=("hero_banner", "image_slider")
                ).first()
                hero.settings = {**(hero.settings or {}), "hero_style": style_key}
                hero.save(update_fields=["settings"])
                HeroSlide.objects.filter(store=self.store, section=hero).delete()
                HeroSlide.objects.create(
                    store=self.store, section=hero, title=f"اسلاید {style_key}",
                    desktop_image=_make_png(1920, 766, name=f"h_{style_key}.png"),
                    is_active=True,
                )
                publish(self.store, user=self.owner)
                resp = self.client.get("/")
                self.assertEqual(resp.status_code, 200)
                html = resp.content.decode()
                self.assertIn('data-rm-mode="desktop_only"', html)

        # Test all 12 multi_banner layout variants via real save + publish + HTTP GET /
        for var_key in sorted(section_registry.MULTI_BANNER_KNOWN_LAYOUT_VARIANTS):
            with self.subTest(banner_variant=var_key):
                _clear_test_and_rate_limit_caches()
                draft = get_or_create_draft(self.store, user=self.owner)
                home = draft.pages.filter(page_type="home").first() or draft.pages.first()
                mb = StorefrontSection.objects.filter(page=home, section_key="multi_banner").first()
                if mb is None:
                    mb = StorefrontSection.objects.create(
                        page=home, section_key="multi_banner", order=50, is_active=True,
                        settings={"layout_variant": var_key},
                    )
                else:
                    mb.settings = {**(mb.settings or {}), "layout_variant": var_key}
                    mb.save(update_fields=["settings"])
                PromotionalBanner.objects.filter(store=self.store, section=mb).delete()
                PromotionalBanner.objects.create(
                    store=self.store, section=mb, title=f"بنر {var_key}",
                    desktop_image=_make_png(1200, 600, name=f"b_{var_key}.png"),
                    is_active=True,
                )
                publish(self.store, user=self.owner)
                resp = self.client.get("/")
                self.assertEqual(resp.status_code, 200)
                html = resp.content.decode()
                self.assertIn(var_key, html)
        _clear_test_and_rate_limit_caches()


    def test_close03_static_empty_frames_and_contain_zoom_parity_rules(self):
        """CLOSE-03: Case A (empty frames static spec gift_wrap_image 1200x400), Case B (contain with
        zoom=1.5 on 1800x900 in 1:1), and safe-fallback ignoring zoom must all evaluate deterministically."""
        from dataclasses import replace

        # Case A: gift_wrap_image has frames=[] and ratio 1:1 cover -> 1200x400 must warn
        gw_spec = resolve_responsive_media_spec("gift_wrap_image")
        self.assertIsNotNone(gw_spec)
        self.assertEqual(gw_spec.frames, [])
        res_a = evaluate_image_compatibility(1200, 400, gw_spec, is_fallback=False)
        self.assertEqual(res_a["status"], "warn", f"Case A must warn: {res_a}")

        # Case B: 1800x900 in 1:1 contain with zoom=1.5 -> 33.3% cropped by zoom -> must warn
        spec_b = replace(
            gw_spec,
            recommended_width=900,
            recommended_height=900,
            minimum_width=600,
            minimum_height=600,
            rendering_policy="contain",
            frames=[{"label": "کادر ۱:۱", "ratio": 1.0, "fit": "contain", "zoom": 1.5, "shape": "rect", "free": False}],
        )
        res_b = evaluate_image_compatibility(1800, 900, spec_b, is_fallback=False)
        self.assertEqual(res_b["status"], "warn", f"Case B (contain + zoom=1.5) must warn: {res_b}")

        # Safe fallback ignores zoom=1.5 (renders safe contain at zoom=1.0) -> empty=50% > 35% -> warn
        spec_fb = replace(
            spec_b,
            frames=[{"label": "کادر ۱:۱", "ratio": 1.0, "fit": "cover", "zoom": 1.5, "shape": "rect", "free": False}],
        )
        res_fb = evaluate_image_compatibility(1800, 900, spec_fb, is_fallback=True)
        self.assertEqual(res_fb["status"], "warn", f"Safe fallback with zoom=1.5 must warn on empty area: {res_fb}")


    def test_q3_05_publish_rate_limit_preserved_under_shared_and_separate_caches(self):
        """Q3-05: Real 20-publish operational rate limit remains strictly enforced under both
        shared default cache and an independent RASTISI_RATE_LIMIT_CACHE_ALIAS cache."""
        from apps.core.services.rate_limit import RateLimitExceeded
        from django.test import override_settings

        for alias_mode, caches_cfg in [
            (
                "shared",
                {
                    "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "q305-shared"},
                },
            ),
            (
                "separate",
                {
                    "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "q305-def"},
                    "rate_limit": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "q305-rl"},
                },
            ),
        ]:
            rl_alias = "default" if alias_mode == "shared" else "rate_limit"
            with self.subTest(alias_mode=alias_mode), override_settings(
                CACHES=caches_cfg,
                RASTISI_RATE_LIMIT_CACHE_ALIAS=rl_alias,
            ):
                _clear_test_and_rate_limit_caches()
                for i in range(20):
                    d = get_or_create_draft(self.store, user=self.owner)
                    sec = d.pages.get(page_type="home").sections.first()
                    if sec:
                        sec.settings = {**(sec.settings or {}), "title": f"RL-{alias_mode}-{i}"}
                        sec.save(update_fields=["settings"])
                    publish(self.store, user=self.owner)
                # 21st publish within the window MUST be refused by the real rate limit!
                d21 = get_or_create_draft(self.store, user=self.owner)
                sec21 = d21.pages.get(page_type="home").sections.first()
                if sec21:
                    sec21.settings = {**(sec21.settings or {}), "title": f"RL-{alias_mode}-21"}
                    sec21.save(update_fields=["settings"])
                with self.assertRaises(RateLimitExceeded):
                    publish(self.store, user=self.owner)
                _clear_test_and_rate_limit_caches()
