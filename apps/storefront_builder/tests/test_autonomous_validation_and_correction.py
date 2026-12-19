"""Tests for RastiSi Autonomous Template Validation, Correction Instructions, and Preflight Preview."""

import io
import zipfile
from pathlib import Path

from django.conf import settings
from django.core.cache import cache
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
        host = "platformadmins.rastisi.localhost" if superuser else f"{slug}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"
        client = Client(HTTP_HOST=host)
        client.force_login(user)
        draft = layout_service.get_or_create_draft(store, user=user)
        return store, user, client, draft

    def setUp(self):
        cache.clear()
        self.owner_store, _, self.owner_client, _ = self._make_store("av-owner", superuser=True)
        self.store_a, _, self.client_a, self.draft_a = self._make_store("av-alpha", superuser=False)
        self.store_b, _, self.client_b, _ = self._make_store("av-beta", superuser=False)
        self.master_url = "/template-factory/studio/master/"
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
        heavy_divs = "".join(f"<div><p>item {i}</p></div>" for i in range(html_template_import.MAX_HTML_NODES_PER_PAGE // 2 + 25))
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
        self.assertFalse(res_corr["analysis_complete"])
        self.assertIsNone(res_corr["native_nodes"])
        self.assertIsNone(res_corr["native_depth"])
        self.assertIsNone(res_corr["serialized_bytes"])
        for b in res_corr["blocking_errors"]:
            self.assertEqual(b["budget_type"], "effective_source_nodes")
            self.assertEqual(b["allowed_value"], html_template_import.MAX_HTML_NODES_PER_PAGE)
            self.assertIsInstance(b["actual_value"], int)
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

    def test_no_silent_diagnostic_truncation_and_explicit_cap_disclosure(self):
        # 55 warnings (above old 40/30 caps) must ALL appear in correction instructions without truncation
        z55_files = {}
        for page_i, fname in enumerate(["index.html", "about.html", "contact.html", "brands.html", "journal.html", "collections.html"]):
            links = "".join(f"<a href='missing-{page_i * 10 + j}.html'>link {page_i * 10 + j}</a>" for j in range(10))
            z55_files[fname] = f"<!doctype html><html lang='fa' dir='rtl'><head><title>P{page_i}</title></head><body><main>{links}</main></body></html>"
        z55 = _zip_from_files(z55_files)
        res55 = html_template_import.analyze_html_package(SimpleUploadedFile("w55.zip", z55, content_type="application/zip"))
        self.assertEqual(res55["acceptance_outcome"], "READY_WITH_WARNINGS")
        self.assertGreaterEqual(len(res55["diagnostics"]), 55)
        self.assertIn("missing-54.html", res55["correction_instruction_fa"])
        self.assertIn("missing-54.html", res55["correction_instruction_en"])

        # Trigger protective MAX_DIAGNOSTICS cap and verify explicit disclosure
        css_rules = "\n".join(f".c{i} {{ animation: spin 1s; filter: blur(1px); }}" for i in range(75))
        divs = "".join(f"<div class='c{i}'>x</div>" for i in range(75))
        zcap = _zip_from_files({
            "index.html": f"<!doctype html><html lang='fa' dir='rtl'><head><title>Cap</title><style>{css_rules}</style></head><body><main>{divs}</main></body></html>",
        })
        res_cap = html_template_import.analyze_html_package(SimpleUploadedFile("cap.zip", zcap, content_type="application/zip"))
        self.assertTrue(res_cap["diagnostics_truncated"])
        self.assertIn("سقف حفاظتی", res_cap["correction_instruction_fa"])
        self.assertIn("protective cap", res_cap["correction_instruction_en"])

    def test_temporary_preview_media_never_leaks_unrelated_persistent_media_asset(self):
        # Create an unrelated persistent red MediaAsset in store_a (could collide with symbolic asset_id=1)
        red_buf = io.BytesIO()
        Image.new("RGB", (32, 32), (220, 20, 20)).save(red_buf, format="PNG")
        unrelated = MediaAsset(store=self.store_a)
        unrelated.image.save("unrelated-red.png", SimpleUploadedFile("unrelated-red.png", red_buf.getvalue(), content_type="image/png"), save=True)

        # Upload a blue image inside the preflight ZIP
        blue_buf = io.BytesIO()
        Image.new("RGB", (48, 48), (20, 80, 220)).save(blue_buf, format="PNG")
        blue_bytes = blue_buf.getvalue()
        z = _zip_from_files({
            "index.html": (
                "<!doctype html><html lang='fa' dir='rtl'><head><title>Media Preview</title></head>"
                "<body><main><img src='assets/blue.png' alt='blue'></main></body></html>"
            ),
            "assets/blue.png": blue_bytes,
        })
        resp = self.client_a.post(
            self.private_url,
            {"action": "analyze_html", "file": SimpleUploadedFile("blue.zip", z, content_type="application/zip")},
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        data = resp.json()
        preview_url = data["preflight_preview_url"]
        html_resp = self.client_a.get(preview_url)
        self.assertEqual(html_resp.status_code, 200)
        html_text = html_resp.content.decode("utf-8")
        self.assertIn("preflight_asset=1", html_text)
        self.assertNotIn("unrelated-red", html_text)

        # Fetch the temporary asset endpoint and confirm exact uploaded blue PNG bytes
        asset_url = f"{preview_url}&preflight_asset=1"
        img_resp = self.client_a.get(asset_url)
        self.assertEqual(img_resp.status_code, 200)
        self.assertEqual(img_resp["Content-Type"], "image/png")
        self.assertEqual(img_resp.content, blue_bytes)

        # Cross-tenant Store B cannot fetch Store A's temporary preflight asset
        self.assertEqual(self.client_b.get(asset_url).status_code, 404)

    def test_server_side_import_enforces_blocking_contract_and_sha256_consistency(self):
        # 1. Corrupt ZIP returns HTTP 400 with correction instructions
        corrupt_resp = self.client_a.post(
            self.private_url,
            {"action": "analyze_html", "file": SimpleUploadedFile("bad.zip", b"not-a-zip", content_type="application/zip")},
        )
        self.assertEqual(corrupt_resp.status_code, 400)
        corrupt_data = corrupt_resp.json()
        self.assertEqual(corrupt_data["acceptance_outcome"], "CORRECTION_REQUIRED")
        self.assertTrue(corrupt_data.get("correction_instruction_fa"))
        self.assertTrue(corrupt_data.get("correction_instruction_en"))

        # 2. Direct import_html on a CORRECTION_REQUIRED package is rejected server-side (400)
        heavy_divs = "".join(f"<div><p>item {i}</p></div>" for i in range(html_template_import.MAX_HTML_NODES_PER_PAGE // 2 + 25))
        blocked_zip = _zip_from_files({
            "index.html": f"<!doctype html><html lang='fa' dir='rtl'><head><title>Blocked</title></head><body><main>{heavy_divs}</main></body></html>",
        })
        imp_blocked = self.client_a.post(
            self.private_url,
            {"action": "import_html", "file": SimpleUploadedFile("blocked.zip", blocked_zip, content_type="application/zip")},
        )
        self.assertEqual(imp_blocked.status_code, 400)
        self.assertEqual(imp_blocked.json()["acceptance_outcome"], "CORRECTION_REQUIRED")
        self.assertEqual(MasterCompositionTemplate.objects.count(), 0)

        # 3. Mismatched analyzed_package_sha256 is rejected with HTTP 409 package_mismatch
        valid_zip = _zip_from_files({
            "index.html": "<!doctype html><html lang='fa' dir='rtl'><head><title>Valid</title></head><body><main><h1>OK</h1></main></body></html>",
        })
        imp_mismatch = self.client_a.post(
            self.private_url,
            {
                "action": "import_html",
                "file": SimpleUploadedFile("valid.zip", valid_zip, content_type="application/zip"),
                "analyzed_package_sha256": "0" * 64,
            },
        )
        self.assertEqual(imp_mismatch.status_code, 409)
        self.assertEqual(imp_mismatch.json()["error"], "package_mismatch")

    def test_server_requires_analyzed_identity_and_warning_acceptance_when_preflight_required(self):
        warn_zip = _zip_from_files({
            "index.html": "<!doctype html><html lang='fa' dir='rtl'><head><title>Warn</title></head><body><main><a href='missing.html'>broken</a></main></body></html>",
        })
        # Missing analyzed_package_sha256 with preflight_required=1 -> 400 preflight_identity_required
        r1 = self.client_a.post(
            self.private_url,
            {"action": "import_html", "preflight_required": "1", "file": SimpleUploadedFile("w.zip", warn_zip, content_type="application/zip")},
        )
        self.assertEqual(r1.status_code, 400)
        self.assertEqual(r1.json()["error"], "preflight_identity_required")

        # Analyze first to get real package_sha256
        an = self.client_a.post(
            self.private_url,
            {"action": "analyze_html", "file": SimpleUploadedFile("w.zip", warn_zip, content_type="application/zip")},
        ).json()
        sha = an["package_sha256"]

        # Without warnings_accepted=true -> 400 warnings_acceptance_required
        r2 = self.client_a.post(
            self.private_url,
            {
                "action": "import_html",
                "preflight_required": "1",
                "analyzed_package_sha256": sha,
                "file": SimpleUploadedFile("w.zip", warn_zip, content_type="application/zip"),
            },
        )
        self.assertEqual(r2.status_code, 400)
        self.assertEqual(r2.json()["error"], "warnings_acceptance_required")

        # With warnings_accepted=true + exact SHA-256 -> 200 OK
        r3 = self.client_a.post(
            self.private_url,
            {
                "action": "import_html",
                "preflight_required": "1",
                "analyzed_package_sha256": sha,
                "warnings_accepted": "true",
                "file": SimpleUploadedFile("w.zip", warn_zip, content_type="application/zip"),
            },
        )
        self.assertEqual(r3.status_code, 200, r3.content)
