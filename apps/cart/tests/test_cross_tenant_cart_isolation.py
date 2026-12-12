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
