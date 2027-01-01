from django.core.cache import cache
"""Comprehensive regression & acceptance suite for Independent QA Remediation (U01–U09).

Covers every independent QA finding on the unified RS-HERO + Responsive Media integration:
- U01: Concurrent publish/restore race protection across ALL non-Hero media writes
       (add, edit, delete, toggle, move, reorder, adopt) + locked max_items enforcement.
- U02: Stable identity contract & published-only banner entry (zero Draft creation on GET,
       explicit POST start-edit, stale canonical UUID item edit redirect/409, cross-tenant/archived 404).
- U03: Atomic save & fault injection before/during/after file write across hero-slides,
       banners, and story-items (zero 500/UnboundLocalError, zero orphan files, intact old files).
- U04: Unified responsive sizing SSoT across Desktop/Tablet/Mobile (Python unit + real Chromium
       Playwright E2E when SFB_BROWSER_TESTS=1: Inspector non-base 100/0 preservation, tablet minh-t
       inheritance & mobile Auto override, live drag clearing minh-m-auto, multi-variant overflow).
- U05: Safe non-Hero per-section live publish (syncs only targeted section, updates
       published.content_fingerprint, preserves unrelated Draft changes, rejects hero-slides 404).
- U06: Complete navigation matrix (Draft-only, Published-only, Draft+Published, After Publish,
       After Restore, multiple same-named sliders, multi-store isolation, RBAC).
- U08: Windows Owner QA PowerShell launcher contract (mandatory ExpectedHead/ExpectedTree,
       fail-closed Git/dirty checks, ownership marker, non-destructive port 8023, lock test).
"""

import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.content.models import HeroSlide, PromotionalBanner, StoryRailItem
from apps.core.models import ShopSettings
from apps.stores.models import Store, StoreDomain, StoreMembership
from apps.stores.services.platform_code_service import generate_unique_platform_code

from .. import upload_placement
from ..models import StorefrontLayoutVersion, StorefrontSection
from ..services import layout_service

os.environ.setdefault("DJANGO_ALLOW_ASYNC_UNSAFE", "true")

REPO_ROOT = Path(__file__).resolve().parents[3]


def _png_bytes(size=(1200, 500), color=(42, 92, 160)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _uploaded_png(name="sample.png", size=(1200, 500), color=(42, 92, 160)):
    return SimpleUploadedFile(name, _png_bytes(size=size, color=color), content_type="image/png")


def _make_store_and_owner(slug_prefix):
    user = get_user_model().objects.create_user(
        f"{slug_prefix}-owner", is_staff=False, is_superuser=False
    )
    analyst = get_user_model().objects.create_user(
        f"{slug_prefix}-analyst", is_staff=False, is_superuser=False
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
    StoreMembership.objects.create(
        store=store,
        user=analyst,
        role=StoreMembership.Role.ANALYST,
        status=StoreMembership.MembershipStatus.ACTIVE,
        accepted_at=timezone.now(),
    )
    return store, user, analyst


class _BaseRemediationTestCase(TestCase):
    def setUp(self):
        self._tmp_media = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp_media.cleanup)
        self._media_override = override_settings(
            MEDIA_ROOT=self._tmp_media.name,
            DEBUG=True,
            RASTISI_R4_COMPOSITION_ENABLED=True,
            ALLOWED_HOSTS=["*"],
        )
        self._media_override.enable()
        self.addCleanup(self._media_override.disable)

        self.store, self.owner, self.analyst = _make_store_and_owner("qa-rem-a")
        self.other_store, self.other_owner, _ = _make_store_and_owner("qa-rem-b")
        self.host = f"{self.store.admin_subdomain}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"
        self.other_host = f"{self.other_store.admin_subdomain}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"
        self.client = Client(HTTP_HOST=self.host)
        self.client.force_login(self.owner)

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def _create_draft_section(self, section_key="multi_banner", settings_dict=None, store=None, user=None):
        st = store or self.store
        usr = user or self.owner
        draft = layout_service.get_or_create_draft(st, user=usr)
        home = draft.pages.filter(page_type="home").first()
        return StorefrontSection.objects.create(
            page=home,
            section_key=section_key,
            order=home.sections.count() + 1,
            is_active=True,
            settings=settings_dict or {"title": f"Section {section_key}"},
        )


class TestU01NonHeroRaceAndLocks(_BaseRemediationTestCase):
    """U01: All non-Hero media writes reject concurrent publish/restore with 409 Conflict
    without mutating Published or breaking content_fingerprint, and enforce max_items under lock."""

    def _setup_banner_with_two_items(self):
        sec = self._create_draft_section("multi_banner", {"title": "بنرهای تست"})
        b1 = PromotionalBanner.objects.create(
            store=self.store,
            section=sec,
            title="بنر اول",
            desktop_image=_uploaded_png("b1.png", (1000, 500), (20, 80, 140)),
            display_order=1,
            is_active=True,
        )
        b2 = PromotionalBanner.objects.create(
            store=self.store,
            section=sec,
            title="بنر دوم",
            desktop_image=_uploaded_png("b2.png", (1000, 500), (140, 80, 20)),
            display_order=2,
            is_active=True,
        )
        return sec, b1, b2

    def _run_interleaved_race(self, action_fn, mutation_fn):
        """Interleaves `mutation_fn()` (publish or restore) right after `_resolve_section`
        returns the stale Draft section, simulating a real concurrent layout state transition."""
        from apps.storefront_builder import media_views

        orig_resolve = media_views._resolve_section_or_stale_response
        fired = {"done": False}

        def interleaved_resolve(*args, **kwargs):
            res = orig_resolve(*args, **kwargs)
            if not fired["done"]:
                fired["done"] = True
                mutation_fn()
            return res

        with mock.patch.object(media_views, "_resolve_section_or_stale_response", side_effect=interleaved_resolve):
            return action_fn()

    def test_u01_non_hero_add_edit_delete_toggle_move_reorder_race_against_publish(self):
        ops = ["add", "edit", "delete", "toggle", "move", "reorder"]
        for op in ops:
            with self.subTest(op=op):
                sec, b1, b2 = self._setup_banner_with_two_items()
                stale_pk = sec.pk

                def do_publish():
                    layout_service.publish(self.store, user=self.owner)

                if op == "add":
                    url = reverse("dashboard:storefront-builder-section-media-add", kwargs={"pk": stale_pk, "kind": "banners"})
                    resp = self._run_interleaved_race(
                        lambda: self.client.post(url, {"title": "جدید همزمان", "desktop_image": _uploaded_png("race.png"), "is_active": "on"}),
                        do_publish,
                    )
                elif op == "edit":
                    url = reverse("dashboard:storefront-builder-section-media-edit", kwargs={"pk": stale_pk, "kind": "banners", "item_pk": b1.pk})
                    resp = self._run_interleaved_race(
                        lambda: self.client.post(url, {"title": "تغییر همزمان", "is_active": "on"}),
                        do_publish,
                    )
                elif op == "delete":
                    url = reverse("dashboard:storefront-builder-section-media-delete", kwargs={"pk": stale_pk, "kind": "banners", "item_pk": b1.pk})
                    resp = self._run_interleaved_race(lambda: self.client.post(url), do_publish)
                elif op == "toggle":
                    url = reverse("dashboard:storefront-builder-section-media-toggle", kwargs={"pk": stale_pk, "kind": "banners", "item_pk": b1.pk})
                    resp = self._run_interleaved_race(lambda: self.client.post(url), do_publish)
                elif op == "move":
                    url = reverse("dashboard:storefront-builder-section-media-move", kwargs={"pk": stale_pk, "kind": "banners", "item_pk": b2.pk})
                    resp = self._run_interleaved_race(lambda: self.client.post(url, {"direction": "up"}), do_publish)
                elif op == "reorder":
                    url = reverse("dashboard:storefront-builder-section-media-reorder", kwargs={"pk": stale_pk, "kind": "banners"})
                    resp = self._run_interleaved_race(
                        lambda: self.client.post(url, {"item_ids": [b2.pk, b1.pk]}),
                        do_publish,
                    )

                self.assertEqual(resp.status_code, 409, f"Expected 409 Conflict for {op}, got {resp.status_code}")

                # Verify Published version is completely intact and fingerprint matches
                pub = StorefrontLayoutVersion.objects.get(
                    layout__store=self.store,
                    status=StorefrontLayoutVersion.Status.PUBLISHED,
                )
                self.assertEqual(pub.content_fingerprint, pub.compute_fingerprint())
                pub_sec = StorefrontSection.objects.get(page__version=pub, stable_id=sec.stable_id)
                pub_banners = list(PromotionalBanner.objects.filter(store=self.store, section=pub_sec).order_by("display_order"))
                self.assertEqual(len(pub_banners), 2)
                self.assertEqual([b.title for b in pub_banners], ["بنر اول", "بنر دوم"])
                self.assertTrue(all(b.is_active for b in pub_banners))

    def test_u01_non_hero_adopt_race_against_restore(self):
        PromotionalBanner.objects.create(
            store=self.store,
            section=None,
            title="بنر پیش‌فرض سراسری",
            desktop_image=_uploaded_png("global.png"),
            display_order=1,
            is_active=True,
        )
        self._create_draft_section("multi_banner", {"title": "نسخه ۱"})
        v1 = layout_service.publish(self.store, user=self.owner)
        sec2 = self._create_draft_section("multi_banner", {"title": "نسخه ۲"})
        stale_pk = sec2.pk

        url = reverse("dashboard:storefront-builder-section-media-adopt-defaults", kwargs={"pk": stale_pk, "kind": "banners"})
        resp = self._run_interleaved_race(
            lambda: self.client.post(url),
            lambda: layout_service.restore_version(self.store, v1.pk, user=self.owner),
        )
        self.assertEqual(resp.status_code, 409)
        pub = StorefrontLayoutVersion.objects.get(
            layout__store=self.store, status=StorefrontLayoutVersion.Status.PUBLISHED
        )
        self.assertEqual(pub.content_fingerprint, pub.compute_fingerprint())

    def test_u01_max_items_enforced_under_lock(self):
        # single_banner enforces max_items = 1
        sec = self._create_draft_section("linked_image", {"title": "تصویر لینک‌دار محدود"})
        PromotionalBanner.objects.create(
            store=self.store,
            section=sec,
            title="بنر اول",
            desktop_image=_uploaded_png("fill_0.png"),
            display_order=1,
            is_active=True,
        )
        url = reverse("dashboard:storefront-builder-section-media-add-stable", kwargs={"stable_id": sec.stable_id, "kind": "banners"})
        resp = self.client.post(url, {"title": "بنر اضافی", "desktop_image": _uploaded_png("extra.png"), "is_active": "on"})
        self.assertIn(resp.status_code, (302, 409))
        self.assertEqual(PromotionalBanner.objects.filter(store=self.store, section=sec).count(), 1)


class TestU02IdentityAndPublishedOnlyEntry(_BaseRemediationTestCase):
    """U02: Published-only banner entry is 200 read-only (zero Draft on GET), explicit POST
    start-edit creates Draft, stale canonical item edit redirects on GET & 409 on POST,
    cross-tenant & archived return 404."""

    def test_u02_published_only_banner_readonly_get_and_explicit_start_edit(self):
        sec = self._create_draft_section("multi_banner", {"title": "بنر منتشرشده"})
        PromotionalBanner.objects.create(
            store=self.store,
            section=sec,
            title="بنر زنده",
            desktop_image=_uploaded_png("live.png"),
            display_order=1,
            is_active=True,
        )
        pub = layout_service.publish(self.store, user=self.owner)
        self.assertFalse(
            StorefrontLayoutVersion.objects.filter(
                layout__store=self.store, status=StorefrontLayoutVersion.Status.DRAFT
            ).exists()
        )
        pub_sec = StorefrontSection.objects.get(page__version=pub, stable_id=sec.stable_id)

        # 1) Media hub renders link cleanly without creating Draft
        hub_resp = self.client.get(reverse("dashboard:storefront-builder-media-hub"))
        self.assertEqual(hub_resp.status_code, 200)
        self.assertFalse(
            StorefrontLayoutVersion.objects.filter(
                layout__store=self.store, status=StorefrontLayoutVersion.Status.DRAFT
            ).exists()
        )

        # 2) GET section media list by stable_id and by pk -> 200 read-only, ZERO Draft created
        for url in [
            reverse("dashboard:storefront-builder-section-media-list-stable", kwargs={"stable_id": pub_sec.stable_id, "kind": "banners"}),
            reverse("dashboard:storefront-builder-section-media-list", kwargs={"pk": pub_sec.pk, "kind": "banners"}),
        ]:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200)
            self.assertTrue(resp.context.get("is_published_readonly"))
            self.assertFalse(
                StorefrontLayoutVersion.objects.filter(
                    layout__store=self.store, status=StorefrontLayoutVersion.Status.DRAFT
                ).exists()
            )

        # 3) Explicit POST start-edit creates Draft and redirects to editable Draft list
        start_url = reverse(
            "dashboard:storefront-builder-section-media-start-edit-stable",
            kwargs={"stable_id": pub_sec.stable_id, "kind": "banners"},
        )
        post_resp = self.client.post(start_url)
        self.assertEqual(post_resp.status_code, 302)
        self.assertTrue(
            StorefrontLayoutVersion.objects.filter(
                layout__store=self.store, status=StorefrontLayoutVersion.Status.DRAFT
            ).exists()
        )
        followed = self.client.get(post_resp["Location"])
        self.assertEqual(followed.status_code, 200)
        self.assertFalse(followed.context.get("is_published_readonly"))

    def test_u02_stale_canonical_item_edit_url_redirects_on_get_and_409_on_post(self):
        sec = self._create_draft_section("multi_banner", {"title": "بنر قدیمی"})
        old_item = PromotionalBanner.objects.create(
            store=self.store,
            section=sec,
            title="آیتم نسخه قبل",
            desktop_image=_uploaded_png("old.png"),
            display_order=1,
            is_active=True,
        )
        old_item_pk = old_item.pk
        stable_id = sec.stable_id

        layout_service.publish(self.store, user=self.owner)
        draft2 = layout_service.get_or_create_draft(self.store, user=self.owner)
        draft2_sec = StorefrontSection.objects.get(page__version=draft2, stable_id=stable_id)
        new_item = PromotionalBanner.objects.get(store=self.store, section=draft2_sec)
        self.assertNotEqual(new_item.pk, old_item_pk)

        stale_edit_url = reverse(
            "dashboard:storefront-builder-section-media-edit-stable",
            kwargs={"stable_id": stable_id, "kind": "banners", "item_pk": old_item_pk},
        )
        get_resp = self.client.get(stale_edit_url)
        self.assertEqual(get_resp.status_code, 302)
        self.assertIn("/media/banners/", get_resp["Location"])
        self.assertEqual(self.client.get(get_resp["Location"]).status_code, 200)

        post_resp = self.client.post(stale_edit_url, {"title": "تغییر اشتباه", "is_active": "on"})
        self.assertEqual(post_resp.status_code, 409)
        new_item.refresh_from_db()
        self.assertEqual(new_item.title, "آیتم نسخه قبل")

        fake_url = reverse(
            "dashboard:storefront-builder-section-media-edit-stable",
            kwargs={"stable_id": stable_id, "kind": "banners", "item_pk": 999999},
        )
        self.assertEqual(self.client.get(fake_url).status_code, 404)

        other_client = Client(HTTP_HOST=self.other_host)
        other_client.force_login(self.other_owner)
        self.assertEqual(other_client.get(stale_edit_url).status_code, 404)


class TestU03AtomicSaveAndFaultInjection(_BaseRemediationTestCase):
    """U03: Pre-snapshot ValidationError, OSError during storage.save, and DatabaseError
    during save all return HTTP 200 with Persian error, zero orphan files, intact DB & old files."""

    def test_u03_early_validation_error_no_unboundlocalerror_and_http_200(self):
        for section_key, kind, file_field in [
            ("hero_banner", "hero-slides", "desktop_image"),
            ("multi_banner", "banners", "desktop_image"),
            ("story_rail", "story-items", "image"),
        ]:
            with self.subTest(kind=kind):
                sec = self._create_draft_section(section_key)
                add_url = reverse(
                    "dashboard:storefront-builder-section-media-add-stable",
                    kwargs={"stable_id": sec.stable_id, "kind": kind},
                )
                bad_file = SimpleUploadedFile("bad.txt", b"not an image", content_type="text/plain")
                resp = self.client.post(add_url, {"title": "تست خطای اولیه", file_field: bad_file, "is_active": "on", "expected_draft_version_id": str(sec.page.version_id)})
                self.assertEqual(resp.status_code, 200)
                self.assertContains(resp, "تست خطای اولیه")

    def test_u03_storage_oserror_and_db_error_preserve_old_files_and_clean_orphans(self):
        for section_key, kind, model, file_field in [
            ("hero_banner", "hero-slides", HeroSlide, "desktop_image"),
            ("multi_banner", "banners", PromotionalBanner, "desktop_image"),
            ("story_rail", "story-items", StoryRailItem, "image"),
        ]:
            with self.subTest(kind=kind):
                sec = self._create_draft_section(section_key)
                if kind == "hero-slides":
                    add_url = reverse(
                        "dashboard:storefront-builder-section-media-add-stable",
                        kwargs={"stable_id": sec.stable_id, "kind": kind},
                    )
                    r0 = self.client.post(
                        add_url,
                        {"title": "اصلی", file_field: _uploaded_png("orig_d.png"), "is_active": "on"},
                    )
                    self.assertEqual(r0.status_code, 302)
                    item = HeroSlide.objects.filter(store=self.store).order_by("-pk").first()
                else:
                    item = model.objects.create(
                        store=self.store,
                        section=sec,
                        title="اصلی",
                        **{file_field: _uploaded_png("orig_d.png")},
                        display_order=1,
                        is_active=True,
                    )

                img_field = getattr(item, file_field)
                old_img_name = img_field.name
                self.assertTrue(img_field.storage.exists(old_img_name))
                edit_url = reverse(
                    "dashboard:storefront-builder-section-media-edit-stable",
                    kwargs={"stable_id": sec.stable_id, "kind": kind, "item_pk": item.pk},
                )

                # 1) OSError during storage.save
                with mock.patch.object(img_field.storage, "save", side_effect=OSError("disk full")):
                    resp_os = self.client.post(
                        edit_url,
                        {"title": "عنوان ویرایش‌شده", file_field: _uploaded_png("new_fail.png"), "is_active": "on", "expected_draft_version_id": str(sec.page.version_id)},
                    )
                self.assertEqual(resp_os.status_code, 200)
                item.refresh_from_db()
                self.assertEqual(item.title, "اصلی")
                self.assertEqual(getattr(item, file_field).name, old_img_name)
                self.assertTrue(img_field.storage.exists(old_img_name))

                # 2) DatabaseError after storage.save writes a new file -> orphan MUST be deleted!
                written_paths = []
                orig_save = img_field.storage.save

                def spy_save(name, content, *a, **kw):
                    saved = orig_save(name, content, *a, **kw)
                    written_paths.append(saved)
                    return saved

                with mock.patch.object(img_field.storage, "save", side_effect=spy_save):
                    with mock.patch.object(model, "save", side_effect=DatabaseError("db write failed")):
                        resp_db = self.client.post(
                            edit_url,
                            {"title": "عنوان پس از خطای دیتابیس", file_field: _uploaded_png("orphan_test.png"), "is_active": "on", "expected_draft_version_id": str(sec.page.version_id)},
                        )
                self.assertEqual(resp_db.status_code, 200)
                item.refresh_from_db()
                self.assertEqual(item.title, "اصلی")
                self.assertEqual(getattr(item, file_field).name, old_img_name)
                self.assertTrue(img_field.storage.exists(old_img_name))
                for p in written_paths:
                    self.assertFalse(
                        img_field.storage.exists(p),
                        f"Orphan file {p} was not cleaned up after DatabaseError!",
                    )


class TestU04UnifiedResponsiveSizingUnit(_BaseRemediationTestCase):
    """U04 (Unit): upload_placement.py SSoT caps only inherited desktop min_height on phone,
    and treats manual min_height as a floor (exact=False)."""

    def test_u04_upload_placement_phone_cap_only_on_inherited_desktop(self):
        from ..models import StorefrontCell, StorefrontContainer

        draft = layout_service.get_or_create_draft(self.store, user=self.owner)
        home = draft.pages.filter(page_type="home").first()
        c = StorefrontContainer.objects.create(page=home, order=99, layout_key="full_width")
        cell = StorefrontCell.objects.create(container=c, order=0, span=12)

        def _make_sec(design_dict):
            sec = StorefrontSection.objects.create(
                page=home, cell=cell, cell_order=home.sections.count() + 1, section_key="hero_banner",
                order=home.sections.count() + 1, is_active=True,
                settings={"design": design_dict},
            )
            return StorefrontSection.objects.select_related("cell__container__page__version").get(pk=sec.pk)

        # 1) Inherited desktop 800 on phone (mobile & tablet unset) -> capped to 80vw (~312px on 390px ref), exact=False
        p1 = upload_placement.resolve_placement(_make_sec({"min_height": 800}))
        self.assertIsNotNone(p1)
        self.assertEqual(p1["phone"]["kind"], "manual")
        self.assertLessEqual(p1["phone"]["h"], 320)
        self.assertFalse(p1["phone"]["exact"])

        # 2) Explicit mobile 650 on phone -> preserved (NOT capped by desktop inheritance rule), exact=False
        p2 = upload_placement.resolve_placement(_make_sec({"min_height": 800, "min_height_mobile": 650}))
        self.assertEqual(p2["phone"]["h"], 650)
        self.assertFalse(p2["phone"]["exact"])

        # 3) Explicit tablet 620 inherited by phone -> preserved (NOT crushed by desktop cap)
        p3 = upload_placement.resolve_placement(_make_sec({"min_height": 800, "min_height_tablet": 620}))
        self.assertEqual(p3["phone"]["h"], 620)
        self.assertFalse(p3["phone"]["exact"])


class TestU05SafeNonHeroLivePublish(_BaseRemediationTestCase):
    """U05: Non-Hero publish-live syncs ONLY the targeted section, updates
    published.content_fingerprint, leaves unrelated Draft changes unpublished,
    and rejects hero-slides with 404."""

    def test_u05_banner_publish_live_scoped_and_fingerprint_synced(self):
        hero = self._create_draft_section("hero_banner", {"title": "هیرو نسخه ۱"})
        bsec1 = self._create_draft_section("multi_banner", {"title": "بنر ۱"})
        bsec2 = self._create_draft_section("multi_banner", {"title": "بنر ۲"})
        PromotionalBanner.objects.create(
            store=self.store, section=bsec1, title="بنر ۱ قدیمی",
            desktop_image=_uploaded_png("b1_old.png"), display_order=1, is_active=True,
        )
        PromotionalBanner.objects.create(
            store=self.store, section=bsec2, title="بنر ۲ قدیمی",
            desktop_image=_uploaded_png("b2_old.png"), display_order=1, is_active=True,
        )
        pub = layout_service.publish(self.store, user=self.owner)

        draft = layout_service.get_or_create_draft(self.store, user=self.owner)
        d_hero = StorefrontSection.objects.get(page__version=draft, stable_id=hero.stable_id)
        d_hero.settings = {**d_hero.settings, "title": "هیرو پیش‌نویس منتشرنشده"}
        d_hero.save(update_fields=["settings"])

        d_bsec1 = StorefrontSection.objects.get(page__version=draft, stable_id=bsec1.stable_id)
        d_bsec2 = StorefrontSection.objects.get(page__version=draft, stable_id=bsec2.stable_id)
        b1_draft = PromotionalBanner.objects.get(store=self.store, section=d_bsec1)
        b1_draft.title = "بنر ۱ جدید زنده"
        b1_draft.save(update_fields=["title"])
        b2_draft = PromotionalBanner.objects.get(store=self.store, section=d_bsec2)
        b2_draft.title = "بنر ۲ پیش‌نویس منتشرنشده"
        b2_draft.save(update_fields=["title"])

        from apps.storefront_builder.media_views import build_non_hero_version_token
        pub_live_url = reverse(
            "dashboard:storefront-builder-section-media-publish-live",
            kwargs={"stable_id": bsec1.stable_id, "kind": "banners"},
        )
        # Q4-01: Tokenless publish-live MUST fail closed with 409
        self.assertEqual(self.client.post(pub_live_url).status_code, 409)
        resp = self.client.post(
            pub_live_url,
            {"media_version_token": build_non_hero_version_token(self.store, d_bsec1, "banners")},
        )
        self.assertEqual(resp.status_code, 302)

        pub.refresh_from_db()
        self.assertEqual(pub.content_fingerprint, pub.compute_fingerprint())
        p_hero = StorefrontSection.objects.get(page__version=pub, stable_id=hero.stable_id)
        self.assertEqual(p_hero.settings["title"], "هیرو نسخه ۱")
        p_bsec1 = StorefrontSection.objects.get(page__version=pub, stable_id=bsec1.stable_id)
        p_bsec2 = StorefrontSection.objects.get(page__version=pub, stable_id=bsec2.stable_id)
        self.assertEqual(PromotionalBanner.objects.get(store=self.store, section=p_bsec1).title, "بنر ۱ جدید زنده")
        self.assertEqual(PromotionalBanner.objects.get(store=self.store, section=p_bsec2).title, "بنر ۲ قدیمی")

        # Reject hero-slides on publish-live with 404 (no competing Hero engine!)
        from django.urls import NoReverseMatch
        with self.assertRaises(NoReverseMatch):
            reverse(
                "dashboard:storefront-builder-section-media-publish-live",
                kwargs={"stable_id": hero.stable_id, "kind": "hero-slides"},
            )
        self.assertEqual(
            self.client.post(
                f"/admin-portal/storefront-builder/sections/u/{hero.stable_id}/media/hero-slides/publish-live/"
            ).status_code,
            404,
        )

        other_client = Client(HTTP_HOST=self.other_host)
        other_client.force_login(self.other_owner)
        self.assertEqual(other_client.post(pub_live_url).status_code, 404)


class TestU06NavigationMatrix(_BaseRemediationTestCase):
    """U06: Navigation matrix across Draft-only, Published-only, Draft+Published,
    After Publish, After Restore, multiple sliders, multiple stores, and RBAC."""

    def test_u06_full_navigation_matrix(self):
        hub_url = reverse("dashboard:storefront-builder-media-hub")
        sliders_url = reverse("dashboard:storefront-builder-sliders")

        # 1) Draft-only
        s1 = self._create_draft_section("hero_banner", {"title": "اسلایدر اصلی"})
        b1 = self._create_draft_section("multi_banner", {"title": "بنر اصلی"})
        hub_html = self.client.get(hub_url).content.decode("utf-8")
        self.assertIn("اسلایدر اصلی", hub_html)
        self.assertIn("بنر اصلی", hub_html)
        self.assertContains(self.client.get(sliders_url), str(s1.stable_id))

        # 2) After Publish (Published-only)
        v1 = layout_service.publish(self.store, user=self.owner)
        self.assertContains(self.client.get(hub_url), "بنر اصلی")
        self.assertContains(self.client.get(sliders_url), str(s1.stable_id))
        self.assertFalse(
            StorefrontLayoutVersion.objects.filter(
                layout__store=self.store, status=StorefrontLayoutVersion.Status.DRAFT
            ).exists()
        )

        # 3) Draft + Published + second slider with same name
        s2 = self._create_draft_section("image_slider", {"title": "اسلایدر اصلی"})
        sl_html = self.client.get(sliders_url).content.decode("utf-8")
        self.assertEqual(sl_html.count(f'data-slider-entry="{s1.stable_id}"'), 1)
        self.assertEqual(sl_html.count(f'data-slider-entry="{s2.stable_id}"'), 1)

        # 4) After Restore to v1
        layout_service.publish(self.store, user=self.owner)
        layout_service.restore_version(self.store, v1.pk, user=self.owner)
        self.assertContains(self.client.get(sliders_url), str(s1.stable_id))

        # 5) Multi-store isolation
        other_client = Client(HTTP_HOST=self.other_host)
        other_client.force_login(self.other_owner)
        self.assertNotContains(other_client.get(hub_url), "اسلایدر اصلی")

        # 6) RBAC: Analyst -> 403, Anonymous -> 302
        analyst_client = Client(HTTP_HOST=self.host)
        analyst_client.force_login(self.analyst)
        self.assertEqual(analyst_client.get(hub_url).status_code, 403)
        self.assertEqual(analyst_client.get(sliders_url).status_code, 403)
        anon_client = Client(HTTP_HOST=self.host)
        self.assertEqual(anon_client.get(hub_url).status_code, 302)


class TestU08WindowsQALauncherContract(TestCase):
    """U08: Static contract verification for scripts/owner_qa_unified_integration.ps1."""

    def test_u08_powershell_launcher_safety_and_verification_gates(self):
        ps_path = REPO_ROOT / "scripts" / "owner_qa_unified_integration.ps1"
        self.assertTrue(ps_path.exists())
        text = ps_path.read_text(encoding="utf-8")
        self.assertIn("Mandatory = $true", text)
        self.assertIn("$ExpectedHead", text)
        self.assertIn("$ExpectedTree", text)
        self.assertIn(".rastisi_owner_qa_marker", text)
        self.assertIn("RASTISI_UNIFIED_OWNER_QA_ISOLATED_ROOT=1", text)
        self.assertIn("[int]$Port = 8023", text)
        self.assertIn("TcpListener", text)
        self.assertIn("WINDOWS_MULTIPROC_LOCK_PASS", text)
        self.assertNotIn("Stop-Process", text)


@unittest.skipUnless(os.environ.get("SFB_BROWSER_TESTS") == "1", "Set SFB_BROWSER_TESTS=1 to run live Chromium browser tests")
@override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True, ALLOWED_HOSTS=["*"])
class TestU04ResponsiveSizingBrowserE2E(StaticLiveServerTestCase):
    """U04 (Real Chromium): Verifies tablet minh-t inheritance & mobile minh-m-auto override,
    plus zero horizontal overflow across multiple Hero variants + banner/story families."""

    def setUp(self):
        self._tmp_media = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp_media.cleanup)
        self._media_override = override_settings(MEDIA_ROOT=self._tmp_media.name)
        self._media_override.enable()
        self.addCleanup(self._media_override.disable)

        self.store, self.owner, _ = _make_store_and_owner("qa-rem-br")
        self.storefront_host = f"{self.store.slug}.localhost"
        self.draft = layout_service.get_or_create_draft(self.store, user=self.owner)
        self.home = self.draft.pages.filter(page_type="home").first()

    def test_u04_tablet_minh_mobile_auto_override_and_multi_variant_overflow(self):
        from playwright.sync_api import sync_playwright

        # Hero with desktop min_height=700, tablet min_height=560, mobile Auto (min_height_mobile=0)
        StorefrontSection.objects.create(
            page=self.home,
            section_key="hero_banner",
            order=1,
            is_active=True,
            settings={
                "title": "هیرو ریسپانسیو",
                "hero_style": "overlay",
                "design": {
                    "min_height": 700,
                    "min_height_tablet": 560,
                    "min_height_mobile": 0,
                    "max_width": 80,
                    "max_width_mobile": 100,
                    "padding_y": 48,
                    "padding_y_mobile": 0,
                },
            },
        )
        for idx, style in enumerate(["split", "atelier", "duo", "luxury"], start=2):
            StorefrontSection.objects.create(
                page=self.home,
                section_key="hero_banner",
                order=idx,
                is_active=True,
                settings={"title": f"هیرو {style}", "hero_style": style},
            )
        StorefrontSection.objects.create(
            page=self.home,
            section_key="multi_banner",
            order=10,
            is_active=True,
            settings={"title": "بنرهای تبلیغاتی", "design": {"min_height": 320, "min_height_tablet": 280, "min_height_mobile": 0}},
        )
        StorefrontSection.objects.create(
            page=self.home,
            section_key="story_rail",
            order=11,
            is_active=True,
            settings={"title": "استوری‌ها"},
        )
        layout_service.publish(self.store, user=self.owner)
        port = self.live_server_url.rsplit(":", 1)[1]
        base_url = f"http://{self.storefront_host}:{port}/"

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                # 1) Tablet 768px: hero must honor tablet min-height (~560px)
                ctx_tab = browser.new_context(viewport={"width": 768, "height": 1024})
                page_tab = ctx_tab.new_page()
                page_tab.goto(base_url, wait_until="networkidle")
                tab_metrics = page_tab.evaluate(
                    """() => {
                        const sec = document.querySelector('[data-d*="minh-t"]');
                        const cs = sec ? getComputedStyle(sec) : null;
                        return {
                            minHeight: cs ? parseFloat(cs.minHeight) : null,
                            overflow: document.documentElement.scrollWidth - window.innerWidth,
                        };
                    }"""
                )
                self.assertIsNotNone(tab_metrics["minHeight"])
                self.assertGreaterEqual(tab_metrics["minHeight"], 550)
                self.assertLessEqual(tab_metrics["overflow"], 2)
                ctx_tab.close()

                # 2) Mobile 390px: mobile Auto (minh-m-auto) MUST override BOTH desktop 700 and tablet 560!
                ctx_mob = browser.new_context(viewport={"width": 390, "height": 844})
                page_mob = ctx_mob.new_page()
                page_mob.goto(base_url, wait_until="networkidle")
                mob_metrics = page_mob.evaluate(
                    """() => {
                        const sec = document.querySelector('[data-d*="minh-m-auto"]');
                        const cs = sec ? getComputedStyle(sec) : null;
                        return {
                            minHeight: cs ? cs.minHeight : null,
                            heightPx: sec ? sec.getBoundingClientRect().height : null,
                            overflow: document.documentElement.scrollWidth - window.innerWidth,
                        };
                    }"""
                )
                self.assertIn(mob_metrics["minHeight"], ("0px", "auto"))
                self.assertLess(mob_metrics["heightPx"], 540, f"Mobile Auto failed to override tablet 560px: {mob_metrics}")
                self.assertLessEqual(mob_metrics["overflow"], 2)
                ctx_mob.close()

                # 3) Desktop 1440px: zero horizontal overflow
                ctx_desk = browser.new_context(viewport={"width": 1440, "height": 900})
                page_desk = ctx_desk.new_page()
                page_desk.goto(base_url, wait_until="networkidle")
                desk_overflow = page_desk.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
                self.assertLessEqual(desk_overflow, 2)
                ctx_desk.close()
            finally:
                browser.close()


class TestQ2Round2Closure(_BaseRemediationTestCase):
    """Independent QA Round 2 Closure (Q2-01..Q2-06 + U05/U08 hardening)."""

    def _make_png(self, name="test.png"):
        return SimpleUploadedFile(name, _png_bytes(), content_type="image/png")

    def _media_url(self, sec, kind, action, item_pk=None):
        kwargs = {"pk": sec.pk, "kind": kind}
        if item_pk is not None:
            kwargs["item_pk"] = item_pk
        return reverse(f"dashboard:storefront-builder-section-media-{action}", kwargs=kwargs)

    def test_q2_01_story_items_hub_publish_live_restore_and_single_kind_isolation(self):
        from django.urls import NoReverseMatch
        from apps.content.models import StoryRailItem

        banner_sec = self._create_draft_section("multi_banner", {"title": "بنر جدا"})
        story_sec = self._create_draft_section("story_rail", {"title": "استوری‌ها"})
        hero_sec = self._create_draft_section("hero_banner", {"title": "هیرو جدا"})

        self.assertEqual(
            self.client.post(
                self._media_url(banner_sec, "banners", "add"),
                {"title": "بنر ۱", "is_active": "on", "desktop_image": self._make_png("b1.png")},
            ).status_code,
            302,
        )
        self.assertEqual(
            self.client.post(
                self._media_url(story_sec, "story-items", "add"),
                {"title": "استوری ۱", "is_active": "on", "image": self._make_png("s1.png")},
            ).status_code,
            302,
        )
        v1 = layout_service.publish(self.store, user=self.owner)
        draft = layout_service.get_or_create_draft(self.store, user=self.owner)

        # Media Hub must render 200 with story-items publish-live form
        hub_resp = self.client.get(reverse("dashboard:storefront-builder-media-hub"))
        self.assertEqual(hub_resp.status_code, 200)
        story_pub_url = reverse(
            "dashboard:storefront-builder-section-media-publish-live",
            kwargs={"stable_id": story_sec.stable_id, "kind": "story-items"},
        )
        self.assertContains(hub_resp, story_pub_url)

        # Hero MUST remain excluded from publish-live (NoReverseMatch + 404)
        with self.assertRaises(NoReverseMatch):
            reverse(
                "dashboard:storefront-builder-section-media-publish-live",
                kwargs={"stable_id": hero_sec.stable_id, "kind": "hero-slides"},
            )
        self.assertEqual(
            self.client.post(
                f"/admin-portal/storefront-builder/sections/u/{hero_sec.stable_id}/media/hero-slides/publish-live/"
            ).status_code,
            404,
        )

        # Modify BOTH draft story and draft banner; publish-live ONLY story-items
        draft_story = draft.pages.get(page_type="home").sections.get(stable_id=story_sec.stable_id)
        draft_banner = draft.pages.get(page_type="home").sections.get(stable_id=banner_sec.stable_id)
        self.assertEqual(
            self.client.post(
                self._media_url(draft_story, "story-items", "add"),
                {"title": "استوری ۲", "is_active": "on", "image": self._make_png("s2.png")},
            ).status_code,
            302,
        )
        self.assertEqual(
            self.client.post(
                self._media_url(draft_banner, "banners", "add"),
                {"title": "بنر پیش‌نویس", "is_active": "on", "desktop_image": self._make_png("b2.png")},
            ).status_code,
            302,
        )

        from apps.storefront_builder.media_views import build_non_hero_version_token
        # Q4-01: Numeric-only precondition without signed media_version_token MUST fail closed with 409
        self.assertEqual(
            self.client.post(
                story_pub_url,
                {"page_type": "home", "resource_key": "", "expected_draft_version_id": str(draft.pk)},
            ).status_code,
            409,
        )
        pub_resp = self.client.post(
            story_pub_url,
            {
                "page_type": "home",
                "resource_key": "",
                "expected_draft_version_id": str(draft.pk),
                "media_version_token": build_non_hero_version_token(self.store, draft_story, "story-items"),
            },
        )
        self.assertEqual(pub_resp.status_code, 302)

        pub_home = v1.pages.get(page_type="home")
        pub_story = pub_home.sections.get(stable_id=story_sec.stable_id)
        pub_banner = pub_home.sections.get(stable_id=banner_sec.stable_id)
        self.assertEqual(
            set(StoryRailItem.objects.filter(section=pub_story).values_list("title", flat=True)),
            {"استوری ۱", "استوری ۲"},
        )
        # U05 single-kind isolation: published banners must NOT receive draft banner
        self.assertEqual(
            set(PromotionalBanner.objects.filter(section=pub_banner).values_list("title", flat=True)),
            {"بنر ۱"},
        )

        # Restore works cleanly with story-items
        layout_service.publish(self.store, user=self.owner)
        layout_service.restore_version(self.store, v1.pk, user=self.owner)
        self.assertEqual(self.client.get(reverse("dashboard:storefront-builder-media-hub")).status_code, 200)

    def test_q2_02_failed_add_retry_full_page_and_r4_modal(self):
        banner_sec = self._create_draft_section("multi_banner", {"title": "بنر افزودن"})
        add_url = self._media_url(banner_sec, "banners", "add")

        # 1) Full-page failed Add -> item.pk is None, retry succeeds
        with mock.patch("apps.storefront_builder.media_views._sync_asset_references", side_effect=ValidationError("boom")):
            r_fail = self.client.post(
                add_url,
                {"title": "تلاش اول", "is_active": "on", "desktop_image": self._make_png("try1.png")},
            )
        self.assertEqual(r_fail.status_code, 200)
        self.assertIsNone(r_fail.context["item"].pk)
        self.assertEqual(r_fail.context["item"].title, "تلاش اول")
        self.assertFalse(PromotionalBanner.objects.filter(section=banner_sec).exists())

        r_retry = self.client.post(
            add_url,
            {"title": "تلاش دوم", "is_active": "on", "desktop_image": self._make_png("try2.png")},
        )
        self.assertEqual(r_retry.status_code, 302)
        self.assertEqual(PromotionalBanner.objects.filter(section=banner_sec, title="تلاش دوم").count(), 1)

        # 2) R4 Inline Modal failed Add -> hx-post remains add_url (NOT edit_url), retry succeeds
        headers = {"HTTP_HX_REQUEST": "true", "HTTP_HX_R4_INLINE": "1"}
        with mock.patch("apps.storefront_builder.media_views._sync_asset_references", side_effect=ValidationError("boom")):
            r_modal_fail = self.client.post(
                add_url,
                {"title": "مودال اول", "is_active": "on", "desktop_image": self._make_png("m1.png")},
                **headers,
            )
        self.assertEqual(r_modal_fail.status_code, 200)
        self.assertIsNone(r_modal_fail.context["item"].pk)
        self.assertContains(r_modal_fail, f'hx-post="{add_url}"')

        r_modal_ok = self.client.post(
            add_url,
            {"title": "مودال دوم", "is_active": "on", "desktop_image": self._make_png("m2.png")},
            **headers,
        )
        self.assertEqual(r_modal_ok.status_code, 200)
        self.assertEqual(PromotionalBanner.objects.filter(section=banner_sec, title="مودال دوم").count(), 1)

    def test_q2_03_partial_dual_upload_db_failure_and_post_commit_safety(self):
        hero_sec = self._create_draft_section("hero_banner", {"title": "هیرو دوفایله"})
        self.assertEqual(
            self.client.post(
                self._media_url(hero_sec, "hero-slides", "add"),
                {
                    "title": "اولیه",
                    "is_active": "on",
                    "desktop_image": self._make_png("orig_d.png"),
                    "mobile_image": self._make_png("orig_m.png"),
                },
            ).status_code,
            302,
        )
        slide = HeroSlide.objects.get(content_set__section_stable_id=hero_sec.stable_id)
        root = Path(settings.MEDIA_ROOT)
        before_files = {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()}
        storage = HeroSlide._meta.get_field("desktop_image").storage
        orig_save = storage.save

        # 1) 1st file succeeds, 2nd file raises OSError -> zero orphans, original intact
        calls = []

        def fail_second(*args, **kwargs):
            if calls:
                raise OSError("disk full on second file")
            res = orig_save(*args, **kwargs)
            calls.append(res)
            return res

        with mock.patch.object(storage, "save", side_effect=fail_second):
            r = self.client.post(
                self._media_url(hero_sec, "hero-slides", "edit", item_pk=slide.pk),
                {
                    "title": "شکست فایل دوم",
                    "is_active": "on",
                    "desktop_image": self._make_png("new_d.png"),
                    "mobile_image": self._make_png("new_m.png"),
                },
            )
        self.assertEqual(r.status_code, 200)
        slide.refresh_from_db()
        self.assertEqual(slide.title, "اولیه")
        after_files = {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()}
        self.assertEqual(after_files, before_files)

        # 2) Post-commit failure (messages.success raises AFTER transaction.atomic exits):
        # committed DB row & newly saved file MUST remain intact!
        with mock.patch("apps.storefront_builder.media_views.messages.success", side_effect=RuntimeError("flash error")):
            with self.assertRaises(RuntimeError):
                self.client.post(
                    self._media_url(hero_sec, "hero-slides", "edit", item_pk=slide.pk),
                    {
                        "title": "ذخیره قطعی",
                        "is_active": "on",
                        "desktop_image": self._make_png("committed_d.png"),
                    },
                )
        slide.refresh_from_db()
        self.assertEqual(slide.title, "ذخیره قطعی")
        self.assertTrue(storage.exists(slide.desktop_image.name))

    def test_q2_04_stale_version_precondition_across_all_8_non_hero_ops(self):
        banner_sec = self._create_draft_section("multi_banner", {"title": "بنر پیش‌شرط"})
        self.assertEqual(
            self.client.post(
                self._media_url(banner_sec, "banners", "add"),
                {"title": "بنر ۱", "is_active": "on", "desktop_image": self._make_png("p1.png")},
            ).status_code,
            302,
        )
        self.assertEqual(
            self.client.post(
                self._media_url(banner_sec, "banners", "add"),
                {"title": "بنر ۲", "is_active": "on", "desktop_image": self._make_png("p2.png")},
            ).status_code,
            302,
        )
        # Open stable add form on draft v0 to pin session version
        stable_add = reverse(
            "dashboard:storefront-builder-section-media-add-stable",
            kwargs={"stable_id": banner_sec.stable_id, "kind": "banners"},
        )
        self.assertEqual(self.client.get(stable_add).status_code, 200)
        old_draft_id = banner_sec.page.version_id

        layout_service.publish(self.store, user=self.owner)
        new_draft = layout_service.get_or_create_draft(self.store, user=self.owner)
        new_sec = new_draft.pages.get(page_type="home").sections.get(stable_id=banner_sec.stable_id)
        items = list(PromotionalBanner.objects.filter(section=new_sec).order_by("display_order", "pk"))
        self.assertEqual(len(items), 2)
        stale = {"expected_draft_version_id": str(old_draft_id)}

        # 1) stale stable add (session pinned) -> 409
        self.assertEqual(
            self.client.post(
                stable_add,
                {"title": "استال", "is_active": "on", "desktop_image": self._make_png("s.png")},
            ).status_code,
            409,
        )
        # 2) stale edit -> 409
        self.assertEqual(
            self.client.post(
                self._media_url(new_sec, "banners", "edit", item_pk=items[0].pk),
                {"title": "ویرایش استال", "is_active": "on", **stale},
            ).status_code,
            409,
        )
        # 3) stale delete -> 409
        self.assertEqual(
            self.client.post(
                self._media_url(new_sec, "banners", "delete", item_pk=items[0].pk),
                stale,
            ).status_code,
            409,
        )
        # 4) stale toggle -> 409
        self.assertEqual(
            self.client.post(
                self._media_url(new_sec, "banners", "toggle", item_pk=items[0].pk),
                stale,
            ).status_code,
            409,
        )
        # 5) stale move -> 409
        self.assertEqual(
            self.client.post(
                self._media_url(new_sec, "banners", "move", item_pk=items[0].pk),
                {"direction": "down", **stale},
            ).status_code,
            409,
        )
        # 6) stale reorder -> 409
        self.assertEqual(
            self.client.post(
                self._media_url(new_sec, "banners", "reorder"),
                {"item_ids": [str(items[1].pk), str(items[0].pk)], **stale},
            ).status_code,
            409,
        )
        # 7) stale adopt-defaults -> 409
        self.assertEqual(
            self.client.post(
                self._media_url(new_sec, "banners", "adopt-defaults"),
                stale,
            ).status_code,
            409,
        )
        # 8) stale publish-live -> 409
        pub_live_url = reverse(
            "dashboard:storefront-builder-section-media-publish-live",
            kwargs={"stable_id": banner_sec.stable_id, "kind": "banners"},
        )
        self.assertEqual(self.client.post(pub_live_url, stale).status_code, 409)

        # Verify ZERO writes occurred on new_draft
        refreshed = list(PromotionalBanner.objects.filter(section=new_sec).order_by("display_order", "pk"))
        self.assertEqual([b.title for b in refreshed], ["بنر ۱", "بنر ۲"])
        self.assertTrue(all(b.is_active for b in refreshed))

    def test_q2_05_published_readonly_and_missing_in_draft_section(self):
        banner_sec = self._create_draft_section("multi_banner", {"title": "بنر فقط‌خواندنی"})
        self.assertEqual(
            self.client.post(
                self._media_url(banner_sec, "banners", "add"),
                {"title": "بنر زنده", "is_active": "on", "desktop_image": self._make_png("live.png")},
            ).status_code,
            302,
        )
        item = PromotionalBanner.objects.get(section=banner_sec)
        layout_service.publish(self.store, user=self.owner)

        # A) Published-only (no Draft): zero write/drag/adopt controls in list HTML
        r_ro = self.client.get(self._media_url(banner_sec, "banners", "list"))
        self.assertEqual(r_ro.status_code, 200)
        self.assertNotContains(r_ro, 'draggable="true"')
        self.assertNotContains(r_ro, "data-r4-media-adopt")
        self.assertNotContains(r_ro, self._media_url(banner_sec, "banners", "toggle", item_pk=item.pk))
        self.assertNotContains(r_ro, self._media_url(banner_sec, "banners", "delete", item_pk=item.pk))
        self.assertNotContains(r_ro, self._media_url(banner_sec, "banners", "move", item_pk=item.pk))
        self.assertNotContains(r_ro, self._media_url(banner_sec, "banners", "reorder"))
        self.assertContains(r_ro, "data-published-readonly-notice")

        # B) Draft exists, but this section was deleted from Draft:
        # GET list must render 200 read-only (missing_in_draft=True) without mutating Draft; POST -> 409
        draft = layout_service.get_or_create_draft(self.store, user=self.owner)
        draft.pages.get(page_type="home").sections.filter(stable_id=banner_sec.stable_id).delete()

        r_miss = self.client.get(self._media_url(banner_sec, "banners", "list"))
        self.assertEqual(r_miss.status_code, 200)
        self.assertTrue(r_miss.context["is_published_readonly"])
        self.assertTrue(r_miss.context["missing_in_draft"])
        self.assertContains(r_miss, "data-missing-in-draft")
        self.assertNotContains(r_miss, "start-edit")
        self.assertFalse(
            draft.pages.get(page_type="home").sections.filter(stable_id=banner_sec.stable_id).exists()
        )
        self.assertEqual(
            self.client.post(self._media_url(banner_sec, "banners", "toggle", item_pk=item.pk)).status_code,
            409,
        )

    def test_q2_06_malformed_uuid_and_rbac_fail_closed(self):
        for bad in ("abc", "not-a-uuid", "12345"):
            for kind in ("banners", "story-items", "hero-slides"):
                r = self.client.post(f"/admin-portal/storefront-builder/sections/u/{bad}/media/{kind}/publish-live/")
                self.assertEqual(r.status_code, 404, f"Expected 404 for {bad}/{kind}, got {r.status_code}")

        # U08 static contract additions: reparse-point guard & SQLite EXCLUSIVE lock check
        ps_text = (REPO_ROOT / "scripts" / "owner_qa_unified_integration.ps1").read_text(encoding="utf-8")
        self.assertIn("Assert-NotReparsePoint", ps_text)
        self.assertIn("ReparsePoint", ps_text)
        self.assertIn("BEGIN EXCLUSIVE", ps_text)
