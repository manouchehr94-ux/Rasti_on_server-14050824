"""Explicit Chromium acceptance check: run with a local browser path.

RASTISI_CHROMIUM=/path/to/chromium python manage.py test tools.access_qa.browser_smoke
No production data or network is used.
"""
import os
import secrets
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import reverse
from apps.dashboard.tests.test_permission_enforcement import _akhlaghi, _user_with_role
from apps.stores.models import StoreMembership, FirstPasswordChange
from apps.portal.models import PlatformTeamAccess


@override_settings(ALLOWED_HOSTS=["testserver", "localhost", "127.0.0.1", ".rastisi.localhost"],
                   SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False)
class AccessBrowserSmoke(StaticLiveServerTestCase):
    host = "127.0.0.1"

    def setUp(self):
        # Playwright sync runs an event loop in the current greenlet. This
        # test-only override is safe: all ORM calls are sequential after the
        # browser response; the live server uses a separate DB connection.
        from unittest.mock import patch
        patcher = patch.dict(os.environ, {"DJANGO_ALLOW_ASYNC_UNSAFE": "true"})
        patcher.start()
        self.addCleanup(patcher.stop)
        from playwright.sync_api import sync_playwright
        self.playwright = sync_playwright().start()
        self.addCleanup(self.playwright.stop)
        self.browser = self.playwright.chromium.launch(
            executable_path=os.environ["RASTISI_CHROMIUM"],
            args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu", "--single-process",
                  "--host-resolver-rules=MAP *.rastisi.localhost 127.0.0.1,MAP testserver 127.0.0.1"])
        self.addCleanup(self.browser.close)

    def url(self, host, path):
        return f"http://{host}:{self.server_thread.port}{path}"

    def owner_page(self, host, user):
        self.client.force_login(user)
        context = self.browser.new_context(viewport={"width": 1280, "height": 900})
        context.add_cookies([{"name": settings.SESSION_COOKIE_NAME,
                              "value": self.client.cookies[settings.SESSION_COOKIE_NAME].value,
                              "url": self.url(host, "/")}])
        self.addCleanup(context.close)
        return context.new_page()

    def test_platform_create_first_password_and_denied_route(self):
        owner = get_user_model().objects.create_superuser(username="browser-owner", password=secrets.token_urlsafe(24))
        host = "platformadmins.rastisi.localhost"
        page = self.owner_page(host, owner)
        self.assertEqual(page.goto(self.url(host, "/team/")).status, 200)
        page.locator('[name="username"]').fill("browser-delegate")
        page.locator('[name="permissions"][value="stores.view"]').check()
        page.locator('button[type="submit"], form button').filter(has_text="ایجاد کاربر و رمز موقت").click()
        page.wait_for_selector("code")
        temporary = page.locator("code").first.inner_text()
        user = get_user_model().objects.get(username="browser-delegate")
        self.assertTrue(FirstPasswordChange.objects.filter(user=user).exists())
        self.assertEqual(PlatformTeamAccess.objects.get(user=user).permissions, ["stores.view"])
        page.context.clear_cookies()
        self.assertEqual(page.goto(self.url(host, "/login/")).status, 200)
        page.locator('[name="identifier"]').fill(user.username)
        page.locator('[name="password"]').fill(temporary)
        page.locator('button[type="submit"]').first.click()
        page.wait_for_url("**/password-setup/")
        new_password = "Qa9!" + secrets.token_urlsafe(24)
        page.locator('[name="new_password1"]').fill(new_password)
        page.locator('[name="new_password2"]').fill(new_password)
        page.locator('button[type="submit"], form button').last.click()
        page.wait_for_url("**/team/workspace/")
        self.assertFalse(FirstPasswordChange.objects.filter(user=user).exists())
        self.assertEqual(page.goto(self.url(host, "/stores/")).status, 200)
        self.assertEqual(page.goto(self.url(host, "/plans/")).status, 403)

    def test_merchant_permission_picker_desktop_and_mobile(self):
        store = _akhlaghi()
        owner = _user_with_role(store, "browser-merchant-owner", StoreMembership.Role.OWNER)
        staff = _user_with_role(store, "browser-merchant-staff", StoreMembership.Role.ADMINISTRATOR)
        membership = StoreMembership.objects.get(store=store, user=staff)
        host = f"{store.admin_subdomain}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"
        page = self.owner_page(host, owner)
        path = reverse("dashboard:staff-permissions", args=[membership.pk])
        self.assertEqual(page.goto(self.url(host, path)).status, 200)
        page.locator("#ap-none").click()
        page.locator('[name="permissions"][value="product.view"]').check()
        page.locator('[name="permissions"][value="product.edit"]').check()
        page.locator("#ap-advanced summary").first.click()
        page.locator("#ap-operation-search").fill("product-edit")
        item = page.locator('[name="operations"][value="route.product-edit.w"]')
        self.assertTrue(item.is_checked())
        item.uncheck()
        page.set_viewport_size({"width": 390, "height": 844})
        self.assertFalse(item.is_checked())
        page.locator('button[type="submit"], form button').filter(has_text="ذخیره").last.click()
        page.wait_for_url("**/staff/")
        membership.refresh_from_db()
        self.assertIn("product.edit", membership.permission_snapshot)
        self.assertNotIn("route.product-edit.w", membership.operation_snapshot)
        self.assertIn("route.product-edit.r", membership.operation_snapshot)
