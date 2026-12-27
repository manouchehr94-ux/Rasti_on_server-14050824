"""Payment-gateway settings as accordions: closed by default, honest toggles, per-field errors, no secret exposure."""

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.orders.encryption import reset_fernet
from apps.orders.models import PaymentGateway, PaymentGatewayConfig
from apps.stores.models import Store, StoreMembership

User = get_user_model()
VALID_CARD = "6037997000000019"


class GatewayAccordionTests(TestCase):
    def setUp(self):
        reset_fernet()
        self.store = Store.objects.get(slug="akhlaghi")
        user = User.objects.create_user(username="acc-admin", password="pass123", is_staff=True)
        StoreMembership.objects.create(
            store=self.store, user=user, role=StoreMembership.Role.OWNER,
            status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now(),
        )
        self.client.login(username="acc-admin", password="pass123")
        self.save_url = reverse("dashboard:settings-gateway-config-save", args=["card_to_card"])
        self.toggle_url = reverse("dashboard:settings-gateway-config-toggle", args=["card_to_card"])

    def tearDown(self):
        reset_fernet()

    def test_page_has_one_closed_accordion_per_gateway_with_accessible_switches(self):
        page = self.client.get("/admin-portal/settings/?section=payment-config")
        from bs4 import BeautifulSoup
        from apps.orders.gateways import GATEWAY_CHOICES

        self.assertEqual(page.status_code, 200)
        soup = BeautifulSoup(page.content.decode(), "html.parser")
        all_triggers = soup.select(".au-acc button.au-acc__trigger")
        self.assertEqual(len(all_triggers), len(GATEWAY_CHOICES))

        for code, _label in GATEWAY_CHOICES:                       # the whole catalog: 10 online providers + COD + card-to-card
            accordion = soup.find(id=f"gw-{code}")
            self.assertIsNotNone(accordion, f"Missing accordion container gw-{code}")
            classes = accordion.get("class") or []
            self.assertIn("au-acc", classes)
            self.assertNotIn("is-open", classes)

            triggers = accordion.select("button.au-acc__trigger")
            self.assertEqual(len(triggers), 1, f"Expected exactly one trigger inside gw-{code}")
            trigger = triggers[0]
            self.assertEqual(trigger.get("aria-expanded"), "false")
            panel_id = trigger.get("aria-controls")
            self.assertEqual(panel_id, f"gw-panel-{code}")
            self.assertIsNotNone(accordion.find(id=panel_id), f"Missing controlled panel {panel_id}")

            switches = accordion.find_all(attrs={"role": "switch"})
            self.assertEqual(len(switches), 1, f"Expected exactly one switch inside gw-{code}")
            self.assertEqual(switches[0].get("aria-checked"), "false")

    def test_activation_of_incomplete_card_to_card_is_refused_with_per_field_errors(self):
        res = self.client.post(self.save_url, {"is_active": "on", "credential_destination_card": "1234 5678 1234 5678"})
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "شماره کارت مقصد معتبر نیست؛ ارقام را دوباره بررسی کنید.")
        self.assertContains(res, "نام صاحب کارت را وارد کنید.")
        self.assertContains(res, "au-acc is-open")                       # opened because of the error
        self.assertContains(res, 'aria-checked="false"')                 # the switch does not claim "on"
        self.assertFalse(PaymentGatewayConfig.objects.get(store=self.store, gateway_code="card_to_card").is_active)
        self.assertIn("err", res["HX-Trigger"])

    def test_toggle_on_an_incomplete_gateway_explains_and_stays_off(self):
        res = self.client.post(self.toggle_url)
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "شماره کارت مقصد را وارد کنید.")
        self.assertContains(res, "نیازمند تکمیل اطلاعات")
        self.assertFalse(PaymentGatewayConfig.objects.get(store=self.store, gateway_code="card_to_card").is_active)

    def test_spaced_card_number_is_accepted_stored_clean_and_shown_grouped_ltr(self):
        res = self.client.post(self.save_url, {
            "is_active": "on", "credential_destination_card": "6037 9970 0000 0019", "credential_holder_name": "علی رضایی",
        })
        self.assertContains(res, 'aria-checked="true"')
        self.assertContains(res, 'value="6037 9970 0000 0019"')
        self.assertContains(res, 'dir="ltr"')
        config = PaymentGatewayConfig.objects.get(store=self.store, gateway_code="card_to_card")
        self.assertTrue(config.is_active)
        self.assertEqual(config.get_credentials()["destination_card"], VALID_CARD)
        self.assertTrue(PaymentGateway.objects.get(store=self.store, slug="card_to_card").is_active)
        off = self.client.post(self.toggle_url)
        self.assertContains(off, 'aria-checked="false"')
        self.assertFalse(PaymentGateway.objects.get(store=self.store, slug="card_to_card").is_active)

    def test_zibal_merchant_is_never_echoed_back(self):
        url = reverse("dashboard:settings-gateway-config-save", args=["zibal"])
        res = self.client.post(url, {"credential_merchant": "SECRET-MERCHANT-XYZ", "is_active": "on"})
        self.assertNotContains(res, "SECRET-MERCHANT-XYZ")
        page = self.client.get("/admin-portal/settings/?section=payment-config")
        self.assertNotContains(page, "SECRET-MERCHANT-XYZ")

    def test_zibal_without_merchant_reports_the_missing_field(self):
        res = self.client.post(reverse("dashboard:settings-gateway-config-toggle", args=["zibal"]))
        self.assertContains(res, "شناسه‌ی مرچنت")
        self.assertFalse(PaymentGatewayConfig.objects.get(store=self.store, gateway_code="zibal").is_active)

    def test_cod_toggles_without_credentials(self):
        url = reverse("dashboard:settings-gateway-config-toggle", args=["cod"])
        self.assertContains(self.client.post(url), 'aria-checked="true"')
        self.assertContains(self.client.post(url), 'aria-checked="false"')
