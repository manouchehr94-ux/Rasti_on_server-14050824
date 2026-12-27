"""Migration graph, forward backfill, and safe reverse rollback tests for
apps/cart/migrations/0010_cart_store_checkout_cycle.py (Findings 1 & 8)."""

import importlib
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.db import connection
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.loader import MigrationLoader
from django.apps import apps as global_apps
from django.test import TestCase

from apps.cart.models import Cart, CartItem, CartStoreCheckoutCycle
from apps.catalog.models import Product, Vendor
from apps.customers.models import Customer
from apps.orders.models import Order, PaymentGateway, ShippingMethod
from apps.stores.models import Store

User = get_user_model()
migration_0010 = importlib.import_module("apps.cart.migrations.0010_cart_store_checkout_cycle")


class CartMigration0010Tests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="09120007701", password="Password!123")
        self.store_a = Store.objects.create(name="Mig Store A", slug="mig-store-a", admin_subdomain="mig-store-a")
        self.store_b = Store.objects.create(name="Mig Store B", slug="mig-store-b", admin_subdomain="mig-store-b")
        self.vendor_a = Vendor.objects.create(store=self.store_a, name="VA", slug="mig-va")
        self.vendor_b = Vendor.objects.create(store=self.store_b, name="VB", slug="mig-vb")
        self.prod_a = Product.objects.create(
            store=self.store_a, vendor=self.vendor_a, name="Prod A", slug="mig-prod-a",
            sku="MIG-A", description="A", price=100000, stock=10, tag="t", icon="i", tint="c",
        )
        self.prod_b = Product.objects.create(
            store=self.store_b, vendor=self.vendor_b, name="Prod B", slug="mig-prod-b",
            sku="MIG-B", description="B", price=200000, stock=10, tag="t", icon="i", tint="c",
        )

    def test_migration_dependencies_include_orders_0005_and_catalog_0008(self):
        loader = MigrationLoader(connection, ignore_no_migrations=True)
        plan = loader.graph.forwards_plan(("cart", "0010_cart_store_checkout_cycle"))
        self.assertIn(("cart", "0009_period_limit_delivery_validity"), plan)
        self.assertIn(("orders", "0005_store_scope_orders_enforce_not_null"), plan)
        self.assertIn(("catalog", "0008_store_scope_catalog_enforce_not_null"), plan)
        self.assertEqual(plan[-1], ("cart", "0010_cart_store_checkout_cycle"))

    def test_forward_backfill_handles_empty_single_order_matched_and_ambiguous_carts(self):
        # 1. Empty cart with no token
        empty_cart = Cart.objects.create(session_key="mig-empty", checkout_token="")

        # 2. Single-store cart with legacy token (no Order yet)
        single_cart = Cart.objects.create(session_key="mig-single", checkout_token="tok-single-store")
        CartItem.objects.create(cart=single_cart, product=self.prod_a, quantity=1, unit_price=100000)

        # 3. Multi-store cart with legacy token matching an Order for Store B
        multi_matched = Cart.objects.create(session_key="mig-multi-ord", checkout_token="tok-order-matched")
        CartItem.objects.create(cart=multi_matched, product=self.prod_a, quantity=1, unit_price=100000)
        CartItem.objects.create(cart=multi_matched, product=self.prod_b, quantity=1, unit_price=200000)
        cust_b = Customer.objects.create(user=self.user, full_name="Test", phone="09120007701")
        ship_b = ShippingMethod.objects.create(store=self.store_b, name="Post", slug="post", description="", icon="")
        gw_b = PaymentGateway.objects.create(store=self.store_b, name="Zarinpal", slug="zarinpal", description="", icon="")
        Order.objects.create(
            store=self.store_b,
            customer=cust_b,
            vendor=self.vendor_b,
            code="ORD-MIG-001",
            shipping_method=ship_b,
            payment_gateway=gw_b,
            note="",
            tracking_code="",
            idempotency_key="tok-order-matched",
        )

        # 4. Multi-store cart with legacy token and NO matching Order (ambiguous -> skipped safely)
        multi_ambig = Cart.objects.create(session_key="mig-multi-ambig", checkout_token="tok-ambiguous")
        CartItem.objects.create(cart=multi_ambig, product=self.prod_a, quantity=1, unit_price=100000)
        CartItem.objects.create(cart=multi_ambig, product=self.prod_b, quantity=1, unit_price=200000)

        migration_0010.backfill_store_checkout_cycles(global_apps, SimpleNamespace(connection=connection))

        self.assertEqual(CartStoreCheckoutCycle.objects.filter(cart=empty_cart).count(), 0)
        self.assertTrue(
            CartStoreCheckoutCycle.objects.filter(
                cart=single_cart, store=self.store_a, checkout_token="tok-single-store",
            ).exists()
        )
        self.assertTrue(
            CartStoreCheckoutCycle.objects.filter(
                cart=multi_matched, store=self.store_b, checkout_token="tok-order-matched",
            ).exists()
        )
        self.assertEqual(CartStoreCheckoutCycle.objects.filter(cart=multi_ambig).count(), 0)

    def test_reverse_restores_single_token_and_leaves_zero_token_empty(self):
        cart_zero = Cart.objects.create(session_key="rev-zero", checkout_token="stale-should-clear")
        CartStoreCheckoutCycle.objects.create(cart=cart_zero, store=self.store_a, checkout_token="")

        cart_one = Cart.objects.create(session_key="rev-one", checkout_token="")
        CartStoreCheckoutCycle.objects.create(cart=cart_one, store=self.store_a, checkout_token="tok-restore-a")
        CartStoreCheckoutCycle.objects.create(cart=cart_one, store=self.store_b, checkout_token="")

        migration_0010.restore_legacy_checkout_tokens(global_apps, SimpleNamespace(connection=connection))

        cart_zero.refresh_from_db()
        cart_one.refresh_from_db()
        self.assertEqual(cart_zero.checkout_token, "")
        self.assertEqual(cart_one.checkout_token, "tok-restore-a")

    def test_reverse_aborts_cleanly_when_cart_has_multiple_non_empty_store_tokens(self):
        cart_multi = Cart.objects.create(session_key="rev-multi", checkout_token="")
        CartStoreCheckoutCycle.objects.create(cart=cart_multi, store=self.store_a, checkout_token="tok-a")
        CartStoreCheckoutCycle.objects.create(cart=cart_multi, store=self.store_b, checkout_token="tok-b")

        with self.assertRaises(IrreversibleError) as ctx:
            migration_0010.restore_legacy_checkout_tokens(global_apps, SimpleNamespace(connection=connection))

        self.assertIn("multiple non-empty per-store checkout tokens", str(ctx.exception))
        # No silent data loss: both cycle rows remain intact
        self.assertEqual(CartStoreCheckoutCycle.objects.filter(cart=cart_multi).count(), 2)
