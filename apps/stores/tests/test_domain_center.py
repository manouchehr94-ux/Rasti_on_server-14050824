"""Phase 5: Domain Management Center. Real counters, permission-specific access, real audited actions, large-inventory behaviour."""

import io
import os
import shutil
import tempfile
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.core.models import AuditLogEntry
from apps.portal.models import OwnerProfile, PlatformAuditLogEntry
from apps.stores.models import DomainInfrastructure, DomainOperation, Store, StoreDomain, StoreMembership
from apps.stores.services import domain_center_service as svc
from apps.stores.services.domain_policy import ServingMode, serving_mode
from apps.stores.tests.test_dynamic_host_admission import add_domain

User = get_user_model()
V = StoreDomain.VerificationStatus
Infra = DomainInfrastructure.State
HOST = "platformadmins.rastisi.localhost"
NOW = timezone.now()


def user(name, *, superuser=False, group=None, staff=True):
    u = User.objects.create_user(username=name, email=f"{name}@example.com", password="a-very-strong-pass-1", is_staff=staff, is_superuser=superuser)
    if group:
        u.groups.add(Group.objects.get(name=group))
    return u


class CenterBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("setup_domain_center_roles", stdout=io.StringIO())
        cls.owner = user("owner", superuser=True)
        cls.ops = user("ops", group="domain_ops_admin")
        cls.support = user("support", group="domain_support_specialist")
        cls.readonly = user("readonly", group="domain_readonly_support")
        cls.auditor = user("auditor", group="domain_security_auditor")
        cls.nobody = user("nobody")
        cls.plain_staff_with_other_perms = user("other")

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="center-spool-")
        os.makedirs(f"{self.tmp}/pending")
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        override = override_settings(
            ALLOWED_HOSTS=[HOST, "testserver"], RASTISI_EDGE_SPOOL_DIR=self.tmp,
            RASTISI_CUSTOM_DOMAIN_A_TARGETS=("203.0.113.10",), RASTISI_CUSTOM_DOMAIN_CNAME_TARGET="",
        )
        override.enable()
        self.addCleanup(override.disable)
        StoreDomain.objects.all().delete()  # a clean inventory regardless of seed data
        self.store = Store.objects.create(name="Center", slug="center-store", status=Store.Status.ACTIVE)

    def domain(self, hostname="shop.example.com", *, store=None, **kw):
        return add_domain(store or self.store, hostname, **kw)

    def get(self, who, path="/domain-center/", **kw):
        self.client.force_login(who)
        return self.client.get(path, HTTP_HOST=HOST, **kw)

    def post(self, who, domain, action, **data):
        self.client.force_login(who)
        return self.client.post(f"/domain-center/{domain.pk}/", {"action": action, **data}, HTTP_HOST=HOST)


class PermissionTests(CenterBase):
    def test_groups_carry_exactly_their_permissions(self):
        for name, perms in svc.ROLES.items():
            granted = {f"stores.{p.codename}" for p in Group.objects.get(name=name).permissions.filter(content_type__app_label="stores", codename__startswith="domain_center_")}
            self.assertEqual(granted, set(perms), name)
        self.assertTrue(all(svc.allowed(self.owner, p) for p in svc.ALL_PERMISSIONS))
        self.assertEqual([p for p in svc.ALL_PERMISSIONS if svc.allowed(self.readonly, p)], [svc.P_VIEW])
        self.assertEqual({p for p in svc.ALL_PERMISSIONS if svc.allowed(self.auditor, p)}, {svc.P_VIEW, svc.P_AUDIT})
        self.assertFalse(any(svc.allowed(self.nobody, p) for p in svc.ALL_PERMISSIONS))

    def test_role_setup_is_idempotent_and_never_removes_permissions(self):
        group = Group.objects.get(name="domain_readonly_support")
        extra = Group.objects.get(name="domain_ops_admin").permissions.first()
        group.permissions.add(extra)
        call_command("setup_domain_center_roles", stdout=io.StringIO())
        self.assertIn(extra, group.permissions.all())

    def test_anonymous_gets_the_login_redirect_and_unprivileged_staff_get_403(self):
        self.assertEqual(self.client.get("/domain-center/", HTTP_HOST=HOST).status_code, 302)
        for who in (self.nobody, self.plain_staff_with_other_perms):
            self.assertEqual(self.get(who).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get("/domain-center/", HTTP_HOST=HOST).status_code, 302)

    def test_a_merchant_account_without_staff_flag_never_gets_access_even_with_the_permission(self):
        merchant = user("merchant", group="domain_ops_admin", staff=False)
        self.assertFalse(svc.allowed(merchant, svc.P_VIEW))
        self.assertEqual(self.get(merchant).status_code, 403)

    def test_a_merchant_identity_with_a_center_permission_is_never_a_center_operator(self):
        """The center is cross-tenant: an account that owns or belongs to a shop must not read every store's domains because a center
        group was assigned to it (wide group assignment, a copied role, a support person who also runs a shop)."""
        member = user("shop-member", group="domain_ops_admin")
        StoreMembership.objects.create(store=self.store, user=member, role=StoreMembership.Role.ADMINISTRATOR,
                                       status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now())
        owner_profile = user("shop-owner", group="domain_ops_admin")
        OwnerProfile.objects.create(user=owner_profile, full_name="Shop Owner", phone="09120000555")
        d = self.domain()
        for who in (member, owner_profile):
            with self.subTest(who.username):
                self.assertFalse(any(svc.allowed(who, p) for p in svc.ALL_PERMISSIONS))
                self.assertEqual(self.get(who).status_code, 403)
                self.assertEqual(self.post(who, d, "suspend", confirm_hostname=d.hostname).status_code, 403)
                with self.assertRaises(svc.PermissionDenied):
                    svc.suspend(d, who)
        self.assertFalse(DomainInfrastructure.objects.filter(domain=d, suspended_at__isnull=False).exists())

    def test_a_revoked_membership_does_not_block_a_genuine_platform_account(self):
        former = user("former-member", group="domain_support_specialist")
        StoreMembership.objects.create(store=self.store, user=former, role=StoreMembership.Role.ADMINISTRATOR,
                                       status=StoreMembership.MembershipStatus.REVOKED, revoked_at=timezone.now())
        self.assertTrue(svc.allowed(former, svc.P_VIEW))

    def test_the_platform_superuser_stays_an_operator_even_when_they_also_run_a_shop(self):
        StoreMembership.objects.create(store=self.store, user=self.owner, role=StoreMembership.Role.OWNER,
                                       status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now())
        self.assertTrue(all(svc.allowed(self.owner, p) for p in svc.ALL_PERMISSIONS))

    def test_a_merchant_identity_cannot_sign_in_to_the_platform_panel_through_the_team_login(self):
        member = user("login-member", group="domain_ops_admin")
        member.set_password("a-very-strong-pass-1")
        member.save()
        StoreMembership.objects.create(store=self.store, user=member, role=StoreMembership.Role.ADMINISTRATOR,
                                       status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now())
        for who, expected_signed_in in ((member, False), (self.ops, True)):
            with self.subTest(who.username):
                self.client.logout()
                response = self.client.post("/login/", {"identifier": who.username, "password": "a-very-strong-pass-1"}, HTTP_HOST=HOST)
                signed_in = "_auth_user_id" in self.client.session
                self.assertEqual(signed_in, expected_signed_in)

    def test_a_center_team_account_reaches_nothing_else_on_the_platform_panel(self):
        """Domain-center staff are not platform staff: every other platform page, with or without an object id, refuses them."""
        import re

        from apps.portal import platform_admin_urls as admin_urls

        self.client.force_login(self.ops)
        self.client.raise_request_exception = False  # only "did it answer 200" matters here; a refused request that errors afterwards is not a leak
        open_names = {"domain-center", "domain-center-detail", "login", "logout"}
        leaks = []
        for pattern in admin_urls.urlpatterns:
            name, route = pattern.name, str(pattern.pattern)
            if not name or name in open_names or name.startswith("inbox-"):
                continue
            path = "/" + re.sub(r"<uuid:\w+>", "00000000-0000-4000-8000-000000000001", re.sub(r"<int:\w+>", "1", re.sub(r"<(?:str|slug|path):\w+>", "x", route)))
            for method in ("get", "post"):
                response = getattr(self.client, method)(path, HTTP_HOST=HOST)
                if response.status_code in (200, 201, 204):
                    leaks.append((method, name, path, response.status_code))
        self.assertEqual(leaks, [])

    def test_each_action_requires_its_specific_permission(self):
        d = self.domain(primary=False, routing_status=StoreDomain.RoutingStatus.CONNECTED)
        before = DomainOperation.objects.count(), AuditLogEntry.objects.count(), PlatformAuditLogEntry.objects.count()
        cases = [
            (self.readonly, "start_provisioning"), (self.readonly, "suspend"), (self.readonly, "assign"), (self.auditor, "refresh_dns"),
            (self.support, "suspend"), (self.support, "disconnect"), (self.support, "restore"), (self.ops, "nonsense-action"),
        ]
        for who, action in cases:
            with self.subTest(who=who.username, action=action):
                response = self.post(who, d, action, confirm_hostname=d.hostname)
                self.assertIn(response.status_code, (403, 302))
                if action != "nonsense-action":
                    self.assertEqual(response.status_code, 403)
        self.assertEqual((DomainOperation.objects.count(), AuditLogEntry.objects.count(), PlatformAuditLogEntry.objects.count()), before)
        self.assertFalse(DomainInfrastructure.objects.filter(domain=d, suspended_at__isnull=False).exists())

    def test_service_functions_enforce_permissions_independently_of_the_views(self):
        d = self.domain()
        for fn in (lambda: svc.suspend(d, self.readonly), lambda: svc.start_provisioning(d, self.auditor), lambda: svc.assign_support(d, self.readonly, None),
                   lambda: svc.detail(d, self.nobody)):
            with self.assertRaises(svc.PermissionDenied):
                fn()


class CounterTests(CenterBase):
    def test_every_counter_matches_persisted_state(self):
        active = self.domain("active.example.com", primary=True)
        pending_txt = self.domain("pending.example.com", verified=False, verification_status=V.PENDING, verification_token="t" * 8, verification_requested_at=NOW)
        waiting_routing = self.domain("routing.example.com")
        StoreDomain.objects.filter(pk=waiting_routing.pk).update(routing_status=StoreDomain.RoutingStatus.NOT_CONNECTED)
        DomainInfrastructure.objects.create(domain=waiting_routing, dns_last_issue_code="a_incorrect")
        provisioning = self.domain("prov.example.com")
        DomainInfrastructure.objects.create(domain=provisioning, state=Infra.CERTIFICATE_PENDING)
        final = self.domain("final.example.com", tls_status=StoreDomain.TlsStatus.READY)
        DomainInfrastructure.objects.create(domain=final, state=Infra.CERTIFICATE_READY, certificate_not_after=NOW + timedelta(days=90))
        failed = self.domain("failed.example.com")
        DomainInfrastructure.objects.create(domain=failed, state=Infra.FAILED, last_error_category="acme_validation_failed")
        expiring = self.domain("expiring.example.com")
        DomainInfrastructure.objects.create(domain=expiring, state=Infra.CERTIFICATE_READY, certificate_not_after=NOW + timedelta(days=5), renewal_failures=2)
        suspended = self.domain("susp.example.com")
        DomainInfrastructure.objects.create(domain=suspended, suspended_at=NOW, assigned_to=self.support)
        retired = self.domain("old.example.com", retired_at=NOW)
        dnsbad = self.domain("dnsbad.example.com")
        DomainInfrastructure.objects.create(domain=dnsbad, dns_last_issue_code="incorrect_delegation")
        self.assertTrue(all([active, pending_txt, retired]))

        c = svc.counters(NOW)
        self.assertEqual(c["total"], 10)  # includes the retired one
        self.assertEqual(c["active"], 1)
        self.assertEqual(c["pending_requests"], 1)
        self.assertEqual(c["awaiting_ownership"], 1)
        self.assertEqual(c["awaiting_customer_action"], 2)  # the never-checked pending TXT + the verified one with a routing issue
        self.assertEqual(c["provisioning"], 1)
        self.assertEqual(c["awaiting_final_confirmation"], 1)
        self.assertEqual(c["failed_operations"], 1)
        self.assertEqual(c["dns_problems"], 2)   # a_incorrect + incorrect_delegation
        self.assertEqual(c["certificate_problems"], 2)  # renewal failures + acme_validation_failed
        self.assertEqual(c["certificates_expiring"], 1)
        self.assertEqual(c["needs_specialist"], 2)  # failed + assigned
        self.assertEqual(c["suspended"], 1)
        self.assertEqual({k for k, _ in svc.COUNTER_LABELS}, set(c))

    def test_an_empty_platform_reports_zeroes_not_invented_numbers(self):
        self.assertEqual({v for v in svc.counters(NOW).values()}, {0})

    def test_dashboard_renders_the_same_numbers_for_the_readonly_role(self):
        self.domain("a.example.com", primary=True)
        response = self.get(self.readonly)
        self.assertEqual(response.status_code, 200)
        self.assertIn('data-counter="active">1<', response.content.decode().replace("\n", "").replace("  ", ""))


class InventoryTests(CenterBase):
    def test_filters(self):
        a = self.domain("alpha.example.com")
        DomainInfrastructure.objects.create(domain=a, dns_provider_code="cloudflare", dns_provider_confidence="high", state=Infra.FAILED, assigned_to=self.support)
        b = self.domain("beta.example.org", verified=False)
        c = self.domain("gamma.example.net")
        DomainInfrastructure.objects.create(domain=c, certificate_not_after=NOW + timedelta(days=3), state=Infra.CERTIFICATE_READY)
        names = lambda **kw: sorted(d.hostname for d in svc.inventory(svc.InventoryFilter(**kw), now=NOW))
        self.assertEqual(names(q="alph"), ["alpha.example.com"])
        self.assertEqual(names(q="center-store"), ["alpha.example.com", "beta.example.org", "gamma.example.net"])
        self.assertEqual(names(provider="cloudflare"), ["alpha.example.com"])
        self.assertEqual(names(provider="unknown"), ["beta.example.org", "gamma.example.net"])
        self.assertEqual(names(state="failed"), ["alpha.example.com"])
        self.assertEqual(names(verification="unverified"), ["beta.example.org"])
        self.assertEqual(names(problem="expiring"), ["gamma.example.net"])
        self.assertEqual(names(problem="failed"), ["alpha.example.com"])
        self.assertEqual(names(assigned="any"), ["alpha.example.com"])
        self.assertEqual(names(assigned=f"me:{self.support.pk}"), ["alpha.example.com"])
        self.assertEqual(names(assigned="none"), ["beta.example.org", "gamma.example.net"])
        self.assertEqual(names(q="no-such-thing"), [])
        self.assertTrue(b.pk)

    def test_platform_subdomains_are_not_listed_as_custom_domains(self):
        StoreDomain.objects.create(store=self.store, hostname="x.rastisi.ir", domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN,
                                   verification_status=V.VERIFIED, verified_at=NOW)
        self.assertEqual(svc.counters(NOW)["total"], 0)

    def test_the_page_stays_bounded_with_a_large_inventory(self):
        def count_queries(n):
            StoreDomain.objects.filter(store=self.store).delete()
            StoreDomain.objects.bulk_create([
                StoreDomain(store=self.store, hostname=f"d{n}-{i}.example.com", domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN,
                            verification_status=V.VERIFIED, verified_at=NOW) for i in range(n)
            ])
            self.client.force_login(self.readonly)
            with CaptureQueriesContext(connection) as ctx:
                response = self.client.get("/domain-center/", HTTP_HOST=HOST)
            self.assertEqual(response.status_code, 200)
            return len(ctx)

        small, large = count_queries(30), count_queries(600)
        self.assertEqual(small, large, "queries must not grow with the number of domains (25 rows per page)")
        # The operations panel adds a FIXED set of aggregate queries (agent, queue, monitors, certificates, readiness): 56 in total at the time of
        # writing. The property that matters is the equality above; this ceiling only catches a runaway addition.
        self.assertLess(large, 70)


class DetailTests(CenterBase):
    def test_sensitive_sections_are_permission_gated(self):
        d = self.domain()
        infra = DomainInfrastructure.objects.create(
            domain=d, dns_last_summary={"zone": "example.com", "ns": ["ns1.x.example"], "a": ["203.0.113.10"], "aaaa": [], "cname": [],
                                        "issues": [{"code": "a_incorrect", "severity": "error", "detail": "OPERATOR-ONLY-DETAIL"}]},
        )
        DomainOperation.objects.create(domain=d, hostname=d.hostname, kind=DomainOperation.Kind.INSPECT)
        AuditLogEntry.objects.create(store=self.store, action_code="store.test_event", object_type="StoreDomain", object_id=str(d.pk))
        readonly = self.get(self.readonly, f"/domain-center/{d.pk}/").content.decode()
        self.assertIn("a_incorrect", readonly)
        self.assertNotIn("OPERATOR-ONLY-DETAIL", readonly)
        self.assertNotIn("store.test_event", readonly)
        self.assertNotIn("تاریخچه عملیات زیرساخت", readonly)
        self.assertNotIn('name="action"', readonly)  # no controls without permission
        auditor = self.get(self.auditor, f"/domain-center/{d.pk}/").content.decode()
        self.assertIn("OPERATOR-ONLY-DETAIL", auditor)
        self.assertIn("store.test_event", auditor)
        self.assertIn("تاریخچه عملیات زیرساخت", auditor)
        self.assertNotIn('name="action"', auditor)
        self.assertEqual(infra.pk, DomainInfrastructure.objects.get(domain=d).pk)

    def test_no_secrets_can_appear(self):
        d = self.domain(verified=False, verification_status=V.PENDING, verification_token="SECRET-VERIFY-TOKEN", verification_requested_at=NOW)
        body = self.get(self.owner, f"/domain-center/{d.pk}/").content.decode()
        for forbidden in ("SECRET-VERIFY-TOKEN", "privkey", "PRIVATE KEY"):
            self.assertNotIn(forbidden, body)

    def test_platform_subdomains_have_no_detail_page(self):
        sub = StoreDomain.objects.create(store=self.store, hostname="y.rastisi.ir", domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN,
                                         verification_status=V.VERIFIED, verified_at=NOW)
        self.assertEqual(self.get(self.owner, f"/domain-center/{sub.pk}/").status_code, 404)


class ActionTests(CenterBase):
    def audits(self, domain, suffix):
        return (
            AuditLogEntry.objects.filter(store=domain.store, action_code=f"store.domain_center_{suffix}").count(),
            PlatformAuditLogEntry.objects.filter(action_code=f"platform_admin.domain_center_{suffix}").count(),
        )

    def test_provisioning_retry_inspect_and_renewal_are_real_audited_operations(self):
        d = self.domain(routing_status=StoreDomain.RoutingStatus.CONNECTED)
        self.assertEqual(self.post(self.ops, d, "start_provisioning").status_code, 302)
        op = DomainOperation.objects.get(domain=d, kind=DomainOperation.Kind.PROVISION)
        self.assertEqual(op.status, DomainOperation.Status.PENDING)
        self.assertEqual(op.requested_by, self.ops)
        self.assertEqual(self.audits(d, "provisioning_requested"), (1, 1))
        self.post(self.ops, d, "start_provisioning")  # idempotent
        self.assertEqual(DomainOperation.objects.filter(domain=d, kind=DomainOperation.Kind.PROVISION).count(), 1)

        self.post(self.support, d, "reconcile")
        self.assertTrue(DomainOperation.objects.filter(domain=d, kind=DomainOperation.Kind.INSPECT).exists())

        DomainOperation.objects.filter(pk=op.pk).update(status=DomainOperation.Status.FAILED)
        DomainInfrastructure.objects.filter(domain=d).update(state=Infra.FAILED)
        self.post(self.ops, d, "retry")
        self.assertTrue(DomainOperation.objects.filter(domain=d, kind=DomainOperation.Kind.PROVISION, status=DomainOperation.Status.PENDING).exists())
        self.assertEqual(DomainInfrastructure.objects.get(domain=d).state, Infra.CONFIG_PENDING)

        DomainInfrastructure.objects.filter(domain=d).update(state=Infra.CERTIFICATE_READY)
        self.post(self.ops, d, "renew")
        self.assertTrue(DomainOperation.objects.filter(domain=d, kind=DomainOperation.Kind.RENEW).exists())

    def test_retry_is_refused_when_nothing_failed(self):
        d = self.domain(routing_status=StoreDomain.RoutingStatus.CONNECTED)
        with self.assertRaises(svc.ActionError):
            svc.retry_failed(d, self.ops)

    def test_unsafe_state_is_refused_with_a_clear_message_and_creates_nothing(self):
        d = self.domain(verified=False)
        response = self.post(self.ops, d, "start_provisioning")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(DomainOperation.objects.count(), 0)
        messages = [str(m) for m in response.wsgi_request._messages]
        self.assertTrue(any("ownership_not_verified" in m for m in messages))

    def test_suspension_denies_routing_reversibly_and_is_audited(self):
        d = self.domain(primary=True)
        d = StoreDomain.objects.select_related("store").get(pk=d.pk)
        self.assertEqual(serving_mode(d, enforce_activation=True), ServingMode.FULL)
        self.assertEqual(self.post(self.ops, d, "suspend", confirm_hostname="WRONG.example.com").status_code, 302)
        self.assertFalse(DomainInfrastructure.objects.filter(domain=d, suspended_at__isnull=False).exists())  # typed confirmation is mandatory
        self.post(self.ops, d, "suspend", confirm_hostname=d.hostname, reason="abuse")
        d = StoreDomain.objects.select_related("store").get(pk=d.pk)
        self.assertEqual(serving_mode(d, enforce_activation=False), ServingMode.DENIED)
        self.assertEqual(self.audits(d, "suspended"), (1, 1))
        self.post(self.ops, d, "restore")
        d = StoreDomain.objects.select_related("store").get(pk=d.pk)
        self.assertEqual(serving_mode(d, enforce_activation=True), ServingMode.FULL)
        self.assertEqual(self.audits(d, "restored"), (1, 1))
        self.assertTrue(StoreDomain.objects.get(pk=d.pk).is_primary)  # nothing else changed

    @override_settings(RASTISI_DYNAMIC_HOST_ADMISSION_ENABLED=True, RASTISI_ADMIN_DOMAIN_SUFFIX="rastisi.ir")
    def test_a_suspended_static_host_is_refused_by_the_admission_layer(self):
        with override_settings(ALLOWED_HOSTS=[HOST, "testserver", "shop.example.com"]):
            d = self.domain(primary=True)
            self.assertEqual(self.client.get("/robots.txt", HTTP_HOST="shop.example.com").status_code, 200)
            svc.suspend(d, self.ops)
            self.assertEqual(self.client.get("/robots.txt", HTTP_HOST="shop.example.com").status_code, 404)

    def test_disconnect_restores_the_previous_address_keeps_all_data_and_queues_edge_removal(self):
        platform = StoreDomain.objects.create(
            store=self.store, hostname="center.rastisi.ir", domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN,
            verification_status=V.VERIFIED, verified_at=NOW, is_primary=False,
        )
        d = self.domain(primary=True)
        DomainInfrastructure.objects.create(domain=d, state=Infra.CERTIFICATE_READY, config_sha256="a" * 64)
        self.assertEqual(self.post(self.ops, d, "disconnect", confirm_hostname=d.hostname).status_code, 302)
        d.refresh_from_db()
        platform.refresh_from_db()
        infra = DomainInfrastructure.objects.get(domain=d)
        self.assertFalse(d.is_primary)
        self.assertIsNone(d.retired_at)               # the row and its ownership are kept
        self.assertEqual(d.verification_status, V.VERIFIED)
        self.assertTrue(platform.is_primary)          # previous safe storefront address restored
        self.assertIsNotNone(infra.suspended_at)
        self.assertEqual(infra.suspension_reason, "disconnected")
        self.assertEqual(infra.state, Infra.REMOVING)
        self.assertTrue(DomainOperation.objects.filter(domain=d, kind=DomainOperation.Kind.REMOVE).exists())
        self.assertEqual(self.audits(d, "disconnected"), (1, 1))
        self.assertEqual(Store.objects.get(pk=self.store.pk).status, Store.Status.ACTIVE)
        self.assertEqual(StoreDomain.objects.filter(store=self.store, is_primary=True).count(), 1)

    def test_assignment_needs_the_assign_permission_and_a_center_user(self):
        d = self.domain()
        self.post(self.support, d, "assign", specialist_id=self.support.pk)
        self.assertEqual(DomainInfrastructure.objects.get(domain=d).assigned_to, self.support)
        self.assertEqual(self.audits(d, "support_assigned"), (1, 1))
        self.post(self.ops, d, "assign", specialist_id=self.nobody.pk)
        self.assertEqual(DomainInfrastructure.objects.get(domain=d).assigned_to, self.support)  # a user without center access cannot be assigned
        self.post(self.support, d, "unassign")
        self.assertIsNone(DomainInfrastructure.objects.get(domain=d).assigned_to)

    def test_refresh_dns_is_rate_limited_and_audited(self):
        from apps.stores.tests.test_dns_diagnostics import FakeClient, zone

        d = self.domain(verified=False, verification_status=V.PENDING, verification_token="abc123", verification_requested_at=NOW)
        client = zone(FakeClient(), txt=())
        svc.refresh_dns(d, self.ops, client)
        with self.assertRaises(svc.ActionError):
            svc.refresh_dns(d, self.ops, client)
        self.assertEqual(self.audits(d, "dns_refreshed"), (1, 1))

    def test_view_refresh_uses_the_real_client_class_and_survives_a_dns_outage(self):
        d = self.domain(verified=False, verification_status=V.PENDING, verification_token="abc123", verification_requested_at=NOW)
        broken = mock.MagicMock()
        broken.query.return_value = __import__("apps.stores.services.dns_diagnostics", fromlist=["DnsAnswer"]).DnsAnswer("timeout")
        with mock.patch("apps.portal.platform_admin_domain_center.DnsPythonClient", return_value=broken):
            self.assertEqual(self.post(self.ops, d, "refresh_dns").status_code, 302)
        d.refresh_from_db()
        self.assertEqual(d.verification_status, V.PENDING)

    def test_audit_payloads_never_contain_credentials(self):
        d = self.domain(routing_status=StoreDomain.RoutingStatus.CONNECTED)
        self.post(self.ops, d, "start_provisioning")
        self.post(self.ops, d, "suspend", confirm_hostname=d.hostname, reason="abuse")
        dump = " ".join(
            f"{e.before_summary} {e.after_summary} {e.metadata}" for e in AuditLogEntry.objects.filter(store=self.store)
        ) + " ".join(f"{e.before_summary} {e.after_summary} {e.metadata}" for e in PlatformAuditLogEntry.objects.all())
        for forbidden in ("password", "private key", "token", "secret"):
            self.assertNotIn(forbidden, dump.lower())
