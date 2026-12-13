"""Tests for Mission E: strict multi-tenant cart and checkout isolation across stores."""

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import Client, RequestFactory, TestCase, override_settings
from django.utils import timezone

from apps.cart.context_processors import cart_badge
from apps.cart.models import Cart, CartItem
from apps.cart.services.pricing import cart_totals
from apps.core.models import ShopSettings
from apps.catalog.models import Category, Product, Vendor
from apps.customers.models import Customer
from apps.orders.models import Order, PaymentGateway, ShippingMethod
from apps.orders.services import checkout_service
from apps.stores.models import Store, StoreDomain

User = get_user_model()


@override_settings(ALLOWED_HOSTS=["testserver", "store-a.rastisi.localhost", "store-b.rastisi.localhost"])
class CrossTenantCartIsolationTests(TestCase):
    def setUp(self):
        self.store_a = Store.objects.create(name="Store A", slug="ct-store-a", status=Store.Status.ACTIVE)
        self.store_b = Store.objects.create(name="Store B", slug="ct-store-b", status=Store.Status.ACTIVE)
        ShopSettings.provision_for(self.store_a)
        ShopSettings.provision_for(self.store_b)
        StoreDomain.objects.create(
            store=self.store_a, hostname="store-a.rastisi.localhost", is_primary=True,
            domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN,
            verification_status=StoreDomain.VerificationStatus.VERIFIED, verified_at=timezone.now(),
        )
        StoreDomain.objects.create(
            store=self.store_b, hostname="store-b.rastisi.localhost", is_primary=True,
            domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN,
            verification_status=StoreDomain.VerificationStatus.VERIFIED, verified_at=timezone.now(),
        )

        self.vendor_a = Vendor.objects.create(store=self.store_a, name="Vendor A", slug="ct-vendor-a")
        self.vendor_b = Vendor.objects.create(store=self.store_b, name="Vendor B", slug="ct-vendor-b")
        self.cat_a = Category.objects.create(store=self.store_a, name="Cat A", slug="ct-cat-a")
        self.cat_b = Category.objects.create(store=self.store_b, name="Cat B", slug="ct-cat-b")

        self.prod_a = Product.objects.create(
            store=self.store_a, vendor=self.vendor_a, category=self.cat_a,
            name="Alpha Vase", slug="alpha-vase", sku="SKU-CT-A",
            price=Decimal("100000"), stock=10, status=Product.Status.ACTIVE,
        )
        self.prod_b = Product.objects.create(
            store=self.store_b, vendor=self.vendor_b, category=self.cat_b,
            name="Beta Lamp", slug="beta-lamp", sku="SKU-CT-B",
            price=Decimal("250000"), stock=10, status=Product.Status.ACTIVE,
        )

        self.ship_a = ShippingMethod.objects.create(store=self.store_a, name="Post A", slug="post-ct-a", cost=Decimal("20000"))
        self.ship_b = ShippingMethod.objects.create(store=self.store_b, name="Post B", slug="post-ct-b", cost=Decimal("30000"))
        self.gw_a = PaymentGateway.objects.create(store=self.store_a, name="GW A", slug="gw-ct-a")
        self.gw_b = PaymentGateway.objects.create(store=self.store_b, name="GW B", slug="gw-ct-b")

        self.user = User.objects.create_user(username="shared-cust", password="Password123!")
        self.customer = Customer.objects.create(user=self.user, full_name="مشتری مشترک", phone="09120001122")

    def test_authenticated_customer_cart_is_strictly_isolated_between_stores(self):
        client = Client()
        client.force_login(self.user)

        # Add Product A on Store A
        r_add = client.post(f"/cart/add/{self.prod_a.slug}/", {"quantity": "2"}, HTTP_HOST="store-a.rastisi.localhost")
        self.assertEqual(r_add.status_code, 200)

        # Store A sees Alpha Vase, Store B does NOT
        r_a = client.get("/cart/", HTTP_HOST="store-a.rastisi.localhost")
        self.assertEqual(r_a.status_code, 200)
        self.assertContains(r_a, "Alpha Vase")

        r_b = client.get("/cart/", HTTP_HOST="store-b.rastisi.localhost")
        self.assertEqual(r_b.status_code, 200)
        self.assertNotContains(r_b, "Alpha Vase")

        # Pricing totals for Store B must be 0 even though the customer has items in Store A
        cart = Cart.objects.get(customer=self.customer)
        totals_a = cart_totals(cart, store=self.store_a)
        totals_b = cart_totals(cart, store=self.store_b)
        self.assertEqual(totals_a["items_total"], Decimal("200000"))
        self.assertEqual(totals_b["items_total"], Decimal("0"))

        # Mutating or removing Store A's item from Store B's host must 404
        item_a = cart.items.get(product=self.prod_a)
        r_upd_b = client.post(f"/cart/items/{item_a.pk}/update/", {"quantity": "5"}, HTTP_HOST="store-b.rastisi.localhost")
        self.assertEqual(r_upd_b.status_code, 404)
        r_rem_b = client.post(f"/cart/items/{item_a.pk}/remove/", HTTP_HOST="store-b.rastisi.localhost")
        self.assertEqual(r_rem_b.status_code, 404)
        item_a.refresh_from_db()
        self.assertEqual(item_a.quantity, 2)

    def test_guest_session_replay_on_other_store_exposes_zero_items(self):
        client = Client()
        r_add = client.post(f"/cart/add/{self.prod_a.slug}/", {"quantity": "1"}, HTTP_HOST="store-a.rastisi.localhost")
        self.assertEqual(r_add.status_code, 200)

        # Even if the same session cookie is replayed on Store B:
        r_b = client.get("/cart/", HTTP_HOST="store-b.rastisi.localhost")
        self.assertEqual(r_b.status_code, 200)
        self.assertNotContains(r_b, "Alpha Vase")

        # Badge context processor on Store B reports 0
        req_b = RequestFactory().get("/cart/", HTTP_HOST="store-b.rastisi.localhost")
        req_b.user = client.handler._force_user if hasattr(client.handler, "_force_user") else None
        from django.contrib.auth.models import AnonymousUser
        req_b.user = AnonymousUser()
        req_b.session = client.session
        req_b.store = self.store_b
        self.assertEqual(cart_badge(req_b)["cart_count"], 0)

    def test_checkout_on_store_b_only_orders_store_b_items_and_preserves_store_a_cart(self):
        cart = Cart.objects.create(customer=self.customer)
        CartItem.objects.create(cart=cart, product=self.prod_a, quantity=2, unit_price=self.prod_a.price)
        CartItem.objects.create(cart=cart, product=self.prod_b, quantity=1, unit_price=self.prod_b.price)

        req_b = RequestFactory().post("/checkout/pay/", HTTP_HOST="store-b.rastisi.localhost")
        req_b.user = self.user
        req_b.store = self.store_b
        req_b.session = self.client.session
        checkout_service.save_address(req_b, {
            "receiver_name": "مشتری مشترک", "phone": "09120001122",
            "province": "تهران", "city": "تهران", "postal_code": "1111111111",
            "full_address": "خیابان آزادی", "note": "",
        })
        # Build context on Store B -> sees ONLY Beta Lamp
        ctx_b = checkout_service.build_context(req_b, cart)
        self.assertFalse(ctx_b["is_empty"])
        self.assertEqual([i.product_id for i in ctx_b["cart_items"]], [self.prod_b.pk])
        self.assertEqual(ctx_b["totals"]["items_total"], Decimal("250000"))

        # Finalize order on Store B
        order_b = checkout_service.finalize_order(req_b, cart, self.customer)
        self.assertEqual(order_b.store_id, self.store_b.pk)
        self.assertEqual(order_b.vendor_id, self.vendor_b.pk)
        self.assertEqual(order_b.items.count(), 1)
        self.assertEqual(order_b.items.first().product_id, self.prod_b.pk)
        self.assertEqual(order_b.items_total, Decimal("250000"))

        # Store B's item is cleared, while Store A's item remains intact in the customer's cart!
        remaining_products = list(cart.items.values_list("product_id", flat=True))
        self.assertEqual(remaining_products, [self.prod_a.pk])


    def test_cart_02_03_04_06_07_store_scoped_checkout_cycles_and_vendor_selection(self):
        """CART-01, CART-02, CART-03, CART-04, CART-06, CART-07:
        - First global cart item is Store B, checkout is on Store A -> Store A vendor/order selected.
        - Store A retry returns same Order A (CART-04).
        - Adding a new Store A item while Store B items remain starts a NEW Store A cycle (CART-03)
          without rotating Store B's cycle (CART-06).
        - Checking out Store B creates Order B from Store B items only (CART-02)."""
        from apps.cart.models import CartStoreCheckoutCycle
        from apps.cart.services.cart_service import add_item_to_cart
        from apps.orders.models import Order, PaymentGateway, ShippingMethod
        from apps.orders.services import checkout_service
        from django.contrib.sessions.middleware import SessionMiddleware
        from django.test import RequestFactory

        ShippingMethod.objects.create(store=self.store_a, name="پست الف", cost=10000, is_active=True)
        PaymentGateway.objects.create(store=self.store_a, name="زیبال الف", slug="zibal", is_active=True)
        ShippingMethod.objects.create(store=self.store_b, name="پست ب", cost=20000, is_active=True)
        PaymentGateway.objects.create(store=self.store_b, name="زیبال ب", slug="zibal", is_active=True)

        cart = Cart.objects.create(customer=self.customer)
        # Put Store B item FIRST globally to verify CART-07 (vendor must come from Store A, not first global item)
        add_item_to_cart(cart, self.prod_b, None, 1)
        add_item_to_cart(cart, self.prod_a, None, 1)

        rf = RequestFactory()

        def _req(store):
            req = rf.post("/checkout/")
            req.user = self.user
            req.store = store
            SessionMiddleware(lambda r: None).process_request(req)
            req.session.save()
            checkout_service.save_address(req, {
                "receiver_name": "تست چندفروشگاهی",
                "phone": "09121112233",
                "province": "تهران",
                "city": "تهران",
                "postal_code": "1234567890",
                "full_address": "خیابان تست ۱",
                "note": "",
            })
            return req

        # Pre-mint Store B's cycle token to prove Store A's checkout does NOT touch Store B's cycle
        token_b_before = checkout_service.get_or_create_checkout_token(cart, store=self.store_b)

        # CART-01 & CART-07: Checkout Store A
        req_a1 = _req(self.store_a)
        order_a1 = checkout_service.finalize_order(req_a1, cart, self.customer)
        self.assertEqual(order_a1.store_id, self.store_a.pk)
        self.assertEqual(order_a1.vendor_id, self.prod_a.vendor_id)
        self.assertEqual(list(order_a1.items.values_list("product_id", flat=True)), [self.prod_a.pk])
        # Store A items deleted, Store B item untouched
        self.assertFalse(cart.items.filter(product__store=self.store_a).exists())
        self.assertTrue(cart.items.filter(product=self.prod_b).exists())
        # Store B's cycle token untouched (CART-06)
        self.assertEqual(
            CartStoreCheckoutCycle.objects.get(cart=cart, store=self.store_b).checkout_token,
            token_b_before,
        )

        # CART-04: Double-click / retry on Store A returns the exact same Order A1
        req_a1_retry = _req(self.store_a)
        order_a1_retry = checkout_service.finalize_order(req_a1_retry, cart, self.customer)
        self.assertEqual(order_a1_retry.pk, order_a1.pk)

        # CART-03: Add a new Store A item while Store B item STILL remains -> new Store A cycle!
        add_item_to_cart(cart, self.prod_a, None, 1)
        self.assertEqual(
            CartStoreCheckoutCycle.objects.get(cart=cart, store=self.store_a).checkout_token,
            "",
        )
        # Store B's cycle token STILL untouched
        self.assertEqual(
            CartStoreCheckoutCycle.objects.get(cart=cart, store=self.store_b).checkout_token,
            token_b_before,
        )
        req_a2 = _req(self.store_a)
        order_a2 = checkout_service.finalize_order(req_a2, cart, self.customer)
        self.assertNotEqual(order_a2.pk, order_a1.pk)
        self.assertEqual(order_a2.store_id, self.store_a.pk)
        self.assertEqual(Order.objects.filter(store=self.store_a, customer=self.customer).count(), 2)

        # CART-02: Now checkout Store B -> Order B created with Store B item & vendor only
        req_b = _req(self.store_b)
        order_b = checkout_service.finalize_order(req_b, cart, self.customer)
        self.assertEqual(order_b.store_id, self.store_b.pk)
        self.assertEqual(order_b.vendor_id, self.prod_b.vendor_id)
        self.assertEqual(list(order_b.items.values_list("product_id", flat=True)), [self.prod_b.pk])
        self.assertEqual(order_b.idempotency_key, token_b_before)
        self.assertFalse(cart.items.exists())

    def test_cart_10_11_12_drawer_preview_and_reprice_isolation(self):
        """CART-10, CART-11, CART-12: drawer mutation, mini-cart preview, and repricing are store-scoped."""
        from decimal import Decimal
        from apps.cart.services.cart_preview import CART_PREVIEW_MODE_MINI_CART, get_cart_preview_data
        from apps.cart.services.cart_service import reprice_cart_items
        from django.test import RequestFactory

        cart = Cart.objects.create(customer=self.customer)
        item_a = CartItem.objects.create(cart=cart, product=self.prod_a, quantity=1, unit_price=Decimal("100000"))
        item_b = CartItem.objects.create(cart=cart, product=self.prod_b, quantity=2, unit_price=Decimal("200000"))

        # CART-11: preview on Store A shows only Store A
        rf = RequestFactory()
        req = rf.get("/cart/preview/")
        req.user = self.user
        req.store = self.store_a
        preview = get_cart_preview_data(req, store=self.store_a, mode=CART_PREVIEW_MODE_MINI_CART)
        self.assertEqual(preview["cart_count"], 1)
        self.assertEqual([it["id"] for it in preview["cart_items_preview"]], [item_a.pk])

        # CART-12: change both product prices, reprice ONLY Store A -> Store B snapshot untouched
        self.prod_a.price = Decimal("150000")
        self.prod_a.save(update_fields=["price"])
        self.prod_b.price = Decimal("350000")
        self.prod_b.save(update_fields=["price"])
        changed = reprice_cart_items(cart, store=self.store_a)
        self.assertTrue(changed)
        item_a.refresh_from_db()
        item_b.refresh_from_db()
        self.assertEqual(item_a.unit_price, Decimal("150000"))
        self.assertEqual(item_b.unit_price, Decimal("200000"))

        # CART-10: drawer update/remove on Store A cannot touch Store B item
        self.client.force_login(self.user)
        resp_upd = self.client.post(
            f"/cart/items/{item_b.pk}/update/",
            {"quantity": 5, "presentation": "drawer"},
            HTTP_HOST="store-a.rastisi.localhost",
        )
        self.assertEqual(resp_upd.status_code, 404)
        resp_rem = self.client.post(
            f"/cart/items/{item_b.pk}/remove/",
            {"presentation": "drawer"},
            HTTP_HOST="store-a.rastisi.localhost",
        )
        self.assertEqual(resp_rem.status_code, 404)
        item_b.refresh_from_db()
        self.assertEqual(item_b.quantity, 2)

    def test_cart_14_15_rollback_and_guest_merge_preserve_store_cycles(self):
        """CART-14 & CART-15: failed checkout rolls back cleanly; guest merge resets only empty store cycle."""
        from decimal import Decimal
        from apps.cart.models import CartStoreCheckoutCycle
        from apps.customers.services.auth_service import merge_guest_cart
        from apps.orders.models import Order, PaymentGateway, ShippingMethod
        from apps.orders.services import checkout_service
        from django.contrib.sessions.middleware import SessionMiddleware
        from django.test import RequestFactory

        ShippingMethod.objects.create(store=self.store_a, name="پست الف", cost=10000, is_active=True)
        PaymentGateway.objects.create(store=self.store_a, name="زیبال الف", slug="zibal", is_active=True)

        user_cart = Cart.objects.create(customer=self.customer)
        CartItem.objects.create(cart=user_cart, product=self.prod_b, quantity=1, unit_price=self.prod_b.price)
        # User previously checked out Store A (cycle token set, 0 Store A items) and has an active Store B token
        CartStoreCheckoutCycle.objects.create(cart=user_cart, store=self.store_a, checkout_token="old-cycle-a")
        CartStoreCheckoutCycle.objects.create(cart=user_cart, store=self.store_b, checkout_token="active-cycle-b")

        rf = RequestFactory()
        req = rf.post("/login/")
        SessionMiddleware(lambda r: None).process_request(req)
        req.session.save()
        guest_cart = Cart.objects.create(session_key=req.session.session_key, customer=None)
        CartItem.objects.create(cart=guest_cart, product=self.prod_a, quantity=1, unit_price=self.prod_a.price)

        # CART-15: merge guest cart containing Store A item -> Store A cycle resets, Store B cycle preserved!
        merge_guest_cart(req, self.customer)
        self.assertEqual(
            CartStoreCheckoutCycle.objects.get(cart=user_cart, store=self.store_a).checkout_token,
            "",
        )
        self.assertEqual(
            CartStoreCheckoutCycle.objects.get(cart=user_cart, store=self.store_b).checkout_token,
            "active-cycle-b",
        )
        self.assertTrue(user_cart.items.filter(product=self.prod_a).exists())
        self.assertTrue(user_cart.items.filter(product=self.prod_b).exists())

        # CART-14: force rollback via mismatched expected_total -> no order created, both Store A & B items preserved
        req_fail = rf.post("/checkout/")
        req_fail.user = self.user
        req_fail.store = self.store_a
        SessionMiddleware(lambda r: None).process_request(req_fail)
        req_fail.session.save()
        checkout_service.save_address(req_fail, {
            "receiver_name": "تست رول‌بک",
            "phone": "09121112233",
            "province": "تهران",
            "city": "تهران",
            "postal_code": "1234567890",
            "full_address": "خیابان تست ۲",
            "note": "",
        })
        req_fail.session["checkout"]["expected_total"] = str(Decimal("1"))  # wrong confirmed total -> triggers rollback
        with self.assertRaises(checkout_service.PriceChangeReviewRequired):
            checkout_service.finalize_order(req_fail, user_cart, self.customer)
        self.assertEqual(Order.objects.filter(store=self.store_a, customer=self.customer).count(), 0)
        self.assertTrue(user_cart.items.filter(product=self.prod_a).exists())
        self.assertTrue(user_cart.items.filter(product=self.prod_b).exists())
