"""Opt-in Chromium regression for the product editor and quick image modal."""
import os
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from threading import Event
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from apps.catalog.models import Category, Product, Vendor
from apps.catalog.services.product_image_service import ProductImageError, add_product_image
from apps.dashboard.views import _image_list_response
from apps.stores.models import Store, StoreMembership

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    sync_playwright = None


HOST = f"product-media-browser.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"


def png(name, size, noisy=False):
    image = Image.effect_noise(size, 80).convert("RGBA") if noisy else Image.new("RGBA", size, (0, 100, 100, 100))
    content = BytesIO()
    image.save(content, "PNG")
    return {"name": name, "mimeType": "image/png", "buffer": content.getvalue()}


@unittest.skipUnless(os.getenv("RASTISI_PRODUCT_MEDIA_BROWSER") == "1" and sync_playwright, "opt-in Chromium test")
@override_settings(ALLOWED_HOSTS=[HOST, "localhost", "127.0.0.1"], STATIC_URL="/static/")
class ProductImageBrowserTests(StaticLiveServerTestCase):
    def setUp(self):
        media = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(override_settings(MEDIA_ROOT=media))
        store = Store.objects.create(slug="product-media-browser", name="فروشگاه آزمایشی",
                                     admin_subdomain=HOST.split(".")[0], status=Store.Status.ACTIVE)
        user = get_user_model().objects.create_user(username="product-media-browser", is_staff=True)
        StoreMembership.objects.create(store=store, user=user, role=StoreMembership.Role.OWNER,
                                       status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now())
        vendor = Vendor.objects.create(store=store, name="فروشنده آزمایشی", slug="media-qa-vendor")
        category = Category.objects.create(store=store, name="دسته آزمایشی", slug="media-qa-category")
        self.product = Product.objects.create(store=store, vendor=vendor, category=category, price=1000,
                                              name="محصول آزمایشی", slug="media-qa", sku="MEDIA-QA")
        client = Client(HTTP_HOST=HOST)
        client.force_login(user)
        self.base = f"http://{HOST}:{self.server_thread.port}"
        self.upload_url = self.base + reverse("dashboard:product-image-upload", args=[self.product.pk])
        playwright = self.enterContext(sync_playwright())
        browser = playwright.chromium.launch(executable_path=os.getenv("RASTISI_CHROMIUM"),
                                             args=["--no-proxy-server", f"--host-resolver-rules=MAP {HOST} 127.0.0.1"])
        self.addCleanup(browser.close)
        self.context = browser.new_context(viewport={"width": 1280, "height": 1000})
        self.context.add_cookies([{"name": "sessionid", "value": client.cookies["sessionid"].value,
                                   "domain": HOST, "path": "/"}])
        self.page = self.context.new_page()
        self.page.set_default_timeout(12000)
        self.guide = self.page.locator('[data-image-guide="product_image"]')
        self.input = self.page.locator('input[type="file"][name="images"]')
        self.status = self.guide.locator(".imgguide-transfer")
        self.save = self.guide.locator(".imgguide-actions .btn-primary")
        self.cards = self.page.locator("#productImagesList .img-manage-item")

    def open_editor(self):
        response = self.page.goto(self.base + reverse("dashboard:product-edit", args=[self.product.pk]))
        self.assertEqual(response.status, 200)
        self.page.get_by_role("button", name="تصاویر و فیلم").click()

    def open_modal(self):
        self.page.goto(self.base + reverse("dashboard:product-list"))
        row = self.page.locator("tr").filter(has_text="MEDIA-QA")
        row.locator("summary").click()
        row.get_by_role("button", name="تصاویر").click()
        expect(self.input).to_have_count(1)

    def phase(self, phase):
        expect(self.status).to_have_attribute("data-phase", phase, timeout=12000)

    def screenshot(self, name):
        if output := os.getenv("RASTISI_PRODUCT_MEDIA_EVIDENCE"):
            path = Path(output)
            path.mkdir(parents=True, exist_ok=True)
            section = self.guide if name == "editor-warning" else self.status
            section.screenshot(path=path / f"{name}.png")

    def assert_gallery(self, count):
        expect(self.cards).to_have_count(count)
        expect(self.page.locator("#productImagesList")).to_have_count(1)
        expect(self.page.locator("[data-gallery-reorder-hint]")).to_have_count(1)
        ids = self.cards.evaluate_all("cards => cards.map(card => card.dataset.id)")
        self.assertEqual(len(set(ids)), count)

    def test_editor_warns_tracks_transfer_and_waits_for_confirmed_save(self):
        self.open_editor()
        self.input.set_input_files(png("large.png", (2362, 2362)))
        expect(self.guide.locator(".imgguide-detail")).to_contain_text("۲۳۶۲×۲۳۶۲")
        expect(self.guide.locator(".imgguide-warn").first).to_contain_text("۲۰۰۰")
        expect(self.guide.locator(".imgguide-ok")).to_have_count(0)
        expect(self.save).to_be_enabled()
        self.screenshot("editor-warning")

        reply = Event()

        def slow_response(*args, **kwargs):
            reply.wait(20)
            return _image_list_response(*args, **kwargs)

        cdp = self.context.new_cdp_session(self.page)
        cdp.send("Network.emulateNetworkConditions", {
            "offline": False, "latency": 0, "downloadThroughput": -1, "uploadThroughput": 160_000,
        })
        self.input.set_input_files(png("transfer.png", (560, 560), noisy=True))
        expect(self.save).to_be_enabled()
        with patch("apps.dashboard.views._image_list_response", side_effect=slow_response):
            self.save.click()
            expect(self.status.locator("progress[value]")).to_be_visible(timeout=5000)
            expect(self.save).to_be_disabled()
            expect(self.page.get_by_role("button", name="ذخیره کالا")).to_be_disabled()
            self.screenshot("editor-transfer")
            self.phase("waiting")
            expect(self.cards).to_have_count(0)
            expect(self.status.locator("progress")).to_be_hidden()
            self.screenshot("editor-waiting")
            reply.set()
            self.phase("success")
        self.screenshot("editor-saved")
        self.assert_gallery(1)
        expect(self.page.get_by_role("button", name="ذخیره کالا")).to_be_enabled()

    def test_modal_partial_replay_unrelated_requests_and_gallery_swaps(self):
        self.open_modal()
        self.input.set_input_files([
            png("one.png", (400, 400)),
            png("two.png", (400, 400)),
            {"name": "invalid.png", "mimeType": "image/png", "buffer": b"not an image"},
            {"name": "too-large.png", "mimeType": "image/png", "buffer": png("tiny.png", (4, 4))["buffer"] + b"0" * (5 * 1024 * 1024)},
        ])
        expect(self.guide.locator(".imgguide-actions")).to_contain_text("نامعتبر")
        expect(self.save).to_be_enabled()
        self.page.evaluate("htmx.trigger(document.body, 'htmx:afterRequest', {xhr: new XMLHttpRequest()})")
        expect(self.save).to_be_enabled()
        self.input.evaluate(
            """input => input.form.addEventListener('htmx:beforeRequest', event => event.preventDefault(), {once: true})"""
        )
        self.save.click()
        expect(self.status).to_contain_text("آغاز نشد")
        expect(self.save).to_be_enabled()

        def reject_second(product, image, **kwargs):
            if image.name == "two.png":
                raise ProductImageError("خطای آزمایشی")
            return add_product_image(product, image, **kwargs)

        with patch("apps.dashboard.views.add_product_image", side_effect=reject_second):
            self.save.click()
            expect(self.status).to_contain_text("۱ تصویر ذخیره شد؛ ۱ تصویر ذخیره نشد")
        self.screenshot("modal-partial")
        self.assert_gallery(1)
        # Simulate the connection breaking after the database commit.
        def lose_response(route):
            self.assertEqual(route.fetch().status, 200)
            route.abort()

        self.page.route(self.upload_url, lose_response, times=1)
        self.save.click()
        expect(self.status).to_contain_text("تأیید نشد")
        self.screenshot("modal-disconnect")
        expect(self.save).to_be_enabled()
        expect(self.page.locator("[data-image-modal-close]").first).to_be_enabled()
        self.save.click()
        self.phase("success")
        self.assert_gallery(2)

        # HTTP errors and unexpected 2xx responses must keep selection and controls.
        self.input.set_input_files(png("three.png", (400, 400)))
        for status in (503, 200):
            self.page.route(self.upload_url, lambda route: route.fulfill(status=status, body="unexpected"), times=1)
            self.save.click()
            expect(self.status).to_contain_text("تأیید نشد")
            expect(self.save).to_be_enabled()
            self.assert_gallery(2)
        self.save.click()
        self.phase("success")
        self.assert_gallery(3)

        for post in ("cover", "move", "alt", "caption"):
            elements = self.cards.locator(f'[hx-post*="/{post}/"]:enabled')
            trigger = elements.last
            with self.page.expect_response(lambda response: f"/{post}/" in response.url):
                if post in ("alt", "caption"):
                    trigger.fill("آزمون")
                    trigger.press("Tab")
                else:
                    trigger.click()
            self.assert_gallery(3)
        cover = self.page.locator(".img-manage-item.is-cover")
        expect(cover).to_have_count(1)
        cover_id = cover.get_attribute("data-id")
        ids = self.cards.evaluate_all("cards => cards.map(card => card.dataset.id).reverse()")
        reorder = reverse("dashboard:product-image-reorder", args=[self.product.pk])
        self.page.evaluate(
            """([url, ids]) => htmx.ajax('POST', url, {
                values: {image_ids: ids}, target: '#productImagesList', swap: 'outerHTML'
            })""",
            [reorder, ids],
        )
        self.assert_gallery(3)
        self.assertEqual(self.cards.evaluate_all("cards => cards.map(card => card.dataset.id)"), ids)
        expect(cover).to_have_attribute("data-id", cover_id)
