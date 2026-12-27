"""The reproducible provider verification procedure, exercised against a LOCAL FAKE of Cloudflare's API.

These tests prove the procedure is safe and complete: it writes only its two documented test names, cleans up after itself even when a step
fails, leaves every pre-existing record untouched, keeps the credential out of its evidence, and reports honestly. They do NOT verify the
real provider: that needs the command to be run by an authorized person against a real test zone (docs/domains/CLOUDFLARE_VERIFICATION_PROCEDURE.md)."""

import io
import json
import os
import tempfile
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase

from apps.stores.services import cloudflare_adapter as cf
from apps.stores.services import provider_verification as pv
from apps.stores.services.dns_provider_adapters import REGISTRY, AdapterError, DnsRecord
from apps.stores.tests.test_cloudflare_adapter import TOKEN, FakeCloudflare, make_server


class VerificationBase(SimpleTestCase):
    def setUp(self):
        self.fake = FakeCloudflare()
        self.server = make_server(self.fake)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.mx = self.fake.add("MX", "example.com", "10 mail.example.com")
        self.spf = self.fake.add("TXT", "example.com", "v=spf1 include:_spf.example.net ~all")
        self.www = self.fake.add("A", "www.example.com", "192.0.2.5")
        self.snapshot = {k: dict(v) for k, v in self.fake.records.items()}

    def transport(self):
        return cf.Transport(timeout=3, insecure_endpoint=("127.0.0.1", self.server.server_address[1]))

    def run_procedure(self, zone="example.com", **kw):
        return pv.run_cloudflare_verification(TOKEN, zone, transport=self.transport(), sleeper=lambda s: None, **kw)

    def failed(self, evidence):
        return [c["check"] for c in evidence["checks"] if not c["passed"]]


class ProcedureTests(VerificationBase):
    def test_a_clean_run_passes_every_check_and_leaves_the_zone_exactly_as_it_was(self):
        evidence = self.run_procedure()
        self.assertTrue(evidence["all_passed"], self.failed(evidence))
        names = {c["check"] for c in evidence["checks"]}
        for required in ("token_is_active", "apply_plan_completes", "created_records_read_back_with_the_values_written", "second_plan_is_empty_idempotent",
                         "update_in_place_keeps_the_record_id", "independent_edit_is_not_overwritten", "protected_MX_is_refused",
                         "protected_TXT_is_refused", "protected_NS_is_refused", "write_outside_the_test_names_is_refused",
                         "everything_created_by_this_run_was_removed_or_reported", "records_that_existed_before_are_unchanged"):
            self.assertIn(required, names)
        self.assertEqual(self.fake.records, self.snapshot)

    def test_only_the_two_test_names_are_ever_written_and_only_documented_values(self):
        evidence = self.run_procedure()
        for method, path, query, headers, body in self.fake.written():
            if body:
                # a PATCH may carry only the changed fields, so check every field that IS present
                if "name" in body:
                    run_id = evidence["run_id"]
                    self.assertTrue(run_id)
                    self.assertIn(body["name"], {f"adapter-test-{run_id}.example.com", f"_rastisi-adapter-test-{run_id}.example.com"})
                if "type" in body:
                    self.assertIn(body["type"], ("TXT", "A"))
                if "content" in body:
                    self.assertTrue(body["content"].startswith("203.0.113.") or body["content"].startswith(pv.TXT_PREFIX), body["content"])
                    if body.get("type") == "A":
                        self.assertTrue(body["content"].startswith("203.0.113."))
                    elif body.get("type") == "TXT":
                        self.assertTrue(body["content"].startswith(pv.TXT_PREFIX))
        self.assertTrue(evidence["all_passed"])

    def test_the_evidence_never_contains_the_credential(self):
        evidence = self.run_procedure()
        self.assertNotIn(TOKEN, json.dumps(evidence))
        for entry in self.fake.log:
            self.assertNotIn(TOKEN, json.dumps(entry[2:3] + entry[4:]))       # not in a query or a body either

    def test_the_credential_is_forgotten_when_the_run_ends(self):
        adapters = []
        original = cf.CloudflareAdapter

        def capture(*args, **kwargs):
            adapters.append(original(*args, **kwargs))
            return adapters[-1]

        with mock.patch.object(cf, "CloudflareAdapter", side_effect=capture):
            self.run_procedure()
        with self.assertRaises(AdapterError) as ctx:
            adapters[0].list_records("example.com")
        self.assertEqual(ctx.exception.category, "auth")

    def test_a_failure_in_the_middle_still_removes_what_was_created(self):
        original = cf.Transport.request
        posts = {"n": 0}

        def flaky(transport, method, path, headers, body):
            if method == "POST":
                posts["n"] += 1
                if posts["n"] == 2:
                    return 500, {}, b'{"success":false,"errors":[]}'
            return original(transport, method, path, headers, body)

        with mock.patch.object(cf.Transport, "request", flaky):
            evidence = self.run_procedure()
        self.assertFalse(evidence["all_passed"])
        self.assertIn("apply_plan_completes", self.failed(evidence))
        self.assertEqual(self.fake.records, self.snapshot)                 # the TXT that had been created is gone

    def test_a_zone_that_looks_like_a_real_one_is_refused_before_anything_is_written(self):
        for i in range(60):
            self.fake.add("A", f"host{i}.example.com", "192.0.2.7")
        evidence = self.run_procedure()
        self.assertFalse(evidence["all_passed"])
        self.assertIn("zone_is_small_enough_to_be_an_isolated_test_zone", self.failed(evidence))
        self.assertEqual(self.fake.written(), [])
        self.assertTrue(self.run_procedure(max_existing_records=100)["all_passed"])

    def test_a_zone_the_token_cannot_see_is_refused_before_anything_is_written(self):
        evidence = self.run_procedure(zone="not-ours.example")
        self.assertFalse(evidence["all_passed"])
        self.assertEqual(self.fake.written(), [])

    def test_a_dry_run_only_reads(self):
        evidence = self.run_procedure(dry_run=True)
        self.assertEqual(evidence["status"], "dry_run")
        self.assertTrue(evidence["dry_run_passed"])
        self.assertFalse(evidence["all_passed"])
        self.assertEqual(self.fake.written(), [])

    def test_an_invalid_token_fails_without_any_write(self):
        self.fake.token_status = "disabled"
        evidence = self.run_procedure()
        self.assertFalse(evidence["all_passed"])
        self.assertEqual(self.fake.written(), [])

    def test_the_procedure_does_not_register_anything(self):
        self.run_procedure()
        self.assertEqual(REGISTRY, {})


class GuardTests(SimpleTestCase):
    def test_the_guard_refuses_everything_outside_the_documented_test_records(self):
        guard = pv.TestZoneGuard("zone.example")
        for operation, record in (
            ("create", DnsRecord("A", "www.zone.example", "203.0.113.10")),
            ("create", DnsRecord("MX", "adapter-test.zone.example", "10 mail.invalid")),
            ("create", DnsRecord("A", "adapter-test.zone.example", "198.51.100.1")),
            ("create", DnsRecord("TXT", "_rastisi-adapter-test.zone.example", "v=spf1 -all")),
            ("delete", DnsRecord("A", "adapter-test.zone.example", "203.0.113.10", record_id="1" * 32)),
        ):
            with self.subTest(operation=operation, record=record), self.assertRaises(AdapterError):
                guard(operation, record)

    def test_the_guard_allows_the_documented_records(self):
        guard = pv.TestZoneGuard("zone.example")
        with guard("create", DnsRecord("A", "adapter-test.zone.example", "203.0.113.10")) as written:
            written["record_id"] = "2" * 32
        with guard("delete", DnsRecord("A", "adapter-test.zone.example", "203.0.113.10", record_id="2" * 32)):
            pass
        self.assertEqual([w[0] for w in guard.writes], ["create", "delete"])


class CommandTests(VerificationBase):
    def run_command(self, *args, token=TOKEN):
        out = io.StringIO()
        env = {"CLOUDFLARE_TEST_TOKEN": token, "RASTISI_CLOUDFLARE_TEST_ZONE_ALLOWLIST": "example.com"} if token else {"RASTISI_CLOUDFLARE_TEST_ZONE_ALLOWLIST": "example.com"}
        with mock.patch.dict(os.environ, env, clear=False), mock.patch.object(pv, "make_transport", self.transport):
            if not token:
                os.environ.pop("CLOUDFLARE_TEST_TOKEN", None)
            call_command("verify_provider_adapter", "cloudflare", *args, stdout=out)
        return out.getvalue()

    def test_it_refuses_without_the_explicit_isolated_zone_confirmation(self):
        with self.assertRaises(CommandError) as ctx:
            self.run_command("--zone", "example.com")
        self.assertIn("isolated-test-zone", str(ctx.exception))
        self.assertEqual(self.fake.log, [])

    def test_it_refuses_when_the_token_variable_is_missing_and_never_takes_a_token_argument(self):
        with self.assertRaises(CommandError):
            self.run_command("--zone", "example.com", "--i-confirm-this-is-an-isolated-test-zone", token="")
        with self.assertRaises(CommandError):
            call_command("verify_provider_adapter", "cloudflare", "--zone", "example.com", "--token", TOKEN, stdout=io.StringIO())

    def test_a_successful_run_prints_and_saves_evidence_without_the_token(self):
        with tempfile.TemporaryDirectory() as folder:
            target = os.path.join(folder, "evidence.json")
            text = self.run_command("--zone", "example.com", "--i-confirm-this-is-an-isolated-test-zone", "--output", target)
            saved = open(target, encoding="utf-8").read()
        self.assertTrue(json.loads(text)["all_passed"])
        self.assertNotIn(TOKEN, text + saved)
        self.assertEqual(json.loads(saved)["zone"], "example.com")

    def test_a_failed_verification_exits_with_an_error(self):
        self.fake.token_status = "disabled"
        with self.assertRaises(CommandError) as ctx:
            self.run_command("--zone", "example.com", "--i-confirm-this-is-an-isolated-test-zone")
        self.assertIn("do not register", str(ctx.exception))
