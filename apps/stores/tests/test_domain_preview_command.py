"""The isolated local preview (Windows owner acceptance): the fixtures the launcher prepares, the guards that keep it away from real data, the
check that plan entitlements never block the demonstration, and the pages the owner is told to open."""

import io
import json
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, TestCase, override_settings

from apps.portal.models import OwnerProfile
from apps.stores.management.commands import prepare_domain_preview as preview
from apps.stores.models import Store, StoreDomain, StoreMembership
from apps.subscriptions.feature_catalog import DOMAINS_CUSTOM
from apps.subscriptions.services import enforcement

User = get_user_model()
PLATFORM_HOST = "platformadmins.rastisi.localhost"


def run(*args):
    out = io.StringIO()
    call_command("prepare_domain_preview", *args, stdout=out)
    return out.getvalue()


@override_settings(DEBUG=True, RASTISI_DEFAULT_PLAN_CODE="none", RASTISI_DEV_OTP_CODE="123456")
class PrepareCommandTests(TestCase):
    def test_it_creates_the_users_the_store_and_a_ready_to_publish_domain(self):
        details = json.loads(run("--json"))
        owner = User.objects.get(username="owner")
        self.assertTrue(owner.is_superuser and owner.is_staff and owner.check_password(details["password"]))
        self.assertEqual(OwnerProfile.objects.get(user=owner).phone, preview.PREVIEW_OWNER_PHONE)
        store = Store.objects.get(name=preview.PREVIEW_STORE_NAME)
        self.assertTrue(StoreMembership.objects.filter(store=store, user=owner, role="owner", status="active").exists())
        domain = StoreDomain.objects.get(store=store, hostname=preview.PREVIEW_DOMAIN)
        self.assertEqual(domain.verification_status, StoreDomain.VerificationStatus.PENDING)
        self.assertTrue(domain.verification_token)
        specialist = User.objects.get(username="specialist")
        self.assertTrue(specialist.groups.filter(name="domain_support_specialist").exists())
        self.assertFalse(OwnerProfile.objects.filter(user=specialist).exists())      # a center-only account: never a merchant identity
        self.assertEqual(details["otp_code"], "123456")
        for url in details["urls"].values():
            self.assertTrue(url.startswith("http://"))
        self.assertIn(store.admin_subdomain, details["urls"]["merchant_domain_page"])
        self.assertIn("storefront", details["urls"])
        self.assertIn(details["storefront_host"], details["urls"]["storefront"])
        from apps.catalog.models import StoreIndustryInstallation
        inst = StoreIndustryInstallation.objects.select_related("industry_template").get(store=store)
        self.assertTrue(inst.industry_template.is_offerable_for_new_installation)
        self.assertIn(inst.industry_template.slug, details["industry_template"])

    def test_it_is_idempotent(self):
        run()
        counts = (User.objects.count(), Store.objects.count(), StoreDomain.objects.count(), StoreMembership.objects.count())
        run()
        self.assertEqual((User.objects.count(), Store.objects.count(), StoreDomain.objects.count(), StoreMembership.objects.count()), counts)

    def test_the_plan_does_not_block_adding_another_domain(self):
        run()
        store = Store.objects.get(name=preview.PREVIEW_STORE_NAME)
        enforcement.enforce_feature(store, DOMAINS_CUSTOM)        # no exception: the demonstration is not blocked by the plan
        from apps.stores.services import domain_verification_service as dvs

        added = dvs.request_custom_domain(store=store, hostname="another-demo.example.com", actor=User.objects.get(username="owner"))
        self.assertEqual(added.domain_type, StoreDomain.DomainType.CUSTOM_DOMAIN)

    def test_a_plan_that_does_not_allow_custom_domains_is_reported_instead_of_a_broken_demo(self):
        with mock.patch.object(enforcement, "enforce_feature", side_effect=enforcement.FeatureNotAvailable("domains.custom")):
            with self.assertRaises(CommandError) as ctx:
                run()
        self.assertIn("RASTISI_DEFAULT_PLAN_CODE=none", str(ctx.exception))

    def test_it_refuses_a_database_that_holds_other_stores(self):
        Store.objects.create(name="A real shop", slug="real-shop", status=Store.Status.ACTIVE)
        with self.assertRaises(CommandError) as ctx:
            run()
        self.assertIn("isolated", str(ctx.exception))
        self.assertFalse(User.objects.filter(username="owner").exists())

    @override_settings(DEBUG=False)
    def test_it_refuses_outside_development_mode(self):
        with self.assertRaises(CommandError):
            run()
        self.assertFalse(User.objects.filter(username="owner").exists())

    def test_it_refuses_a_non_sqlite_database(self):
        with mock.patch.object(preview, "connection", mock.Mock(vendor="postgresql")), self.assertRaises(CommandError):
            run()
        self.assertFalse(User.objects.filter(username="owner").exists())

    def test_the_text_output_names_every_address_the_owner_needs(self):
        text = run()
        for needle in ("PREVIEW READY", "owner", "specialist", "login:", "merchant_domain_page:", "platform_domain_center:", preview.PREVIEW_DOMAIN):
            self.assertIn(needle, text)


@override_settings(DEBUG=True, RASTISI_DEFAULT_PLAN_CODE="none", RASTISI_DEV_OTP_CODE="123456")
class PreviewPagesTests(TestCase):
    def setUp(self):
        run()
        self.store = Store.objects.get(name=preview.PREVIEW_STORE_NAME)
        self.domain = StoreDomain.objects.get(store=self.store, hostname=preview.PREVIEW_DOMAIN)
        self.admin_host = f"{self.store.admin_subdomain}.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"
        override = override_settings(ALLOWED_HOSTS=[self.admin_host, PLATFORM_HOST, "testserver"])
        override.enable()
        self.addCleanup(override.disable)

    def test_the_owner_sees_the_wizard_with_the_ownership_record_of_the_demo_domain(self):
        client = Client()
        client.force_login(User.objects.get(username="owner"))
        response = client.get("/admin-portal/settings/?section=domain", HTTP_HOST=self.admin_host)
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn(preview.PREVIEW_DOMAIN, html)
        self.assertIn(f"rastisi-verify={self.domain.verification_token}", html)
        self.assertIn('data-testid="domain-wizard"', html)

    def test_the_owner_and_the_specialist_both_open_the_domain_center(self):
        for username in ("owner", "specialist"):
            client = Client()
            client.force_login(User.objects.get(username=username))
            response = client.get("/domain-center/", HTTP_HOST=PLATFORM_HOST)
            self.assertEqual(response.status_code, 200, username)
            self.assertIn("data-testid=\"center-operations\"", response.content.decode())
            self.assertEqual(client.get(f"/domain-center/{self.domain.pk}/", HTTP_HOST=PLATFORM_HOST).status_code, 200)
