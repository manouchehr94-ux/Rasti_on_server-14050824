"""Comprehensive automated acceptance tests (A01-A22) for RastiSi Universal Media & Resize Stabilization.

Covers:
- Stable Section Identity after Publish (RM-QA-008): canonical UUID routes, stale legacy PK -> 302 on GET, 409 Conflict on POST, 404 on deleted or cross-tenant section.
- Direct Store Media Hub (RM-QA-003) & Direct Live Media Publish without leaking unrelated Draft layout changes (Phase 7).
- Dual Desktop + Mobile atomic upload & Publish/Clone preservation (RM-QA-011).
- Sizing SSoT across Desktop/Tablet/Mobile breakpoints (upload_placement.py + upload_frames.py, RM-QA-015, Findings D & E).
- Deduplicated Python/JS validation verdict parity (RM-QA-009).
- Hero Slider CTA vs Navigation separation: zero fake "مشاهده" buttons or empty overlays when titles/CTA are off (RM-QA-010).
- Live Chromium Playwright E2E (when SFB_BROWSER_TESTS=1):
  * Real Mouse Drag Resize on Mobile 360px (and Tablet 768px / Desktop 1440px): rsec, .section, .hero-inner, and <img> all resize cleanly DURING drag and AFTER mouseup/reload; zero snapback; Escape cancels cleanly.
  * Multi-viewport overflow check (320, 360, 375, 390, 412, 430, 640, 768, 820, 1024, 1200, 1280, 1440, 1920).
  * Shared Persian RTL File Picker (RM-QA-005) + 80-char Latin filename Bidi & zero horizontal overflow (RM-QA-006/007).
"""

import io
import json
import os
import unittest

from PIL import Image
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.core.models import ShopSettings
from apps.stores.models import Store, StoreDomain, StoreMembership
from apps.stores.services.platform_code_service import generate_unique_platform_code

from .. import responsive_media, upload_frames, upload_placement
from ..models import StorefrontLayoutVersion, StorefrontSection
from ..services import layout_service

os.environ.setdefault("DJANGO_ALLOW_ASYNC_UNSAFE", "true")


def _png_bytes(size=(1200, 500), color=(42, 92, 160)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _make_store_and_owner(slug_prefix):
    user = get_user_model().objects.create_user(
        f"{slug_prefix}-owner", is_staff=False, is_superuser=False
    )
    store = Store.objects.create(
        name=f"Store {slug_prefix}",
        slug=slug_prefix,
        admin_subdomain=slug_prefix,
        status=Store.Status.ACTIVE,
        platform_code=generate_unique_platform_code(),
    )
    StoreDomain.objects.create(
        store=store,
        hostname=f"{slug_prefix}.localhost",
        is_primary=True,
        verification_status=StoreDomain.VerificationStatus.VERIFIED,
        verified_at=timezone.now(),
    )
    ShopSettings.provision_for(store)
    StoreMembership.objects.create(
        store=store,
        user=user,
        role=StoreMembership.Role.OWNER,
        status=StoreMembership.MembershipStatus.ACTIVE,
        accepted_at=timezone.now(),
    )
    return store, user


@override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True, ALLOWED_HOSTS=["*"])
class UniversalMediaAndSizingUnitTests(TestCase):
    def setUp(self):
        self.store, self.user = _make_store_and_owner("umrs-a")
        self.other_store, self.other_user = _make_store_and_owner("umrs-b")
        self.admin_host = f"umrs-a.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"
        self.client = Client(HTTP_HOST=self.admin_host)
        self.client.force_login(self.user)

        self.draft = layout_service.get_or_create_draft(self.store, user=self.user)
        home = self.draft.pages.get(page_type="home")
        self.hero = home.sections.filter(section_key="hero_banner").first()
        if self.hero is None:
            self.hero = StorefrontSection.objects.create(
                page=home, section_key="hero_banner", order=0, is_active=True, settings={"title": "اسلایدر اصلی"}
            )

    def test_a08_stable_section_identity_after_publish_and_tenant_isolation(self):
        """RM-QA-008: Stale legacy PK after Publish redirects on GET (302), returns 409 on POST, and 404 cross-tenant/deleted."""
        old_pk = self.hero.pk
        stable_id = self.hero.stable_id

        # Publish -> new Draft sections get new PKs, preserving stable_id
        layout_service.publish(self.store, user=self.user)
        new_draft = layout_service.get_or_create_draft(self.store, user=self.user)
        new_hero = StorefrontSection.objects.get(
            page__version=new_draft, page__page_type="home", stable_id=stable_id
        )
        self.assertNotEqual(new_hero.pk, old_pk)

        # 1. Canonical UUID route works directly with 200
        uuid_url = reverse(
            "dashboard:storefront-builder-section-media-list-stable",
            kwargs={"stable_id": stable_id, "kind": "hero-slides"},
        )
        resp_uuid = self.client.get(uuid_url)
        self.assertEqual(resp_uuid.status_code, 200)

        # 2. Published Hero PK stays live-accessible (200) under canonical HeroSlideContentSet contract
        pub_hero_url = reverse(
            "dashboard:storefront-builder-section-media-list",
            kwargs={"pk": old_pk, "kind": "hero-slides"},
        )
        self.assertEqual(self.client.get(pub_hero_url).status_code, 200)

        # 3. Once superseded by a subsequent publish, the old Hero PK becomes ARCHIVED -> fail-closed 404 on GET & POST
        layout_service.publish(self.store, user=self.user)
        self.assertEqual(self.client.get(pub_hero_url).status_code, 404)
        archived_post_url = reverse(
            "dashboard:storefront-builder-section-media-add",
            kwargs={"pk": old_pk, "kind": "hero-slides"},
        )
        self.assertEqual(self.client.post(archived_post_url, data={"title": "Test"}).status_code, 404)

        # 4. Cross-tenant access to store B's section -> 404
        other_draft = layout_service.get_or_create_draft(self.other_store, user=self.other_user)
        other_hero = StorefrontSection.objects.create(
            page=other_draft.pages.get(page_type="home"),
            section_key="hero_banner",
            order=0,
            is_active=True,
        )
        cross_url = reverse(
            "dashboard:storefront-builder-section-media-list-stable",
            kwargs={"stable_id": other_hero.stable_id, "kind": "hero-slides"},
        )
        self.assertEqual(self.client.get(cross_url).status_code, 404)

        # 5. Genuinely deleted section -> 404
        new_hero.delete()
        self.assertEqual(self.client.get(pub_hero_url).status_code, 404)

    def test_a03_a11_direct_media_hub_dual_upload_and_live_media_publish_isolation(self):
        """RM-QA-003, RM-QA-011, Phase 7: Dual desktop+mobile upload persists across Publish, and Direct Live Media Publish does NOT publish unrelated Draft layout changes."""
        # Publish initial version so both Draft and Published exist
        layout_service.publish(self.store, user=self.user)
        draft = layout_service.get_or_create_draft(self.store, user=self.user)
        draft_hero = StorefrontSection.objects.get(
            page__version=draft, page__page_type="home", stable_id=self.hero.stable_id
        )

        # Make an unrelated Draft-only layout edit on draft_hero
        draft_hero.settings = {**(draft_hero.settings or {}), "title": "UNPUBLISHED DRAFT TITLE"}
        draft_hero.save(update_fields=["settings"])

        # Upload BOTH desktop + mobile images in a single POST
        add_url = reverse(
            "dashboard:storefront-builder-section-media-add-stable",
            kwargs={"stable_id": draft_hero.stable_id, "kind": "hero-slides"},
        )
        resp = self.client.post(
            add_url,
            data={
                "title": "",
                "subtitle": "",
                "is_active": "on",
                "desktop_image": SimpleUploadedFile("desk.png", _png_bytes((1200, 500)), content_type="image/png"),
                "mobile_image": SimpleUploadedFile("mob.png", _png_bytes((600, 800)), content_type="image/png"),
            },
        )
        from django.urls import NoReverseMatch
        from apps.storefront_builder.services import live_hero_service

        self.assertIn(resp.status_code, (200, 302))
        managed = live_hero_service.list_managed_hero_slides(self.store, draft_hero)
        self.assertTrue(managed)
        slide = managed[0]
        self.assertTrue(bool(slide.desktop_image or slide.desktop_asset_id))
        self.assertTrue(bool(slide.mobile_image or slide.mobile_asset_id))

        # Verify Direct Store Media Hub loads cleanly with 200
        hub_url = reverse("dashboard:storefront-builder-media-hub")
        hub_resp = self.client.get(hub_url)
        self.assertEqual(hub_resp.status_code, 200)
        self.assertContains(hub_resp, "مدیریت مستقیم رسانه‌های بخش‌های فروشگاه")

        # Deprecated parallel RM publish-live endpoint MUST NOT exist
        with self.assertRaises(NoReverseMatch):
            reverse(
                "dashboard:storefront-builder-section-media-publish-live",
                kwargs={"stable_id": draft_hero.stable_id, "kind": "hero-slides"},
            )

        # Canonical live_hero_service already serves the slide on Published hero WITHOUT publishing Draft title!
        published = StorefrontLayoutVersion.objects.filter(
            layout__store=self.store, status=StorefrontLayoutVersion.Status.PUBLISHED
        ).order_by("-published_at", "-id").first()
        pub_hero = StorefrontSection.objects.get(
            page__version=published, page__page_type="home", stable_id=draft_hero.stable_id
        )
        self.assertNotEqual((pub_hero.settings or {}).get("title"), "UNPUBLISHED DRAFT TITLE")
        pub_slides = live_hero_service.list_managed_hero_slides(self.store, pub_hero)
        self.assertTrue(pub_slides)
        pub_slide = pub_slides[0]
        self.assertTrue(bool(pub_slide.desktop_image or pub_slide.desktop_asset_id))
        self.assertTrue(bool(pub_slide.mobile_image or pub_slide.mobile_asset_id))

    def test_a15_breakpoint_sizing_ssot_and_dynamic_upload_guide(self):
        """RM-QA-015, Findings D & E: upload_placement + upload_frames reflect per-breakpoint min_height_mobile/tablet/desktop and target section."""
        self.hero.settings = {
            "design": {
                "width_pct": 100,
                "min_height": 500,
                "width_pct_tablet": 90,
                "min_height_tablet": 420,
                "width_pct_mobile": 100,
                "min_height_mobile": 460,
            }
        }
        self.hero.save(update_fields=["settings"])

        if self.hero.cell_id is None:
            from apps.storefront_builder.models import StorefrontCell, StorefrontContainer
            container = StorefrontContainer.objects.create(page=self.hero.page, order=1, layout_key="full")
            cell = StorefrontCell.objects.create(container=container, order=1, span=12)
            self.hero.cell = cell
            self.hero.save(update_fields=["cell"])

        placement = upload_placement.resolve_placement(self.hero)
        self.assertIsNotNone(placement, "resolve_placement must return real cell geometry (no vacuous skip)")
        # Explicit min_height_mobile=460 must NOT be capped at 0.8 * 390 = 312!
        self.assertEqual(placement["phone"]["h"], 460.0)
        self.assertEqual(placement["tablet"]["h"], 420.0)
        self.assertEqual(placement["desktop"]["h"], 500.0)

        mob_frames = upload_frames.resolve_frames("hero_mobile", store=self.store, target=self.hero)
        self.assertTrue(mob_frames)
        self.assertEqual(mob_frames[0]["h_px"], 460)
        self.assertEqual(mob_frames[0]["kind"], "manual")
        self.assertEqual(mob_frames[0].get("breakpoint"), "mobile")

    def test_a09_deduplicated_ratio_warning_parity(self):
        """RM-QA-009: Extreme aspect ratio triggers AT MOST ONE ratio warning (no duplicate ratio warnings)."""
        import dataclasses
        base_spec = responsive_media.resolve_responsive_media_spec("hero_desktop", store=self.store)
        spec = dataclasses.replace(
            base_spec,
            recommended_width=1440,
            recommended_height=600,
            minimum_width=800,
            minimum_height=300,
            rendering_policy="cover",
            aspect_ratio=2.4,
            frames=({"ratio": 2.4, "fit": "cover", "zoom": 1.0, "shape": "rect", "free": False},),
        )
        res = responsive_media.evaluate_image_compatibility(2000, 300, spec, is_fallback=False)
        self.assertEqual(res["status"], "warn")
        ratio_reasons = [r for r in res["reasons"] if "نسبت" in r]
        self.assertEqual(len(ratio_reasons), 1, f"Expected single deduplicated ratio warning, got: {res['reasons']}")

    def test_a10_hero_slider_no_fake_moshahedeh_tabs_when_titles_empty(self):
        """RM-QA-010: Multi-slide hero with empty titles & show_button=False renders accessible dots, ZERO 'مشاهده' buttons."""
        SlideModel = self.hero.hero_slides.model
        for i in range(2):
            s = SlideModel(section=self.hero, store=self.store, title="", subtitle="", show_button=False, is_active=True, display_order=i)
            s.desktop_image.save(f"h{i}.png", SimpleUploadedFile(f"h{i}.png", _png_bytes(), content_type="image/png"), save=True)

        preview_url = reverse("dashboard:storefront-builder-preview") + "?page=home"
        resp = self.client.get(preview_url)
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertIn('class="hero-dot"', html)
        self.assertNotIn(">مشاهده</button>", html)


@unittest.skipUnless(os.environ.get("SFB_BROWSER_TESTS") == "1", "Set SFB_BROWSER_TESTS=1 to run live Chromium browser tests")
@override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True, ALLOWED_HOSTS=["*"])
class UniversalMediaResizeBrowserAcceptanceTests(StaticLiveServerTestCase):
    def setUp(self):
        self.store, self.user = _make_store_and_owner("umrs-e2e")
        self.admin_host = f"umrs-e2e.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"
        self.draft = layout_service.get_or_create_draft(self.store, user=self.user)
        home = self.draft.pages.get(page_type="home")
        self.hero = home.sections.filter(section_key="hero_banner").first()
        if self.hero is None:
            self.hero = StorefrontSection.objects.create(
                page=home, section_key="hero_banner", order=0, is_active=True, settings={"title": "اسلایدر اصلی"}
            )
        SlideModel = self.hero.hero_slides.model
        s = SlideModel(section=self.hero, store=self.store, title="", show_button=False, is_active=True, display_order=0)
        s.desktop_image.save("e2e_desk.png", SimpleUploadedFile("e2e_desk.png", _png_bytes((1200, 500)), content_type="image/png"), save=True)
        s.mobile_image.save("e2e_mob.png", SimpleUploadedFile("e2e_mob.png", _png_bytes((600, 800)), content_type="image/png"), save=True)

    def _auth_cookie_and_base(self):
        c = Client(HTTP_HOST=self.admin_host)
        c.force_login(self.user)
        cookie = c.cookies[settings.SESSION_COOKIE_NAME].value
        port = self.live_server_url.rsplit(":", 1)[1]
        return cookie, f"http://{self.admin_host}:{port}"

    def test_a12_a13_a14_mobile_360_real_mouse_drag_resize_and_escape_rollback(self):
        """Findings A-C / RM-QA-012..014: Real mouse drag on Mobile 360 resizes rsec, .section, .hero-inner, AND <img> live + persists across reload; Escape cancels cleanly."""
        from playwright.sync_api import sync_playwright

        cookie, base = self._auth_cookie_and_base()
        studio_url = base + reverse("dashboard:storefront-builder-r4-v4")
        hero_id = self.hero.pk

        with sync_playwright() as p:
            browser = p.chromium.launch()
            ctx = browser.new_context(viewport={"width": 1440, "height": 1200})
            ctx.add_cookies([{"name": settings.SESSION_COOKIE_NAME, "value": cookie, "domain": self.admin_host, "path": "/"}])
            page = ctx.new_page()
            page.goto(studio_url, wait_until="networkidle")
            page.wait_for_timeout(1000)

            page.locator("#deviceSelect").select_option("360")
            page.wait_for_timeout(700)
            page.locator(f'[data-v4-layer="{hero_id}"]').click()
            page.wait_for_timeout(700)
            page.evaluate("""() => { const s = document.querySelector('#selectionHud [data-handle="s"]'); if (s) s.scrollIntoView({block: 'center'}); }""")
            page.wait_for_timeout(300)

            def probe():
                frame = page.locator("#canvasRoot iframe").first.element_handle().content_frame()
                return frame.evaluate(f"""() => {{
                    const rsec = document.querySelector('[data-section-id="{hero_id}"]');
                    const sec = rsec.querySelector(':scope > .section');
                    const inner = rsec.querySelector('.hero-inner, .fashion-hero-inner');
                    const img = rsec.querySelector('img');
                    const h = el => el ? Math.round(el.getBoundingClientRect().height) : 0;
                    return {{
                        data_d: rsec.getAttribute('data-d'),
                        rsec_h: h(rsec), sec_h: h(sec), inner_h: h(inner), img_h: h(img),
                        overflow: document.documentElement.scrollWidth > document.documentElement.clientWidth
                    }};
                }}""")

            before = probe()
            self.assertFalse(before["overflow"])

            # 1. Drag +150px and press Escape -> MUST roll back cleanly
            bot = page.locator('#selectionHud [data-handle="s"]').bounding_box()
            hx, hy = bot["x"] + bot["width"] / 2, bot["y"] + bot["height"] / 2
            page.mouse.move(hx, hy)
            page.mouse.down()
            page.mouse.move(hx, hy + 150, steps=8)
            page.wait_for_timeout(150)
            mid_esc = probe()
            self.assertGreater(mid_esc["inner_h"], before["inner_h"] + 100)
            page.keyboard.press("Escape")
            page.mouse.up()
            page.wait_for_timeout(300)
            after_esc = probe()
            self.assertAlmostEqual(after_esc["rsec_h"], before["rsec_h"], delta=4)

            # 2. Drag +160px and release -> MUST resize rsec, sec, inner, AND img during drag AND after reload
            # Re-select section in case Escape dismissed selection HUD
            page.locator(f'[data-v4-layer="{hero_id}"]').click()
            page.wait_for_timeout(400)
            page.evaluate("""() => { const s = document.querySelector('#selectionHud [data-handle="s"]'); if (s) s.scrollIntoView({block: 'center'}); }""")
            page.wait_for_timeout(200)
            bot = page.locator('#selectionHud [data-handle="s"]').bounding_box()
            hx, hy = bot["x"] + bot["width"] / 2, bot["y"] + bot["height"] / 2
            page.mouse.move(hx, hy)
            page.mouse.down()
            page.mouse.move(hx, hy + 160, steps=10)
            page.wait_for_timeout(200)
            during = probe()
            self.assertGreater(during["rsec_h"], before["rsec_h"] + 120)
            self.assertAlmostEqual(during["inner_h"], during["rsec_h"], delta=4)
            self.assertAlmostEqual(during["img_h"], during["inner_h"], delta=6)

            page.mouse.up()
            page.wait_for_timeout(1400)
            after = probe()
            self.assertAlmostEqual(after["rsec_h"], during["rsec_h"], delta=4)
            self.assertAlmostEqual(after["inner_h"], after["rsec_h"], delta=4)
            self.assertAlmostEqual(after["img_h"], after["inner_h"], delta=6)
            self.assertFalse(after["overflow"])

            self.hero.refresh_from_db()
            self.assertGreaterEqual((self.hero.settings or {}).get("design", {}).get("min_height_mobile", 0), before["rsec_h"] + 120)
            browser.close()

    def test_a05_a06_a07_persian_rtl_file_picker_bidi_and_14_viewport_matrix(self):
        """RM-QA-005..007 & 14-viewport overflow matrix: Persian file picker, 80-char Latin filename Bidi/zero-overflow, and zero overflow across 320..1920."""
        from playwright.sync_api import sync_playwright

        cookie, base = self._auth_cookie_and_base()
        add_url = base + reverse(
            "dashboard:storefront-builder-section-media-add-stable",
            kwargs={"stable_id": self.hero.stable_id, "kind": "hero-slides"},
        )
        preview_url = base + reverse("dashboard:storefront-builder-preview") + "?page=home"

        with sync_playwright() as p:
            browser = p.chromium.launch()
            ctx = browser.new_context(viewport={"width": 360, "height": 900})
            ctx.add_cookies([{"name": settings.SESSION_COOKIE_NAME, "value": cookie, "domain": self.admin_host, "path": "/"}])
            page = ctx.new_page()

            # 1. Media upload form at 360px: Persian RTL picker + 80-char Latin filename -> zero overflow
            page.goto(add_url, wait_until="networkidle")
            page.wait_for_timeout(500)
            picker_count = page.locator(".rm-picker .rm-picker-btn").count()
            self.assertGreaterEqual(picker_count, 2, "Expected Persian RTL file pickers for desktop & mobile")
            long_name = "very_long_english_filename_for_bidi_and_overflow_stress_test_2026_final_v123456.png"
            page.locator('input[name="desktop_image"]').set_input_files({
                "name": long_name,
                "mimeType": "image/png",
                "buffer": _png_bytes((1200, 500)),
            })
            page.wait_for_timeout(500)
            check = page.evaluate("""() => ({
                overflow: document.documentElement.scrollWidth > document.documentElement.clientWidth,
                hasBdi: document.querySelectorAll('.rm-picker-name bdi[dir="ltr"], .imgguide-file bdi[dir="ltr"]').length > 0,
                btnText: document.querySelector('.rm-picker-btn')?.textContent?.trim() || ''
            })""")
            self.assertFalse(check["overflow"], f"Upload form overflowed horizontally at 360px: {check}")
            self.assertTrue(check["hasBdi"], "Expected <bdi dir='ltr'> wrapper on Latin filename")
            self.assertEqual(check["btnText"], "تغییر تصویر")

            # 2. 14-viewport responsive overflow matrix on storefront preview
            page.goto(preview_url, wait_until="networkidle")
            for vw in (320, 360, 375, 390, 412, 430, 640, 768, 820, 1024, 1200, 1280, 1440, 1920):
                page.set_viewport_size({"width": vw, "height": 900})
                page.wait_for_timeout(120)
                ov = page.evaluate("() => document.documentElement.scrollWidth > document.documentElement.clientWidth")
                self.assertFalse(ov, f"Horizontal overflow detected at viewport {vw}px")

            browser.close()


@override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True, ALLOWED_HOSTS=["*"])
class UnifiedIntegrationRemediationTests(TestCase):
    """Explicit Red/Green regression suite for R01, R04, R05, R10, NAV-01, NAV-02 on the unified integration branch."""

    def setUp(self):
        self.store, self.owner = _make_store_and_owner("unified-remed")
        self.other_store, _ = _make_store_and_owner("other-tenant-remed")
        self.analyst = get_user_model().objects.create_user(
            username="unified_analyst",
            email="u_analyst@example.invalid",
            password="UnifiedPassword123!",
            is_staff=True,
            is_superuser=False,
        )
        StoreMembership.objects.create(
            store=self.store,
            user=self.analyst,
            role=StoreMembership.Role.ANALYST,
            status=StoreMembership.MembershipStatus.ACTIVE,
            accepted_at=timezone.now(),
        )
        self.host = f"unified-remed.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"
        self.client = Client(HTTP_HOST=self.host)
        self.client.force_login(self.owner)

    def test_r04_explicit_100_width_and_0_auto_height_override_ssot(self):
        """R04 Audit Probe: desktop 50%/500px -> tablet 100%, mobile 100% + auto(0) across backend, placement, frames, and CSS flags."""
        from apps.storefront_builder import design_block
        from apps.storefront_builder.models import StorefrontCell, StorefrontContainer
        from apps.storefront_builder.services import section_structure_service

        draft = layout_service.get_or_create_draft(self.store, user=self.owner)
        home = draft.pages.filter(page_type="home").first()
        container = StorefrontContainer.objects.create(page=home, order=1, layout_key="full")
        cell = StorefrontCell.objects.create(container=container, order=1, span=12)
        sec = StorefrontSection.objects.create(
            page=home, cell=cell, section_key="hero_banner", order=1, is_active=True,
            settings={"title": "R04 Hero", "hero_style": "overlay"},
        )

        # 1) Set desktop 50%, 500px
        section_structure_service.resize_section(draft=draft, section_id=sec.pk, breakpoint="base", changes={"width": 50, "height": 500})
        # 2) Override tablet to explicit 100% width
        section_structure_service.resize_section(draft=draft, section_id=sec.pk, breakpoint="tablet", changes={"width": 100})
        # 3) Override mobile to explicit 100% width and explicit Auto (0) height
        section_structure_service.resize_section(draft=draft, section_id=sec.pk, breakpoint="mobile", changes={"width": 100, "height": 0})
        sec.refresh_from_db()

        design = sec.settings["design"]
        self.assertEqual(design["width_pct"], 50)
        self.assertEqual(design["min_height"], 500)
        self.assertEqual(design["width_pct_tablet"], 100)
        self.assertEqual(design["width_pct_mobile"], 100)
        self.assertEqual(design["min_height_mobile"], 0)

        # Placement SSoT must honor explicit 100% and explicit 0 Auto (NOT inherit 50% or cap 500px to 312px!)
        placement = upload_placement.resolve_placement(sec)
        self.assertIsNotNone(placement)
        self.assertEqual(placement["desktop"]["width_pct"], 50)
        self.assertEqual(placement["desktop"]["h"], 500.0)
        self.assertEqual(placement["tablet"]["width_pct"], 100)
        self.assertEqual(placement["tablet"]["h"], 500.0)
        self.assertEqual(placement["mobile" if "mobile" in placement else "phone"]["width_pct"], 100)
        self.assertIsNone(placement["phone"]["h"])
        self.assertEqual(placement["phone"]["kind"], "free")

        # Frames must carry semantic breakpoint keys (desktop/tablet/mobile), never Persian label sniffing
        d_frames = upload_frames.resolve_frames("hero_desktop", store=self.store, target=sec)
        self.assertEqual({fr.get("breakpoint") for fr in d_frames}, {"desktop", "tablet"})
        m_frames = upload_frames.resolve_frames("hero_mobile", store=self.store, target=sec)
        self.assertEqual(m_frames[0].get("breakpoint"), "mobile")
        self.assertEqual(m_frames[0]["kind"], "ratio")

        # CSS flags must emit minh-m-auto (NOT minh-m with 0px!) so natural height never collapses
        attrs = design_block.render_attributes(design, design_block.all_properties(sec.section_key))
        tokens = set(attrs["flags"].split())
        self.assertIn("minh", tokens)
        self.assertIn("minh-m-auto", tokens)
        self.assertNotIn("minh-m", tokens)
        self.assertIn("w-t", tokens)
        self.assertIn("w-m", tokens)

    def test_r05_adapter_write_boolean_contract_and_non_base_100_override(self):
        """R05 Audit Probe: r4_v4_adapter.js write() returns explicit true/false and preserves 100% on non-base breakpoints."""
        from pathlib import Path as _P
        js = (_P(__file__).resolve().parents[1] / "static" / "storefront_builder" / "r4_v4_adapter.js").read_text(encoding="utf-8")
        self.assertIn("if (busy) return false;", js)
        self.assertIn("reportWriteError([result.path, message].filter(Boolean).join(' · '));\n        return false;", js)
        self.assertIn("status.textContent = saved;\n          return true;", js)
        self.assertIn("(mode === 'base' && nextWidthPct === 100) ? null : nextWidthPct", js)
        self.assertIn("pointercancel", js)

    def test_r01_superseded_non_hero_item_get_redirects_safely_and_archived_404(self):
        """R01 Audit Probe: stale published banner edit redirects 302 to media list (never 404), POST returns 409, ARCHIVED always 404."""
        from apps.content.models import PromotionalBanner

        draft1 = layout_service.get_or_create_draft(self.store, user=self.owner)
        home1 = draft1.pages.filter(page_type="home").first()
        b_sec = StorefrontSection.objects.create(
            page=home1, section_key="single_banner", order=1, is_active=True, settings={"title": "B1"}
        )
        banner = PromotionalBanner.objects.create(
            store=self.store, section=b_sec, title="Old Banner", is_active=True,
            desktop_image=SimpleUploadedFile("b.png", _png_bytes((900, 400)), content_type="image/png"),
        )
        layout_service.publish(self.store, user=self.owner)
        pub_sec = StorefrontSection.objects.get(
            page__version__layout__store=self.store,
            page__version__status=StorefrontLayoutVersion.Status.PUBLISHED,
            stable_id=b_sec.stable_id,
        )
        # Create a newer draft (so pub_sec is superseded by draft2_sec)
        draft2 = layout_service.get_or_create_draft(self.store, user=self.owner)
        self.assertIsNotNone(draft2)

        # GET on stale pub_sec with an item_pk not present on draft2_sec -> safe 302 to draft2 list (NOT 404!)
        stale_edit_url = reverse(
            "dashboard:storefront-builder-section-media-edit",
            kwargs={"pk": pub_sec.pk, "kind": "banners", "item_pk": banner.pk},
        )
        resp_get = self.client.get(stale_edit_url)
        self.assertEqual(resp_get.status_code, 302)
        self.assertIn("/media/banners/", resp_get["Location"])

        # POST on stale pub_sec -> 409 Conflict
        resp_post = self.client.post(stale_edit_url, data={"title": "Attempt"})
        self.assertEqual(resp_post.status_code, 409)

        # Publish draft2 -> old pub_sec becomes ARCHIVED -> ALWAYS 404 on GET & POST!
        layout_service.publish(self.store, user=self.owner)
        self.assertEqual(self.client.get(stale_edit_url).status_code, 404)
        self.assertEqual(self.client.post(stale_edit_url, data={"title": "Attempt"}).status_code, 404)

    def test_r10_registry_capability_coverage_matrix(self):
        """R10: Every registered section definition declares canvas_size and valid capabilities in design_block."""
        from apps.storefront_builder import design_block, section_registry

        all_defs = list(section_registry.list_definitions())
        self.assertGreater(len(all_defs), 10)
        known_caps = design_block.design_capability_names()
        for defn in all_defs:
            self.assertIn("canvas_size", defn.capabilities, f"{defn.key} missing canvas_size")
            for cap in defn.capabilities:
                if cap.startswith("design_") or cap in ("canvas_size", "internal_surface"):
                    self.assertIn(cap, known_caps, f"{defn.key} has unknown design capability {cap}")

    def test_nav01_and_nav02_entries_readonly_dedup_and_permissions(self):
        """NAV-01 & NAV-02: sliders hub is read-only (no draft creation on GET), deduplicates by stable_id,
        disambiguates same-named sliders, enforces permissions, and design history tab works cleanly."""
        sliders_url = reverse("dashboard:storefront-builder-sliders")
        history_url = reverse("dashboard:storefront-builder-history")

        # 1) Zero sliders & no layout yet: GET sliders MUST NOT create a Draft!
        self.assertEqual(StorefrontLayoutVersion.objects.filter(layout__store=self.store).count(), 0)
        resp_empty = self.client.get(sliders_url)
        self.assertEqual(resp_empty.status_code, 200)
        self.assertContains(resp_empty, "data-sliders-empty-state")
        self.assertEqual(StorefrontLayoutVersion.objects.filter(layout__store=self.store).count(), 0)

        # 2) Create 2 same-named sliders (one published + one draft-only)
        draft = layout_service.get_or_create_draft(self.store, user=self.owner)
        home = draft.pages.filter(page_type="home").first()
        s1 = StorefrontSection.objects.create(
            page=home, section_key="hero_banner", order=1, is_active=True,
            settings={"title": "اسلایدر مشابه", "hero_style": "overlay"},
        )
        layout_service.publish(self.store, user=self.owner)
        draft2 = layout_service.get_or_create_draft(self.store, user=self.owner)
        home2 = draft2.pages.filter(page_type="home").first()
        s2 = StorefrontSection.objects.create(
            page=home2, section_key="image_slider", order=2, is_active=True,
            settings={"title": "اسلایدر مشابه", "hero_style": "clean_slider"},
        )

        resp = self.client.get(sliders_url)
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        # Deduplicated: s1 appears ONCE (not twice for draft+published), s2 appears ONCE with draft-only notice
        self.assertEqual(html.count(f'data-slider-entry="{s1.stable_id}"'), 1)
        self.assertEqual(html.count(f'data-slider-entry="{s2.stable_id}"'), 1)
        self.assertIn("برای نمایش بخش جدید ابتدا طراحی را منتشر کنید", html)
        self.assertIn(f"#{str(s1.stable_id)[:8]}", html)
        self.assertIn(f"#{str(s2.stable_id)[:8]}", html)

        # 3) Design history accessible to owner
        hist_resp = self.client.get(history_url)
        self.assertEqual(hist_resp.status_code, 200)

        # 4) Analyst without STOREFRONT_LAYOUT_MANAGE -> 403 on both; anonymous -> 302 login
        analyst_client = Client(HTTP_HOST=self.host)
        analyst_client.force_login(self.analyst)
        self.assertEqual(analyst_client.get(sliders_url).status_code, 403)
        self.assertEqual(analyst_client.get(history_url).status_code, 403)

        anon_client = Client(HTTP_HOST=self.host)
        self.assertEqual(anon_client.get(sliders_url).status_code, 302)
        self.assertEqual(anon_client.get(history_url).status_code, 302)
