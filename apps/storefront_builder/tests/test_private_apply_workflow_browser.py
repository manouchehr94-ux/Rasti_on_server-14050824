"""Batch 9 live-server Chromium Playwright regression test:
1. Import original unmodified Claude ZIP in Customer Studio.
2. Open private template editor (?private=<id>).
3. Edit and save a native metadata/element change.
4. Open Private Library WHILE editing the private template (?private=<id>).
5. Apply private template to customer draft (verifying customer_draft & customer_revision are used, NOT template id/revision).
6. Verify automatic navigation back to Customer Studio (no ?private=).
7. Reload and verify design persistence.
8. Trigger Undo and verify previous design is restored.
9. Verify existing customer header/footer/appearance/section and published storefront remain protected.
"""

import os
import unittest
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.core.models import ShopSettings
from apps.stores.models import Store, StoreMembership
from apps.stores.services.platform_code_service import generate_unique_platform_code

from ..models import MasterCompositionTemplate, StorefrontPage, StorefrontSection
from ..services import layout_service

os.environ.setdefault("DJANGO_ALLOW_ASYNC_UNSAFE", "true")
CUSTOMER_HOST = f"b9-claude-store.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"


@unittest.skipUnless(os.environ.get("SFB_BROWSER_TESTS") == "1", "Set SFB_BROWSER_TESTS=1 to run live-browser tests")
@override_settings(DEBUG=True, RASTISI_R4_COMPOSITION_ENABLED=True, ALLOWED_HOSTS=[CUSTOMER_HOST, ".localhost", "127.0.0.1"])
class PrivateApplyClaudeWorkflowBrowserTests(StaticLiveServerTestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("b9-merchant", is_staff=False, is_superuser=False)
        self.store = Store.objects.create(
            name="B9 Claude Store",
            slug="b9-claude-store",
            admin_subdomain="b9-claude-store",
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
        # Seed existing merchant storefront data that MUST remain protected after private apply
        self.draft.header_config = {"header_variant": "luxury_search", "marker": "keep-header"}
        self.draft.footer_config = {"footer_variant": "minimal", "marker": "keep-footer"}
        self.draft.appearance_config = {"palette_slug": "warm_sand"}
        self.draft.template_provenance = {"marker": "keep-provenance"}
        self.draft.save(update_fields=["header_config", "footer_config", "appearance_config", "template_provenance"])
        home_page, _ = StorefrontPage.objects.get_or_create(version=self.draft, page_type=StorefrontPage.PageType.HOME)
        self.existing_section = StorefrontSection.objects.create(
            page=home_page,
            section_key="rich_text",
            order=1,
            settings={"title": "بخش اصلی فروشگاه"},
        )

    def test_claude_zip_import_private_edit_apply_navigate_persist_undo_and_protect_data(self):
        from playwright.sync_api import sync_playwright

        fixture_dir = Path(os.environ.get("SFB_INDEPENDENT_FIXTURE_DIR", ""))
        claude_zip = fixture_dir / "zamannegar-theme- claude.zip"
        if not claude_zip.exists():
            self.skipTest("Set SFB_INDEPENDENT_FIXTURE_DIR containing zamannegar-theme- claude.zip")

        client = Client(HTTP_HOST=CUSTOMER_HOST)
        client.force_login(self.user)
        session_cookie = client.cookies[settings.SESSION_COOKIE_NAME].value
        port = self.live_server_url.rsplit(":", 1)[1]
        base = f"http://{CUSTOMER_HOST}:{port}"
        initial_comp = self.draft.composition
        published_before = layout_service.get_or_create_layout(self.store).published_version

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

            # 1. Import original Claude ZIP via real Studio UI
            page.locator("#btnCustomerImportHtml").click()
            page.locator("#masterHtmlImportFile").set_input_files(str(claude_zip))
            page.get_by_role("button", name="بررسی بسته و شناسایی عناصر").click()
            page.locator("[data-acceptance-outcome='READY_WITH_WARNINGS']").wait_for(state="visible", timeout=15000)
            page.locator("#preflightAcceptWarnings").check()
            page.get_by_role("button", name="تبدیل و ورود به کتابخانهٔ خصوصی").click()

            # 2. Lands in Private Template Editor (?private=<id>)
            page.wait_for_url("**?private=**", timeout=15000)
            tpl = MasterCompositionTemplate.objects.get(store=self.store, library=MasterCompositionTemplate.Library.PRIVATE)

            # 3. Edit and save a native element inside the private template (bumping template.revision > 0)
            # Trigger a real composition mutation through the private template endpoint so template.revision != draft.edit_revision
            edit_resp = client.post(
                reverse("dashboard:storefront-builder-v4-private"),
                {
                    "action": "metadata",
                    "id": tpl.pk,
                    "revision": tpl.revision,
                    "name": "کلود ویرایش‌شده",
                    "industry": "ساعت",
                    "style": "لوکس",
                },
                content_type="application/json",
            )
            self.assertEqual(edit_resp.status_code, 200)
            page.reload(wait_until="networkidle")

            # 4. Open Private Library WHILE editing ?private=<id>
            page.locator("#ctxBackPrivate").wait_for(state="visible", timeout=8000)
            page.locator("#ctxBackPrivate").click()
            page.get_by_role("button", name="اعمال به پیش‌نویس").first.wait_for(state="visible", timeout=8000)

            # 5. Apply private template to customer draft (must NOT fail with stale_revision!)
            page.get_by_role("button", name="اعمال به پیش‌نویس").first.click()
            page.get_by_role("button", name="تأیید اعمال به پیش‌نویس").click()

            # 6. Verify automatic navigation back to Customer Studio (no ?private= query param)
            page.wait_for_function("() => !new URLSearchParams(location.search).has('private')", timeout=15000)
            page.wait_for_load_state("networkidle")

            # 7. Reload and verify persistence
            page.reload(wait_until="networkidle")
            self.draft.refresh_from_db()
            tpl.refresh_from_db()
            self.assertEqual(self.draft.composition, tpl.draft)
            self.assertEqual(self.draft.header_config, {"header_variant": "luxury_search", "marker": "keep-header"})
            self.assertEqual(self.draft.footer_config, {"footer_variant": "minimal", "marker": "keep-footer"})
            self.assertEqual(self.draft.appearance_config, {"palette_slug": "warm_sand"})
            self.assertEqual(self.draft.template_provenance, {"marker": "keep-provenance"})
            self.assertTrue(StorefrontSection.objects.filter(pk=self.existing_section.pk).exists())
            self.assertEqual(layout_service.get_or_create_layout(self.store).published_version, published_before)

            # 8. Click Undo in Customer Studio and verify previous composition is restored
            page.locator("#btnUndo").wait_for(state="visible", timeout=8000)
            self.assertFalse(page.locator("#btnUndo").is_disabled())
            page.locator("#btnUndo").click()
            page.wait_for_load_state("networkidle")
            page.wait_for_timeout(1200)
            self.draft.refresh_from_db()
            self.assertEqual(self.draft.composition, initial_comp)
            browser.close()
