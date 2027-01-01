from datetime import timedelta
import io
import tempfile
from types import SimpleNamespace
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from apps.content.models import StorefrontPopup
from apps.content.templatetags.storefront_popup import active_storefront_popup
from apps.dashboard.popup_views import PopupForm
from apps.stores.models import Store, StoreMembership

HOST = "popup-qa.rastisi.localhost"


def png(name="banner.png"):
    out = io.BytesIO()
    Image.new("RGB", (800, 450), "#992244").save(out, "PNG")
    return SimpleUploadedFile(name, out.getvalue(), content_type="image/png")


@override_settings(ALLOWED_HOSTS=[HOST, "testserver"])
class StorefrontPopupTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.settings_override = override_settings(MEDIA_ROOT=self.tmp.name)
        self.settings_override.enable()
        self.addCleanup(self.settings_override.disable)
        self.store = Store.objects.get(slug="akhlaghi")
        self.store.admin_subdomain = HOST.split(".")[0]
        self.store.save(update_fields=["admin_subdomain"])
        self.owner = get_user_model().objects.create_user(username="popup-owner", password="test-pass")
        StoreMembership.objects.create(store=self.store, user=self.owner, role=StoreMembership.Role.OWNER,
                                       status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now())
        self.admin = Client(HTTP_HOST=HOST)
        self.admin.force_login(self.owner)

    def form_data(self, **overrides):
        data = {"body":"یلدا مبارک\nکد تخفیف یلدایی YALDA1405", "is_active":"on",
                "scope":"home", "frequency":"visit", "delay_seconds":"1", "priority":"0",
                "size":"normal", "radius":"normal", "font":"normal"}
        data.update(overrides)
        return data

    def choose(self, route="catalog:home", store=None, **extra):
        request = SimpleNamespace(store=store or self.store, resolver_match=SimpleNamespace(view_name=route), method="GET")
        return active_storefront_popup({"request":request, **extra})

    def test_simple_panel_and_direct_publish(self):
        response = self.admin.get(reverse("dashboard:popup-add"))
        self.assertContains(response, 'id="popup-advanced"')
        self.assertNotContains(response, 'id="popup-advanced" open')
        self.assertContains(response, "پیش‌نمایش")
        response = self.admin.post(reverse("dashboard:popup-add"), self.form_data())
        self.assertEqual(response.status_code, 302, response.context and response.context.get("form").errors)
        campaign = StorefrontPopup.objects.get(store=self.store)
        self.assertEqual(self.choose().pk, campaign.pk)
        self.assertEqual(campaign.frequency, "visit")
        # A real public page uses the common shell; the dashboard must not.
        public = Client(HTTP_HOST="testserver")
        self.assertContains(public.get(reverse("catalog:home")), 'data-popup-key="')
        self.assertNotContains(self.admin.get(reverse("dashboard:popup-list")), 'data-popup-key="')
        self.assertIsNone(self.choose("cart:detail"))
        self.assertIsNone(self.choose("orders:checkout-step1"))
        self.assertIsNone(self.choose("catalog:product-list"))
        self.assertIsNone(self.choose(commercial_design_preview=True))
        self.assertIsNone(self.choose(is_draft_preview=True))
        self.assertEqual(self.admin.post(reverse("dashboard:popup-toggle", args=[campaign.pk])).status_code, 302)
        self.assertIsNone(self.choose())
        self.assertEqual(self.admin.post(reverse("dashboard:popup-delete", args=[campaign.pk])).status_code, 302)
        self.assertFalse(StorefrontPopup.objects.filter(pk=campaign.pk).exists())

    def test_image_only_and_mobile_fallback_and_clear(self):
        response = self.admin.post(reverse("dashboard:popup-add"), self.form_data(body="", image=png()))
        self.assertEqual(response.status_code, 302)
        obj = StorefrontPopup.objects.get(store=self.store)
        self.assertEqual(obj.desktop_image_url, obj.mobile_image_url)
        self.assertIn(self.store.public_id.hex, obj.image.name)
        response = self.admin.post(reverse("dashboard:popup-edit", args=[obj.pk]), self.form_data(
            body="", mobile_image=png("mobile.png"), remove_image="on"))
        self.assertEqual(response.status_code, 302)
        obj.refresh_from_db()
        self.assertFalse(obj.image)
        self.assertTrue(obj.mobile_image)
        self.assertEqual(obj.desktop_image_url, obj.mobile_image_url)
        response = self.admin.post(reverse("dashboard:popup-edit", args=[obj.pk]), self.form_data(body="", remove_mobile_image="on"))
        self.assertEqual(response.status_code, 200)
        obj.refresh_from_db()
        self.assertTrue(obj.mobile_image)

    def test_invalid_images_dates_colors_and_links(self):
        errors = [
            ({"body":""}, {}, "body"),
            ({}, {"image":SimpleUploadedFile("fake.png", b"<svg/>", content_type="image/png")}, "image"),
            ({"starts_at":"2026-12-31T12:00", "ends_at":"2026-12-30T12:00"}, {}, "ends_at"),
            ({"button_label":"برو", "button_url":"javascript:alert(1)"}, {}, "button_url"),
            ({"button_label":"برو", "button_url":"//example.com"}, {}, "button_url"),
            ({"scope":"selected"}, {}, "selected_pages"),
            ({"background":"#FFFFFF", "foreground":"#FFFFFF"}, {}, "foreground"),
            ({"delay_seconds":"61"}, {}, "delay_seconds"),
        ]
        for data, files, field in errors:
            with self.subTest(field=field):
                form = PopupForm(self.form_data(**data), files, instance=StorefrontPopup(store=self.store))
                self.assertFalse(form.is_valid(), form.errors)
                self.assertIn(field, form.errors)

    def test_schedule_scope_priority_and_tenant_isolation(self):
        now = timezone.now()
        a = StorefrontPopup.objects.create(store=self.store, body="اول", scope="all", priority=1)
        b = StorefrontPopup.objects.create(store=self.store, body="دوم", scope="selected",
                                           selected_pages=["products"], priority=2, starts_at=now-timedelta(hours=1))
        StorefrontPopup.objects.create(store=self.store, body="آینده", priority=99, starts_at=now+timedelta(days=1))
        StorefrontPopup.objects.create(store=self.store, body="تمام", priority=98, ends_at=now-timedelta(seconds=1))
        other = Store.objects.create(name="دیگر", slug="popup-other", admin_subdomain="popup-other")
        foreign = StorefrontPopup.objects.create(store=other, body="خارجی", priority=100, scope="all")
        self.assertEqual(self.choose().pk, a.pk)
        self.assertEqual(self.choose("catalog:product-detail").pk, b.pk)
        self.assertEqual(self.choose(store=other).pk, foreign.pk)
        self.assertEqual(self.admin.get(reverse("dashboard:popup-edit", args=[foreign.pk])).status_code, 404)
        self.assertEqual(self.admin.post(reverse("dashboard:popup-toggle", args=[foreign.pk])).status_code, 404)
        self.assertEqual(self.admin.post(reverse("dashboard:popup-delete", args=[foreign.pk])).status_code, 404)
        self.assertTrue(StorefrontPopup.objects.filter(pk=foreign.pk).exists())

    def test_text_safely_escaped_and_unsafe_legacy_link_not_rendered(self):
        from django.template.loader import render_to_string
        obj = StorefrontPopup.objects.create(store=self.store, body="<script>alert(1)</script>",
                                             button_label="لینک", button_url="javascript:alert(1)", coupon_code="YALDA1405")
        html = render_to_string("content/storefront_popup.html", {"popup":obj})
        self.assertIn("&lt;script&gt;", html)
        self.assertNotIn("javascript:", html)
        self.assertIn("YALDA1405", html)
        self.assertIn("aria-labelledby", html)


    def test_staff_without_content_permission_and_csrf_cannot_mutate(self):
        reader = get_user_model().objects.create_user(username="popup-analyst", password="test-pass")
        StoreMembership.objects.create(store=self.store, user=reader, role=StoreMembership.Role.ANALYST,
                                       status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now())
        client = Client(HTTP_HOST=HOST)
        client.force_login(reader)
        campaign = StorefrontPopup.objects.create(store=self.store, body="محتوا")
        for route in ("popup-toggle", "popup-delete"):
            response = client.post(reverse("dashboard:"+route, args=[campaign.pk]))
            self.assertIn(response.status_code, (302, 403))
        campaign.refresh_from_db()
        self.assertTrue(campaign.is_active)
        csrf = Client(HTTP_HOST=HOST, enforce_csrf_checks=True)
        csrf.force_login(self.owner)
        self.assertEqual(csrf.post(reverse("dashboard:popup-delete", args=[campaign.pk])).status_code, 403)
        self.assertTrue(StorefrontPopup.objects.filter(pk=campaign.pk).exists())
