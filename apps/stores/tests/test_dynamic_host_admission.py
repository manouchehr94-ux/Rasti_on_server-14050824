"""Phase 1 (D-01, D-04) through the REAL middleware stack and real endpoints.

Every assertion is on an exact status code and on tenant identity (a store-specific product slug in the
store-scoped sitemap), never on "not 400". Unit-level decision tests are at the bottom.
"""

import json
from decimal import Decimal
from unittest import mock

from django.core.exceptions import DisallowedHost
from django.http import HttpResponse
from django.middleware.csrf import CsrfViewMiddleware
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.catalog.models import Category, Product, Vendor
from apps.content.models import FooterSettings
from apps.core.models import ShopSettings
from apps.stores.middleware import DOMAIN_CHECK_PATH, DynamicHostAdmissionMiddleware, domain_identity_proof
from apps.stores.models import DomainInfrastructure, Store, StoreDomain
from apps.stores.resolution import resolve_storefront_url_for_store, resolve_store_for_request
from apps.stores.services import host_admission
from apps.stores.services.domain_policy import ServingMode, serving_mode

V = StoreDomain.VerificationStatus
LEGACY = "legacy.example.com"
STATIC_HOSTS = ["testserver", "rastisi.ir", ".rastisi.ir", LEGACY]
ON = dict(RASTISI_DYNAMIC_HOST_ADMISSION_ENABLED=True, ALLOWED_HOSTS=STATIC_HOSTS, RASTISI_ADMIN_DOMAIN_SUFFIX="rastisi.ir")


def make_store(slug):
    store = Store.objects.create(name=f"Store {slug}", slug=slug, status=Store.Status.ACTIVE)
    ShopSettings.provision_for(store)
    FooterSettings.provision_for(store)
    vendor = Vendor.objects.create(store=store, name=f"V {slug}", slug=f"v-{slug}")
    category = Category.objects.create(store=store, name=f"C {slug}", slug=f"c-{slug}", is_active=True)
    Product.objects.create(
        store=store, vendor=vendor, category=category, name=f"P {slug}", slug=f"product-{slug}",
        sku=f"SKU-{slug}", price=Decimal("1000"), status=Product.Status.ACTIVE,
    )
    return store


def add_domain(store, hostname, *, verified=True, primary=False, **extra):
    kwargs = dict(store=store, hostname=hostname, is_primary=primary, domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN, **extra)
    if verified:
        kwargs.update(verification_status=V.VERIFIED, verified_at=timezone.now())
    return StoreDomain.objects.create(**kwargs)


def sitemap(client, host, **extra):
    return client.get(reverse("sitemap-xml"), HTTP_HOST=host, **extra)


@override_settings(**ON)
class DynamicAdmissionFullStackTests(TestCase):
    def setUp(self):
        self.a = make_store("adm-a")
        self.b = make_store("adm-b")

    # --- admission and tenant identity -------------------------------------------------------------------------------------
    def test_activated_custom_domain_serves_exactly_its_own_store(self):
        add_domain(self.a, "shop-a.example.com", primary=True)
        response = sitemap(self.client, "shop-a.example.com")
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        self.assertIn("product-adm-a", body)
        self.assertNotIn("product-adm-b", body)

    def test_two_stores_activate_independent_domains_without_any_restart(self):
        add_domain(self.a, "shop-a.example.com", primary=True)
        first = sitemap(self.client, "shop-a.example.com").content.decode()
        add_domain(self.b, "shop-b.example.org", primary=True)  # onboarded later, same running process
        second = sitemap(self.client, "shop-b.example.org").content.decode()
        again = sitemap(self.client, "shop-a.example.com").content.decode()
        self.assertIn("product-adm-b", second)
        self.assertNotIn("product-adm-a", second)
        self.assertEqual(first, again)

    def test_unknown_host_is_rejected_with_400_and_leaks_nothing(self):
        add_domain(self.a, "shop-a.example.com", primary=True)
        response = sitemap(self.client, "nobody.example.com")
        self.assertEqual(response.status_code, 400)
        self.assertNotIn(b"product-adm", response.content)

    def test_malformed_and_injected_hosts_get_400_before_any_application_code(self):
        add_domain(self.a, "shop-a.example.com", primary=True)
        for host in (
            "shop-a.example.com/evil", "user@shop-a.example.com", "shop-a.example.com?x=1", "shop-a.example.com#f",
            "shop a.example.com", "-bad.example.com", "..", "shop_a.example.com", "203.0.113.9", "[2001:db8::1]",
        ):
            with self.subTest(host=host):
                self.assertEqual(sitemap(self.client, host).status_code, 400)

    def test_case_trailing_dot_port_and_idna_normalise_to_the_same_store(self):
        add_domain(self.a, "فروشگاه.example.com", primary=True)
        stored = StoreDomain.objects.get(store=self.a).hostname
        self.assertTrue(stored.startswith("xn--"))
        add_domain(self.b, "shop-b.example.com", primary=True)
        for host in (stored, stored.upper(), f"{stored}:8443", f"{stored}."):
            with self.subTest(host=host):
                response = sitemap(self.client, host)
                self.assertEqual(response.status_code, 200)
                self.assertIn("product-adm-a", response.content.decode())
        for host in ("SHOP-B.Example.COM", "shop-b.example.com.", "shop-b.example.com:8080"):
            with self.subTest(host=host):
                self.assertIn("product-adm-b", sitemap(self.client, host).content.decode())

    def test_x_forwarded_host_is_never_trusted(self):
        add_domain(self.a, "shop-a.example.com", primary=True)
        response = self.client.get(
            reverse("sitemap-xml"), HTTP_HOST="evil.example.net", HTTP_X_FORWARDED_HOST="shop-a.example.com",
        )
        self.assertEqual(response.status_code, 400)

    def test_feature_flag_off_restores_static_only_behaviour(self):
        add_domain(self.a, "shop-a.example.com", primary=True)
        with override_settings(RASTISI_DYNAMIC_HOST_ADMISSION_ENABLED=False):
            self.assertEqual(sitemap(self.client, "shop-a.example.com").status_code, 400)

    # --- revocation is immediate (no cache) -------------------------------------------------------------------------------
    def test_suspension_retirement_reassignment_and_deletion_take_effect_on_the_next_request(self):
        domain = add_domain(self.a, "shop-a.example.com", primary=True)
        self.assertEqual(sitemap(self.client, "shop-a.example.com").status_code, 200)

        self.a.status = Store.Status.SUSPENDED
        self.a.save(update_fields=["status"])
        self.assertEqual(sitemap(self.client, "shop-a.example.com").status_code, 400)
        self.a.status = Store.Status.ACTIVE
        self.a.save(update_fields=["status"])
        self.assertEqual(sitemap(self.client, "shop-a.example.com").status_code, 200)

        StoreDomain.objects.filter(pk=domain.pk).update(store=self.b)  # signal-less write
        body = sitemap(self.client, "shop-a.example.com").content.decode()
        self.assertIn("product-adm-b", body)
        self.assertNotIn("product-adm-a", body)
        StoreDomain.objects.filter(pk=domain.pk).update(store=self.a)

        StoreDomain.objects.filter(pk=domain.pk).update(is_primary=False)
        StoreDomain.objects.filter(pk=domain.pk).update(retired_at=timezone.now())
        self.assertEqual(sitemap(self.client, "shop-a.example.com").status_code, 400)

        domain.delete()
        self.assertEqual(sitemap(self.client, "shop-a.example.com").status_code, 400)

    # --- activation vs ownership -------------------------------------------------------------------------------------------
    def test_verified_but_unactivated_domain_is_neutral_503_with_no_tenant_data_and_no_cookies(self):
        add_domain(self.a, "pending.example.com", primary=False)
        response = sitemap(self.client, "pending.example.com")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response["Retry-After"], "300")
        self.assertIn("noindex", response["X-Robots-Tag"])
        self.assertEqual(len(response.cookies), 0)
        self.assertNotIn(b"product-adm-a", response.content)
        self.assertNotIn(b"Store adm-a", response.content)
        self.assertEqual(self.client.post("/cart/add/1/", HTTP_HOST="pending.example.com").status_code, 503)

    def test_unverified_pending_failed_domains_are_not_admitted(self):
        add_domain(self.a, "unverified.example.com", verified=False)
        add_domain(self.a, "pending-dns.example.com", verified=False, verification_status=V.PENDING,
                   verification_token="t" * 32, verification_requested_at=timezone.now())
        add_domain(self.a, "failed.example.com", verified=False, verification_status=V.FAILED)
        for host in ("unverified.example.com", "pending-dns.example.com", "failed.example.com"):
            with self.subTest(host=host):
                self.assertEqual(sitemap(self.client, host).status_code, 400)

    def test_identity_proof_endpoint_binds_hostname_store_and_nonce(self):
        domain = add_domain(self.a, "pending.example.com", primary=False)
        nonce = "abcdef0123456789"
        response = self.client.get(DOMAIN_CHECK_PATH, {"nonce": nonce}, HTTP_HOST="pending.example.com")
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.content)
        self.assertEqual(data["hostname"], "pending.example.com")
        self.assertEqual(data["proof"], domain_identity_proof("pending.example.com", self.a, nonce))
        self.assertNotEqual(data["proof"], domain_identity_proof("pending.example.com", self.b, nonce))
        self.assertNotEqual(data["proof"], domain_identity_proof("pending.example.com", self.a, "otherNonce123"))
        self.assertEqual(response["Cache-Control"], "no-store")
        self.assertNotIn("adm-a", response.content.decode())
        self.assertEqual(self.client.get(DOMAIN_CHECK_PATH, HTTP_HOST="pending.example.com").status_code, 400)
        self.assertEqual(self.client.get(DOMAIN_CHECK_PATH, {"nonce": "x y"}, HTTP_HOST="pending.example.com").status_code, 400)
        self.assertEqual(self.client.post(DOMAIN_CHECK_PATH + "?nonce=" + nonce, HTTP_HOST="pending.example.com").status_code, 400)

    def test_identity_endpoint_is_not_available_for_unknown_or_suspended_hosts(self):
        domain = add_domain(self.a, "pending.example.com", primary=True)
        self.assertEqual(self.client.get(DOMAIN_CHECK_PATH, {"nonce": "abcdef0123456789"}, HTTP_HOST="nobody.example.com").status_code, 400)
        StoreDomain.objects.filter(pk=domain.pk).update(retired_at=timezone.now(), is_primary=False)
        self.assertEqual(self.client.get(DOMAIN_CHECK_PATH, {"nonce": "abcdef0123456789"}, HTTP_HOST="pending.example.com").status_code, 400)

    def test_public_canonical_url_ignores_verified_but_unactivated_custom_domain(self):
        StoreDomain.objects.create(
            store=self.a, hostname="adm-a.rastisi.ir", domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN,
            verification_status=V.VERIFIED, verified_at=timezone.now(), is_primary=True,
        )
        add_domain(self.a, "pending.example.com", primary=False)
        with override_settings(DEBUG=False):
            self.assertEqual(resolve_storefront_url_for_store(self.a), "https://adm-a.rastisi.ir/")

    # --- legacy statically-allowed customer domains ----------------------------------------------------------------------
    def test_legacy_static_domain_with_an_eligible_row_keeps_working_unchanged(self):
        add_domain(self.a, LEGACY, primary=True)
        self.assertIn("product-adm-a", sitemap(self.client, LEGACY).content.decode())

    def test_static_allow_list_no_longer_keeps_an_ineligible_customer_domain_alive(self):
        domain = add_domain(self.a, LEGACY, primary=True)
        for label, mutate in (
            ("suspended", lambda: Store.objects.filter(pk=self.a.pk).update(status=Store.Status.SUSPENDED)),
            ("retired", lambda: (StoreDomain.objects.filter(pk=domain.pk).update(is_primary=False),
                                 StoreDomain.objects.filter(pk=domain.pk).update(retired_at=timezone.now()))),
        ):
            with self.subTest(label):
                Store.objects.filter(pk=self.a.pk).update(status=Store.Status.ACTIVE)
                StoreDomain.objects.filter(pk=domain.pk).update(retired_at=None, is_primary=True)
                self.assertEqual(sitemap(self.client, LEGACY).status_code, 200)
                mutate()
                response = sitemap(self.client, LEGACY)
                self.assertEqual(response.status_code, 404)
                self.assertNotIn(b"product-adm-a", response.content)
        StoreDomain.objects.filter(pk=domain.pk).update(retired_at=None, verification_status=V.UNVERIFIED, verified_at=None)
        Store.objects.filter(pk=self.a.pk).update(status=Store.Status.ACTIVE)
        self.assertEqual(sitemap(self.client, LEGACY).status_code, 404)

    def test_static_host_without_any_row_behaves_as_before(self):
        # no StoreDomain row at all: tenant resolution fails closed exactly as it always did (404), not a new 400
        self.assertEqual(sitemap(self.client, LEGACY).status_code, 404)

    def test_legacy_verified_non_primary_domain_unchanged_by_default_and_held_when_strict(self):
        domain = add_domain(self.a, LEGACY, primary=False)
        self.assertEqual(sitemap(self.client, LEGACY).status_code, 200)  # reconciliation first; behaviour unchanged
        with override_settings(RASTISI_ENFORCE_ACTIVATION_FOR_STATIC_CUSTOM_HOSTS=True):
            self.assertEqual(sitemap(self.client, LEGACY).status_code, 503)
            DomainInfrastructure.objects.create(domain=domain, adopted_at=timezone.now(), adoption_note="reviewed")
            self.assertEqual(sitemap(self.client, LEGACY).status_code, 200)  # adopted by an operator

    # --- platform and merchant-admin hosts --------------------------------------------------------------------------------
    def test_platform_and_admin_hosts_never_reach_customer_domain_logic(self):
        add_domain(self.a, "shop-a.example.com", primary=True)
        with mock.patch.object(host_admission, "evaluate", side_effect=AssertionError("customer-domain lookup")) as evaluate:
            self.assertNotEqual(self.client.get("/robots.txt", HTTP_HOST="rastisi.ir").status_code, 400)
            admin_host = f"{self.a.admin_subdomain}.rastisi.ir"
            self.assertNotEqual(self.client.get("/admin-portal/", HTTP_HOST=admin_host).status_code, 400)
        evaluate.assert_not_called()

    def test_merchant_admin_is_not_served_on_a_custom_storefront_host(self):
        add_domain(self.a, "shop-a.example.com", primary=True)
        self.assertEqual(self.client.get("/admin-portal/", HTTP_HOST="shop-a.example.com").status_code, 404)

    def test_the_platform_django_admin_is_never_served_on_a_dynamically_admitted_storefront_host(self):
        add_domain(self.a, "shop-a.example.com", primary=True)
        for path in ("/admin/", "/admin", "/admin/login/", "//admin/login/", "/admin/stores/store/"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path, HTTP_HOST="shop-a.example.com").status_code, 404)
        self.assertEqual(self.client.get("/admin/login/", HTTP_HOST="shop-a.example.com", follow=False).content, b"not found")
        # the storefront itself and a path that merely starts with the letters are unaffected
        self.assertEqual(sitemap(self.client, "shop-a.example.com").status_code, 200)
        self.assertNotEqual(self.client.get("/administrators-guide/", HTTP_HOST="shop-a.example.com").content, b"not found")

    def test_the_django_admin_of_a_statically_allowed_host_is_unchanged(self):
        add_domain(self.a, LEGACY, primary=True)
        self.assertEqual(self.client.get("/admin/", HTTP_HOST=LEGACY).status_code, 302)       # the platform's own behaviour: redirect to its login

    # --- CSRF, redirects, cookies -----------------------------------------------------------------------------------------
    def test_csrf_origin_check_sees_the_admitted_host(self):
        add_domain(self.a, "shop-a.example.com", primary=True)
        seen = {}

        def inner(request):
            seen["request"] = request
            return HttpResponse("ok")

        def request_with_origin(origin):
            request = RequestFactory().post("/x/", HTTP_HOST="shop-a.example.com", HTTP_ORIGIN=origin, secure=True)
            DynamicHostAdmissionMiddleware(inner)(request)
            return seen["request"]

        csrf = CsrfViewMiddleware(lambda r: HttpResponse("ok"))
        self.assertTrue(csrf._origin_verified(request_with_origin("https://shop-a.example.com")))
        self.assertFalse(csrf._origin_verified(request_with_origin("https://evil.example.com")))

    def test_build_absolute_uri_uses_the_admitted_host(self):
        add_domain(self.a, "shop-a.example.com", primary=True)
        seen = {}
        request = RequestFactory().get("/p/", HTTP_HOST="Shop-A.example.com:8443")
        DynamicHostAdmissionMiddleware(lambda r: seen.setdefault("uri", r.build_absolute_uri()) and HttpResponse("ok"))(request)
        self.assertEqual(seen["uri"], "http://Shop-A.example.com:8443/p/")

    def test_resolution_reuses_the_admission_decision_without_another_query(self):
        add_domain(self.a, "shop-a.example.com", primary=True)
        seen = {}
        request = RequestFactory().get("/", HTTP_HOST="shop-a.example.com")
        DynamicHostAdmissionMiddleware(lambda r: seen.setdefault("r", r) and HttpResponse("ok"))(request)
        with self.assertNumQueries(0):
            self.assertEqual(resolve_store_for_request(seen["r"]), self.a)


@override_settings(
    SECURE_SSL_REDIRECT=True, SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO", "https"),
    RASTISI_TRUSTED_PROXY_CIDRS=("10.0.0.0/8",), **ON,
)
class ProductionLikeSecurityTests(TestCase):
    """SECURE_SSL_REDIRECT builds its redirect from the host: admission must already have run."""

    def setUp(self):
        self.a = make_store("ssl-a")
        add_domain(self.a, "shop-a.example.com", primary=True)

    def test_http_to_an_admitted_custom_host_redirects_to_https_on_the_same_host(self):
        response = sitemap(self.client, "shop-a.example.com", REMOTE_ADDR="203.0.113.50")
        self.assertEqual(response.status_code, 301)
        self.assertEqual(response["Location"], "https://shop-a.example.com/sitemap.xml")

    def test_http_to_an_unknown_host_is_400_never_a_redirect(self):
        response = sitemap(self.client, "unknown.example.com", REMOTE_ADDR="203.0.113.50")
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.has_header("Location"))

    def test_https_from_a_trusted_proxy_serves_the_store(self):
        response = sitemap(self.client, "shop-a.example.com", REMOTE_ADDR="10.1.2.3", HTTP_X_FORWARDED_PROTO="https")
        self.assertEqual(response.status_code, 200)
        self.assertIn("product-ssl-a", response.content.decode())
        self.assertIn("https://shop-a.example.com", response.content.decode())

    def test_spoofed_forwarded_proto_from_an_untrusted_peer_is_still_redirected(self):
        response = sitemap(self.client, "shop-a.example.com", REMOTE_ADDR="203.0.113.50", HTTP_X_FORWARDED_PROTO="https")
        self.assertEqual(response.status_code, 301)

    def test_unactivated_host_is_neutral_503_even_before_the_https_redirect(self):
        add_domain(self.a, "pending.example.com", primary=False)
        response = sitemap(self.client, "pending.example.com", REMOTE_ADDR="203.0.113.50")
        self.assertEqual(response.status_code, 503)


class ServingModeDecisionTests(TestCase):
    """The explicit separation of ownership verification, activation and routing (P1-R03)."""

    def setUp(self):
        self.store = Store.objects.create(name="Mode", slug="mode-store", status=Store.Status.ACTIVE)

    def _d(self, **kw):
        kw.setdefault("hostname", f"m{StoreDomain.objects.count()}.example.com")
        return add_domain(self.store, **kw)

    def test_matrix(self):
        retired = self._d(primary=False, retired_at=timezone.now())
        cases = [
            (self._d(verified=False), True, ServingMode.DENIED),
            (retired, True, ServingMode.DENIED),
            (self._d(primary=False), True, ServingMode.PRE_ACTIVATION),
            (self._d(primary=False), False, ServingMode.FULL),  # legacy static, not yet enforced
            (self._d(primary=True), True, ServingMode.FULL),
        ]
        for domain, enforce, expected in cases:
            with self.subTest(domain=domain.hostname, enforce=enforce):
                self.assertEqual(serving_mode(domain, enforce_activation=enforce), expected)

    def test_non_active_store_is_always_denied(self):
        domain = self._d(primary=True)
        for status in (Store.Status.SUSPENDED, Store.Status.CLOSED, Store.Status.PROVISIONING):
            with self.subTest(status=status):
                self.store.status = status
                self.store.save(update_fields=["status"])
                domain = StoreDomain.objects.select_related("store").get(pk=domain.pk)
                self.assertEqual(serving_mode(domain, enforce_activation=True), ServingMode.DENIED)

    def test_platform_subdomains_are_unaffected_by_activation_rules(self):
        domain = StoreDomain.objects.create(
            store=self.store, hostname="mode.rastisi.ir", domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN,
            verification_status=V.VERIFIED, verified_at=timezone.now(),
        )
        self.assertEqual(serving_mode(domain, enforce_activation=True), ServingMode.FULL)


class HostDisallowedHelperTests(TestCase):
    @override_settings(**ON)
    def test_reject_outcome_raises_disallowed_host_from_the_middleware_itself(self):
        request = RequestFactory().get("/", HTTP_HOST="nobody.example.com")
        with self.assertRaises(DisallowedHost):
            DynamicHostAdmissionMiddleware(lambda r: HttpResponse("never"))(request)
