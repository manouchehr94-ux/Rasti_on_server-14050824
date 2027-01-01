"""Merchant product editor: shipping choice is visible at publication and opt-out persists."""
import re
from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.catalog.models import Category, Product, Vendor
from apps.stores.models import Store, StoreMembership

HOST = f"product-shipping-field.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"


@override_settings(ALLOWED_HOSTS=[HOST, "testserver"])
class ProductShippingFieldTests(TestCase):
    def setUp(self):
        self.store = Store.objects.create(
            name="Shipping field test", slug="product-shipping-field",
            status=Store.Status.ACTIVE, admin_subdomain=HOST.split(".")[0],
        )
        self.vendor = Vendor.objects.create(store=self.store, name="Vendor", slug="shipping-vendor")
        group = Category.objects.create(store=self.store, name="Group", slug="shipping-group")
        self.category = Category.objects.create(
            store=self.store, name="Category", slug="shipping-category", parent=group,
        )
        self.owner = get_user_model().objects.create_user(username="shipping-field-owner", is_staff=True)
        StoreMembership.objects.create(
            store=self.store, user=self.owner, role=StoreMembership.Role.OWNER,
            status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now(),
        )
        self.client = Client(HTTP_HOST=HOST)
        self.client.force_login(self.owner)

    def _assert_shipping_control(self, response, *, checked):
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        controls = list(re.finditer(r'<input\b[^>]*\bname="requires_shipping"[^>]*>', html))
        self.assertEqual(len(controls), 1)
        control = controls[0]
        self.assertIn('type="checkbox"', control.group())
        self.assertEqual(bool(re.search(r'\bchecked\b', control.group())), checked)
        seo_start = html.index('x-ref="tabSeo"')
        self.assertGreater(control.start(), seo_start)
        self.assertLess(control.start(), html.index("<details", seo_start))
        self.assertContains(response, "کالای قابل ارسال")

    def _payload(self, *, shippable, name="Shipping test product"):
        data = {
            "name": name, "sku": "SHIP-FIELD-01", "category": self.category.pk,
            "price": "100000", "stock": "1", "discount_percent": "0",
            "status": "active", "current_tab": "seo",
        }
        if shippable:
            data["requires_shipping"] = "on"
        return data

    def test_new_draft_is_shippable_and_default_control_is_checked(self):
        response = self.client.get(reverse("dashboard:product-add"), follow=True)
        draft = Product.objects.get(store=self.store, is_draft_placeholder=True)
        self.assertTrue(draft.requires_shipping)
        self._assert_shipping_control(response, checked=True)
        url = reverse("dashboard:product-edit", args=[draft.pk])
        self.client.post(url, self._payload(shippable=True))
        draft.refresh_from_db()
        self.assertFalse(draft.is_draft_placeholder)
        self.assertTrue(draft.requires_shipping)
        self._assert_shipping_control(self.client.get(url), checked=True)

    def test_existing_choice_is_preserved_and_can_be_changed_both_ways(self):
        product = Product.objects.create(
            store=self.store, vendor=self.vendor, category=self.category,
            name="Service", slug="shipping-test-service", sku="SHIP-FIELD-01",
            price=Decimal("100000"), requires_shipping=False,
        )
        url = reverse("dashboard:product-edit", args=[product.pk])
        self._assert_shipping_control(self.client.get(url), checked=False)
        for shippable in (True, False):
            with self.subTest(shippable=shippable):
                self.client.post(url, self._payload(shippable=shippable))
                product.refresh_from_db()
                self.assertEqual(product.requires_shipping, shippable)
                self._assert_shipping_control(self.client.get(url), checked=shippable)

    def test_invalid_form_preserves_explicit_unchecked_choice_without_saving(self):
        self.client.get(reverse("dashboard:product-add"))
        draft = Product.objects.get(store=self.store, is_draft_placeholder=True)
        url = reverse("dashboard:product-edit", args=[draft.pk])
        response = self.client.post(url, self._payload(shippable=False, name=""))
        self._assert_shipping_control(response, checked=False)
        draft.refresh_from_db()
        self.assertTrue(draft.requires_shipping)
        self.assertTrue(draft.is_draft_placeholder)
