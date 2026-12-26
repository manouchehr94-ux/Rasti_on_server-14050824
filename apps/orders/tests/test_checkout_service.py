from decimal import Decimal

from django.contrib.auth.models import AnonymousUser
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory, TestCase

from apps.cart.models import Cart, CartItem, Coupon
from apps.catalog.models import Category, Product, Vendor
from apps.orders.models import PaymentGateway, ShippingMethod
from apps.orders.services import checkout_service
from apps.stores.models import Store


class CheckoutServiceTestCase(TestCase):
    def setUp(self):
        self.store = store = Store.objects.get(slug="akhlaghi")
        vendor = Vendor.objects.create(store=store, name="فروشگاه", slug="shop-chk")
        category = Category.objects.create(store=store, name="دیجیتال", slug="digital-chk")
        self.product = Product.objects.create(
            store=store, vendor=vendor, category=category, name="کالای نمونه", slug="sample-chk",
            sku="SKU-CHK1", price=Decimal("400000"), discount_percent=10, stock=10,
        )
        self.cheap_shipping = ShippingMethod.objects.create(store=store, name="پست پیشتاز", slug="post-chk", cost=45_000)
        self.expensive_shipping = ShippingMethod.objects.create(store=store, name="پیک موتوری", slug="peyk-chk", cost=80_000)
        self.gateway = PaymentGateway.objects.create(store=store, name="زرین‌پال", slug="zarin-chk")
        self.coupon = Coupon.objects.create(store=store, code="TESTCOUP", type=Coupon.Type.PERCENT, value=Decimal("10"))

        self.factory = RequestFactory()

    def _request(self):
        request = self.factory.get("/")
        SessionMiddleware(lambda r: None).process_request(request)
        request.session.save()
        request.user = AnonymousUser()
        return request

    def _cart_with_item(self, quantity=1):
        cart = Cart.objects.create(session_key="chk-session")
        CartItem.objects.create(cart=cart, product=self.product, quantity=quantity, unit_price=self.product.final_price)
        return cart


class ShippingSelectionTests(CheckoutServiceTestCase):
    def test_default_shipping_is_cheapest_active_method(self):
        request = self._request()
        selected = checkout_service.get_selected_shipping_method(request)
        self.assertEqual(selected, self.cheap_shipping)

    def test_set_shipping_method_persists_selection(self):
        request = self._request()
        checkout_service.set_shipping_method(request, self.expensive_shipping.pk)
        selected = checkout_service.get_selected_shipping_method(request)
        self.assertEqual(selected, self.expensive_shipping)

    def test_set_shipping_method_ignores_inactive_or_unknown_id(self):
        request = self._request()
        checkout_service.set_shipping_method(request, 999999)
        selected = checkout_service.get_selected_shipping_method(request)
        self.assertEqual(selected, self.cheap_shipping)


class CouponServiceTests(CheckoutServiceTestCase):
    def test_apply_valid_coupon_succeeds_and_persists(self):
        request = self._request()
        cart = self._cart_with_item(quantity=2)
        ok, message = checkout_service.apply_coupon(request, cart, "testcoup")
        self.assertTrue(ok)
        self.assertIn("TESTCOUP", message)
        self.assertEqual(checkout_service.get_applied_coupon(request, cart), self.coupon)

    def test_apply_unknown_coupon_fails(self):
        request = self._request()
        cart = self._cart_with_item()
        ok, message = checkout_service.apply_coupon(request, cart, "NOPE")
        self.assertFalse(ok)
        self.assertIsNone(checkout_service.get_applied_coupon(request, cart))

    def test_apply_blank_coupon_fails_with_hint_message(self):
        request = self._request()
        cart = self._cart_with_item()
        ok, message = checkout_service.apply_coupon(request, cart, "   ")
        self.assertFalse(ok)
        self.assertIn("وارد کنید", message)

    def test_remove_coupon_clears_session(self):
        request = self._request()
        cart = self._cart_with_item()
        checkout_service.apply_coupon(request, cart, "TESTCOUP")
        checkout_service.remove_coupon(request)
        self.assertIsNone(checkout_service.get_applied_coupon(request, cart))

    def test_coupon_no_longer_applicable_is_dropped_automatically(self):
        request = self._request()
        cart = self._cart_with_item(quantity=1)
        checkout_service.apply_coupon(request, cart, "TESTCOUP")
        self.coupon.min_order = Decimal("999999999")
        self.coupon.save(update_fields=["min_order"])
        self.assertIsNone(checkout_service.get_applied_coupon(request, cart))


class CouponTenantIsolationTests(CheckoutServiceTestCase):
    """نگاه کنید به ADR-32 — کدهای تخفیف Store-owned هستند؛ درخواستی که به
    Store دیگری resolve می‌شود هرگز نباید کدِ تخفیفِ این Store را ببیند،
    حتی اگر کدِ یک فروشگاهِ دیگر عیناً همین رشته باشد."""

    def setUp(self):
        super().setUp()
        from apps.core.models import ShopSettings

        self.other_store = Store.objects.create(name="فروشگاه دیگر", slug="chk-other", status=Store.Status.ACTIVE)
        ShopSettings.provision_for(self.other_store)
        self.other_vendor = Vendor.objects.create(store=self.other_store, name="فروشنده دیگر", slug="chk-other-v")
        self.other_cat = Category.objects.create(store=self.other_store, name="دسته دیگر", slug="chk-other-c")
        self.other_product = Product.objects.create(
            store=self.other_store, vendor=self.other_vendor, category=self.other_cat,
            name="کالای دیگر", slug="chk-other-p", sku="CHK-OTHER-P",
            price=Decimal("500000"), stock=5, status=Product.Status.ACTIVE,
        )
        Coupon.objects.create(store=self.other_store, code="TESTCOUP", type=Coupon.Type.FIXED, value=Decimal("999999"))

    def test_apply_coupon_only_matches_current_store(self):
        request = self._request()
        request.store = self.other_store
        cart = self._cart_with_item(quantity=1)
        CartItem.objects.create(cart=cart, product=self.other_product, quantity=1, unit_price=self.other_product.price)
        ok, message = checkout_service.apply_coupon(request, cart, "testcoup")
        self.assertTrue(ok)
        applied = checkout_service.get_applied_coupon(request, cart)
        self.assertEqual(applied.store_id, self.other_store.pk)
        self.assertNotEqual(applied.pk, self.coupon.pk)

    def test_get_applied_coupon_does_not_leak_across_stores(self):
        request = self._request()
        request.store = self.store
        cart = self._cart_with_item(quantity=1)
        checkout_service.apply_coupon(request, cart, "testcoup")

        # a second request resolved to the OTHER store must never see this Store's coupon
        CartItem.objects.create(cart=cart, product=self.other_product, quantity=1, unit_price=self.other_product.price)
        other_request = self._request()
        other_request.session = request.session
        other_request.store = self.other_store
        applied = checkout_service.get_applied_coupon(other_request, cart)
        self.assertEqual(applied.store_id, self.other_store.pk)


class BuildContextTests(CheckoutServiceTestCase):
    def test_empty_cart_marks_is_empty(self):
        request = self._request()
        cart = Cart.objects.create(session_key="chk-empty")
        context = checkout_service.build_context(request, cart)
        self.assertTrue(context["is_empty"])
        self.assertEqual(context["totals"]["grand_total"], 0)

    def test_context_totals_use_pricing_service(self):
        request = self._request()
        cart = self._cart_with_item(quantity=2)
        context = checkout_service.build_context(request, cart)
        self.assertFalse(context["is_empty"])
        self.assertEqual(context["totals"]["items_total"], Decimal("720000"))
        self.assertEqual(context["item_count"], 2)

    def test_free_shipping_flag_applies_to_all_shipping_rows(self):
        self.product.price = Decimal("600000")
        self.product.discount_percent = 0
        self.product.save(update_fields=["price", "discount_percent"])
        request = self._request()
        cart = self._cart_with_item(quantity=1)
        context = checkout_service.build_context(request, cart)
        self.assertTrue(context["totals"]["free_shipping"])
        self.assertTrue(all(row["free"] for row in context["shipping_rows"]))
