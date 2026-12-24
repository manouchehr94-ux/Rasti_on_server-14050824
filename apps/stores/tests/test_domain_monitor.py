"""Phase 3: automatic propagation monitoring, storefront identity verification and the dnspython adapter."""

import os
import shutil
import tempfile
from datetime import datetime, timedelta, timezone as dt_tz
from types import SimpleNamespace
from unittest import mock

import dns.exception
import dns.flags
import dns.message
import dns.resolver
import dns.rrset
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.stores.middleware import DOMAIN_CHECK_PATH, domain_identity_proof
from apps.stores.models import DomainInfrastructure, DomainOperation, Store, StoreDomain
from apps.stores.services import dns_diagnostics as dd
from apps.stores.services import domain_identity_service as identity
from apps.stores.services import domain_monitor_service as monitor
from apps.stores.services import netsafe
from apps.stores.services.dns_client import DnsPythonClient
from apps.stores.tests.test_dns_diagnostics import HOST, NS1, NS2, NS_IP, OURS, TOKEN, VNAME, FakeClient, ok, zone

V = StoreDomain.VerificationStatus
T0 = datetime(2027, 1, 15, 12, 0, tzinfo=dt_tz.utc)
TXT_PATCH = "apps.stores.services.domain_verification_service._txt_records_match"


class MonitorBase(TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="mon-spool-")
        os.makedirs(f"{self.tmp}/pending")
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        override = override_settings(
            RASTISI_CUSTOM_DOMAIN_A_TARGETS=(OURS,), RASTISI_CUSTOM_DOMAIN_CNAME_TARGET="", RASTISI_EDGE_SPOOL_DIR=self.tmp,
        )
        override.enable()
        self.addCleanup(override.disable)
        self.store = Store.objects.create(name="Mon", slug="mon-store", status=Store.Status.ACTIVE)
        self.domain = StoreDomain.objects.create(
            store=self.store, hostname=HOST, domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN,
            verification_status=V.PENDING, verification_token="abc123", verification_requested_at=timezone.now(),
        )

    def infra(self):
        return DomainInfrastructure.objects.get(domain=self.domain)

    def reload(self):
        self.domain.refresh_from_db()
        return self.domain


class SchedulingTests(MonitorBase):
    def test_start_is_idempotent_and_does_not_reset_progress(self):
        monitor.start_monitoring(self.domain, now=T0)
        infra = self.infra()
        self.assertEqual((infra.dns_monitor_state, infra.dns_next_check_at, infra.dns_monitor_expires_at), ("waiting", T0, T0 + monitor.MONITOR_LIFETIME))
        DomainInfrastructure.objects.filter(pk=infra.pk).update(dns_check_attempts=4)
        monitor.start_monitoring(self.domain, now=T0 + timedelta(minutes=5))
        self.assertEqual(self.infra().dns_check_attempts, 4)

    def test_backoff_grows_then_caps(self):
        delays = [monitor._next_delay(n).total_seconds() for n in range(1, 14)]
        self.assertEqual(delays[:9], [60, 120, 300, 600, 1800, 3600, 7200, 14400, 21600])
        self.assertEqual(set(delays[9:]), {21600})

    def test_missing_txt_keeps_waiting_with_growing_delays_and_never_verifies(self):
        client = zone(FakeClient(), txt=())
        monitor.start_monitoring(self.domain, now=T0)
        now, seen = T0, []
        for _ in range(3):
            result = monitor.check_now(self.domain, client, now=now)
            seen.append((result.outcome, result.next_check_at - now))
            now = result.next_check_at
        self.assertEqual(seen, [("waiting", timedelta(seconds=60)), ("waiting", timedelta(seconds=120)), ("waiting", timedelta(seconds=300))])
        self.assertEqual(self.reload().verification_status, V.PENDING)
        self.assertEqual(self.infra().dns_last_issue_code, dd.TXT_MISSING)
        self.assertEqual(result.issues[0].customer_message, dd.CUSTOMER_MESSAGES[dd.TXT_MISSING])

    def test_only_due_waiting_domains_are_picked_up_and_one_failure_does_not_stop_the_rest(self):
        other = StoreDomain.objects.create(
            store=self.store, hostname="b.example.org", domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN,
            verification_status=V.PENDING, verification_token="zzz", verification_requested_at=timezone.now(),
        )
        monitor.start_monitoring(self.domain, now=T0)
        monitor.start_monitoring(other, now=T0)
        DomainInfrastructure.objects.filter(domain=other).update(dns_next_check_at=T0 + timedelta(hours=1))
        client = mock.MagicMock()
        client.query.side_effect = RuntimeError("resolver exploded")
        counts = monitor.run_due(client, now=T0)
        self.assertEqual(counts, {"checked": 0, "ready": 0, "expired": 0, "errors": 1})
        self.assertEqual(self.infra().dns_next_check_at, T0 + timedelta(minutes=10))
        self.assertEqual(DomainInfrastructure.objects.get(domain=other).dns_next_check_at, T0 + timedelta(hours=1))


class OutcomeTests(MonitorBase):
    def test_lost_entitlement_cancels_monitor_without_provisioning(self):
        from apps.subscriptions.services import enforcement
        with mock.patch(TXT_PATCH, return_value=True), mock.patch.object(
            enforcement, "enforce_feature", side_effect=enforcement.FeatureNotAvailable("domains_custom")
        ):
            result = monitor.check_now(self.domain, zone(FakeClient()), now=T0)
        self.assertEqual(result.outcome, "cancelled")
        self.assertFalse(DomainOperation.objects.filter(domain=self.domain).exists())

    def test_correct_txt_and_targets_verify_route_and_request_provisioning_but_do_not_activate(self):
        client = zone(FakeClient())
        with mock.patch(TXT_PATCH, return_value=True):
            result = monitor.check_now(self.domain, client, now=T0)
        domain = self.reload()
        self.assertEqual(result.outcome, "ready")
        self.assertTrue(result.provisioning_requested)
        self.assertEqual((domain.verification_status, domain.routing_status, domain.routing_checked_at), (V.PROVED, StoreDomain.RoutingStatus.CONNECTED, T0))
        self.assertFalse(domain.is_primary)
        op = DomainOperation.objects.get(domain=domain)
        self.assertEqual((op.kind, op.status), (DomainOperation.Kind.PROVISION, DomainOperation.Status.PENDING))
        self.assertEqual(self.infra().dns_monitor_state, "ready")
        self.assertIsNone(self.infra().dns_next_check_at)

    def test_txt_present_but_targets_wrong_verifies_ownership_but_waits_for_dns(self):
        client = zone(FakeClient(), a=("192.0.2.9",))
        with mock.patch(TXT_PATCH, return_value=True):
            result = monitor.check_now(self.domain, client, now=T0)
        domain = self.reload()
        self.assertEqual(result.outcome, "waiting")
        self.assertEqual((domain.verification_status, domain.routing_status), (V.PROVED, StoreDomain.RoutingStatus.NOT_CONNECTED))
        self.assertEqual(self.infra().dns_last_issue_code, dd.A_INCORRECT)
        self.assertEqual(DomainOperation.objects.count(), 0)

    def test_a_dns_outage_never_unverifies_unroutes_or_removes_anything(self):
        StoreDomain.objects.filter(pk=self.domain.pk).update(
            verification_status=V.VERIFIED, verified_at=T0, verification_token="",
            routing_status=StoreDomain.RoutingStatus.CONNECTED, routing_checked_at=T0 - timedelta(hours=1),
        )
        client = FakeClient()
        client.set("example.com", "NS", dd.DnsAnswer("timeout"))
        before = StoreDomain.objects.values().get(pk=self.domain.pk)
        for _ in range(3):
            result = monitor.check_now(self.domain, client, now=T0)
        after = StoreDomain.objects.values().get(pk=self.domain.pk)
        self.assertEqual(result.outcome, "waiting")
        self.assertEqual({k: v for k, v in after.items() if k != "updated_at"}, {k: v for k, v in before.items() if k != "updated_at"})
        self.assertIn(self.infra().dns_last_issue_code, (dd.TIMEOUT,))

    def test_wrong_target_on_a_verified_domain_marks_routing_but_keeps_ownership(self):
        StoreDomain.objects.filter(pk=self.domain.pk).update(
            verification_status=V.VERIFIED, verified_at=T0, verification_token="",
            routing_status=StoreDomain.RoutingStatus.CONNECTED,
        )
        monitor.check_now(self.domain, zone(FakeClient(), a=("192.0.2.9",), txt=()), now=T0)
        domain = self.reload()
        self.assertEqual((domain.verification_status, domain.routing_status), (V.VERIFIED, StoreDomain.RoutingStatus.NOT_CONNECTED))
        self.assertIsNone(domain.retired_at)

    def test_adopted_manual_domains_are_monitored_but_never_auto_provisioned(self):
        StoreDomain.objects.filter(pk=self.domain.pk).update(verification_status=V.VERIFIED, verified_at=T0, verification_token="")
        DomainInfrastructure.objects.create(domain=self.domain, adopted_at=T0)
        result = monitor.check_now(self.domain, zone(FakeClient(), txt=()), now=T0)
        self.assertEqual(result.outcome, "ready")
        self.assertFalse(result.provisioning_requested)
        self.assertEqual(DomainOperation.objects.count(), 0)

    def test_monitoring_expires_after_the_lifetime_without_touching_ownership(self):
        monitor.start_monitoring(self.domain, now=T0)
        late = T0 + monitor.MONITOR_LIFETIME + timedelta(minutes=1)
        result = monitor.check_now(self.domain, zone(FakeClient(), txt=()), now=late)
        self.assertEqual(result.outcome, "expired")
        infra = self.infra()
        self.assertEqual((infra.dns_monitor_state, infra.dns_next_check_at), ("expired", None))
        self.assertEqual(self.reload().verification_status, V.PENDING)

    def test_suspended_store_or_retired_domain_cancels_monitoring(self):
        monitor.start_monitoring(self.domain, now=T0)
        Store.objects.filter(pk=self.store.pk).update(status=Store.Status.SUSPENDED)
        self.assertEqual(monitor.check_now(self.domain, FakeClient(), now=T0).outcome, "cancelled")
        self.assertEqual(self.infra().dns_monitor_state, "cancelled")

    def test_manual_recheck_is_rate_limited(self):
        client = zone(FakeClient(), txt=())
        monitor.check_now(self.domain, client, now=T0, manual=True)
        with self.assertRaises(monitor.RecheckTooSoon) as ctx:
            monitor.check_now(self.domain, client, now=T0 + timedelta(seconds=10), manual=True)
        self.assertGreater(ctx.exception.retry_in_seconds, 0)
        monitor.check_now(self.domain, client, now=T0 + timedelta(seconds=31), manual=True)
        monitor.check_now(self.domain, client, now=T0 + timedelta(seconds=32))  # the scheduler itself is never rate-limited this way

    def test_the_monitor_cannot_activate_or_run_commands(self):
        source = open(monitor.__file__, encoding="utf-8").read()
        for forbidden in ("activate_custom_domain", "DomainActivationGrant", "issue_activation_grant", "subprocess", "socket"):
            self.assertNotIn(forbidden, source)


class IdentityTests(MonitorBase):
    def result(self, **kw):
        base = dict(ok=True, status=200, headers={}, body=b"", address="8.8.8.8", category="", detail="")
        base.update(kw)
        return netsafe.HttpProbeResult(**base)

    def body(self, nonce, store=None):
        import json

        return json.dumps({"v": 1, "hostname": HOST, "proof": domain_identity_proof(HOST, store or self.store, nonce)}).encode()

    def verify(self, **kw):
        with mock.patch.object(netsafe, "http_get", return_value=self.result(**kw)) as get:
            out = identity.verify_storefront_identity(self.domain, nonce="n0nce" * 3)
        return out, get

    def test_matching_proof_is_accepted_and_the_request_is_a_safe_probe_of_the_hostname(self):
        out, get = self.verify(body=self.body("n0nce" * 3))
        self.assertTrue(out.ok)
        self.assertEqual(get.call_args.args[0], HOST)
        self.assertEqual(get.call_args.args[1], f"{DOMAIN_CHECK_PATH}?nonce={'n0nce' * 3}")

    def test_each_failure_is_classified_and_customer_text_hides_internals(self):
        other = Store.objects.create(name="Other", slug="other-ident", status=Store.Status.ACTIVE)
        cases = [
            (dict(ok=False, status=0, category="prohibited_destination", detail="169.254.169.254"), identity.UNREACHABLE),
            (dict(status=302, headers={"location": "https://elsewhere.example/"}), identity.REDIRECT),
            (dict(status=503), identity.WRONG_STATUS),
            (dict(body=b"<html>"), identity.BAD_RESPONSE),
            (dict(body=b'{"proof": 5}'), identity.WRONG_STORE),
            (dict(body=self.body("n0nce" * 3, store=other)), identity.WRONG_STORE),
        ]
        for kw, code in cases:
            with self.subTest(code=code, kw=list(kw)):
                out, _ = self.verify(**kw)
                self.assertEqual((out.ok, out.code), (False, code))
                self.assertNotIn("169.254", out.customer_message)


class DnsPythonClientTests(TestCase):
    def response(self, name, rtype, text, *, aa=True):
        query = dns.message.make_query(name, rtype)
        response = dns.message.make_response(query)
        if aa:
            response.flags |= dns.flags.AA
        response.answer.append(dns.rrset.from_text(name, 300, "IN", rtype, text))
        return response

    def test_direct_query_parses_values_and_authority(self):
        client = DnsPythonClient()
        for rtype, text, expected in (
            ("A", "203.0.113.10", ("203.0.113.10",)),
            ("CNAME", "Edge.Rastisi.Test.", ("edge.rastisi.test",)),
            ("TXT", '"rastisi-verify=" "abc"', ("rastisi-verify=abc",)),
            ("CAA", '0 issue "letsencrypt.org"', ('0 issue "letsencrypt.org"',)),
        ):
            with self.subTest(rtype), mock.patch("dns.query.udp", return_value=self.response("shop.example.com.", rtype, text)):
                answer = client.query("shop.example.com", rtype, server="93.184.216.1")
            self.assertEqual((answer.status, answer.values, answer.authoritative), ("ok", expected, True))

    def test_direct_query_error_statuses_and_empty_answers(self):
        client = DnsPythonClient()
        for rcode, status in ((3, "nxdomain"), (2, "servfail"), (5, "refused")):
            query = dns.message.make_query("shop.example.com.", "A")
            response = dns.message.make_response(query)
            response.set_rcode(rcode)
            with mock.patch("dns.query.udp", return_value=response):
                self.assertEqual(client.query("shop.example.com", "A", server="93.184.216.1").status, status)
        empty = dns.message.make_response(dns.message.make_query("shop.example.com.", "A"))
        empty.flags |= dns.flags.AA
        with mock.patch("dns.query.udp", return_value=empty):
            answer = client.query("shop.example.com", "A", server="93.184.216.1")
        self.assertEqual((answer.status, answer.authoritative), ("nodata", True))
        with mock.patch("dns.query.udp", side_effect=dns.exception.Timeout()):
            self.assertEqual(client.query("shop.example.com", "A", server="93.184.216.1").status, "timeout")
        with mock.patch("dns.query.udp", side_effect=OSError("boom")):
            self.assertEqual(client.query("shop.example.com", "A", server="93.184.216.1").status, "error")

    def test_a_private_or_loopback_server_is_never_contacted(self):
        client = DnsPythonClient()
        with mock.patch("dns.query.udp", side_effect=AssertionError("must not send")), mock.patch("dns.query.tcp", side_effect=AssertionError("must not send")):
            for server in ("10.0.0.1", "127.0.0.1", "169.254.169.254", "::1", "192.168.1.1"):
                self.assertEqual(client.query("shop.example.com", "A", server=server).status, "error", server)

    def test_recursive_failures_map_to_distinct_statuses(self):
        client = DnsPythonClient()
        for exc, status in ((dns.resolver.NXDOMAIN(), "nxdomain"), (dns.resolver.NoNameservers(), "servfail"), (dns.exception.Timeout(), "timeout")):
            with self.subTest(status), mock.patch.object(dns.resolver.Resolver, "resolve", side_effect=exc):
                self.assertEqual(client.query("shop.example.com", "A").status, status)

    def test_recursive_answer_for_another_owner_name_is_not_treated_as_the_hostnames_own_record(self):
        rrset = dns.rrset.from_text("edge.rastisi.test.", 60, "IN", "A", "203.0.113.10")
        with mock.patch.object(dns.resolver.Resolver, "resolve", return_value=SimpleNamespace(rrset=rrset)):
            self.assertEqual(DnsPythonClient().query("shop.example.com", "A").status, "nodata")
        own = dns.rrset.from_text("shop.example.com.", 60, "IN", "A", "203.0.113.10")
        with mock.patch.object(dns.resolver.Resolver, "resolve", return_value=SimpleNamespace(rrset=own)):
            answer = DnsPythonClient().query("shop.example.com", "A")
        self.assertEqual((answer.status, answer.values, answer.authoritative), ("ok", ("203.0.113.10",), False))

    def test_discovery_uses_only_dns_queries_to_validated_addresses(self):
        client = zone(FakeClient())
        dd.discover(HOST, client, verification_name=VNAME)
        servers = {call[2] for call in client.calls if call[2]}
        self.assertEqual(servers, {NS_IP[NS1], NS_IP[NS2]})
        self.assertTrue(ok("x").values)
