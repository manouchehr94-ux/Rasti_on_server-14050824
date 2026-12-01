"""تست‌هایِ موتورِ پیش‌نمایشِ سبد — count_link و mini_cart modes."""

from decimal import Decimal
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.test import RequestFactory, TestCase

from apps.cart.models import Cart, CartItem
from apps.catalog.models import Category, Product, Vendor
from apps.customers.models import Customer
from apps.stores.models import Store

from apps.cart.services.cart_preview import (
    CART_PREVIEW_MODE_COUNT_LINK,
    CART_PREVIEW_MODE_MINI_CART,
    CART_PREVIEW_MODES,
    get_cart_preview_data,
)


class CartPreviewModeTests(TestCase):
    """حالت‌های پیش‌نمایش سبد."""

    def test_modes_enum(self):
        self.assertEqual(CART_PREVIEW_MODE_COUNT_LINK, "count_link")
        self.assertEqual(CART_PREVIEW_MODE_MINI_CART, "mini_cart")
        self.assertEqual(len(CART_PREVIEW_MODES), 2)

    def test_empty_cart_count_link(self):
        """بدون سبد: mode=count_link."""
        request = self._anonymous_request()
        data = get_cart_preview_data(request, mode=CART_PREVIEW_MODE_COUNT_LINK)
        self.assertTrue(data["cart_is_empty"])
        self.assertEqual(data["cart_count"], 0)
        self.assertEqual(data["cart_items_preview"], [])
        self.assertEqual(data["cart_preview_mode"], "count_link")

    def test_empty_cart_mini_cart(self):
        """بدون سبد: mode=mini_cart."""
        request = self._anonymous_request()
        data = get_cart_preview_data(request, mode=CART_PREVIEW_MODE_MINI_CART)
        self.assertTrue(data["cart_is_empty"])
        self.assertEqual(data["cart_count"], 0)
        self.assertEqual(data["cart_items_preview"], [])
        self.assertEqual(data["cart_preview_mode"], "mini_cart")

    def _anonymous_request(self):
        factory = RequestFactory()
        request = factory.get("/")
        request.user = type("AnonymousUser", (), {"is_authenticated": False})()
        request.session = SimpleNamespace(session_key=None)
        return request


class CartPreviewURLTests(TestCase):
    """URL endpoint پیش‌نمایش سبد."""

    def test_preview_url_exists(self):
        """مسیر /cart/preview/ باید وجود داشته باشد."""
        from django.urls import reverse, NoReverseMatch

        try:
            url = reverse("cart:preview")
            self.assertEqual(url, "/cart/preview/")
        except NoReverseMatch:
            self.fail("cart:preview URL is not registered")


class CartPreviewTenantTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.store = Store.objects.get(slug="akhlaghi")
        cls.other_store = Store.objects.create(name="Other shop", slug="drawer-other")
        cls.user = get_user_model().objects.create_user(username="cart-drawer-customer")
        cls.customer = Customer.objects.create(user=cls.user, phone="09121110088")
        cls.cart = Cart.objects.create(customer=cls.customer)
        cls.guest_cart = Cart.objects.create(session_key="drawer-guest")
        for store, slug, quantity, unit_price in (
            (cls.store, "drawer-local", 2, 125),
            (cls.other_store, "drawer-hidden", 9, 300),
        ):
            vendor = Vendor.objects.create(store=store, name=slug, slug=slug)
            category = Category.objects.create(store=store, name=slug, slug=slug)
            product = Product.objects.create(
                store=store, vendor=vendor, category=category, name=slug,
                slug=slug, sku=slug, price=unit_price, stock=10,
            )
            for cart in (cls.cart, cls.guest_cart):
                CartItem.objects.create(cart=cart, product=product, quantity=quantity, unit_price=unit_price)

    def test_count_subtotal_and_items_are_scoped_for_customer_and_guest(self):
        from django.contrib.auth.models import AnonymousUser

        for user in (self.user, AnonymousUser()):
            with self.subTest(authenticated=user.is_authenticated):
                request = RequestFactory().get("/")
                request.user = user
                request.session = SimpleNamespace(session_key="drawer-guest")
                request.store = self.store
                count = get_cart_preview_data(request)
                summary = get_cart_preview_data(request, mode=CART_PREVIEW_MODE_MINI_CART)
                self.assertEqual(count["cart_count"], 2)
                self.assertEqual(summary["cart_count"], 2)
                self.assertEqual(summary["cart_total"], Decimal("250"))
                self.assertEqual([item["product_name"] for item in summary["cart_items_preview"]], ["drawer-local"])

    def test_editable_drawer_updates_count_and_subtotal_and_preserves_foreign_items(self):
        from django.test import Client, override_settings
        from django.urls import reverse
        from django.utils import timezone
        from apps.stores.models import StoreDomain

        host = "drawer.example.com"
        StoreDomain.objects.create(
            store=self.store, hostname=host, is_primary=True, verified_at=timezone.now(),
            verification_status=StoreDomain.VerificationStatus.VERIFIED,
        )
        client = Client(HTTP_HOST=host, enforce_csrf_checks=True)
        client.force_login(self.user)
        own = self.cart.items.get(product__store=self.store)
        foreign = self.cart.items.get(product__store=self.other_store)
        opening = reverse("cart:preview")
        update = reverse("cart:item-update", args=[own.pk])
        remove = reverse("cart:item-remove", args=[own.pk])
        with override_settings(ALLOWED_HOSTS=[host]):
            initial = client.get(opening, {"presentation": "drawer"})
            self.assertContains(initial, "data-cart-drawer-edit")
            self.assertNotContains(initial, foreign.product.name)
            self.assertEqual(client.post(update, {"presentation": "drawer", "quantity": 3}).status_code, 403)
            payload = {"presentation": "drawer", "csrfmiddlewaretoken": client.cookies["csrftoken"].value}
            denied = client.post(reverse("cart:item-remove", args=[foreign.pk]), payload)
            self.assertEqual(denied.status_code, 404)
            updated = client.post(update, {**payload, "quantity": 3})
            self.assertContains(updated, 'data-cart-preview-count="۳"')
            self.assertContains(updated, "۳۷۵")
            self.assertIn("no-store", updated["Cache-Control"])
            removed = client.post(remove, payload)
            self.assertContains(removed, 'data-cart-preview-count="۰"')
            self.assertNotContains(removed, "data-cart-drawer-edit")

            # Stock can disappear after the drawer was opened.
            from json import loads

            stale = CartItem.objects.create(cart=self.cart, product=own.product, quantity=1, unit_price=125)
            Product.objects.filter(pk=own.product_id).update(stock=0)
            unavailable = client.post(reverse("cart:item-update", args=[stale.pk]), {**payload, "quantity": 2})
            self.assertContains(unavailable, 'data-cart-preview-count="۰"')
            self.assertEqual(loads(unavailable["HX-Trigger"])["toast"], {
                "message": "این کالا دیگر موجود نیست و از سبد حذف شد",
                "type": "err",
            })
        self.assertTrue(self.cart.items.filter(pk=foreign.pk, quantity=9).exists())
