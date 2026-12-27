"""Commercial storefront acceptance on a CUSTOM DOMAIN, through the whole production request path.

Environment (the same one as ``test_domain_e2e_pebble``): the Django application (live server, real middleware stack, real services), the
real spool and edge agent, the REAL Certbot against Pebble (a real ACME server), and a REAL Nginx that terminates TLS with the issued
certificate and proxies to the application. The client in this module is a small browser stand-in: TLS with SNI and chain verification
against Pebble's root, a cookie jar that honours ``Set-Cookie`` (including ``Secure``), HTMX request headers, and explicit control of the
``Origin`` and ``Referer`` headers.

The application is configured like production for the parts that matter on a custom domain: ``Secure`` session and CSRF cookies,
``SECURE_PROXY_SSL_HEADER`` honoured only from a trusted proxy peer (Nginx on loopback), dynamic host admission on, and
``PAYMENTS_SIMULATION_ENABLED`` on for the synthetic payment (the project's own no-money path). The real-gateway path uses the repository's
approved test integration: the Zibal adapter with its two HTTP calls replaced at the adapter boundary, exactly as ``test_callback_integration``
does. No real financial transaction is possible here.

What is NOT real, and is listed in ``docs/domains/ACCEPTANCE_MATRIX.md``: DNS (Pebble's mock resolver), the SMS transport, the CA (Pebble), the
payment provider itself (its authorization of a merchant account and callback domain), and the Nginx application snippet (production serves
``/static/`` and ``/media/`` from Nginx; here the application serves them behind the same proxy).

The journey is one test method (the database is flushed between test methods of a live-server test) split into named steps. Each step runs
in a ``subTest`` so one failure does not hide the others.
"""

import http.client
import io
import os
import re
import socket
import ssl
import unittest
import urllib.parse
from decimal import Decimal
from http.cookies import SimpleCookie
from types import SimpleNamespace
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import Client
from django.utils import timezone
from PIL import Image

from apps.cart.models import Cart
from apps.catalog.models import Category, MerchantCollection, MerchantCollectionItem, Product, Vendor
from apps.catalog.services.product_image_service import add_product_image
from apps.content.models import FooterSettings
from apps.core.models import ShopSettings
from apps.customers.models import Customer
from apps.orders.encryption import reset_fernet
from apps.orders.models import Order, PaymentAttempt, PaymentGateway, PaymentGatewayConfig, ShippingMethod, Transaction
from apps.portal.models import OwnerProfile
from apps.sms.models import SmsBalance, SmsTemplate
from apps.stores.models import DomainInfrastructure, DomainOperation, Store, StoreDomain, StoreMembership
from apps.stores.services import domain_center_service as center
from apps.stores.services import domain_provisioning_service as provisioning
from apps.stores.tests_edge.domain_e2e_pebble import PebbleEdgeBase
from apps.stores.tests_edge.edge_agent_acme import PEBBLE_OK, PEBBLE_SKIP_REASON, agent_mod
from apps.stores.tests_edge.edge_agent_integration import EDGE_ENV_OK

V = StoreDomain.VerificationStatus
HOST_A = "shop.acme-store-a.com"      # not a reserved test TLD: the SEO policy treats those as non-public
HOST_B = "shop.acme-store-b.com"
PANEL_A = f"sfa-panel.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"       # the merchant's admin host
PLATFORM_A = f"sfa-shop.{settings.RASTISI_ADMIN_DOMAIN_SUFFIX}"     # the store's public address on the platform (differs from the admin host, as in production)
OTP = "123456"
PASSWORD = "test-sfa-fixture-pass"  # synthetic test fixture
ADDRESS = {
    "receiver_name": "Buyer Alpha", "phone": "09121110001", "province": "Tehran", "city": "Tehran",
    "postal_code": "1415873920", "full_address": "Valiasr Street, No. 1", "note": "",
}


class Reply:
    def __init__(self, status, headers, body, set_cookies):
        self.status, self.headers, self.body, self.set_cookies = status, headers, body, set_cookies

    def header(self, name, default=""):
        return self.headers.get(name.lower(), default)

    @property
    def location(self):
        return self.header("location")


class Shopper:
    """A browser stand-in talking TLS to the edge. ``host`` is both the SNI name and the Host header."""

    def __init__(self, test, host):
        self.test, self.host = test, host
        self.cookies: dict[str, str] = {}
        self.cookie_log: list[dict] = []           # every Set-Cookie ever received: name, value, attributes

    # -- transport ------------------------------------------------------------------------------------------------------------
    def request(self, method, path, data=None, *, htmx=False, csrf=True, origin="auto", referer="auto", extra=None):
        context = ssl.create_default_context(cafile=str(self.test.root_pem))
        raw = socket.create_connection(("127.0.0.1", self.test.https_port), timeout=30)
        conn = http.client.HTTPSConnection("127.0.0.1", self.test.https_port, timeout=30, context=context)
        try:
            conn.sock = context.wrap_socket(raw, server_hostname=self.host)       # verifies the chain AND the host name
            headers = {"Host": self.host, "Connection": "close", "Accept": "text/html,*/*"}
            if self.cookies:
                headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
            if htmx:
                headers["HX-Request"] = "true"
            body = None
            if method == "POST":
                body = urllib.parse.urlencode(data or {}).encode()
                headers["Content-Type"] = "application/x-www-form-urlencoded"
                if csrf and "csrftoken" in self.cookies:
                    headers["X-CSRFToken"] = self.cookies["csrftoken"]
                headers["Origin"] = f"https://{self.host}" if origin == "auto" else origin
                headers["Referer"] = f"https://{self.host}/" if referer == "auto" else referer
            headers.update(extra or {})
            conn.request(method, path, body=body, headers=headers)
            response = conn.getresponse()
            payload = response.read().decode("utf-8", "replace")
            lowered = {}
            for key, value in response.getheaders():
                lowered[key.lower()] = value
            raw_cookies = response.msg.get_all("Set-Cookie") or []
        finally:
            conn.close()
        self._absorb(raw_cookies)
        return Reply(response.status, lowered, payload, raw_cookies)

    def get(self, path, **kw):
        return self.request("GET", path, **kw)

    def post(self, path, data=None, **kw):
        return self.request("POST", path, data, **kw)

    def _absorb(self, raw_cookies):
        for line in raw_cookies:
            jar = SimpleCookie()
            jar.load(line)
            for name, morsel in jar.items():
                attrs = {key: morsel[key] for key in ("domain", "path", "secure", "httponly", "samesite", "max-age", "expires")}
                self.cookie_log.append({"name": name, "value": morsel.value, "attrs": attrs, "raw": line})
                if morsel["max-age"] == "0" or morsel.value == "":
                    self.cookies.pop(name, None)
                else:
                    self.cookies[name] = morsel.value

    # -- conveniences ---------------------------------------------------------------------------------------------------------
    def path_of(self, reply):
        """The path of a redirect that stays on THIS host; a redirect to any other host fails the test."""
        parts = urllib.parse.urlsplit(reply.location)
        self.test.assertIn(parts.netloc, ("", self.host), f"redirect leaves the storefront host: {reply.location}")
        return parts.path + (f"?{parts.query}" if parts.query else "")

    def fetch_following(self, path, hops=6):
        reply = self.get(path)
        for _ in range(hops):
            if reply.status not in (301, 302):
                break
            reply = self.get(self.path_of(reply))
        return reply


def png_upload(color="#336699", name="product.png"):
    buffer = io.BytesIO()
    Image.new("RGB", (480, 480), color).save(buffer, format="PNG")
    return SimpleUploadedFile(name, buffer.getvalue(), content_type="image/png")


def internal_links(html):
    found = []
    for value in re.findall(r'(?:href|action)="([^"]+)"', html):
        value = value.split("#")[0].strip()
        if not value.startswith("/") or value.startswith("//"):
            continue
        if value.startswith(("/admin-portal", "/account/logout", "/static/", "/media/", "/cart/add", "/cart/items")):
            continue
        if value not in found:
            found.append(value)
    return found


def absolute_hosts(html):
    return set(re.findall(r"https?://([A-Za-z0-9.-]+)", html))


@unittest.skipUnless(PEBBLE_OK and EDGE_ENV_OK, PEBBLE_SKIP_REASON)
class CustomDomainStorefrontAcceptanceTests(PebbleEdgeBase):
    EXTRA_DNS_HOSTS = (HOST_A, HOST_B)
    CUSTOM_HOST = HOST_A
    PANEL = PANEL_A
    EXTRA_ALLOWED_HOSTS = (PLATFORM_A,)

    @classmethod
    def extra_settings(cls) -> dict:
        return dict(
            SESSION_COOKIE_SECURE=True, CSRF_COOKIE_SECURE=True,
            SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO", "https"), RASTISI_TRUSTED_PROXY_CIDRS=("127.0.0.0/8",),
            PAYMENTS_SIMULATION_ENABLED=True, MEDIA_ROOT=os.path.join(cls.tmp, "media"),
        )

    # ==================================================================================================================
    # the world: two tenants, each with its own catalogue, collection, image, shipping and payment methods
    # ==================================================================================================================
    def make_shop(self, key, label):
        store = Store.objects.create(name=f"Shop {label}", slug=f"sf-{key}", status=Store.Status.ACTIVE)
        ShopSettings.provision_for(store)
        FooterSettings.provision_for(store)
        SmsBalance.objects.update_or_create(store=store, defaults={"credits": 1000})
        vendor = Vendor.objects.create(store=store, name=f"Vendor {label}", slug=f"vendor-{key}")
        main = Category.objects.create(store=store, name=f"Lighting {label}", slug=f"lighting-{key}", is_active=True)
        other = Category.objects.create(store=store, name=f"Seating {label}", slug=f"seating-{key}", is_active=True)

        def product(slug, name, price, category, **extra):
            return Product.objects.create(store=store, vendor=vendor, category=category, name=name, slug=slug, sku=f"{slug}-{key}".upper()[:40],
                                          price=Decimal(price), stock=50, status=extra.pop("status", Product.Status.ACTIVE), **extra)

        shop = SimpleNamespace(store=store, key=key, label=label, main=main, other=other)
        names = {"a": ("Alpha Lamp", "Beta Chair"), "b": ("Zeta Vase", "Eta Table")}[key]
        shop.p_main = product(f"{names[0].lower().replace(' ', '-')}-{key}", f"{names[0]} {label}", "250000", main)
        shop.p_other = product(f"{names[1].lower().replace(' ', '-')}-{key}", f"{names[1]} {label}", "120000", other)
        shop.p_draft = product(f"draft-hidden-{key}", f"Draft Hidden {label}", "99000", main, status=Product.Status.DRAFT)
        shop.p_shared = product("shared-item", f"Shared Item {label}", "1000" if key == "a" else "2000", main)
        shop.image = add_product_image(shop.p_main, png_upload("#336699" if key == "a" else "#993366"), alt=f"image of {names[0]} {label}")
        shop.collection = MerchantCollection.objects.create(store=store, name=f"Featured {label}", slug=f"featured-{key}", is_active=True)
        for order, item in enumerate((shop.p_main, shop.p_other)):
            MerchantCollectionItem.objects.create(collection=shop.collection, product=item, order=order)
        shop.shipping = ShippingMethod.objects.create(store=store, name=f"Post {label}", slug=f"post-{key}", cost=Decimal("0"))
        shop.gw_sim = PaymentGateway.objects.create(store=store, name=f"Simulated card {label}", slug=f"sim-card-{key}")
        shop.gw_zibal = PaymentGateway.objects.create(store=store, name=f"Zibal {label}", slug="zibal")
        return shop

    def build_world(self):
        User = get_user_model()
        reset_fernet()
        self.addCleanup(reset_fernet)
        SmsTemplate.ensure_defaults()
        self.a, self.b = self.make_shop("a", "A"), self.make_shop("b", "B")
        store = self.a.store
        store.admin_subdomain = PANEL_A.split(".")[0]
        store.save(update_fields=["admin_subdomain"])
        self.owner = User.objects.create_user("sf-owner", password="x", is_staff=True)
        OwnerProfile.objects.create(user=self.owner, full_name="Owner A", phone="09120000077")
        StoreMembership.objects.create(store=store, user=self.owner, role=StoreMembership.Role.OWNER,
                                       status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now())
        self.platform = StoreDomain.objects.create(store=store, hostname=PLATFORM_A, is_primary=True, domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN,
                                                   verification_status=V.VERIFIED, verified_at=timezone.now())
        now = timezone.now()
        common = dict(domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN, verification_status=V.VERIFIED, verified_at=now,
                      routing_status=StoreDomain.RoutingStatus.CONNECTED, routing_checked_at=now)
        self.dom_a = StoreDomain.objects.create(store=store, hostname=HOST_A, **common)
        self.dom_b = StoreDomain.objects.create(store=self.b.store, hostname=HOST_B, **common)
        call_command("setup_domain_center_roles", stdout=io.StringIO())
        self.ops = User.objects.create_user("sf-ops", password="x", is_staff=True)
        self.ops.groups.add(Group.objects.get(name="domain_ops_admin"))
        self.agent = agent_mod.Agent(self.cfg)          # the REAL agent: real nginx, real certbot, real openssl

    # ==================================================================================================================
    # the journey
    # ==================================================================================================================
    def test_the_storefront_works_end_to_end_on_a_custom_domain(self):
        self.build_world()
        steps = (
            self.step_01_certificates_are_issued_and_the_edge_is_neutral_before_activation,
            self.step_02_the_owner_activates_the_domain_on_the_panel,
            self.step_03_homepage_navigation_and_no_leak_of_other_hosts,
            self.step_04_catalogue_categories_collections_search_and_visibility,
            self.step_05_images_media_and_static_assets_through_the_edge,
            self.step_06_canonical_urls_sitemap_and_robots,
            self.step_07_cookies_and_csrf,
            self.step_08_registration_login_and_logout,
            self.step_09_cart_and_checkout_with_the_synthetic_payment,
            self.step_10_a_guest_checkout_and_a_failed_synthetic_payment,
            self.step_11_gateway_payment_with_callback_urls_on_the_custom_host,
            self.step_12_customer_accounts_and_order_isolation,
            self.step_13_tenant_isolation,
            self.step_14_merchant_administration_is_independent_of_the_custom_domain,
            self.step_15_suspension_restoration_and_disconnection,
        )
        for step in steps:
            with self.subTest(step=step.__name__):
                step()

    # -- 01 ---------------------------------------------------------------------------------------------------------------
    def step_01_certificates_are_issued_and_the_edge_is_neutral_before_activation(self):
        ops = {}
        for domain in (self.dom_a, self.dom_b):
            operation, created = provisioning.request_operation(domain=domain, kind=DomainOperation.Kind.PROVISION, actor=self.owner)
            self.assertTrue(created)
            ops[domain.pk] = operation
        self.drive_until(lambda: all(DomainOperation.objects.get(pk=o.pk).status == DomainOperation.Status.SUCCEEDED for o in ops.values()))
        for host, domain in ((HOST_A, self.dom_a), (HOST_B, self.dom_b)):
            infra = DomainInfrastructure.objects.get(domain=domain)
            status, body, fingerprint = self.served(host, "/")
            self.assertEqual(fingerprint, infra.certificate_fingerprint_sha256, f"{host}: the certificate Nginx serves is the one recorded")
            self.assertEqual(status, 503, f"{host}: before activation the storefront must not be served")
            self.assertNotIn(self.a.store.name, body)
        self.assertNotEqual(DomainInfrastructure.objects.get(domain=self.dom_a).certificate_fingerprint_sha256,
                            DomainInfrastructure.objects.get(domain=self.dom_b).certificate_fingerprint_sha256, "one certificate per host")

    # -- 02 ---------------------------------------------------------------------------------------------------------------
    def step_02_the_owner_activates_the_domain_on_the_panel(self):
        from apps.stores.services import domain_verification_service as dvs, netsafe
        policy = netsafe.ProbePolicy(
            resolver=lambda host: ["127.0.0.1"],
            extra_allowed_networks=("127.0.0.1/32",),
            ca_file=str(self.root_pem),
        )
        pinned = netsafe._connect_pinned
        with mock.patch.object(netsafe, "default_policy", return_value=policy), \
                mock.patch.object(netsafe, "_connect_pinned", side_effect=lambda ip, port, timeout: pinned(ip, self.https_port, timeout)), \
                mock.patch.object(dvs, "check_dns_routing", return_value=dvs.DnsRoutingCheck(True, True, (), (), "", "", "")):
            dvs.refresh_custom_domain_readiness(domain=self.dom_a, actor=self.owner)
        self.dom_a.refresh_from_db()
        self.assertTrue(dvs.custom_domain_is_ready_for_activation(self.dom_a))
        panel = Client(HTTP_HOST=PANEL_A)
        panel.force_login(self.owner)
        with mock.patch("apps.portal.services.owner_otp_service.request_otp", lambda **kw: None), \
                mock.patch("apps.portal.services.owner_otp_service.verify_otp", lambda *, phone, purpose, code: code == OTP), \
                mock.patch("apps.portal.services.step_up_service.is_step_up_required", lambda action: True):
            started = panel.post(f"/admin-portal/settings/domain/{self.dom_a.pk}/activate/")
            self.assertEqual(started["Location"], "/admin-portal/settings/domain/activate/confirm/")
            wrong = panel.post("/admin-portal/settings/domain/activate/confirm/", {"code": "000000"})
            self.assertEqual(wrong.status_code, 200, "a wrong code does not activate")
            self.dom_a.refresh_from_db()
            self.assertFalse(self.dom_a.is_primary)
            done = panel.post("/admin-portal/settings/domain/activate/confirm/", {"code": OTP})
            self.assertEqual(done.status_code, 302)
        self.dom_a.refresh_from_db()
        self.assertTrue(self.dom_a.is_primary)
        # tenant B's activation is a fixture of the isolation steps (its own OTP path is covered by the earlier tests)
        StoreDomain.objects.filter(pk=self.dom_b.pk).update(is_primary=True)
        self.shopper = Shopper(self, HOST_A)
        self.assertEqual(self.shopper.get("/robots.txt").status, 200)

    # -- 03 ---------------------------------------------------------------------------------------------------------------
    def step_03_homepage_navigation_and_no_leak_of_other_hosts(self):
        s = Shopper(self, HOST_A)
        home = s.get("/")
        self.assertEqual(home.status, 200)
        self.assertIn("text/html", home.header("content-type"))
        hosts = absolute_hosts(home.body)
        self.assertFalse({PANEL_A, PLATFORM_A, HOST_B} & hosts, f"the storefront links to another tenant or to the panel host: {hosts}")
        links = internal_links(home.body)
        self.assertIn("/products/", links, "the main navigation reaches the product list")
        for must in ("/products/", "/collections/", "/cart/", "/checkout/", "/account/"):
            with self.subTest(page=must):
                reply = s.get(must)
                self.assertEqual(reply.status, 200, must)
                self.assertFalse({PANEL_A, PLATFORM_A, HOST_B} & absolute_hosts(reply.body), must)
        crawled = []
        for link in links[:30]:
            reply = s.get(link)
            self.assertLess(reply.status, 500, f"{link} -> {reply.status}")
            if reply.status in (301, 302):
                s.path_of(reply)                       # stays on this host
            crawled.append((link, reply.status))
        self.assertGreaterEqual(len(crawled), 3, crawled)

    # -- 04 ---------------------------------------------------------------------------------------------------------------
    def step_04_catalogue_categories_collections_search_and_visibility(self):
        s = Shopper(self, HOST_A)
        listing = s.get("/products/")
        self.assertEqual(listing.status, 200)
        for product in (self.a.p_main, self.a.p_other, self.a.p_shared):
            self.assertIn(product.name, listing.body)
        for hidden in (self.a.p_draft, self.b.p_main, self.b.p_shared):
            self.assertNotIn(hidden.name, listing.body, f"{hidden.name} must not be listed on tenant A")
        # category filter
        in_category = s.get(f"/products/?category={self.a.main.slug}")
        self.assertIn(self.a.p_main.name, in_category.body)
        self.assertNotIn(self.a.p_other.name, in_category.body)
        # search, scoped to the tenant
        found = s.get("/products/?q=Alpha")
        self.assertIn(self.a.p_main.name, found.body)
        self.assertNotIn(self.a.p_other.name, found.body)
        self.assertNotIn(self.b.p_main.name, s.get("/products/?q=Zeta").body, "another tenant's product is never found")
        self.assertNotIn(self.a.p_draft.name, s.get("/products/?q=Draft").body)
        # detail pages
        detail = s.get(f"/products/{self.a.p_main.slug}/")
        self.assertEqual(detail.status, 200)
        self.assertIn(self.a.p_main.name, detail.body)
        self.assertEqual(s.get(f"/products/{self.a.p_draft.slug}/").status, 404, "a draft is not public")
        self.assertEqual(s.get(f"/products/{self.b.p_main.slug}/").status, 404, "another tenant's product does not exist here")
        # the same slug in two tenants resolves to each tenant's own product
        self.assertIn(self.a.p_shared.name, s.get("/products/shared-item/").body)
        self.assertIn(self.b.p_shared.name, Shopper(self, HOST_B).get("/products/shared-item/").body)
        # collections
        index = s.get("/collections/")
        self.assertEqual(index.status, 200)
        self.assertIn(self.a.collection.name, index.body)
        self.assertNotIn(self.b.collection.name, index.body)
        inside = s.get(f"/collections/{self.a.collection.slug}/")
        self.assertEqual(inside.status, 200)
        self.assertIn(self.a.p_main.name, inside.body)
        self.assertIn(self.a.p_other.name, inside.body)
        self.assertEqual(s.get(f"/collections/{self.b.collection.slug}/").status, 404)

    # -- 05 ---------------------------------------------------------------------------------------------------------------
    def step_05_images_media_and_static_assets_through_the_edge(self):
        s = Shopper(self, HOST_A)
        detail = s.get(f"/products/{self.a.p_main.slug}/")
        image_url = self.a.image.image.url
        self.assertIn(image_url, detail.body, "the product page references the uploaded image")
        served = s.get(image_url)
        self.assertEqual(served.status, 200)
        self.assertTrue(served.header("content-type").startswith("image/"), served.header("content-type"))
        self.a.image.image.open("rb")
        try:
            expected = self.a.image.image.read()
        finally:
            self.a.image.image.close()
        raw = self._raw_get(HOST_A, image_url)
        self.assertEqual(raw, expected, "the bytes served through Nginx are the uploaded bytes")
        if self.a.image.thumbnail:
            self.assertEqual(s.get(self.a.image.thumbnail.url).status, 200)
        # tenant B's media is served on B's host and is a different file
        b_raw = self._raw_get(HOST_B, self.b.image.image.url)
        self.assertNotEqual(b_raw, expected)
        # static assets referenced by the page
        assets = []
        for value in re.findall(r'(?:href|src)="(/static/[^"?#]+)', detail.body):
            if value not in assets:
                assets.append(value)
        self.assertGreaterEqual(len(assets), 2, "the page references static assets")
        for asset in assets[:8]:
            with self.subTest(asset=asset):
                reply = s.get(asset)
                self.assertEqual(reply.status, 200, asset)
                self.assertTrue(reply.body or reply.header("content-length") not in ("", "0"), asset)

    def _raw_get(self, host, path):
        """Bytes of a binary response through TLS (the Shopper decodes text)."""
        context = ssl.create_default_context(cafile=str(self.root_pem))
        raw = socket.create_connection(("127.0.0.1", self.https_port), timeout=30)
        conn = http.client.HTTPSConnection("127.0.0.1", self.https_port, timeout=30, context=context)
        try:
            conn.sock = context.wrap_socket(raw, server_hostname=host)
            conn.request("GET", path, headers={"Host": host, "Connection": "close"})
            response = conn.getresponse()
            self.assertEqual(response.status, 200, path)
            return response.read()
        finally:
            conn.close()

    # -- 06 ---------------------------------------------------------------------------------------------------------------
    def step_06_canonical_urls_sitemap_and_robots(self):
        s = Shopper(self, HOST_A)
        for path in ("/", "/products/", f"/products/{self.a.p_main.slug}/", f"/collections/{self.a.collection.slug}/"):
            with self.subTest(path=path):
                body = s.get(path).body
                canon = re.findall(r'<link rel="canonical" href="([^"]+)"', body)
                self.assertEqual(canon, [f"https://{HOST_A}{path}"], f"canonical of {path}")
        robots = s.get("/robots.txt")
        self.assertEqual(robots.status, 200)
        lines = robots.body.splitlines()
        self.assertIn(f"Sitemap: https://{HOST_A}/sitemap.xml", lines)
        for private in ("/cart/", "/checkout/", "/account/", "/admin-portal/"):
            self.assertIn(f"Disallow: {private}", lines)
        self.assertNotIn(HOST_B, robots.body)
        sitemap = s.get("/sitemap.xml")
        self.assertEqual(sitemap.status, 200)
        self.assertIn(f"https://{HOST_A}/products/{self.a.p_main.slug}/", sitemap.body)
        self.assertNotIn(self.b.p_main.slug, sitemap.body)
        self.assertNotIn(self.a.p_draft.slug, sitemap.body)
        self.assertNotIn(HOST_B, sitemap.body)
        sitemap_b = Shopper(self, HOST_B).get("/sitemap.xml")
        self.assertIn(f"https://{HOST_B}/products/{self.b.p_main.slug}/", sitemap_b.body)
        self.assertNotIn(self.a.p_main.slug, sitemap_b.body)
        # the platform address of a store whose custom domain is active points to the custom domain (a permanent redirect, same path)
        platform = Client(HTTP_HOST=PLATFORM_A).get(f"/products/{self.a.p_main.slug}/")
        self.assertEqual(platform.status_code, 302)
        self.assertEqual(platform["Location"], f"https://{HOST_A}/products/{self.a.p_main.slug}/")

    # -- 07 ---------------------------------------------------------------------------------------------------------------
    def step_07_cookies_and_csrf(self):
        s = Shopper(self, HOST_A)
        s.get("/")
        self.assertIn("csrftoken", s.cookies, "a page that renders a form issues the CSRF cookie")
        slug = self.a.p_main.slug
        add = lambda **kw: s.post(f"/cart/add/{slug}/", {"quantity": "1"}, htmx=True, **kw)      # noqa: E731
        self.assertEqual(add(csrf=False).status, 403, "no token: refused")
        self.assertEqual(add(origin="https://evil.example", referer="https://evil.example/").status, 403, "a foreign origin: refused")
        self.assertEqual(add(origin=f"https://{PLATFORM_A}", referer=f"https://{PLATFORM_A}/").status, 403, "the platform host is a foreign origin too")
        self.assertEqual(add(origin=f"https://{HOST_B}", referer=f"https://{HOST_B}/").status, 403, "another tenant is a foreign origin")
        self.assertFalse(Cart.objects.filter(items__product=self.a.p_main).exists(), "nothing was added by a refused request")
        accepted = add()
        self.assertEqual(accepted.status, 200)
        self.assertIn("sessionid", s.cookies)
        # every cookie the storefront set is host-only, Secure, and the session cookie is HttpOnly and SameSite
        for entry in s.cookie_log:
            attrs = entry["attrs"]
            with self.subTest(cookie=entry["name"]):
                self.assertEqual(attrs["domain"], "", f"{entry['name']} must be host-only: {entry['raw']}")
                self.assertTrue(attrs["secure"], f"{entry['name']} must be Secure: {entry['raw']}")
                self.assertEqual(attrs["path"], "/")
        session_entries = [e for e in s.cookie_log if e["name"] == "sessionid"]
        self.assertTrue(session_entries and all(e["attrs"]["httponly"] for e in session_entries), "sessionid must be HttpOnly")
        self.assertTrue(all(e["attrs"]["samesite"].lower() == "lax" for e in session_entries), "sessionid must be SameSite=Lax")
        # A browser never carries tenant A's session to tenant B (the cookies are host-only, asserted above), and a separate browser on tenant B
        # has its own, empty cart.
        self.assertNotIn(self.a.p_main.name, Shopper(self, HOST_B).get("/cart/").body)
        self.assertEqual(Cart.objects.filter(items__product__store=self.b.store).count(), 0)
        self.assertIn(self.a.p_main.name, s.get("/cart/").body, "and the cart of the first session is still there")
        # Store-scoped cart isolation: even if a client replays tenant A's session cookie on tenant B's host,
        # tenant B's cart page, totals, and mutations only ever expose products belonging to tenant B.
        replay = Shopper(self, HOST_B)
        replay.cookies.update(s.cookies)
        self.assertNotIn(self.a.p_main.name, replay.get("/cart/").body, "tenant A cart items must never be exposed on tenant B")

    # -- 08 ---------------------------------------------------------------------------------------------------------------
    def step_08_registration_login_and_logout(self):
        s = Shopper(self, HOST_A)
        s.get("/account/")
        self.assertNotIn("Buyer Alpha", s.get("/account/").body, "anonymous: no account page")
        wrong_phone = s.post("/account/signup/", {"full_name": "X", "phone": "123", "password": PASSWORD}, htmx=True)
        self.assertEqual(wrong_phone.status, 200)
        self.assertFalse(Customer.objects.filter(full_name="X").exists(), "an invalid phone number creates nothing")
        signed = s.post("/account/signup/", {"full_name": "Buyer Alpha", "phone": ADDRESS["phone"], "password": PASSWORD}, htmx=True)
        self.assertEqual(signed.status, 200)
        self.assertTrue(Customer.objects.filter(phone=ADDRESS["phone"]).exists())
        self.assertIn("Buyer Alpha", s.get("/account/").body, "registered and logged in")
        before = s.cookies["sessionid"]
        out = s.post("/account/logout/")
        self.assertEqual(out.status, 302)
        self.assertNotIn("Buyer Alpha", s.get("/account/").body, "logged out")
        replay = Shopper(self, HOST_A)
        replay.cookies["sessionid"] = before
        self.assertNotIn("Buyer Alpha", replay.get("/account/").body, "the old session is dead after logout")
        # a wrong password does not log in; the right one does
        s.get("/")
        bad = s.post("/account/login/", {"identifier": ADDRESS["phone"], "password": "wrong-password-1"}, htmx=True)
        self.assertEqual(bad.status, 200)
        self.assertNotIn("Buyer Alpha", s.get("/account/").body)
        good = s.post("/account/login/", {"identifier": ADDRESS["phone"], "password": PASSWORD}, htmx=True)
        self.assertEqual(good.status, 200)
        self.assertIn("Buyer Alpha", s.get("/account/").body)
        self.assertNotEqual(s.cookies["sessionid"], before, "the session key is rotated by a login")
        self.buyer = s

    # -- 09 ---------------------------------------------------------------------------------------------------------------
    def select_methods(self, s, shop, gateway):
        s.get("/checkout/")
        self.assertEqual(s.post(f"/checkout/shipping/{shop.shipping.pk}/", {}, htmx=True).status, 200)
        self.assertEqual(s.post(f"/checkout/payment/{gateway.pk}/", {}, htmx=True).status, 200)

    def pay(self, s, expected_total=None, **address):
        data = {**ADDRESS, **address}
        if expected_total is not None:
            data["expected_total"] = expected_total
        return s.post("/checkout/pay/", data, htmx=True)

    def step_09_cart_and_checkout_with_the_synthetic_payment(self):
        s = self.buyer
        slug = self.a.p_main.slug
        self.assertEqual(s.post(f"/cart/add/{slug}/", {"quantity": "2", "unit_price": "1"}, htmx=True).status, 200)
        item = Cart.objects.get(customer__phone=ADDRESS["phone"]).items.get(product=self.a.p_main)
        self.assertEqual((item.quantity, item.unit_price), (2, Decimal("250000")), "the price comes from the server, never from the request")
        self.assertIn(self.a.p_main.name, s.get("/cart/").body)
        self.assertEqual(s.post(f"/cart/add/{self.a.p_draft.slug}/", {"quantity": "1"}, htmx=True).status, 404, "a draft cannot be bought")
        self.assertEqual(s.post(f"/cart/add/{self.b.p_main.slug}/", {"quantity": "1"}, htmx=True).status, 404, "another tenant's product cannot be bought")
        page = s.get("/checkout/")
        self.assertEqual(page.status, 200)
        self.assertIn(self.a.shipping.name, page.body)
        total = re.search(r'"expected_total":\s*"(\d+)"', page.body)
        self.assertTrue(total, "the checkout page carries the total the customer confirms")
        self.assertGreaterEqual(Decimal(total.group(1)), Decimal("500000"), "two items of 250000 plus nothing negative")
        self.select_methods(s, self.a, self.a.gw_sim)
        orders_before = Order.objects.count()
        stale = self.pay(s, expected_total="1")
        self.assertEqual(stale.status, 200)
        self.assertEqual(stale.header("hx-redirect"), "", "a total the customer did not confirm never becomes an order")
        self.assertEqual(Order.objects.count(), orders_before)
        self.assertTrue(Cart.objects.get(customer__phone=ADDRESS["phone"]).items.exists(), "the cart is kept")
        placed = self.pay(s, expected_total=total.group(1))
        self.assertEqual(placed.status, 200)
        match = re.fullmatch(r"/checkout/order/([^/]+)/start/", placed.header("hx-redirect"))
        self.assertTrue(match, placed.header("hx-redirect"))
        self.order_code = code = match.group(1)
        order = Order.objects.get(code=code)
        self.assertEqual((order.store_id, order.payment_status), (self.a.store.pk, Order.PaymentStatus.PENDING))
        self.assertEqual(order.grand_total, Decimal(total.group(1)), "the order is for exactly the total the customer confirmed")
        # the synthetic payment: start -> success callback -> result, every redirect stays on the custom host
        start = s.get(match.group(0))
        self.assertEqual(start.status, 302)
        callback = s.path_of(start)
        self.assertEqual(callback, f"/checkout/order/{code}/callback/success/")
        result = s.get(callback)
        self.assertEqual(result.status, 302)
        result_page = s.get(s.path_of(result))
        self.assertEqual(result_page.status, 200)
        self.assertIn(code, result_page.body, "the confirmation page names the order")
        order.refresh_from_db()
        self.assertEqual((order.payment_status, order.status), (Order.PaymentStatus.PAID, Order.Status.PROCESSING))
        self.assertEqual(Transaction.objects.filter(order=order, status=Transaction.Status.OK).count(), 1)
        s.get(callback)         # a repeated callback pays nothing twice
        self.assertEqual(Transaction.objects.filter(order=order).count(), 1)
        self.assertFalse(Cart.objects.get(customer__phone=ADDRESS["phone"]).items.exists(), "the cart is empty after the order")

    # -- 10 ---------------------------------------------------------------------------------------------------------------
    def step_10_a_guest_checkout_and_a_failed_synthetic_payment(self):
        g = Shopper(self, HOST_A)
        g.get("/")
        self.assertEqual(g.post(f"/cart/add/{self.a.p_other.slug}/", {"quantity": "1"}, htmx=True).status, 200)
        self.select_methods(g, self.a, self.a.gw_sim)
        guest_phone = "09121110002"
        anonymous_session = g.cookies["sessionid"]
        placed = self.pay(g, phone=guest_phone, receiver_name="Guest Beta")
        self.assertEqual(placed.status, 200)
        match = re.fullmatch(r"/checkout/order/([^/]+)/start/", placed.header("hx-redirect"))
        self.assertTrue(match, placed.header("hx-redirect"))
        self.assertTrue(Customer.objects.filter(phone=guest_phone).exists(), "a guest with a new number gets an account")
        self.assertNotEqual(g.cookies["sessionid"], anonymous_session, "the session is rotated when the guest is logged in")
        self.guest = g
        code = match.group(1)
        failed = g.get(f"/checkout/order/{code}/callback/failed/")
        self.assertEqual(failed.status, 302)
        g.path_of(failed)
        order = Order.objects.get(code=code)
        self.assertEqual(order.payment_status, Order.PaymentStatus.FAILED)
        self.assertEqual(Transaction.objects.filter(order=order, status=Transaction.Status.OK).count(), 0)
        self.assertEqual(g.get(f"/checkout/order/{code}/result/").status, 200)
        self.failed_order_code = code

    # -- 11 ---------------------------------------------------------------------------------------------------------------
    def gateway_post(self, track_id, verify_json, log):
        def fake(url, json=None, timeout=None, **kw):
            log.append((url, json))
            reply = mock.MagicMock()
            reply.status_code = 200
            if url.endswith("/v1/request"):
                reply.json.return_value = {"result": 100, "trackId": track_id, "message": "success"}
            elif url.endswith("/v1/verify"):
                reply.json.return_value = verify_json(json)
            else:
                raise AssertionError(f"unexpected outbound call {url}")
            return reply
        return mock.patch("apps.orders.gateways.zibal.requests.post", side_effect=fake)

    def place_gateway_order(self, s, product, log, track_id):
        s.post(f"/cart/add/{product.slug}/", {"quantity": "1"}, htmx=True)
        self.select_methods(s, self.a, self.a.gw_zibal)
        placed = self.pay(s)
        match = re.fullmatch(r"/checkout/order/([^/]+)/start/", placed.header("hx-redirect"))
        self.assertTrue(match, placed.header("hx-redirect"))
        code = match.group(1)
        with self.gateway_post(track_id, lambda payload: {}, log):
            start = s.get(match.group(0))
            self.assertEqual(start.status, 302)
            self.assertEqual(s.path_of(start), f"/checkout/order/{code}/initiate/", "an active gateway configuration takes over from the simulation")
            initiated = s.get(f"/checkout/order/{code}/initiate/")
        self.assertEqual(initiated.status, 302)
        self.assertTrue(initiated.location.startswith(f"https://gateway.zibal.ir/start/{track_id}"), initiated.location)
        return code

    def step_11_gateway_payment_with_callback_urls_on_the_custom_host(self):
        config = PaymentGatewayConfig.objects.create(store=self.a.store, gateway_code="zibal", is_active=True)
        config.set_credentials({"merchant": "test-merchant"})
        config.save()
        s = self.buyer
        log = []
        code = self.place_gateway_order(s, self.a.p_other, log, "910001")
        order = Order.objects.get(code=code)
        requests_made = [payload for url, payload in log if url.endswith("/v1/request")]
        self.assertEqual(len(requests_made), 1)
        payload = requests_made[0]
        self.assertRegex(payload["callbackUrl"], rf"^https://{re.escape(HOST_A)}/checkout/gateway/callback/[0-9a-f]{{32}}/$")
        self.assertEqual((payload["orderId"], payload["amount"]), (code, int(order.grand_total) * 10), "Toman to Rial, for exactly this order")
        attempt = PaymentAttempt.objects.get(order=order)
        callback_path = urllib.parse.urlsplit(payload["callbackUrl"]).path
        self.assertIn(str(attempt.public_id), callback_path)
        # a callback that reaches ANOTHER tenant's host finds nothing and changes nothing
        other_tenant = Shopper(self, HOST_B).get(callback_path + "?trackId=910001&success=1&status=2")
        self.assertEqual(other_tenant.status, 404)
        order.refresh_from_db()
        self.assertEqual(order.payment_status, Order.PaymentStatus.PENDING)
        # a forged "success" whose verification at the provider fails does not pay the order
        with self.gateway_post("910001", lambda payload: {"result": 202, "status": -1, "message": "not paid"}, log):
            forged = Shopper(self, HOST_A).get(callback_path + "?trackId=910001&success=1&status=2")
        self.assertEqual(forged.status, 302)
        order.refresh_from_db()
        self.assertNotEqual(order.payment_status, Order.PaymentStatus.PAID)
        # a second order: the genuine, verified callback, delivered by the customer's browser WITHOUT any session (as a bank redirect may arrive)
        code2 = self.place_gateway_order(s, self.a.p_main, log, "910002")
        order2 = Order.objects.get(code=code2)
        payload2 = [p for url, p in log if url.endswith("/v1/request")][-1]
        path2 = urllib.parse.urlsplit(payload2["callbackUrl"]).path
        amount_rial = int(order2.grand_total) * 10
        verified = lambda payload: {"result": 100, "amount": amount_rial, "status": 1, "refNumber": "REF-910002", "cardNumber": "6037-99XX-XXXX-5678"}   # noqa: E731
        with self.gateway_post("910002", verified, log):
            anonymous = Shopper(self, HOST_A)
            reply = anonymous.get(path2 + "?trackId=910002&success=1&status=2")
            self.assertEqual(reply.status, 302)
            self.assertEqual(anonymous.path_of(reply), f"/checkout/order/{code2}/result/")
            repeat = anonymous.get(path2 + "?trackId=910002&success=1&status=2")       # the bank may call twice
            self.assertEqual(repeat.status, 302)
        order2.refresh_from_db()
        self.assertEqual(order2.payment_status, Order.PaymentStatus.PAID)
        self.assertEqual(Transaction.objects.filter(order=order2, status=Transaction.Status.OK).count(), 1, "paid exactly once")
        self.assertEqual(s.get(f"/checkout/order/{code2}/result/").status, 200)
        self.assertEqual(anonymous.get(f"/checkout/order/{code2}/result/").status, 404, "the result page needs the owner's session")
        self.gateway_order_code = code2

    # -- 12 ---------------------------------------------------------------------------------------------------------------
    def step_12_customer_accounts_and_order_isolation(self):
        s = self.buyer
        account = s.get("/account/")
        self.assertIn(self.order_code, account.body, "the customer's orders are listed")
        detail = s.get(f"/account/orders/{self.order_code}/")
        self.assertEqual(detail.status, 200)
        self.assertIn(self.order_code, detail.body)
        # another customer of the SAME tenant cannot see it
        self.assertEqual(self.guest.get(f"/account/orders/{self.order_code}/").status, 404)
        self.assertEqual(self.guest.get(f"/checkout/order/{self.order_code}/result/").status, 404)
        # a customer of another tenant cannot see it, and an anonymous visitor gets nothing
        other = Shopper(self, HOST_B)
        other.get("/")
        other.post("/account/signup/", {"full_name": "Buyer Zeta", "phone": "09121110003", "password": PASSWORD}, htmx=True)
        self.assertEqual(other.get(f"/account/orders/{self.order_code}/").status, 404)
        self.assertEqual(other.get(f"/checkout/order/{self.order_code}/result/").status, 404)
        anonymous = Shopper(self, HOST_A)
        visitor = anonymous.get(f"/account/orders/{self.order_code}/")
        # the code itself may be echoed (the page repeats the request URL in its canonical link); what must never appear is the order's DATA
        for private in (ADDRESS["full_address"], ADDRESS["receiver_name"], ADDRESS["postal_code"]):
            self.assertNotIn(private, visitor.body, "an anonymous visitor gets the sign-in prompt and no order data")
        self.assertIn("loginOpen = true", visitor.body, "the sign-in prompt is shown")
        self.assertEqual(Order.objects.filter(store=self.b.store).count(), 0, "nothing was ordered on tenant B")

    # -- 13 ---------------------------------------------------------------------------------------------------------------
    def step_13_tenant_isolation(self):
        b = Shopper(self, HOST_B)
        # each host shows its own tenant and nothing of the other
        self.assertIn(self.b.p_main.name, b.get("/products/").body)
        self.assertNotIn(self.a.p_main.name, b.get("/products/").body)
        self.assertEqual(b.get(f"/products/{self.a.p_main.slug}/").status, 404)
        self.assertEqual(b.get(f"/collections/{self.a.collection.slug}/").status, 404)
        self.measure_cross_tenant_cart()
        # a host that is not registered is refused by the application behind Nginx, and a name Nginx does not know gets no tenant at all
        context = ssl.create_default_context(cafile=str(self.root_pem))
        for stranger in ("unregistered.acme-store-a.com",):
            with self.subTest(host=stranger):
                try:
                    raw = socket.create_connection(("127.0.0.1", self.https_port), timeout=10)
                    with context.wrap_socket(raw, server_hostname=stranger):
                        self.fail("Nginx must not present a certificate valid for an unregistered name")
                except (ssl.SSLError, OSError):
                    pass

    def measure_cross_tenant_cart(self):
        """MEASUREMENT, not an assertion about desired behaviour: the same account (``Customer.phone`` is globally unique) on tenant A with an item
        in its cart signs in on tenant B. The result is printed for the record (the CI log carries the line) and documented from it."""
        s = self.buyer
        s.post(f"/cart/add/{self.a.p_other.slug}/", {"quantity": "1"}, htmx=True)
        crossing = Shopper(self, HOST_B)
        crossing.get("/account/")
        crossing.post("/account/login/", {"identifier": ADDRESS["phone"], "password": PASSWORD}, htmx=True)
        signed_in = "Buyer Alpha" in crossing.get("/account/").body
        sees_a_item = self.a.p_other.name in crossing.get("/cart/").body
        print(f"\nCROSS_TENANT_CART same_account_signs_in_on_b={signed_in} tenant_a_item_visible_in_b_cart={sees_a_item}")
        self.assertFalse(sees_a_item, "tenant A cart items must never be visible in tenant B cart")
        Cart.objects.filter(customer__phone=ADDRESS["phone"]).first().items.all().delete()      # leave the fixture as it was
        self.assertEqual(Order.objects.filter(store=self.b.store).count(), 0, "nothing was ordered on tenant B")

    # -- 14 ---------------------------------------------------------------------------------------------------------------
    def step_14_merchant_administration_is_independent_of_the_custom_domain(self):
        for host in (HOST_A, HOST_B):
            s = Shopper(self, host)
            for path in ("/admin-portal/", "/admin-portal/orders/", "/admin-portal/settings/", "/admin/", "/admin/login/"):
                with self.subTest(host=host, path=path):
                    reply = s.get(path)
                    self.assertEqual(reply.status, 404, f"{path} must not be served on a storefront domain")
        # a logged-in customer does not get it either
        self.assertEqual(self.buyer.get("/admin-portal/").status, 404)
        # the merchant works on the merchant's own host, and sees the orders customers placed on the custom domain
        panel = Client(HTTP_HOST=PANEL_A)
        panel.force_login(self.owner)
        self.assertEqual(panel.get("/admin-portal/orders/").status_code, 200)
        listing = panel.get(f"/admin-portal/orders/{self.order_code}/")
        self.assertEqual(listing.status_code, 200)
        self.assertContains(listing, self.order_code)
        self.assertEqual(panel.get("/admin-portal/settings/?section=domain").status_code, 200)

    # -- 15 ---------------------------------------------------------------------------------------------------------------
    def step_15_suspension_restoration_and_disconnection(self):
        s = self.buyer
        panel = Client(HTTP_HOST=PANEL_A)
        panel.force_login(self.owner)
        platform_address = Client(HTTP_HOST=PLATFORM_A)
        reloads = self.count_nginx_reloads()
        # --- suspension: the very next request, no reload; the platform address serves the storefront again instead of redirecting
        center.suspend(self.dom_a, self.ops, "storefront acceptance")
        refused = Shopper(self, HOST_A).get("/products/")
        self.assertEqual(refused.status, 400)
        self.assertNotIn(self.a.p_main.name, refused.body)
        self.assertEqual(self.count_nginx_reloads(), reloads, "suspension needs no reload")
        platform = platform_address.get("/products/")
        self.assertEqual(platform.status_code, 200, "while the custom domain is suspended the platform address serves the store")
        self.assertContains(platform, self.a.p_main.name)
        self.assertEqual(panel.get("/admin-portal/orders/").status_code, 200, "suspension never locks the merchant out")
        # tenant B is untouched
        self.assertEqual(Shopper(self, HOST_B).get("/products/").status, 200)
        # --- restoration: the same customer session still works (sessions are not lost) and the redirect is back
        center.restore(self.dom_a, self.ops)
        again = s.get("/account/")
        self.assertEqual(again.status, 200)
        self.assertIn("Buyer Alpha", again.body)
        self.assertEqual(platform_address.get("/products/").status_code, 302)
        self.assertEqual(self.count_nginx_reloads(), reloads)
        # --- disconnection: the platform address is the primary again, orders stay, the custom host stops being served
        outcome = center.disconnect(self.dom_a, self.ops)
        self.assertTrue(outcome["restored_primary"])
        removal = DomainOperation.objects.get(domain=self.dom_a, kind=DomainOperation.Kind.REMOVE)
        self.drive_until(lambda: DomainOperation.objects.get(pk=removal.pk).status == DomainOperation.Status.SUCCEEDED)
        self.assertFalse(os.path.exists(self.cfg.conf_path(HOST_A)))
        self.wait_until_nothing_is_served()
        storefront = platform_address.get("/products/")
        self.assertEqual(storefront.status_code, 200, "after disconnection the platform address is the store's address")
        self.assertContains(storefront, self.a.p_main.name)
        self.assertEqual(panel.get("/admin-portal/orders/").status_code, 200)
        self.assertTrue(Order.objects.filter(code=self.order_code, store=self.a.store).exists(), "orders survive the disconnection")
        self.assertEqual(panel.get(f"/admin-portal/orders/{self.order_code}/").status_code, 200)
        # tenant B still works through its own certificate
        self.assertEqual(Shopper(self, HOST_B).get("/products/").status, 200)

