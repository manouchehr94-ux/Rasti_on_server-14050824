"""Phase 4 service layer: customer status, exact copyable DNS actions, skip-what-is-correct, no name-server default."""

from django.test import TestCase, override_settings
from django.utils import timezone

from apps.stores.models import DomainInfrastructure, Store, StoreDomain
from apps.stores.services import dns_diagnostics as dd
from apps.stores.services import domain_customer_plan as plan
from apps.stores.tests.test_dns_diagnostics import FakeClient, ok, zone

V = StoreDomain.VerificationStatus
A_TARGET, AAAA_TARGET, CNAME_TARGET = "203.0.113.10", "2001:db8::10", "edge.rastisi.test"


def make_domain(store, hostname="shop.example.com", **kw):
    fields = dict(store=store, hostname=hostname, domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN,
                  verification_status=V.PENDING, verification_token="abc123", verification_requested_at=timezone.now())
    fields.update(kw)
    return StoreDomain.objects.create(**fields)


def analyse(domain, client):
    from apps.stores.services.domain_monitor_service import build_expected

    expected = build_expected(domain)
    discovery = dd.discover(domain.hostname, client, verification_name=expected.verification_name)
    return discovery, dd.classify(discovery, expected)


@override_settings(RASTISI_CUSTOM_DOMAIN_A_TARGETS=(A_TARGET,), RASTISI_CUSTOM_DOMAIN_AAAA_TARGETS=(), RASTISI_CUSTOM_DOMAIN_CNAME_TARGET="")
class StatusTests(TestCase):
    def setUp(self):
        self.store = Store.objects.create(name="P", slug="plan-store", status=Store.Status.ACTIVE)

    def state(self, domain, infra=None, issues=(), **kw):
        domain.refresh_from_db()
        return plan.customer_state(domain, infra, issues, **kw).code

    def test_the_ten_states_exist_with_persian_titles_and_no_internals(self):
        self.assertEqual(len(plan.STATES), 10)
        for code, (title, detail) in plan.STATES.items():
            self.assertTrue(any("\u0600" <= ch <= "\u06ff" for ch in title + detail), code)
            for forbidden in ("Traceback", "dns.", "nginx", "certbot", "Exception"):
                self.assertNotIn(forbidden, title + detail)

    def test_lifecycle_walk(self):
        d = make_domain(self.store, verification_status=V.UNVERIFIED, verification_token="", verification_requested_at=None)
        self.assertEqual(self.state(d), "request_received")
        StoreDomain.objects.filter(pk=d.pk).update(verification_status=V.PENDING, verification_token="abc123", verification_requested_at=timezone.now())
        self.assertEqual(self.state(d), "action_required")  # nothing checked yet: the TXT record is the one small action
        self.assertEqual(self.state(d, issues=[dd.DnsIssue(dd.PROPAGATION_PENDING, "info")], discovered=True), "checking")
        self.assertEqual(self.state(d, issues=[dd.DnsIssue(dd.TXT_MISSING, "error")], discovered=True), "action_required")
        StoreDomain.objects.filter(pk=d.pk).update(verification_status=V.VERIFIED, verified_at=timezone.now(), verification_token="")
        self.assertEqual(self.state(d, issues=[dd.DnsIssue(dd.A_INCORRECT, "error")], discovered=True), "action_required")
        self.assertEqual(self.state(d, issues=[dd.DnsIssue(dd.TIMEOUT, "warning")], discovered=True), "checking")
        self.assertEqual(self.state(d, issues=[dd.DnsIssue(dd.PLATFORM_CONFIG, "error")], discovered=True), "resolving_problem")
        StoreDomain.objects.filter(pk=d.pk).update(routing_status=StoreDomain.RoutingStatus.CONNECTED)
        S = DomainInfrastructure.State
        infra = DomainInfrastructure.objects.create(domain=d, state=S.CONFIG_PENDING)
        self.assertEqual(self.state(d, infra), "preparing_domain")
        for s, expected in ((S.HTTP_READY, "preparing_secure"), (S.CERTIFICATE_PENDING, "preparing_secure")):
            infra.state = s
            self.assertEqual(self.state(d, infra), expected)
        infra.state = S.CERTIFICATE_READY
        StoreDomain.objects.filter(pk=d.pk).update(tls_status=StoreDomain.TlsStatus.READY)
        self.assertEqual(self.state(d, infra), "ready_for_confirmation")
        StoreDomain.objects.filter(pk=d.pk).update(is_primary=True)
        result = plan.customer_state(StoreDomain.objects.get(pk=d.pk), infra)
        self.assertEqual((result.code, result.show_setup_guide, result.action_required), ("active", False, False))

    def test_unrecoverable_states_offer_assistance(self):
        d = make_domain(self.store, verification_status=V.VERIFIED, verified_at=timezone.now(), verification_token="")
        infra = DomainInfrastructure.objects.create(domain=d, state=DomainInfrastructure.State.FAILED)
        result = plan.customer_state(d, infra)
        self.assertEqual((result.code, result.offer_assistance), ("support_required", True))
        self.assertEqual(plan.customer_state(d, None, monitor_expired=True).code, "support_required")

    def test_a_retried_provisioning_error_is_a_temporary_problem_not_support(self):
        d = make_domain(self.store, verification_status=V.VERIFIED, verified_at=timezone.now(), verification_token="",
                        routing_status=StoreDomain.RoutingStatus.CONNECTED)
        infra = DomainInfrastructure.objects.create(domain=d, state=DomainInfrastructure.State.CONFIG_PENDING, last_error_category="ca_rate_limited")
        self.assertEqual(plan.customer_state(d, infra).code, "resolving_problem")


@override_settings(RASTISI_CUSTOM_DOMAIN_A_TARGETS=(A_TARGET,), RASTISI_CUSTOM_DOMAIN_AAAA_TARGETS=(), RASTISI_CUSTOM_DOMAIN_CNAME_TARGET="")
class PlanTests(TestCase):
    def setUp(self):
        self.store = Store.objects.create(name="P", slug="plan-store-2", status=Store.Status.ACTIVE)

    def test_before_any_check_it_lists_exact_values_from_the_domain_token_and_configured_targets(self):
        d = make_domain(self.store, "example.com", verification_token="tok999")
        result = plan.build_connection_plan(d)
        by_key = {s.key: s for s in result.steps}
        txt = by_key["ownership"].records[0]
        self.assertEqual((txt.type, txt.host, txt.host_full, txt.value), ("TXT", "_rastisi-verify", "_rastisi-verify.example.com", "rastisi-verify=tok999"))
        a = by_key["routing"].records[0]
        self.assertEqual((a.type, a.host, a.value, a.action), ("A", "@", A_TARGET, "create"))
        self.assertTrue(result.external_action_needed)
        self.assertFalse(result.name_server_change)
        self.assertNotIn("1.2.3.4", repr(result))  # no demonstration values

    def test_subdomain_uses_relative_hosts_and_cname_when_a_cname_target_is_configured(self):
        d = make_domain(self.store, "shop.example.com", verification_status=V.VERIFIED, verified_at=timezone.now(), verification_token="")
        with override_settings(RASTISI_CUSTOM_DOMAIN_CNAME_TARGET=CNAME_TARGET):
            record = plan.build_connection_plan(d).steps[0].records[0]
        self.assertEqual((record.type, record.host, record.value), ("CNAME", "shop", CNAME_TARGET))

    def test_correct_records_are_skipped_and_only_the_remaining_action_is_shown(self):
        d = make_domain(self.store)
        discovery, issues = analyse(d, zone(FakeClient(), a=("192.0.2.77",)))  # TXT is right, A is wrong
        result = plan.build_connection_plan(d, discovery, issues)
        self.assertEqual({s.key: s.status for s in result.steps}, {"ownership": "ok", "routing": "update"})
        record = result.pending[0].records[0]
        self.assertEqual((record.action, record.value, record.replaces), ("update", A_TARGET, "192.0.2.77"))
        discovery, issues = analyse(d, zone(FakeClient()))  # everything right
        StoreDomain.objects.filter(pk=d.pk).update(routing_status=StoreDomain.RoutingStatus.CONNECTED)
        d.refresh_from_db()
        result = plan.build_connection_plan(d, discovery, issues)
        self.assertEqual([s.status for s in result.steps], ["ok", "ok"])
        self.assertFalse(result.external_action_needed)

    def test_wrong_txt_is_an_update_missing_txt_is_a_create(self):
        d = make_domain(self.store)
        wrong = plan.build_connection_plan(d, *analyse(d, zone(FakeClient(), txt=("rastisi-verify=OLD",))))
        missing = plan.build_connection_plan(d, *analyse(d, zone(FakeClient(), txt=())))
        self.assertEqual(wrong.steps[0].status, "update")
        self.assertEqual(missing.steps[0].status, "create")

    def test_propagation_pending_asks_the_customer_for_nothing(self):
        d = make_domain(self.store)
        result = plan.build_connection_plan(d, *analyse(d, zone(FakeClient(), rec_txt=False)))
        self.assertEqual(result.steps[0].status, "ok")

    def test_unexpected_ipv6_is_shown_as_a_remove_not_a_blanket_delete(self):
        d = make_domain(self.store, verification_status=V.VERIFIED, verified_at=timezone.now(), verification_token="")
        result = plan.build_connection_plan(d, *analyse(d, zone(FakeClient(), aaaa=("2001:db8:ffff::1",), txt=())))
        actions = [(r.action, r.type) for r in result.steps[0].records]
        self.assertIn(("remove", "AAAA"), actions)
        self.assertEqual([a for a in actions if a[0] == "remove"], [("remove", "AAAA")])  # never "delete everything"

    def test_ipv6_target_is_listed_when_configured(self):
        d = make_domain(self.store, "example.com", verification_status=V.VERIFIED, verified_at=timezone.now(), verification_token="")
        with override_settings(RASTISI_CUSTOM_DOMAIN_AAAA_TARGETS=(AAAA_TARGET,)):
            types = [(r.type, r.value) for r in plan.build_connection_plan(d).steps[0].records]
        self.assertEqual(types, [("A", A_TARGET), ("AAAA", AAAA_TARGET)])

    def test_name_server_change_is_never_the_default_even_for_a_broken_delegation(self):
        d = make_domain(self.store)
        client = zone(FakeClient())
        for ns_ip in ("93.184.216.1", "93.184.216.2"):
            client.set("example.com", "SOA", dd.DnsAnswer("refused"), server=ns_ip)
        result = plan.build_connection_plan(d, *analyse(d, client))
        self.assertFalse(result.name_server_change)
        self.assertIn("ایمیل", result.name_server_note)

    def test_provider_naming_only_for_verified_facts_and_guide_is_generic(self):
        d = make_domain(self.store)
        cf = plan.build_connection_plan(d, *analyse(d, zone(FakeClient(), ns=("ada.ns.cloudflare.com", "bob.ns.cloudflare.com"))))
        self.assertEqual((cf.provider_is_verified_fact, cf.provider_name), (True, "کلودفلر"))
        aws = plan.build_connection_plan(d, *analyse(d, zone(FakeClient(), ns=("ns-123.awsdns-45.com", "ns-124.awsdns-46.net"))))
        self.assertEqual((aws.provider_is_verified_fact, aws.provider_name), (False, ""))  # appears-to-be is never stated as fact
        unknown = plan.build_connection_plan(d, *analyse(d, zone(FakeClient())))
        self.assertEqual(unknown.provider_name, "")
        for result in (cf, aws, unknown):
            self.assertFalse(result.guide_is_provider_specific)  # no verified provider guide exists yet
            self.assertEqual(result.guide_lines, plan.GENERIC_GUIDE)

    def test_missing_platform_targets_are_a_platform_message_with_no_customer_action(self):
        d = make_domain(self.store, verification_status=V.VERIFIED, verified_at=timezone.now(), verification_token="")
        with override_settings(RASTISI_CUSTOM_DOMAIN_A_TARGETS=(), RASTISI_CUSTOM_DOMAIN_CNAME_TARGET=""):
            result = plan.build_connection_plan(d)
        self.assertTrue(result.platform_error)
        self.assertEqual(result.steps, [])
        self.assertFalse(result.external_action_needed)

    def test_instructions_never_ask_to_delete_all_records_or_change_name_servers_by_default(self):
        d = make_domain(self.store)
        text = " ".join(plan.GENERIC_GUIDE) + plan.PROXY_NOTE
        self.assertIn("MX", text)  # existing e-mail records are explicitly protected
        self.assertNotIn("حذف همه", text)
        self.assertEqual(plan.build_connection_plan(d).name_server_note, "")
