"""Comprehensive regression tests for PR #51 infrastructure hardening (INF-02 through INF-11).

Covers all 10 reproduced DNS planner/diagnostics/verification defects, Cloudflare metadata preservation,
capability gating, durable credential-free operation journaling without DB locks during external I/O,
monitor provisioning-retry safety, fresh storefront identity & generation checks, assist evidence
separation & spool-independent expiry, merchant cancel/disconnect/reconnect with durable pending edge
cleanup, and truthful customer state / UX backend contract.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from contextlib import contextmanager
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.dashboard.services import domain_wizard_service
from apps.stores.models import DomainOwnershipPeriod
from apps.stores.models import DomainAssistRequest, DomainInfrastructure, Store, StoreDomain, StoreMembership
from apps.stores.services import cloudflare_adapter as cf
from apps.stores.services import dns_diagnostics as dd
from apps.stores.services.dns_client import DnsAnswer
from apps.stores.services import dns_provider_adapters as dpa
from apps.stores.services import domain_assist_service as assist
from apps.stores.services import domain_center_service as center
from apps.stores.services import domain_customer_plan as customer_plan
from apps.stores.services import domain_identity_service as identity_svc
from apps.stores.services import domain_monitor_service as monitor
from apps.stores.services import domain_provider_connection as conn
from apps.stores.services import domain_provider_guides as guides
from apps.stores.services import domain_provisioning_service as provisioning
from apps.stores.services import domain_verification_service as dvs
from apps.stores.services import provider_verification as pv
from apps.stores.tests.test_cloudflare_adapter import TOKEN, FakeCloudflare, make_server
from apps.stores.tests.test_domain_assist import AssistBase


class DnsPlannerAndDiagnosticsHardeningTests(TestCase):
    """INF-02: regression coverage for all 10 reproduced DNS planner/diagnostics/guidance defects."""

    def test_defect_01_protected_intent_rejected_even_when_absent(self):
        plan = dpa.plan_changes([], [dpa.DnsRecord("TXT", "example.com", "v=spf1 ~all")])
        self.assertTrue(plan.blocked)
        self.assertEqual(plan.steps, [])
        self.assertTrue(any("protected" in why for _, why in plan.conflicts))

    def test_defect_02_cname_exclusivity_blocked_by_mx_or_ns(self):
        existing = [dpa.DnsRecord("MX", "shop.example.com", "10 mail.example.com", record_id="mx1")]
        plan = dpa.plan_changes(existing, [dpa.DnsRecord("CNAME", "shop.example.com", "edge.rastisi.ir")])
        self.assertTrue(plan.blocked)
        self.assertEqual(plan.steps, [])

    def test_defect_03_unrelated_txt_coexists_without_conflict_or_overwrite(self):
        existing = [dpa.DnsRecord("TXT", "_rastisi-verify.shop.example.com", "other-verification=abc", record_id="t1")]
        desired = [dpa.DnsRecord("TXT", "_rastisi-verify.shop.example.com", "rastisi-verify=0123456789abcdef")]
        plan = dpa.plan_changes(existing, desired, allow_endpoint_replace=True)
        self.assertFalse(plan.blocked)
        self.assertEqual(len(plan.steps), 1)
        self.assertEqual(plan.steps[0].action, "create")
        self.assertEqual(plan.steps[0].record.value, "rastisi-verify=0123456789abcdef")

    def test_defect_04_mixed_valid_and_invalid_a_records_are_blocked(self):
        existing = [
            dpa.DnsRecord("A", "shop.example.com", "203.0.113.10", record_id="a1"),
            dpa.DnsRecord("A", "shop.example.com", "198.51.100.99", record_id="a2"),
        ]
        plan = dpa.plan_changes(existing, [dpa.DnsRecord("A", "shop.example.com", "203.0.113.10")])
        self.assertTrue(plan.blocked)
        self.assertEqual(plan.steps, [])

    def test_defect_05_case_sensitive_txt_and_ipv6_canonicalization_and_unique_updates(self):
        self.assertNotEqual(
            dpa.canonical_value("TXT", "rastisi-verify=AbCd"),
            dpa.canonical_value("TXT", "rastisi-verify=abcd"),
        )
        self.assertEqual(
            dpa.canonical_value("AAAA", "2001:0db8:0000:0000::0001"),
            dpa.canonical_value("AAAA", "2001:db8::1"),
        )
        # Single existing wrong A record with 2 desired A targets -> 1 update + 1 create (never duplicate record_id)
        existing = [dpa.DnsRecord("A", "shop.example.com", "198.51.100.5", record_id="a1")]
        desired = [
            dpa.DnsRecord("A", "shop.example.com", "203.0.113.10"),
            dpa.DnsRecord("A", "shop.example.com", "203.0.113.11"),
        ]
        plan = dpa.plan_changes(existing, desired, allow_endpoint_replace=True)
        self.assertFalse(plan.blocked)
        self.assertEqual([s.action for s in plan.steps], ["update", "create"])
        self.assertEqual(plan.steps[0].record.record_id, "a1")
        self.assertEqual(plan.steps[1].record.record_id, "")

    def test_defect_07_authoritative_txt_disagreement_reports_inconsistency(self):
        disc = dd.DomainDiscovery(
            hostname="shop.example.com",
            zone="example.com",
            ns_names=("ns1.example.com", "ns2.example.com"),
            reachable_servers=("ns1.example.com", "ns2.example.com"),
            txt_authoritative={
                "ns1.example.com": DnsAnswer(status="ok", values=("rastisi-verify=aaa",)),
                "ns2.example.com": DnsAnswer(status="nodata", values=()),
            },
            txt_recursive=DnsAnswer(status="ok", values=("rastisi-verify=aaa",)),
            terminal_a=("203.0.113.10",),
        )
        exp = dd.ExpectedDns(
            verification_name="_rastisi-verify.shop.example.com",
            verification_value="rastisi-verify=aaa",
            a_targets=("203.0.113.10",),
            targets_configured=True,
        )
        issues = dd.classify(disc, exp)
        self.assertIn(dd.RESOLVER_INCONSISTENCY, [i.code for i in issues])

    def test_defect_08_ipv6_only_target_accepted(self):
        disc = dd.DomainDiscovery(
            hostname="shop.example.com",
            zone="example.com",
            ns_names=("ns1.example.com",),
            reachable_servers=("ns1.example.com",),
            terminal_aaaa=("2001:0db8::1",),
        )
        exp = dd.ExpectedDns(
            a_targets=(),
            aaaa_targets=("2001:db8::1",),
            targets_configured=True,
        )
        issues = dd.classify(disc, exp)
        self.assertEqual(dd.blocking(issues), [])

    def test_defect_09_cname_chain_still_validates_terminal_ips(self):
        disc = dd.DomainDiscovery(
            hostname="shop.example.com",
            zone="example.com",
            ns_names=("ns1.example.com",),
            reachable_servers=("ns1.example.com",),
            cname_chain=("domains.rastisi.ir",),
            terminal_a=("198.51.100.77",),
        )
        exp = dd.ExpectedDns(
            a_targets=("203.0.113.10",),
            cname_target="domains.rastisi.ir",
            targets_configured=True,
        )
        issues = dd.classify(disc, exp)
        self.assertTrue(any(i.code in (dd.A_INCORRECT, dd.CNAME_INCORRECT) for i in dd.blocking(issues)), issues)

    def test_defect_10_provider_guide_never_instructs_deleting_unrelated_records(self):
        view = guides.build_view(
            hostname="shop.example.com",
            customer_choice="cloudflare",
            detected_code="cloudflare",
            detected_confidence="high",
            records=[{"type": "TXT", "host": "_rastisi-verify.shop", "host_full": "_rastisi-verify.shop.example.com", "value": "rastisi-verify=abc"}],
        )
        all_text = " ".join(view["steps"])
        self.assertNotIn("آن را حذف کنید", all_text)


class CloudflareAndProviderVerificationHardeningTests(TestCase):
    """INF-03 & INF-11: Cloudflare TTL/proxied/comment preservation, token redaction, and safe test zone guard."""

    def setUp(self):
        self.fake = FakeCloudflare()
        self.server = make_server(self.fake)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def _adapter(self):
        transport = cf.Transport(timeout=3, insecure_endpoint=("127.0.0.1", self.server.server_address[1]))
        return cf.CloudflareAdapter(TOKEN, transport=transport, sleeper=lambda s: None)

    def test_cloudflare_preserves_auto_ttl_proxied_comment_and_redacts_repr(self):
        adapter = self._adapter()
        @contextmanager
        def _allow(op, rec, prev=None):
            yield {}
        adapter.write_guard = _allow
        self.assertNotIn(TOKEN, repr(adapter))
        rid = self.fake.add("A", "shop.example.com", "198.51.100.1", ttl=1)
        self.fake.records[rid]["proxied"] = True
        self.fake.records[rid]["comment"] = "keep-me"
        listed = [r for r in adapter.list_records("example.com") if r.record_id == rid]
        self.assertEqual(len(listed), 1)
        prev = listed[0]
        self.assertEqual((prev.ttl, prev.proxied, prev.comment), (1, True, "keep-me"))
        updated_rec = dpa.DnsRecord("A", "shop.example.com", "203.0.113.10", ttl=1, record_id=rid, proxied=True, comment="keep-me")
        adapter.update_record("example.com", updated_rec, previous=prev)
        self.assertEqual(self.fake.records[rid]["ttl"], 1)
        self.assertEqual(self.fake.records[rid]["proxied"], True)
        self.assertEqual(self.fake.records[rid]["comment"], "keep-me")

    def test_provider_verification_aborts_with_zero_writes_on_collision(self):
        # Pre-populate the exact run-specific label using a fixed run_id
        self.fake.add("A", "adapter-test-fixed123.example.com", "198.51.100.9")
        transport = cf.Transport(timeout=3, insecure_endpoint=("127.0.0.1", self.server.server_address[1]))
        evidence = pv.run_cloudflare_verification(
            TOKEN, "example.com", transport=transport, sleeper=lambda s: None, run_id="fixed123"
        )
        self.assertFalse(evidence["all_passed"])
        self.assertEqual(self.fake.written(), [])


class AssistJournalAndCapabilityHardeningTests(AssistBase):
    """INF-04, INF-05, INF-08: capability gating, durable journal outside DB lock, active-domain repair, spool-free expiry."""

    def setUp(self):
        super().setUp()
        DomainInfrastructure.objects.create(domain=self.d, dns_last_summary={"zone": "example.com"})
        self.addCleanup(conn.unregister_adapter, "cloudflare")

    def test_capability_gating_checks_adapter_version_and_expiry(self):
        incomplete = {
            "provider": "cloudflare",
            "verified_on": "2026-12-20",
            "zone": "rastisi-test.example.org",
            "reviewer": "rev",
            "evidence_reference": "run-1",
        }
        # Must reject incomplete record missing adapter_version, valid_until, all_passed, checks_passed
        with self.assertRaises(ValueError):
            conn.register_adapter("cloudflare", cf.CloudflareAdapter, incomplete, today=date(2026, 12, 20))
        base = {
            **incomplete,
            "adapter_version": cf.CloudflareAdapter.adapter_version,
            "valid_until": "2026-12-21",
            "all_passed": True, "revoke_access_ok": True,
            "checks_passed": sorted(conn.REQUIRED_VERIFICATION_CHECKS),
        }
        with self.assertRaises(ValueError):
            conn.register_adapter("cloudflare", cf.CloudflareAdapter, {**base, "adapter_version": "0.1"}, today=date(2026, 12, 20))
        with self.assertRaises(ValueError):
            conn.register_adapter("cloudflare", cf.CloudflareAdapter, {**base, "all_passed": False}, today=date(2026, 12, 20))
        with self.assertRaises(ValueError):
            conn.register_adapter("cloudflare", cf.CloudflareAdapter, {**base, "checks_passed": ["identify"]}, today=date(2026, 12, 20))
        with self.assertRaises(ValueError):
            conn.register_adapter("cloudflare", dpa.SyntheticAdapter, {**base, "provider": "synthetic"}, today=date(2026, 12, 20))
        conn.register_adapter("cloudflare", cf.CloudflareAdapter, base, today=date(2026, 12, 20))
        self.assertTrue(conn.automation_available("cloudflare", today=date(2026, 12, 21)))
        expired = conn.automation_status("cloudflare", today=date(2026, 12, 22))
        self.assertFalse(expired["available"])
        self.assertEqual(expired["reason"], "verification_expired")
        summary = conn.capability_summary("cloudflare", today=date(2026, 12, 21))
        self.assertNotIn("rastisi-test", summary["redacted_zone"])

    def test_zone_reconsent_and_durable_journal_without_db_lock_during_io(self):
        StoreMembership.objects.update_or_create(
            store=self.store, user=self.merchant,
            defaults={"role": StoreMembership.Role.OWNER, "status": StoreMembership.MembershipStatus.ACTIVE, "accepted_at": timezone.now()},
        )
        DomainInfrastructure.objects.filter(domain=self.d).update(dns_last_summary={})
        req = assist.start(self.create(), self.support)
        self.assertEqual(req.approved_zone, "")
        req = assist.confirm_approved_zone(req, self.merchant, "example.com")
        self.assertEqual(req.approved_zone, "example.com")

        # Verify guarded_write yields outside any DB atomic block (Note: TestCase wraps tests in an outer atomic block,
        # so we inspect connection.savepoint_ids length before vs inside to prove guarded_write did NOT open a nested lock tx!)
        savepoints_before = len(connection.savepoint_ids)
        rec = dpa.DnsRecord("A", "shop.example.com", "203.0.113.10", ttl=1, proxied=False)
        with assist.guarded_write(req, self.support, "create", rec, zone="example.com", plan_hash="ph123") as written:
            self.assertEqual(len(connection.savepoint_ids), savepoints_before)
            written["record_id"] = "r" * 32
        req.refresh_from_db()
        journal = req.completion_evidence["journal"]
        self.assertEqual(len(journal), 1)
        self.assertEqual(journal[0]["status"], "committed")
        self.assertEqual(journal[0]["plan_hash"], "ph123")
        self.assertEqual(journal[0]["expected_after"]["ttl"], 1)
        self.assertEqual(journal[0]["expected_after"]["proxied"], False)

        # Duplicate committed write with same idempotency key is refused (idempotency guard)
        with self.assertRaises(assist.ScopeViolation):
            with assist.guarded_write(req, self.support, "create", rec, zone="example.com", plan_hash="ph123"):
                pass
        # Ambiguous write on unexpected network error (distinct plan_hash)
        with self.assertRaises(TimeoutError):
            with assist.guarded_write(req, self.support, "create", rec, zone="example.com", plan_hash="ph456"):
                raise TimeoutError("network timeout")
        # Duplicate ambiguous write is refused until reconciled
        with self.assertRaises(assist.ScopeViolation):
            with assist.guarded_write(req, self.support, "create", rec, zone="example.com", plan_hash="ph456"):
                pass
        req.refresh_from_db()
        self.assertTrue(assist.has_ambiguous_writes(req))
        self.assertTrue(any(e["status"] == "ambiguous" and e["plan_hash"] == "ph456" for e in req.completion_evidence["journal"]))

    def test_active_degraded_domain_can_request_repair_help_and_completion_separates_evidence(self):
        active_degraded = self.domain("degraded.example.com", primary=True)
        DomainInfrastructure.objects.create(domain=active_degraded, health_state="degraded", dns_last_summary={"zone": "example.com"})
        req = assist.start(self.create(domain=active_degraded), self.support)
        done = assist.complete(req, self.support, "راهنمایی ارسال شد", evidence_override_reason="customer will update DNS later today")
        self.assertTrue(done.completion_evidence["help_task_completed"])
        self.assertFalse(done.completion_evidence["technical_verified"])
        self.assertEqual(done.completion_evidence["evidence_status"], "partial_dns_observed")

    @override_settings(RASTISI_EDGE_SPOOL_DIR="")
    def test_process_domain_edge_expires_assist_even_without_edge_spool(self):
        old_time = timezone.now() - timedelta(hours=80)
        req = self.create(now=old_time)
        import io
        buf = io.StringIO()
        call_command("process_domain_edge", stdout=buf)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["assist_expired"], 1)
        req.refresh_from_db()
        self.assertEqual(req.status, DomainAssistRequest.Status.EXPIRED)


@override_settings(
    RASTISI_CUSTOM_DOMAIN_A_TARGETS=("203.0.113.10",),
    RASTISI_CUSTOM_DOMAIN_AAAA_TARGETS=(),
    RASTISI_CUSTOM_DOMAIN_CNAME_TARGET="",
)
class MonitorReadinessAndLifecycleHardeningTests(AssistBase):
    """INF-06, INF-07, INF-09, INF-10: routing strictness, monitor retry, storefront identity, merchant lifecycle, truthful state."""

    def test_check_dns_routing_rejects_mixed_valid_and_invalid_a(self):
        with patch("apps.stores.services.domain_verification_service._resolve_record_strings", return_value=("203.0.113.10", "198.51.100.99")):
            res = dvs.check_dns_routing("shop.example.com")
        self.assertFalse(res.connected)

    @override_settings(RASTISI_CUSTOM_DOMAIN_A_TARGETS=(), RASTISI_CUSTOM_DOMAIN_AAAA_TARGETS=("2001:db8::1",))
    def test_check_dns_routing_accepts_ipv6_only(self):
        def _only_aaaa(_host, rtype):
            return ("2001:0db8::1",) if rtype == "AAAA" else ()
        with patch("apps.stores.services.domain_verification_service._resolve_record_strings", side_effect=_only_aaaa):
            res = dvs.check_dns_routing("shop.example.com")
        self.assertTrue(res.connected)

    def test_monitor_stays_waiting_when_provisioning_enqueue_raises_retryable_error(self):
        StoreDomain.objects.filter(pk=self.d.pk).update(
            verification_status=StoreDomain.VerificationStatus.VERIFIED, verified_at=timezone.now(), verification_token=""
        )
        monitor.start_monitoring(self.d)
        disc = dd.DomainDiscovery(
            hostname=self.d.hostname, zone="example.com", ns_names=("ns1.example.com",),
            reachable_servers=("ns1.example.com",), terminal_a=("203.0.113.10",),
        )
        with patch("apps.stores.services.dns_diagnostics.discover", return_value=disc), \
             patch("apps.stores.services.domain_provisioning_service.request_operation", side_effect=provisioning.ProvisioningError("rate_limited", "busy")):
            res = monitor.check_now(self.d, client=object())
        self.assertEqual(res.outcome, "waiting")
        infra = DomainInfrastructure.objects.get(domain=self.d)
        self.assertEqual(infra.dns_monitor_state, monitor.WAITING)
        self.assertIsNotNone(infra.dns_next_check_at)

    @override_settings(RASTISI_REQUIRE_STOREFRONT_IDENTITY_ON_ACTIVATION=True)
    def test_wrong_storefront_identity_blocks_readiness_and_stale_generation_blocks_activation(self):
        StoreDomain.objects.filter(pk=self.d.pk).update(
            verification_status=StoreDomain.VerificationStatus.VERIFIED, verified_at=timezone.now(), verification_token=""
        )
        self.d.refresh_from_db()
        routing = dvs.DnsRoutingCheck(True, True, ("203.0.113.10",), ("203.0.113.10",), "", "", "")
        tls = dvs.SslConnectionCheck(True, timezone.now() + timedelta(days=30), "", fingerprint_sha256="ab" * 32)
        with patch("apps.stores.services.domain_verification_service.check_dns_routing", return_value=routing), \
             patch("apps.stores.services.domain_verification_service.check_ssl_connection", return_value=tls), \
             patch("apps.stores.services.domain_verification_service.check_storefront_identity", return_value=identity_svc.IdentityResult(False, identity_svc.WRONG_STORE)):
            check = dvs.refresh_custom_domain_readiness(domain=self.d, actor=self.merchant, verify_identity=True)
        self.assertFalse(check.ready)
        self.d.refresh_from_db()
        self.assertFalse(dvs.custom_domain_is_ready_for_activation(self.d))

        # Now succeed identity, verify ready, then bump edge_generation -> must become NOT ready!
        with patch("apps.stores.services.domain_verification_service.check_dns_routing", return_value=routing), \
             patch("apps.stores.services.domain_verification_service.check_ssl_connection", return_value=tls), \
             patch("apps.stores.services.domain_verification_service.check_storefront_identity", return_value=identity_svc.IdentityResult(True, identity_svc.OK)):
            check_ok = dvs.refresh_custom_domain_readiness(domain=self.d, actor=self.merchant, verify_identity=True)
        self.assertTrue(check_ok.ready)
        self.d.refresh_from_db()
        self.assertTrue(dvs.custom_domain_is_ready_for_activation(self.d))
        DomainInfrastructure.objects.filter(domain=self.d).update(edge_generation=99)
        self.assertFalse(dvs.custom_domain_is_ready_for_activation(self.d))

    def test_merchant_cancel_disconnect_reconnect_and_truthful_customer_state(self):
        StoreMembership.objects.update_or_create(
            store=self.store, user=self.merchant,
            defaults={"role": StoreMembership.Role.OWNER, "status": StoreMembership.MembershipStatus.ACTIVE, "accepted_at": timezone.now()},
        )
        # 1. Cancel unused pending domain is idempotent
        pending = StoreDomain.objects.create(store=self.store, hostname="pending-cancel.example.com", domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN, verification_status=StoreDomain.VerificationStatus.PENDING, verification_token="tok123", verification_requested_at=timezone.now())
        center.merchant_cancel_pending_domain(store=self.store, domain=pending, actor=self.merchant)
        self.assertFalse(StoreDomain.objects.filter(pk=pending.pk).exists())
        archived = DomainOwnershipPeriod.objects.get(original_domain_id=pending.pk, store_id=pending.store_id)
        self.assertIsNotNone(archived.ended_at)
        self.assertIsNone(archived.current_domain_id)
        center.merchant_cancel_pending_domain(store=self.store, domain=pending, actor=self.merchant)

        # 2. Ensure store has a verified platform fallback domain + owner membership
        fallback = StoreDomain.objects.create(
            store=self.store, hostname="shop-fallback.rastisi.ir",
            domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN,
            verification_status=StoreDomain.VerificationStatus.VERIFIED, verified_at=timezone.now(), is_primary=False,
        )
        active = self.domain("live-disconnect.example.com", primary=True)
        infra = DomainInfrastructure.objects.create(domain=active, state=DomainInfrastructure.State.CERTIFICATE_READY, health_state="degraded")

        # Truthful customer_state: degraded active domain is NOT masked as "active"
        self.assertEqual(customer_plan.customer_state(active, infra).code, "resolving_problem")
        infra.health_state = "down"
        infra.save(update_fields=["health_state"])
        self.assertEqual(customer_plan.customer_state(active, infra).code, "support_required")
        self.assertFalse(domain_wizard_service.status_payload(active)["active"])

        # 3. Disconnect requires confirmation, restores fallback, and records durable pending_edge_cleanup on queue error
        with self.assertRaises(center.ActionError):
            center.merchant_disconnect_domain(store=self.store, domain=active, actor=self.merchant, confirmed=False)
        with patch("apps.stores.services.domain_provisioning_service.request_operation", side_effect=provisioning.ProvisioningError("spool_full", "full")):
            res = center.merchant_disconnect_domain(store=self.store, domain=active, actor=self.merchant, confirmed=True)
        self.assertEqual(res["restored_primary"], fallback.hostname)
        self.assertTrue(res["edge_cleanup_pending"])
        active.refresh_from_db()
        fallback.refresh_from_db()
        infra.refresh_from_db()
        self.assertFalse(active.is_primary)
        self.assertTrue(fallback.is_primary)
        self.assertEqual(infra.suspension_reason, "disconnected")
        self.assertEqual(customer_plan.customer_state(active, infra).code, "support_required")
        payload = domain_wizard_service.contract_payload(active)
        self.assertEqual(payload["next_action"], "reconnect")
        self.assertTrue(payload["edge_cleanup_pending"])
        self.assertFalse(payload["can_reconnect"])  # R04: blocked while pending_edge_cleanup exists
        self.assertFalse(payload["active"])

        # 4. Reconnect returns to pre-activation (not primary, unchecked routing/TLS)
        DomainInfrastructure.objects.filter(pk=infra.pk).update(state=DomainInfrastructure.State.REMOVED, dns_last_summary={})
        center.merchant_reconnect_domain(store=self.store, domain=active, actor=self.merchant)
        active.refresh_from_db()
        infra.refresh_from_db()
        self.assertFalse(active.is_primary)
        self.assertIsNone(infra.suspended_at)
        self.assertEqual(active.routing_status, StoreDomain.RoutingStatus.UNCHECKED)
        self.assertEqual(active.tls_status, StoreDomain.TlsStatus.UNCHECKED)


class FinalGateRegressionTests(AssistBase):
    """H01 (generation-fenced REMOVE helper), H02 (evidence-based reconciliation), H03 (bound replacement & rollback class gate)."""

    def setUp(self):
        super().setUp()
        DomainInfrastructure.objects.create(domain=self.d, dns_last_summary={"zone": "example.com"})
        self.addCleanup(conn.unregister_adapter, "cloudflare")

    def test_h01_enqueue_disconnect_cleanup_refuses_stale_generation_or_reconnected_domain(self):
        infra = DomainInfrastructure.objects.get(domain=self.d)
        infra.state = DomainInfrastructure.State.CERTIFICATE_READY
        infra.edge_generation = 10
        infra.suspended_at = timezone.now()
        infra.suspension_reason = ""  # reconnected concurrently before REMOVE enqueue
        infra.dns_last_summary = {"zone": "example.com", "pending_edge_cleanup": {"edge_generation": 10, "reason": "pending_enqueue"}}
        infra.save()

        queued, reason, pending_left = center._enqueue_disconnect_cleanup(domain_id=self.d.pk, intent_gen=10, actor=self.support)
        self.assertFalse(queued)
        self.assertEqual(reason, "stale_intent_cleared")
        self.assertFalse(pending_left)
        infra.refresh_from_db()
        self.assertNotIn("pending_edge_cleanup", infra.dns_last_summary)

        # Also refused when edge_generation advanced even if still disconnected
        infra.suspension_reason = "disconnected"
        infra.edge_generation = 11
        infra.dns_last_summary = {"zone": "example.com", "pending_edge_cleanup": {"edge_generation": 10, "reason": "pending_enqueue"}}
        infra.save()
        queued2, reason2, pending_left2 = center._enqueue_disconnect_cleanup(domain_id=self.d.pk, intent_gen=10, actor=self.support)
        self.assertFalse(queued2)
        self.assertEqual(reason2, "stale_intent_cleared")
        self.assertFalse(pending_left2)

    def test_h02_reconcile_refuses_live_in_flight_and_manual_note_only(self):
        req = assist.start(self.create(), self.support)
        now_iso = timezone.now().isoformat()
        ev = dict(req.completion_evidence or {})
        ev["journal"] = [{
            "idempotency_key": "k-inflight",
            "operation": "create", "attempt_id": "att-1", "provider": "cloudflare",
            "type": "A",
            "name": "shop.example.com",
            "zone": "example.com",
            "generation": 0,
            "expected_after": assist._record_fingerprint(dpa.DnsRecord("A", "shop.example.com", "203.0.113.10")),
            "status": "in_flight",
            "started_at": now_iso,
        }]
        req.completion_evidence = ev
        req.save(update_fields=["completion_evidence", "updated_at"])

        # Refuse live in_flight reconciliation even with structured readback evidence
        with self.assertRaises(assist.AssistError):
            assist.reconcile_journal_entry(
                req, self.support, "k-inflight", resolution="failed",
                readback_evidence={"source": "provider_readback", "observed_at": now_iso, "zone": "example.com", "type": "A", "name": "shop.example.com", "record_absent": True, "lookup_mode": "zone_list"},
                note="manual attempt",
            )

        # Switch to ambiguous, then refuse note-only / bare boolean / wrong zone / wrong hash
        ev["journal"][0]["status"] = "ambiguous"
        req.completion_evidence = ev
        req.save(update_fields=["completion_evidence", "updated_at"])
        with self.assertRaises(assist.AssistError):
            assist.reconcile_journal_entry(req, self.support, "k-inflight", resolution="failed", note="note only")
        with self.assertRaises(assist.AssistError):
            assist.reconcile_journal_entry(
                req, self.support, "k-inflight", resolution="failed",
                readback_evidence={"source": "provider_readback", "observed_at": now_iso, "zone": "example.com", "type": "A", "name": "shop.example.com", "confirmed_absent_or_unchanged": True},
                note="bare boolean must be rejected",
            )
        with self.assertRaises(assist.AssistError):
            assist.reconcile_journal_entry(
                req, self.support, "k-inflight", resolution="failed",
                readback_evidence={"source": "provider_readback", "observed_at": now_iso, "zone": "other.example", "type": "A", "name": "shop.example.com", "record_absent": True, "lookup_mode": "zone_list"},
                note="wrong zone",
            )
        with self.assertRaises(assist.AssistError):
            assist.reconcile_journal_entry(
                req, self.support, "k-inflight", resolution="committed",
                readback_evidence={"source": "provider_readback", "observed_at": now_iso, "zone": "example.com", "value_sha256": "WRONG", "record_id": "rid1"},
                note="wrong hash",
            )
        # Valid evidence succeeds cleanly
        out = assist.reconcile_journal_entry(
            req, self.support, "k-inflight", resolution="committed",
            readback_evidence=assist._ProviderReadback({"attempt_id": "att-1", "provider": "cloudflare", **ev["journal"][0]["expected_after"], "source": "provider_readback",
                "observed_at": now_iso, "zone": "example.com", "record_id": "rid1"}),
            note="confirmed via fresh read-back",
        )
        self.assertEqual(out["status"], "committed")
        self.assertEqual(out["provider_record_id"], "rid1")

    def test_reconciliation_requires_exact_authoritative_images(self):
        req = assist.start(self.create(), self.support)
        before = assist._record_fingerprint(dpa.DnsRecord("A", "shop.example.com", "192.0.2.1", 300, "id", proxied=False, comment="old"))
        after = assist._record_fingerprint(dpa.DnsRecord("A", "shop.example.com", "192.0.2.2", 600, "id", proxied=True, comment="new"))
        for resolution, image in (("failed", before), ("committed", after)):
            req.completion_evidence = {"journal": [dict(idempotency_key="key", status="ambiguous", operation="update",
                zone="example.com", type="A", name="shop.example.com", before=before, expected_after=after,
                provider_record_id="id", attempt_id="one", provider="cloudflare")]}
            req.save(update_fields=["completion_evidence"])
            def resolve(rb):
                return assist.reconcile_journal_entry(req, self.support, "key", resolution=resolution, readback_evidence=rb, note="zone check")
            valid = assist._ProviderReadback(image, source="provider_readback", attempt_id="one", provider="cloudflare",
                observed_at=timezone.now().isoformat(), zone="example.com")
            with self.assertRaises(assist.AssistError):
                resolve(dict(valid))
            for field, wrong in dict(ttl=45, proxied=not image["proxied"], comment="changed", type="TXT", name="foreign",
                                     value_sha256="0"*64, record_id="other", attempt_id="two", provider="other").items():
                with self.subTest(resolution=resolution, field=field):
                    bad = assist._ProviderReadback(valid)
                    bad[field] = wrong
                    with self.assertRaises(assist.AssistError):
                        resolve(bad)
                    del bad[field]
                    with self.assertRaises(assist.AssistError):
                        resolve(bad)
            self.assertTrue(assist.has_unresolved_writes_for_domain(self.d))
            self.assertEqual(resolve(valid)["status"], resolution)

    def test_h03_rollback_refuses_unregistered_or_mismatched_adapter_class(self):
        req = assist.start(self.create(), self.support)
        with self.assertRaises(conn.ProviderUnavailable):
            conn.rollback(req, self.support, cf.CloudflareAdapter("t" * 30), [])

        class SubCloudflare(cf.CloudflareAdapter):
            pass

        conn.register_adapter("cloudflare", cf.CloudflareAdapter, {
            "provider": "cloudflare",
            "verified_on": "2026-12-20",
            "valid_until": "2099-12-31",
            "adapter_version": cf.CloudflareAdapter.adapter_version,
            "all_passed": True, "revoke_access_ok": True,
            "checks_passed": sorted(conn.REQUIRED_VERIFICATION_CHECKS),
            "zone": "rastisi-test.example",
            "reviewer": "rev",
            "evidence_reference": "run-h03",
        })
        with self.assertRaises(conn.ProviderUnavailable):
            conn.rollback(req, self.support, SubCloudflare("t" * 30), [])


class FinalReviewR01ToR09RegressionTests(AssistBase):
    """Focused regression coverage for final independent review items R01, R02, R04, R05, R06, R07, R08, R09."""

    def setUp(self):
        super().setUp()
        StoreMembership.objects.update_or_create(
            store=self.store, user=self.merchant,
            defaults={"role": StoreMembership.Role.OWNER, "status": StoreMembership.MembershipStatus.ACTIVE, "accepted_at": timezone.now()},
        )
        DomainInfrastructure.objects.create(domain=self.d, dns_last_summary={"zone": "example.com"})
        self.addCleanup(conn.unregister_adapter, "cloudflare")

    def test_r01_cancellation_pending_while_in_flight_and_blocks_new_write(self):
        req = assist.start(self.create(), self.support)
        rec = dpa.DnsRecord("A", "shop.example.com", "203.0.113.10")
        with assist.guarded_write(req, self.support, "create", rec, zone="example.com", plan_hash="r01-ph") as written:
            mid = assist.cancel(req, self.merchant, by_customer=True)
            self.assertIn(mid.status, DomainAssistRequest.ACTIVE_STATUSES)
            self.assertTrue((mid.completion_evidence or {}).get("cancellation_pending"))
            with self.assertRaises(assist.ScopeViolation):
                with assist.guarded_write(req, self.support, "create", rec, zone="example.com", plan_hash="r01-ph-2"):
                    pass
            written["record_id"] = "r01-rid"
        req.refresh_from_db()
        self.assertEqual(req.status, DomainAssistRequest.Status.CANCELLED)

    def test_r02_abandoned_in_flight_lease_sweeps_to_ambiguous_and_requires_full_sha256(self):
        req = assist.start(self.create(), self.support)
        old = timezone.now() - timedelta(seconds=600)
        fp = assist._record_fingerprint(dpa.DnsRecord("A", "shop.example.com", "203.0.113.10"))
        self.assertEqual(len(fp["value_sha256"]), 64)
        ev = dict(req.completion_evidence or {})
        ev["journal"] = [{
            "idempotency_key": "k-r02-lease",
            "operation": "create",
            "type": "A",
            "name": "shop.example.com",
            "zone": "example.com",
            "generation": 0,
            "expected_after": fp,
            "status": "in_flight",
            "attempt_id": "att-1", "provider": "cloudflare",
            "started_at": old.isoformat(),
            "lease_expires_at": (old + timedelta(seconds=300)).isoformat(),
        }]
        req.completion_evidence = ev
        req.save(update_fields=["completion_evidence", "updated_at"])
        self.assertEqual(assist.sweep_abandoned_in_flight(req), 1)
        req.refresh_from_db()
        self.assertEqual(req.completion_evidence["journal"][0]["status"], "ambiguous")
        # Naive timestamp rejected
        with self.assertRaises(assist.AssistError):
            assist.reconcile_journal_entry(
                req, self.support, "k-r02-lease", resolution="failed",
                readback_evidence=assist._ProviderReadback({"provider": "cloudflare", "attempt_id": "att-1", "source": "provider_readback", "observed_at": "2026-12-23T12:00:00", "zone": "example.com", "type": "A", "name": "shop.example.com", "record_absent": True, "lookup_mode": "zone_list"}),
                note="naive timestamp",
            )
        # Valid evidence predating started_at rejected
        with self.assertRaises(assist.AssistError):
            assist.reconcile_journal_entry(
                req, self.support, "k-r02-lease", resolution="failed",
                readback_evidence=assist._ProviderReadback({"provider": "cloudflare", "attempt_id": "att-1", "source": "provider_readback", "observed_at": (old - timedelta(seconds=10)).isoformat(), "zone": "example.com", "type": "A", "name": "shop.example.com", "record_absent": True, "lookup_mode": "zone_list"}),
                note="stale before start",
            )
        # Valid fresh absence evidence resolves cleanly
        out = assist.reconcile_journal_entry(
            req, self.support, "k-r02-lease", resolution="failed",
            readback_evidence=assist._ProviderReadback({"provider": "cloudflare", "attempt_id": "att-1", "source": "provider_readback", "observed_at": timezone.now().isoformat(), "zone": "example.com", "type": "A", "name": "shop.example.com", "record_absent": True, "lookup_mode": "zone_list"}),
            note="confirmed absent via zone_list",
        )
        self.assertEqual(out["status"], "failed")

    def test_r04_failed_remove_blocks_reconnect_and_retry_preserves_remove(self):
        from apps.stores.models import DomainOperation

        StoreDomain.objects.filter(pk=self.d.pk).update(verification_status=StoreDomain.VerificationStatus.VERIFIED, verified_at=timezone.now())
        self.d.refresh_from_db()
        DomainInfrastructure.objects.filter(domain=self.d).update(
            state=DomainInfrastructure.State.FAILED,
            suspended_at=timezone.now(),
            suspension_reason="disconnected",
            dns_last_summary={"zone": "example.com", "pending_edge_cleanup": {"status": "failed", "edge_generation": 1}},
        )
        DomainOperation.objects.create(
            domain=self.d, hostname=self.d.hostname, kind=DomainOperation.Kind.REMOVE,
            status=DomainOperation.Status.FAILED, generation=1,
        )
        with self.assertRaises(center.ActionError):
            center.merchant_reconnect_domain(store=self.store, domain=self.d, actor=self.merchant)
        with patch("apps.stores.services.domain_center_service._request") as mock_req:
            center.retry_failed(self.d, self.support)
            self.assertEqual(mock_req.call_args[0][2], DomainOperation.Kind.REMOVE)

    @override_settings(
        RASTISI_CUSTOM_DOMAIN_A_TARGETS=("203.0.113.10",),
        RASTISI_CUSTOM_DOMAIN_AAAA_TARGETS=(),
        RASTISI_CUSTOM_DOMAIN_CNAME_TARGET="",
    )
    def test_r05_strict_rrset_rejects_unexpected_aaaa_and_cname(self):
        def fake_resolve(host, rtype):
            if rtype == "A":
                return ("203.0.113.10",)
            if rtype == "AAAA":
                return ("2001:db8::99",)
            return ()

        with patch("apps.stores.services.domain_verification_service._resolve_record_strings", side_effect=fake_resolve):
            res = dvs.check_dns_routing("shop.example.com")
        self.assertFalse(res.connected)
        self.assertEqual(res.observed_aaaa_targets, ("2001:db8::99",))

        def fake_cname(host, rtype):
            if rtype == "CNAME":
                return ("evil.example.net",)
            return ()

        with patch("apps.stores.services.domain_verification_service._resolve_record_strings", side_effect=fake_cname):
            res2 = dvs.check_dns_routing("shop.example.com")
        self.assertFalse(res2.connected)

    def test_r06_truthful_active_state_for_expired_cert_and_removing_infra(self):
        active = self.domain("truthful.example.com", primary=True)
        infra = DomainInfrastructure.objects.create(domain=active, state=DomainInfrastructure.State.CERTIFICATE_READY, health_state="healthy")
        StoreDomain.objects.filter(pk=active.pk).update(
            routing_status=StoreDomain.RoutingStatus.CONNECTED,
            tls_status=StoreDomain.TlsStatus.READY,
            tls_certificate_expires_at=timezone.now() - timedelta(days=1),
        )
        active.refresh_from_db()
        self.assertEqual(customer_plan.customer_state(active, infra).code, "support_required")
        self.assertFalse(domain_wizard_service.contract_payload(active)["active"])
        self.assertFalse(domain_wizard_service.status_payload(active)["active"])

        StoreDomain.objects.filter(pk=active.pk).update(tls_certificate_expires_at=timezone.now() + timedelta(days=60))
        infra.state = DomainInfrastructure.State.REMOVING
        infra.save(update_fields=["state"])
        active.refresh_from_db()
        self.assertEqual(customer_plan.customer_state(active, infra).code, "support_required")
        self.assertFalse(domain_wizard_service.contract_payload(active)["active"])

    def test_r07_rollback_restores_previous_endpoint_only_when_live_matches(self):
        req = assist.start(self.create(), self.support)
        fake = FakeCloudflare()
        server = make_server(fake)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        conn.register_adapter("cloudflare", cf.CloudflareAdapter, {
            "provider": "cloudflare", "verified_on": "2026-12-20", "valid_until": "2099-12-31",
            "adapter_version": cf.CloudflareAdapter.adapter_version, "all_passed": True, "revoke_access_ok": True,
            "checks_passed": sorted(conn.REQUIRED_VERIFICATION_CHECKS),
            "zone": "rastisi-test.example", "reviewer": "rev", "evidence_reference": "run-r07",
        })
        rid = fake.add("A", "shop.example.com", "198.51.100.7")
        transport = cf.Transport(timeout=3, insecure_endpoint=("127.0.0.1", server.server_address[1]))
        adapter1 = cf.CloudflareAdapter(TOKEN, transport=transport, sleeper=lambda s: None)
        planned = conn.plan(req, adapter1, allow_endpoint_replace=True)
        assist.approve_replacement(req, self.merchant, "cloudflare", planned.plan_hash)
        adapter2 = cf.CloudflareAdapter(TOKEN, transport=transport, sleeper=lambda s: None)
        outcome = conn.connect(req, self.support, adapter2, allow_endpoint_replace=True, expected_plan_hash=planned.plan_hash)
        self.assertEqual(outcome.status, "complete")
        adapter3 = cf.CloudflareAdapter(TOKEN, transport=transport, sleeper=lambda s: None)
        rb = conn.rollback(req, self.support, adapter3, outcome.raw_applied)
        self.assertEqual(rb.status, "complete")
        self.assertEqual(fake.records[rid]["content"], "198.51.100.7")

    def test_r08_confirm_approved_zone_rejects_specialist_and_non_owner(self):
        DomainInfrastructure.objects.filter(domain=self.d).update(dns_last_summary={})
        req = assist.start(self.create(), self.support)
        with self.assertRaises(assist.AssistError):
            assist.confirm_approved_zone(req, self.support, "example.com")
        out = assist.confirm_approved_zone(req, self.merchant, "example.com")
        self.assertEqual(out.approved_zone, "example.com")

    def test_r09_provider_verification_refuses_zone_not_in_allowlist(self):
        ev = pv.run_cloudflare_verification(TOKEN, "customer.example.com", allowed_test_zones=["dedicated-test.example.org"])
        self.assertFalse(ev["all_passed"])
        self.assertEqual(ev["status"], "blocked")
        self.assertEqual(ev["requests_sent"], 0)
        self.assertFalse(ev["revoke_access_ok"])
