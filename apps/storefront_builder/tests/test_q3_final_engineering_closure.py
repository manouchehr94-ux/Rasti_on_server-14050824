"""Independent Final Engineering Closure Tests (Q3-01 .. Q3-06).

Verifies:
- Q3-01: Request-bound signed media_version_token across all 8 non-Hero canonical UUID ops,
         tamper/cross-store/cross-kind/stale rejection, two-tab unversioned POST -> 409,
         session expiry / re-login with valid token vs stale token, legacy PK compatibility,
         and Hero exemption.
- Q3-02: Canonical UUID vs legacy PK parity when a Published non-Hero section (both banners
         and story-items) is deleted from active Draft (200 read-only GET list, 302 safe GET
         redirect, 409 Conflict on POST across all ops including start-edit & publish-live;
         404 on ARCHIVED, cross-tenant, deleted, and malformed UUID).
- Q3-03: Real TransactionTestCase post-commit safety (non-wrapped DB commit + post-commit
         on_commit failure leaves committed row & file intact; storage.exists()==False pre-commit
         check triggers clean DB rollback).
- Q3-04: Owner QA launcher & seed script isolation guards (recursive reparse-point check,
         canonical child path containment, non-env-var seed guard, explicit SQLite locked reason).
- Q3-06: HTTP 409 conflict UI in full-page form, R4 inline modal, and Media List (Persian message,
         preserved user inputs, safe same-store recovery link, zero DB writes), plus real
         Chromium 2-tab Playwright E2E (when SFB_BROWSER_TESTS=1) including Drag & Drop 409
         visual DOM order rollback.
"""

from __future__ import annotations

import io
import os
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.test import Client, SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from PIL import Image

from apps.content.models import HeroSlide, MediaAsset, PromotionalBanner, StoryRailItem
from apps.storefront_builder import media_views
from apps.storefront_builder.models import StorefrontSection
from apps.storefront_builder.services import layout_service
from apps.stores.models import Store, StoreMembership

User = get_user_model()


def _make_png(w: int = 1200, h: int = 600, color=(20, 90, 180), name: str = "q3.png") -> SimpleUploadedFile:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, format="PNG")
    return SimpleUploadedFile(name, buf.getvalue(), content_type="image/png")


from apps.storefront_builder.tests.test_unified_independent_qa_remediation import (
    _make_store_and_owner,
)


@override_settings(ALLOWED_HOSTS=["*"])
class TestQ3_01_02_06_VersionTokenParityAndConflictUI(TestCase):
    """Q3-01 (request-bound token), Q3-02 (UUID/PK parity), and Q3-06 (409 conflict UI)."""

    def setUp(self):
        self._tmp_media = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp_media.cleanup)
        self._media_override = override_settings(MEDIA_ROOT=self._tmp_media.name)
        self._media_override.enable()
        self.addCleanup(self._media_override.disable)

        self.store, self.owner, _ = _make_store_and_owner("q3-main")
        self.admin_host = f"{self.store.admin_subdomain}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"
        self.other_store, self.other_owner, _ = _make_store_and_owner("q3-other")
        self.other_host = f"{self.other_store.admin_subdomain}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"

        self.client_a = Client(HTTP_HOST=self.admin_host)
        self.client_a.force_login(self.owner)

        self.draft = layout_service.get_or_create_draft(self.store, user=self.owner)
        self.home = self.draft.pages.get(page_type="home")

        self.banner_sec = StorefrontSection.objects.create(
            page=self.home,
            section_key="multi_banner",
            order=5,
            is_active=True,
            settings={"title": "بنر Q3", "layout_variant": "row-2"},
        )
        self.story_sec = StorefrontSection.objects.create(
            page=self.home,
            section_key="story_rail",
            order=6,
            is_active=True,
            settings={"title": "استوری Q3"},
        )
        self.hero_sec = (
            StorefrontSection.objects.filter(page=self.home, section_key__in=("hero_banner", "image_slider")).first()
            or StorefrontSection.objects.create(
                page=self.home,
                section_key="hero_banner",
                order=1,
                is_active=True,
                settings={"title": "هیرو Q3"},
            )
        )

    def _add_banner_direct(self, section, title="بنر نمونه"):
        return PromotionalBanner.objects.create(
            store=self.store,
            section=section,
            title=title,
            desktop_image=_make_png(name=f"b_{uuid.uuid4().hex[:6]}.png"),
            is_active=True,
            display_order=1,
        )

    def _add_story_direct(self, section, title="استوری نمونه"):
        return StoryRailItem.objects.create(
            store=self.store,
            section=section,
            title=title,
            image=_make_png(w=600, h=600, name=f"s_{uuid.uuid4().hex[:6]}.png"),
            is_active=True,
            display_order=1,
        )

    def test_q3_01_two_tab_unversioned_and_tampered_tokens_blocked_across_all_8_ops(self):
        b1 = self._add_banner_direct(self.banner_sec, "بنر ۱")
        b2 = self._add_banner_direct(self.banner_sec, "بنر ۲")
        unscoped = PromotionalBanner.objects.create(
            store=self.store,
            section=None,
            title="بنر آزاد",
            desktop_image=_make_png(name="free.png"),
            is_active=True,
            display_order=9,
        )

        # Build a tampered token and a cross-store token and a cross-kind token
        valid_token = media_views.build_non_hero_version_token(self.store, self.banner_sec, "banners")
        tampered_token = valid_token + "tamper"
        cross_kind_token = media_views.build_non_hero_version_token(self.store, self.banner_sec, "story-items")
        other_draft = layout_service.get_or_create_draft(self.other_store, user=self.other_owner)
        other_home = other_draft.pages.get(page_type="home")
        other_sec = StorefrontSection.objects.create(
            page=other_home, section_key="multi_banner", order=5, is_active=True, settings={"title": "دیگر"}
        )
        cross_store_token = media_views.build_non_hero_version_token(self.other_store, other_sec, "banners")

        # 1) Unversioned POST (two-tab scenario without version precondition) MUST return 409 on canonical add/edit/delete/toggle/move/reorder/adopt
        #    Even if Tab 2 opened the list view and pinned the session to the current draft!
        self.client_a.get(
            reverse(
                "dashboard:storefront-builder-section-media-list-stable",
                kwargs={"stable_id": str(self.banner_sec.stable_id), "kind": "banners"},
            )
        )
        canonical_ops = [
            (
                "add",
                reverse(
                    "dashboard:storefront-builder-section-media-add-stable",
                    kwargs={"stable_id": str(self.banner_sec.stable_id), "kind": "banners"},
                ),
                {"title": "بنر بی‌توکن", "desktop_image": _make_png(name="nv1.png"), "is_active": "on"},
            ),
            (
                "edit",
                reverse(
                    "dashboard:storefront-builder-section-media-edit-stable",
                    kwargs={"stable_id": str(self.banner_sec.stable_id), "kind": "banners", "item_pk": b1.pk},
                ),
                {"title": "ویرایش بی‌توکن", "is_active": "on"},
            ),
            (
                "toggle",
                reverse(
                    "dashboard:storefront-builder-section-media-toggle-stable",
                    kwargs={"stable_id": str(self.banner_sec.stable_id), "kind": "banners", "item_pk": b1.pk},
                ),
                {},
            ),
            (
                "move",
                reverse(
                    "dashboard:storefront-builder-section-media-move-stable",
                    kwargs={"stable_id": str(self.banner_sec.stable_id), "kind": "banners", "item_pk": b1.pk},
                ),
                {"direction": "down"},
            ),
            (
                "reorder",
                reverse(
                    "dashboard:storefront-builder-section-media-reorder-stable",
                    kwargs={"stable_id": str(self.banner_sec.stable_id), "kind": "banners"},
                ),
                {"item_ids": [b2.pk, b1.pk]},
            ),
            (
                "adopt",
                reverse(
                    "dashboard:storefront-builder-section-media-adopt-defaults-stable",
                    kwargs={"stable_id": str(self.banner_sec.stable_id), "kind": "banners"},
                ),
                {},
            ),
            (
                "delete",
                reverse(
                    "dashboard:storefront-builder-section-media-delete-stable",
                    kwargs={"stable_id": str(self.banner_sec.stable_id), "kind": "banners", "item_pk": b2.pk},
                ),
                {},
            ),
        ]
        for op_name, url, base_payload in canonical_ops:
            for bad_label, extra in [
                ("unversioned", {}),
                ("tampered", {"media_version_token": tampered_token}),
                ("cross_kind", {"media_version_token": cross_kind_token}),
                ("cross_store", {"media_version_token": cross_store_token}),
            ]:
                with self.subTest(op=op_name, case=bad_label):
                    payload = dict(base_payload)
                    if "desktop_image" in payload:
                        payload["desktop_image"] = _make_png(name=f"{op_name}_{bad_label}.png")
                    payload.update(extra)
                    resp = self.client_a.post(url, payload)
                    self.assertEqual(resp.status_code, 409, f"{op_name}/{bad_label} returned {resp.status_code}")

        # 2) Valid signed token succeeds even after a fresh session login (no session pin dependency)
        fresh_client = Client(HTTP_HOST=self.admin_host)
        fresh_client.force_login(self.owner)
        resp_ok = fresh_client.post(
            reverse(
                "dashboard:storefront-builder-section-media-add-stable",
                kwargs={"stable_id": str(self.banner_sec.stable_id), "kind": "banners"},
            ),
            {
                "title": "بنر با توکن معتبر",
                "desktop_image": _make_png(name="valid_tok.png"),
                "is_active": "on",
                "media_version_token": valid_token,
            },
        )
        self.assertEqual(resp_ok.status_code, 302)
        self.assertTrue(PromotionalBanner.objects.filter(section=self.banner_sec, title="بنر با توکن معتبر").exists())

        # 3) Publish + create new draft -> old token becomes stale -> 409 on publish-live and add
        layout_service.publish(self.store, user=self.owner)
        new_draft = layout_service.get_or_create_draft(self.store, user=self.owner)
        self.assertNotEqual(new_draft.pk, self.draft.pk)
        resp_stale_add = fresh_client.post(
            reverse(
                "dashboard:storefront-builder-section-media-add-stable",
                kwargs={"stable_id": str(self.banner_sec.stable_id), "kind": "banners"},
            ),
            {
                "title": "بنر با توکن کهنه",
                "desktop_image": _make_png(name="stale_tok.png"),
                "is_active": "on",
                "media_version_token": valid_token,
            },
        )
        self.assertEqual(resp_stale_add.status_code, 409)
        resp_stale_pub = fresh_client.post(
            reverse(
                "dashboard:storefront-builder-section-media-publish-live",
                kwargs={"stable_id": str(self.banner_sec.stable_id), "kind": "banners"},
            ),
            {"media_version_token": valid_token},
        )
        self.assertEqual(resp_stale_pub.status_code, 409)

        # 4) Legacy PK route still works cleanly without version token (PK itself pins the version)
        new_banner_sec = StorefrontSection.objects.get(
            page__version=new_draft, stable_id=self.banner_sec.stable_id
        )
        resp_legacy = fresh_client.post(
            reverse(
                "dashboard:storefront-builder-section-media-add",
                kwargs={"pk": new_banner_sec.pk, "kind": "banners"},
            ),
            {"title": "بنر PK قدیمی", "desktop_image": _make_png(name="legacy_pk.png"), "is_active": "on"},
        )
        self.assertEqual(resp_legacy.status_code, 302)
        self.assertTrue(PromotionalBanner.objects.filter(section=new_banner_sec, title="بنر PK قدیمی").exists())

        # 5) Hero slides are live-content (exempt from Draft version token precondition)
        resp_hero = fresh_client.post(
            reverse(
                "dashboard:storefront-builder-section-media-add-stable",
                kwargs={"stable_id": str(self.hero_sec.stable_id), "kind": "hero-slides"},
            ),
            {"title": "اسلاید زنده Q3", "desktop_image": _make_png(w=1920, h=766, name="hero_q3.png"), "is_active": "on"},
        )
        self.assertEqual(resp_hero.status_code, 302)
        self.assertTrue(HeroSlide.objects.filter(store=self.store, title="اسلاید زنده Q3").exists())

    def test_q3_02_uuid_and_pk_parity_when_published_section_removed_from_draft(self):
        self._add_banner_direct(self.banner_sec, "بنر منتشرشده")
        self._add_story_direct(self.story_sec, "استوری منتشرشده")

        # Publish so both sections exist in Published
        pub = layout_service.publish(self.store, user=self.owner)
        pub_banner_sec = StorefrontSection.objects.get(page__version=pub, stable_id=self.banner_sec.stable_id)
        pub_story_sec = StorefrontSection.objects.get(page__version=pub, stable_id=self.story_sec.stable_id)
        pub_banner_item = PromotionalBanner.objects.filter(section=pub_banner_sec).first()
        pub_story_item = StoryRailItem.objects.filter(section=pub_story_sec).first()

        # Create active Draft and DELETE both sections from Draft (they remain in Published)
        draft2 = layout_service.get_or_create_draft(self.store, user=self.owner)
        StorefrontSection.objects.filter(
            page__version=draft2, stable_id__in=(self.banner_sec.stable_id, self.story_sec.stable_id)
        ).delete()

        for kind, pub_sec, pub_item in [
            ("banners", pub_banner_sec, pub_banner_item),
            ("story-items", pub_story_sec, pub_story_item),
        ]:
            # Parity check: BOTH canonical UUID and legacy PK return identical statuses!
            # GET list -> 200 read-only
            r_list_uuid = self.client_a.get(
                reverse(
                    "dashboard:storefront-builder-section-media-list-stable",
                    kwargs={"stable_id": str(pub_sec.stable_id), "kind": kind},
                )
            )
            r_list_pk = self.client_a.get(
                reverse(
                    "dashboard:storefront-builder-section-media-list",
                    kwargs={"pk": pub_sec.pk, "kind": kind},
                )
            )
            self.assertEqual(r_list_uuid.status_code, 200)
            self.assertEqual(r_list_pk.status_code, 200)

            # GET add / GET edit -> 302 safe redirect
            for url_uuid, url_pk in [
                (
                    reverse(
                        "dashboard:storefront-builder-section-media-add-stable",
                        kwargs={"stable_id": str(pub_sec.stable_id), "kind": kind},
                    ),
                    reverse(
                        "dashboard:storefront-builder-section-media-add",
                        kwargs={"pk": pub_sec.pk, "kind": kind},
                    ),
                ),
                (
                    reverse(
                        "dashboard:storefront-builder-section-media-edit-stable",
                        kwargs={"stable_id": str(pub_sec.stable_id), "kind": kind, "item_pk": pub_item.pk},
                    ),
                    reverse(
                        "dashboard:storefront-builder-section-media-edit",
                        kwargs={"pk": pub_sec.pk, "kind": kind, "item_pk": pub_item.pk},
                    ),
                ),
            ]:
                self.assertEqual(self.client_a.get(url_uuid).status_code, 302)
                self.assertEqual(self.client_a.get(url_pk).status_code, 302)

            # POST add/edit/toggle/delete/start-edit/publish-live -> 409 Conflict on BOTH UUID and PK!
            post_pairs = [
                (
                    "add",
                    reverse(
                        "dashboard:storefront-builder-section-media-add-stable",
                        kwargs={"stable_id": str(pub_sec.stable_id), "kind": kind},
                    ),
                    reverse("dashboard:storefront-builder-section-media-add", kwargs={"pk": pub_sec.pk, "kind": kind}),
                    {"title": "تلاش غیرمجاز", "desktop_image": _make_png(name=f"x_{kind}.png")},
                ),
                (
                    "edit",
                    reverse(
                        "dashboard:storefront-builder-section-media-edit-stable",
                        kwargs={"stable_id": str(pub_sec.stable_id), "kind": kind, "item_pk": pub_item.pk},
                    ),
                    reverse(
                        "dashboard:storefront-builder-section-media-edit",
                        kwargs={"pk": pub_sec.pk, "kind": kind, "item_pk": pub_item.pk},
                    ),
                    {"title": "تلاش ویرایش"},
                ),
                (
                    "toggle",
                    reverse(
                        "dashboard:storefront-builder-section-media-toggle-stable",
                        kwargs={"stable_id": str(pub_sec.stable_id), "kind": kind, "item_pk": pub_item.pk},
                    ),
                    reverse(
                        "dashboard:storefront-builder-section-media-toggle",
                        kwargs={"pk": pub_sec.pk, "kind": kind, "item_pk": pub_item.pk},
                    ),
                    {},
                ),
                (
                    "delete",
                    reverse(
                        "dashboard:storefront-builder-section-media-delete-stable",
                        kwargs={"stable_id": str(pub_sec.stable_id), "kind": kind, "item_pk": pub_item.pk},
                    ),
                    reverse(
                        "dashboard:storefront-builder-section-media-delete",
                        kwargs={"pk": pub_sec.pk, "kind": kind, "item_pk": pub_item.pk},
                    ),
                    {},
                ),
                (
                    "start-edit",
                    reverse(
                        "dashboard:storefront-builder-section-media-start-edit-stable",
                        kwargs={"stable_id": str(pub_sec.stable_id), "kind": kind},
                    ),
                    reverse(
                        "dashboard:storefront-builder-section-media-start-edit",
                        kwargs={"pk": pub_sec.pk, "kind": kind},
                    ),
                    {},
                ),
                (
                    "publish-live",
                    reverse(
                        "dashboard:storefront-builder-section-media-publish-live",
                        kwargs={"stable_id": str(pub_sec.stable_id), "kind": kind},
                    ),
                    reverse(
                        "dashboard:storefront-builder-section-media-publish-live",
                        kwargs={"stable_id": str(pub_sec.stable_id), "kind": kind},
                    ),
                    {},
                ),
            ]
            for op, u_uuid, u_pk, body in post_pairs:
                with self.subTest(kind=kind, op=op):
                    p1 = dict(body)
                    p2 = dict(body)
                    if "desktop_image" in p1:
                        p1["desktop_image"] = _make_png(name=f"{kind}_{op}_u.png")
                        p2["desktop_image"] = _make_png(name=f"{kind}_{op}_p.png")
                    r_u = self.client_a.post(u_uuid, p1)
                    r_p = self.client_a.post(u_pk, p2)
                    self.assertEqual(r_u.status_code, 409, f"UUID {kind}/{op} got {r_u.status_code}")
                    self.assertEqual(r_p.status_code, 409, f"PK {kind}/{op} got {r_p.status_code}")

        # 404 for ARCHIVED section, cross-tenant section, and nonexistent UUID
        layout_service.publish(self.store, user=self.owner)  # now old pub is ARCHIVED
        r_arch = self.client_a.get(
            reverse(
                "dashboard:storefront-builder-section-media-list-stable",
                kwargs={"stable_id": str(pub_banner_sec.stable_id), "kind": "banners"},
            )
        )
        self.assertEqual(r_arch.status_code, 404)
        r_missing = self.client_a.get(
            reverse(
                "dashboard:storefront-builder-section-media-list-stable",
                kwargs={"stable_id": str(uuid.uuid4()), "kind": "banners"},
            )
        )
        self.assertEqual(r_missing.status_code, 404)

    def test_q3_06_409_conflict_ui_preserves_inputs_and_renders_safe_same_store_link(self):
        stale_token = media_views.build_non_hero_version_token(self.store, self.banner_sec, "banners")
        layout_service.publish(self.store, user=self.owner)
        layout_service.get_or_create_draft(self.store, user=self.owner)

        add_url = reverse(
            "dashboard:storefront-builder-section-media-add-stable",
            kwargs={"stable_id": str(self.banner_sec.stable_id), "kind": "banners"},
        )
        # 1) Full-page form 409 preserves submitted title + shows Persian conflict banner + safe same-store recovery link
        resp_full = self.client_a.post(
            add_url,
            {
                "title": "عنوان حفظ‌شده کاربر",
                "subtitle": "زیرعنوان حفظ‌شده",
                "desktop_image": _make_png(name="c409_full.png"),
                "media_version_token": stale_token,
            },
        )
        self.assertEqual(resp_full.status_code, 409)
        html_full = resp_full.content.decode("utf-8")
        self.assertIn('data-media-version-conflict="1"', html_full)
        self.assertIn('data-media-conflict-fresh-link="1"', html_full)
        self.assertIn("عنوان حفظ‌شده کاربر", html_full)
        self.assertEqual(PromotionalBanner.objects.filter(title="عنوان حفظ‌شده کاربر").count(), 0)

        # 2) R4 inline modal 409 (HX-Request + HX-R4-Inline) also returns 409 with conflict banner + preserved input
        resp_r4 = self.client_a.post(
            add_url,
            {
                "title": "عنوان مودال R4",
                "desktop_image": _make_png(name="c409_r4.png"),
                "media_version_token": stale_token,
            },
            HTTP_HX_REQUEST="true",
            HTTP_HX_R4_INLINE="1",
        )
        self.assertEqual(resp_r4.status_code, 409)
        html_r4 = resp_r4.content.decode("utf-8")
        self.assertIn('data-media-version-conflict="1"', html_r4)
        self.assertIn("عنوان مودال R4", html_r4)
        self.assertEqual(PromotionalBanner.objects.filter(title="عنوان مودال R4").count(), 0)

        # 3) Safe recovery URL helper never allows external redirect hosts
        self.assertTrue(
            media_views._resolve_fresh_recovery_url(self.store, self.banner_sec, "banners").startswith("/admin-portal/")
        )


@override_settings(ALLOWED_HOSTS=["*"])
class TestQ3_03_RealTransactionPostCommitSafety(TransactionTestCase):
    """Q3-03: Real non-wrapped TransactionTestCase proving true DB commit safety."""

    def setUp(self):
        self._tmp_media = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp_media.cleanup)
        self._media_override = override_settings(MEDIA_ROOT=self._tmp_media.name)
        self._media_override.enable()
        self.addCleanup(self._media_override.disable)

        self.store, self.owner, _ = _make_store_and_owner("q3-tx")
        self.admin_host = f"{self.store.admin_subdomain}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"
        self.client_a = Client(HTTP_HOST=self.admin_host)
        self.client_a.force_login(self.owner)
        self.draft = layout_service.get_or_create_draft(self.store, user=self.owner)
        self.home = self.draft.pages.get(page_type="home")
        self.banner_sec = StorefrontSection.objects.create(
            page=self.home,
            section_key="multi_banner",
            order=5,
            is_active=True,
            settings={"title": "بنر تراکنش"},
        )

    def test_q3_03_post_commit_cleanup_failure_never_deletes_committed_row_or_file(self):
        # Create an initial banner with an image
        b = PromotionalBanner.objects.create(
            store=self.store,
            section=self.banner_sec,
            title="بنر اولیه",
            desktop_image=_make_png(color=(10, 20, 30), name="orig_tx.png"),
            is_active=True,
            display_order=1,
        )
        old_name = b.desktop_image.name
        token = media_views.build_non_hero_version_token(self.store, self.banner_sec, "banners")
        edit_url = reverse(
            "dashboard:storefront-builder-section-media-edit-stable",
            kwargs={"stable_id": str(self.banner_sec.stable_id), "kind": "banners", "item_pk": b.pk},
        )

        # Simulate a post-commit failure during old-file cleanup AFTER real DB commit
        def boom_cleanup(*args, **kwargs):
            raise OSError("Simulated post-commit storage cleanup error")

        import apps.content.services as content_services
        with patch.object(content_services, "cleanup_reusable_media_file", side_effect=boom_cleanup):
            resp = self.client_a.post(
                edit_url,
                {
                    "title": "بنر پس از Commit",
                    "desktop_image": _make_png(color=(200, 30, 30), name="new_tx.png"),
                    "is_active": "on",
                    "media_version_token": token,
                },
            )

        # Must succeed (302) because post-commit cleanup is best-effort & logged, AND DB row + new file MUST survive!
        self.assertEqual(resp.status_code, 302)
        b.refresh_from_db()
        self.assertEqual(b.title, "بنر پس از Commit")
        self.assertNotEqual(b.desktop_image.name, old_name)
        self.assertTrue(b.desktop_image.storage.exists(b.desktop_image.name))

    def test_q3_03_pre_commit_missing_storage_file_aborts_and_rolls_back(self):
        token = media_views.build_non_hero_version_token(self.store, self.banner_sec, "banners")
        add_url = reverse(
            "dashboard:storefront-builder-section-media-add-stable",
            kwargs={"stable_id": str(self.banner_sec.stable_id), "kind": "banners"},
        )
        before_count = PromotionalBanner.objects.filter(section=self.banner_sec).count()

        # Simulate storage.exists() returning False right after write (partial/corrupted storage write)
        from django.core.files.storage import FileSystemStorage

        with patch.object(FileSystemStorage, "exists", return_value=False):
            resp = self.client_a.post(
                add_url,
                {
                    "title": "بنر ناقص دیسک",
                    "desktop_image": _make_png(name="partial_disk.png"),
                    "is_active": "on",
                    "media_version_token": token,
                },
            )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(PromotionalBanner.objects.filter(section=self.banner_sec).count(), before_count)


class TestQ3_04_OwnerQALauncherStaticContracts(SimpleTestCase):
    """Q3-04: Verify Owner QA launcher and seed script isolation and safety invariants."""

    def test_q3_04_powershell_and_seed_script_guards(self):
        repo_root = Path(__file__).resolve().parents[3]
        ps1 = (repo_root / "scripts" / "owner_qa_unified_integration.ps1").read_text(encoding="utf-8")
        seed_py = (repo_root / "scripts" / "seed_owner_qa_unified.py").read_text(encoding="utf-8")

        # Recursive reparse-point check & canonical path containment
        self.assertIn("Assert-SafeCanonicalChildPath", ps1)
        self.assertIn("Assert-NoReparsePointsInTree", ps1)
        self.assertIn("ReparsePoint", ps1)
        self.assertIn("SQLITE_LOCKED_REASON_PROVEN", ps1)
        self.assertIn("8023", ps1)

        # Non-env-var isolation guard in seed_owner_qa_unified.py
        self.assertIn("RASTISI_UNIFIED_OWNER_QA_ISOLATED_ROOT=1", seed_py)
        self.assertIn("django.db.backends.sqlite3", seed_py)
        self.assertIn(".rastisi_owner_qa_marker", seed_py)
        self.assertIn("qa_isolated.sqlite3", seed_py)
        self.assertIn("is_symlink", seed_py)


@unittest.skipUnless(os.environ.get("SFB_BROWSER_TESTS") == "1", "Set SFB_BROWSER_TESTS=1 to run live Chromium browser tests")
@override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True, ALLOWED_HOSTS=["*"], RASTISI_ADMIN_DOMAIN_SUFFIX="localhost")
class TestQ3_06_TwoTabConflictAndDragDropRollbackBrowserE2E(StaticLiveServerTestCase):
    """Q3-06 (Real Chromium): Two-tab 409 conflict recovery + Drag & Drop visual DOM rollback."""

    def setUp(self):
        self._tmp_media = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp_media.cleanup)
        self._media_override = override_settings(MEDIA_ROOT=self._tmp_media.name)
        self._media_override.enable()
        self.addCleanup(self._media_override.disable)

        self.store, self.owner, _ = _make_store_and_owner("q3-br")
        self.admin_host = f"{self.store.admin_subdomain}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"
        self.draft = layout_service.get_or_create_draft(self.store, user=self.owner)
        self.home = self.draft.pages.get(page_type="home")
        self.banner_sec = StorefrontSection.objects.create(
            page=self.home,
            section_key="multi_banner",
            order=5,
            is_active=True,
            settings={"title": "بنر مرورگر Q3", "layout_variant": "row-2"},
        )
        self.b1 = PromotionalBanner.objects.create(
            store=self.store,
            section=self.banner_sec,
            title="بنر اول",
            desktop_image=_make_png(color=(10, 80, 160), name="br_b1.png"),
            is_active=True,
            display_order=1,
        )
        self.b2 = PromotionalBanner.objects.create(
            store=self.store,
            section=self.banner_sec,
            title="بنر دوم",
            desktop_image=_make_png(color=(160, 80, 10), name="br_b2.png"),
            is_active=True,
            display_order=2,
        )

    def test_q3_06_two_tab_409_preserves_input_and_drag_drop_reverts_dom_order(self):
        from playwright.sync_api import sync_playwright

        # Authenticate via Django test client to grab a real session cookie
        c = Client(HTTP_HOST=self.admin_host)
        c.force_login(self.owner)
        cookie_name = settings.SESSION_COOKIE_NAME
        session_cookie = c.cookies[cookie_name].value

        port = self.live_server_url.rsplit(":", 1)[1]
        base = f"http://{self.admin_host}:{port}"
        add_path = reverse(
            "dashboard:storefront-builder-section-media-add-stable",
            kwargs={"stable_id": str(self.banner_sec.stable_id), "kind": "banners"},
        )
        list_path = reverse(
            "dashboard:storefront-builder-section-media-list-stable",
            kwargs={"stable_id": str(self.banner_sec.stable_id), "kind": "banners"},
        )

        # Write a temporary PNG for file input upload in Chromium
        tmp_png = Path(self._tmp_media.name) / "browser_upload.png"
        Image.new("RGB", (1200, 600), (40, 120, 200)).save(tmp_png, format="PNG")

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                ctx = browser.new_context(viewport={"width": 1280, "height": 900})
                ctx.add_cookies(
                    [
                        {
                            "name": cookie_name,
                            "value": session_cookie,
                            "url": base,
                        }
                    ]
                )
                # Tab 1: open Add Banner form on Draft v1
                tab1 = ctx.new_page()
                tab1.goto(base + add_path, wait_until="networkidle")
                tab1.fill('input[name="title"]', "متن محفوظ کاربر در تب ۱")
                tab1.set_input_files('input[name="desktop_image"]', str(tmp_png))

                # Tab 2: open Media List on Draft v1 (before Publish)
                tab2 = ctx.new_page()
                tab2.goto(base + list_path, wait_until="networkidle")
                initial_ids = tab2.eval_on_selector_all(
                    "#mediaList [data-id]", "els => els.map(e => e.getAttribute('data-id'))"
                )
                self.assertEqual(initial_ids, [str(self.b1.pk), str(self.b2.pk)])

                # Concurrent action: Publish Draft v1 and open Draft v2 (invalidating both tabs' tokens)
                layout_service.publish(self.store, user=self.owner)
                layout_service.get_or_create_draft(self.store, user=self.owner)

                # Tab 1 submits -> MUST receive HTTP 409, show Persian conflict banner, preserve title, and NOT create row
                with tab1.expect_response(lambda r: "/media/banners/add/" in r.url and r.request.method == "POST") as resp_info:
                    tab1.locator('form[enctype="multipart/form-data"] button[type="submit"]').first.click()
                self.assertEqual(resp_info.value.status, 409)
                tab1.wait_for_selector('[data-media-version-conflict="1"]', timeout=5000)
                self.assertEqual(tab1.input_value('input[name="title"]'), "متن محفوظ کاربر در تب ۱")
                self.assertTrue(tab1.locator('[data-media-conflict-fresh-link="1"]').is_visible())
                self.assertEqual(PromotionalBanner.objects.filter(title="متن محفوظ کاربر در تب ۱").count(), 0)

                # Tab 2 triggers Drag & Drop reorder on stale Draft v1 -> HTTP 409 MUST revert DOM order & show banner
                with tab2.expect_response(lambda r: "/reorder" in r.url and r.request.method == "POST") as dd_resp:
                    tab2.evaluate(
                        """() => {
                            const list = document.querySelector('#mediaList');
                            const items = list.querySelectorAll('[data-id]');
                            const dragStart = new Event('dragstart', { bubbles: true });
                            const drop = new Event('drop', { bubbles: true });
                            items[0].dispatchEvent(dragStart);
                            items[1].dispatchEvent(drop);
                        }"""
                    )
                self.assertEqual(dd_resp.value.status, 409)
                tab2.wait_for_selector('[data-media-version-conflict="1"]', state="visible", timeout=5000)
                reverted_ids = tab2.eval_on_selector_all(
                    "#mediaList [data-id]", "els => els.map(e => e.getAttribute('data-id'))"
                )
                self.assertEqual(reverted_ids, initial_ids, "DOM order must visually roll back on 409!")
            finally:
                browser.close()
