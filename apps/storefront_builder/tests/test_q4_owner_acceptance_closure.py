"""Q4 Owner Acceptance Closure Test Suite (Q4-01 .. Q4-04 + Real Chromium E2E).

Covers:
- Q4-01: Mandatory signed media_version_token on publish-live (zero session fallback),
         positive & negative cases for banners and story-items, hero-slides 404.
- Q4-02: Stale full-page PK & UUID Add/Edit forms, R4 modal, JSON, and non-form mutations
         returning 409 with preserved user fields, Persian conflict banner, safe recovery link,
         and honest file-reselection notice.
- Q4-03 / Q4-04: UTF-8 BOM + CRLF/LF marker handling, pre-resolve symlink/parent-symlink/
         outside-root containment guard in seed_owner_qa_unified.py (with real temp dirs
         proving zero external mutation) and PowerShell 5.1 static contract checks.
- Real Chromium E2E (SFB_BROWSER_TESTS=1): 2-tab UI form 409 preservation + recovery link,
         and 320..1920px storefront viewport overflow matrix.
"""

from __future__ import annotations

import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from django.contrib.auth import get_user_model
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.test import LiveServerTestCase, TestCase, override_settings
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from PIL import Image

from apps.content.models import HeroSlide, PromotionalBanner, StoryRailItem
from apps.core.models import ShopSettings
from apps.storefront_builder.media_views import build_non_hero_version_token
from apps.storefront_builder.models import StorefrontSection
from apps.storefront_builder.services import layout_service, live_hero_service
from apps.stores.models import Store, StoreDomain, StoreMembership
from apps.stores.services.platform_code_service import generate_unique_platform_code

User = get_user_model()
REPO_ROOT = Path(__file__).resolve().parents[3]
SEED_SCRIPT_PATH = REPO_ROOT / "scripts" / "seed_owner_qa_unified.py"
PS1_SCRIPT_PATH = REPO_ROOT / "scripts" / "owner_qa_unified_integration.ps1"


def _make_png(name="img.png", size=(800, 400), color=(30, 90, 180)):
    img = Image.new("RGB", size, color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return SimpleUploadedFile(name, buf.getvalue(), content_type="image/png")


def _provision_store(slug, username):
    user = User.objects.create_user(
        username=username,
        email=f"{username}@example.invalid",
        password="Password12345!",
        is_staff=True,
        is_superuser=False,
    )
    store = Store.objects.create(
        slug=slug,
        name=f"فروشگاه {slug}",
        admin_subdomain=slug,
        status=Store.Status.ACTIVE,
        platform_code=generate_unique_platform_code(),
    )
    StoreDomain.objects.create(
        store=store,
        hostname=f"{slug}.rastisi.localhost",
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
    return user, store


@override_settings(
    RASTISI_R4_COMPOSITION_ENABLED=True,
    RASTISI_PLATFORM_PRIMARY_HOST="rastisi.localhost",
    ALLOWED_HOSTS=["*"],
)
class Q401PublishLiveSignedTokenTests(TestCase):
    """Q4-01: Mandatory signed media_version_token on publish-live, zero session fallback."""

    def setUp(self):
        self._tmp_media = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp_media.cleanup)
        self._media_override = override_settings(MEDIA_ROOT=self._tmp_media.name)
        self._media_override.enable()
        self.addCleanup(self._media_override.disable)
        self.user, self.store = _provision_store("q401-store", "q401_owner")
        self.other_user, self.other_store = _provision_store("q401-other", "q401_other")
        self.host = f"{self.store.admin_subdomain}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"
        self.client.force_login(self.user)

        draft = layout_service.get_or_create_draft(self.store, user=self.user)
        home = draft.pages.get(page_type="home")
        self.banner_sec = StorefrontSection.objects.create(
            page=home, section_key="multi_banner", order=10, is_active=True, settings={"title": "بنر ۱"}
        )
        self.story_sec = StorefrontSection.objects.create(
            page=home, section_key="story_rail", order=11, is_active=True, settings={"title": "استوری ۱"}
        )
        self.hero_sec = StorefrontSection.objects.create(
            page=home, section_key="hero_banner", order=1, is_active=True, settings={"title": "هیرو"}
        )
        self.v1 = layout_service.publish(self.store, user=self.user)
        self.draft = layout_service.get_or_create_draft(self.store, user=self.user)
        self.d_banner = StorefrontSection.objects.get(page__version=self.draft, stable_id=self.banner_sec.stable_id)
        self.d_story = StorefrontSection.objects.get(page__version=self.draft, stable_id=self.story_sec.stable_id)
        self.p_banner = StorefrontSection.objects.get(page__version=self.v1, stable_id=self.banner_sec.stable_id)
        self.p_story = StorefrontSection.objects.get(page__version=self.v1, stable_id=self.story_sec.stable_id)

        PromotionalBanner.objects.create(
            store=self.store, section=self.d_banner, title="بنر پیش‌نویس جدید",
            desktop_image=_make_png("b1.png"), display_order=1, is_active=True,
        )
        StoryRailItem.objects.create(
            store=self.store, section=self.d_story, title="استوری پیش‌نویس جدید",
            image=_make_png("s1.png", size=(400, 400)), display_order=1, is_active=True,
        )

    def _pub_url(self, stable_id, kind):
        return reverse(
            "dashboard:storefront-builder-section-media-publish-live",
            kwargs={"stable_id": stable_id, "kind": kind},
        )

    def test_publish_live_rejects_missing_numeric_tampered_stale_cross_store_cross_kind_and_accepts_valid_token(self):
        for kind, d_sec, p_sec, model in (
            ("banners", self.d_banner, self.p_banner, PromotionalBanner),
            ("story-items", self.d_story, self.p_story, StoryRailItem),
        ):
            url = self._pub_url(d_sec.stable_id, kind)

            # 1) Tokenless with no session pin -> 409
            r = self.client.post(url, HTTP_HOST=self.host)
            self.assertEqual(r.status_code, 409, f"{kind}: tokenless must return 409")
            self.assertEqual(model.objects.filter(section=p_sec).count(), 0)

            # 2) Visit Media Hub (simulating second tab) then tokenless POST -> still 409
            self.assertEqual(
                self.client.get(reverse("dashboard:storefront-builder-media-hub"), HTTP_HOST=self.host).status_code,
                200,
            )
            r = self.client.post(url, HTTP_HOST=self.host)
            self.assertEqual(r.status_code, 409, f"{kind}: tokenless after hub visit must return 409")
            self.assertEqual(model.objects.filter(section=p_sec).count(), 0)

            # 3) Numeric-only expected_draft_version_id without signed token -> 409
            r = self.client.post(
                url,
                {"expected_draft_version_id": str(self.draft.pk), "expected_section_pk": str(d_sec.pk)},
                HTTP_HOST=self.host,
            )
            self.assertEqual(r.status_code, 409, f"{kind}: numeric-only precondition must return 409")
            self.assertEqual(model.objects.filter(section=p_sec).count(), 0)

            # 4) Tampered token -> 409
            valid_tok = build_non_hero_version_token(self.store, d_sec, kind)
            r = self.client.post(url, {"media_version_token": valid_tok + "X"}, HTTP_HOST=self.host)
            self.assertEqual(r.status_code, 409)
            self.assertEqual(model.objects.filter(section=p_sec).count(), 0)

            # 5) Cross-kind token -> 409
            other_kind = "story-items" if kind == "banners" else "banners"
            wrong_kind_tok = build_non_hero_version_token(self.store, d_sec, other_kind)
            r = self.client.post(url, {"media_version_token": wrong_kind_tok}, HTTP_HOST=self.host)
            self.assertEqual(r.status_code, 409)
            self.assertEqual(model.objects.filter(section=p_sec).count(), 0)

            # 6) Cross-store token -> 409
            wrong_store_tok = build_non_hero_version_token(self.other_store, d_sec, kind)
            r = self.client.post(url, {"media_version_token": wrong_store_tok}, HTTP_HOST=self.host)
            self.assertEqual(r.status_code, 409)
            self.assertEqual(model.objects.filter(section=p_sec).count(), 0)

            # 7) Valid signed token -> 302 and syncs ONLY this section + fingerprint
            r = self.client.post(url, {"media_version_token": valid_tok}, HTTP_HOST=self.host)
            self.assertEqual(r.status_code, 302, f"{kind}: valid signed token must succeed")
            self.assertEqual(model.objects.filter(section=p_sec).count(), 1)
            self.v1.refresh_from_db()
            self.assertEqual(self.v1.content_fingerprint, self.v1.compute_fingerprint())

        # 8) Stale token after publish + new draft -> 409
        old_tok = build_non_hero_version_token(self.store, self.d_banner, "banners")
        layout_service.publish(self.store, user=self.user)
        layout_service.get_or_create_draft(self.store, user=self.user)
        r = self.client.post(
            self._pub_url(self.banner_sec.stable_id, "banners"),
            {"media_version_token": old_tok},
            HTTP_HOST=self.host,
        )
        self.assertEqual(r.status_code, 409)

        # 9) Hero remains excluded from publish-live
        with self.assertRaises(NoReverseMatch):
            self._pub_url(self.hero_sec.stable_id, "hero-slides")
        r_hero = self.client.post(
            f"/admin-portal/storefront-builder/sections/u/{self.hero_sec.stable_id}/media/hero-slides/publish-live/",
            HTTP_HOST=self.host,
        )
        self.assertEqual(r_hero.status_code, 404)


@override_settings(
    RASTISI_R4_COMPOSITION_ENABLED=True,
    RASTISI_PLATFORM_PRIMARY_HOST="rastisi.localhost",
    ALLOWED_HOSTS=["*"],
)
class Q402StaleFormPreservationTests(TestCase):
    """Q4-02: Stale PK/UUID full-page & R4 modal Add/Edit preserve fields, conflict banner, recovery link."""

    def setUp(self):
        self._tmp_media = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp_media.cleanup)
        self._media_override = override_settings(MEDIA_ROOT=self._tmp_media.name)
        self._media_override.enable()
        self.addCleanup(self._media_override.disable)
        self.user, self.store = _provision_store("q402-store", "q402_owner")
        self.host = f"{self.store.admin_subdomain}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"
        self.client.force_login(self.user)

        draft1 = layout_service.get_or_create_draft(self.store, user=self.user)
        home1 = draft1.pages.get(page_type="home")
        self.old_sec = StorefrontSection.objects.create(
            page=home1, section_key="multi_banner", order=10, is_active=True, settings={"title": "بنر"}
        )
        self.old_item = PromotionalBanner.objects.create(
            store=self.store, section=self.old_sec, title="عنوان اولیه",
            desktop_image=_make_png("init.png"), display_order=1, is_active=True,
        )
        self.old_token = build_non_hero_version_token(self.store, self.old_sec, "banners")

        # Another tab publishes and creates a new Draft -> old_sec becomes Published (stale)
        layout_service.publish(self.store, user=self.user)
        self.draft2 = layout_service.get_or_create_draft(self.store, user=self.user)
        self.new_sec = StorefrontSection.objects.get(page__version=self.draft2, stable_id=self.old_sec.stable_id)
        self.new_item = PromotionalBanner.objects.get(section=self.new_sec)

    def _assert_preserved_409_html(self, resp, expected_title, expected_subtitle, expected_btn, expect_file_notice=False):
        self.assertEqual(resp.status_code, 409)
        self.assertIn("text/html", resp.headers.get("Content-Type", ""))
        html = resp.content.decode("utf-8")
        self.assertIn(expected_title, html)
        self.assertIn(expected_subtitle, html)
        self.assertIn(expected_btn, html)
        self.assertIn('data-media-version-conflict="1"', html)
        self.assertIn('data-media-conflict-fresh-link="1"', html)
        self.assertTrue(resp.headers.get("X-Fresh-Section-Url"))
        if expect_file_notice:
            self.assertIn("دوباره انتخاب کنید", html)

    def test_stale_full_page_pk_add_and_edit_preserve_inputs_and_file_notice(self):
        # 1) Stale legacy PK Add with attached file
        add_url = reverse(
            "dashboard:storefront-builder-section-media-add",
            kwargs={"pk": self.old_sec.pk, "kind": "banners"},
        )
        resp = self.client.post(
            add_url,
            {
                "title": "عنوان تایپ‌شده در فرم قدیمی",
                "description": "زیرعنوان حفظ‌شده",
                "button_label": "خرید فوری",
                "show_button": "on",
                "is_active": "on",
                "destination_type": "external",
                "destination_external_url": "https://example.com/promo",
                "desktop_image": _make_png("upload.png"),
            },
            HTTP_HOST=self.host,
        )
        self._assert_preserved_409_html(
            resp, "عنوان تایپ‌شده در فرم قدیمی", "زیرعنوان حفظ‌شده", "خرید فوری", expect_file_notice=True
        )
        self.assertIn("https://example.com/promo", resp.content.decode("utf-8"))
        # Zero writes to new Draft!
        self.assertEqual(PromotionalBanner.objects.filter(section=self.new_sec).count(), 1)

        # 2) Stale legacy PK Edit
        edit_url = reverse(
            "dashboard:storefront-builder-section-media-edit",
            kwargs={"pk": self.old_sec.pk, "kind": "banners", "item_pk": self.old_item.pk},
        )
        resp_edit = self.client.post(
            edit_url,
            {
                "title": "ویرایش تایپ‌شده",
                "description": "زیرعنوان ویرایش",
                "button_label": "مشاهده",
                "is_active": "on",
            },
            HTTP_HOST=self.host,
        )
        self._assert_preserved_409_html(resp_edit, "ویرایش تایپ‌شده", "زیرعنوان ویرایش", "مشاهده")
        self.new_item.refresh_from_db()
        self.assertEqual(self.new_item.title, "عنوان اولیه")

    def test_stale_canonical_uuid_and_r4_modal_preserve_inputs(self):
        # 1) Canonical UUID Add with stale token (full-page)
        uuid_add = reverse(
            "dashboard:storefront-builder-section-media-add-stable",
            kwargs={"stable_id": self.old_sec.stable_id, "kind": "banners"},
        )
        resp = self.client.post(
            uuid_add,
            {
                "title": "بنر UUID قدیمی",
                "description": "متن UUID",
                "button_label": "کلیک",
                "media_version_token": self.old_token,
            },
            HTTP_HOST=self.host,
        )
        self._assert_preserved_409_html(resp, "بنر UUID قدیمی", "متن UUID", "کلیک")

        # 2) R4 inline modal (HX-Request + HX-R4-Inline) on stale PK -> 409 HTML partial, no HX-Retarget
        add_url = reverse(
            "dashboard:storefront-builder-section-media-add",
            kwargs={"pk": self.old_sec.pk, "kind": "banners"},
        )
        resp_r4 = self.client.post(
            add_url,
            {"title": "بنر مودال R4", "description": "متن مودال", "button_label": "ثبت"},
            HTTP_HOST=self.host,
            HTTP_HX_REQUEST="true",
            HTTP_HX_R4_INLINE="1",
        )
        self._assert_preserved_409_html(resp_r4, "بنر مودال R4", "متن مودال", "ثبت")
        self.assertNotIn("HX-Retarget", resp_r4.headers)

        # 3) JSON client still gets structured 409 JSON
        resp_json = self.client.post(
            add_url,
            {"title": "JSON client"},
            HTTP_HOST=self.host,
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(resp_json.status_code, 409)
        self.assertEqual(resp_json.json().get("code"), "stale_section_version")


class Q403Q404IsolatedQAGuardTests(TestCase):
    """Q4-03 / Q4-04: BOM-safe marker, pre-resolve symlink/containment guard, PS 5.1 contract."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        spec = importlib.util.spec_from_file_location("seed_owner_qa_unified_mod", str(SEED_SCRIPT_PATH))
        cls.seed_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.seed_mod)

    def _symlink_or_skip(self, link, target, *, directory=False):
        try:
            link.symlink_to(target, target_is_directory=directory)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                self.skipTest("Windows symlink privilege unavailable; security vectors not fully tested")
            raise

    def test_guard_accepts_utf8_bom_and_no_bom_and_blocks_all_escape_vectors(self):
        env_ok = {"RASTISI_OWNER_QA_ISOLATED": "1"}
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            qa = base / "qa_root"
            qa.mkdir()
            media = qa / "media"
            pmedia = qa / "private_media"
            media.mkdir()
            pmedia.mkdir()
            db = qa / "qa_isolated.sqlite3"
            db.write_bytes(b"")
            marker = qa / ".rastisi_owner_qa_marker"

            marker.write_bytes(b"RASTISI_UNIFIED_OWNER_QA_ISOLATED_ROOT=1\n")

            # 2) DB symlink -> refused, external DB untouched
            ext_db = base / "real_prod.sqlite3"
            ext_db.write_bytes(b"PROD_SENTINEL")
            sym_qa = base / "sym_qa"
            sym_qa.mkdir()
            (sym_qa / ".rastisi_owner_qa_marker").write_bytes(b"RASTISI_UNIFIED_OWNER_QA_ISOLATED_ROOT=1\n")
            (sym_qa / "media").mkdir()
            (sym_qa / "private_media").mkdir()
            sym_db = sym_qa / "qa_isolated.sqlite3"
            self._symlink_or_skip(sym_db, ext_db)
            with self.assertRaises(self.seed_mod.IsolatedQAGuardError):
                self.seed_mod.assert_isolated_qa_runtime(
                    {"ENGINE": "django.db.backends.sqlite3", "NAME": str(sym_db)},
                    sym_qa / "media",
                    sym_qa / "private_media",
                    env=env_ok,
                )
            self.assertEqual(ext_db.read_bytes(), b"PROD_SENTINEL")

            # 3) Parent dir symlink -> refused
            parent_sym = base / "parent_sym"
            self._symlink_or_skip(parent_sym, qa, directory=True)
            with self.assertRaises(self.seed_mod.IsolatedQAGuardError):
                self.seed_mod.assert_isolated_qa_runtime(
                    {"ENGINE": "django.db.backends.sqlite3", "NAME": str(parent_sym / "qa_isolated.sqlite3")},
                    parent_sym / "media",
                    parent_sym / "private_media",
                    env=env_ok,
                )

            # 4) SQLite -wal symlink -> refused
            ext_wal = base / "ext.wal"
            ext_wal.write_bytes(b"WAL_SENTINEL")
            wal_link = qa / "qa_isolated.sqlite3-wal"
            self._symlink_or_skip(wal_link, ext_wal)
            with self.assertRaises(self.seed_mod.IsolatedQAGuardError):
                self.seed_mod.assert_isolated_qa_runtime(
                    {"ENGINE": "django.db.backends.sqlite3", "NAME": str(db)}, media, pmedia, env=env_ok
                )
            wal_link.unlink()
            self.assertEqual(ext_wal.read_bytes(), b"WAL_SENTINEL")


    def test_guard_non_symlink_marker_and_containment_vectors(self):
        env_ok = {"RASTISI_OWNER_QA_ISOLATED": "1"}
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            qa = base / "qa_root"
            qa.mkdir()
            media = qa / "media"
            pmedia = qa / "private_media"
            media.mkdir()
            pmedia.mkdir()
            db = qa / "qa_isolated.sqlite3"
            db.write_bytes(b"")
            marker = qa / ".rastisi_owner_qa_marker"

            # Valid UTF-8 BOM + CRLF (Windows PS 5.1 Set-Content -Encoding UTF8 compatibility)
            marker.write_bytes(b"\xef\xbb\xbfRASTISI_UNIFIED_OWNER_QA_ISOLATED_ROOT=1\r\n")
            self.assertEqual(
                self.seed_mod.assert_isolated_qa_runtime(
                    {"ENGINE": "django.db.backends.sqlite3", "NAME": str(db)}, media, pmedia, env=env_ok
                ),
                qa.resolve(),
            )

            # Valid UTF-8 no-BOM + LF
            marker.write_bytes(b"RASTISI_UNIFIED_OWNER_QA_ISOLATED_ROOT=1\n")
            self.assertEqual(
                self.seed_mod.assert_isolated_qa_runtime(
                    {"ENGINE": "django.db.backends.sqlite3", "NAME": str(db)}, media, pmedia, env=env_ok
                ),
                qa.resolve(),
            )

            # 1) Invalid marker
            marker.write_bytes(b"WRONG_MARKER=1\n")
            with self.assertRaises(self.seed_mod.IsolatedQAGuardError):
                self.seed_mod.assert_isolated_qa_runtime(
                    {"ENGINE": "django.db.backends.sqlite3", "NAME": str(db)}, media, pmedia, env=env_ok
                )
            marker.write_bytes(b"RASTISI_UNIFIED_OWNER_QA_ISOLATED_ROOT=1\n")

            # 5) MEDIA_ROOT outside QA root (even with marker inside outside dir!) -> refused
            out_media = base / "outside_media"
            out_media.mkdir()
            (out_media / ".rastisi_owner_qa_marker").write_bytes(b"RASTISI_UNIFIED_OWNER_QA_ISOLATED_ROOT=1\n")
            with self.assertRaises(self.seed_mod.IsolatedQAGuardError):
                self.seed_mod.assert_isolated_qa_runtime(
                    {"ENGINE": "django.db.backends.sqlite3", "NAME": str(db)}, out_media, pmedia, env=env_ok
                )

            # 6) PRIVATE_MEDIA_ROOT outside QA root -> refused
            out_pmedia = base / "outside_pmedia"
            out_pmedia.mkdir()
            with self.assertRaises(self.seed_mod.IsolatedQAGuardError):
                self.seed_mod.assert_isolated_qa_runtime(
                    {"ENGINE": "django.db.backends.sqlite3", "NAME": str(db)}, media, out_pmedia, env=env_ok
                )

            # 7) DB with right name in unowned dir (no marker) -> refused
            unowned = base / "unowned_dir"
            unowned.mkdir()
            (unowned / "media").mkdir()
            (unowned / "private_media").mkdir()
            unowned_db = unowned / "qa_isolated.sqlite3"
            unowned_db.write_bytes(b"UNOWNED_SENTINEL")
            with self.assertRaises(self.seed_mod.IsolatedQAGuardError):
                self.seed_mod.assert_isolated_qa_runtime(
                    {"ENGINE": "django.db.backends.sqlite3", "NAME": str(unowned_db)},
                    unowned / "media",
                    unowned / "private_media",
                    env=env_ok,
                )
            self.assertEqual(unowned_db.read_bytes(), b"UNOWNED_SENTINEL")

    def test_seed_cli_subprocess_refuses_symlink_db_with_zero_mutation(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            ext_db = base / "external.sqlite3"
            ext_db.write_bytes(b"DO_NOT_TOUCH")
            qa = base / "qa"
            qa.mkdir()
            (qa / ".rastisi_owner_qa_marker").write_bytes(b"RASTISI_UNIFIED_OWNER_QA_ISOLATED_ROOT=1\n")
            (qa / "media").mkdir()
            (qa / "private_media").mkdir()
            self._symlink_or_skip(qa / "qa_isolated.sqlite3", ext_db)
            cfg = qa / "cfg"
            cfg.mkdir()
            (cfg / "bad_qa_settings.py").write_text(
                f'from shop_core.settings import *\n'
                f'DATABASES = {{"default": {{"ENGINE": "django.db.backends.sqlite3", "NAME": r"{qa / "qa_isolated.sqlite3"}"}}}}\n'
                f'MEDIA_ROOT = r"{qa / "media"}"\n'
                f'PRIVATE_MEDIA_ROOT = r"{qa / "private_media"}"\n',
                encoding="utf-8",
            )
            env = dict(os.environ)
            env["RASTISI_OWNER_QA_ISOLATED"] = "1"
            env["DJANGO_SETTINGS_MODULE"] = "bad_qa_settings"
            env["PYTHONPATH"] = os.pathsep.join(map(str, (cfg, REPO_ROOT)))
            proc = subprocess.run(
                [sys.executable, str(SEED_SCRIPT_PATH)],
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 2)
            self.assertIn("REFUSED:", proc.stderr)
            self.assertEqual(ext_db.read_bytes(), b"DO_NOT_TOUCH")

    def test_ps1_script_static_contract_no_bom_writer_and_ps51_safe(self):
        ps1 = PS1_SCRIPT_PATH.read_text(encoding="utf-8")
        self.assertIn("System.Text.UTF8Encoding($false)", ps1)
        self.assertNotIn("Set-Content -LiteralPath $MarkerFile -Value $MarkerToken -Encoding UTF8", ps1)
        self.assertNotIn("TrimEnd('', '/')", ps1)
        self.assertIn("[string]$ExpectedHead", ps1)
        self.assertIn("[string]$ExpectedTree", ps1)
        self.assertIn("[int]$Port = 8023", ps1)
        self.assertIn("import django, PIL", ps1)
        self.assertIn("finally {", ps1)


@unittest.skipUnless(os.environ.get("SFB_BROWSER_TESTS") == "1", "Set SFB_BROWSER_TESTS=1 to run real Chromium E2E tests")
@override_settings(
    RASTISI_R4_COMPOSITION_ENABLED=True,
    RASTISI_PLATFORM_PRIMARY_HOST="rastisi.localhost",
    ALLOWED_HOSTS=["*"],
)
class Q4BrowserAcceptanceTests(LiveServerTestCase):
    """Q4-02 Real Chromium 2-tab E2E + 320..1920px viewport overflow check."""

    def setUp(self):
        super().setUp()
        self._tmp_media = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp_media.cleanup)
        self._media_override = override_settings(MEDIA_ROOT=self._tmp_media.name)
        self._media_override.enable()
        self.addCleanup(self._media_override.disable)
        self.user, self.store = _provision_store("q4e2e", "q4e2e_owner")
        draft = layout_service.get_or_create_draft(self.store, user=self.user)
        home = draft.pages.get(page_type="home")
        self.hero_sec = StorefrontSection.objects.create(
            page=home, section_key="hero_banner", order=1, is_active=True, settings={"title": "هیرو"}
        )
        self.banner_sec = StorefrontSection.objects.create(
            page=home, section_key="multi_banner", order=2, is_active=True, settings={"title": "بنر"}
        )
        layout_service.publish(self.store, user=self.user)
        self.draft = layout_service.get_or_create_draft(self.store, user=self.user)
        self.d_banner = StorefrontSection.objects.get(page__version=self.draft, stable_id=self.banner_sec.stable_id)
        self.host = f"{self.store.admin_subdomain}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"
        port = self.live_server_url.rsplit(":", 1)[-1]
        self.base_url = f"http://{self.host}:{port}"

    def test_chromium_two_tab_stale_form_preserves_inputs_and_viewport_overflow_matrix(self):
        from playwright.sync_api import sync_playwright

        from concurrent.futures import ThreadPoolExecutor

        c = Client(HTTP_HOST=self.host)
        c.force_login(self.user)
        cookie_name = settings.SESSION_COOKIE_NAME
        session_cookie = c.cookies[cookie_name].value
        add_path = reverse(
            "dashboard:storefront-builder-section-media-add",
            kwargs={"pk": self.d_banner.pk, "kind": "banners"},
        )

        def _publish_and_new_draft():
            layout_service.publish(self.store, user=self.user)
            d_new = layout_service.get_or_create_draft(self.store, user=self.user)
            sec = StorefrontSection.objects.get(page__version=d_new, stable_id=self.banner_sec.stable_id)
            return sec.pk

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context()
            context.add_cookies([{"name": cookie_name, "value": session_cookie, "url": self.base_url}])
            page = context.new_page()

            # Tab 1: Open full-page banner Add form via UI and type unsaved values
            page.goto(f"{self.base_url}{add_path}", wait_until="networkidle")
            page.fill('input[name="title"]', "عنوان تایپ‌شده در تب اول")
            page.fill('input[name="description"]', "توضیح تایپ‌شده در تب اول")
            page.fill('input[name="button_label"]', "مشاهده پیشنهاد")

            # Tab 2 (server-side publish + new draft while Tab 1 stays open)
            with ThreadPoolExecutor(max_workers=1) as pool:
                new_sec_pk = pool.submit(_publish_and_new_draft).result()

            # Tab 1: Submit stale form -> must get 409, preserve inputs, show banner & recovery link
            with page.expect_response(lambda r: add_path in r.url and r.request.method == "POST") as resp_info:
                page.click('main form button[type="submit"]')
            self.assertEqual(resp_info.value.status, 409)
            page.wait_for_selector('[data-media-version-conflict="1"]')
            self.assertEqual(page.input_value('input[name="title"]'), "عنوان تایپ‌شده در تب اول")
            self.assertEqual(page.input_value('input[name="description"]'), "توضیح تایپ‌شده در تب اول")
            self.assertEqual(page.input_value('input[name="button_label"]'), "مشاهده پیشنهاد")
            fresh_link = page.locator('[data-media-conflict-fresh-link="1"]')
            self.assertEqual(fresh_link.count(), 1)

            # Click recovery link -> opens fresh section (200)
            fresh_link.click()
            page.wait_for_load_state("networkidle")
            self.assertIn(f"/sections/{new_sec_pk}/media/banners/", page.url)

            # Viewport overflow matrix 320..1920 on rendered storefront
            storefront_base = f"http://{self.store.slug}.rastisi.localhost:{self.live_server_url.rsplit(':', 1)[-1]}"
            for vw in (320, 375, 768, 1024, 1280, 1920):
                page.set_viewport_size({"width": vw, "height": 800})
                page.goto(f"{storefront_base}/", wait_until="networkidle")
                overflow = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
                self.assertLessEqual(overflow, 1, f"Horizontal overflow detected at {vw}px: {overflow}px")

            browser.close()

        self.assertEqual(PromotionalBanner.objects.filter(section_id=new_sec_pk).count(), 0)
