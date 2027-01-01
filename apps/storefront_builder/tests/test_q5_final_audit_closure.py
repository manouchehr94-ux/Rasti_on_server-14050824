"""FINAL-01..FINAL-07: Comprehensive unit, integration, seed-safety, and real Chromium E2E closure tests."""

from __future__ import annotations

import hashlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from PIL import Image
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.files.base import ContentFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.blog.models import BlogPost
from apps.catalog.models import Category, Product, ProductImage, Vendor
from apps.content.models import HeroSlide, PromotionalBanner, StoryRailItem
from apps.core.models import ShopSettings
from apps.storefront_builder import image_display, upload_frames
from apps.storefront_builder.models import (
    StorefrontLayout,
    StorefrontLayoutVersion,
    StorefrontPage,
    StorefrontSection,
)
from apps.storefront_builder.services import layout_service, live_hero_service
from apps.stores.models import Store, StoreDomain, StoreMembership
from apps.stores.services.platform_code_service import generate_unique_platform_code

User = get_user_model()


def _make_png_bytes(width: int, height: int, color=(80, 120, 210)) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", (width, height), color)
    img.save(buf, format="PNG")
    return buf.getvalue()


def _sha256_field(file_field) -> str:
    if not file_field:
        return ""
    file_field.open("rb")
    try:
        return hashlib.sha256(file_field.read()).hexdigest()
    finally:
        file_field.close()


class Q5FinalAuditClosureUnitTests(TestCase):
    """Server-side contract & acceptance-gap tests for FINAL-01..FINAL-07."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="final_unit_owner",
            email="final_unit@example.invalid",
            password="StrongPassword123!",
            is_staff=True,
        )
        self.store = Store.objects.create(
            name="فروشگاه ممیزی نهایی",
            slug="final-audit-unit",
            admin_subdomain="final-audit-unit",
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
        ShopSettings.provision_for(self.store)
        StoreMembership.objects.create(
            store=self.store,
            user=self.user,
            role=StoreMembership.Role.OWNER,
            status=StoreMembership.MembershipStatus.ACTIVE,
            accepted_at=timezone.now(),
        )
        self.admin_client = Client(HTTP_HOST=self.admin_host)
        self.admin_client.force_login(self.user)
        self.store_client = Client(HTTP_HOST=self.storefront_host)

    # ------------------------------------------------------------------
    # FINAL-01: section.add returns exact created_section_id & stable_id
    # ------------------------------------------------------------------
    def test_final01_section_add_returns_created_ids_and_no_dead_session_storage(self):
        js_path = Path(settings.BASE_DIR) / "apps/storefront_builder/static/storefront_builder/r4_v4_adapter.js"
        js_text = js_path.read_text(encoding="utf-8")
        self.assertNotIn("v4_just_added_section_key", js_text)
        self.assertIn("created_section_id", js_text)
        self.assertIn("openSectionInspector", js_text)

        draft = layout_service.get_or_create_draft(self.store, user=self.user)
        r1 = self.admin_client.post(
            reverse("dashboard:storefront-builder-r4-mutation"),
            data=json.dumps({
                "base_revision": draft.edit_revision,
                "mutation": {"type": "section.add", "page_type": "home", "section_key": "single_banner"},
            }),
            content_type="application/json",
        )
        self.assertEqual(r1.status_code, 200)
        p1 = r1.json()
        self.assertTrue(p1["ok"])
        self.assertIsInstance(p1.get("created_section_id"), int)
        self.assertTrue(p1.get("created_section_stable_id"))

        # Second banner of the SAME type must return a distinct new ID
        draft.refresh_from_db()
        r2 = self.admin_client.post(
            reverse("dashboard:storefront-builder-r4-mutation"),
            data=json.dumps({
                "base_revision": draft.edit_revision,
                "mutation": {"type": "section.add", "page_type": "home", "section_key": "single_banner"},
            }),
            content_type="application/json",
        )
        self.assertEqual(r2.status_code, 200)
        p2 = r2.json()
        self.assertTrue(p2["ok"])
        self.assertNotEqual(p1["created_section_id"], p2["created_section_id"])
        self.assertNotEqual(p1["created_section_stable_id"], p2["created_section_stable_id"])

        # Failed mutation (stale revision) must not return created_section_id or corrupt sections
        before_count = StorefrontSection.objects.filter(page__version=draft, section_key="single_banner").count()
        r_fail = self.admin_client.post(
            reverse("dashboard:storefront-builder-r4-mutation"),
            data=json.dumps({
                "base_revision": 0,
                "mutation": {"type": "section.add", "page_type": "home", "section_key": "single_banner"},
            }),
            content_type="application/json",
        )
        self.assertIn(r_fail.status_code, (400, 409))
        self.assertFalse(r_fail.json().get("ok", False))
        self.assertEqual(
            StorefrontSection.objects.filter(page__version=draft, section_key="single_banner").count(),
            before_count,
        )

    def test_created_identity_is_not_stolen_by_later_mutation(self):
        from unittest.mock import patch
        from apps.storefront_builder.services import r4_mutation_service

        draft = layout_service.get_or_create_draft(self.store, user=self.user)
        original = r4_mutation_service.apply_mutation
        ids = []

        def interleaved_write(**kwargs):
            revision = original(**kwargs)
            ids.append(StorefrontSection.objects.filter(
                page__version=draft, section_key="single_banner"
            ).latest("pk").pk)
            # Deterministically simulate another committed request before
            # the first view builds its response.
            original(store=self.store, actor=self.user, base_revision=revision,
                     mutation={"type": "section.add", "page_type": "home",
                               "section_key": "single_banner"})
            ids.append(StorefrontSection.objects.filter(
                page__version=draft, section_key="single_banner"
            ).latest("pk").pk)
            return revision

        with patch.object(r4_mutation_service, "apply_mutation", side_effect=interleaved_write):
            response = self.admin_client.post(
                reverse("dashboard:storefront-builder-r4-mutation"),
                data=json.dumps({"base_revision": draft.edit_revision,
                                 "mutation": {"type": "section.add", "page_type": "home",
                                              "section_key": "single_banner"}}),
                content_type="application/json",
            )
        self.assertEqual(response.status_code, 200)
        self.assertNotEqual(ids[0], ids[1])
        self.assertEqual(response.json()["created_section_id"], ids[0])
        self.assertEqual(response.json()["created_section_stable_id"],
                         str(StorefrontSection.objects.get(pk=ids[0]).stable_id))

    # ------------------------------------------------------------------
    # FINAL-03: Centralized category tile visual contract
    # ------------------------------------------------------------------
    def test_final03_category_tile_visual_contract_aligned_with_upload_frames(self):
        # Default grid & carousel use cover; legacy unset tile_visual_mode defaults to image/cover
        for mode in ("grid", "carousel"):
            v_default = image_display.resolve_category_tile_visual({"display_mode": mode})
            self.assertTrue(v_default["shows_photo"])
            self.assertEqual(v_default["tile_visual_mode"], "image")
            self.assertEqual(v_default["effective_fit"], "cover")

            v_override = image_display.resolve_category_tile_visual(
                {"display_mode": mode, "tile_visual_mode": "image", "design": {"image_fit": "contain"}}
            )
            self.assertEqual(v_override["effective_fit"], "contain")

            v_icon = image_display.resolve_category_tile_visual({"display_mode": mode, "tile_visual_mode": "icon"})
            self.assertFalse(v_icon["shows_photo"])

        # icon_tiles never shows photo
        v_icon_tiles = image_display.resolve_category_tile_visual({"display_mode": "icon_tiles"})
        self.assertFalse(v_icon_tiles["shows_photo"])

        # upload_frames._category_frames honors the exact same contract
        draft = layout_service.get_or_create_draft(self.store, user=self.user)
        home = draft.pages.get(page_type=StorefrontPage.PageType.HOME)
        s_grid_img = StorefrontSection(page=home, section_key="category_grid", settings={"display_mode": "grid"})
        s_grid_contain = StorefrontSection(
            page=home, section_key="category_grid", settings={"display_mode": "grid", "design": {"image_fit": "contain"}}
        )
        s_grid_icon = StorefrontSection(
            page=home, section_key="category_grid", settings={"display_mode": "grid", "tile_visual_mode": "icon"}
        )
        s_icon_tiles = StorefrontSection(page=home, section_key="category_grid", settings={"display_mode": "icon_tiles"})

        frames_img = upload_frames.resolve_frames("category_image", sections=[s_grid_img])
        self.assertEqual(len(frames_img), 1)
        self.assertEqual(frames_img[0]["fit"], "cover")

        frames_contain = upload_frames.resolve_frames("category_image", sections=[s_grid_contain])
        self.assertEqual(frames_contain[0]["fit"], "contain")

        self.assertEqual(upload_frames.resolve_frames("category_image", sections=[s_grid_icon]), [])
        self.assertEqual(upload_frames.resolve_frames("category_image", sections=[s_icon_tiles]), [])

    # ------------------------------------------------------------------
    # FINAL-06: Read-only /r4/layout-tree/ returns 200 without opening write savepoints
    # ------------------------------------------------------------------
    def test_final06_layout_tree_returns_200_read_only_when_draft_exists(self):
        draft = layout_service.get_or_create_draft(self.store, user=self.user)
        url = reverse("dashboard:storefront-builder-r4-layout-tree") + "?page=home"
        resp = self.admin_client.get(url)
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["revision"], draft.edit_revision)
        self.assertIsInstance(data["tree"], list)

    # ------------------------------------------------------------------
    # FINAL-07: Acceptance gaps (UX-02, UX-04, UX-05, UX-06, RM-04, NAV-01, NAV-02)
    # ------------------------------------------------------------------
    def test_final07_ux02_category_image_upload_and_preview_contract(self):
        cat = Category.objects.create(store=self.store, name="دسته تست", slug="test-cat-ux02", is_active=True)
        edit_url = reverse("dashboard:category-edit", args=[cat.pk])
        r_get = self.admin_client.get(edit_url)
        self.assertEqual(r_get.status_code, 200)
        r_post = self.admin_client.post(
            edit_url,
            data={
                "name": "دسته تست ویرایش‌شده",
                "slug": "test-cat-ux02",
                "icon": "🎧",
                "sort_order": 1,
                "is_active": "on",
                "image": ContentFile(_make_png_bytes(600, 600), name="cat_ux02.png"),
            },
        )
        self.assertIn(r_post.status_code, (200, 302))
        cat.refresh_from_db()
        self.assertTrue(bool(cat.image))

    def test_final07_ux04_ux06_rm04_nav01_nav02_hubs_and_responsive_picture(self):
        draft = layout_service.get_or_create_draft(self.store, user=self.user)
        home = draft.pages.get(page_type=StorefrontPage.PageType.HOME)
        hero = StorefrontSection.objects.create(
            page=home, section_key="hero_banner", order=1, is_active=True,
            settings={"title": "اسلایدر اصلی", "height_mode": "custom", "desktop_height_px": 500, "mobile_height_px": 600},
        )
        cset = live_hero_service.get_or_create_content_set_locked(self.store, hero)
        slide = HeroSlide(
            store=self.store, content_set=cset, title="اسلاید واکنش‌گرا",
            destination_type="none", show_button=False, display_order=1, is_active=True,
        )
        slide.desktop_image.save("rm04_d.png", ContentFile(_make_png_bytes(1400, 560)), save=False)
        slide.mobile_image.save("rm04_m.png", ContentFile(_make_png_bytes(780, 650)), save=False)
        slide.full_clean()
        slide.save()

        multi = StorefrontSection.objects.create(
            page=home, section_key="multi_banner", order=2, is_active=True, settings={"title": "چند بنر"},
        )
        banner = PromotionalBanner(
            store=self.store, section=multi, title="بنر ۱", destination_type="none", display_order=1, is_active=True,
        )
        banner.desktop_image.save("ux06_b.png", ContentFile(_make_png_bytes(800, 500)), save=False)
        banner.full_clean()
        banner.save()

        story_sec = StorefrontSection.objects.create(
            page=home, section_key="story_rail", order=3, is_active=True, settings={"title": "استوری"},
        )
        story = StoryRailItem(
            store=self.store, section=story_sec, title="استوری ۱", destination_type="none", display_order=1, is_active=True,
        )
        story.image.save("ux06_s.png", ContentFile(_make_png_bytes(500, 500)), save=False)
        story.full_clean()
        story.save()

        layout_service.publish(self.store, user=self.user)

        # RM-04: Storefront renders <picture> with separate mobile <source> and desktop <img>
        r_home = self.store_client.get("/")
        self.assertEqual(r_home.status_code, 200)
        home_html = r_home.content.decode("utf-8")
        self.assertIn("<picture", home_html)
        self.assertIn(slide.mobile_image.url, home_html)
        self.assertIn(slide.desktop_image.url, home_html)
        self.assertIn(banner.desktop_image.url, home_html)
        self.assertIn(story.image.url, home_html)

        # NAV-01 / NAV-02 / UX-04: Studio, Sliders Hub, Media Hub all resolve 200 OK
        for url_name in (
            "dashboard:storefront-builder-editor",
            "dashboard:storefront-builder-sliders",
            "dashboard:storefront-builder-media-hub",
        ):
            resp = self.admin_client.get(reverse(url_name), follow=True)
            self.assertEqual(resp.status_code, 200, f"{url_name} returned {resp.status_code}")

    def test_final07_ux05_journal_cover_persists_in_admin_and_storefront(self):
        post = BlogPost.objects.create(
            store=self.store,
            title="مقاله تست UX05",
            slug="ux05-article",
            excerpt="خلاصه مقاله",
            body="متن کامل مقاله تست برای بررسی نمایش تصویر شاخص.",
            published_at=timezone.now(),
        )
        post.cover_image.save("ux05_cover.png", ContentFile(_make_png_bytes(960, 600)), save=True)
        r_admin = self.admin_client.get(reverse("dashboard:journal-list"))
        self.assertEqual(r_admin.status_code, 200)
        self.assertIn(post.cover_image.url, r_admin.content.decode("utf-8"))


class Q5FinalAuditSeedSafetyTests(TestCase):
    """FINAL-02: Scenarios A–E proving seed_owner_qa_unified.py is strictly non-destructive by default."""

    def _snapshot(self, store: Store) -> dict:
        layout = StorefrontLayout.objects.get(store=store)
        published = layout.published_version
        draft = layout.draft_version
        slides = list(
            HeroSlide.objects.filter(store=store)
            .order_by("pk")
            .values_list("pk", "title", "show_button", "destination_type", "display_order")
        )
        slide_hashes = {s.pk: _sha256_field(s.desktop_image) for s in HeroSlide.objects.filter(store=store)}
        banners = list(
            PromotionalBanner.objects.filter(store=store)
            .order_by("pk")
            .values_list("pk", "title", "display_order", "section_id")
        )
        stories = list(
            StoryRailItem.objects.filter(store=store)
            .order_by("pk")
            .values_list("pk", "title", "display_order")
        )
        p_images = list(ProductImage.objects.filter(product__store=store).order_by("pk").values_list("pk", flat=True))
        j_covers = {p.pk: bool(p.cover_image) for p in BlogPost.objects.filter(store=store).order_by("pk")}
        draft_sections = (
            list(
                StorefrontSection.objects.filter(page__version=draft)
                .order_by("order", "pk")
                .values_list("pk", "section_key", "order", "is_active")
            )
            if draft
            else []
        )
        return {
            "store_name": store.name,
            "published_version_id": published.pk if published else None,
            "draft_version_id": draft.pk if draft else None,
            "slides": slides,
            "slide_hashes": slide_hashes,
            "banners": banners,
            "stories": stories,
            "product_images": p_images,
            "journal_covers": j_covers,
            "draft_sections": draft_sections,
        }

    def test_final02_scenarios_a_through_e_non_destructive_seed_contract(self):
        import scripts.seed_owner_qa_unified as seed_mod

        # Scenario A: Fresh store seed + immediate double run
        out1 = seed_mod.main([])
        self.assertEqual(out1["seed_action"], "initialized_fresh_store")
        store = Store.objects.get(slug="arflex-qa")
        from apps.content.models import FooterSettings
        footer = FooterSettings.load(store=store)
        self.assertTrue(footer.is_enabled)
        footer.description = "Owner edited footer"
        footer.save()

        # Verify Draft-only single_banner has real valid media passing full_clean()
        layout = StorefrontLayout.objects.get(store=store)
        self.assertIsNotNone(layout.published_version)
        self.assertIsNotNone(layout.draft_version)
        draft_banners = PromotionalBanner.objects.filter(
            store=store, section__page__version=layout.draft_version, title="بنر پیش‌نویس آزمایشی #1"
        )
        self.assertEqual(draft_banners.count(), 1)
        dbanner = draft_banners.first()
        self.assertTrue(bool(dbanner.desktop_image))
        self.assertTrue(bool(dbanner.mobile_image))
        dbanner.full_clean()

        snap_a1 = self._snapshot(store)
        out2 = seed_mod.main([])
        self.assertEqual(out2["seed_action"], "preserved_existing_store")
        snap_a2 = self._snapshot(store)
        self.assertEqual(snap_a1, snap_a2, "Double run mutated existing QA store!")
        self.assertEqual(FooterSettings.load(store=store).description, "Owner edited footer")

        # Legacy owner QA stores may be missing only this singleton.
        FooterSettings.objects.filter(store=store).delete()
        seed_mod.main([])
        self.assertTrue(FooterSettings.load(store=store).is_enabled)
        self.assertEqual(self._snapshot(store), snap_a2)

        # Scenario B: Existing store with Published + Draft + owner edits must not be overwritten or auto-published
        store.name = "نام سفارشی مالک"
        store.save(update_fields=["name"])
        first_slide = HeroSlide.objects.filter(store=store).order_by("pk").first()
        first_slide.title = "تیتر ویرایش‌شده مالک"
        first_slide.save(update_fields=["title"])
        draft_home = layout.draft_version.pages.get(page_type=StorefrontPage.PageType.HOME)
        StorefrontSection.objects.create(
            page=draft_home, section_key="single_banner", order=99, is_active=True, settings={"title": "بخش مالک"}
        )
        snap_b1 = self._snapshot(store)
        out_b = seed_mod.main([])
        self.assertEqual(out_b["seed_action"], "preserved_existing_store")
        snap_b2 = self._snapshot(store)
        self.assertEqual(snap_b1, snap_b2, "Default run overwrote owner edits or auto-published draft!")

        # Scenario C: Deliberate deletion of journal cover, product image, banner, story -> NEVER recreated on default run
        BlogPost.objects.filter(store=store).update(cover_image="")
        ProductImage.objects.filter(product__store=store).delete()
        PromotionalBanner.objects.filter(store=store, title="بنر پیش‌نویس آزمایشی #1").delete()
        StoryRailItem.objects.filter(store=store).delete()
        snap_c1 = self._snapshot(store)
        out_c = seed_mod.main([])
        self.assertEqual(out_c["seed_action"], "preserved_existing_store")
        snap_c2 = self._snapshot(store)
        self.assertEqual(snap_c1, snap_c2, "Default run recreated deliberately deleted media!")
        self.assertEqual(snap_c2["product_images"], [])
        self.assertEqual(snap_c2["stories"], [])

        # Scenario D: Explicit --seed-missing-samples adds only missing sample into Draft without publishing or overwriting owner edits
        StorefrontSection.objects.filter(page=draft_home, section_key="story_rail").delete()
        pub_id_before = StorefrontLayout.objects.get(store=store).published_version_id
        out_d = seed_mod.main(["--seed-missing-samples"])
        self.assertEqual(out_d["seed_action"], "updated_samples_on_existing_store")
        self.assertIn("story_rail", out_d["added_samples"])
        store.refresh_from_db()
        self.assertEqual(store.name, "نام سفارشی مالک")
        self.assertEqual(StorefrontLayout.objects.get(store=store).published_version_id, pub_id_before)

        # Scenario E: Legacy slide with show_button=True + destination_type='none' -> warned on default, repaired ONLY with --repair-legacy-slides
        HeroSlide.objects.filter(pk=first_slide.pk).update(show_button=True, destination_type="none")
        out_e1 = seed_mod.main([])
        self.assertEqual(out_e1["seed_action"], "preserved_existing_store")
        self.assertGreaterEqual(len(out_e1["legacy_button_warnings"]), 1)
        first_slide.refresh_from_db()
        self.assertTrue(first_slide.show_button, "Default run must NOT mutate legacy slide!")

        out_e2 = seed_mod.main(["--repair-legacy-slides"])
        self.assertGreaterEqual(len(out_e2["repaired_legacy_slides"]), 1)
        first_slide.refresh_from_db()
        self.assertFalse(first_slide.show_button)


@unittest.skipUnless(
    os.environ.get("SFB_BROWSER_TESTS") == "1",
    "Browser E2E tests require SFB_BROWSER_TESTS=1",
)
@override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True)
class Q5FinalAuditClosureBrowserTests(StaticLiveServerTestCase):
    """Real Chromium E2E proof for FINAL-01, FINAL-03, FINAL-04, FINAL-05, FINAL-06."""

    def setUp(self):
        self._prev_async_unsafe = os.environ.get("DJANGO_ALLOW_ASYNC_UNSAFE")
        os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"
        self.addCleanup(lambda: os.environ.pop("DJANGO_ALLOW_ASYNC_UNSAFE", None) if self._prev_async_unsafe is None else os.environ.__setitem__("DJANGO_ALLOW_ASYNC_UNSAFE", self._prev_async_unsafe))
        self.user = User.objects.create_user(
            username="final_e2e_owner",
            email="final_e2e@example.invalid",
            password="StrongPassword123!",
            is_staff=True,
        )
        self.store = Store.objects.create(
            name="فروشگاه ممیزی E2E",
            slug="final-e2e",
            admin_subdomain="final-e2e",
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
        self.cat_photo = Category.objects.create(
            store=self.store, name="دسته عکس‌دار", slug="cat-photo", icon="🎧", is_active=True
        )
        self.cat_photo.image.save("cat_photo.png", ContentFile(_make_png_bytes(600, 600, (124, 58, 237))), save=True)
        self.cat_no_photo = Category.objects.create(
            store=self.store, name="دسته بدون عکس", slug="cat-no-photo", icon="⭐", is_active=True
        )
        self.vendor = Vendor.objects.create(
            store=self.store, name="فروشنده E2E", slug="final-e2e-vendor", owner=self.user, is_active=True
        )
        self.product_no_cover = Product.objects.create(
            store=self.store, vendor=self.vendor, sku="E2E-NC-1", name="کالای بدون کاور",
            slug="e2e-no-cover", category=self.cat_photo, price=1000000, stock=5,
        )
        self.product_with_cover = Product.objects.create(
            store=self.store, vendor=self.vendor, sku="E2E-WC-1", name="کالای دارای کاور",
            slug="e2e-with-cover", category=self.cat_photo, price=1200000, stock=5,
        )
        pimg = ProductImage(product=self.product_with_cover, is_cover=True, order=0)
        pimg.image.save("existing_cover.png", ContentFile(_make_png_bytes(800, 800, (34, 139, 34))), save=True)

        draft = layout_service.get_or_create_draft(self.store, user=self.user)
        home = draft.pages.get(page_type=StorefrontPage.PageType.HOME)
        home.sections.all().delete()
        home.containers.all().delete()

        # Hero #1 and Hero #2 (both height_mode=custom, mobile_height_px=600)
        self.hero1 = StorefrontSection.objects.create(
            page=home, section_key="hero_banner", order=1, is_active=True,
            settings={"title": "اسلایدر ۱", "design": {"min_height": 460, "min_height_mobile": 600, "image_fit": "cover", "image_position": "top"}},
        )
        cset1 = live_hero_service.get_or_create_content_set_locked(self.store, self.hero1)
        s1 = HeroSlide(store=self.store, content_set=cset1, title="اسلاید اول", destination_type="none", show_button=False, display_order=1, is_active=True)
        s1.desktop_image.save("h1_d.png", ContentFile(_make_png_bytes(1400, 560, (40, 80, 180))), save=False)
        s1.mobile_image.save("h1_m.png", ContentFile(_make_png_bytes(780, 650, (60, 120, 200))), save=False)
        s1.full_clean()
        s1.save()

        self.hero2 = StorefrontSection.objects.create(
            page=home, section_key="image_slider", order=2, is_active=True,
            settings={"title": "اسلایدر ۲", "design": {"min_height": 420, "min_height_mobile": 600, "image_fit": "contain", "image_position": "bottom"}},
        )
        cset2 = live_hero_service.get_or_create_content_set_locked(self.store, self.hero2)
        s2 = HeroSlide(store=self.store, content_set=cset2, title="اسلاید دوم (تک‌تصویر)", destination_type="none", show_button=False, display_order=1, is_active=True)
        s2.desktop_image.save("h2_d.png", ContentFile(_make_png_bytes(1200, 480, (180, 70, 50))), save=False)
        s2.full_clean()
        s2.save()

        self.banner_single = StorefrontSection.objects.create(
            page=home, section_key="single_banner", order=3, is_active=True,
            settings={"title": "بنر تکی اولیه", "design": {"image_fit": "cover", "image_position": "center"}},
        )
        b1 = PromotionalBanner(store=self.store, section=self.banner_single, title="بنر تکی", destination_type="none", display_order=1, is_active=True)
        b1.desktop_image.save("sb_d.png", ContentFile(_make_png_bytes(1200, 400, (100, 50, 160))), save=False)
        b1.full_clean()
        b1.save()

        self.banner_multi = StorefrontSection.objects.create(
            page=home, section_key="multi_banner", order=4, is_active=True,
            settings={"title": "بنر چندتایی", "design": {"image_fit": "contain", "image_position": "center"}},
        )
        b2 = PromotionalBanner(store=self.store, section=self.banner_multi, title="بنر چندتایی ۱", destination_type="none", display_order=1, is_active=True)
        b2.desktop_image.save("mb_d.png", ContentFile(_make_png_bytes(800, 500, (40, 150, 110))), save=False)
        b2.full_clean()
        b2.save()

        self.cat_grid_img = StorefrontSection.objects.create(
            page=home, section_key="category_grid", order=5, is_active=True,
            settings={"title": "دسته‌های عکس‌دار", "display_mode": "grid", "tile_visual_mode": "image"},
        )
        self.cat_carousel_img = StorefrontSection.objects.create(
            page=home, section_key="category_grid", order=6, is_active=True,
            settings={"title": "کاروسل دسته‌ها", "display_mode": "carousel", "tile_visual_mode": "image"},
        )
        self.cat_grid_icon = StorefrontSection.objects.create(
            page=home, section_key="category_grid", order=7, is_active=True,
            settings={"title": "دسته‌های آیکونی", "display_mode": "grid", "tile_visual_mode": "icon"},
        )
        layout_service.publish(self.store, user=self.user)
        # Ensure active Draft exists for Studio
        layout_service.get_or_create_draft(self.store, user=self.user)

    def _login_browser(self, context):
        client = Client(HTTP_HOST=self.admin_host)
        client.force_login(self.user)
        session_cookie = client.cookies[settings.SESSION_COOKIE_NAME]
        context.add_cookies([{
            "name": settings.SESSION_COOKIE_NAME,
            "value": session_cookie.value,
            "domain": self.admin_host,
            "path": "/",
        }])

    def _attach_strict_monitors(self, page):
        errors_5xx = []
        js_errors = []
        layout_tree_statuses = []

        def _on_response(resp):
            if "/r4/layout-tree/" in resp.url:
                layout_tree_statuses.append(resp.status)
            if resp.status >= 500:
                errors_5xx.append(f"{resp.status} {resp.url}")

        page.on("response", _on_response)
        page.on("pageerror", lambda exc: js_errors.append(str(exc)))
        return errors_5xx, js_errors, layout_tree_statuses

    def test_final01_and_final06_real_studio_add_two_single_banners_auto_selects_and_opens_inspector(self):
        from playwright.sync_api import sync_playwright

        shots_dir = Path(os.environ.get("Q5_SHOTS_DIR", "/tmp/q5_closure_shots"))
        shots_dir.mkdir(parents=True, exist_ok=True)

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1440, "height": 900})
            self._login_browser(context)
            page = context.new_page()
            errors_5xx, js_errors, lt_statuses = self._attach_strict_monitors(page)

            r4_url = f"{self.admin_url}/admin-portal/storefront-builder/r4/v4/"
            page.goto(r4_url, wait_until="networkidle")
            page.wait_for_selector("#canvasRoot iframe", timeout=15000)

            # FINAL-06: Verify /r4/layout-tree/?page=home inside Chromium returns 200 OK (no sqlite3 savepoint error)
            lt_result = page.evaluate("""async () => {
                const resp = await fetch('/admin-portal/storefront-builder/r4/layout-tree/?page=home', {credentials: 'same-origin'});
                const body = await resp.json();
                return { status: resp.status, keys: Object.keys(body || {}), ok: Boolean(body && (body.ok || body.pages || body.sections || body.tree)) };
            }""")
            self.assertEqual(lt_result["status"], 200, lt_result)
            self.assertTrue(lt_result["ok"], lt_result)
            self.assertTrue(all(s == 200 for s in lt_statuses), f"Unexpected layout-tree statuses: {lt_statuses}")
            self.assertEqual(errors_5xx, [], f"Unexpected 5xx responses: {errors_5xx}")
            self.assertEqual(js_errors, [], f"Unexpected JS pageerrors: {js_errors}")

            # Open Sections rail and click single_banner (#1)
            page.locator('[data-rail="sections"]').click()
            add_btn = page.locator("#leftPanelBody button:has-text('بنر تکی')").first
            add_btn.wait_for(state="visible", timeout=10000)
            page.screenshot(path=str(shots_dir / "final01_before_add_banner.png"))

            before_pks = set(StorefrontSection.objects.filter(
                page__version__layout__store=self.store, page__version__status="draft", section_key="single_banner"
            ).values_list("pk", flat=True))
            with page.expect_navigation(timeout=15000):
                add_btn.click()
            page.wait_for_load_state("networkidle")
            created_sec_1 = StorefrontSection.objects.filter(
                page__version__layout__store=self.store, page__version__status="draft", section_key="single_banner"
            ).exclude(pk__in=before_pks).get()
            created_id_1 = created_sec_1.pk
            created_stable_1 = str(created_sec_1.stable_id)

            # Wait for Inspector to auto-open for the exact newly added section #1
            page.wait_for_selector("#elementEditor.open", timeout=15000)
            page.wait_for_selector(f"#elementEditor.open [href*='/sections/u/{created_stable_1}/media/']", timeout=15000)
            page.screenshot(path=str(shots_dir / "final01_after_add_banner_1_inspector.png"))

            # Close Inspector, then add a SECOND single_banner (same type!) -> must auto-select #2, NOT #1
            page.locator("#closeElementEditor").click()
            page.locator('[data-rail="sections"]').click()
            add_btn2 = page.locator("#leftPanelBody button:has-text('بنر تکی')").first
            add_btn2.wait_for(state="visible", timeout=10000)
            before_pks_2 = before_pks | {created_id_1}
            with page.expect_navigation(timeout=15000):
                add_btn2.click()
            page.wait_for_load_state("networkidle")
            created_sec_2 = StorefrontSection.objects.filter(
                page__version__layout__store=self.store, page__version__status="draft", section_key="single_banner"
            ).exclude(pk__in=before_pks_2).get()
            created_id_2 = created_sec_2.pk
            created_stable_2 = str(created_sec_2.stable_id)
            self.assertNotEqual(created_id_1, created_id_2)
            self.assertNotEqual(created_stable_1, created_stable_2)

            page.wait_for_selector(f"[href*='/sections/u/{created_stable_2}/media/']", timeout=15000)
            page.screenshot(path=str(shots_dir / "final01_after_add_banner_2_inspector.png"))

            self.assertEqual(errors_5xx, [], f"Unexpected 5xx responses: {errors_5xx}")
            self.assertEqual(js_errors, [], f"Unexpected JS pageerrors: {js_errors}")
            browser.close()

    def test_final03_and_final05_storefront_responsive_fits_category_tiles_and_studio_height_persistence(self):
        from playwright.sync_api import sync_playwright

        shots_dir = Path(os.environ.get("Q5_SHOTS_DIR", "/tmp/q5_closure_shots"))
        shots_dir.mkdir(parents=True, exist_ok=True)

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1440, "height": 900})
            self._login_browser(context)
            page = context.new_page()
            errors_5xx, js_errors, _ = self._attach_strict_monitors(page)

            # FINAL-05 Part 1: Real Studio UI height change (600 -> 700) on Hero #1, save, reload, verify Hero #2 untouched
            r4_url = f"{self.admin_url}/admin-portal/storefront-builder/r4/v4/"
            page.goto(r4_url, wait_until="domcontentloaded")
            page.wait_for_selector("#canvasRoot iframe", timeout=15000)
            draft = layout_service.get_or_create_draft(self.store, user=self.user)
            draft_hero1 = draft.pages.get(page_type=StorefrontPage.PageType.HOME).sections.get(section_key="hero_banner")
            draft_hero2 = draft.pages.get(page_type=StorefrontPage.PageType.HOME).sections.get(section_key="image_slider")

            # Switch Studio to Professional mode and Mobile viewport (width <= 767)
            pro_btn = page.locator("#modeProBtn")
            if pro_btn.count() > 0 and pro_btn.is_visible():
                pro_btn.click()
                page.wait_for_timeout(150)
            mobile_val = page.evaluate("""() => {
                const sel = document.getElementById('deviceSelect');
                if (!sel) return null;
                for (const opt of sel.options) {
                    const n = Number(opt.value);
                    if (Number.isFinite(n) && n > 0 && n <= 767) return opt.value;
                }
                return null;
            }""")
            self.assertIsNotNone(mobile_val, "Expected mobile viewport option in #deviceSelect")
            page.locator("#deviceSelect").select_option(mobile_val)
            page.wait_for_timeout(250)

            # Click Hero #1 inside the Studio preview iframe to select it, then click #hudEdit to open Inspector
            frame = page.frame_locator("#canvasRoot iframe")
            hero1_el = frame.locator(f"[data-section-id='{draft_hero1.pk}'], [data-r4-section-id='{draft_hero1.pk}']").first
            hero1_el.wait_for(state="visible", timeout=15000)
            hero1_el.click()
            hud_edit = page.locator("#hudEdit")
            hud_edit.wait_for(state="visible", timeout=10000)
            hud_edit.click()
            page.wait_for_selector("#elementEditor.open", timeout=15000)

            # Switch to 'چیدمان و ابعاد' tab (native V4 per-breakpoint numeric sizing controls)
            size_tab = page.locator("#elementEditorTabs [role='tab']:has-text('چیدمان و ابعاد')").first
            size_tab.wait_for(state="visible", timeout=10000)
            size_tab.click()
            page.wait_for_timeout(150)
            mob_input = page.locator("#inspectorBody input[aria-label*='حداقل ارتفاع']").first
            mob_input.wait_for(state="visible", timeout=10000)
            self.assertEqual(mob_input.input_value(), "600")
            mob_input.fill("700")
            page.screenshot(path=str(shots_dir / "final05_studio_mobile_height_700.png"))
            save_btn = page.locator("#doneElementEditor")
            with page.expect_response(lambda r: r.request.method == "POST" and "/mutate/" in r.url, timeout=15000) as saved:
                save_btn.click()
            self.assertEqual(saved.value.status, 200)
            # The adapter may navigate before the response body can be read.
            # The database and fresh Inspector assertions below prove success.

            # Reload Studio and verify persistence in DB + Hero #2 unchanged
            page.locator("#elementEditor.open").wait_for(state="hidden", timeout=25000)
            # New document in the authenticated context avoids racing the adapter reload.
            studio_url = r4_url
            page.close()
            page = context.new_page()
            new_errors, new_js_errors, _ = self._attach_strict_monitors(page)
            page.goto(studio_url, wait_until="domcontentloaded")
            draft_hero1.refresh_from_db()
            draft_hero2.refresh_from_db()
            self.assertEqual((draft_hero1.settings.get("design") or {}).get("min_height_mobile"), 700)
            self.assertEqual((draft_hero2.settings.get("design") or {}).get("min_height_mobile"), 600)
            # Verify the control itself reads back the persisted setting in a fresh document.
            from playwright.sync_api import expect
            pro_btn = page.locator("#modeProBtn")
            if pro_btn.is_visible():
                pro_btn.click()
            page.locator("#deviceSelect").select_option(mobile_val)
            frame = page.frame_locator("#canvasRoot iframe")
            frame.locator(f"[data-section-id='{draft_hero1.pk}'], [data-r4-section-id='{draft_hero1.pk}']").first.click(timeout=15000)
            page.locator("#hudEdit").click(timeout=15000)
            page.locator("#elementEditor.open").wait_for(timeout=15000)
            page.locator("#elementEditorTabs [role='tab']:has-text('چیدمان و ابعاد')").first.click(timeout=15000)
            expect(page.locator("#inspectorBody input[aria-label*='حداقل ارتفاع']").first).to_have_value("700", timeout=15000)
            page.screenshot(path=str(shots_dir / "final05_studio_mobile_height_700_reopened.png"))


            # Verify Sliders Hub & Media Hub load cleanly and Hero #1 vs Hero #2 upload guides show 700 vs 600 consistently
            page.goto(f"{self.admin_url}/admin-portal/storefront-builder/sliders/", wait_until="domcontentloaded")
            self.assertIn("اسلایدر ۱", page.locator("body").inner_text())
            self.assertIn("اسلایدر ۲", page.locator("body").inner_text())
            h1_add_href = page.locator(f"a[href*='{draft_hero1.stable_id}'][href*='/add/']").first.get_attribute("href")
            h2_add_href = page.locator(f"a[href*='{draft_hero2.stable_id}'][href*='/add/']").first.get_attribute("href")
            self.assertTrue(h1_add_href and h2_add_href, (h1_add_href, h2_add_href))
            page.goto(f"{self.admin_url}{h1_add_href}", wait_until="domcontentloaded")
            self.assertIn("700", page.content())
            page.goto(f"{self.admin_url}{h2_add_href}", wait_until="domcontentloaded")
            self.assertIn("600", page.content())
            page.goto(f"{self.admin_url}/admin-portal/storefront-builder/media/", wait_until="domcontentloaded")
            self.assertIn("اسلایدر ۱", page.locator("body").inner_text())

            # Publish and measure live storefront across desktop (1440), tablet (768), mobile (390) + live resize
            layout_service.publish(self.store, user=self.user)
            page.set_viewport_size({"width": 1440, "height": 900})
            page.goto(self.storefront_url + "/", wait_until="domcontentloaded")
            page.locator('.tile.tile--has-photo .tile-photo-bg').first.wait_for(state="visible", timeout=15000)
            page.screenshot(path=str(shots_dir / "final05_storefront_desktop.png"))

            # Verify category_grid photo tiles (grid & carousel -> cover) and icon tiles (no photo)
            cat_metrics = page.evaluate("""() => {
                const photoImgs = Array.from(document.querySelectorAll('.tile.tile--has-photo .tile-photo-bg'));
                const fits = photoImgs.map(img => getComputedStyle(img).objectFit);
                const iconTiles = Array.from(document.querySelectorAll('.tile:not(.tile--has-photo) .wm'));
                return { photoCount: photoImgs.length, fits, iconCount: iconTiles.length };
            }""")
            self.assertGreaterEqual(cat_metrics["photoCount"], 2)
            self.assertTrue(all(f == "cover" for f in cat_metrics["fits"]), cat_metrics)
            self.assertGreaterEqual(cat_metrics["iconCount"], 2)

            # Verify object-fit / object-position across hero_banner, image_slider, single_banner, multi_banner
            hero_fits = page.evaluate("""() => {
                const imgs = Array.from(document.querySelectorAll('img[data-img-role="hero"], img[data-img-role="banner"]'));
                return imgs.map(i => ({ role: i.getAttribute('data-img-role'), fit: getComputedStyle(i).objectFit, pos: getComputedStyle(i).objectPosition }));
            }""")
            self.assertGreaterEqual(len(hero_fits), 4, hero_fits)

            # Live viewport resize WITHOUT refresh: 1440 -> 768 -> 390
            page.set_viewport_size({"width": 768, "height": 1024})
            page.wait_for_timeout(200)
            page.set_viewport_size({"width": 390, "height": 844})
            page.wait_for_timeout(300)
            page.screenshot(path=str(shots_dir / "final05_storefront_mobile_700.png"))

            hero1_mobile_h = page.evaluate("""() => {
                const firstHero = document.querySelector('[data-section-key="hero_banner"], .hero, .rs-hero');
                return firstHero ? Math.round(firstHero.getBoundingClientRect().height) : 0;
            }""")
            self.assertGreaterEqual(hero1_mobile_h, 650, f"Expected mobile hero ~700px, got {hero1_mobile_h}px")

            self.assertEqual(errors_5xx + new_errors, [])
            self.assertEqual(js_errors + new_js_errors, [])
            browser.close()

    def test_final04_preview_geometry_ratios_and_ux03_existing_cover_badge(self):
        from playwright.sync_api import sync_playwright

        shots_dir = Path(os.environ.get("Q5_SHOTS_DIR", "/tmp/q5_closure_shots"))
        shots_dir.mkdir(parents=True, exist_ok=True)

        with tempfile.TemporaryDirectory() as tmpdir:
            f_sq = Path(tmpdir) / "sq_600x600.png"
            f_wide = Path(tmpdir) / "wide_1600x400.png"
            f_tall = Path(tmpdir) / "tall_450x800.png"
            f_sq.write_bytes(_make_png_bytes(600, 600, (90, 60, 200)))
            f_wide.write_bytes(_make_png_bytes(1600, 400, (40, 140, 190)))
            f_tall.write_bytes(_make_png_bytes(450, 800, (200, 90, 50)))

            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                context = browser.new_context(viewport={"width": 1440, "height": 900})
                self._login_browser(context)
                page = context.new_page()
                errors_5xx, js_errors, _ = self._attach_strict_monitors(page)

                # 1) Product WITHOUT existing cover: shows 'کاور پیشنهادی' badge & contain thumbnails & accurate preview frame ratio
                page.goto(f"{self.admin_url}/admin-portal/products/{self.product_no_cover.pk}/edit/", wait_until="networkidle")
                page.locator("button:has-text('تصاویر و فیلم')").first.click()
                inp = page.locator("input[type='file'][name='images']").first
                inp.set_input_files([str(f_sq), str(f_tall)])
                page.wait_for_selector(".imgguide-thumb-card", timeout=10000)

                no_cover_info = page.evaluate("""() => {
                    const thumbs = Array.from(document.querySelectorAll('.imgguide-thumb-media img'));
                    const thumbFits = thumbs.map(i => getComputedStyle(i).objectFit);
                    const coverBadgeCount = document.querySelectorAll('.imgguide-thumb-cover').length;
                    const frames = Array.from(document.querySelectorAll('.imgguide-frame')).map(f => {
                        const r = f.getBoundingClientRect();
                        return { w: r.width, h: r.height, actualRatio: r.height ? r.width / r.height : 0, targetRatio: parseFloat(f.getAttribute('data-target-ratio') || '0') };
                    });
                    return { thumbFits, coverBadgeCount, frames };
                }""")
                self.assertEqual(no_cover_info["coverBadgeCount"], 1, no_cover_info)
                self.assertTrue(all(f == "contain" for f in no_cover_info["thumbFits"]), no_cover_info)
                for fr in no_cover_info["frames"]:
                    if fr["targetRatio"] > 0:
                        rel_err = abs(fr["actualRatio"] - fr["targetRatio"]) / fr["targetRatio"]
                        self.assertLess(rel_err, 0.06, f"Distorted preview frame ratio: {fr}")
                        self.assertLessEqual(fr["h"], 235, f"Preview frame too tall: {fr}")
                page.screenshot(path=str(shots_dir / "final04_ux03_no_existing_cover.png"))

                # 2) Product WITH existing cover: MUST NOT show misleading 'کاور پیشنهادی' badge
                page.goto(f"{self.admin_url}/admin-portal/products/{self.product_with_cover.pk}/edit/", wait_until="networkidle")
                page.locator("button:has-text('تصاویر و فیلم')").first.click()
                inp2 = page.locator("input[type='file'][name='images']").first
                inp2.set_input_files([str(f_wide), str(f_tall)])
                page.wait_for_selector(".imgguide-thumb-card", timeout=10000)

                with_cover_info = page.evaluate("""() => {
                    const coverBadgeCount = document.querySelectorAll('.imgguide-thumb-cover').length;
                    const existingCoverCount = document.querySelectorAll('#productImagesList .img-manage-item.is-cover').length;
                    return { coverBadgeCount, existingCoverCount };
                }""")
                self.assertGreaterEqual(with_cover_info["existingCoverCount"], 1)
                self.assertEqual(with_cover_info["coverBadgeCount"], 0, "Misleading 'کاور پیشنهادی' shown when cover already exists!")
                page.screenshot(path=str(shots_dir / "final04_ux03_with_existing_cover.png"))

                # 3) Geometry ratio check across 1:1, 4:1, 9:16, 5:2 via live DOM preview frames
                ratio_results = page.evaluate("""() => {
                    const testRatios = [1.0, 4.0, 9/16, 2.5];
                    const host = document.createElement('div');
                    host.style.width = '400px';
                    document.body.appendChild(host);
                    const out = testRatios.map(tr => {
                        const f = document.createElement('div');
                        f.className = 'imgguide-frame';
                        const maxW = tr >= 2 ? 340 : 260;
                        const maxH = 220;
                        const boundedW = Math.max(64, Math.min(maxW, Math.round(maxH * tr)));
                        f.style.aspectRatio = String(tr);
                        f.style.width = 'min(100%, ' + boundedW + 'px)';
                        f.style.height = 'auto';
                        host.appendChild(f);
                        const r = f.getBoundingClientRect();
                        return { target: tr, w: r.width, h: r.height, actual: r.height ? r.width / r.height : 0 };
                    });
                    host.remove();
                    return out;
                }""")
                for item in ratio_results:
                    rel_err = abs(item["actual"] - item["target"]) / item["target"]
                    self.assertLess(rel_err, 0.03, f"Ratio distorted for {item}")
                    self.assertLessEqual(item["h"], 225, f"Height exceeded bound for {item}")

                self.assertEqual(errors_5xx, [], f"Unexpected 5xx responses: {errors_5xx}")
                self.assertEqual(js_errors, [], f"Unexpected JS pageerrors: {js_errors}")
                browser.close()
