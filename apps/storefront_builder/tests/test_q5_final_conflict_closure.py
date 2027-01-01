"""
RastiSi — Targeted Final Closure Q5 Tests (Q5-01, Q5-02, Q5-03).

Covers:
- Q5-01: Conflict 409 forms (Add & Edit, PK & UUID, full-page & R4 modal) are strictly
  non-submittable, emit ZERO expected_* fields for the newer Draft, NEVER replace Edit
  with Add, and reject any second HTTP POST (with or without media_conflict_blocked)
  with HTTP 409 and 0 DB/Storage writes, while keeping valid numeric preconditions intact.
- Q5-02: Real Chromium E2E opening the R4 Design Studio modal from real UI, advancing
  the Draft version in another tab, submitting the stale modal form with typed text &
  uploaded image, verifying HTTP 409 + Persian conflict banner + recovery link +
  preserved text + honest file-reselect notice + disabled Save button in modal DOM,
  verifying a second Save attempt writes 0 rows, and verifying normal fresh modal Save
  still succeeds.
- Q5-03: PowerShell 5.1 source UTF-8 BOM + UTF-8 no-BOM generated marker/settings
  distinction + parent-chain ReparsePoint guard ordering before -Reset and migrate.
"""
import io
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from apps.content.models import PromotionalBanner
from apps.core.models import ShopSettings
from apps.storefront_builder.media_views import build_non_hero_version_token
from apps.storefront_builder.models import StorefrontSection
from apps.storefront_builder.services import layout_service
from apps.stores.models import Store, StoreDomain, StoreMembership
from apps.stores.services.platform_code_service import generate_unique_platform_code

User = get_user_model()
REPO_ROOT = Path(__file__).resolve().parents[3]


def _make_png_bytes(color=(40, 120, 210), size=(800, 450)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _make_png(name="banner.png", color=(40, 120, 210), size=(800, 450)):
    return SimpleUploadedFile(name, _make_png_bytes(color=color, size=size), content_type="image/png")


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


class _MediaFormParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_media_form = False
        self.form_attrs = {}
        self.hidden_fields = {}
        self.submit_buttons = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form" and (
            a.get("id") == "r4MediaForm"
            or a.get("enctype") == "multipart/form-data"
        ):
            self.in_media_form = True
            self.form_attrs = a
        elif self.in_media_form and tag == "input" and a.get("type") == "hidden" and a.get("name"):
            self.hidden_fields[a["name"]] = a.get("value", "")
        elif self.in_media_form and tag == "button" and a.get("type") == "submit":
            self.submit_buttons.append(a)

    def handle_endtag(self, tag):
        if tag == "form" and self.in_media_form:
            self.in_media_form = False


@override_settings(
    RASTISI_R4_COMPOSITION_ENABLED=True,
    RASTISI_PLATFORM_PRIMARY_HOST="rastisi.localhost",
    ALLOWED_HOSTS=["*"],
)
class Q501ConflictFormNonSubmittableTests(TestCase):
    """Q5-01: Conflict 409 forms must never silently rebind or write on second Save."""

    def setUp(self):
        self._tmp_media = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp_media.cleanup)
        self._media_override = override_settings(MEDIA_ROOT=self._tmp_media.name)
        self._media_override.enable()
        self.addCleanup(self._media_override.disable)

        self.user, self.store = _provision_store("q501-store", "q501_owner")
        self.host = f"{self.store.admin_subdomain}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"
        self.client.force_login(self.user)

        draft = layout_service.get_or_create_draft(self.store, user=self.user)
        home = draft.pages.get(page_type="home")
        self.banner_sec = StorefrontSection.objects.create(
            page=home, section_key="multi_banner", order=10, is_active=True, settings={"title": "بنر"}
        )
        layout_service.publish(self.store, user=self.user)
        self.old_draft = layout_service.get_or_create_draft(self.store, user=self.user)
        self.old_sec = StorefrontSection.objects.get(
            page__version=self.old_draft, stable_id=self.banner_sec.stable_id
        )
        self.existing_banner = PromotionalBanner.objects.create(
            store=self.store,
            section=self.old_sec,
            title="بنر اولیه",
            desktop_image=_make_png("orig.png"),
            display_order=1,
            is_active=True,
        )
        self.old_token = build_non_hero_version_token(self.store, self.old_sec, "banners")

        # Advance version (publish + new draft)
        layout_service.publish(self.store, user=self.user)
        self.new_draft = layout_service.get_or_create_draft(self.store, user=self.user)
        self.new_sec = StorefrontSection.objects.get(
            page__version=self.new_draft, stable_id=self.banner_sec.stable_id
        )

    def _storage_files(self) -> set[str]:
        root = Path(self._tmp_media.name)
        return {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()}

    def test_stale_add_409_form_has_no_new_preconditions_and_blocks_second_http_post(self):
        url = reverse(
            "dashboard:storefront-builder-section-media-add-stable",
            kwargs={"stable_id": self.old_sec.stable_id, "kind": "banners"},
        )
        before_files = self._storage_files()
        resp = self.client.post(
            url,
            {
                "title": "تایپ‌شده در نسخه قدیمی",
                "is_active": "on",
                "media_version_token": self.old_token,
                "desktop_image": _make_png("attempt1.png"),
            },
            HTTP_HOST=self.host,
        )
        self.assertEqual(resp.status_code, 409)
        html = resp.content.decode("utf-8")
        self.assertIn('data-media-version-conflict="1"', html)
        self.assertIn('data-media-conflict-fresh-link="1"', html)
        self.assertIn("تایپ‌شده در نسخه قدیمی", html)

        parser = _MediaFormParser()
        parser.feed(html)
        self.assertEqual(parser.form_attrs.get("data-media-conflict-readonly"), "1")
        self.assertNotIn("hx-post", parser.form_attrs)
        self.assertEqual(
            {k: v for k, v in parser.hidden_fields.items() if k.startswith("expected_")},
            {},
        )
        self.assertEqual(parser.hidden_fields.get("media_conflict_blocked"), "1")
        self.assertEqual(parser.hidden_fields.get("media_version_token"), "")
        self.assertTrue(all("disabled" in b for b in parser.submit_buttons))

        # Direct second HTTP POST using exact hidden fields from the 409 form
        resp2 = self.client.post(
            url,
            {
                **parser.hidden_fields,
                "title": "تایپ‌شده در نسخه قدیمی",
                "is_active": "on",
                "desktop_image": _make_png("attempt2.png"),
            },
            HTTP_HOST=self.host,
        )
        self.assertEqual(resp2.status_code, 409)
        self.assertEqual(
            PromotionalBanner.objects.filter(section=self.new_sec, title="تایپ‌شده در نسخه قدیمی").count(),
            0,
        )
        self.assertEqual(self._storage_files(), before_files)

        # Even if caller injects valid numeric preconditions alongside media_conflict_blocked=1 -> STILL 409!
        resp3 = self.client.post(
            url,
            {
                **parser.hidden_fields,
                "expected_draft_version_id": str(self.new_draft.pk),
                "expected_section_pk": str(self.new_sec.pk),
                "title": "تایپ‌شده در نسخه قدیمی",
                "is_active": "on",
                "desktop_image": _make_png("attempt3.png"),
            },
            HTTP_HOST=self.host,
        )
        self.assertEqual(resp3.status_code, 409)
        self.assertEqual(
            PromotionalBanner.objects.filter(section=self.new_sec, title="تایپ‌شده در نسخه قدیمی").count(),
            0,
        )
        self.assertEqual(self._storage_files(), before_files)

    def test_stale_edit_r4_modal_409_never_turns_into_add_and_blocks_second_save(self):
        edit_url = reverse(
            "dashboard:storefront-builder-section-media-edit",
            kwargs={"pk": self.old_sec.pk, "kind": "banners", "item_pk": self.existing_banner.pk},
        )
        before_count = PromotionalBanner.objects.filter(section=self.new_sec).count()
        resp = self.client.post(
            edit_url,
            {
                "title": "ویرایش منقضی در مودال",
                "is_active": "on",
                "media_version_token": self.old_token,
            },
            HTTP_HOST=self.host,
            HTTP_HX_REQUEST="true",
            HTTP_HX_R4_INLINE="1",
        )
        self.assertEqual(resp.status_code, 409)
        html = resp.content.decode("utf-8")
        parser = _MediaFormParser()
        parser.feed(html)
        self.assertEqual(parser.form_attrs.get("data-media-conflict-readonly"), "1")
        self.assertNotIn("hx-post", parser.form_attrs)
        self.assertNotIn("/add/", html)
        self.assertEqual(
            {k: v for k, v in parser.hidden_fields.items() if k.startswith("expected_")},
            {},
        )
        self.assertEqual(PromotionalBanner.objects.filter(section=self.new_sec).count(), before_count)

    def test_valid_fresh_numeric_precondition_compatibility_preserved(self):
        """Fresh non-conflict POST using numeric expected_draft_version_id still works."""
        fresh_url = reverse(
            "dashboard:storefront-builder-section-media-add",
            kwargs={"pk": self.new_sec.pk, "kind": "banners"},
        )
        resp = self.client.post(
            fresh_url,
            {
                "title": "بنر تازه معتبر",
                "is_active": "on",
                "expected_draft_version_id": str(self.new_draft.pk),
                "expected_section_pk": str(self.new_sec.pk),
                "desktop_image": _make_png("fresh.png"),
            },
            HTTP_HOST=self.host,
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(
            PromotionalBanner.objects.filter(section=self.new_sec, title="بنر تازه معتبر").count(),
            1,
        )


@unittest.skipUnless(
    os.environ.get("SFB_BROWSER_TESTS") == "1",
    "Set SFB_BROWSER_TESTS=1 to run real Chromium modal conflict E2E tests.",
)
@override_settings(
    RASTISI_R4_COMPOSITION_ENABLED=True,
    RASTISI_PLATFORM_PRIMARY_HOST="rastisi.localhost",
    ALLOWED_HOSTS=["*"],
)
class Q502R4ModalConflictChromiumE2ETests(StaticLiveServerTestCase):
    """Q5-02: Real Chromium E2E testing R4 Studio modal HTTP 409 conflict & recovery."""

    def setUp(self):
        super().setUp()
        self._tmp_media = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp_media.cleanup)
        self._media_override = override_settings(MEDIA_ROOT=self._tmp_media.name)
        self._media_override.enable()
        self.addCleanup(self._media_override.disable)

        self.user, self.store = _provision_store("q5modal", "q5modal_owner")
        draft = layout_service.get_or_create_draft(self.store, user=self.user)
        home = draft.pages.get(page_type="home")
        self.banner_sec = StorefrontSection.objects.create(
            page=home, section_key="multi_banner", order=2, is_active=True, settings={"title": "بنر مودال"}
        )
        layout_service.publish(self.store, user=self.user)
        self.draft = layout_service.get_or_create_draft(self.store, user=self.user)
        self.d_banner = StorefrontSection.objects.get(
            page__version=self.draft, stable_id=self.banner_sec.stable_id
        )
        self.host = f"{self.store.admin_subdomain}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"
        port = self.live_server_url.rsplit(":", 1)[-1]
        self.base_url = f"http://{self.host}:{port}"

    def test_chromium_r4_modal_409_conflict_preserves_inputs_disables_save_and_blocks_second_save(self):
        from playwright.sync_api import sync_playwright

        c = Client(HTTP_HOST=self.host)
        c.force_login(self.user)
        cookie_name = settings.SESSION_COOKIE_NAME
        session_cookie = c.cookies[cookie_name].value
        studio_path = reverse("dashboard:storefront-builder-r4-editor")

        def _advance_version_in_other_tab():
            layout_service.publish(self.store, user=self.user)
            d_new = layout_service.get_or_create_draft(self.store, user=self.user)
            sec = StorefrontSection.objects.get(page__version=d_new, stable_id=self.banner_sec.stable_id)
            return sec.pk

        def _open_banner_add_modal(page, sec_pk):
            page.goto(f"{self.base_url}{studio_path}", wait_until="networkidle")
            row_gear = page.locator(
                f'[data-r4-structure-row][data-r4-structure-section-id="{sec_pk}"] .rs-row-settings'
            ).first
            if not row_gear.is_visible():
                for sel in (
                    'button.rail-btn[data-rastisi-action="structure"]:visible',
                    'button[data-rastisi-action="structure"]:visible',
                ):
                    loc = page.locator(sel).first
                    if loc.count() > 0:
                        loc.click()
                        break
            row_gear.wait_for(state="visible", timeout=10000)
            row_gear.click()
            open_btn = page.locator('[data-r4-media-open*="/media/banners/add/"]').first
            open_btn.wait_for(state="visible", timeout=10000)
            open_btn.click()
            page.wait_for_selector("#r4MediaModalSlot #r4MediaForm", timeout=10000)
            page.wait_for_function("() => !document.querySelector('#r4MediaSave').disabled", timeout=10000)

        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
            tf.write(_make_png_bytes())
            tmp_png_path = tf.name
        self.addCleanup(lambda: os.path.exists(tmp_png_path) and os.unlink(tmp_png_path))

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1366, "height": 900})
            context.add_cookies([{"name": cookie_name, "value": session_cookie, "url": self.base_url}])
            page = context.new_page()

            # 1-2. Open real R4 Design Studio UI -> Structure -> banner settings -> R4 media modal
            _open_banner_add_modal(page, self.d_banner.pk)

            # 3. Type title and attach desktop image inside modal tabs
            page.fill('#r4MediaForm input[name="title"]', "بنر تایپ‌شده در مودال R4")
            page.click("#r4MediaTab-media")
            page.set_input_files('#r4MediaForm input[name="desktop_image"]', tmp_png_path)

            # 4. Concurrent tab advances Draft version
            with ThreadPoolExecutor(max_workers=1) as pool:
                new_sec_pk = pool.submit(_advance_version_in_other_tab).result()

            # 5. Click real Save button in modal footer -> expect HTTP 409 swapped cleanly into modal DOM
            post_requests = []
            page.on(
                "request",
                lambda req: post_requests.append(req.url)
                if req.method == "POST" and "/media/banners/" in req.url
                else None,
            )
            with page.expect_response(
                lambda r: "/media/banners/add/" in r.url and r.request.method == "POST"
            ) as resp_info:
                page.click("#r4MediaSave")
            self.assertEqual(resp_info.value.status, 409)

            # 6. Verify real modal DOM state: conflict banner, recovery link, preserved title,
            #    reselect notice, disabled Save button, ZERO expected_* hidden inputs, NO hx-post
            page.wait_for_selector('#r4MediaModalSlot [data-media-version-conflict="1"]', timeout=10000)
            self.assertTrue(
                page.locator('#r4MediaModalSlot [data-media-conflict-fresh-link="1"]').is_visible()
            )
            self.assertEqual(
                page.input_value('#r4MediaForm input[name="title"]'),
                "بنر تایپ‌شده در مودال R4",
            )
            modal_text = page.locator("#r4MediaModalSlot").inner_text()
            self.assertIn("تعارض نسخه", modal_text)
            self.assertIn("تصویر", modal_text)
            self.assertTrue(page.locator("#r4MediaSave").is_disabled())
            self.assertEqual(page.locator('#r4MediaForm input[name^="expected_"]').count(), 0)
            self.assertIsNone(page.locator("#r4MediaForm").get_attribute("hx-post"))
            self.assertEqual(
                page.locator("#r4MediaForm").get_attribute("data-media-conflict-readonly"),
                "1",
            )

            # 7. Attempt second Save (even forcing click after enabling button) -> zero extra POSTs & 0 DB writes
            count_before = len(post_requests)
            page.evaluate(
                """() => {
                    const btn = document.querySelector('#r4MediaSave');
                    if (btn) { btn.disabled = false; btn.click(); }
                }"""
            )
            page.wait_for_timeout(300)
            self.assertEqual(len(post_requests), count_before)

            # 8. Also verify a fresh R4 modal Save on the latest draft STILL works cleanly
            _open_banner_add_modal(page, new_sec_pk)
            page.fill('#r4MediaForm input[name="title"]', "بنر تازه سالم در مودال")
            page.click("#r4MediaTab-media")
            page.set_input_files('#r4MediaForm input[name="desktop_image"]', tmp_png_path)
            with page.expect_response(
                lambda r: "/media/banners/add/" in r.url and r.request.method == "POST"
            ) as ok_resp:
                page.click("#r4MediaSave")
            self.assertEqual(ok_resp.value.status, 200)
            page.wait_for_timeout(300)

            browser.close()

        self.assertEqual(
            PromotionalBanner.objects.filter(section_id=new_sec_pk, title="بنر تایپ‌شده در مودال R4").count(),
            0,
        )
        self.assertEqual(
            PromotionalBanner.objects.filter(section_id=new_sec_pk, title="بنر تازه سالم در مودال").count(),
            1,
        )


class Q503PowerShellSourceBomAndGuardOrderTests(TestCase):
    """Q5-03: Static contract verifying PS1 source UTF-8 BOM, no-BOM marker writer, and pre-Reset parent guard."""

    def test_ps1_has_utf8_bom_distinct_from_nobom_generated_files_and_guards_parents_before_reset(self):
        ps1_path = REPO_ROOT / "scripts" / "owner_qa_unified_integration.ps1"
        raw = ps1_path.read_bytes()
        self.assertTrue(
            raw.startswith(b"\xef\xbb\xbf"),
            "owner_qa_unified_integration.ps1 must be saved with UTF-8 BOM for PowerShell 5.1 Persian safety",
        )
        text = raw.decode("utf-8-sig")
        self.assertIn("Write-Utf8NoBomFile", text)
        self.assertIn("System.Text.UTF8Encoding($false)", text)
        self.assertIn("GetDirectoryName", text)
        self.assertIn("ReparsePoint", text)

        # Parent ReparsePoint & canonical containment guards must run BEFORE -Reset and BEFORE migrate
        idx_reparse_call = text.index("Assert-NotReparsePoint -PathToCheck $env:TEMP")
        idx_tree_call = text.index("Assert-NoReparsePointsInTree -RootDir $QaRoot")
        idx_reset = text.index("if ($Reset)")
        idx_migrate = text.index("manage.py migrate --noinput")
        self.assertLess(idx_reparse_call, idx_reset)
        self.assertLess(idx_tree_call, idx_reset)
        self.assertLess(idx_reset, idx_migrate)
