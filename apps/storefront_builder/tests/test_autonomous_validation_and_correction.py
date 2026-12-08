"""Tests for RastiSi Autonomous Template Validation, Correction Instructions, and Preflight Preview."""

import io
import zipfile
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from apps.content.models import MediaAsset
from apps.stores.models import Store, StoreMembership
from apps.stores.services.platform_code_service import generate_unique_platform_code

from ..models import MasterCompositionTemplate
from ..services import authoring_contract, html_template_import, layout_service


def _png_bytes():
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (30, 60, 100)).save(buf, format="PNG")
    return buf.getvalue()


def _zip_from_files(entries: dict[str, bytes | str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    return buf.getvalue()


@override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True, ALLOWED_HOSTS=[".localhost"])
class AutonomousValidationAndCorrectionTests(TestCase):
    def _make_store(self, slug, *, superuser=False):
        user = get_user_model().objects.create_user(slug, is_staff=superuser, is_superuser=superuser)
        store = Store.objects.create(
            name=f"Store {slug}",
            slug=slug,
            admin_subdomain=slug,
            status=Store.Status.ACTIVE,
            platform_code=generate_unique_platform_code(),
        )
        StoreMembership.objects.create(
            store=store,
            user=user,
            role=StoreMembership.Role.OWNER,
            status=StoreMembership.MembershipStatus.ACTIVE,
            accepted_at=timezone.now(),
        )
        client = Client(HTTP_HOST=f"{slug}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}")
        client.force_login(user)
        draft = layout_service.get_or_create_draft(store, user=user)
        return store, user, client, draft

    def setUp(self):
        self.owner_store, _, self.owner_client, _ = self._make_store("av-owner", superuser=True)
        self.store_a, _, self.client_a, self.draft_a = self._make_store("av-alpha", superuser=False)
        self.store_b, _, self.client_b, _ = self._make_store("av-beta", superuser=False)
        self.master_url = reverse("dashboard:storefront-builder-v4-master")
        self.private_url = reverse("dashboard:storefront-builder-v4-private")

    def test_three_explicit_acceptance_outcomes_and_multi_diagnostic_collection(self):
        # 1. READY: clean package with valid local image, valid links, zero warnings
        ready_zip = _zip_from_files({
            "index.html": (
                "<!doctype html><html lang='fa' dir='rtl'><head><meta charset='utf-8'><title>ساده</title></head>"
                "<body><header><a class='store-logo' href='/'>برند</a></header>"
                "<main><section><h1>سلام</h1><img src='assets/ok.png' alt='ok'><a href='/products'>محصولات</a></section></main>"
                "<footer><p>کپی‌رایت</p></footer></body></html>"
            ),
            "assets/ok.png": _png_bytes(),
        })
        res_ready = html_template_import.analyze_html_package(SimpleUploadedFile("ready.zip", ready_zip, content_type="application/zip"))
        self.assertEqual(res_ready["acceptance_outcome"], "READY")
        self.assertTrue(res_ready["convertible"])
        self.assertEqual(res_ready["blocking_errors"], [])
        self.assertEqual(res_ready["diagnostics"], [])

        # 2. READY_WITH_WARNINGS: leaf commercial component with container CSS normalized + missing image + broken link
        warn_zip = _zip_from_files({
            "index.html": (
                "<!doctype html><html lang='fa' dir='rtl'><head><meta charset='utf-8'><title>هشدار</title>"
                "<style>.grid-leaf { display: grid; grid-template-columns: repeat(3, 1fr); gap: 16px; }</style></head>"
                "<body><main><div class='grid-leaf' data-r4-element='catalog_grid'></div>"
                "<img src='assets/missing.png' alt='missing'><a href='nonexistent.html'>خراب</a></main></body></html>"
            ),
            "collections.html": "<!doctype html><html lang='fa' dir='rtl'><head><title>دسته‌ها</title></head><body><main><h1>دسته‌بندی‌ها</h1></main></body></html>",
        })
        res_warn = html_template_import.analyze_html_package(SimpleUploadedFile("warn.zip", warn_zip, content_type="application/zip"))
        self.assertEqual(res_warn["acceptance_outcome"], "READY_WITH_WARNINGS")
        self.assertTrue(res_warn["convertible"])
        self.assertEqual(res_warn["blocking_errors"], [])
        # /collections.html must be canonically classified as category (/collections)
        self.assertIn("/collections", [p["slug"] for p in res_warn["pages"]])
        codes = {d["code"] for d in res_warn["diagnostics"]}
        self.assertIn("normalized_layout", codes)
        self.assertIn("missing_local_media", codes)
        self.assertIn("broken_internal_link", codes)
        self.assertIn("READY_WITH_WARNINGS", res_warn["correction_instruction_fa"])

        # 3. CORRECTION_REQUIRED: multiple pages exceeding MAX_HTML_NODES_PER_PAGE collected together without crashing
        heavy_divs = "".join(f"<div><p>item {i}</p></div>" for i in range(95))
        corr_zip = _zip_from_files({
            "index.html": f"<!doctype html><html lang='fa' dir='rtl'><head><title>سنگین</title></head><body><main>{heavy_divs}</main></body></html>",
            "about.html": f"<!doctype html><html lang='fa' dir='rtl'><head><title>درباره</title></head><body><main>{heavy_divs}</main></body></html>",
        })
        res_corr = html_template_import.analyze_html_package(SimpleUploadedFile("corr.zip", corr_zip, content_type="application/zip"))
        self.assertEqual(res_corr["acceptance_outcome"], "CORRECTION_REQUIRED")
        self.assertFalse(res_corr["convertible"])
        # Both index.html and about.html blocking errors collected independently
        blocked_files = {b["source_file"] for b in res_corr["blocking_errors"]}
        self.assertEqual(blocked_files, {"index.html", "about.html"})
        for b in res_corr["blocking_errors"]:
            self.assertEqual(b["allowed_value"], html_template_import.MAX_HTML_NODES_PER_PAGE)
            self.assertGreater(b["actual_value"], html_template_import.MAX_HTML_NODES_PER_PAGE)
            self.assertIsNotNone(b["line"])
        self.assertIn("CORRECTION_REQUIRED", res_corr["correction_instruction_fa"])
        self.assertIn("index.html", res_corr["correction_instruction_fa"])
        self.assertIn("about.html", res_corr["correction_instruction_fa"])
        self.assertIn(authoring_contract.AUTHORING_STANDARD_VERSION, res_corr["correction_instruction_en"])

    def test_temporary_preflight_preview_is_tenant_isolated_non_persisting_and_cleanable(self):
        before_templates = MasterCompositionTemplate.objects.count()
        before_assets = MediaAsset.objects.count()
        before_comp = self.draft_a.composition

        ready_zip = _zip_from_files({
            "index.html": (
                "<!doctype html><html lang='fa' dir='rtl'><head><meta charset='utf-8'><title>پیش‌نمایش موقت</title></head>"
                "<body><header><a class='store-logo' href='/'>فروشگاه آلفا</a></header>"
                "<main><h1>تیتر پیش‌سنجی</h1></main><footer><p>فوتر</p></footer></body></html>"
            ),
        })
        resp = self.client_a.post(
            self.private_url,
            {"action": "analyze_html", "file": SimpleUploadedFile("p.zip", ready_zip, content_type="application/zip")},
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        data = resp.json()
        self.assertEqual(data["acceptance_outcome"], "READY")
        self.assertTrue(data.get("preflight_preview_token"))
        self.assertTrue(data.get("preflight_preview_url"))

        # Zero DB persistence during preflight
        self.assertEqual(MasterCompositionTemplate.objects.count(), before_templates)
        self.assertEqual(MediaAsset.objects.count(), before_assets)
        self.draft_a.refresh_from_db()
        self.assertEqual(self.draft_a.composition, before_comp)

        # Authorized store A can view temporary native preview
        preview_resp = self.client_a.get(data["preflight_preview_url"])
        self.assertEqual(preview_resp.status_code, 200)
        self.assertContains(preview_resp, "تیتر پیش‌سنجی")

        # Cross-tenant Store B cannot view Store A's temporary preview (404)
        self.assertEqual(self.client_b.get(data["preflight_preview_url"]).status_code, 404)

        # Master endpoint rejects private preview token (404)
        self.assertEqual(
            self.owner_client.get(f"{self.master_url}?preflight_preview={data['preflight_preview_token']}").status_code,
            404,
        )

        # Explicit cleanup removes temporary preview immediately
        disc = self.client_a.post(
            self.private_url,
            {"action": "discard_preflight_preview", "token": data["preflight_preview_token"]},
        )
        self.assertEqual(disc.status_code, 200)
        self.assertEqual(self.client_a.get(data["preflight_preview_url"]).status_code, 404)

    def test_generated_instructions_include_mandatory_delivery_requirements(self):
        fa = authoring_contract.render_ai_master_instruction({}, scope="private", lang="fa")
        self.assertIn("بسته کامل و قابل دانلود", fa)
        self.assertIn("ارائه صرفاً تکه‌کد", fa)
        self.assertIn("درون فایل تصویر ممنوع است", fa)
        self.assertIn("لایسنس معتبر", fa)

        en = authoring_contract.render_ai_master_instruction({}, scope="platform", lang="en")
        self.assertIn("complete downloadable HTML/ZIP package", en)
        self.assertIn("do NOT provide only code snippets", en)
        self.assertIn("Never embed UI controls", en)
        self.assertIn("properly licensed", en)
