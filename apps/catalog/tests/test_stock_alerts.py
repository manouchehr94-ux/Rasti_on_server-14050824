from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.urls import reverse

from apps.catalog.models import Product, StockAlertRequest
from apps.catalog.services.stock_alert_service import annotate_demand, request_alert
from apps.catalog.tests.test_availability_contract import AvailabilityBase
from apps.customers.models import Customer
from apps.notifications.models import NotificationOutbox


class StockAlertTests(AvailabilityBase):
    def setUp(self):
        super().setUp()
        self.user = get_user_model().objects.create_user(username="stock-buyer")
        self.customer = Customer.objects.create(user=self.user, phone="09121115522", email="buyer@example.com")

    def test_consent_repeat_cancel_and_sort(self):
        product = self.make("alert-simple", stock=0)
        other = self.make("alert-other", stock=0)
        self.client.force_login(self.user)
        url = reverse("catalog:product-stock-alert", args=[product.slug])
        self.assertEqual(self.client.post(url).status_code, 302)
        self.assertFalse(StockAlertRequest.objects.exists())
        for _ in range(2):
            self.assertEqual(self.client.post(url, {"consent": "yes"}).status_code, 302)
        self.assertEqual(StockAlertRequest.objects.count(), 1)
        listing = self.client.get(reverse("catalog:product-list"), {"sort": "stock_demand"})
        self.assertEqual(listing.status_code, 200)
        self.assertContains(listing, product.name)
        self.assertLess(listing.content.index(product.name.encode()), listing.content.index(other.name.encode()))
        self.client.post(url, {"action": "cancel"})
        self.assertFalse(StockAlertRequest.objects.exists())

    def test_variant_demand_counts_buyers_once_and_queues_only_sellable_variant(self):
        product = self.make("alert-variable", stock=0, ptype=Product.ProductType.VARIABLE)
        small = self.variant(product, "S", 0)
        large = self.variant(product, "L", 0)
        self.assertFalse(request_alert(product=product, variant=None, customer=self.customer))
        for variant in (small, large):
            self.assertTrue(request_alert(product=product, variant=variant, customer=self.customer))
        self.assertEqual(annotate_demand(Product.objects.all()).get(pk=product.pk).stock_demand, 1)
        large.stock = 2
        large.save(update_fields=["stock"])
        self.reserve(product, 2, variant=large)
        small.stock = 1
        small.save(update_fields=["stock"])
        call_command("queue_stock_alerts", verbosity=0)
        call_command("queue_stock_alerts", verbosity=0)
        message = NotificationOutbox.objects.get(event_key="catalog.stock_available")
        self.assertEqual(message.store_id, product.store_id)
        self.assertEqual(message.recipient_email, self.customer.email)
        self.assertIsNotNone(StockAlertRequest.objects.get(variant=small).queued_at)
        self.assertIsNone(StockAlertRequest.objects.get(variant=large).queued_at)

    def test_outbox_delivers_through_the_verified_store_sender_and_fake_transport(self):
        from django.utils import timezone

        from apps.notifications.mail import provisioning_service
        from apps.notifications.mail.fake import FakeTransport
        from apps.notifications.services.notification_service import deliver_pending
        from apps.stores.models import StoreDomain

        FakeTransport.reset()
        self.addCleanup(FakeTransport.reset)
        domain = StoreDomain.objects.create(
            store=self.store, hostname="stock-alerts.example.test", is_primary=True,
            domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN,
            verification_status=StoreDomain.VerificationStatus.VERIFIED, verified_at=timezone.now(),
        )
        with self.settings(RASTISI_EMAIL_PROVIDER="fake"):
            provisioning_service.sync_sender_identity(self.store)
            FakeTransport.verify(domain.hostname)
            provisioning_service.sync_sender_identity(self.store)
            product = self.make("alert-delivery", stock=0)
            self.assertTrue(request_alert(product=product, variant=None, customer=self.customer))
            Product.objects.filter(pk=product.pk).update(stock=1)
            call_command("queue_stock_alerts", verbosity=0)
            self.assertEqual(deliver_pending()["sent"], 1)
            self.assertEqual(len(FakeTransport.sent), 1)
            message = FakeTransport.sent[0]["message"]
            self.assertEqual(message.to_address, self.customer.email)
            self.assertEqual(message.from_address, f"info@{domain.hostname}")
            self.assertIn(product.name, message.text_body)
