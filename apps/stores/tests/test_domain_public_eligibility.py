"""REVIEW-01 / REVIEW-07: ONE public-domain eligibility contract across admission, routing, canonical URL, redirects and links,
and the rollout flag matrix (previous behaviour preserved until the operator opts in)."""

from contextlib import contextmanager

from django.contrib.auth import get_user_model
from django.db import transaction
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.stores.middleware import StorefrontCanonicalRedirectMiddleware
from apps.stores.models import DomainInfrastructure, Store, StoreDomain
from apps.stores.resolution import domain_is_eligible_for_routing, exclude_suspended, resolve_storefront_url_for_store
from apps.stores.services import domain_center_service as center
from apps.stores.tests.test_dynamic_host_admission import add_domain, make_store, sitemap

V = StoreDomain.VerificationStatus
STATIC = "static-legacy.example.com"
PLATFORM = "elig-a.rastisi.ir"
ON = dict(ALLOWED_HOSTS=["testserver", ".rastisi.ir", STATIC, "static-other.example.com"], RASTISI_ADMIN_DOMAIN_SUFFIX="rastisi.ir")


@contextmanager
def isolated_case():
    """Roll back the entire scenario, including protected infra and ownership records."""
    with transaction.atomic():
        yield
        transaction.set_rollback(True)


def staff():
    return get_user_model().objects.create_user(username="elig-super", password="x-Strong-pass-1", is_staff=True, is_superuser=True)


class SuspensionConsistencyTests(TestCase):
    def setUp(self):
        self.store = make_store("elig-a")
        self.platform = StoreDomain.objects.create(
            store=self.store, hostname=PLATFORM, domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN,
            verification_status=V.VERIFIED, verified_at=timezone.now(),
        )
        self.operator = staff()

    def custom(self, hostname):
        return add_domain(self.store, hostname, primary=True)

    def stage(self, host, *, dynamic):
        """A primary custom domain; suspended -> the platform address must keep serving the store instead of redirecting to it."""
        domain = self.custom(host)
        with override_settings(RASTISI_DYNAMIC_HOST_ADMISSION_ENABLED=dynamic):
            redirect = sitemap(self.client, PLATFORM)
            self.assertEqual(redirect.status_code, 302)
            self.assertEqual(redirect["Location"], f"https://{host}/sitemap.xml")
            self.assertEqual(redirect["Cache-Control"], "no-store")  # reversible non-persistent redirect
            self.assertEqual(redirect["Link"], f'<https://{host}/sitemap.xml>; rel="canonical"')
            center.suspend(domain, self.operator, "abuse")
            fallback = sitemap(self.client, PLATFORM)
            self.assertEqual(fallback.status_code, 200)
            self.assertIn("product-elig-a", fallback.content.decode())
            with override_settings(DEBUG=False):
                self.assertEqual(resolve_storefront_url_for_store(self.store), f"https://{PLATFORM}/")
            self.assertFalse(domain_is_eligible_for_routing(StoreDomain.objects.select_related("store").get(pk=domain.pk)))
            self.assertEqual([d.hostname for d in exclude_suspended(StoreDomain.objects.filter(store=self.store, is_primary=True))], [])
            return domain

    @override_settings(**ON)
    def test_dynamic_domain_suspension_does_not_strand_the_store_behind_a_redirect(self):
        domain = self.stage("dyn-suspend.example.com", dynamic=True)
        with override_settings(RASTISI_DYNAMIC_HOST_ADMISSION_ENABLED=True):
            self.assertEqual(sitemap(self.client, "dyn-suspend.example.com").status_code, 400)  # looks like any unknown host
            center.restore(domain, self.operator)
            self.assertEqual(sitemap(self.client, PLATFORM).status_code, 302)
            self.assertEqual(sitemap(self.client, "dyn-suspend.example.com").status_code, 200)

    @override_settings(**ON)
    def test_legacy_static_domain_suspension_behaves_the_same_with_the_flag_on_or_off(self):
        for dynamic in (False, True):
            with self.subTest(dynamic=dynamic), isolated_case():
                domain = self.stage(STATIC, dynamic=dynamic)
                with override_settings(RASTISI_DYNAMIC_HOST_ADMISSION_ENABLED=dynamic):
                    self.assertEqual(sitemap(self.client, STATIC).status_code, 404)  # static allow-list never keeps a suspended domain alive
                    center.restore(domain, self.operator)
                    self.assertEqual(sitemap(self.client, STATIC).status_code, 200)

    @override_settings(**ON)
    def test_merchant_administration_stays_reachable_while_the_custom_domain_is_suspended(self):
        domain = self.custom("dyn-admin.example.com")
        center.suspend(domain, self.operator)
        admin_host = f"{self.store.admin_subdomain}.rastisi.ir"
        for dynamic in (False, True):
            with override_settings(RASTISI_DYNAMIC_HOST_ADMISSION_ENABLED=dynamic):
                status = self.client.get("/admin-portal/", HTTP_HOST=admin_host).status_code
                self.assertIn(status, (200, 302), status)  # login redirect, never 400/404/redirect to the dead domain
                self.assertEqual(self.client.get("/admin-portal/", HTTP_HOST="dyn-admin.example.com").status_code, 400)  # never a storefront host

    @override_settings(**ON)
    def test_disconnect_restores_the_platform_address_and_cannot_be_undone_by_restore(self):
        domain = self.custom("dyn-disc.example.com")
        StoreDomain.objects.filter(pk=self.platform.pk).update(is_primary=False)
        StoreDomain.objects.filter(pk=domain.pk).update(is_primary=True)
        center.disconnect(domain, self.operator)
        self.assertTrue(StoreDomain.objects.get(pk=self.platform.pk).is_primary)
        self.assertFalse(StoreDomain.objects.get(pk=domain.pk).is_primary)
        self.assertEqual(sitemap(self.client, PLATFORM).status_code, 200)
        with self.assertRaises(center.ActionError):
            center.restore(domain, self.operator)  # a disconnected domain is never restored automatically
        self.assertIsNotNone(DomainInfrastructure.objects.get(domain=domain).suspended_at)
        with self.assertRaises(center.ActionError):
            center.reconnect(domain, self.operator)  # DNS was never proven to point at the platform
        self.assertIsNotNone(DomainInfrastructure.objects.get(domain=domain).suspended_at)

    def test_restore_is_refused_for_an_unsafe_domain(self):
        domain = self.custom("unsafe.example.com")
        center.suspend(domain, self.operator)
        StoreDomain.objects.filter(pk=domain.pk).update(is_primary=False, retired_at=timezone.now())
        with self.assertRaises(center.ActionError):
            center.restore(domain, self.operator)
        StoreDomain.objects.filter(pk=domain.pk).update(retired_at=None)
        Store.objects.filter(pk=self.store.pk).update(status=Store.Status.SUSPENDED)
        with self.assertRaises(center.ActionError):
            center.restore(domain, self.operator)

    def test_a_suspended_domain_is_never_an_indexnow_or_notification_link_target(self):
        from apps.notifications.services.context_builders import store_public_base_url

        domain = self.custom("links.example.com")
        self.assertEqual(store_public_base_url(self.store), "https://links.example.com")
        center.suspend(domain, self.operator)
        self.assertEqual(store_public_base_url(self.store), "")


class RolloutMatrixTests(TestCase):
    """Previous behaviour is preserved until the operator opts in; each flag combination is explicit."""

    def setUp(self):
        self.store = make_store("matrix-a")
        self.operator = staff()

    def test_operator_requires_safe_fallback(self):
        domain = add_domain(self.store, STATIC, primary=True)
        with self.assertRaises(center.ActionError):
            center.disconnect(domain, self.operator)
        domain.refresh_from_db()
        self.assertTrue(domain.is_primary)
        self.assertFalse(DomainInfrastructure.objects.filter(domain=domain, suspended_at__isnull=False).exists())

    def status(self, host, *, dynamic, strict):
        with override_settings(
            RASTISI_DYNAMIC_HOST_ADMISSION_ENABLED=dynamic, RASTISI_ENFORCE_ACTIVATION_FOR_STATIC_CUSTOM_HOSTS=strict, **ON,
        ):
            return sitemap(self.client, host).status_code

    def test_matrix(self):
        StoreDomain.objects.create(
            store=self.store, hostname=PLATFORM, domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN,
            verification_status=V.VERIFIED, verified_at=timezone.now(),
        )
        cases = []

        def row(label, build, expect):
            cases.append((label, build, expect))

        # (dynamic, strict) -> status
        row("manual primary (static)", lambda: add_domain(self.store, STATIC, primary=True), {(0, 0): 200, (0, 1): 200, (1, 0): 200, (1, 1): 200})
        row("manual non-primary (static), never adopted", lambda: add_domain(self.store, STATIC, primary=False),
            {(0, 0): 200, (0, 1): 200, (1, 0): 200, (1, 1): 503})
        row("adopted non-primary (static)", lambda: DomainInfrastructure.objects.create(
            domain=add_domain(self.store, STATIC, primary=False), adopted_at=timezone.now()), {(0, 0): 200, (0, 1): 200, (1, 0): 200, (1, 1): 200})
        row("suspended (static)", lambda: center.suspend(add_domain(self.store, STATIC, primary=True), self.operator),
            {(0, 0): 404, (0, 1): 404, (1, 0): 404, (1, 1): 404})
        row("disconnected (static)", lambda: center.disconnect(add_domain(self.store, STATIC, primary=True), self.operator),
            {(0, 0): 404, (0, 1): 404, (1, 0): 404, (1, 1): 404})
        for label, build, expect in cases:
            with isolated_case():
                build()
                for (dynamic, strict), want in expect.items():
                    with self.subTest(case=label, dynamic=dynamic, strict=strict):
                        self.assertEqual(self.status(STATIC, dynamic=bool(dynamic), strict=bool(strict)), want)

        dynamic_cases = [
            ("dynamic primary", lambda: add_domain(self.store, "matrix-dyn.example.com", primary=True), {0: 400, 1: 200}),
            ("dynamic non-primary", lambda: add_domain(self.store, "matrix-dyn.example.com", primary=False), {0: 400, 1: 503}),
            ("dynamic suspended", lambda: center.suspend(add_domain(self.store, "matrix-dyn.example.com", primary=True), self.operator), {0: 400, 1: 400}),
            ("dynamic disconnected", lambda: center.disconnect(add_domain(self.store, "matrix-dyn.example.com", primary=True), self.operator), {0: 400, 1: 400}),
        ]
        for label, build, expect in dynamic_cases:
            with isolated_case():
                build()
                for dynamic, want in expect.items():
                    for strict in (False, True):
                        with self.subTest(case=label, dynamic=dynamic, strict=strict):
                            self.assertEqual(self.status("matrix-dyn.example.com", dynamic=bool(dynamic), strict=strict), want)

    def test_adoption_cannot_bypass_ownership_readiness_or_the_owners_confirmation(self):
        from apps.stores.services import domain_reconciliation_service as recon

        unverified = add_domain(self.store, "adopt-unverified.example.com", verified=False)
        with self.assertRaises(recon.AdoptionError):
            recon.adopt(domain=unverified, note="x")
        verified_not_ready = add_domain(self.store, "adopt-never.example.com", primary=False)
        with self.assertRaises(recon.AdoptionError):
            recon.adopt(domain=verified_not_ready, note="x")  # never seen routing + TLS ready
        ready = add_domain(self.store, "adopt-ready.example.com", primary=False,
                           routing_status=StoreDomain.RoutingStatus.CONNECTED, tls_status=StoreDomain.TlsStatus.READY)
        recon.adopt(domain=ready, note="reviewed")
        ready.refresh_from_db()
        self.assertFalse(ready.is_primary)  # adoption keeps serving; it never promotes or activates
        self.assertEqual(self.store.domains.filter(is_primary=True).count(), 0)

    def test_canonical_redirect_middleware_ignores_a_suspended_primary_in_isolation(self):
        from django.http import HttpResponse
        from django.test import RequestFactory

        StoreDomain.objects.create(store=self.store, hostname="matrix-a.rastisi.ir", domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN,
                                   verification_status=V.VERIFIED, verified_at=timezone.now())
        domain = add_domain(self.store, "matrix-redirect.example.com", primary=True)

        def run():
            request = RequestFactory().get("/", HTTP_HOST="matrix-a.rastisi.ir")
            request.store = self.store
            return StorefrontCanonicalRedirectMiddleware(lambda r: HttpResponse("ok"))(request)

        with override_settings(ALLOWED_HOSTS=["matrix-a.rastisi.ir"], RASTISI_ADMIN_DOMAIN_SUFFIX="rastisi.ir"):
            self.assertEqual(run().status_code, 302)
            center.suspend(domain, self.operator)
            self.assertEqual(run().status_code, 200)
