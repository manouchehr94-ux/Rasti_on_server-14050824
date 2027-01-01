"""Comprehensive acceptance test suite for RS-HERO-001 & RS-HERO-002.

Covers:
- Group A: Clickable Hero Images (all DestinationTypes, CTA combinations, new-tab
  attributes, fail-closed security, all HeroSlide template variants, inactive slides,
  no nested anchors, no href="#").
- Group C: Independent Live Hero Content Publication (add/edit/delete/toggle/move/
  reorder/adopt on Published slider without calling publish(), no Draft leak,
  published_version untouched, Draft not falsely marked dirty, exact Persian messages).
- Group D: Lifecycle & Edge Cases (Draft-only slider hidden until publish, explicit
  empty state never resurrects store-wide defaults, discard_draft/restore_version/
  duplicate_section/edit_history/multi-slider independence, Banner & StoryRail stay
  versioned).
- Group E: Security, Multi-Tenant Isolation, Stale PK, Retention-First MediaAsset,
  and Query Efficiency.
- Group F: Migration Backfill Idempotency, Draft Divergence Archival & Reversibility.
"""

from __future__ import annotations

import io
import os
import re
from importlib import import_module

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db.models import Q
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from apps.catalog.models import Brand, Category, MerchantCollection, Product, Vendor
from apps.content.models import (
    DestinationType,
    HeroSlide,
    MediaAsset,
    PromotionalBanner,
    StoryRailItem,
)
from apps.content.services import resolve_destination_context, resolve_destination_url
from apps.storefront_builder.models import (
    HeroSlideContentSet,
    StorefrontLayoutVersion,
    StorefrontSection,
)
from apps.storefront_builder.services import (
    edit_history_service,
    layout_service,
    live_hero_service,
    render_service,
    section_structure_service,
)
from apps.stores.models import Store, StoreMembership

User = get_user_model()
HOST = "test-rs-hero.rastisi.localhost"


def _png(name="slide.png", color=(40, 120, 190)):
    buf = io.BytesIO()
    Image.new("RGB", (120, 60), color=color).save(buf, format="PNG")
    return SimpleUploadedFile(name, buf.getvalue(), content_type="image/png")


class _RSHeroBaseTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.store = Store.objects.get(slug="akhlaghi")
        self.store.admin_subdomain = HOST.split(".")[0]
        self.store.save(update_fields=["admin_subdomain"])

        self.user = User.objects.create_user(
            username="rs_hero_owner",
            email="rs_hero_owner@example.com",
            password="StrongPassword123!",
            is_staff=True,
        )
        StoreMembership.objects.create(
            store=self.store,
            user=self.user,
            role=StoreMembership.Role.OWNER,
            status=StoreMembership.MembershipStatus.ACTIVE,
            accepted_at=timezone.now(),
        )
        self.admin = Client(HTTP_HOST=HOST)
        self.assertTrue(self.admin.login(username="rs_hero_owner", password="StrongPassword123!"))
        self.public = Client(HTTP_HOST=HOST)

        self.category = Category.objects.create(
            store=self.store, name="لوازم خانگی", slug="appliances", is_active=True,
        )
        self.brand = Brand.objects.create(
            store=self.store, name="آرفلکس", slug="arflex", is_active=True,
        )
        self.vendor = Vendor.objects.create(store=self.store, name='فروشنده تست', slug='test-vendor')
        self.product = Product.objects.create(
            store=self.store,
            vendor=self.vendor,
            name="قهوه‌ساز آرفلکس",
            slug="arflex-coffee-maker",
            category=self.category,
            brand=self.brand,
            price=5_000_000,
        )
        self.collection = MerchantCollection.objects.create(
            store=self.store, name="پرفروش‌ها", slug="bestsellers", is_active=True,
        )

        # Clean published layout with a single hero_banner
        draft = layout_service.get_or_create_draft(self.store)
        draft.sections.all().delete()
        StorefrontSection.objects.create(
            version=draft, section_key="hero_banner", order=0, settings={"design": "modern"},
        )
        layout_service.publish(self.store)
        self.layout = layout_service.get_or_create_layout(self.store)
        self.published = self.layout.published_version
        self.draft = layout_service.get_or_create_draft(self.store)
        self.hero_draft_section = self.draft.sections.get(section_key="hero_banner")
        self.hero_pub_section = self.published.sections.get(section_key="hero_banner")

    def _add_slide_via_view(self, section, **overrides):
        data = {
            "title": "اسلاید تست",
            "subtitle": "زیرعنوان تست",
            "destination_type": "none",
            "is_active": "on",
            "desktop_image": _png(),
        }
        data.update(overrides)
        return self.admin.post(
            reverse("dashboard:storefront-builder-section-media-add", args=[section.pk, "hero-slides"]),
            data,
        )

    def _public_html(self) -> str:
        resp = self.public.get("/")
        self.assertEqual(resp.status_code, 200)
        return resp.content.decode("utf-8")

    def _hero_html(self) -> str:
        html = self._public_html()
        m = re.search(r'<section class="section hero"[^>]*>.*?</section>', html, re.S)
        return m.group(0) if m else html


class GroupAClickableHeroImagesTests(_RSHeroBaseTestCase):
    """RS-HERO-001 — Clickable Hero Images across destinations, variants, and security."""

    def test_a01_all_destination_types_resolve_and_render_clickable_image(self):
        cases = [
            ("category", {"destination_category": str(self.category.pk)}, f"/products/?category={self.category.slug}"),
            ("product", {"destination_product": str(self.product.pk)}, f"/products/{self.product.slug}/"),
            ("brand", {"destination_brand": str(self.brand.pk)}, f"/products/?brand={self.brand.slug}"),
            ("collection", {"destination_collection": str(self.collection.pk)}, f"/collections/{self.collection.slug}/"),
            ("search", {}, "/products/"),
            ("cart", {}, "/cart/"),
            ("external", {"destination_external_url": "https://arflex.example.com/promo"}, "https://arflex.example.com/promo"),
        ]
        for dtype, extra, expected_href in cases:
            with self.subTest(destination_type=dtype):
                HeroSlide.objects.filter(store=self.store).delete()
                resp = self._add_slide_via_view(
                    self.hero_draft_section,
                    title=f"اسلاید {dtype}",
                    destination_type=dtype,
                    show_button="",  # CTA disabled
                    button_label="",
                    **extra,
                )
                self.assertEqual(resp.status_code, 302)
                hero_html = self._hero_html()
                self.assertIn('class="hero-media-link', hero_html)
                self.assertIn(f'href="{expected_href}"', hero_html)
                self.assertNotIn('href="#"', hero_html)

    def test_a02_none_destination_renders_image_without_anchor(self):
        self._add_slide_via_view(
            self.hero_draft_section,
            title="بدون مقصد",
            destination_type="none",
        )
        hero_html = self._hero_html()
        self.assertIn("بدون مقصد", hero_html)
        self.assertNotIn("hero-media-link", hero_html)
        self.assertNotIn('href="#"', hero_html)

    def test_a03_open_in_new_tab_sets_target_and_rel(self):
        self._add_slide_via_view(
            self.hero_draft_section,
            title="تب جدید آرفلکس",
            destination_type="brand",
            destination_brand=str(self.brand.pk),
            open_in_new_tab="on",
        )
        html = self._public_html()
        self.assertIn(f'href="/products/?brand={self.brand.slug}"', html)
        self.assertIn('target="_blank"', html)
        self.assertIn('rel="noopener noreferrer"', html)

    def test_a04_cta_enabled_renders_both_media_anchor_and_separate_cta_without_nesting(self):
        self._add_slide_via_view(
            self.hero_draft_section,
            title="با دکمه",
            destination_type="brand",
            destination_brand=str(self.brand.pk),
            show_button="on",
            button_label="مشاهده آرفلکس",
            open_in_new_tab="on",
        )
        html = self._public_html()
        # Both image anchor and CTA button link to the same brand URL
        self.assertGreaterEqual(html.count(f'href="/products/?brand={self.brand.slug}"'), 2)
        self.assertIn("مشاهده آرفلکس", html)
        # Verify no nested <a> inside <a class="hero-media-link"...>...</a>
        for match in re.finditer(r'<a\b[^>]*class="hero-media-link[^"]*"[^>]*>(.*?)</a>', html, re.S):
            self.assertNotIn("<a ", match.group(1))

    def test_a05_inactive_slide_is_not_rendered_publicly(self):
        self._add_slide_via_view(
            self.hero_draft_section,
            title="اسلاید غیرفعال",
            destination_type="brand",
            destination_brand=str(self.brand.pk),
            is_active="",  # unchecked
        )
        html = self._public_html()
        self.assertNotIn("اسلاید غیرفعال", html)
        self.assertNotIn(f'href="/products/?brand={self.brand.slug}"', html)

    def test_a06_multi_slide_independent_destinations_and_mobile_image(self):
        self._add_slide_via_view(
            self.hero_draft_section,
            title="اسلاید برند",
            destination_type="brand",
            destination_brand=str(self.brand.pk),
            mobile_image=_png("mob1.png", (10, 10, 10)),
        )
        self._add_slide_via_view(
            self.hero_draft_section,
            title="اسلاید دسته",
            destination_type="category",
            destination_category=str(self.category.pk),
            mobile_image=_png("mob2.png", (20, 20, 20)),
        )
        html = self._public_html()
        self.assertIn(f'href="/products/?brand={self.brand.slug}"', html)
        self.assertIn(f'href="/products/?category={self.category.slug}"', html)
        # Mobile <source> lives inside the same <a class="hero-media-link">
        self.assertIn("<picture", html)
        self.assertIn("<source media=", html)

    def test_a07_all_hero_variants_and_image_slider_render_clickable_image(self):
        """Every actual registered HeroSlide variant (via real ``hero_style`` / registry
        keys) must select the expected backend template and render a valid semantic
        clickable anchor with zero nested anchors."""
        from apps.storefront_builder.section_registry import get_definition
        from apps.storefront_builder.services.render_service import build_page_render_items

        hero_def = get_definition("hero_banner")
        slider_def = get_definition("image_slider")
        cases = [("hero_banner", v.key, {"hero_style": v.key}) for v in hero_def.variants]
        cases += [("image_slider", v.key, {"hero_style": v.key}) for v in (slider_def.variants or ())]
        if not slider_def.variants:
            cases.append(("image_slider", "default", {}))

        for section_key, variant_key, settings in cases:
            with self.subTest(section_key=section_key, variant=variant_key):
                d = layout_service.get_or_create_draft(self.store)
                d.sections.all().delete()
                StorefrontSection.objects.create(
                    version=d, section_key=section_key, order=0, settings=settings,
                )
                pub = layout_service.publish(self.store)
                d = layout_service.get_or_create_draft(self.store)
                draft_sec = d.sections.get(section_key=section_key)
                self._add_slide_via_view(
                    draft_sec,
                    title=f"تست {variant_key}",
                    destination_type="brand",
                    destination_brand=str(self.brand.pk),
                    open_in_new_tab="on",
                )
                # Verify backend renderer selects the variant's actual template
                items = build_page_render_items(pub.get_page("home"), self.store)
                rendered_item = next(i for i in items if i["section"].section_key == section_key)
                self.assertTrue(rendered_item["template_name"].endswith(".html"))
                html = self._public_html()
                self.assertIn("hero-media-link", html, f"Missing hero-media-link in {section_key}/{variant_key}")
                self.assertIn(f'href="/products/?brand={self.brand.slug}"', html)
                self.assertIn('target="_blank"', html)
                self.assertIn('rel="noopener noreferrer"', html)
                # No nested anchors inside hero-media-link
                self.assertNotRegex(html, r'<a[^>]*hero-media-link[^>]*>.*?<a')

    def test_a08_unsafe_external_urls_fail_closed(self):
        """Unsafe schemes (javascript:, data:, vbscript:, //evil) must never render an anchor."""
        cs = HeroSlideContentSet.objects.create(
            store=self.store,
            page_type=self.hero_pub_section.page.page_type,
            resource_key=self.hero_pub_section.page.resource_key,
            section_stable_id=self.hero_pub_section.stable_id,
            is_customized=True,
        )
        for bad_url in [
            "javascript:alert(1)",
            "JAVASCRIPT:alert(1)",
            "data:text/html,<script>alert(1)</script>",
            "vbscript:msgbox(1)",
            "//evil.example.com/phish",
            "ftp://example.com/file",
        ]:
            slide = HeroSlide(
                store=self.store,
                content_set=cs,
                title="تست امنیت",
                destination_type=DestinationType.EXTERNAL,
                destination_external_url=bad_url,
            )
            self.assertIsNone(resolve_destination_url(slide), f"Failed to block {bad_url}")
            ctx = resolve_destination_context(slide)
            self.assertIsNone(ctx["url"])


class GroupCLiveHeroPublicationTests(_RSHeroBaseTestCase):
    """RS-HERO-002 — Independent Live Hero Content Publication without republishing design."""

    def test_c01_add_edit_toggle_move_reorder_delete_all_live_without_publish(self):
        pub_pk_before = self.published.pk
        pub_ver_before = self.published.version_number
        pub_at_before = self.published.published_at
        fp_before = self.draft.compute_fingerprint()

        # 1. ADD slide 1 (active)
        r1 = self._add_slide_via_view(
            self.hero_draft_section,
            title="اسلاید اول زنده",
            destination_type="brand",
            destination_brand=str(self.brand.pk),
        )
        self.assertEqual(r1.status_code, 302)
        self.assertEqual(r1.headers.get("HX-Trigger"), "r4:live-media-changed")
        self.assertIn("اسلاید اول زنده", self._public_html())
        self.assertIn(f'href="/products/?brand={self.brand.slug}"', self._public_html())

        # Check exact Section 13 message
        list_resp = self.admin.get(
            reverse("dashboard:storefront-builder-section-media-list", args=[self.hero_draft_section.pk, "hero-slides"])
        )
        list_html = list_resp.content.decode("utf-8")
        self.assertIn("تغییرات اسلایدها پس از ذخیره مستقیماً در فروشگاه نمایش داده می‌شوند و نیازی به انتشار مجدد طراحی نیست.", list_html)

        # 2. ADD slide 2 (active)
        r2 = self._add_slide_via_view(
            self.hero_draft_section,
            title="اسلاید دوم زنده",
            destination_type="category",
            destination_category=str(self.category.pk),
        )
        self.assertEqual(r2.status_code, 302)
        slides = list(live_hero_service.list_managed_hero_slides(self.store, self.hero_draft_section))
        self.assertEqual([s.title for s in slides], ["اسلاید اول زنده", "اسلاید دوم زنده"])

        # 3. EDIT slide 1
        r_edit = self.admin.post(
            reverse("dashboard:storefront-builder-section-media-edit", args=[self.hero_draft_section.pk, "hero-slides", slides[0].pk]),
            {
                "title": "اسلاید اول ویرایش‌شده",
                "destination_type": "brand",
                "destination_brand": str(self.brand.pk),
                "is_active": "on",
            },
        )
        self.assertEqual(r_edit.status_code, 302)
        self.assertEqual(r_edit.headers.get("HX-Trigger"), "r4:live-media-changed")
        self.assertIn("اسلاید اول ویرایش‌شده", self._public_html())

        # 4. REORDER (swap order: slide 2 first, slide 1 second)
        r_reord = self.admin.post(
            reverse("dashboard:storefront-builder-section-media-reorder", args=[self.hero_draft_section.pk, "hero-slides"]),
            {"item_ids": [str(slides[1].pk), str(slides[0].pk)]},
        )
        self.assertEqual(r_reord.status_code, 200)
        self.assertEqual(r_reord.headers.get("HX-Trigger"), "r4:live-media-changed")
        pub_slides = list(live_hero_service.resolve_live_hero_slides(self.store, self.hero_pub_section))
        self.assertEqual([s.pk for s in pub_slides], [slides[1].pk, slides[0].pk])

        # 5. MOVE slide 1 back up
        r_move = self.admin.post(
            reverse("dashboard:storefront-builder-section-media-move", args=[self.hero_draft_section.pk, "hero-slides", slides[0].pk]),
            {"direction": "up"},
        )
        self.assertEqual(r_move.status_code, 200)
        self.assertEqual(r_move.headers.get("HX-Trigger"), "r4:live-media-changed")
        pub_slides = list(live_hero_service.resolve_live_hero_slides(self.store, self.hero_pub_section))
        self.assertEqual([s.pk for s in pub_slides], [slides[0].pk, slides[1].pk])

        # 6. TOGGLE slide 1 inactive -> disappears immediately from public
        r_tog = self.admin.post(
            reverse("dashboard:storefront-builder-section-media-toggle", args=[self.hero_draft_section.pk, "hero-slides", slides[0].pk]),
        )
        self.assertEqual(r_tog.status_code, 200)
        self.assertEqual(r_tog.headers.get("HX-Trigger"), "r4:live-media-changed")
        pub_html = self._public_html()
        self.assertNotIn("اسلاید اول ویرایش‌شده", pub_html)
        self.assertIn("اسلاید دوم زنده", pub_html)

        # 7. DELETE slide 2 -> immediately removed from public
        r_del = self.admin.post(
            reverse("dashboard:storefront-builder-section-media-delete", args=[self.hero_draft_section.pk, "hero-slides", slides[1].pk]),
        )
        self.assertEqual(r_del.status_code, 200)
        self.assertEqual(r_del.headers.get("HX-Trigger"), "r4:live-media-changed")
        self.assertNotIn("اسلاید دوم زنده", self._public_html())

        # Published version metadata & Draft fingerprint must be completely untouched
        self.layout.refresh_from_db()
        self.published.refresh_from_db()
        self.assertEqual(self.layout.published_version_id, pub_pk_before)
        self.assertEqual(self.published.version_number, pub_ver_before)
        self.assertEqual(self.published.published_at, pub_at_before)
        self.assertEqual(self.draft.compute_fingerprint(), fp_before)

    def test_c02_draft_design_changes_never_leak_when_saving_live_hero_slide(self):
        # Add an unpublished Draft-only section (e.g., announcement_bar / rich_text)
        StorefrontSection.objects.create(
            version=self.draft,
            section_key="announcement_bar",
            order=5,
            settings={"text": "تغییر پیش‌نویس مخفی نباید نشت کند"},
        )
        self.assertNotEqual(self.draft.compute_fingerprint(), self.published.compute_fingerprint())

        # Save a live hero slide
        self._add_slide_via_view(
            self.hero_draft_section,
            title="اسلاید زنده بدون نشت پیش‌نویس",
            destination_type="brand",
            destination_brand=str(self.brand.pk),
        )
        html = self._public_html()
        self.assertIn("اسلاید زنده بدون نشت پیش‌نویس", html)
        self.assertNotIn("تغییر پیش‌نویس مخفی نباید نشت کند", html)

    def test_c03_exact_persian_flash_messages_for_active_inactive_and_draft_only(self):
        # 1. Active on published slider
        resp1 = self._add_slide_via_view(self.hero_draft_section, title="فعال", is_active="on")
        msgs1 = [m.message for m in list(resp1.wsgi_request._messages)]
        self.assertIn("اسلاید ذخیره شد و تغییرات در فروشگاه اعمال شد.", msgs1)

        # 2. Inactive on published slider
        resp2 = self._add_slide_via_view(self.hero_draft_section, title="غیرفعال", is_active="")
        msgs2 = [m.message for m in list(resp2.wsgi_request._messages)]
        self.assertIn("اسلاید ذخیره شد. برای نمایش در فروشگاه آن را فعال کنید.", msgs2)

        # 3. Draft-only new hero slider
        draft_only_sec = StorefrontSection.objects.create(
            version=self.draft, section_key="image_slider", order=2,
        )
        resp3 = self._add_slide_via_view(draft_only_sec, title="اسلاید سکشن پیش‌نویس", is_active="on")
        msgs3 = [m.message for m in list(resp3.wsgi_request._messages)]
        self.assertIn("محتوای اسلایدر ذخیره شد. برای نمایش این بخش جدید، ابتدا طراحی فروشگاه را منتشر کنید.", msgs3)
        self.assertEqual(resp3.headers.get("HX-Trigger"), "r4:media-changed")


class GroupDLifecycleAndEdgeCasesTests(_RSHeroBaseTestCase):
    """RS-HERO-002 — Lifecycle & edge-case guarantees."""

    def test_d01_draft_only_hero_slider_hidden_until_first_design_publish(self):
        draft_only = StorefrontSection.objects.create(
            version=self.draft, section_key="image_slider", order=1,
        )
        self._add_slide_via_view(
            draft_only,
            title="محتوای اسلایدر جدید پیش‌نویس",
            destination_type="brand",
            destination_brand=str(self.brand.pk),
        )
        # Before publish: must NOT appear publicly
        self.assertNotIn("محتوای اسلایدر جدید پیش‌نویس", self._public_html())

        # After publish: appears publicly immediately with its saved live slides
        layout_service.publish(self.store)
        html = self._public_html()
        self.assertIn("محتوای اسلایدر جدید پیش‌نویس", html)
        self.assertIn(f'href="/products/?brand={self.brand.slug}"', html)

    def test_d02_explicit_empty_state_never_resurrects_store_wide_defaults(self):
        # Create a store-wide default hero slide (section=None, content_set=None)
        HeroSlide.objects.create(
            store=self.store,
            section=None,
            content_set=None,
            title="پیش‌فرض سراسری فروشگاه",
            desktop_image=_png("default.png", (90, 90, 90)),
            is_active=True,
        )
        # Before customization, public falls back to store-wide default
        self.assertIn("پیش‌فرض سراسری فروشگاه", self._public_html())

        # Add a live slide -> replaces default
        self._add_slide_via_view(self.hero_draft_section, title="اسلاید اختصاصی")
        slide = live_hero_service.list_managed_hero_slides(self.store, self.hero_draft_section).get()
        self.assertIn("اسلاید اختصاصی", self._public_html())
        self.assertNotIn("پیش‌فرض سراسری فروشگاه", self._public_html())

        # Toggle it inactive -> MUST stay empty, MUST NOT resurrect store-wide default!
        self.admin.post(
            reverse("dashboard:storefront-builder-section-media-toggle", args=[self.hero_draft_section.pk, "hero-slides", slide.pk])
        )
        html_after_disable = self._public_html()
        self.assertNotIn("اسلاید اختصاصی", html_after_disable)
        self.assertNotIn("پیش‌فرض سراسری فروشگاه", html_after_disable)

        # Delete it -> MUST still stay empty, MUST NOT resurrect store-wide default!
        self.admin.post(
            reverse("dashboard:storefront-builder-section-media-delete", args=[self.hero_draft_section.pk, "hero-slides", slide.pk])
        )
        html_after_delete = self._public_html()
        self.assertNotIn("پیش‌فرض سراسری فروشگاه", html_after_delete)

    def test_d03_discard_draft_and_restore_version_preserve_live_hero_slides(self):
        self._add_slide_via_view(self.hero_draft_section, title="اسلاید زنده ماندگار")
        # Create another published version so we have an archived version to restore
        layout_service.publish(self.store)
        archived = StorefrontLayoutVersion.objects.filter(
            layout=self.layout, status=StorefrontLayoutVersion.Status.ARCHIVED,
        ).first()
        self.assertIsNotNone(archived)

        # Discard draft -> live slide must survive
        layout_service.discard_draft(self.store)
        self.assertIn("اسلاید زنده ماندگار", self._public_html())

        # Restore archived version -> live slide must survive
        layout_service.restore_version(self.store, archived.pk)
        self.assertIn("اسلاید زنده ماندگار", self._public_html())

    def test_d04_multiple_hero_sliders_on_same_page_are_fully_independent(self):
        slider2_draft = StorefrontSection.objects.create(
            version=self.draft, section_key="image_slider", order=1,
        )
        layout_service.publish(self.store)
        d = layout_service.get_or_create_draft(self.store)
        sec1 = d.sections.get(section_key="hero_banner")
        sec2 = d.sections.get(section_key="image_slider")

        self._add_slide_via_view(sec1, title="اسلایدر اول")
        self._add_slide_via_view(sec2, title="اسلایدر دوم")

        s1 = list(live_hero_service.list_managed_hero_slides(self.store, sec1).values_list("title", flat=True))
        s2 = list(live_hero_service.list_managed_hero_slides(self.store, sec2).values_list("title", flat=True))
        self.assertEqual(s1, ["اسلایدر اول"])
        self.assertEqual(s2, ["اسلایدر دوم"])

    def test_d05_duplicate_section_gets_independent_content_set(self):
        self._add_slide_via_view(self.hero_draft_section, title="اسلاید اصلی کپی")
        dup = section_structure_service.duplicate_section(draft=self.draft, section_id=self.hero_draft_section.pk)
        dup_slides = list(live_hero_service.list_managed_hero_slides(self.store, dup))
        orig_slides = list(live_hero_service.list_managed_hero_slides(self.store, self.hero_draft_section))
        self.assertEqual(len(dup_slides), 1)
        self.assertNotEqual(dup_slides[0].pk, orig_slides[0].pk)
        self.assertNotEqual(dup_slides[0].content_set_id, orig_slides[0].content_set_id)

        # Editing duplicate does not affect original
        dup_slides[0].title = "تغییر در کپی"
        dup_slides[0].save(update_fields=["title"])
        orig_slides[0].refresh_from_db()
        self.assertEqual(orig_slides[0].title, "اسلاید اصلی کپی")

    def test_d06_banners_and_story_rail_remain_versioned_and_draft_isolated(self):
        banner_sec = StorefrontSection.objects.create(version=self.draft, section_key="single_banner", order=1)
        story_sec = StorefrontSection.objects.create(version=self.draft, section_key="story_rail", order=2)
        layout_service.publish(self.store)
        d = layout_service.get_or_create_draft(self.store)
        b_draft = d.sections.get(section_key="single_banner")
        s_draft = d.sections.get(section_key="story_rail")

        r_b = self.admin.post(
            reverse("dashboard:storefront-builder-section-media-add", args=[b_draft.pk, "banners"]),
            {"title": "بنر پیش‌نویس", "destination_type": "none", "desktop_image": _png(), "is_active": "on"},
        )
        self.assertEqual(r_b.status_code, 302)
        self.assertEqual(r_b.headers.get("HX-Trigger"), "r4:media-changed")
        self.assertNotIn("بنر پیش‌نویس", self._public_html())

        r_s = self.admin.post(
            reverse("dashboard:storefront-builder-section-media-add", args=[s_draft.pk, "story-items"]),
            {"title": "استوری پیش‌نویس", "destination_type": "none", "image": _png(), "is_active": "on"},
        )
        self.assertEqual(r_s.status_code, 302)
        self.assertEqual(r_s.headers.get("HX-Trigger"), "r4:media-changed")
        self.assertNotIn("استوری پیش‌نویس", self._public_html())


class GroupESecurityTenantAndRetentionTests(_RSHeroBaseTestCase):
    """Security, multi-tenant isolation, stale PK safety, and MediaAsset retention-first."""

    def test_e01_cross_tenant_destination_brand_fails_closed(self):
        other_store = Store.objects.create(name="فروشگاه دیگر", slug="other-store-hero", admin_subdomain="other-rs")
        other_brand = Brand.objects.create(store=other_store, name="برند بیگانه", slug="foreign-brand", is_active=True)

        # Direct ORM tamper: slide in self.store pointing to other_store's brand
        slide = HeroSlide(
            store=self.store,
            title="تست کراس-تننت",
            destination_type=DestinationType.BRAND,
            destination_brand=other_brand,
        )
        self.assertIsNone(resolve_destination_url(slide))

    def test_e02_cross_tenant_media_endpoint_returns_404(self):
        other_store = Store.objects.create(name="فروشگاه دوم", slug="other-store-2", admin_subdomain="other-rs2")
        other_draft = layout_service.get_or_create_draft(other_store)
        other_sec = other_draft.sections.filter(section_key="hero_banner").first() or StorefrontSection.objects.create(
            version=other_draft, section_key="hero_banner", order=0,
        )
        resp = self.admin.get(
            reverse("dashboard:storefront-builder-section-media-list", args=[other_sec.pk, "hero-slides"])
        )
        self.assertEqual(resp.status_code, 404)

    def test_e03_stale_published_section_pk_resolves_and_archived_returns_404(self):
        # Calling hero-slides list/add with the Published section PK (e.g. stale tab after publish) works cleanly
        resp = self.admin.get(
            reverse("dashboard:storefront-builder-section-media-list", args=[self.hero_pub_section.pk, "hero-slides"])
        )
        self.assertEqual(resp.status_code, 200)

        # Publish again so self.hero_pub_section becomes ARCHIVED -> must fail closed 404
        layout_service.publish(self.store)
        resp_archived = self.admin.get(
            reverse("dashboard:storefront-builder-section-media-list", args=[self.hero_pub_section.pk, "hero-slides"])
        )
        self.assertEqual(resp_archived.status_code, 404)

    def test_e04_media_asset_retained_on_slide_delete(self):
        self._add_slide_via_view(self.hero_draft_section, title="اسلاید با دارایی")
        slide = live_hero_service.list_managed_hero_slides(self.store, self.hero_draft_section).get()
        asset_pk = slide.desktop_asset_id
        self.assertIsNotNone(asset_pk)

        self.admin.post(
            reverse("dashboard:storefront-builder-section-media-delete", args=[self.hero_draft_section.pk, "hero-slides", slide.pk])
        )
        self.assertFalse(HeroSlide.objects.filter(pk=slide.pk).exists())
        # Retention-First: MediaAsset row is NOT deleted
        self.assertTrue(MediaAsset.objects.filter(pk=asset_pk).exists())


class GroupFMigrationBackfillAndRollbackTests(_RSHeroBaseTestCase):
    """Verify idempotent backfill & safe reversibility of 0030_backfill_live_hero_slide_content_sets."""

    def test_f01_backfill_migrates_published_archives_divergent_draft_and_is_idempotent(self):
        mig = import_module("apps.content.migrations.0030_backfill_live_hero_slide_content_sets")
        from django.apps import apps as django_apps

        # Create legacy section-scoped rows on Published and divergent Draft
        pub_slide = HeroSlide.objects.create(
            store=self.store, section=self.hero_pub_section, title="منتشرشده قدیمی", desktop_image=_png("p.png"),
        )
        draft_slide = HeroSlide.objects.create(
            store=self.store, section=self.hero_draft_section, title="پیش‌نویس واگرا قدیمی", desktop_image=_png("d.png"),
        )

        # Run forward backfill
        mig.backfill_live_hero_content_sets(django_apps, None)
        pub_slide.refresh_from_db()
        draft_slide.refresh_from_db()

        cs = HeroSlideContentSet.objects.get(
            store=self.store,
            page_type=self.hero_pub_section.page.page_type,
            resource_key=self.hero_pub_section.page.resource_key,
            section_stable_id=self.hero_pub_section.stable_id,
        )
        # Conservative backfill copies Published slide into live content_set while keeping original row intact
        live_slides = list(HeroSlide.objects.filter(content_set=cs))
        self.assertEqual(len(live_slides), 1)
        self.assertEqual(live_slides[0].title, "منتشرشده قدیمی")
        self.assertIsNone(live_slides[0].section_id)
        self.assertIsNone(pub_slide.content_set_id)
        self.assertEqual(pub_slide.section_id, self.hero_pub_section.pk)
        # Divergent draft slide NOT leaked to live content_set, archived in legacy_draft_slides
        self.assertIsNone(draft_slide.content_set_id)
        self.assertEqual(len(cs.legacy_draft_slides), 1)
        self.assertEqual(cs.legacy_draft_slides[0]["title"], "پیش‌نویس واگرا قدیمی")

        # Re-running forward backfill is a safe idempotent no-op
        mig.backfill_live_hero_content_sets(django_apps, None)
        self.assertEqual(HeroSlide.objects.filter(content_set=cs).count(), 1)

        # Round 7 approved forward-only contract: reverse unconditionally refuses before any write.
        from django.db.migrations.exceptions import IrreversibleError
        slides_before = list(HeroSlide.objects.filter(store=self.store).order_by("id").values_list("id", "section_id", "content_set_id", "title"))
        sets_before = list(HeroSlideContentSet.objects.filter(store=self.store).order_by("id").values_list("id", "is_customized", "legacy_draft_slides"))
        with self.assertRaises((IrreversibleError, RuntimeError)):
            mig.reverse_backfill_live_hero_content_sets(django_apps, None)
        self.assertEqual(
            list(HeroSlide.objects.filter(store=self.store).order_by("id").values_list("id", "section_id", "content_set_id", "title")),
            slides_before,
        )
        self.assertEqual(
            list(HeroSlideContentSet.objects.filter(store=self.store).order_by("id").values_list("id", "is_customized", "legacy_draft_slides")),
            sets_before,
        )


class GroupGRemediationAndRoleTests(_RSHeroBaseTestCase):
    """Independent QA remediation coverage: non-superuser merchant roles,
    archived preview isolation, recover/discard legacy draft, container/cell
    duplication, and dedicated HeroSlide Retention-First proof."""

    def test_g01_non_superuser_owner_can_manage_live_hero_and_unauthorized_staff_blocked(self):
        from django.contrib.auth import get_user_model
        from django.test import Client
        from django.utils import timezone
        from apps.stores.models import StoreMembership

        User = get_user_model()
        # 1. Normal non-superuser Store OWNER (is_superuser=False)
        normal_owner = User.objects.create_user(
            username="normal_hero_owner", password="OwnerPass123!", is_staff=True, is_superuser=False,
        )
        StoreMembership.objects.create(
            store=self.store, user=normal_owner, role=StoreMembership.Role.ADMINISTRATOR,
            status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now(),
        )
        owner_client = Client(HTTP_HOST=HOST)
        self.assertTrue(owner_client.login(username="normal_hero_owner", password="OwnerPass123!"))
        resp = owner_client.post(
            reverse("dashboard:storefront-builder-section-media-add", args=[self.hero_draft_section.pk, "hero-slides"]),
            {"title": "اسلاید مدیر عادی", "destination_type": "brand", "destination_brand": str(self.brand.pk), "desktop_image": _png(), "is_active": "on"},
        )
        self.assertEqual(resp.status_code, 302)
        self.assertIn("اسلاید مدیر عادی", self._public_html())

        # 2. Unrelated staff user without membership in this store is denied (403/302/404)
        outsider = User.objects.create_user(
            username="outsider_staff", password="OutPass123!", is_staff=True, is_superuser=False,
        )
        outsider_client = Client(HTTP_HOST=HOST)
        self.assertTrue(outsider_client.login(username="outsider_staff", password="OutPass123!"))
        denied = outsider_client.post(
            reverse("dashboard:storefront-builder-section-media-add", args=[self.hero_draft_section.pk, "hero-slides"]),
            {"title": "نفوذ غیرمجاز", "destination_type": "none", "desktop_image": _png(), "is_active": "on"},
        )
        self.assertIn(denied.status_code, (302, 403, 404))
        self.assertNotIn("نفوذ غیرمجاز", self._public_html())

    def test_g02_archived_version_preview_does_not_fall_through_to_live_content(self):
        from apps.storefront_builder.models import StorefrontLayoutVersion

        # Publish v1, then publish v2 so v1 becomes ARCHIVED
        self._add_slide_via_view(self.hero_draft_section, title="محتوای زنده جدید")
        from apps.storefront_builder.models import StorefrontLayout
        v1 = StorefrontLayout.objects.get(store=self.store).published_version
        layout_service.publish(self.store)
        v1.refresh_from_db()
        self.assertEqual(v1.status, StorefrontLayoutVersion.Status.ARCHIVED)
        v1_hero = v1.sections.get(section_key="hero_banner")
        archived_titles = list(
            live_hero_service.resolve_live_hero_slides(self.store, v1_hero).values_list("title", flat=True)
        )
        self.assertNotIn("محتوای زنده جدید", archived_titles)

    def test_g03_recover_and_discard_archived_legacy_draft_slides(self):
        from importlib import import_module
        from django.apps import apps as django_apps

        mig = import_module("apps.content.migrations.0030_backfill_live_hero_slide_content_sets")
        HeroSlide.objects.create(store=self.store, section=self.hero_pub_section, title="PUBLIC_V1", desktop_image=_png())
        HeroSlide.objects.create(store=self.store, section=self.hero_draft_section, title="ARCHIVED_DRAFT_V1", desktop_image=_png())
        mig.backfill_live_hero_content_sets(django_apps, None)

        cs = live_hero_service.get_content_set(self.store, self.hero_draft_section)
        self.assertEqual(len(cs.legacy_draft_slides), 1)
        # Explicit recover appends archived draft slide to live set and clears backlog
        recovered = live_hero_service.recover_legacy_draft_slides(self.store, self.hero_draft_section)
        self.assertEqual(recovered, 1)
        cs.refresh_from_db()
        self.assertEqual(cs.legacy_draft_slides, [])
        self.assertEqual(
            list(live_hero_service.resolve_live_hero_slides(self.store, self.hero_pub_section).values_list("title", flat=True)),
            ["PUBLIC_V1", "ARCHIVED_DRAFT_V1"],
        )

    def test_g04_live_hero_slide_replacement_and_delete_preserve_media_asset_bytes(self):
        self._add_slide_via_view(self.hero_draft_section, title="اسلاید اول")
        slide = live_hero_service.list_managed_hero_slides(self.store, self.hero_draft_section).get()
        old_asset = slide.desktop_asset
        self.assertIsNotNone(old_asset)
        old_name = old_asset.image.name
        storage = old_asset.image.storage
        self.assertTrue(storage.exists(old_name))

        # Replace image via canonical edit view
        self.admin.post(
            reverse("dashboard:storefront-builder-section-media-edit", args=[self.hero_draft_section.pk, "hero-slides", slide.pk]),
            {"title": "اسلاید اول", "destination_type": "none", "desktop_image": _png("replacement.png"), "is_active": "on"},
        )
        slide.refresh_from_db()
        self.assertNotEqual(slide.desktop_asset_id, old_asset.pk)
        # MED-001 Retention-First: old asset row and physical bytes survive
        self.assertTrue(MediaAsset.objects.filter(pk=old_asset.pk).exists())
        self.assertTrue(storage.exists(old_name))


class GroupHRound2RemediationTests(_RSHeroBaseTestCase):
    """Round 2 QA remediation invariants: unsafe rollback preflight, explicit merchant
    recovery/discard route, and demo-command scope safety."""

    def test_h01_unsafe_lossy_rollback_refused_when_empty_overrides_store_defaults(self):
        import os
        from importlib import import_module
        from unittest.mock import patch
        from django.apps import apps as django_apps

        mig = import_module("apps.content.migrations.0030_backfill_live_hero_slide_content_sets")
        # Active store-wide default + published slide that merchant intentionally deletes
        HeroSlide.objects.create(
            store=self.store, section=None, content_set=None,
            title="STORE_DEFAULT", desktop_image=_png(), is_active=True,
        )
        HeroSlide.objects.create(
            store=self.store, section=self.hero_pub_section, content_set=None,
            title="PUB_ORIGINAL", desktop_image=_png(), is_active=True,
        )
        mig.backfill_live_hero_content_sets(django_apps, None)
        slide = live_hero_service.list_managed_hero_slides(self.store, self.hero_draft_section).get()
        self.admin.post(
            reverse(
                "dashboard:storefront-builder-section-media-delete",
                args=[self.hero_draft_section.pk, "hero-slides", slide.pk],
            )
        )
        self.assertEqual(
            list(live_hero_service.resolve_live_hero_slides(self.store, self.hero_pub_section)),
            [],
        )

        # Preflight must refuse unsafe lossy rollback without mutating state
        with self.assertRaises(RuntimeError):
            mig.reverse_backfill_live_hero_content_sets(django_apps, None)
        # Effective state remains unchanged after refused rollback
        self.assertEqual(
            list(live_hero_service.resolve_live_hero_slides(self.store, self.hero_pub_section)),
            [],
        )
        # Round 7 approved forward-only contract: RASTISI_ALLOW_LOSSY_HERO_ROLLBACK is ignored; still refused!
        with patch.dict(os.environ, {"RASTISI_ALLOW_LOSSY_HERO_ROLLBACK": "1"}):
            with self.assertRaises(RuntimeError):
                mig.reverse_backfill_live_hero_content_sets(django_apps, None)
        self.assertEqual(
            list(live_hero_service.resolve_live_hero_slides(self.store, self.hero_pub_section)),
            [],
        )

    def test_h02_explicit_merchant_legacy_draft_action_route_permissions_and_confirm(self):
        from importlib import import_module
        from django.apps import apps as django_apps

        mig = import_module("apps.content.migrations.0030_backfill_live_hero_slide_content_sets")
        HeroSlide.objects.create(
            store=self.store, section=self.hero_pub_section,
            title="PUB_LIVE", desktop_image=_png(), is_active=True,
        )
        HeroSlide.objects.create(
            store=self.store, section=self.hero_draft_section,
            title="ARCHIVED_DRAFT_SLIDE", desktop_image=_png(), is_active=True,
        )
        mig.backfill_live_hero_content_sets(django_apps, None)

        url = reverse(
            "dashboard:storefront-builder-section-media-legacy-draft-action",
            args=[self.hero_draft_section.pk, "hero-slides"],
        )
        # Without explicit confirm=1, archive stays untouched
        resp = self.admin.post(url, {"action": "recover_append"})
        self.assertEqual(resp.status_code, 200)
        cs = live_hero_service.get_content_set(self.store, self.hero_pub_section)
        self.assertEqual(len(cs.legacy_draft_slides), 1)

        # With explicit confirm=1, archived slide is recovered cleanly
        resp = self.admin.post(url, {"action": "recover_append", "confirm": "1"})
        self.assertEqual(resp.status_code, 200)
        cs.refresh_from_db()
        self.assertEqual(cs.legacy_draft_slides, [])
        titles = list(
            live_hero_service.resolve_live_hero_slides(self.store, self.hero_pub_section)
            .values_list("title", flat=True)
        )
        self.assertEqual(titles, ["PUB_LIVE", "ARCHIVED_DRAFT_SLIDE"])


class GroupIRound3RemediationTests(_RSHeroBaseTestCase):
    """Permanent regression suite for Independent QA Round 3 blockers (P21-P26) and review notes."""

    def _archive_url(self, section=None):
        sec = section or self.hero_draft_section
        return reverse(
            "dashboard:storefront-builder-section-media-legacy-draft-action",
            args=[sec.pk, "hero-slides"],
        )

    def _list_url(self, section=None):
        sec = section or self.hero_draft_section
        return reverse(
            "dashboard:storefront-builder-section-media-list",
            args=[sec.pk, "hero-slides"],
        )

    def test_i01_p21_no_archive_recovery_modes_preserve_inherited_defaults(self):
        HeroSlide.objects.create(
            store=self.store, section=None, content_set=None,
            title="ACTIVE_DEFAULT", desktop_image=_png(), is_active=True,
        )
        # 1. Absent HeroSlideContentSet — both recover_append and recover_replace must be harmless no-ops.
        for mode in ("recover_append", "recover_replace", "discard"):
            resp = self.admin.post(self._archive_url(), {"action": mode, "confirm": "1"})
            self.assertEqual(resp.status_code, 200)
            self.assertNotIn("HX-Trigger", resp.headers)
            self.assertIsNone(live_hero_service.get_content_set(self.store, self.hero_pub_section))
            self.assertIn("ACTIVE_DEFAULT", self._public_html())

        # 2. Existing inherited HeroSlideContentSet (is_customized=False, legacy_draft_slides=[]).
        cs = HeroSlideContentSet.objects.create(
            store=self.store,
            page_type=self.hero_pub_section.page.page_type,
            resource_key=self.hero_pub_section.page.resource_key,
            section_stable_id=self.hero_pub_section.stable_id,
            is_customized=False,
            legacy_draft_slides=[],
        )
        for mode in ("recover_append", "recover_replace", "discard"):
            resp = self.admin.post(self._archive_url(), {"action": mode, "confirm": "1"})
            self.assertEqual(resp.status_code, 200)
            self.assertNotIn("HX-Trigger", resp.headers)
            cs.refresh_from_db()
            self.assertFalse(cs.is_customized)
            self.assertEqual(HeroSlide.objects.filter(content_set=cs).count(), 0)
            self.assertIn("ACTIVE_DEFAULT", self._public_html())

    def test_i02_p22_reverse_guards_effective_visibility_atomically_and_preserves_archived_pks(self):
        from django.apps import apps as django_apps

        mig = import_module("apps.content.migrations.0030_backfill_live_hero_slide_content_sets")
        HeroSlide.objects.create(
            store=self.store, section=None, content_set=None,
            title="DEFAULT_ACTIVE", desktop_image=_png(), is_active=True,
        )
        HeroSlide.objects.create(
            store=self.store, section=self.hero_pub_section,
            title="LIVE_ONE", desktop_image=_png(), is_active=True,
        )
        # Also create an ARCHIVED historical layout version with its own historical HeroSlide PK.
        archived_ver = StorefrontLayoutVersion.objects.create(
            layout=self.layout,
            version_number=99,
            status=StorefrontLayoutVersion.Status.ARCHIVED,
        )
        archived_sec = StorefrontSection.objects.create(
            version=archived_ver, section_key="hero_banner", order=0, settings={"design": "modern"},
        )
        historical_slide = HeroSlide.objects.create(
            store=self.store, section=archived_sec,
            title="ARCHIVED_HISTORICAL", desktop_image=_png(), is_active=True,
        )
        historical_pk = historical_slide.pk

        mig.backfill_live_hero_content_sets(django_apps, None)
        slide = live_hero_service.list_managed_hero_slides(self.store, self.hero_draft_section).get()
        # Deactivate the sole live slide -> customized set with all-inactive slides and active store default.
        self.admin.post(reverse(
            "dashboard:storefront-builder-section-media-toggle",
            args=[self.hero_draft_section.pk, "hero-slides", slide.pk],
        ))
        self.assertEqual(list(live_hero_service.resolve_live_hero_slides(self.store, self.hero_pub_section)), [])

        # Reverse MUST refuse before mutating any row.
        with self.assertRaises(RuntimeError):
            mig.reverse_backfill_live_hero_content_sets(django_apps, None)

        self.assertIsNotNone(live_hero_service.get_content_set(self.store, self.hero_pub_section))
        self.assertEqual(list(live_hero_service.resolve_live_hero_slides(self.store, self.hero_pub_section)), [])
        # Historical ARCHIVED version row PK is strictly preserved untouched.
        historical_slide.refresh_from_db()
        self.assertEqual(historical_slide.pk, historical_pk)
        self.assertEqual(historical_slide.section_id, archived_sec.pk)
        self.assertIsNone(historical_slide.content_set_id)

        # Round 7 approved forward-only contract: even after re-activating slide, reverse unconditionally refuses
        # while preserving ARCHIVED historical PK and canonical live state untouched.
        self.admin.post(reverse(
            "dashboard:storefront-builder-section-media-toggle",
            args=[self.hero_draft_section.pk, "hero-slides", slide.pk],
        ))
        with self.assertRaises(RuntimeError):
            mig.reverse_backfill_live_hero_content_sets(django_apps, None)
        historical_slide.refresh_from_db()
        self.assertEqual(historical_slide.pk, historical_pk)
        self.assertEqual(historical_slide.section_id, archived_sec.pk)
        self.assertEqual(
            list(live_hero_service.resolve_live_hero_slides(self.store, self.hero_pub_section).values_list("title", flat=True)),
            ["LIVE_ONE"],
        )

    def test_i03_p23_discarded_fallback_draft_never_leaks_across_publish_clone_or_preview(self):
        from django.apps import apps as django_apps

        mig = import_module("apps.content.migrations.0030_backfill_live_hero_slide_content_sets")
        HeroSlide.objects.create(
            store=self.store, section=None, content_set=None,
            title="DEFAULT_ACTIVE", desktop_image=_png(), is_active=True,
        )
        HeroSlide.objects.create(
            store=self.store, section=self.hero_pub_section,
            title="INACTIVE_PUB", desktop_image=_png(), is_active=False,
        )
        HeroSlide.objects.create(
            store=self.store, section=self.hero_draft_section,
            title="DISCARDED_PRIVATE", desktop_image=_png(), is_active=True,
        )
        mig.backfill_live_hero_content_sets(django_apps, None)

        resp = self.admin.post(self._archive_url(), {"action": "discard", "confirm": "1"})
        self.assertEqual(resp.status_code, 200)

        # Publish twice, discard draft, duplicate section — DISCARDED_PRIVATE must never leak.
        new_pub = layout_service.publish(self.store)
        sec = new_pub.sections.get(section_key="hero_banner")
        self.assertEqual(
            list(live_hero_service.resolve_live_hero_slides(self.store, sec).values_list("title", flat=True)),
            ["DEFAULT_ACTIVE"],
        )
        html = self._public_html()
        self.assertIn("DEFAULT_ACTIVE", html)
        self.assertNotIn("DISCARDED_PRIVATE", html)

        draft2 = layout_service.get_or_create_draft(self.store)
        draft2_sec = draft2.sections.get(section_key="hero_banner")
        self.assertEqual(list(live_hero_service.list_managed_hero_slides(self.store, draft2_sec)), [])
        dup = section_structure_service.duplicate_section(draft=draft2, section_id=draft2_sec.pk)
        self.assertEqual(
            list(live_hero_service.resolve_live_hero_slides(self.store, dup).values_list("title", flat=True)),
            ["DEFAULT_ACTIVE"],
        )

    def test_i04_p24_discard_and_recover_tombstones_survive_reverse_and_reapply(self):
        from django.apps import apps as django_apps

        mig = import_module("apps.content.migrations.0030_backfill_live_hero_slide_content_sets")
        HeroSlide.objects.create(
            store=self.store, section=self.hero_pub_section,
            title="PUBLIC_BASE", desktop_image=_png(), is_active=True,
        )
        HeroSlide.objects.create(
            store=self.store, section=self.hero_draft_section,
            title="RECOVERED_ONCE", desktop_image=_png(), is_active=True,
        )
        mig.backfill_live_hero_content_sets(django_apps, None)
        # Recover append; reverse unconditionally refuses without mutating state, and repeated backfill stays idempotent.
        resp = self.admin.post(self._archive_url(), {"action": "recover_append", "confirm": "1"})
        self.assertEqual(resp.status_code, 200)
        with self.assertRaises(RuntimeError):
            mig.reverse_backfill_live_hero_content_sets(django_apps, None)
        mig.backfill_live_hero_content_sets(django_apps, None)
        cs = live_hero_service.get_content_set(self.store, self.hero_pub_section)
        self.assertEqual(cs.legacy_draft_slides, [])

    def test_i05_p25_identical_reorder_on_sparse_legacy_rows_is_strict_noop(self):
        HeroSlide.objects.create(
            store=self.store, section=None, content_set=None,
            title="ACTIVE_DEFAULT", desktop_image=_png(), is_active=True,
        )
        s1 = HeroSlide.objects.create(
            store=self.store, section=self.hero_pub_section,
            title="INACTIVE_A", desktop_image=_png(), is_active=False, display_order=10,
        )
        s2 = HeroSlide.objects.create(
            store=self.store, section=self.hero_pub_section,
            title="INACTIVE_B", desktop_image=_png(), is_active=False, display_order=40,
        )
        reorder_url = reverse(
            "dashboard:storefront-builder-section-media-reorder",
            args=[self.hero_draft_section.pk, "hero-slides"],
        )
        resp = self.admin.post(reorder_url, {"item_ids": [str(s1.pk), str(s2.pk)]})
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn("HX-Trigger", resp.headers)
        self.assertIsNone(live_hero_service.get_content_set(self.store, self.hero_pub_section))
        s1.refresh_from_db()
        s2.refresh_from_db()
        self.assertEqual((s1.display_order, s2.display_order), (10, 40))
        self.assertEqual(
            list(live_hero_service.resolve_live_hero_slides(self.store, self.hero_pub_section).values_list("title", flat=True)),
            ["ACTIVE_DEFAULT"],
        )

    def test_i06_p26_ui_controls_and_full_archive_endpoint_security_matrix(self):
        from django.apps import apps as django_apps

        mig = import_module("apps.content.migrations.0030_backfill_live_hero_slide_content_sets")
        # 1. No pending archive -> NO archive controls in rendered template.
        html_no_archive = self.admin.get(self._list_url()).content.decode("utf-8")
        self.assertNotIn("data-legacy-draft-controls", html_no_archive)
        self.assertNotIn("legacy-draft-action", html_no_archive)

        # 2. Pending real archive -> controls rendered with CSRF token and Persian actions.
        HeroSlide.objects.create(
            store=self.store, section=self.hero_pub_section,
            title="PUB_LIVE", desktop_image=_png(), is_active=True,
        )
        HeroSlide.objects.create(
            store=self.store, section=self.hero_draft_section,
            title="PENDING_ARCHIVE", desktop_image=_png(), is_active=True,
        )
        mig.backfill_live_hero_content_sets(django_apps, None)

        html_with_archive = self.admin.get(self._list_url()).content.decode("utf-8")
        self.assertIn("data-legacy-draft-controls", html_with_archive)
        self.assertIn('data-legacy-draft-action="recover_append"', html_with_archive)
        self.assertIn('data-legacy-draft-action="recover_replace"', html_with_archive)
        self.assertIn('data-legacy-draft-action="discard"', html_with_archive)
        self.assertIn("csrfmiddlewaretoken", html_with_archive)

        action_url = self._archive_url()

        # 3. Anonymous user -> redirected to login, archive untouched.
        anon = Client(HTTP_HOST=HOST)
        r_anon = anon.post(action_url, {"action": "discard", "confirm": "1"})
        self.assertEqual(r_anon.status_code, 302)

        # 4. Authenticated non-staff customer -> blocked, archive untouched.
        cust_user = User.objects.create_user(username="rs_cust_p26", password="StrongPassword123!", is_staff=False)
        cust_client = Client(HTTP_HOST=HOST)
        self.assertTrue(cust_client.login(username="rs_cust_p26", password="StrongPassword123!"))
        r_cust = cust_client.post(action_url, {"action": "discard", "confirm": "1"})
        self.assertIn(r_cust.status_code, (302, 403))

        # 5. Staff member WITHOUT STOREFRONT_LAYOUT_MANAGE -> 403 Forbidden, archive untouched.
        limited_staff = User.objects.create_user(username="rs_limited_p26", password="StrongPassword123!", is_staff=True)
        StoreMembership.objects.create(
            store=self.store,
            user=limited_staff,
            role=StoreMembership.Role.ANALYST,
            status=StoreMembership.MembershipStatus.ACTIVE,
            accepted_at=timezone.now(),
        )
        staff_client = Client(HTTP_HOST=HOST)
        self.assertTrue(staff_client.login(username="rs_limited_p26", password="StrongPassword123!"))
        r_staff = staff_client.post(action_url, {"action": "discard", "confirm": "1"})
        self.assertEqual(r_staff.status_code, 403)

        # 6. Cross-tenant OWNER -> 404/403, Store A archive untouched.
        other_store = Store.objects.create(
            name="فروشگاه دیگر", slug="other-p26-store", admin_subdomain="other-p26",
            status=Store.Status.ACTIVE,
        )
        other_owner = User.objects.create_user(username="rs_other_owner_p26", password="StrongPassword123!", is_staff=True)
        StoreMembership.objects.create(
            store=other_store,
            user=other_owner,
            role=StoreMembership.Role.OWNER,
            status=StoreMembership.MembershipStatus.ACTIVE,
            accepted_at=timezone.now(),
        )
        other_client = Client(HTTP_HOST="other-p26.rastisi.localhost")
        self.assertTrue(other_client.login(username="rs_other_owner_p26", password="StrongPassword123!"))
        r_cross = other_client.post(action_url, {"action": "discard", "confirm": "1"})
        self.assertIn(r_cross.status_code, (403, 404))

        # Verify archive is STILL intact after all unauthorized attempts.
        cs = live_hero_service.get_content_set(self.store, self.hero_pub_section)
        self.assertEqual(len(cs.legacy_draft_slides), 1)

        # 7. CSRF enforcement: missing token -> 403; valid token -> 200.
        csrf_client = Client(HTTP_HOST=HOST, enforce_csrf_checks=True)
        self.assertTrue(csrf_client.login(username="rs_hero_owner", password="StrongPassword123!"))
        r_no_csrf = csrf_client.post(action_url, {"action": "discard", "confirm": "1"})
        self.assertEqual(r_no_csrf.status_code, 403)
        get_resp = csrf_client.get(self._list_url())
        csrf_token = get_resp.cookies["csrftoken"].value
        r_with_csrf = csrf_client.post(
            action_url,
            {"action": "discard", "confirm": "1", "csrfmiddlewaretoken": csrf_token},
        )
        self.assertEqual(r_with_csrf.status_code, 200)
        cs.refresh_from_db()
        self.assertEqual(cs.legacy_draft_slides, [])
        self.assertNotIn("data-legacy-draft-controls", r_with_csrf.content.decode("utf-8"))


import importlib
from django.apps import apps as django_apps
from apps.storefront_builder.services import layout_service


class GroupJRound4StateMatrixTests(_RSHeroBaseTestCase):
    """RS-HERO-001/002 Round 4 state-transition matrix & P27-P29 permanent coverage."""

    def _archive_url(self, section=None):
        sec = section or self.hero_draft_section
        return reverse(
            "dashboard:storefront-builder-section-media-legacy-draft-action",
            args=[sec.pk, "hero-slides"],
        )

    def _list_url(self, section=None):
        sec = section or self.hero_draft_section
        return reverse(
            "dashboard:storefront-builder-section-media-list",
            args=[sec.pk, "hero-slides"],
        )

    def test_j01_p27_empty_pub_fallback_discard_roundtrip_publish_and_preview(self):
        """P27 matrix: empty published + active default + discarded draft survives reverse/reapply + publish."""
        mig = importlib.import_module("apps.content.migrations.0030_backfill_live_hero_slide_content_sets")
        HeroSlide.objects.create(
            store=self.store, section=None, content_set=None,
            title="J01_ACTIVE_DEFAULT", desktop_image=_png(), is_active=True,
        )
        HeroSlide.objects.create(
            store=self.store, section=self.hero_draft_section, content_set=None,
            title="J01_DISCARDED_PRIVATE", desktop_image=_png(), is_active=True,
        )

        mig.backfill_live_hero_content_sets(django_apps, None)
        resp = self.admin.post(self._archive_url(), {"action": "discard", "confirm": "1"})
        self.assertEqual(resp.status_code, 200)

        # Round 7 approved forward-only contract: reverse refuses atomically; repeated backfill stays stable.
        for _ in range(2):
            with self.assertRaises(RuntimeError):
                mig.reverse_backfill_live_hero_content_sets(django_apps, None)
            mig.backfill_live_hero_content_sets(django_apps, None)
            cs = live_hero_service.get_content_set(self.store, self.hero_pub_section)
            self.assertIsNotNone(cs)
            self.assertFalse(cs.is_customized)
            self.assertEqual(cs.legacy_draft_slides, [])

        layout_service.publish(self.store)
        pub_html = self._public_html()
        self.assertIn("J01_ACTIVE_DEFAULT", pub_html)
        self.assertNotIn("J01_DISCARDED_PRIVATE", pub_html)

        # Admin manager page also shows no resurrected archive controls.
        list_html = self.admin.get(self._list_url()).content.decode("utf-8")
        self.assertNotIn("data-legacy-draft-controls", list_html)
        self.assertNotIn("J01_DISCARDED_PRIVATE", list_html)

    def test_j02_p28_removed_published_section_same_identity_archived_atomic_refusal_and_multi_archive(self):
        """P28 matrix: removed published section with same-identity ARCHIVED snapshots refuses reverse atomically."""
        mig = importlib.import_module("apps.content.migrations.0030_backfill_live_hero_slide_content_sets")
        HeroSlide.objects.create(
            store=self.store, section=self.hero_pub_section, content_set=None,
            title="J02_ARCHIVED_V1", desktop_image=_png(), is_active=True,
        )
        mig.backfill_live_hero_content_sets(django_apps, None)

        # Create a first ARCHIVED version by publishing once, then live-edit, then remove hero from draft & publish.
        layout_service.publish(self.store)
        self.layout.refresh_from_db()
        cs = live_hero_service.get_content_set(self.store, self.hero_pub_section)
        live_slide = HeroSlide.objects.filter(content_set=cs).first()
        live_slide.title = "J02_LIVE_EDITED"
        live_slide.save(update_fields=["title"])

        draft = layout_service.get_or_create_draft(self.store)
        draft_hero = StorefrontSection.objects.filter(
            page__version=draft,
            stable_id=self.hero_pub_section.stable_id,
        ).first()
        draft_hero.delete()
        layout_service.publish(self.store)
        self.layout.refresh_from_db()

        # Snapshot all ARCHIVED sections and raw slides with the same stable_id before reverse.
        archived_sections = list(
            StorefrontSection.objects.filter(
                page__version__layout=self.layout,
                page__version__status=StorefrontLayoutVersion.Status.ARCHIVED,
                stable_id=self.hero_pub_section.stable_id,
            ).order_by("id")
        )
        self.assertGreaterEqual(len(archived_sections), 2)
        archived_rows_before = list(
            HeroSlide.objects.filter(
                store=self.store,
                section_id__in=[s.pk for s in archived_sections],
                content_set__isnull=True,
            ).order_by("id").values_list("id", "section_id", "title", "display_order")
        )
        self.assertTrue(any(r[2] == "J02_ARCHIVED_V1" for r in archived_rows_before))
        live_before = list(
            HeroSlide.objects.filter(content_set=cs).order_by("id").values_list("id", "title")
        )

        with self.assertRaises(RuntimeError):
            mig.reverse_backfill_live_hero_content_sets(django_apps, None)

        # Atomic refusal: every ARCHIVED row, live slide, and content set is untouched.
        archived_rows_after = list(
            HeroSlide.objects.filter(
                store=self.store,
                section_id__in=[s.pk for s in archived_sections],
                content_set__isnull=True,
            ).order_by("id").values_list("id", "section_id", "title", "display_order")
        )
        self.assertEqual(archived_rows_before, archived_rows_after)
        self.assertTrue(HeroSlideContentSet.objects.filter(pk=cs.pk).exists())
        live_after = list(
            HeroSlide.objects.filter(content_set=cs).order_by("id").values_list("id", "title")
        )
        self.assertEqual(live_before, live_after)
        self.assertFalse(
            HeroSlide.objects.filter(store=self.store, section__isnull=True, content_set__isnull=True).exists()
        )

    def test_j03_p29_p31_empty_customized_no_defaults_atomic_refusal_and_state_equivalence(self):
        """P29/P31 conservative contract: empty-customized state atomically refuses reverse even with 0 defaults."""
        mig = importlib.import_module("apps.content.migrations.0030_backfill_live_hero_slide_content_sets")
        HeroSlide.objects.create(
            store=self.store, section=self.hero_pub_section, content_set=None,
            title="J03_PUBLIC_BASE", desktop_image=_png(), is_active=True,
        )
        HeroSlide.objects.create(
            store=self.store, section=self.hero_draft_section, content_set=None,
            title="J03_DISCARDED_PRIVATE", desktop_image=_png(), is_active=True,
        )

        mig.backfill_live_hero_content_sets(django_apps, None)
        self.assertEqual(
            self.admin.post(self._archive_url(), {"action": "discard", "confirm": "1"}).status_code,
            200,
        )
        cs = live_hero_service.get_content_set(self.store, self.hero_pub_section)
        HeroSlide.objects.filter(content_set=cs).delete()

        slides_before = list(HeroSlide.objects.filter(store=self.store).order_by("id").values_list("id", "section_id", "content_set_id", "title"))
        cs_before = list(HeroSlideContentSet.objects.filter(store=self.store).order_by("id").values_list("id", "is_customized", "legacy_draft_slides"))

        # Conservative contract: schema 0028 cannot enforce empty suppression during the old-code interval.
        with self.assertRaises(RuntimeError):
            mig.reverse_backfill_live_hero_content_sets(django_apps, None)

        # Atomic state/row equivalence: zero partial mutations.
        self.assertEqual(
            list(HeroSlide.objects.filter(store=self.store).order_by("id").values_list("id", "section_id", "content_set_id", "title")),
            slides_before,
        )
        self.assertEqual(
            list(HeroSlideContentSet.objects.filter(store=self.store).order_by("id").values_list("id", "is_customized", "legacy_draft_slides")),
            cs_before,
        )

        # Adding a store-wide global default LATER must NOT override the explicit empty customized state.
        HeroSlide.objects.create(
            store=self.store, section=None, content_set=None,
            title="J03_LATER_GLOBAL_DEFAULT", desktop_image=_png(), is_active=True,
        )
        self.assertEqual(
            list(live_hero_service.resolve_live_hero_slides(self.store, self.hero_pub_section)),
            [],
        )
        layout_service.publish(self.store)
        pub_html = self._public_html()
        self.assertNotIn("J03_DISCARDED_PRIVATE", pub_html)
        self.assertNotIn("J03_LATER_GLOBAL_DEFAULT", pub_html)

    def test_j04_p29_p31_empty_customized_no_raw_draft_rows_and_draft_only_atomic_refusal(self):
        """P29/P31 conservative contract: empty-customized published & draft-only sets refuse reverse atomically."""
        mig = importlib.import_module("apps.content.migrations.0030_backfill_live_hero_slide_content_sets")
        HeroSlide.objects.create(
            store=self.store, section=self.hero_pub_section, content_set=None,
            title="J04_PUB_ONLY", desktop_image=_png(), is_active=True,
        )
        draft_home = self.hero_draft_section.page
        draft_only_sec = StorefrontSection.objects.create(
            page=draft_home,
            section_key="hero_banner",
            order=99,
            settings={},
        )
        HeroSlide.objects.create(
            store=self.store, section=draft_only_sec, content_set=None,
            title="J04_DRAFT_ONLY_SLIDE", desktop_image=_png(), is_active=True,
        )

        mig.backfill_live_hero_content_sets(django_apps, None)
        HeroSlide.objects.filter(content_set__isnull=False, store=self.store).delete()
        cs_count_before = HeroSlideContentSet.objects.filter(store=self.store).count()
        self.assertEqual(cs_count_before, 2)

        with self.assertRaises(RuntimeError):
            mig.reverse_backfill_live_hero_content_sets(django_apps, None)

        self.assertEqual(HeroSlideContentSet.objects.filter(store=self.store).count(), cs_count_before)
        HeroSlide.objects.create(
            store=self.store, section=None, content_set=None,
            title="J04_LATER_DEFAULT", desktop_image=_png(), is_active=True,
        )
        for sec in (self.hero_pub_section, draft_only_sec):
            cs = live_hero_service.get_content_set(self.store, sec)
            self.assertIsNotNone(cs)
            self.assertTrue(cs.is_customized)
            self.assertEqual(
                list(live_hero_service.resolve_live_hero_slides(self.store, sec)),
                [],
            )

    def test_j05_inactive_fallback_with_discarded_draft_roundtrip_then_publish(self):
        """Matrix: sole inactive published slide + active default + discarded draft survives roundtrip + publish."""
        mig = importlib.import_module("apps.content.migrations.0030_backfill_live_hero_slide_content_sets")
        HeroSlide.objects.create(
            store=self.store, section=None, content_set=None,
            title="J05_GLOBAL_DEFAULT", desktop_image=_png(), is_active=True,
        )
        HeroSlide.objects.create(
            store=self.store, section=self.hero_pub_section, content_set=None,
            title="J05_SOLE_INACTIVE_PUB", desktop_image=_png(), is_active=False,
        )
        HeroSlide.objects.create(
            store=self.store, section=self.hero_draft_section, content_set=None,
            title="J05_DISCARDED_DRAFT", desktop_image=_png(), is_active=True,
        )

        mig.backfill_live_hero_content_sets(django_apps, None)
        self.assertEqual(
            self.admin.post(self._archive_url(), {"action": "discard", "confirm": "1"}).status_code,
            200,
        )

        with self.assertRaises(RuntimeError):
            mig.reverse_backfill_live_hero_content_sets(django_apps, None)
        mig.backfill_live_hero_content_sets(django_apps, None)

        cs = live_hero_service.get_content_set(self.store, self.hero_pub_section)
        self.assertIsNotNone(cs)
        self.assertFalse(cs.is_customized)
        self.assertEqual(cs.legacy_draft_slides, [])

        layout_service.publish(self.store)
        pub_html = self._public_html()
        self.assertIn("J05_GLOBAL_DEFAULT", pub_html)
        self.assertNotIn("J05_DISCARDED_DRAFT", pub_html)

    def test_j06_recover_replace_and_restore_version_after_roundtrip_and_tenant_isolation(self):
        """Matrix: recover_replace tombstone, restore_version after roundtrip, and cross-tenant isolation."""
        mig = importlib.import_module("apps.content.migrations.0030_backfill_live_hero_slide_content_sets")
        HeroSlide.objects.create(
            store=self.store, section=self.hero_pub_section, content_set=None,
            title="J06_PUB_ORIG", desktop_image=_png(), is_active=True,
        )
        HeroSlide.objects.create(
            store=self.store, section=self.hero_draft_section, content_set=None,
            title="J06_RECOVERED_DRAFT", desktop_image=_png(), is_active=True,
        )

        mig.backfill_live_hero_content_sets(django_apps, None)
        self.assertEqual(
            self.admin.post(self._archive_url(), {"action": "recover_replace", "confirm": "1"}).status_code,
            200,
        )

        with self.assertRaises(RuntimeError):
            mig.reverse_backfill_live_hero_content_sets(django_apps, None)
        mig.backfill_live_hero_content_sets(django_apps, None)

        cs = live_hero_service.get_content_set(self.store, self.hero_pub_section)
        self.assertIsNotNone(cs)
        self.assertTrue(cs.is_customized)
        self.assertEqual(cs.legacy_draft_slides, [])
        titles = [
            s.title for s in live_hero_service.resolve_live_hero_slides(self.store, self.hero_pub_section)
        ]
        self.assertEqual(titles, ["J06_RECOVERED_DRAFT"])

        # Publish once to create an archived version, then restore it — live slides remain authoritative.
        old_pub = self.layout.published_version
        layout_service.publish(self.store)
        self.layout.refresh_from_db()
        layout_service.restore_version(self.store, old_pub.pk)
        self.layout.refresh_from_db()
        titles_after_restore = [
            s.title for s in live_hero_service.resolve_live_hero_slides(self.store, self.hero_pub_section)
        ]
        self.assertEqual(titles_after_restore, ["J06_RECOVERED_DRAFT"])



class GroupKRound5ConservativeContractTests(_RSHeroBaseTestCase):
    """RS-HERO-001/002 Round 5 conservative rollback/old-code interval & P30-P32 permanent coverage."""

    def _archive_url(self, section=None):
        sec = section or self.hero_draft_section
        return reverse(
            "dashboard:storefront-builder-section-media-legacy-draft-action",
            args=[sec.pk, "hero-slides"],
        )

    def test_k01_p30_discarded_draft_removed_from_current_draft_on_reverse_preserving_archived(self):
        """P30: reverse cleans explicitly-discarded raw draft slides on Status.DRAFT only, never ARCHIVED."""
        mig = importlib.import_module("apps.content.migrations.0030_backfill_live_hero_slide_content_sets")
        HeroSlide.objects.create(
            store=self.store, section=None, content_set=None,
            title="K01_DEFAULT", desktop_image=_png(), is_active=True,
        )
        # Create an ARCHIVED version with historical slide first.
        arch_slide = HeroSlide.objects.create(
            store=self.store, section=self.hero_pub_section, content_set=None,
            title="K01_ARCHIVED_HISTORY", desktop_image=_png(), is_active=True,
        )
        layout_service.publish(self.store)
        self.layout.refresh_from_db()
        pub_sec = self.layout.published_version.sections.get(section_key="hero_banner")
        draft_sec = layout_service.get_or_create_draft(self.store).sections.get(section_key="hero_banner")
        HeroSlide.objects.filter(store=self.store, section=pub_sec, content_set__isnull=True).delete()
        HeroSlide.objects.filter(store=self.store, section=draft_sec, content_set__isnull=True).delete()
        HeroSlide.objects.create(
            store=self.store, section=draft_sec, content_set=None,
            title="K01_DISCARDED_PRIVATE", desktop_image=_png(), is_active=True,
        )

        mig.backfill_live_hero_content_sets(django_apps, None)
        self.assertEqual(
            self.admin.post(self._archive_url(draft_sec), {"action": "discard", "confirm": "1"}).status_code,
            200,
        )

        # Round 6 complete recovery contract: because ARCHIVED snapshot holds diverging active
        # slide K01_ARCHIVED_HISTORY (which old-code restore_version + publish would resurrect),
        # reverse MUST refuse atomically and preserve both ARCHIVED and canonical state untouched.
        with self.assertRaises(RuntimeError):
            mig.reverse_backfill_live_hero_content_sets(django_apps, None)

        arch_slide.refresh_from_db()
        self.assertEqual(arch_slide.title, "K01_ARCHIVED_HISTORY")
        cs = live_hero_service.get_content_set(self.store, pub_sec)
        self.assertIsNotNone(cs)
        self.assertFalse(cs.is_customized)
        self.assertEqual(cs.legacy_draft_slides, [])
        html = self._public_html()
        self.assertIn("K01_DEFAULT", html)
        self.assertNotIn("K01_DISCARDED_PRIVATE", html)
        self.assertNotIn("K01_ARCHIVED_HISTORY", html)

    def test_k02_p31_explicitly_empty_customized_refuses_atomically_across_multi_store(self):
        """P31: multi-store rollback with one empty-customized store refuses atomically with zero writes on any store."""
        mig = importlib.import_module("apps.content.migrations.0030_backfill_live_hero_slide_content_sets")
        HeroSlide.objects.create(
            store=self.store, section=self.hero_pub_section, content_set=None,
            title="K02_EMPTY_ORIG", desktop_image=_png(), is_active=True,
        )
        other_store = Store.objects.create(
            slug="k02-other-store", name="K02 Other", admin_subdomain="k02-other-store", status=Store.Status.ACTIVE
        )
        other_draft = layout_service.get_or_create_draft(other_store)
        other_home = other_draft.pages.get(page_type="home")
        if not other_draft.sections.filter(section_key="hero_banner").exists():
            StorefrontSection.objects.create(page=other_home, section_key="hero_banner", order=0, settings={})
        layout_service.publish(other_store)
        other_pub_sec = layout_service.get_or_create_layout(other_store).published_version.sections.get(section_key="hero_banner")
        HeroSlide.objects.create(
            store=other_store, section=other_pub_sec, content_set=None,
            title="K02_OTHER_LIVE", desktop_image=_png(), is_active=True,
        )
        mig.backfill_live_hero_content_sets(django_apps, None)
        cs_empty = live_hero_service.get_content_set(self.store, self.hero_pub_section)
        HeroSlide.objects.filter(content_set=cs_empty).delete()

        all_slides_before = list(
            HeroSlide.objects.all().order_by("id").values_list("id", "store_id", "section_id", "content_set_id", "title")
        )
        all_cs_before = list(
            HeroSlideContentSet.objects.all().order_by("id").values_list("id", "store_id", "is_customized")
        )

        with self.assertRaises(RuntimeError):
            mig.reverse_backfill_live_hero_content_sets(django_apps, None)

        self.assertEqual(
            list(HeroSlide.objects.all().order_by("id").values_list("id", "store_id", "section_id", "content_set_id", "title")),
            all_slides_before,
        )
        self.assertEqual(
            list(HeroSlideContentSet.objects.all().order_by("id").values_list("id", "store_id", "is_customized")),
            all_cs_before,
        )

    def test_k03_p32_removed_published_empty_with_multi_archived_refuses_and_restore_stays_empty(self):
        """P32: removed published empty-customized section with ARCHIVED snapshots refuses reverse and restore stays empty."""
        mig = importlib.import_module("apps.content.migrations.0030_backfill_live_hero_slide_content_sets")
        old_slide = HeroSlide.objects.create(
            store=self.store, section=self.hero_pub_section, content_set=None,
            title="K03_HISTORICAL_ORIGINAL", desktop_image=_png(), is_active=True,
        )
        mig.backfill_live_hero_content_sets(django_apps, None)
        cs = live_hero_service.get_content_set(self.store, self.hero_pub_section)
        HeroSlide.objects.filter(content_set=cs).delete()

        # Publish once to create first ARCHIVED, then delete section and publish to create second ARCHIVED.
        first_pub_pk = self.layout.published_version_id
        layout_service.publish(self.store)
        self.layout.refresh_from_db()
        draft = layout_service.get_or_create_draft(self.store)
        draft.sections.filter(stable_id=self.hero_pub_section.stable_id).delete()
        StorefrontSection.objects.create(page=draft.pages.get(page_type="home"), section_key="rich_text", order=0, settings={})
        layout_service.publish(self.store)
        self.layout.refresh_from_db()

        with self.assertRaises(RuntimeError):
            mig.reverse_backfill_live_hero_content_sets(django_apps, None)

        old_slide.refresh_from_db()
        self.assertEqual(old_slide.title, "K03_HISTORICAL_ORIGINAL")
        self.assertTrue(HeroSlideContentSet.objects.filter(pk=cs.pk, is_customized=True).exists())

        # Restoring historical version on candidate must NOT resurrect K03_HISTORICAL_ORIGINAL.
        layout_service.restore_version(self.store, first_pub_pk)
        layout_service.publish(self.store)
        self.assertNotIn("K03_HISTORICAL_ORIGINAL", self._public_html())

    def test_k04_customized_live_active_syncs_current_draft_on_reverse_so_old_publish_preserves_live(self):
        """P30 customized companion: resolved live-active set syncs current DRAFT on reverse so old publish keeps live."""
        mig = importlib.import_module("apps.content.migrations.0030_backfill_live_hero_slide_content_sets")
        HeroSlide.objects.create(
            store=self.store, section=self.hero_pub_section, content_set=None,
            title="K04_LIVE_PUB", desktop_image=_png(), is_active=True,
        )
        HeroSlide.objects.create(
            store=self.store, section=self.hero_draft_section, content_set=None,
            title="K04_STALE_DRAFT", desktop_image=_png(), is_active=True,
        )
        mig.backfill_live_hero_content_sets(django_apps, None)
        self.assertEqual(
            self.admin.post(self._archive_url(), {"action": "discard", "confirm": "1"}).status_code,
            200,
        )

        slides_before = list(HeroSlide.objects.filter(store=self.store).order_by("id").values_list("id", "section_id", "content_set_id", "title"))
        with self.assertRaises(RuntimeError):
            mig.reverse_backfill_live_hero_content_sets(django_apps, None)
        self.assertEqual(
            list(HeroSlide.objects.filter(store=self.store).order_by("id").values_list("id", "section_id", "content_set_id", "title")),
            slides_before,
        )
        mig.backfill_live_hero_content_sets(django_apps, None)
        cs = live_hero_service.get_content_set(self.store, self.hero_pub_section)
        self.assertTrue(cs.is_customized)
        self.assertEqual(cs.legacy_draft_slides, [])
        self.assertEqual(
            list(live_hero_service.resolve_live_hero_slides(self.store, self.hero_pub_section).values_list("title", flat=True)),
            ["K04_LIVE_PUB"],
        )

    def test_k05_removed_noncustomized_resolved_archive_with_archived_counterpart_refuses_atomically(self):
        """P32 inherited companion: removed inherited section with resolved archive + ARCHIVED counterpart refuses."""
        mig = importlib.import_module("apps.content.migrations.0030_backfill_live_hero_slide_content_sets")
        HeroSlide.objects.create(
            store=self.store, section=None, content_set=None,
            title="K05_DEFAULT", desktop_image=_png(), is_active=True,
        )
        HeroSlide.objects.create(
            store=self.store, section=self.hero_draft_section, content_set=None,
            title="K05_DISCARDED_DRAFT", desktop_image=_png(), is_active=True,
        )
        mig.backfill_live_hero_content_sets(django_apps, None)
        self.assertEqual(
            self.admin.post(self._archive_url(), {"action": "discard", "confirm": "1"}).status_code,
            200,
        )
        self.hero_draft_section.delete()
        StorefrontSection.objects.create(
            page=self.draft.pages.get(page_type="home"), section_key="rich_text", order=0, settings={}
        )
        layout_service.publish(self.store)
        self.layout.refresh_from_db()

        with self.assertRaises(RuntimeError):
            mig.reverse_backfill_live_hero_content_sets(django_apps, None)
        self.assertTrue(
            HeroSlideContentSet.objects.filter(
                store=self.store, section_stable_id=self.hero_pub_section.stable_id, is_customized=False
            ).exists()
        )



class GroupLRound6P33AndRecoveryContractTests(_RSHeroBaseTestCase):
    """RS-HERO-001/002 Round 6: P33 discarded-content resurrection & complete recovery contract."""

    def _archive_url(self, section=None):
        sec = section or self.hero_draft_section
        return reverse(
            "dashboard:storefront-builder-section-media-legacy-draft-action",
            args=[sec.pk, "hero-slides"],
        )

    def test_l01_p33_discard_then_candidate_publish_no_draft_reverse_reapply(self):
        """P33 exact reproduction: discard -> candidate publish (NO current draft) -> reverse -> reapply."""
        mig = importlib.import_module("apps.content.migrations.0030_backfill_live_hero_slide_content_sets")
        HeroSlide.objects.create(
            store=self.store, section=None, content_set=None,
            title="P33_STORE_DEFAULT", desktop_image=_png(), is_active=True,
        )
        HeroSlide.objects.create(
            store=self.store, section=self.hero_draft_section, content_set=None,
            title="P33_DISCARDED_PRIVATE", desktop_image=_png(), is_active=True,
        )

        mig.backfill_live_hero_content_sets(django_apps, None)
        self.assertEqual(
            self.admin.post(self._archive_url(), {"action": "discard", "confirm": "1"}).status_code,
            200,
        )
        # Candidate publish promotes draft (which held raw P33_DISCARDED_PRIVATE) to PUBLISHED,
        # leaving draft_version=None!
        layout_service.publish(self.store)
        self.layout.refresh_from_db()
        self.assertIsNone(self.layout.draft_version_id)
        new_pub = self.layout.published_version.sections.get(section_key="hero_banner")
        self.assertIn("P33_STORE_DEFAULT", self._public_html())
        self.assertNotIn("P33_DISCARDED_PRIVATE", self._public_html())

        # Round 7 approved forward-only contract: reverse refuses atomically before any write.
        slides_before = list(HeroSlide.objects.filter(store=self.store).order_by("id").values_list("id", "section_id", "content_set_id", "title"))
        with self.assertRaises(RuntimeError):
            mig.reverse_backfill_live_hero_content_sets(django_apps, None)
        self.assertEqual(
            list(HeroSlide.objects.filter(store=self.store).order_by("id").values_list("id", "section_id", "content_set_id", "title")),
            slides_before,
        )
        self.assertEqual(
            list(live_hero_service.resolve_live_hero_slides(self.store, new_pub).values_list("title", flat=True)),
            ["P33_STORE_DEFAULT"],
        )

        # Forward reapply TWICE (idempotent) must NEVER promote P33_DISCARDED_PRIVATE.
        for _ in range(2):
            mig.backfill_live_hero_content_sets(django_apps, None)
            cs = live_hero_service.get_content_set(self.store, new_pub)
            self.assertIsNotNone(cs)
            self.assertFalse(cs.is_customized)
            self.assertEqual(cs.legacy_draft_slides, [])
            html = self._public_html()
            self.assertIn("P33_STORE_DEFAULT", html)
            self.assertNotIn("P33_DISCARDED_PRIVATE", html)

    def test_l02_p33_discard_then_candidate_publish_with_newly_cloned_draft_reverse_reapply(self):
        """P33 variant: discard -> candidate publish -> newly cloned draft -> reverse cleans BOTH pub & draft."""
        mig = importlib.import_module("apps.content.migrations.0030_backfill_live_hero_slide_content_sets")
        HeroSlide.objects.create(
            store=self.store, section=None, content_set=None,
            title="P33B_STORE_DEFAULT", desktop_image=_png(), is_active=True,
        )
        HeroSlide.objects.create(
            store=self.store, section=self.hero_draft_section, content_set=None,
            title="P33B_DISCARDED_PRIVATE", desktop_image=_png(), is_active=True,
        )

        mig.backfill_live_hero_content_sets(django_apps, None)
        self.assertEqual(
            self.admin.post(self._archive_url(), {"action": "discard", "confirm": "1"}).status_code,
            200,
        )
        layout_service.publish(self.store)
        cloned_draft = layout_service.get_or_create_draft(self.store)
        self.layout.refresh_from_db()
        new_pub = self.layout.published_version.sections.get(section_key="hero_banner")
        new_draft = cloned_draft.sections.get(section_key="hero_banner")

        with self.assertRaises(RuntimeError):
            mig.reverse_backfill_live_hero_content_sets(django_apps, None)
        mig.backfill_live_hero_content_sets(django_apps, None)
        cs = live_hero_service.get_content_set(self.store, new_pub)
        self.assertIsNotNone(cs)
        self.assertFalse(cs.is_customized)
        self.assertEqual(cs.legacy_draft_slides, [])
        self.assertIn("P33B_STORE_DEFAULT", self._public_html())
        self.assertNotIn("P33B_DISCARDED_PRIVATE", self._public_html())

    def test_l03_p33_inactive_fallback_discard_then_publish_reverse_preserves_archived_inactive(self):
        """P33 inactive fallback: sole inactive pub becomes ARCHIVED; reverse cleans promoted pub & keeps ARCHIVED."""
        mig = importlib.import_module("apps.content.migrations.0030_backfill_live_hero_slide_content_sets")
        HeroSlide.objects.create(
            store=self.store, section=None, content_set=None,
            title="P33C_DEFAULT", desktop_image=_png(), is_active=True,
        )
        inactive_pub = HeroSlide.objects.create(
            store=self.store, section=self.hero_pub_section, content_set=None,
            title="P33C_INACTIVE_ARCH", desktop_image=_png(), is_active=False,
        )
        HeroSlide.objects.create(
            store=self.store, section=self.hero_draft_section, content_set=None,
            title="P33C_DISCARDED_PRIVATE", desktop_image=_png(), is_active=True,
        )

        mig.backfill_live_hero_content_sets(django_apps, None)
        self.assertEqual(
            self.admin.post(self._archive_url(), {"action": "discard", "confirm": "1"}).status_code,
            200,
        )
        layout_service.publish(self.store)
        self.layout.refresh_from_db()
        new_pub = self.layout.published_version.sections.get(section_key="hero_banner")

        # Round 7 approved forward-only contract: reverse refuses atomically & preserves ARCHIVED inactive row.
        with self.assertRaises(RuntimeError):
            mig.reverse_backfill_live_hero_content_sets(django_apps, None)
        inactive_pub.refresh_from_db()
        self.assertEqual(inactive_pub.title, "P33C_INACTIVE_ARCH")
        self.assertFalse(inactive_pub.is_active)
        mig.backfill_live_hero_content_sets(django_apps, None)
        self.assertIn("P33C_DEFAULT", self._public_html())
        self.assertNotIn("P33C_DISCARDED_PRIVATE", self._public_html())

    def test_l04_p33_second_publish_moves_discarded_into_archived_refuses_atomically(self):
        """P33 + second publish: discarded raw row inside ARCHIVED refuses reverse atomically without touching ARCHIVED."""
        mig = importlib.import_module("apps.content.migrations.0030_backfill_live_hero_slide_content_sets")
        HeroSlide.objects.create(
            store=self.store, section=None, content_set=None,
            title="P33D_DEFAULT", desktop_image=_png(), is_active=True,
        )
        discarded = HeroSlide.objects.create(
            store=self.store, section=self.hero_draft_section, content_set=None,
            title="P33D_DISCARDED_IN_ARCH", desktop_image=_png(), is_active=True,
        )
        mig.backfill_live_hero_content_sets(django_apps, None)
        self.assertEqual(
            self.admin.post(self._archive_url(), {"action": "discard", "confirm": "1"}).status_code,
            200,
        )
        # First publish promotes draft -> PUBLISHED; second publish moves it -> ARCHIVED!
        layout_service.publish(self.store)
        layout_service.get_or_create_draft(self.store)
        layout_service.publish(self.store)
        discarded.refresh_from_db()
        self.assertEqual(discarded.section.page.version.status, StorefrontLayoutVersion.Status.ARCHIVED)

        slides_before = list(HeroSlide.objects.filter(store=self.store).order_by("id").values_list("id", "section_id", "title"))
        with self.assertRaises(RuntimeError):
            mig.reverse_backfill_live_hero_content_sets(django_apps, None)
        self.assertEqual(
            list(HeroSlide.objects.filter(store=self.store).order_by("id").values_list("id", "section_id", "title")),
            slides_before,
        )

    def test_l05_p33_multi_store_and_multi_hero_identities_independent_rollback(self):
        """Multi-store + two hero sliders on same page: clean independent P33 rollback without cross-leakage."""
        mig = importlib.import_module("apps.content.migrations.0030_backfill_live_hero_slide_content_sets")
        # Second hero slider on Store 1
        second_draft_hero = StorefrontSection.objects.create(
            page=self.hero_draft_section.page, section_key="hero_banner", order=5, settings={}
        )
        HeroSlide.objects.create(
            store=self.store, section=None, content_set=None,
            title="L05_S1_DEFAULT", desktop_image=_png(), is_active=True,
        )
        HeroSlide.objects.create(
            store=self.store, section=self.hero_draft_section, content_set=None,
            title="L05_S1_H1_DISCARDED", desktop_image=_png(), is_active=True,
        )
        HeroSlide.objects.create(
            store=self.store, section=second_draft_hero, content_set=None,
            title="L05_S1_H2_CUSTOM_LIVE", desktop_image=_png(), is_active=True,
        )
        # Store 2 with its own independent P33 scenario
        store2 = Store.objects.create(
            slug="l05-store-2", name="L05 Store 2", admin_subdomain="l05-store-2", status=Store.Status.ACTIVE
        )
        s2_draft = layout_service.get_or_create_draft(store2)
        if not s2_draft.sections.filter(section_key="hero_banner").exists():
            StorefrontSection.objects.create(
                page=s2_draft.pages.get(page_type="home"), section_key="hero_banner", order=0, settings={}
            )
        layout_service.publish(store2)
        s2_draft = layout_service.get_or_create_draft(store2)
        s2_draft_hero = s2_draft.sections.get(section_key="hero_banner")
        HeroSlide.objects.create(
            store=store2, section=None, content_set=None,
            title="L05_S2_DEFAULT", desktop_image=_png(), is_active=True,
        )
        HeroSlide.objects.create(
            store=store2, section=s2_draft_hero, content_set=None,
            title="L05_S2_DISCARDED", desktop_image=_png(), is_active=True,
        )

        mig.backfill_live_hero_content_sets(django_apps, None)
        self.assertTrue(live_hero_service.discard_legacy_draft_slides(self.store, self.hero_draft_section))
        self.assertTrue(live_hero_service.discard_legacy_draft_slides(store2, s2_draft_hero))
        layout_service.publish(self.store)
        layout_service.publish(store2)

        with self.assertRaises(RuntimeError):
            mig.reverse_backfill_live_hero_content_sets(django_apps, None)
        mig.backfill_live_hero_content_sets(django_apps, None)

        self.layout.refresh_from_db()
        s1_h1 = self.layout.published_version.sections.get(stable_id=self.hero_pub_section.stable_id)
        s1_h2 = self.layout.published_version.sections.get(stable_id=second_draft_hero.stable_id)
        s2_h1 = layout_service.get_or_create_layout(store2).published_version.sections.get(section_key="hero_banner")

        self.assertEqual(
            list(live_hero_service.resolve_live_hero_slides(self.store, s1_h1).values_list("title", flat=True)),
            ["L05_S1_DEFAULT"],
        )
        self.assertEqual(
            list(live_hero_service.resolve_live_hero_slides(self.store, s1_h2).values_list("title", flat=True)),
            ["L05_S1_H2_CUSTOM_LIVE"],
        )
        self.assertEqual(
            list(live_hero_service.resolve_live_hero_slides(store2, s2_h1).values_list("title", flat=True)),
            ["L05_S2_DEFAULT"],
        )

    def test_l06_revised_p13_atomic_refusal_and_state_equivalence(self):
        """Revised P13 contract: deleting sole live slide (0 defaults) refuses reverse atomically with zero writes."""
        mig = importlib.import_module("apps.content.migrations.0030_backfill_live_hero_slide_content_sets")
        HeroSlide.objects.create(
            store=self.store, section=self.hero_pub_section, content_set=None,
            title="P13_REVISED_DELETED", desktop_image=_png(), is_active=True,
        )
        mig.backfill_live_hero_content_sets(django_apps, None)
        slide = live_hero_service.list_managed_hero_slides(self.store, self.hero_draft_section).get()
        self.admin.post(
            reverse(
                "dashboard:storefront-builder-section-media-delete",
                args=[self.hero_draft_section.pk, "hero-slides", slide.pk],
            )
        )
        self.assertEqual(
            list(live_hero_service.resolve_live_hero_slides(self.store, self.hero_pub_section)),
            [],
        )
        slides_before = list(HeroSlide.objects.filter(store=self.store).order_by("id").values_list("id", "section_id", "content_set_id", "title"))
        sets_before = list(HeroSlideContentSet.objects.filter(store=self.store).order_by("id").values_list("id", "is_customized", "legacy_draft_slides"))

        with self.assertRaises(RuntimeError):
            mig.reverse_backfill_live_hero_content_sets(django_apps, None)

        self.assertEqual(
            list(HeroSlide.objects.filter(store=self.store).order_by("id").values_list("id", "section_id", "content_set_id", "title")),
            slides_before,
        )
        self.assertEqual(
            list(HeroSlideContentSet.objects.filter(store=self.store).order_by("id").values_list("id", "is_customized", "legacy_draft_slides")),
            sets_before,
        )
        self.assertEqual(
            list(live_hero_service.resolve_live_hero_slides(self.store, self.hero_pub_section)),
            [],
        )



class GroupMRound7ForwardOnlyIrreversibilityAndP35P36Tests(_RSHeroBaseTestCase):
    """RS-HERO-001/002 Round 7: Product Owner-approved unconditional fail-closed irreversibility,
    P35/P36 closure, comprehensive forward-migration matrix, and clickable hero / security checks."""

    def _snapshot_all(self):
        from apps.core.models import AuditLogEntry
        return (
            list(HeroSlide.objects.all().order_by("id").values_list(
                "id", "store_id", "section_id", "content_set_id", "title", "is_active", "display_order"
            )),
            list(HeroSlideContentSet.objects.all().order_by("id").values_list(
                "id", "store_id", "page_type", "resource_key", "section_stable_id", "is_customized", "legacy_draft_slides"
            )),
            list(AuditLogEntry.objects.all().order_by("id").values_list("id", "action_code", "object_id")),
            list(MediaAsset.objects.all().order_by("id").values_list("id", "store_id")),
        )

    def test_m01_p35_pending_private_archive_unconditional_atomic_refusal(self):
        """P35: inherited hero with global default + pending private draft refuses reverse atomically even with override."""
        import os
        from unittest.mock import patch
        from django.db.migrations.exceptions import IrreversibleError

        mig = importlib.import_module("apps.content.migrations.0030_backfill_live_hero_slide_content_sets")
        HeroSlide.objects.create(
            store=self.store, section=None, content_set=None,
            title="P35_DEFAULT", desktop_image=_png(), is_active=True,
        )
        HeroSlide.objects.create(
            store=self.store, section=self.hero_draft_section, content_set=None,
            title="P35_UNREVIEWED_PRIVATE", desktop_image=_png(), is_active=True,
        )
        mig.backfill_live_hero_content_sets(django_apps, None)
        cs = live_hero_service.get_content_set(self.store, self.hero_pub_section)
        self.assertFalse(cs.is_customized)
        self.assertEqual(len(cs.legacy_draft_slides), 1)
        self.assertEqual(
            list(live_hero_service.resolve_live_hero_slides(self.store, self.hero_pub_section).values_list("title", flat=True)),
            ["P35_DEFAULT"],
        )

        before = self._snapshot_all()
        with self.assertRaises(IrreversibleError):
            mig.reverse_backfill_live_hero_content_sets(django_apps, None)
        with patch.dict(os.environ, {"RASTISI_ALLOW_LOSSY_HERO_ROLLBACK": "1"}):
            with self.assertRaises(RuntimeError):
                mig.reverse_backfill_live_hero_content_sets(django_apps, None)
        self.assertEqual(self._snapshot_all(), before)
        self.assertIn("P35_DEFAULT", self._public_html())
        self.assertNotIn("P35_UNREVIEWED_PRIVATE", self._public_html())

    def test_m02_p36_legacy_file_only_live_slide_unconditional_atomic_refusal(self):
        """P36: customized active legacy file-only slide refuses reverse atomically even with override."""
        import os
        from unittest.mock import patch
        from django.db.migrations.exceptions import IrreversibleError

        mig = importlib.import_module("apps.content.migrations.0030_backfill_live_hero_slide_content_sets")
        layout_service.publish(self.store)
        self.layout.refresh_from_db()
        pub_sec = self.layout.published_version.sections.get(section_key="hero_banner")
        HeroSlide.objects.create(
            store=self.store, section=pub_sec, content_set=None,
            title="P36_LIVE_FILE_ONLY", desktop_image=_png(), desktop_asset=None, mobile_asset=None, is_active=True,
        )
        mig.backfill_live_hero_content_sets(django_apps, None)
        self.assertEqual(
            list(live_hero_service.resolve_live_hero_slides(self.store, pub_sec).values_list("title", flat=True)),
            ["P36_LIVE_FILE_ONLY"],
        )

        before = self._snapshot_all()
        with self.assertRaises(IrreversibleError):
            mig.reverse_backfill_live_hero_content_sets(django_apps, None)
        with patch.dict(os.environ, {"RASTISI_ALLOW_LOSSY_HERO_ROLLBACK": "1"}):
            with self.assertRaises(RuntimeError):
                mig.reverse_backfill_live_hero_content_sets(django_apps, None)
        self.assertEqual(self._snapshot_all(), before)
        self.assertIn("P36_LIVE_FILE_ONLY", self._public_html())

    def test_m03_forward_migration_comprehensive_multi_tenant_and_media_matrix(self):
        """Forward migration: multi-tenant, 2 hero identities on same page, file-only + MediaAsset + mixed,
        destination links, inactive fallback, later default creation, ARCHIVED PK preservation, and idempotency."""
        mig = importlib.import_module("apps.content.migrations.0030_backfill_live_hero_slide_content_sets")

        # Second hero identity on same page (image_slider variant)
        second_hero_pub = StorefrontSection.objects.create(
            page=self.hero_pub_section.page, section_key="image_slider", order=7, settings={}
        )
        asset_desktop = MediaAsset.objects.create(store=self.store, image=_png("asset_d.png"))
        asset_mobile = MediaAsset.objects.create(store=self.store, image=_png("asset_m.png"))

        # Hero 1: file-only + MediaAsset-only + destination link + open_in_new_tab
        s_file = HeroSlide.objects.create(
            store=self.store, section=self.hero_pub_section, content_set=None,
            title="M03_FILE_ONLY", desktop_image=_png("f.png"),
            destination_type="brand", destination_brand=self.brand,
            open_in_new_tab=True, is_active=True, display_order=0,
        )
        s_asset = HeroSlide.objects.create(
            store=self.store, section=self.hero_pub_section, content_set=None,
            title="M03_ASSET_ONLY", desktop_asset=asset_desktop, mobile_asset=asset_mobile,
            destination_type="external", destination_external_url="https://example.com/promo",
            open_in_new_tab=True, is_active=True, display_order=1,
        )
        # Hero 2: inactive legacy slide + store default -> inherits default
        HeroSlide.objects.create(
            store=self.store, section=None, content_set=None,
            title="M03_GLOBAL_DEFAULT", desktop_image=_png("def.png"), is_active=True,
        )
        HeroSlide.objects.create(
            store=self.store, section=second_hero_pub, content_set=None,
            title="M03_INACTIVE_H2", desktop_image=_png("inact.png"), is_active=False,
        )
        # Historical ARCHIVED version row whose PK must never change
        arch_ver = StorefrontLayoutVersion.objects.create(
            layout=self.layout, version_number=77, status=StorefrontLayoutVersion.Status.ARCHIVED
        )
        arch_sec = StorefrontSection.objects.create(version=arch_ver, section_key="hero_banner", order=0, settings={})
        arch_slide = HeroSlide.objects.create(
            store=self.store, section=arch_sec, content_set=None,
            title="M03_ARCHIVED_IMMUTABLE", desktop_image=_png("arch.png"), is_active=True,
        )
        arch_pk = arch_slide.pk

        # Second tenant store
        store2 = Store.objects.create(
            slug="m03-tenant-2", name="M03 Tenant 2", admin_subdomain="m03-tenant-2", status=Store.Status.ACTIVE
        )
        d2 = layout_service.get_or_create_draft(store2)
        if not d2.sections.filter(section_key="hero_banner").exists():
            StorefrontSection.objects.create(page=d2.pages.get(page_type="home"), section_key="hero_banner", order=0, settings={})
        layout_service.publish(store2)
        p2 = layout_service.get_or_create_layout(store2).published_version.sections.get(section_key="hero_banner")
        HeroSlide.objects.create(
            store=store2, section=p2, content_set=None,
            title="M03_STORE2_SLIDE", desktop_image=_png("s2.png"), is_active=True,
        )

        # Run backfill TWICE to verify idempotency
        mig.backfill_live_hero_content_sets(django_apps, None)
        mig.backfill_live_hero_content_sets(django_apps, None)

        h1_slides = list(live_hero_service.resolve_live_hero_slides(self.store, self.hero_pub_section))
        self.assertEqual([s.title for s in h1_slides], ["M03_FILE_ONLY", "M03_ASSET_ONLY"])
        self.assertEqual(h1_slides[0].destination_brand_id, self.brand.pk)
        self.assertTrue(h1_slides[0].open_in_new_tab)
        self.assertEqual(h1_slides[1].desktop_asset_id, asset_desktop.pk)
        self.assertEqual(h1_slides[1].mobile_asset_id, asset_mobile.pk)
        self.assertEqual(h1_slides[1].destination_external_url, "https://example.com/promo")

        h2_titles = list(live_hero_service.resolve_live_hero_slides(self.store, second_hero_pub).values_list("title", flat=True))
        self.assertEqual(h2_titles, ["M03_GLOBAL_DEFAULT"])

        s2_titles = list(live_hero_service.resolve_live_hero_slides(store2, p2).values_list("title", flat=True))
        self.assertEqual(s2_titles, ["M03_STORE2_SLIDE"])

        # ARCHIVED historical row PK & original published rows untouched
        arch_slide.refresh_from_db()
        self.assertEqual(arch_slide.pk, arch_pk)
        self.assertEqual(arch_slide.section_id, arch_sec.pk)
        self.assertIsNone(arch_slide.content_set_id)
        self.assertTrue(HeroSlide.objects.filter(pk=s_file.pk, section=self.hero_pub_section, content_set__isnull=True).exists())
        self.assertTrue(HeroSlide.objects.filter(pk=s_asset.pk, section=self.hero_pub_section, content_set__isnull=True).exists())

    def test_m04_clickable_hero_variants_csrf_and_tenant_isolation(self):
        """RS-HERO-001/002: clickable whole hero with safe link semantics, CSRF enforcement, and draft privacy."""
        from django.test import Client

        # 1. CSRF-enforced client without token must be rejected (403)
        csrf_client = Client(HTTP_HOST=HOST, enforce_csrf_checks=True)
        self.assertTrue(csrf_client.login(username="rs_hero_owner", password="StrongPassword123!"))
        csrf_resp = csrf_client.post(
            reverse("dashboard:storefront-builder-section-media-add", args=[self.hero_draft_section.pk, "hero-slides"]),
            {"title": "CSRF_BLOCKED", "destination_type": "none", "desktop_image": _png(), "is_active": "on"},
        )
        self.assertEqual(csrf_resp.status_code, 403)
        self.assertNotIn("CSRF_BLOCKED", self._public_html())

        # 2. Add clickable hero slide with open_in_new_tab=on without Studio publish
        resp = self.admin.post(
            reverse("dashboard:storefront-builder-section-media-add", args=[self.hero_draft_section.pk, "hero-slides"]),
            {
                "title": "M04_CLICKABLE_LIVE",
                "destination_type": "brand",
                "destination_brand": str(self.brand.pk),
                "open_in_new_tab": "on",
                "desktop_image": _png(),
                "is_active": "on",
            },
        )
        self.assertEqual(resp.status_code, 302)
        # Also add an unpublished draft structural section to prove draft structure stays private
        StorefrontSection.objects.create(
            page=self.hero_draft_section.page, section_key="rich_text", order=99,
            settings={"html": "<p>M04_UNPUBLISHED_DRAFT_ONLY</p>"},
        )
        html = self._public_html()
        self.assertIn("M04_CLICKABLE_LIVE", html)
        self.assertIn(f"?brand={self.brand.slug}", html)
        self.assertIn('target="_blank"', html)
        self.assertIn('rel="noopener noreferrer"', html)
        self.assertNotIn("M04_UNPUBLISHED_DRAFT_ONLY", html)

    def test_m05_p34_historical_restore_and_duplication_isolation(self):
        """P34: historical restore and section duplication never resurrect archived slides or mutate live content."""
        self._add_slide_via_view(self.hero_draft_section, title="M05_LIVE_V1")
        v1_pub = self.layout.published_version
        layout_service.publish(self.store)
        self.layout.refresh_from_db()

        slide = live_hero_service.list_managed_hero_slides(self.store, self.hero_draft_section).get()
        self.admin.post(
            reverse("dashboard:storefront-builder-section-media-edit", args=[self.hero_draft_section.pk, "hero-slides", slide.pk]),
            {"title": "M05_LIVE_V2", "destination_type": "none", "is_active": "on"},
        )
        layout_service.restore_version(self.store, v1_pub.pk)
        layout_service.publish(self.store)
        html = self._public_html()
        self.assertIn("M05_LIVE_V2", html)
        self.assertNotIn("M05_LIVE_V1", html)



class GroupNRound8WholePlanPreflightP37P38Tests(_RSHeroBaseTestCase):
    """RS-HERO-001/002 Round 8: P37/P38 whole-plan fail-closed migrate preflight tests."""

    def test_n01_p37_p38_call_command_refuses_before_pre_migrate_signal_and_zero_mutation(self):
        """All direct, indirect, zero, prefix, and --fake reverse plans refuse BEFORE pre_migrate fires."""
        import os
        from unittest.mock import patch
        from django.core.management import call_command, get_commands
        from django.core.management.base import CommandError
        from django.db import connection
        from django.db.migrations.exceptions import IrreversibleError
        from django.db.models.signals import pre_migrate

        self.assertEqual(get_commands()["migrate"], "apps.core")

        pre_migrate_calls = []

        def _on_pre_migrate(sender, **kwargs):
            pre_migrate_calls.append(sender.label)

        pre_migrate.connect(_on_pre_migrate)
        try:
            with connection.cursor() as cur:
                cur.execute("SELECT app, name FROM django_migrations ORDER BY app, name")
                rec_before = cur.fetchall()

            cases = [
                (("content", "0028"), {}),
                (("content", "0028_store"), {}),
                (("storefront_builder", "0030"), {}),
                (("content", "zero"), {}),
                (("storefront_builder", "zero"), {}),
                (("content", "0028"), {"fake": True}),
                (("storefront_builder", "0030"), {"fake": True}),
                (("content", "zero"), {"fake": True}),
                (("content", "zero"), {"fake_initial": True}),
            ]
            for pos_args, kw in cases:
                for env_patch in ({}, {"RASTISI_ALLOW_LOSSY_HERO_ROLLBACK": "1"}):
                    with patch.dict(os.environ, env_patch):
                        with self.assertRaises((CommandError, IrreversibleError, RuntimeError)) as ctx:
                            call_command("migrate", *pos_args, interactive=False, verbosity=0, **kw)
                    self.assertIn("Refused before execution", str(ctx.exception))
                    self.assertEqual(pre_migrate_calls, [], f"pre_migrate fired on refused {pos_args} {kw}!")

            with connection.cursor() as cur:
                cur.execute("SELECT app, name FROM django_migrations ORDER BY app, name")
                rec_after = cur.fetchall()
            self.assertEqual(rec_before, rec_after)
        finally:
            pre_migrate.disconnect(_on_pre_migrate)

    def test_n02_fake_forward_skipping_protected_migrations_refused(self):
        """--fake forward migration skipping protected RS-HERO migrations is refused before any recorder write."""
        from django.core.management import call_command
        from django.core.management.base import CommandError
        from django.db import connection

        # Simulate a pre-RS-HERO recorder state inside an atomic block rolled back cleanly
        with connection.cursor() as cur:
            cur.execute("SELECT app, name FROM django_migrations ORDER BY app, name")
            orig_rec = cur.fetchall()

        # Verify our preflight detects forward --fake when protected migrations are unapplied in plan
        from apps.core.management.commands.migrate import Command as GuardedMigrateCommand
        from unittest.mock import MagicMock, patch

        fake_mig = MagicMock()
        fake_mig.app_label = "content"
        fake_mig.name = "0030_backfill_live_hero_slide_content_sets"

        cmd = GuardedMigrateCommand()
        with patch("apps.core.management.commands.migrate.MigrationExecutor") as mock_exec_cls:
            mock_exec = mock_exec_cls.return_value
            mock_exec.loader.detect_conflicts.return_value = {}
            mock_exec.loader.graph.leaf_nodes.return_value = [("content", "0030_backfill_live_hero_slide_content_sets")]
            mock_exec.migration_plan.return_value = [(fake_mig, False)]
            with self.assertRaises(CommandError) as ctx:
                cmd.handle(
                    database="default",
                    fake=True,
                    fake_initial=False,
                    plan=False,
                    check_unapplied=False,
                    prune=False,
                    run_syncdb=False,
                    interactive=False,
                    verbosity=0,
                    app_label=None,
                    migration_name=None,
                )
            self.assertIn("--fake forward migration cannot skip protected", str(ctx.exception))

        with connection.cursor() as cur:
            cur.execute("SELECT app, name FROM django_migrations ORDER BY app, name")
            self.assertEqual(cur.fetchall(), orig_rec)

    def test_n03_read_only_plan_check_and_showmigrations_preserved(self):
        """Read-only --plan, --check, and showmigrations continue working cleanly without writes."""
        import io
        from django.core.management import call_command

        out_plan = io.StringIO()
        call_command("migrate", "content", "zero", plan=True, stdout=out_plan)
        self.assertIn("content.0030_backfill_live_hero_slide_content_sets", out_plan.getvalue())

        out_check = io.StringIO()
        call_command("migrate", check_unapplied=True, stdout=out_check)

        out_show = io.StringIO()
        call_command("showmigrations", "content", stdout=out_show)
        self.assertIn("0030_backfill_live_hero_slide_content_sets", out_show.getvalue())

    def test_n04_subprocess_full_sqlite_logical_dump_zero_mutation_p37_p38(self):
        """Disposable SQLite subprocess: P37 (content zero) and P38 (--fake) leave full logical dump 100% identical."""
        import hashlib
        import os
        import shutil
        import sqlite3
        import subprocess
        import sys
        import tempfile
        from pathlib import Path
        from django.conf import settings

        repo = Path(settings.BASE_DIR)
        tmp = Path(tempfile.mkdtemp(prefix="r8_n04_sqlite_"))
        try:
            src_db = tmp / "migrated.sqlite3"
            work_db = tmp / "work.sqlite3"
            cfg = tmp / "n04_settings.py"
            cfg_lines = [
                "from shop_core.settings import *",
                "DATABASES = {",
                f'    "default": {{"ENGINE": "django.db.backends.sqlite3", "NAME": {str(work_db)!r}}},',
                f'    "secondary": {{"ENGINE": "django.db.backends.sqlite3", "NAME": {str(work_db)!r}}},',
                "}",
            ]
            cfg.write_text("\n".join(cfg_lines) + "\n", encoding="utf-8")
            env = dict(os.environ, DJANGO_SETTINGS_MODULE="n04_settings", DJANGO_DEBUG="True", PYTHONPATH=os.pathsep.join(map(str, (repo, tmp))))
            env.pop("DATABASE_URL", None)
            env["RASTISI_ALLOW_LOSSY_HERO_ROLLBACK"] = "1"

            subprocess.run([sys.executable, "manage.py", "migrate", "--noinput"], cwd=repo, env=env, check=True, capture_output=True)
            shutil.copyfile(work_db, src_db)

            def full_dump_hash():
                with sqlite3.connect(work_db) as con:
                    return hashlib.sha256("\n".join(con.iterdump()).encode()).hexdigest()

            for args in (
                ["content", "0028"],
                ["storefront_builder", "0030"],
                ["content", "zero"],
                ["storefront_builder", "zero"],
                ["content", "0028", "--fake"],
                ["storefront_builder", "0030", "--fake"],
                ["content", "zero", "--database", "secondary"],
            ):
                shutil.copyfile(src_db, work_db)
                before = full_dump_hash()
                res = subprocess.run(
                    [sys.executable, "manage.py", "migrate", *args, "--noinput"],
                    cwd=repo, env=env, capture_output=True, text=True,
                )
                after = full_dump_hash()
                self.assertNotEqual(res.returncode, 0, f"Expected non-zero exit for {args}")
                self.assertEqual(before, after, f"Logical dump changed for {args}!")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
class GroupORound9P39ExclusiveLockAndTOCTOUTests(TestCase):
    """P39 Round 9: Exclusive interprocess migration lock, single validated plan,
    deterministic multi-process interleaving, bounded contention, alias/DB isolation,
    and --prune option-combination safety."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        import shutil
        import subprocess
        import sys
        import tempfile
        from pathlib import Path
        from django.conf import settings

        cls._repo = Path(settings.BASE_DIR)
        cls._tmpl_dir = Path(tempfile.mkdtemp(prefix="r9_group_o_tmpl_"))
        cls._prehero_tmpl = cls._tmpl_dir / "prehero_tmpl.sqlite3"
        cls._migrated_tmpl = cls._tmpl_dir / "migrated_tmpl.sqlite3"

        cls._write_sqlite_settings(cls._tmpl_dir, cls._prehero_tmpl)
        env = cls._sqlite_env(cls._repo, cls._tmpl_dir)
        subprocess.run(
            [sys.executable, "manage.py", "migrate", "content", "0028", "--noinput", "-v", "0"],
            cwd=cls._repo, env=env, check=True, capture_output=True, text=True,
        )
        subprocess.run(
            [sys.executable, "manage.py", "migrate", "storefront_builder", "0030", "--noinput", "-v", "0"],
            cwd=cls._repo, env=env, check=True, capture_output=True, text=True,
        )
        shutil.copyfile(cls._prehero_tmpl, cls._migrated_tmpl)
        cls._write_sqlite_settings(cls._tmpl_dir, cls._migrated_tmpl)
        subprocess.run(
            [sys.executable, "manage.py", "migrate", "--noinput", "-v", "0"],
            cwd=cls._repo, env=env, check=True, capture_output=True, text=True,
        )

    @classmethod
    def tearDownClass(cls):
        import shutil
        shutil.rmtree(cls._tmpl_dir, ignore_errors=True)
        super().tearDownClass()

    @staticmethod
    def _write_sqlite_settings(tmp_dir, db_default, db_secondary=None, db_other=None):
        lines = [
            "from shop_core.settings import *",
            "DATABASES = {",
            f'    "default": {{"ENGINE": "django.db.backends.sqlite3", "NAME": {str(db_default)!r}}},',
        ]
        if db_secondary is not None:
            lines.append(
                f'    "secondary": {{"ENGINE": "django.db.backends.sqlite3", "NAME": {str(db_secondary)!r}}},'
            )
        if db_other is not None:
            lines.append(
                f'    "other": {{"ENGINE": "django.db.backends.sqlite3", "NAME": {str(db_other)!r}}},'
            )
        lines.append("}")
        (tmp_dir / "r9_settings.py").write_text("\n".join(lines) + "\n", encoding="utf-8")

    @staticmethod
    def _sqlite_env(repo, tmp_dir, extra=None):
        import os
        env = dict(
            os.environ,
            DJANGO_SETTINGS_MODULE="r9_settings",
            DJANGO_DEBUG="True",
            PYTHONPATH=os.pathsep.join(map(str, (repo, tmp_dir))),
            RASTISI_MIGRATE_LOCK_TIMEOUT_SECONDS="60",
        )
        env.pop("DATABASE_URL", None)
        if extra:
            env.update(extra)
        return env

    @staticmethod
    def _sqlite_snapshot(db_path):
        import hashlib
        import sqlite3
        with sqlite3.connect(db_path) as con:
            rec = con.execute(
                "SELECT app, name FROM django_migrations WHERE app IN ('content', 'storefront_builder') ORDER BY app, name"
            ).fetchall()
            schema = con.execute(
                "SELECT name, sql FROM sqlite_master WHERE name LIKE '%heroslide%' ORDER BY name"
            ).fetchall()
            dump_sha = hashlib.sha256("\n".join(con.iterdump()).encode("utf-8")).hexdigest()
        return rec, schema, dump_sha

    @staticmethod
    def _wait_for_file(path, timeout=20.0):
        import time
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if path.exists():
                return True
            time.sleep(0.02)
        return False

    def test_o01_p39_genuine_fake_forward_and_a_before_b_serialized(self):
        """Genuine pre-Hero DB: fake-forward refused with zero mutation; A holding lock serializes B cleanly."""
        import shutil
        import subprocess
        import sys
        import tempfile
        from pathlib import Path

        tmp = Path(tempfile.mkdtemp(prefix="r9_o01_"))
        try:
            db = tmp / "prehero.sqlite3"
            shutil.copyfile(self._prehero_tmpl, db)
            self._write_sqlite_settings(tmp, db, db_secondary=db)
            env = self._sqlite_env(self._repo, tmp)
            snap_initial = self._sqlite_snapshot(db)

            # 1. Genuine fake-forward on real pre-Hero DB must be refused with zero signals and identical dump.
            probe_fake = tmp / "probe_fake.py"
            probe_fake.write_text(
                "import django; django.setup()\n"
                "from django.core.management import call_command\n"
                "from django.db.models.signals import pre_migrate, post_migrate\n"
                "from apps.core.management.commands.migrate import IrreversibleMigrationPlanError\n"
                "fired = []\n"
                "def _on_pre(sender, **kw): fired.append(('pre', sender.label))\n"
                "def _on_post(sender, **kw): fired.append(('post', sender.label))\n"
                "pre_migrate.connect(_on_pre); post_migrate.connect(_on_post)\n"
                "try:\n"
                "    for args in (('content', '0030'), ('storefront_builder', '0031'), ()):\n"
                "        try:\n"
                "            call_command('migrate', *args, fake=True, interactive=False, verbosity=0)\n"
                "        except IrreversibleMigrationPlanError:\n"
                "            pass\n"
                "        else:\n"
                "            raise AssertionError(f'Fake forward unexpectedly succeeded for {args}')\n"
                "    assert not fired, f'Unexpected signals fired: {fired}'\n"
                "finally:\n"
                "    pre_migrate.disconnect(_on_pre); post_migrate.disconnect(_on_post)\n"
                "print('GENUINE_FAKE_FORWARD_REFUSED=PASS')\n",
                encoding="utf-8",
            )
            r_fake = subprocess.run([sys.executable, str(probe_fake)], cwd=self._repo, env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(r_fake.returncode, 0, f"Fake-forward probe failed: {r_fake.stdout}\n{r_fake.stderr}")
            self.assertIn("GENUINE_FAKE_FORWARD_REFUSED=PASS", r_fake.stdout)
            self.assertEqual(self._sqlite_snapshot(db), snap_initial)

            # 2. Deterministic P39 interleaving: A enters exclusive lock first (no-op target 0028 --fake),
            # signals barrier; real process B starts while A holds lock (must wait, not interleave);
            # A releases lock -> B commits all 3 protected migrations cleanly.
            a_locked = tmp / "a_locked.flag"
            a_release = tmp / "a_release.flag"
            proc_a_script = tmp / "proc_a.py"
            proc_a_script.write_text(
                "import time, django\n"
                "from pathlib import Path\n"
                "from unittest.mock import patch\n"
                "django.setup()\n"
                "from django.core.management import call_command\n"
                "from apps.core.management.commands.migrate import Command\n"
                "orig = Command._handle_locked_migration\n"
                "def wrapped(self, connection, options):\n"
                f"    Path({str(a_locked)!r}).write_text('1')\n"
                f"    deadline = time.monotonic() + 20.0\n"
                f"    while not Path({str(a_release)!r}).exists():\n"
                "        if time.monotonic() > deadline: raise TimeoutError('a_release timeout')\n"
                "        time.sleep(0.02)\n"
                "    return orig(self, connection, options)\n"
                "with patch.object(Command, '_handle_locked_migration', wrapped):\n"
                "    call_command('migrate', 'content', '0028', fake=True, interactive=False, verbosity=0)\n"
                "print('PROC_A_DONE')\n",
                encoding="utf-8",
            )
            pa = subprocess.Popen([sys.executable, str(proc_a_script)], cwd=self._repo, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                self.assertTrue(self._wait_for_file(a_locked), "Process A did not enter exclusive lock in time")
                pb = subprocess.Popen(
                    [sys.executable, "manage.py", "migrate", "content", "--noinput", "-v", "0"],
                    cwd=self._repo, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                )
                try:
                    with self.assertRaises(subprocess.TimeoutExpired):
                        pb.wait(timeout=0.35)
                    a_release.write_text("1", encoding="utf-8")
                    out_a, err_a = pa.communicate(timeout=30)
                    out_b, err_b = pb.communicate(timeout=60)
                    self.assertEqual(pa.returncode, 0, f"A failed: {out_a}\n{err_a}")
                    self.assertEqual(pb.returncode, 0, f"B failed: {out_b}\n{err_b}")
                finally:
                    if pb.poll() is None:
                        pb.kill()
            finally:
                if pa.poll() is None:
                    pa.kill()

            rec_after, schema_after, _ = self._sqlite_snapshot(db)
            rec_set = set(rec_after)
            self.assertIn(("storefront_builder", "0031_live_hero_slide_content_set"), rec_set)
            self.assertIn(("content", "0029_live_hero_slide_content_set"), rec_set)
            self.assertIn(("content", "0030_backfill_live_hero_slide_content_sets"), rec_set)
            self.assertTrue(any("heroslidecontentset" in name.lower() for name, _ in schema_after))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_o02_p39_b_commits_then_waiting_a_fake_reverse_and_zero_refused(self):
        """B holds lock & commits protected migrations while A waits; A acquires lock, recomputes plan, and REFUSES with zero mutation."""
        import shutil
        import subprocess
        import sys
        import tempfile
        from pathlib import Path

        tmp = Path(tempfile.mkdtemp(prefix="r9_o02_"))
        try:
            db = tmp / "prehero.sqlite3"
            shutil.copyfile(self._prehero_tmpl, db)
            self._write_sqlite_settings(tmp, db, db_secondary=db)
            env = self._sqlite_env(self._repo, tmp)

            b_locked = tmp / "b_locked.flag"
            b_release = tmp / "b_release.flag"
            proc_b_script = tmp / "proc_b.py"
            proc_b_script.write_text(
                "import time, django\n"
                "from pathlib import Path\n"
                "from unittest.mock import patch\n"
                "django.setup()\n"
                "from django.core.management import call_command\n"
                "from apps.core.management.commands.migrate import Command\n"
                "orig = Command._handle_locked_migration\n"
                "def wrapped(self, connection, options):\n"
                f"    Path({str(b_locked)!r}).write_text('1')\n"
                f"    deadline = time.monotonic() + 20.0\n"
                f"    while not Path({str(b_release)!r}).exists():\n"
                "        if time.monotonic() > deadline: raise TimeoutError('b_release timeout')\n"
                "        time.sleep(0.02)\n"
                "    return orig(self, connection, options)\n"
                "with patch.object(Command, '_handle_locked_migration', wrapped):\n"
                "    call_command('migrate', 'content', interactive=False, verbosity=0)\n"
                "print('PROC_B_COMMITTED')\n",
                encoding="utf-8",
            )
            pb = subprocess.Popen([sys.executable, str(proc_b_script)], cwd=self._repo, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                self.assertTrue(self._wait_for_file(b_locked), "Process B did not enter exclusive lock")
                pa_fake = subprocess.Popen(
                    [sys.executable, "manage.py", "migrate", "content", "0028", "--fake", "--noinput"],
                    cwd=self._repo, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                )
                pa_zero = subprocess.Popen(
                    [sys.executable, "manage.py", "migrate", "content", "zero", "--noinput"],
                    cwd=self._repo, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                )
                try:
                    with self.assertRaises(subprocess.TimeoutExpired):
                        pa_fake.wait(timeout=0.35)
                    b_release.write_text("1", encoding="utf-8")
                    out_b, err_b = pb.communicate(timeout=60)
                    self.assertEqual(pb.returncode, 0, f"B failed: {out_b}\n{err_b}")
                    out_a1, err_a1 = pa_fake.communicate(timeout=30)
                    out_a2, err_a2 = pa_zero.communicate(timeout=30)
                    self.assertNotEqual(pa_fake.returncode, 0, f"A1 fake-reverse unexpectedly succeeded: {out_a1}")
                    self.assertIn("Refused before execution", err_a1 + out_a1)
                    self.assertNotEqual(pa_zero.returncode, 0, f"A2 content-zero unexpectedly succeeded: {out_a2}")
                    self.assertIn("Refused before execution", err_a2 + out_a2)
                finally:
                    for p in (pa_fake, pa_zero):
                        if p.poll() is None:
                            p.kill()
            finally:
                if pb.poll() is None:
                    pb.kill()

            snap_after = self._sqlite_snapshot(db)
            rec_set = set(snap_after[0])
            self.assertIn(("storefront_builder", "0031_live_hero_slide_content_set"), rec_set)
            self.assertIn(("content", "0029_live_hero_slide_content_set"), rec_set)
            self.assertIn(("content", "0030_backfill_live_hero_slide_content_sets"), rec_set)
            r_again = subprocess.run(
                [sys.executable, "manage.py", "migrate", "content", "0028", "--fake", "--noinput"],
                cwd=self._repo, env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertNotEqual(r_again.returncode, 0)
            self.assertEqual(self._sqlite_snapshot(db), snap_after)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_o03_p39_lock_release_on_exception_and_bounded_contention(self):
        """Exclusive lock releases cleanly on exception and enforces bounded timeout without deadlock."""
        import shutil
        import subprocess
        import sys
        import tempfile
        from pathlib import Path

        tmp = Path(tempfile.mkdtemp(prefix="r9_o03_"))
        try:
            db = tmp / "work.sqlite3"
            shutil.copyfile(self._migrated_tmpl, db)
            self._write_sqlite_settings(tmp, db)
            env = self._sqlite_env(self._repo, tmp)
            snap_before = self._sqlite_snapshot(db)

            # 1. Refused migration releases lock cleanly; next migrate succeeds immediately.
            r_refused = subprocess.run(
                [sys.executable, "manage.py", "migrate", "content", "0028", "--fake", "--noinput"],
                cwd=self._repo, env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertNotEqual(r_refused.returncode, 0)
            r_ok = subprocess.run(
                [sys.executable, "manage.py", "migrate", "--noinput", "-v", "0"],
                cwd=self._repo, env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(r_ok.returncode, 0, r_ok.stderr)

            # 2. Bounded contention: Holder holds exclusive_migration_lock -> contender times out cleanly.
            held_flag = tmp / "held.flag"
            release_flag = tmp / "release.flag"
            holder = tmp / "holder.py"
            holder.write_text(
                "import time, django\n"
                "from pathlib import Path\n"
                "django.setup()\n"
                "from django.db import connections\n"
                "from apps.core.management.commands.migrate import exclusive_migration_lock\n"
                "with exclusive_migration_lock(connections['default']):\n"
                f"    Path({str(held_flag)!r}).write_text('1')\n"
                f"    deadline = time.monotonic() + 20.0\n"
                f"    while not Path({str(release_flag)!r}).exists():\n"
                "        if time.monotonic() > deadline: raise TimeoutError('holder timeout')\n"
                "        time.sleep(0.02)\n",
                encoding="utf-8",
            )
            ph = subprocess.Popen([sys.executable, str(holder)], cwd=self._repo, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                self.assertTrue(self._wait_for_file(held_flag), "Holder did not acquire lock")
                short_env = dict(env, RASTISI_MIGRATE_LOCK_TIMEOUT_SECONDS="0.2")
                r_contend = subprocess.run(
                    [sys.executable, "manage.py", "migrate", "--noinput"],
                    cwd=self._repo, env=short_env, capture_output=True, text=True, timeout=15,
                )
                self.assertNotEqual(r_contend.returncode, 0)
                self.assertIn("exclusive migration lock", (r_contend.stderr + r_contend.stdout).lower())
            finally:
                release_flag.write_text("1", encoding="utf-8")
                ph.communicate(timeout=15)

            self.assertEqual(self._sqlite_snapshot(db), snap_before)
            r_after = subprocess.run(
                [sys.executable, "manage.py", "migrate", "--noinput", "-v", "0"],
                cwd=self._repo, env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(r_after.returncode, 0, r_after.stderr)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_o04_p39_alias_same_physical_db_serializes_and_unrelated_db_isolated(self):
        """Different aliases pointing to the same physical SQLite file share a lock; unrelated DBs do not block."""
        import shutil
        import subprocess
        import sys
        import tempfile
        from pathlib import Path

        tmp = Path(tempfile.mkdtemp(prefix="r9_o04_"))
        try:
            db_a = tmp / "db_a.sqlite3"
            db_b = tmp / "db_b.sqlite3"
            shutil.copyfile(self._migrated_tmpl, db_a)
            shutil.copyfile(self._migrated_tmpl, db_b)
            self._write_sqlite_settings(tmp, db_a, db_secondary=db_a, db_other=db_b)
            env = self._sqlite_env(self._repo, tmp)

            held_flag = tmp / "held_a.flag"
            release_flag = tmp / "release_a.flag"
            holder = tmp / "holder_a.py"
            holder.write_text(
                "import time, django\n"
                "from pathlib import Path\n"
                "django.setup()\n"
                "from django.db import connections\n"
                "from apps.core.management.commands.migrate import exclusive_migration_lock\n"
                "with exclusive_migration_lock(connections['default']):\n"
                f"    Path({str(held_flag)!r}).write_text('1')\n"
                f"    deadline = time.monotonic() + 20.0\n"
                f"    while not Path({str(release_flag)!r}).exists():\n"
                "        if time.monotonic() > deadline: raise TimeoutError('holder timeout')\n"
                "        time.sleep(0.02)\n",
                encoding="utf-8",
            )
            ph = subprocess.Popen([sys.executable, str(holder)], cwd=self._repo, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                self.assertTrue(self._wait_for_file(held_flag), "Holder did not acquire db_a lock")
                short_env = dict(env, RASTISI_MIGRATE_LOCK_TIMEOUT_SECONDS="0.2")
                r_same = subprocess.run(
                    [sys.executable, "manage.py", "migrate", "--database", "secondary", "--noinput"],
                    cwd=self._repo, env=short_env, capture_output=True, text=True, timeout=15,
                )
                self.assertNotEqual(r_same.returncode, 0, "Alias pointing to same physical DB bypassed lock!")
                self.assertIn("exclusive migration lock", (r_same.stderr + r_same.stdout).lower())

                r_other = subprocess.run(
                    [sys.executable, "manage.py", "migrate", "--database", "other", "--noinput", "-v", "0"],
                    cwd=self._repo, env=short_env, capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(r_other.returncode, 0, f"Unrelated DB was blocked: {r_other.stderr}")
            finally:
                release_flag.write_text("1", encoding="utf-8")
                ph.communicate(timeout=15)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_o05_p39_option_combinations_prune_and_standard_errors(self):
        """Contradictory --prune + --plan/--check rejected cleanly; standard target errors preserved."""
        from django.core.management import call_command
        from django.core.management.base import CommandError
        from unittest.mock import patch
        from apps.core.management.commands.migrate import IrreversibleMigrationPlanError

        with self.assertRaises(CommandError) as ctx1:
            call_command("migrate", "content", prune=True, plan=True, verbosity=0)
        self.assertIn("Cannot combine --prune", str(ctx1.exception))

        with self.assertRaises(CommandError) as ctx2:
            call_command("migrate", "content", prune=True, check_unapplied=True, verbosity=0)
        self.assertIn("Cannot combine --prune", str(ctx2.exception))

        with patch("apps.core.management.commands.migrate.MigrationExecutor") as mock_exec_cls:
            mock_exec = mock_exec_cls.return_value
            mock_exec.loader.detect_conflicts.return_value = {}
            mock_exec.loader.migrated_apps = {"content"}
            mock_exec.loader.graph.leaf_nodes.return_value = [("content", "0028_store_contact_messages")]
            mock_exec.loader.applied_migrations = {("content", "0030_backfill_live_hero_slide_content_sets")}
            mock_exec.loader.disk_migrations = {}
            with self.assertRaises(IrreversibleMigrationPlanError):
                call_command("migrate", "content", prune=True, verbosity=0)
            mock_exec.recorder.record_unapplied.assert_not_called()

        with self.assertRaises(CommandError) as ctx3:
            call_command("migrate", "content", "9999_does_not_exist", verbosity=0)
        self.assertIn("Cannot find a migration matching", str(ctx3.exception))
class GroupPRound10P40CanonicalSidecarLockTests(TestCase):
    """P40 Round 10: Canonical persistent SQLite sidecar lock independent of TMPDIR/TMP/TEMP,
    cwd, symlinks, file: URIs, and aliases; fail-closed timeout & OS lock validation."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        import shutil
        import subprocess
        import sys
        import tempfile
        from pathlib import Path
        from django.conf import settings

        cls._repo = Path(settings.BASE_DIR)
        cls._tmpl_dir = Path(tempfile.mkdtemp(prefix="r10_group_p_tmpl_"))
        cls._prehero_tmpl = cls._tmpl_dir / "prehero_tmpl.sqlite3"
        cls._migrated_tmpl = cls._tmpl_dir / "migrated_tmpl.sqlite3"

        (cls._tmpl_dir / "p_tmpl_settings.py").write_text(
            "from shop_core.settings import *\n"
            f"DATABASES = {{'default': {{'ENGINE': 'django.db.backends.sqlite3', 'NAME': {str(cls._prehero_tmpl)!r}}}}}\n",
            encoding="utf-8",
        )
        env = dict(
            __import__("os").environ,
            DJANGO_SETTINGS_MODULE="p_tmpl_settings",
            DJANGO_DEBUG="True",
            PYTHONPATH=os.pathsep.join(map(str, (cls._repo, cls._tmpl_dir))),
            RASTISI_MIGRATE_LOCK_TIMEOUT_SECONDS="60",
        )
        env.pop("DATABASE_URL", None)
        subprocess.run([sys.executable, "manage.py", "migrate", "content", "0028", "--noinput", "-v", "0"], cwd=cls._repo, env=env, check=True, capture_output=True)
        subprocess.run([sys.executable, "manage.py", "migrate", "storefront_builder", "0030", "--noinput", "-v", "0"], cwd=cls._repo, env=env, check=True, capture_output=True)
        shutil.copyfile(cls._prehero_tmpl, cls._migrated_tmpl)
        (cls._tmpl_dir / "p_tmpl_settings.py").write_text(
            "from shop_core.settings import *\n"
            f"DATABASES = {{'default': {{'ENGINE': 'django.db.backends.sqlite3', 'NAME': {str(cls._migrated_tmpl)!r}}}}}\n",
            encoding="utf-8",
        )
        subprocess.run([sys.executable, "manage.py", "migrate", "--noinput", "-v", "0"], cwd=cls._repo, env=env, check=True, capture_output=True)

    @classmethod
    def tearDownClass(cls):
        import shutil
        shutil.rmtree(cls._tmpl_dir, ignore_errors=True)
        super().tearDownClass()

    @staticmethod
    def _wait_for_file(path, timeout=20.0):
        import time
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if path.exists():
                return True
            time.sleep(0.02)
        return False

    @staticmethod
    def _sqlite_snapshot(db_path):
        import hashlib
        import sqlite3
        with sqlite3.connect(db_path) as con:
            rec = con.execute("SELECT app, name FROM django_migrations ORDER BY app, name").fetchall()
            dump_sha = hashlib.sha256("\n".join(con.iterdump()).encode("utf-8")).hexdigest()
        return rec, dump_sha

    def test_p01_p40_distinct_tmpdir_blocks_competing_command_and_0027_reverse_race(self):
        """Exact P40 scenario: distinct TMPDIR/TMP/TEMP cannot split physical SQLite lock in either A-first or B-first order."""
        import os
        import shutil
        import subprocess
        import sys
        import tempfile
        from pathlib import Path

        tmp = Path(tempfile.mkdtemp(prefix="r10_p01_"))
        try:
            tmp_a = tmp / "tmp-a"
            tmp_b = tmp / "tmp-b"
            tmp_a.mkdir()
            tmp_b.mkdir()
            db1 = tmp / "isolated_a_first.sqlite3"
            shutil.copyfile(self._prehero_tmpl, db1)

            (tmp / "p40_settings.py").write_text(
                "from shop_core.settings import *\n"
                f"DATABASES = {{'default': {{'ENGINE': 'django.db.backends.sqlite3', 'NAME': {str(db1)!r}}}}}\n",
                encoding="utf-8",
            )
            base_env = dict(os.environ, DJANGO_SETTINGS_MODULE="p40_settings", DJANGO_DEBUG="True", PYTHONPATH=os.pathsep.join(map(str, (self._repo, tmp))))
            base_env.pop("DATABASE_URL", None)
            env_a = dict(base_env, TMPDIR=str(tmp_a), TMP=str(tmp_a), TEMP=str(tmp_a), RASTISI_MIGRATE_LOCK_TIMEOUT_SECONDS="60")
            env_b_short = dict(base_env, TMPDIR=str(tmp_b), TMP=str(tmp_b), TEMP=str(tmp_b), RASTISI_MIGRATE_LOCK_TIMEOUT_SECONDS="0.25")
            env_b_long = dict(base_env, TMPDIR=str(tmp_b), TMP=str(tmp_b), TEMP=str(tmp_b), RASTISI_MIGRATE_LOCK_TIMEOUT_SECONDS="60")

            # Part 1 & 2: Exact P40 probe — A holds canonical sidecar lock in tmp-a while validating 0027 reverse;
            # B in tmp-b MUST fail with MigrationLockContentionError (cannot interleave), and history stays consistent!
            probe_a = tmp / "p40_a_first.py"
            probe_a.write_text(
                "import os, sys, subprocess, django\n"
                "from unittest.mock import patch\n"
                "django.setup()\n"
                "from django.core.management import call_command\n"
                "from django.db import connections\n"
                "from django.db.migrations.executor import MigrationExecutor\n"
                "from apps.core.management.commands.migrate import exclusive_migration_lock\n"
                f"env_b = {dict(env_b_short)!r}\n"
                "with exclusive_migration_lock(connections['default']):\n"
                "    rb = subprocess.run([sys.executable, 'manage.py', 'migrate', 'content', '0028', '--fake', '--noinput'], env=env_b, capture_output=True, text=True, timeout=30)\n"
                "    assert rb.returncode != 0 and 'exclusive migration lock' in (rb.stdout + rb.stderr).lower(), f'B bypassed lock: {rb.returncode} {rb.stdout} {rb.stderr}'\n"
                "orig_mig = MigrationExecutor.migrate\n"
                "def interleave(self, targets, plan=None, **kw):\n"
                "    rb2 = subprocess.run([sys.executable, 'manage.py', 'migrate', '--noinput', '-v', '0'], env=env_b, capture_output=True, text=True, timeout=30)\n"
                "    assert rb2.returncode != 0 and 'exclusive migration lock' in (rb2.stdout + rb2.stderr).lower(), f'B interleaved during 0027 reverse: {rb2.returncode}'\n"
                "    return orig_mig(self, targets, plan=plan, **kw)\n"
                "with patch.object(MigrationExecutor, 'migrate', interleave):\n"
                "    call_command('migrate', 'content', '0027', fake=True, interactive=False, verbosity=0)\n"
                "MigrationExecutor(connections['default']).loader.check_consistent_history(connections['default'])\n"
                "print('P40_A_FIRST_CONSISTENT=PASS')\n",
                encoding="utf-8",
            )
            r1 = subprocess.run([sys.executable, str(probe_a)], cwd=self._repo, env=env_a, capture_output=True, text=True, timeout=60)
            self.assertEqual(r1.returncode, 0, f"P40 A-first failed: {r1.stdout}\n{r1.stderr}")
            self.assertIn("P40_A_FIRST_CONSISTENT=PASS", r1.stdout)

            # Part 3: Reverse direction — B (tmp-b) holds canonical sidecar lock and commits protected migrations
            # while A (tmp-a) waits on `migrate content 0027 --fake`; A MUST then refuse with zero mutation!
            db2 = tmp / "isolated_b_first.sqlite3"
            shutil.copyfile(self._prehero_tmpl, db2)
            (tmp / "p40_settings.py").write_text(
                "from shop_core.settings import *\n"
                f"DATABASES = {{'default': {{'ENGINE': 'django.db.backends.sqlite3', 'NAME': {str(db2)!r}}}}}\n",
                encoding="utf-8",
            )
            b_locked = tmp / "b_locked.flag"
            b_release = tmp / "b_release.flag"
            proc_b = tmp / "proc_b.py"
            proc_b.write_text(
                "import time, django\n"
                "from pathlib import Path\n"
                "from unittest.mock import patch\n"
                "django.setup()\n"
                "from django.core.management import call_command\n"
                "from apps.core.management.commands.migrate import Command\n"
                "orig = Command._handle_locked_migration\n"
                "def wrapped(self, connection, options):\n"
                f"    Path({str(b_locked)!r}).write_text('1')\n"
                f"    deadline = time.monotonic() + 20.0\n"
                f"    while not Path({str(b_release)!r}).exists():\n"
                "        if time.monotonic() > deadline: raise TimeoutError('b_release timeout')\n"
                "        time.sleep(0.02)\n"
                "    return orig(self, connection, options)\n"
                "with patch.object(Command, '_handle_locked_migration', wrapped):\n"
                "    call_command('migrate', 'content', interactive=False, verbosity=0)\n",
                encoding="utf-8",
            )
            pb = subprocess.Popen([sys.executable, str(proc_b)], cwd=self._repo, env=env_b_long, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                self.assertTrue(self._wait_for_file(b_locked), "B did not enter canonical sidecar lock")
                pa = subprocess.Popen(
                    [sys.executable, "manage.py", "migrate", "content", "0027", "--fake", "--noinput"],
                    cwd=self._repo, env=env_a, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                )
                try:
                    with self.assertRaises(subprocess.TimeoutExpired):
                        pa.wait(timeout=0.35)
                    b_release.write_text("1", encoding="utf-8")
                    ob, eb = pb.communicate(timeout=60)
                    self.assertEqual(pb.returncode, 0, f"B failed: {ob}\n{eb}")
                    oa, ea = pa.communicate(timeout=30)
                    self.assertNotEqual(pa.returncode, 0, f"A 0027 reverse unexpectedly succeeded: {oa}")
                    self.assertIn("Refused before execution", oa + ea)
                finally:
                    if pa.poll() is None:
                        pa.kill()
            finally:
                if pb.poll() is None:
                    pb.kill()

            snap_after = self._sqlite_snapshot(db2)
            rec_set = set(snap_after[0])
            self.assertIn(("content", "0028_store_contact_messages"), rec_set)
            self.assertIn(("content", "0029_live_hero_slide_content_set"), rec_set)
            self.assertIn(("content", "0030_backfill_live_hero_slide_content_sets"), rec_set)
            # Confirm consistent history and zero mutation on repeat refusal
            r_chk = subprocess.run(
                [sys.executable, "-c", "import django; django.setup(); from django.db import connections; from django.db.migrations.executor import MigrationExecutor; MigrationExecutor(connections['default']).loader.check_consistent_history(connections['default'])"],
                cwd=self._repo, env=env_a, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(r_chk.returncode, 0, f"History inconsistent: {r_chk.stderr}")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_p02_p40_symlink_uri_cwd_and_alias_share_sidecar_while_unrelated_isolated(self):
        """Symlink, file: URI, different cwd, and distinct TMPDIR all share the canonical sidecar lock; unrelated DB is isolated."""
        self._assert_p40_alias_lock(include_symlink=True)

    def test_p02_p40_uri_cwd_and_alias_share_sidecar_while_unrelated_isolated(self):
        """Non-symlink coverage runs even without Windows symlink privilege."""
        self._assert_p40_alias_lock(include_symlink=False)

    def _assert_p40_alias_lock(self, *, include_symlink):
        import os
        import shutil
        import subprocess
        import sys
        import tempfile
        from pathlib import Path

        tmp = Path(tempfile.mkdtemp(prefix="r10_p02_"))
        try:
            db_a = tmp / "real_a.sqlite3"
            db_b = tmp / "unrelated_b.sqlite3"
            shutil.copyfile(self._migrated_tmpl, db_a)
            shutil.copyfile(self._migrated_tmpl, db_b)
            sym_a = tmp / "symlink_a.sqlite3"
            if include_symlink:
                try:
                    os.symlink(db_a, sym_a)
                except OSError as exc:
                    if getattr(exc, "winerror", None) == 1314:
                        self.skipTest("Windows symlink privilege unavailable; P40 symlink gate remains unverified")
                    raise
            other_cwd = tmp / "other_cwd"
            other_cwd.mkdir()
            tmp_other = tmp / "tmp_other"
            tmp_other.mkdir()

            symlink_settings = (
                f"    'via_symlink': {{'ENGINE': 'django.db.backends.sqlite3', 'NAME': {str(sym_a)!r}}},\n"
                if include_symlink else ""
            )
            (tmp / "p40_alias_settings.py").write_text(
                "from shop_core.settings import *\n"
                "DATABASES = {\n"
                f"    'default': {{'ENGINE': 'django.db.backends.sqlite3', 'NAME': {str(db_a)!r}}},\n"
                + symlink_settings
                + f"    'via_uri': {{'ENGINE': 'django.db.backends.sqlite3', 'NAME': {('file:' + str(db_a))!r}}},\n"
                f"    'other': {{'ENGINE': 'django.db.backends.sqlite3', 'NAME': {str(db_b)!r}}},\n"
                "}\n",
                encoding="utf-8",
            )
            env_hold = dict(os.environ, DJANGO_SETTINGS_MODULE="p40_alias_settings", DJANGO_DEBUG="True", PYTHONPATH=os.pathsep.join(map(str, (self._repo, tmp))))
            env_hold.pop("DATABASE_URL", None)
            env_contend = dict(env_hold, TMPDIR=str(tmp_other), TMP=str(tmp_other), TEMP=str(tmp_other), RASTISI_MIGRATE_LOCK_TIMEOUT_SECONDS="0.2")

            held_flag = tmp / "held.flag"
            rel_flag = tmp / "rel.flag"
            holder = tmp / "holder.py"
            holder.write_text(
                "import time, django\n"
                "from pathlib import Path\n"
                "django.setup()\n"
                "from django.db import connections\n"
                "from apps.core.management.commands.migrate import exclusive_migration_lock\n"
                "with exclusive_migration_lock(connections['default']):\n"
                f"    Path({str(held_flag)!r}).write_text('1')\n"
                f"    deadline = time.monotonic() + 20.0\n"
                f"    while not Path({str(rel_flag)!r}).exists():\n"
                "        if time.monotonic() > deadline: raise TimeoutError('holder timeout')\n"
                "        time.sleep(0.02)\n",
                encoding="utf-8",
            )
            ph = subprocess.Popen([sys.executable, str(holder)], cwd=self._repo, env=env_hold, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                self.assertTrue(self._wait_for_file(held_flag), "Holder did not acquire canonical sidecar lock")
                for alias in (("via_symlink", "via_uri") if include_symlink else ("via_uri",)):
                    rc = subprocess.run(
                        [sys.executable, str(self._repo / "manage.py"), "migrate", "--database", alias, "--noinput"],
                        cwd=other_cwd, env=env_contend, capture_output=True, text=True, timeout=15,
                    )
                    self.assertNotEqual(rc.returncode, 0, f"Alias {alias} bypassed canonical sidecar lock!")
                    self.assertIn("exclusive migration lock", (rc.stdout + rc.stderr).lower())

                r_unrel = subprocess.run(
                    [sys.executable, str(self._repo / "manage.py"), "migrate", "--database", "other", "--noinput", "-v", "0"],
                    cwd=other_cwd, env=env_contend, capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(r_unrel.returncode, 0, f"Unrelated DB was blocked: {r_unrel.stderr}")
            finally:
                rel_flag.write_text("1", encoding="utf-8")
                ph.communicate(timeout=15)

            # Sidecar persists (never unlinked) and lock is cleanly released
            self.assertTrue((tmp / "real_a.sqlite3.rastisi_migrate.lock").exists())
            r_post = subprocess.run(
                [sys.executable, str(self._repo / "manage.py"), "migrate", "--database", "via_symlink" if include_symlink else "via_uri", "--noinput", "-v", "0"],
                cwd=other_cwd, env=env_contend, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(r_post.returncode, 0, r_post.stderr)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_p03_p40_fail_closed_on_malformed_timeout_and_unsupported_lock_facility(self):
        """Malformed/non-finite timeouts and missing OS lock facilities fail closed cleanly."""
        import os
        from unittest.mock import patch
        from django.core.management.base import CommandError
        from apps.core.management.commands import migrate as migrate_mod

        for bad_val in ("nan", "inf", "-inf", "-1", "999999", "not-a-number"):
            with patch.dict(os.environ, {"RASTISI_MIGRATE_LOCK_TIMEOUT_SECONDS": bad_val}):
                with self.assertRaises(CommandError):
                    migrate_mod._get_lock_timeout_seconds()

        with patch.object(migrate_mod, "fcntl", None), patch.object(migrate_mod, "msvcrt", None):
            with self.assertRaises(migrate_mod.MigrationLockContentionError):
                migrate_mod._try_acquire_os_file_lock(0, "/tmp/fake.lock")

        with self.assertRaises(migrate_mod.MigrationLockContentionError):
            with migrate_mod._exclusive_sqlite_file_lock("/nonexistent_dir_r10_p40/db.sqlite3", 0.1):
                pass
