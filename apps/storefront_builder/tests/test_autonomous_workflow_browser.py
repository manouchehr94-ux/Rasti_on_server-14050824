"""Live-server Playwright browser verification for the full Autonomous Validation & Correction Workflow.

Tests the REAL Studio UI upload flow against:
- A clean READY package
- A corrupt ZIP (HTTP 400 -> CORRECTION_REQUIRED with copy/download correction controls)
- The 4 unmodified independent AI owner packages (when present in SFB_INDEPENDENT_FIXTURE_DIR)
"""

import io
import os
import tempfile
import unittest
import zipfile
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from apps.content.models import MediaAsset
from apps.core.models import ShopSettings
from apps.stores.models import Store, StoreMembership
from apps.stores.services.platform_code_service import generate_unique_platform_code

from ..models import MasterCompositionTemplate
from ..services import layout_service

os.environ.setdefault("DJANGO_ALLOW_ASYNC_UNSAFE", "true")

CUSTOMER_HOST = f"auto-val-store.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"


def _make_png(rgb=(30, 90, 180), size=(64, 64)):
    buf = io.BytesIO()
    Image.new("RGB", size, rgb).save(buf, format="PNG")
    return buf.getvalue()


@unittest.skipUnless(os.environ.get("SFB_BROWSER_TESTS") == "1", "Set SFB_BROWSER_TESTS=1 to run live-browser tests")
@override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True, ALLOWED_HOSTS=[CUSTOMER_HOST, ".localhost", "127.0.0.1"])
class AutonomousValidationWorkflowBrowserTests(StaticLiveServerTestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("auto-val-merchant", is_staff=False, is_superuser=False)
        self.store = Store.objects.create(
            name="AutoVal Store",
            slug="auto-val-store",
            admin_subdomain="auto-val-store",
            status=Store.Status.ACTIVE,
            platform_code=generate_unique_platform_code(),
        )
        ShopSettings.provision_for(self.store)
        StoreMembership.objects.create(
            store=self.store,
            user=self.user,
            role=StoreMembership.Role.OWNER,
            status=StoreMembership.MembershipStatus.ACTIVE,
            accepted_at=timezone.now(),
        )
        self.draft = layout_service.get_or_create_draft(self.store, user=self.user)
        # Seed an unrelated persistent red MediaAsset (pk=1) to prove temporary preview NEVER resolves to it
        unrelated = MediaAsset(store=self.store)
        unrelated.image.save(
            "unrelated-red.png",
            SimpleUploadedFile("unrelated-red.png", _make_png((220, 20, 20), (32, 32)), content_type="image/png"),
            save=True,
        )

    def test_full_studio_upload_validation_preview_correction_and_conversion_workflow(self):
        from playwright.sync_api import sync_playwright

        merchant_client = Client(HTTP_HOST=CUSTOMER_HOST)
        merchant_client.force_login(self.user)
        session_cookie = merchant_client.cookies[settings.SESSION_COOKIE_NAME].value
        port = self.live_server_url.rsplit(":", 1)[1]
        base = f"http://{CUSTOMER_HOST}:{port}"
        initial_draft_comp = self.draft.composition

        fixture_dir = Path(os.environ.get("SFB_INDEPENDENT_FIXTURE_DIR", ""))
        independent_packages = [
            ("zaman-negar- Arena ai.zip", "CORRECTION_REQUIRED"),
            ("zaman-negar Arena2.zip", "CORRECTION_REQUIRED"),
            ("zamannegar_rastisi_r4_theme_v1.0.0-chat Gpt.zip", "CORRECTION_REQUIRED"),
            ("zaman-negar-rastisi-r4 - Gemini.zip", "READY_WITH_WARNINGS"),
            ("zamannegar-theme- claude.zip", "READY_WITH_WARNINGS"),
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            # Build a clean READY ZIP and a corrupt ZIP
            ready_zip = tmp / "clean-ready.zip"
            with zipfile.ZipFile(ready_zip, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("assets/blue.png", _make_png((20, 90, 210), (120, 80)))
                zf.writestr(
                    "index.html",
                    "<!doctype html><html lang='fa' dir='rtl'><head><meta charset='utf-8'><title>تمیز</title></head>"
                    "<body><header><a class='store-logo' href='/'>فروشگاه تمیز</a></header>"
                    "<main><h1>صفحه تمیز</h1><img src='assets/blue.png' alt='آبی'></main>"
                    "<footer><p>فوتر</p></footer></body></html>",
                )
            corrupt_zip = tmp / "corrupt.zip"
            corrupt_zip.write_bytes(b"NOT_A_VALID_ZIP_ARCHIVE")

            with sync_playwright() as p:
                browser = p.chromium.launch(
                    args=[
                        "--no-sandbox",
                        "--disable-gpu",
                        "--no-proxy-server",
                        f"--host-resolver-rules=MAP {CUSTOMER_HOST} 127.0.0.1",
                    ],
                )
                ctx = browser.new_context(viewport={"width": 1440, "height": 900})
                ctx.add_cookies([{"name": settings.SESSION_COOKIE_NAME, "value": session_cookie, "domain": CUSTOMER_HOST, "path": "/"}])
                page = ctx.new_page()
                page.goto(base + reverse("dashboard:storefront-builder-r4-v4"), wait_until="networkidle")
                page.locator("#btnTemplateOpsMenu").wait_for(state="visible", timeout=8000)
                page.locator("#btnTemplateOpsMenu").click()
                page.locator("#btnCustomerImportHtml").wait_for(state="visible", timeout=8000)

                def open_and_analyze(file_path: Path):
                    if not page.locator("#masterHtmlImportFile").is_visible():
                        if not page.locator("#btnCustomerImportHtml").is_visible():
                            page.locator("#btnTemplateOpsMenu").click()
                        page.locator("#btnCustomerImportHtml").click()
                        page.locator("#masterHtmlImportFile").wait_for(state="visible", timeout=5000)
                    page.locator("#masterHtmlImportFile").set_input_files(str(file_path))
                    page.get_by_role("button", name="بررسی بسته و شناسایی عناصر").click()
                    page.locator("[data-acceptance-outcome]").wait_for(state="visible", timeout=15000)

                # 0. Before preflight, conversion button must be completely HIDDEN
                if not page.locator("#btnCustomerImportHtml").is_visible():
                    page.locator("#btnTemplateOpsMenu").click()
                page.locator("#btnCustomerImportHtml").click()
                page.locator("#masterHtmlImportFile").wait_for(state="visible", timeout=5000)
                import_btn_loc = page.locator("button:has-text('تبدیل و ورود به کتابخانهٔ خصوصی')")
                self.assertFalse(import_btn_loc.is_visible(), "Conversion button must be hidden before preflight")

                # 1. Corrupt ZIP -> HTTP 400 -> CORRECTION_REQUIRED with copy & download correction buttons, import HIDDEN
                open_and_analyze(corrupt_zip)
                self.assertEqual(page.locator("[data-acceptance-outcome]").get_attribute("data-acceptance-outcome"), "CORRECTION_REQUIRED")
                self.assertTrue(page.locator("#btnCopyCorrectionInstruction").is_visible())
                self.assertTrue(page.locator("#btnDownloadCorrectionReport").is_visible())
                self.assertFalse(import_btn_loc.is_visible(), "Conversion button must remain hidden on CORRECTION_REQUIRED")

                # 2. Clean READY ZIP -> READY, temporary preview decodes actual uploaded blue image (never unrelated red MediaAsset)
                open_and_analyze(ready_zip)
                self.assertEqual(page.locator("[data-acceptance-outcome]").get_attribute("data-acceptance-outcome"), "READY")
                self.assertTrue(page.locator("#btnPreflightPreviewBeforeAccept").is_visible())
                self.assertFalse(page.get_by_role("button", name="تبدیل و ورود به کتابخانهٔ خصوصی").is_disabled())

                # Open temporary preview before acceptance and verify real uploaded image decodes
                page.locator("#btnPreflightPreviewBeforeAccept").click()
                page.locator("#previewOverlay.open").wait_for(state="visible", timeout=5000)
                iframe = page.frame_locator("#previewFrame iframe")
                iframe.locator("img").first.wait_for(state="visible", timeout=5000)
                img_info = iframe.locator("img").first.evaluate("i => ({src: i.src, complete: i.complete, w: i.naturalWidth, h: i.naturalHeight})")
                self.assertTrue(img_info["complete"] and img_info["w"] == 120 and img_info["h"] == 80, f"Unexpected preview image: {img_info}")
                self.assertIn("preflight_asset=", img_info["src"])
                self.assertNotIn("unrelated-red", img_info["src"])
                page.locator("#btnExitPreview").click()

                # 3. Verify all 4 unmodified independent AI owner packages when fixture dir is provided
                if fixture_dir.is_dir():
                    for filename, expected_outcome in independent_packages:
                        zp = fixture_dir / filename
                        if not zp.exists():
                            continue
                        open_and_analyze(zp)
                        actual = page.locator("[data-acceptance-outcome]").get_attribute("data-acceptance-outcome")
                        self.assertEqual(actual, expected_outcome, f"{filename}: expected {expected_outcome}, got {actual}")
                        self.assertTrue(page.locator("#btnCopyCorrectionInstruction").is_visible())
                        self.assertTrue(page.locator("#btnDownloadCorrectionReport").is_visible())
                        import_btn = page.locator("button:has-text('تبدیل و ورود به کتابخانهٔ خصوصی')")
                        if expected_outcome == "CORRECTION_REQUIRED":
                            self.assertFalse(import_btn.is_visible(), f"{filename} must hide conversion button")
                        else:
                            # READY_WITH_WARNINGS: conversion button stays hidden until explicit warning acceptance checkbox is checked
                            self.assertTrue(page.locator("#preflightAcceptWarnings").is_visible(), f"{filename} must show warning acceptance checkbox")
                            self.assertFalse(import_btn.is_visible(), f"{filename} must hide conversion until warnings are accepted")
                            page.locator("#preflightAcceptWarnings").check()
                            self.assertTrue(import_btn.is_visible(), f"{filename} must reveal conversion after warning acceptance")
                            self.assertFalse(import_btn.is_disabled(), f"{filename} must enable conversion after warning acceptance")
                            # Expand all diagnostics if Show All button is present (zero silent truncation)
                            if page.locator("#btnShowAllDiagnostics").is_visible():
                                page.locator("#preflightDiagnosticsDetails summary").click()
                                page.locator("#btnShowAllDiagnostics").click()
                                count_li = page.locator("#preflightDiagnosticsList li").count()
                                self.assertGreater(count_li, 30, f"Expected >30 diagnostics rendered after Show All for {filename}")
                            # Verify temporary native preview decodes real uploaded images from the package
                            page.locator("#btnPreflightPreviewBeforeAccept").click()
                            page.locator("#previewOverlay.open").wait_for(state="visible", timeout=5000)
                            pf = page.frame_locator("#previewFrame iframe")
                            pf.locator("img").first.wait_for(state="visible", timeout=8000)
                            broken = pf.locator("body").evaluate(
                                "() => [...document.querySelectorAll('img')].filter(i => !i.complete || i.naturalWidth === 0).length"
                            )
                            self.assertEqual(broken, 0, f"Broken temporary preview images in {filename}")
                            page.locator("#btnExitPreview").click()

                    # Convert the last accepted package (Claude) through the real UI button and verify persistence
                    page.get_by_role("button", name="تبدیل و ورود به کتابخانهٔ خصوصی").click()
                    page.wait_for_url("**?private=**", timeout=15000)
                    self.assertEqual(MasterCompositionTemplate.objects.filter(store=self.store, library=MasterCompositionTemplate.Library.PRIVATE).count(), 1)

                # Existing store draft must remain completely untouched before explicit confirmation
                self.draft.refresh_from_db()
                self.assertEqual(self.draft.composition, initial_draft_comp)
                browser.close()
