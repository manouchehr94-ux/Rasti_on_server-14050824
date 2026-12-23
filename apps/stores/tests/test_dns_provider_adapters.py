"""Phase 7 contract tests (SYNTHETIC adapter only: no real provider is integrated or claimed). Standard library only."""

import unittest

from apps.stores.services import dns_providers
from apps.stores.services.dns_provider_adapters import (
    REGISTRY, AdapterError, Capability, DnsRecord, ProviderAdapter, SupportLevel, SyntheticAdapter, UnsupportedCapability,
    adapter_for, is_protected, plan_changes, support_level_for,
)

HOST = "shop.example.com"
OURS = "203.0.113.10"


def rec(t, name, value, rid="", ttl=300):
    return DnsRecord(t, name, value, ttl, rid)


MX = rec("MX", "example.com", "10 mail.example.com", "mx1")
SPF = rec("TXT", "example.com", "v=spf1 include:_spf.example.net ~all", "spf1")
DKIM = rec("TXT", "sel._domainkey.example.com", "v=DKIM1; k=rsa; p=AAA", "dk1")
DMARC = rec("TXT", "_dmarc.example.com", "v=DMARC1; p=none", "dm1")
CAA = rec("CAA", "example.com", '0 issue "letsencrypt.org"', "caa1")
OTHER_A = rec("A", "www.example.com", "192.0.2.5", "a-www")
WANT_A = rec("A", HOST, OURS)
WANT_TXT = rec("TXT", "_rastisi-verify.shop.example.com", "rastisi-verify=abc")


class PlanningTests(unittest.TestCase):
    def test_creates_only_what_is_missing_and_leaves_everything_else_alone(self):
        plan = plan_changes([MX, SPF, DKIM, DMARC, CAA, OTHER_A], [WANT_A, WANT_TXT])
        self.assertEqual([(s.action, s.record.type, s.record.name) for s in plan.steps], [("create", "A", HOST), ("create", "TXT", WANT_TXT.name)])
        self.assertFalse(plan.conflicts)
        for protected in (MX, SPF, DKIM, DMARC, CAA):
            self.assertIn(protected, plan.untouched)
        self.assertNotIn(OTHER_A, [s.record for s in plan.steps])

    def test_a_record_that_is_already_correct_is_not_touched(self):
        plan = plan_changes([rec("A", HOST, OURS, "x1")], [WANT_A])
        self.assertTrue(plan.empty)
        self.assertEqual(plan.untouched, [WANT_A])

    def test_a_single_wrong_record_is_updated_in_place_never_deleted_and_recreated(self):
        plan = plan_changes([rec("A", HOST, "192.0.2.9", "x1")], [WANT_A], allow_endpoint_replace=True)
        self.assertEqual(len(plan.steps), 1)
        step = plan.steps[0]
        self.assertEqual((step.action, step.record.record_id, step.previous.value), ("update", "x1", "192.0.2.9"))

    def test_ambiguous_situations_become_conflicts_that_block_automation(self):
        two = plan_changes([rec("A", HOST, "192.0.2.9", "x1"), rec("A", HOST, "192.0.2.10", "x2")], [WANT_A])
        self.assertTrue(two.blocked)
        self.assertEqual(two.steps, [])
        cname = plan_changes([rec("CNAME", HOST, "other.example.net", "c1")], [WANT_A])
        self.assertTrue(cname.requires_extra_authorization)
        want_cname = plan_changes([rec("A", HOST, "192.0.2.9", "x1")], [rec("CNAME", HOST, "edge.rastisi.test")])
        self.assertTrue(want_cname.blocked)

    def test_protected_records_are_recognised(self):
        for record in (MX, SPF, DKIM, DMARC, CAA, rec("NS", "example.com", "ns1.x.example"), rec("TXT", "example.com", "google-site-verification=abc")):
            self.assertTrue(is_protected(record), record)
        for record in (OTHER_A, WANT_TXT, WANT_A):
            self.assertFalse(is_protected(record), record)

    def test_a_protected_record_in_the_way_is_never_overwritten(self):
        plan = plan_changes([rec("TXT", "_rastisi-verify.shop.example.com", "v=spf1 -all", "odd")], [WANT_TXT])
        self.assertTrue(plan.blocked)
        self.assertEqual(plan.steps, [])


class ApplyTests(unittest.TestCase):
    def test_complete_application_and_verification(self):
        adapter = SyntheticAdapter([MX, SPF])
        plan = plan_changes(adapter.list_records("example.com"), [WANT_A, WANT_TXT])
        result = adapter.apply_plan("example.com", plan)
        self.assertEqual((result.status, len(result.applied), result.not_applied), ("complete", 2, []))
        self.assertTrue(adapter.verify_plan("example.com", plan))
        self.assertTrue({"mx1", "spf1"} <= set(adapter.records))  # unrelated records untouched

    def test_partial_failure_is_reported_honestly_never_as_complete(self):
        adapter = SyntheticAdapter([MX], fail_on_call=2, error=AdapterError("rate_limited", "slow down", retry_after=60))
        plan = plan_changes(adapter.list_records("example.com"), [WANT_A, WANT_TXT])
        result = adapter.apply_plan("example.com", plan)
        self.assertEqual((result.status, result.error_category, result.retry_after), ("partial", "rate_limited", 60))
        self.assertEqual([s.record.type for s in result.applied], ["A"])
        self.assertEqual([s.record.type for s in result.not_applied], ["TXT"])
        self.assertFalse(adapter.verify_plan("example.com", plan))

    def test_first_step_failure_is_failed_not_partial(self):
        adapter = SyntheticAdapter([], fail_on_call=1, error=AdapterError("outage"))
        result = adapter.apply_plan("example.com", plan_changes([], [WANT_A]))
        self.assertEqual((result.status, result.applied), ("failed", []))

    def test_a_blocked_plan_is_never_applied(self):
        adapter = SyntheticAdapter([rec("A", HOST, "1.1.1.1", "x1"), rec("A", HOST, "2.2.2.2", "x2")])
        result = adapter.apply_plan("example.com", plan_changes(adapter.list_records("example.com"), [WANT_A]))
        self.assertEqual(result.status, "blocked")
        self.assertEqual(adapter.calls, 0)

    def test_unsupported_capabilities_never_report_success(self):
        base = ProviderAdapter()
        for call in (lambda: base.list_records("z"), lambda: base.create_record("z", WANT_A), lambda: base.update_record("z", WANT_A),
                     lambda: base.delete_record("z", WANT_A), lambda: base.revoke_access(), lambda: base.verify_plan("z", plan_changes([], [WANT_A]))):
            with self.assertRaises(UnsupportedCapability):
                call()

        class ReadOnly(SyntheticAdapter):
            capabilities = frozenset({Capability.READ_RECORDS})

        with self.assertRaises(UnsupportedCapability):
            ReadOnly().apply_plan("z", plan_changes([], [WANT_A]))


class RollbackTests(unittest.TestCase):
    def test_rollback_restores_previous_values_and_removes_what_it_created(self):
        adapter = SyntheticAdapter([rec("A", HOST, "192.0.2.9", "x1")])
        plan = plan_changes(adapter.list_records("z"), [WANT_A, WANT_TXT], allow_endpoint_replace=True)
        applied = adapter.apply_plan("z", plan)
        outcome = adapter.rollback("z", applied.applied)
        self.assertEqual(outcome.status, "complete")
        values = sorted((r.type, r.value) for r in adapter.records.values())
        self.assertEqual(values, [("A", "192.0.2.9")])

    def test_rollback_refuses_to_overwrite_a_later_independent_change(self):
        adapter = SyntheticAdapter([rec("A", HOST, "192.0.2.9", "x1")])
        applied = adapter.apply_plan("z", plan_changes(adapter.list_records("z"), [WANT_A], allow_endpoint_replace=True))
        adapter.records["x1"] = rec("A", HOST, "198.51.100.77", "x1")  # the customer changed it again meanwhile
        outcome = adapter.rollback("z", applied.applied)
        self.assertEqual(outcome.status, "blocked")
        self.assertEqual(adapter.records["x1"].value, "198.51.100.77")


class SupportLevelTests(unittest.TestCase):
    def test_no_provider_is_advertised_as_automated_without_a_reviewed_adapter(self):
        self.assertEqual(REGISTRY, {})
        for signature in dns_providers.SIGNATURES:
            self.assertIsNone(adapter_for(signature.code))
            self.assertEqual(support_level_for(signature.code), SupportLevel.GENERIC_GUIDANCE)
        self.assertEqual(support_level_for("unknown-provider"), SupportLevel.GENERIC_GUIDANCE)

    def test_the_synthetic_adapter_is_unavailable_and_unregistered(self):
        self.assertEqual(SyntheticAdapter.support_level, SupportLevel.UNAVAILABLE)
        self.assertNotIn("synthetic", REGISTRY)

    def test_adapter_module_has_no_network_or_credentials(self):
        import apps.stores.services.dns_provider_adapters as module

        from pathlib import Path

        source = Path(module.__file__).read_text(encoding="utf-8")
        for forbidden in ("import requests", "urllib", "http.client", "socket", "subprocess", "api_key", "password"):
            self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main()
