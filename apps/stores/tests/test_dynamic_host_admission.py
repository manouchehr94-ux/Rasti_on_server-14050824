"""Phase 1 / D-01: dynamic, fail-closed admission of verified custom domains,
and D-04: a verified-but-not-activated custom domain is never the public URL."""

import threading

from django.core.exceptions import DisallowedHost
from django.db import IntegrityError, connection, transaction
from django.http import HttpResponse
from django.test import RequestFactory, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from apps.stores.middleware import DynamicHostAdmissionMiddleware, StoreResolutionMiddleware
from apps.stores.models import Store, StoreDomain
from apps.stores.resolution import resolve_storefront_url_for_store
from apps.stores.services import host_admission


def _store(slug, name=None):
    return Store.objects.create(name=name or slug, slug=slug, status=Store.Status.ACTIVE)


def _custom(store, hostname, *, verified=True, primary=False, **extra):
    kwargs = dict(
        store=store, hostname=hostname, is_primary=primary,
        domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN, **extra,
    )
    if verified:
        kwargs.update(verification_status=StoreDomain.VerificationStatus.VERIFIED, verified_at=timezone.now())
    return StoreDomain.objects.create(**kwargs)


def _run(host):
    """Run the real admission + tenant-resolution middleware pair for ``host``."""
    seen = {}

    def inner(request):
        try:
            seen["host"] = request.get_host()
        except DisallowedHost:
            seen["host"] = None
        seen["store"] = getattr(request, "store", None)
        return HttpResponse("ok")

    chain = DynamicHostAdmissionMiddleware(StoreResolutionMiddleware(inner))
    request = RequestFactory().get("/", HTTP_HOST=host)
    chain(request)
    return seen


@override_settings(ALLOWED_HOSTS=["testserver", ".rastisi.ir"], STORES_DEVELOPMENT_HOST_ALLOWLIST=frozenset())
class DynamicHostAdmissionTests(TestCase):
    def setUp(self):
        host_admission.clear_cache()
        self.a = _store("store-a")
        self.b = _store("store-b")

    def test_verified_custom_domain_is_admitted_without_allowed_hosts_change(self):
        _custom(self.a, "shop-a.example.com")
        seen = _run("shop-a.example.com")
        self.assertEqual(seen["host"], "shop-a.example.com")
        self.assertEqual(seen["store"], self.a)

    def test_two_stores_activate_independent_domains(self):
        _custom(self.a, "shop-a.example.com")
        _custom(self.b, "shop-b.example.org")
        self.assertEqual(_run("shop-a.example.com")["store"], self.a)
        self.assertEqual(_run("shop-b.example.org")["store"], self.b)

    def test_unknown_host_is_rejected(self):
        seen = _run("unknown.example.com")
        self.assertIsNone(seen["host"])
        self.assertIsNone(seen["store"])

    def test_unverified_pending_and_failed_domains_are_rejected(self):
        _custom(self.a, "unverified.example.com", verified=False)
        _custom(
            self.a, "pending.example.com", verified=False,
            verification_status=StoreDomain.VerificationStatus.PENDING,
            verification_token="t" * 32, verification_requested_at=timezone.now(),
        )
        _custom(self.a, "failed.example.com", verified=False, verification_status=StoreDomain.VerificationStatus.FAILED)
        for host in ("unverified.example.com", "pending.example.com", "failed.example.com"):
            with self.subTest(host=host):
                self.assertIsNone(_run(host)["host"])

    def test_non_custom_domain_types_are_not_dynamically_admitted(self):
        StoreDomain.objects.create(
            store=self.a, hostname="trial.elsewhere.example", domain_type=StoreDomain.DomainType.GENERATED_TRIAL,
            verification_status=StoreDomain.VerificationStatus.VERIFIED, verified_at=timezone.now(),
        )
        self.assertIsNone(_run("trial.elsewhere.example")["host"])

    def test_case_trailing_dot_and_port_normalise_to_the_same_domain(self):
        _custom(self.a, "shop-a.example.com")
        for host in ("SHOP-A.Example.COM", "shop-a.example.com.", "shop-a.example.com:8443"):
            with self.subTest(host=host):
                self.assertEqual(_run(host)["store"], self.a)

    def test_idna_domain_is_admitted_via_punycode_form(self):
        _custom(self.a, "فروشگاه.example.com")
        stored = StoreDomain.objects.get(store=self.a).hostname
        self.assertTrue(stored.startswith("xn--"))
        self.assertEqual(_run(stored)["store"], self.a)

    def test_malformed_and_injected_hosts_are_rejected(self):
        _custom(self.a, "shop-a.example.com")
        for host in (
            "shop-a.example.com/evil", "user@shop-a.example.com", "shop-a.example.com?x=1",
            "shop-a.example.com#f", "shop a.example.com", "-bad.example.com", "..", "",
            "shop-a.example.com\r\nX-Evil: 1",
        ):
            with self.subTest(host=host):
                self.assertIsNone(_run(host)["store"])

    def test_ip_literals_and_rastisi_owned_names_are_never_dynamically_admitted(self):
        for host in ("203.0.113.9", "[2001:db8::1]", "evil.rastisi.ir.example.com"):
            with self.subTest(host=host):
                self.assertIsNone(host_admission.admitted_store_id_for_host(host.strip("[]")))
        # A (corrupt) row under Rastisi's namespace must still not be admitted by this path.
        StoreDomain.objects.bulk_create([
            StoreDomain(
                store=self.a, hostname="sub.rastisi.ir", domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN,
                verification_status=StoreDomain.VerificationStatus.VERIFIED, verified_at=timezone.now(),
            )
        ])
        self.assertIsNone(host_admission.admitted_store_id_for_host("sub.rastisi.ir"))

    def test_suspended_store_is_rejected_immediately_in_this_process(self):
        _custom(self.a, "shop-a.example.com")
        self.assertEqual(_run("shop-a.example.com")["store"], self.a)  # warms the cache
        self.a.status = Store.Status.SUSPENDED
        self.a.save(update_fields=["status"])  # post_save clears the cache
        self.assertIsNone(_run("shop-a.example.com")["host"])

    def test_retired_domain_is_rejected_immediately(self):
        domain = _custom(self.a, "shop-a.example.com")
        self.assertEqual(_run("shop-a.example.com")["store"], self.a)
        domain.retired_at = timezone.now()
        domain.save(update_fields=["retired_at"])
        self.assertIsNone(_run("shop-a.example.com")["host"])

    def test_deleted_domain_is_rejected_immediately(self):
        domain = _custom(self.a, "shop-a.example.com")
        self.assertEqual(_run("shop-a.example.com")["store"], self.a)
        domain.delete()
        self.assertIsNone(_run("shop-a.example.com")["host"])

    @override_settings(RASTISI_DYNAMIC_HOST_ADMISSION_TTL_SECONDS=0)
    def test_signal_bypassing_update_is_effective_at_once_when_ttl_is_zero(self):
        _custom(self.a, "shop-a.example.com")
        self.assertEqual(_run("shop-a.example.com")["store"], self.a)
        StoreDomain.objects.filter(hostname="shop-a.example.com").update(retired_at=timezone.now())
        self.assertIsNone(_run("shop-a.example.com")["host"])

    @override_settings(RASTISI_DYNAMIC_HOST_ADMISSION_ENABLED=False)
    def test_feature_flag_off_restores_static_only_behaviour(self):
        _custom(self.a, "shop-a.example.com")
        self.assertIsNone(_run("shop-a.example.com")["host"])

    def test_statically_allowed_hosts_are_untouched(self):
        request = RequestFactory().get("/", HTTP_HOST="testserver")
        original = request.get_host
        DynamicHostAdmissionMiddleware(lambda r: HttpResponse("ok"))(request)
        self.assertEqual(request.get_host, original)
        self.assertFalse(hasattr(request, "dynamic_host_admitted_store_id"))

    def test_x_forwarded_host_is_not_trusted(self):
        _custom(self.a, "shop-a.example.com")
        request = RequestFactory().get(
            "/", HTTP_HOST="evil.example.net", HTTP_X_FORWARDED_HOST="shop-a.example.com"
        )
        DynamicHostAdmissionMiddleware(lambda r: HttpResponse("ok"))(request)
        with self.assertRaises(DisallowedHost):
            request.get_host()

    def test_cross_tenant_hostname_cannot_be_claimed_twice(self):
        _custom(self.a, "shop-a.example.com")
        with self.assertRaises(IntegrityError), transaction.atomic():
            _custom(self.b, "SHOP-A.example.com.")
        self.assertEqual(_run("shop-a.example.com")["store"], self.a)

    def test_end_to_end_request_reaches_the_resolved_store(self):
        """Full middleware stack: the dynamic host is accepted by CSRF/Common (not a 400)."""
        _custom(self.a, "shop-a.example.com")
        response = self.client.get("/robots.txt", HTTP_HOST="shop-a.example.com")
        self.assertNotEqual(response.status_code, 400)
        rejected = self.client.get("/robots.txt", HTTP_HOST="nobody.example.com")
        self.assertEqual(rejected.status_code, 400)


@override_settings(DEBUG=False)
class CanonicalUrlSelectionTests(TestCase):
    """D-04: verification alone never switches the public URL."""

    def setUp(self):
        host_admission.clear_cache()
        self.store = _store("shop")
        StoreDomain.objects.create(
            store=self.store, hostname="shop.rastisi.ir", is_primary=False,
            domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN,
            verification_status=StoreDomain.VerificationStatus.VERIFIED, verified_at=timezone.now(),
        )

    def test_verified_but_not_activated_custom_domain_is_not_the_public_url(self):
        _custom(self.store, "shop.example.com", primary=False)
        self.assertEqual(resolve_storefront_url_for_store(self.store), "https://shop.rastisi.ir/")

    def test_activated_primary_custom_domain_is_the_public_url(self):
        _custom(self.store, "shop.example.com", primary=True)
        self.assertEqual(resolve_storefront_url_for_store(self.store), "https://shop.example.com/")


class ConcurrentClaimTests(TransactionTestCase):
    """Two stores racing for one hostname: exactly one wins (DB unique constraint)."""

    def test_only_one_store_wins_a_concurrent_claim(self):
        if connection.vendor == "sqlite":
            self.skipTest("SQLite serialises writers; concurrency is exercised on PostgreSQL in CI if configured.")
        stores = [_store(f"race-{i}") for i in range(4)]
        results = []
        barrier = threading.Barrier(len(stores))

        def claim(store):
            try:
                barrier.wait()
                _custom(store, "race.example.com")
                results.append("ok")
            except IntegrityError:
                results.append("conflict")
            finally:
                connection.close()

        threads = [threading.Thread(target=claim, args=(s,)) for s in stores]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(results.count("ok"), 1)
        self.assertEqual(StoreDomain.objects.filter(hostname="race.example.com").count(), 1)
