"""Live-server Playwright browser acceptance tests for RastiSi Universal Template Factory.

Run in authorized CI/cloud environments with:
  SFB_BROWSER_TESTS=1 python3 manage.py test apps.storefront_builder.tests.test_universal_template_factory_browser --noinput

Verifies real live-server rendering (never page.set_content()) across:
  1440, 1200, 1024, 768, 390, and 360px viewports.
"""

import os
import unittest
from ._r4_support import html_import_payload
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.core.models import ShopSettings
from apps.stores.models import Store, StoreMembership
from apps.stores.services.platform_code_service import generate_unique_platform_code

from ..services import layout_service

os.environ.setdefault("DJANGO_ALLOW_ASYNC_UNSAFE", "true")

REF_DIR = Path(settings.BASE_DIR) / "docs" / "standard" / "reference_packages"
CUSTOMER_HOST = f"browser-store.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"
VIEWPORTS = [
    (1440, 900),
    (1200, 800),
    (1024, 768),
    (768, 900),
    (390, 844),
    (360, 800),
]


@unittest.skipUnless(os.environ.get("SFB_BROWSER_TESTS") == "1", "Set SFB_BROWSER_TESTS=1 to run live-browser tests")
@override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True, ALLOWED_HOSTS=[CUSTOMER_HOST, ".localhost", "127.0.0.1"])
class UniversalTemplateFactoryBrowserTests(StaticLiveServerTestCase):
    def setUp(self):
        self.merchant_user = get_user_model().objects.create_user("browser-merchant", is_staff=False, is_superuser=False)
        self.store = Store.objects.create(
            name="Browser Store",
            slug="browser-store",
            admin_subdomain="browser-store",
            status=Store.Status.ACTIVE,
            platform_code=generate_unique_platform_code(),
        )
        ShopSettings.provision_for(self.store)
        StoreMembership.objects.create(
            store=self.store,
            user=self.merchant_user,
            role=StoreMembership.Role.OWNER,
            status=StoreMembership.MembershipStatus.ACTIVE,
            accepted_at=timezone.now(),
        )
        layout_service.get_or_create_draft(self.store, user=self.merchant_user)

    def test_customer_studio_hides_master_and_reference_c_responsive_viewports(self):
        from playwright.sync_api import sync_playwright

        merchant_client = Client(HTTP_HOST=CUSTOMER_HOST)
        merchant_client.force_login(self.merchant_user)
        priv_url = reverse("dashboard:storefront-builder-v4-private")
        upload = SimpleUploadedFile(
            "reference_c_private_store_design.zip",
            (REF_DIR / "reference_c_private_store_design.zip").read_bytes(),
            content_type="application/zip",
        )
        session_cookie = merchant_client.cookies[settings.SESSION_COOKIE_NAME].value
        port = self.live_server_url.rsplit(":", 1)[1]
        base = f"http://{CUSTOMER_HOST}:{port}"

        with sync_playwright() as p:
            browser = p.chromium.launch(
                args=[
                    "--no-sandbox",
                    "--disable-gpu",
                    "--no-proxy-server",
                    f"--host-resolver-rules=MAP {CUSTOMER_HOST} 127.0.0.1",
                ],
            )
            context = browser.new_context(viewport={"width": 1440, "height": 900})
            context.add_cookies([{
                "name": settings.SESSION_COOKIE_NAME,
                "value": session_cookie,
                "domain": CUSTOMER_HOST, "path": "/",
            }])
            page = context.new_page()
            page.goto(base + reverse("dashboard:storefront-builder-r4-v4"), wait_until="networkidle")
            page.locator("#btnTemplateOpsMenu").wait_for(state="visible", timeout=8000)
            page.locator("#btnTemplateOpsMenu").click()
            page.locator("#btnCustomerInstructionBuilder").wait_for(state="visible", timeout=8000)

            # Master controls must be strictly hidden for store administrator
            self.assertFalse(page.locator("#envBtnMaster").is_visible())
            self.assertTrue(page.locator("#btnCustomerInstructionBuilder").is_visible())
            self.assertTrue(page.locator("#btnCustomerImportHtml").is_visible())

            # Verify spacious 5-step Instruction Builder wizard (palette editor on Step 2 + preview & disabled copy/download on Step 5)
            page.locator("#btnCustomerInstructionBuilder").click()
            page.locator("#instructionBuilderModalBody").wait_for(state="visible", timeout=5000)
            page.locator("[data-ib-step-btn='2']").click()
            page.locator("#instructionPaletteEditor").wait_for(state="visible", timeout=5000)
            page.locator("[data-ib-step-btn='5']").click()
            page.locator("#instructionBuilderPreview").wait_for(state="visible", timeout=5000)
            self.assertTrue(page.locator("#btnCopyInstruction").is_disabled())
            self.assertTrue(page.locator("#btnDownloadInstruction").is_disabled())
            box = page.locator("#instructionBuilderPreview").bounding_box()
            self.assertIsNotNone(box)
            self.assertGreaterEqual(box["height"], 250)
            page.locator("#modalClose").click()

            # Import Reference C and verify responsive preview at all 6 viewports
            resp = merchant_client.post(
                priv_url,
                html_import_payload({"action": "import_html", "file": upload, "name": "Browser Ref C"}),
                HTTP_HOST=CUSTOMER_HOST,
            )
            self.assertEqual(resp.status_code, 200, resp.content)
            tpl_id = resp.json()["id"]
            preview_url = f"{base}{priv_url}?preview={tpl_id}"

            for width, height in VIEWPORTS:
                page.set_viewport_size({"width": width, "height": height})
                page.goto(preview_url, wait_until="networkidle")
                overflow = page.evaluate("document.documentElement.scrollWidth > document.documentElement.clientWidth + 2")
                self.assertFalse(overflow, f"Horizontal overflow detected at {width}x{height}")
                broken_imgs = page.evaluate(
                    "[...document.querySelectorAll('img')].filter(i => !i.complete || i.naturalWidth === 0).length"
                )
                self.assertEqual(broken_imgs, 0, f"Broken image detected at {width}x{height}")
            browser.close()
