"""Targeted custom-domain tests for the commercial storefront pages listed in ACCEPTANCE_MATRIX.md §4b.4:

1. Coupons (apply / remove + cross-tenant rejection)
2. Wishlist (toggle / list + cross-tenant isolation)
3. Product reviews (submit + cross-tenant 404)
4. Blog / journal (index / detail + cross-tenant isolation)
5. Content pages (published detail / draft 404 + cross-tenant 404)
6. Stock alerts (out-of-stock alert request + cross-tenant 404)
7. Order cancellation requests (own order on own host + cross-tenant 404)
"""

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from apps.blog.models import BlogPost
from apps.cart.models import Cart, CartItem, Coupon
from apps.catalog.models import Product, Review, StockAlertRequest
from apps.content.models import ContentPage
from apps.customers.models import Customer, Wishlist
from apps.orders.models import Order, PaymentGateway, ShippingMethod
from apps.stores.models import DomainInfrastructure, StoreDomain
from apps.stores.tests.test_dynamic_host_admission import make_store

HOST_A = "shop-a.commercial-cd.com"
HOST_B = "shop-b.commercial-cd.com"


@override_settings(
    ALLOWED_HOSTS=["localhost", "127.0.0.1", "testserver"],
    RASTISI_DYNAMIC_HOST_ADMISSION_ENABLED=True,
    SECURE_SSL_REDIRECT=False,
)
class CustomDomainCommercialPagesTests(TestCase):
    def setUp(self):
        now = timezone.now()
        self.store_a = make_store("comm-a")
        self.store_b = make_store("comm-b")
        for store, host in ((self.store_a, HOST_A), (self.store_b, HOST_B)):
            dom = StoreDomain.objects.create(
                store=store,
                hostname=host,
                domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN,
                verification_status=StoreDomain.VerificationStatus.VERIFIED,
                verified_at=now,
                routing_status=StoreDomain.RoutingStatus.CONNECTED,
                routing_checked_at=now,
                tls_status=StoreDomain.TlsStatus.READY,
                is_primary=True,
            )
            DomainInfrastructure.objects.create(
                domain=dom,
                state=DomainInfrastructure.State.CERTIFICATE_READY,
            )

        self.prod_a = Product.objects.filter(store=self.store_a).first()
        self.prod_b = Product.objects.filter(store=self.store_b).first()
        self.prod_a.stock = 10
        self.prod_a.price = 100_000
        self.prod_a.save(update_fields=["stock", "price"])
        self.prod_b.stock = 10
        self.prod_b.price = 120_000
        self.prod_b.save(update_fields=["stock", "price"])

        self.oos_a = Product.objects.create(
            store=self.store_a,
            vendor=self.prod_a.vendor,
            category=self.prod_a.category,
            name="Out of Stock Lamp A",
            slug="oos-lamp-a",
            price=80_000,
            stock=0,
            status=Product.Status.ACTIVE,
        )
        self.oos_b = Product.objects.create(
            store=self.store_b,
            vendor=self.prod_b.vendor,
            category=self.prod_b.category,
            name="Out of Stock Lamp B",
            slug="oos-lamp-b",
            price=90_000,
            stock=0,
            status=Product.Status.ACTIVE,
        )

        User = get_user_model()
        self.user = User.objects.create_user(username="comm_customer", password="StrongPass123!")
        self.customer = Customer.objects.create(
            user=self.user,
            phone="09123456789",
            full_name="Sara Test",
            email="sara@example.com",
        )

    def _client_for(self, host: str, *, logged_in: bool = False) -> Client:
        client = Client(HTTP_HOST=host)
        if logged_in:
            client.force_login(self.user)
        return client

    def test_coupons_apply_remove_and_cross_tenant_rejection(self):
        Coupon.objects.create(
            store=self.store_a,
            code="SAVEA10",
            type=Coupon.Type.PERCENT,
            value=10,
            label="10% Store A",
            is_active=True,
        )
        client_a = self._client_for(HOST_A, logged_in=True)
        cart, _ = Cart.objects.get_or_create(customer=self.customer)
        CartItem.objects.create(cart=cart, product=self.prod_a, quantity=1, unit_price=self.prod_a.price)
        CartItem.objects.create(cart=cart, product=self.prod_b, quantity=1, unit_price=self.prod_b.price)

        resp_apply = client_a.post("/checkout/coupon/apply/", {"code": "SAVEA10"})
        self.assertEqual(resp_apply.status_code, 200)
        self.assertEqual(resp_apply.context["totals"]["coupon_discount"], Decimal("10000"))

        resp_remove = client_a.post("/checkout/coupon/remove/")
        self.assertEqual(resp_remove.status_code, 200)
        self.assertEqual(resp_remove.context["totals"]["coupon_discount"], Decimal("0"))

        # Store A's coupon must NOT apply on Store B's custom domain.
        client_b = self._client_for(HOST_B, logged_in=True)
        resp_cross = client_b.post("/checkout/coupon/apply/", {"code": "SAVEA10"})
        self.assertEqual(resp_cross.status_code, 200)
        self.assertEqual(resp_cross.context["totals"]["coupon_discount"], Decimal("0"))

    def test_wishlist_toggle_list_and_tenant_isolation(self):
        client_a = self._client_for(HOST_A, logged_in=True)
        resp = client_a.post(f"/account/wishlist/{self.prod_a.slug}/toggle/")
        self.assertIn(resp.status_code, (200, 302))
        self.assertTrue(Wishlist.objects.filter(customer=self.customer, product=self.prod_a).exists())

        list_a = client_a.get("/account/wishlist/")
        self.assertEqual(list_a.status_code, 200)
        self.assertContains(list_a, self.prod_a.name)

        # Cross-tenant toggle on Host A for Store B's product must fail with 404.
        cross_toggle = client_a.post(f"/account/wishlist/{self.prod_b.slug}/toggle/")
        self.assertEqual(cross_toggle.status_code, 404)
        self.assertFalse(Wishlist.objects.filter(customer=self.customer, product=self.prod_b).exists())

        # Host B wishlist must not leak Store A's wishlisted product.
        client_b = self._client_for(HOST_B, logged_in=True)
        list_b = client_b.get("/account/wishlist/")
        self.assertEqual(list_b.status_code, 200)
        self.assertNotContains(list_b, self.prod_a.name)

    def test_product_review_submission_and_cross_tenant_404(self):
        client_a = self._client_for(HOST_A, logged_in=True)
        resp = client_a.post(
            f"/products/{self.prod_a.slug}/review/",
            {"rating": 5, "text": "Great quality on custom domain!"},
        )
        self.assertIn(resp.status_code, (200, 302))
        self.assertTrue(Review.objects.filter(product=self.prod_a, customer=self.customer).exists())

        # Cross-tenant review submission on Host A for Store B's product must return 404.
        cross_resp = client_a.post(
            f"/products/{self.prod_b.slug}/review/",
            {"rating": 1, "text": "Cross-tenant attempt"},
        )
        self.assertEqual(cross_resp.status_code, 404)
        self.assertFalse(Review.objects.filter(product=self.prod_b, customer=self.customer).exists())

    def test_blog_journal_index_detail_and_tenant_isolation(self):
        now = timezone.now()
        post_a = BlogPost.objects.create(
            store=self.store_a,
            title="Alpha Journal Entry",
            slug="alpha-journal-entry",
            excerpt="Alpha excerpt",
            body="Alpha body content",
            published_at=now,
        )
        post_b = BlogPost.objects.create(
            store=self.store_b,
            title="Beta Journal Entry",
            slug="beta-journal-entry",
            excerpt="Beta excerpt",
            body="Beta body content",
            published_at=now,
        )

        client_a = self._client_for(HOST_A)
        idx_a = client_a.get("/journal/")
        self.assertEqual(idx_a.status_code, 200)
        self.assertContains(idx_a, post_a.title)
        self.assertNotContains(idx_a, post_b.title)

        det_a = client_a.get(f"/journal/{post_a.slug}/")
        self.assertEqual(det_a.status_code, 200)
        self.assertContains(det_a, "Alpha body content")

        self.assertEqual(client_a.get(f"/journal/{post_b.slug}/").status_code, 404)

    def test_content_pages_detail_and_tenant_isolation(self):
        now = timezone.now()
        page_a = ContentPage.objects.create(
            store=self.store_a,
            title="About Store A",
            slug="about-a",
            body="Store A custom domain page body",
            status=ContentPage.Status.PUBLISHED,
            published_at=now,
        )
        draft_a = ContentPage.objects.create(
            store=self.store_a,
            title="Draft Store A",
            slug="draft-a",
            body="Secret draft",
            status=ContentPage.Status.DRAFT,
        )
        page_b = ContentPage.objects.create(
            store=self.store_b,
            title="About Store B",
            slug="about-b",
            body="Store B custom domain page body",
            status=ContentPage.Status.PUBLISHED,
            published_at=now,
        )

        client_a = self._client_for(HOST_A)
        resp_a = client_a.get(f"/pages/{page_a.slug}/")
        self.assertEqual(resp_a.status_code, 200)
        self.assertContains(resp_a, "Store A custom domain page body")
        self.assertEqual(client_a.get(f"/pages/{draft_a.slug}/").status_code, 404)
        self.assertEqual(client_a.get(f"/pages/{page_b.slug}/").status_code, 404)

    def test_stock_alert_on_out_of_stock_product_and_cross_tenant_404(self):
        client_a = self._client_for(HOST_A, logged_in=True)
        resp = client_a.post(f"/products/{self.oos_a.slug}/stock-alert/", {"consent": "yes"})
        self.assertIn(resp.status_code, (200, 302))
        self.assertTrue(StockAlertRequest.objects.filter(product=self.oos_a, customer=self.customer).exists())

        cross_resp = client_a.post(f"/products/{self.oos_b.slug}/stock-alert/", {"consent": "yes"})
        self.assertEqual(cross_resp.status_code, 404)
        self.assertFalse(StockAlertRequest.objects.filter(product=self.oos_b, customer=self.customer).exists())

    def test_order_cancellation_request_and_cross_tenant_isolation(self):
        gw = PaymentGateway.objects.filter(store=self.store_a).first() or PaymentGateway.objects.create(
            store=self.store_a, slug="test-gw-cd", name="Test GW", is_active=True
        )
        sm = ShippingMethod.objects.filter(store=self.store_a).first() or ShippingMethod.objects.create(
            store=self.store_a, slug="test-ship-cd", name="Test Shipping", cost=0, is_active=True
        )
        order_a = Order.objects.create(
            store=self.store_a,
            vendor=self.prod_a.vendor,
            customer=self.customer,
            payment_gateway=gw,
            shipping_method=sm,
            code="CD-A-1001",
            status=Order.Status.PENDING,
            items_total=100_000,
            grand_total=100_000,
        )

        # Cross-tenant cancellation attempt via Store B's custom domain must return 404 and leave Order A untouched.
        client_b = self._client_for(HOST_B, logged_in=True)
        cross_resp = client_b.post(f"/account/orders/{order_a.code}/request-cancel/")
        self.assertEqual(cross_resp.status_code, 404)
        order_a.refresh_from_db()
        self.assertIsNone(order_a.cancellation_requested_at)

        # Cancellation on Store A's custom domain succeeds.
        client_a = self._client_for(HOST_A, logged_in=True)
        resp = client_a.post(f"/account/orders/{order_a.code}/request-cancel/")
        self.assertIn(resp.status_code, (200, 302))
        order_a.refresh_from_db()
        self.assertIsNotNone(order_a.cancellation_requested_at)
