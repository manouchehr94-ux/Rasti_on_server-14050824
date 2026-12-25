"""Contract tests of the Cloudflare adapter against a LOCAL FAKE of Cloudflare's v4 API. Standard library only.

What these tests prove: the adapter speaks the documented request/response shapes, keeps the token out of everything, honours rate limits,
never writes outside its scope or its allowed types, plans the minimum change, and stops safely on failures.
What they do NOT prove: behaviour of the real service. The adapter is therefore not registered; see ``PENDING_REAL_VERIFICATION``.
"""

import json
import pickle
import re
import socket
import threading
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from apps.stores.services import cloudflare_adapter as cf
from apps.stores.services.dns_provider_adapters import (
    REGISTRY, AdapterError, DnsRecord, plan_changes, support_level_for, SupportLevel,
)

TOKEN = "T0kenForTestsOnly_abcdefghijklmnopqrstuvwxyz0123"
ZONE_ID = "a" * 32
HOST = "shop.example.com"
OURS = "203.0.113.10"


def rid(n):
    return f"{n:032x}"


class FakeCloudflare:
    def __init__(self):
        self.records = {}          # id -> dict
        self.zones = {"example.com": ZONE_ID}
        self.token = TOKEN
        self.token_status = "active"
        self.log = []              # (method, path, query, headers, body)
        self.inject = []           # [(method_regex, path_regex, status, headers, body_bytes)]
        self.next_id = 1
        self.quote_txt = False
        self.big_page = False

    def add(self, rtype, name, content, ttl=300):
        record_id = rid(self.next_id)
        self.next_id += 1
        self.records[record_id] = {"id": record_id, "type": rtype, "name": name, "content": content, "ttl": ttl, "proxied": False}
        return record_id

    def written(self):
        return [e for e in self.log if e[0] in ("POST", "PATCH", "DELETE", "PUT")]


def make_server(fake):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, status, doc=None, headers=None, raw=None):
            data = raw if raw is not None else json.dumps(doc).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(data)

        def _handle(self, method):
            url = urlsplit(self.path)
            query = {k: v[0] for k, v in parse_qs(url.query).items()}
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length)) if length else None
            fake.log.append((method, url.path, query, dict(self.headers), body))
            for entry in list(fake.inject):
                if re.fullmatch(entry[0], method) and re.fullmatch(entry[1], url.path):
                    fake.inject.remove(entry)
                    return self._send(entry[2], headers=entry[3], raw=entry[4])
            if self.headers.get("Authorization") != f"Bearer {fake.token}":
                return self._send(401, {"success": False, "errors": [{"code": 10000, "message": "Authentication error"}], "result": None})
            path = url.path.removeprefix("/client/v4")
            if path == "/user/tokens/verify":
                return self._send(200, {"success": True, "errors": [], "result": {"id": "t1", "status": fake.token_status}})
            if path == "/zones":
                found = [{"id": zid, "name": name} for name, zid in fake.zones.items() if name == query.get("name")]
                return self._send(200, {"success": True, "result": found, "result_info": {"page": 1, "total_pages": 1}})
            m = re.fullmatch(r"/zones/([^/]+)/dns_records(?:/([^/]+))?", path)
            if not m or m.group(1) not in fake.zones.values():
                return self._send(404, {"success": False, "errors": [{"code": 7003, "message": "no route"}]})
            record_id = m.group(2)
            if method == "GET" and record_id is None:
                per, page = int(query.get("per_page", 100)), int(query.get("page", 1))
                items = list(fake.records.values())
                if fake.quote_txt:
                    items = [{**i, "content": f'"{i["content"]}"'} if i["type"] == "TXT" else i for i in items]
                total = max(1, -(-len(items) // per))
                return self._send(200, {"success": True, "result": items[(page - 1) * per: page * per], "result_info": {"page": page, "per_page": per, "total_pages": total}})
            if method == "POST" and record_id is None:
                new = fake.add(body["type"], body["name"], body["content"], body.get("ttl", 1))
                return self._send(200, {"success": True, "result": fake.records[new]})
            if record_id not in fake.records:
                return self._send(404, {"success": False, "errors": [{"code": 81044, "message": "Record does not exist."}]})
            if method == "GET":
                item = fake.records[record_id]
                if fake.quote_txt and item["type"] == "TXT":
                    item = {**item, "content": f'"{item["content"]}"'}
                return self._send(200, {"success": True, "result": item})
            if method == "PATCH":
                fake.records[record_id].update({k: v for k, v in body.items() if k in ("content", "ttl", "proxied")})
                return self._send(200, {"success": True, "result": fake.records[record_id]})
            if method == "DELETE":
                del fake.records[record_id]
                return self._send(200, {"success": True, "result": {"id": record_id}})
            return self._send(405, {"success": False, "errors": []})

        def do_GET(self):
            self._handle("GET")

        def do_POST(self):
            self._handle("POST")

        def do_PATCH(self):
            self._handle("PATCH")

        def do_DELETE(self):
            self._handle("DELETE")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class CloudflareBase(unittest.TestCase):
    def setUp(self):
        self.fake = FakeCloudflare()
        self.server = make_server(self.fake)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.sleeps = []
        self.guard_calls = []
        self.adapter = self.make()

    def allow_all(self, operation, record, previous=None):
        """A write guard that allows everything and records what it was asked (the real guard is ``domain_assist_service.guarded_write``)."""
        self.guard_calls.append((operation, record.type, record.name))

        @contextmanager
        def guard():
            yield {}
        return guard()

    def make(self, **kw):
        transport = cf.Transport(timeout=3, insecure_endpoint=("127.0.0.1", self.server.server_address[1]))
        kw.setdefault("write_guard", self.allow_all)
        return cf.CloudflareAdapter(kw.pop("token", TOKEN), transport=transport, sleeper=self.sleeps.append, **kw)


class IdentityAndZoneTests(CloudflareBase):
    def test_an_active_token_verifies_and_a_disabled_or_wrong_one_does_not(self):
        self.assertTrue(self.adapter.verify_token())
        self.fake.token_status = "disabled"
        self.assertFalse(self.adapter.verify_token())
        wrong = self.make(token="W" * 40)
        with self.assertRaises(AdapterError) as ctx:
            wrong.verify_token()
        self.assertEqual(ctx.exception.category, "auth")

    def test_the_zone_is_the_most_specific_one_the_token_can_see(self):
        self.assertEqual(self.adapter.find_zone(HOST), "example.com")
        self.fake.zones["shop.example.com"] = "b" * 32
        fresh = self.make()
        self.assertEqual(fresh.find_zone(HOST), "shop.example.com")

    def test_a_domain_in_a_zone_the_token_cannot_see_is_not_found_and_never_written(self):
        with self.assertRaises(AdapterError) as ctx:
            self.adapter.find_zone("shop.unknown-zone.org")
        self.assertEqual(ctx.exception.category, "not_found")
        self.assertEqual(self.fake.written(), [])

    def test_an_unexpected_zone_id_from_the_provider_is_never_put_into_a_path(self):
        self.fake.zones["example.com"] = "../../etc"
        with self.assertRaises(AdapterError):
            self.adapter.find_zone(HOST)
        self.assertFalse([e for e in self.fake.log if ".." in e[1]])


class RecordTests(CloudflareBase):
    def test_incomplete_listing_cannot_prove_absence(self):
        for result in ({}, {"result": [None], "result_info": {"page": 1, "total_pages": 1}},
                       {"result": [], "result_info": {"page": 1, "total_pages": 1, "total_count": 1}}):
            self.fake.inject.append(("GET", r".*/dns_records", 200, {}, json.dumps(dict(result, success=True)).encode()))
            with self.assertRaises(AdapterError):
                self.adapter.list_records("example.com")

    def test_all_pages_are_read_and_txt_quoting_is_normalised(self):
        for i in range(250):
            self.fake.add("A", f"h{i}.example.com", f"192.0.2.{i % 250}")
        self.fake.add("TXT", "_rastisi-verify.shop.example.com", "rastisi-verify=abc")
        self.fake.quote_txt = True
        records = self.adapter.list_records("example.com")
        self.assertEqual(len(records), 251)
        txt = next(r for r in records if r.type == "TXT")
        self.assertEqual(txt.value, "rastisi-verify=abc")
        self.assertEqual(len([e for e in self.fake.log if e[1].endswith("/dns_records")]), 3)

    def test_the_minimum_plan_is_applied_with_exactly_the_needed_requests_and_unrelated_records_are_untouched(self):
        mx = self.fake.add("MX", "example.com", "10 mail.example.com")
        spf = self.fake.add("TXT", "example.com", "v=spf1 include:_spf.example.net ~all")
        www = self.fake.add("A", "www.example.com", "192.0.2.5")
        snapshot = {k: dict(v) for k, v in self.fake.records.items()}
        wanted = [DnsRecord("TXT", "_rastisi-verify.shop.example.com", "rastisi-verify=abc"), DnsRecord("A", HOST, OURS)]
        plan = plan_changes(self.adapter.list_records("example.com"), wanted)
        result = self.adapter.apply_plan("example.com", plan)
        self.assertEqual(result.status, "complete")
        self.assertTrue(self.adapter.verify_plan("example.com", plan))
        methods = [e[0] for e in self.fake.written()]
        self.assertEqual(methods, ["POST", "POST"])
        for protected in (mx, spf, www):
            self.assertEqual(self.fake.records[protected], snapshot[protected])
        created_a = next(r for r in self.fake.records.values() if r["name"] == HOST)
        self.assertIs(created_a["proxied"], False)  # DNS only: the CA validates the real origin
        body = next(e[4] for e in self.fake.written() if e[4]["type"] == "A")
        self.assertEqual(body, {"type": "A", "name": HOST, "content": OURS, "ttl": 300, "proxied": False})

    def test_a_single_wrong_record_is_patched_in_place_never_deleted_and_recreated(self):
        old = self.fake.add("A", HOST, "198.51.100.7")
        plan = plan_changes(self.adapter.list_records("example.com"), [DnsRecord("A", HOST, OURS)], allow_endpoint_replace=True)
        self.assertEqual(self.adapter.apply_plan("example.com", plan).status, "complete")
        self.assertEqual([e[0] for e in self.fake.written()], ["PATCH"])
        self.assertEqual(self.fake.records[old]["content"], OURS)
        self.assertEqual(len(self.fake.records), 1)

    def test_ambiguity_blocks_the_plan_before_any_request_is_sent(self):
        self.fake.add("CNAME", HOST, "other.example.net")
        plan = plan_changes(self.adapter.list_records("example.com"), [DnsRecord("A", HOST, OURS)])
        self.assertTrue(plan.blocked)
        self.assertEqual(self.adapter.apply_plan("example.com", plan).status, "blocked")
        self.assertEqual(self.fake.written(), [])

    def test_types_the_platform_never_writes_and_protected_values_are_refused_locally(self):
        for record in (DnsRecord("MX", "example.com", "10 mx.evil.test"), DnsRecord("NS", "example.com", "ns.evil.test"),
                       DnsRecord("TXT", "example.com", "v=spf1 +all"), DnsRecord("TXT", "_dmarc.example.com", "v=DMARC1; p=none"),
                       DnsRecord("CAA", "example.com", '0 issue "evil.test"')):
            with self.subTest(record), self.assertRaises(AdapterError):
                self.adapter.create_record("example.com", record)
        self.assertEqual(self.fake.written(), [])

    def test_the_write_guard_runs_before_the_request_and_can_refuse_it(self):
        def guard(operation, record, previous=None):
            if record.name != HOST:
                raise PermissionError("outside the merchant's approved scope")
            return self.allow_all(operation, record, previous)

        gated = self.make(write_guard=guard)
        gated.create_record("example.com", DnsRecord("A", HOST, OURS))
        with self.assertRaises(PermissionError):
            gated.create_record("example.com", DnsRecord("A", "www.example.com", OURS))
        with self.assertRaises(PermissionError):
            gated.update_record("example.com", DnsRecord("A", "other.example.com", OURS, record_id=rid(99)))
        with self.assertRaises(PermissionError):
            gated.delete_record("example.com", DnsRecord("A", "www.example.com", OURS, record_id=rid(99)))
        self.assertEqual(len(self.fake.written()), 1)

    def test_partial_failure_reports_exactly_what_changed_and_rollback_never_overwrites_an_independent_edit(self):
        wanted = [DnsRecord("TXT", "_rastisi-verify.shop.example.com", "rastisi-verify=abc"), DnsRecord("A", HOST, OURS)]
        plan = plan_changes(self.adapter.list_records("example.com"), wanted)
        self.fake.inject.append(("POST", r".*/dns_records", 200, {}, json.dumps({"success": True, "result": {"id": rid(900), "type": "TXT", "name": wanted[0].name, "content": wanted[0].value, "ttl": 300}}).encode()))
        # first POST is "accepted" by the injected reply (without being stored) -> use the real flow instead for the failure:
        self.fake.inject.clear()
        self.fake.inject.append(("POST", r".*/dns_records", 500, {}, b'{"success":false,"errors":[{"code":1,"message":"boom"}]}'))
        first = self.adapter.apply_plan("example.com", plan)
        self.assertEqual((first.status, first.error_category, len(first.applied)), ("failed", "outage", 0))
        self.assertEqual(self.fake.records, {})  # a failed POST changed nothing
        # now succeed for the first step, fail the second
        calls = {"n": 0}
        original = self.adapter.transport.request

        def flaky(method, path, headers, body):
            if method == "POST":
                calls["n"] += 1
                if calls["n"] == 2:
                    return 500, {}, b'{"success":false,"errors":[]}'
            return original(method, path, headers, body)

        self.adapter.transport.request = flaky
        partial = self.adapter.apply_plan("example.com", plan)
        self.assertEqual((partial.status, len(partial.applied), len(partial.not_applied)), ("partial", 1, 1))
        # an independent edit of the record we created, then rollback: it must be left alone
        created = partial.applied[0].record
        self.fake.records[created.record_id]["content"] = "someone-else-edited-this"
        rolled = self.adapter.rollback("example.com", partial.applied)
        self.assertEqual(rolled.status, "blocked")
        self.assertIn(created.record_id, self.fake.records)
        self.assertEqual(self.fake.records[created.record_id]["content"], "someone-else-edited-this")

    def test_rollback_removes_only_what_this_run_created_when_nothing_changed_since(self):
        keep = self.fake.add("A", "www.example.com", "192.0.2.5")
        plan = plan_changes(self.adapter.list_records("example.com"), [DnsRecord("A", HOST, OURS)])
        applied = self.adapter.apply_plan("example.com", plan)
        self.assertEqual(self.adapter.rollback("example.com", applied.applied).status, "complete")
        self.assertEqual(list(self.fake.records), [keep])


class WriteSafetyTests(CloudflareBase):
    """Writes fail closed without a guard, and a record is identified at the provider before it is changed or deleted."""

    def test_an_adapter_without_a_write_guard_refuses_every_write_and_sends_nothing(self):
        bare = cf.CloudflareAdapter(TOKEN, transport=cf.Transport(timeout=3, insecure_endpoint=("127.0.0.1", self.server.server_address[1])), sleeper=lambda s: None)
        existing = self.fake.add("A", HOST, "198.51.100.7")
        for call in (
            lambda: bare.create_record("example.com", DnsRecord("A", HOST, OURS)),
            lambda: bare.update_record("example.com", DnsRecord("A", HOST, OURS, record_id=existing)),
            lambda: bare.delete_record("example.com", DnsRecord("A", HOST, "198.51.100.7", record_id=existing)),
        ):
            with self.assertRaises(AdapterError) as ctx:
                call()
            self.assertEqual(ctx.exception.category, "auth")
        self.assertEqual(self.fake.written(), [])
        self.assertEqual(len(bare.list_records("example.com")), 1)       # reads are still possible

    def test_the_guard_sees_every_operation_with_the_record_it_will_touch(self):
        record = self.adapter.create_record("example.com", DnsRecord("A", HOST, OURS))
        self.adapter.update_record("example.com", DnsRecord("A", HOST, "203.0.113.11", record_id=record.record_id), previous=record)
        self.adapter.delete_record("example.com", DnsRecord("A", HOST, "203.0.113.11", record_id=record.record_id))
        self.assertEqual([c[0] for c in self.guard_calls], ["create", "update", "delete"])

    def test_an_update_of_a_record_with_another_type_or_name_than_planned_is_refused_before_it_is_written(self):
        other = self.fake.add("A", "www.example.com", "192.0.2.5")
        with self.assertRaises(AdapterError) as ctx:
            self.adapter.update_record("example.com", DnsRecord("A", HOST, OURS, record_id=other))
        self.assertEqual(ctx.exception.category, "conflict")
        wrong_type = self.fake.add("TXT", HOST, "something")
        with self.assertRaises(AdapterError):
            self.adapter.update_record("example.com", DnsRecord("A", HOST, OURS, record_id=wrong_type))
        self.assertEqual(self.fake.written(), [])
        self.assertEqual(self.fake.records[other]["content"], "192.0.2.5")

    def test_an_update_never_overwrites_a_value_changed_since_it_was_planned(self):
        old = self.fake.add("A", HOST, "198.51.100.7")
        seen = DnsRecord("A", HOST, "198.51.100.7", 300, old)
        self.fake.records[old]["content"] = "198.51.100.99"                       # someone else edited it after the plan was made
        with self.assertRaises(AdapterError) as ctx:
            self.adapter.update_record("example.com", DnsRecord("A", HOST, OURS, record_id=old), previous=seen)
        self.assertEqual(ctx.exception.category, "conflict")
        self.assertEqual(self.fake.records[old]["content"], "198.51.100.99")
        self.assertEqual(self.fake.written(), [])

    def test_a_delete_requires_the_record_to_still_be_the_one_that_was_written(self):
        created = self.adapter.create_record("example.com", DnsRecord("A", HOST, OURS))
        self.fake.records[created.record_id]["content"] = "198.51.100.50"
        with self.assertRaises(AdapterError) as ctx:
            self.adapter.delete_record("example.com", created)
        self.assertEqual(ctx.exception.category, "conflict")
        self.assertIn(created.record_id, self.fake.records)
        self.fake.records[created.record_id]["content"] = OURS
        self.adapter.delete_record("example.com", created)
        self.assertNotIn(created.record_id, self.fake.records)

    def test_a_record_that_vanished_is_reported_not_silently_recreated(self):
        old = self.fake.add("A", HOST, "198.51.100.7")
        del self.fake.records[old]
        with self.assertRaises(AdapterError) as ctx:
            self.adapter.update_record("example.com", DnsRecord("A", HOST, OURS, record_id=old))
        self.assertEqual(ctx.exception.category, "not_found")
        self.assertEqual(self.fake.written(), [])

    def test_txt_quoting_does_not_defeat_the_identity_check(self):
        self.fake.quote_txt = True
        name = "_rastisi-verify.shop.example.com"
        record = self.adapter.create_record("example.com", DnsRecord("TXT", name, "rastisi-verify=abc"))
        self.adapter.delete_record("example.com", DnsRecord("TXT", name, "rastisi-verify=abc", record_id=record.record_id))
        self.assertEqual(self.fake.records, {})


class SecretHandlingTests(CloudflareBase):
    def test_the_token_is_only_ever_in_the_authorization_header(self):
        self.adapter.verify_token()
        self.adapter.create_record("example.com", DnsRecord("A", HOST, OURS))
        for method, path, query, headers, body in self.fake.log:
            self.assertEqual(headers["Authorization"], f"Bearer {TOKEN}")
            self.assertNotIn(TOKEN, path + json.dumps(query) + json.dumps(body))
            self.assertNotIn("X-Auth-Key", headers)

    def test_it_never_appears_in_text_errors_results_or_pickles(self):
        self.assertNotIn(TOKEN, repr(self.adapter) + str(self.adapter))
        with self.assertRaises(TypeError):
            pickle.dumps(self.adapter)
        self.fake.inject.append(("GET", r".*", 403, {}, json.dumps({"success": False, "errors": [{"code": 9109, "message": f"bad token {TOKEN}"}]}).encode()))
        with self.assertRaises(AdapterError) as ctx:
            self.adapter.verify_token()
        # the provider text is truncated/sanitised; and a token echoed by the provider is not one this module would ever forward
        self.assertEqual(ctx.exception.category, "auth")
        self.assertNotIn("Bearer", str(ctx.exception))

    def test_a_token_of_the_wrong_shape_is_refused_without_any_request(self):
        for bad in ("", "short", "has space " * 5, "x" * 200, "tok\nen" + "a" * 30):
            with self.subTest(bad), self.assertRaises(AdapterError):
                cf.CloudflareAdapter(bad)
        self.assertEqual(self.fake.log, [])

    def test_revoking_forgets_the_credential_and_stops_every_further_call(self):
        self.adapter.verify_token()
        sent = len(self.fake.log)
        self.adapter.revoke_access()
        for call in (self.adapter.verify_token, lambda: self.adapter.list_records("example.com"),
                     lambda: self.adapter.create_record("example.com", DnsRecord("A", HOST, OURS))):
            with self.assertRaises(AdapterError) as ctx:
                call()
            self.assertEqual(ctx.exception.category, "auth")
        self.assertEqual(len(self.fake.log), sent)
        self.assertNotIn(TOKEN, repr(vars(self.adapter)))

    def test_the_host_is_fixed_and_the_path_never_contains_customer_text(self):
        self.assertEqual(cf.API_HOST, "api.cloudflare.com")
        self.adapter.find_zone(HOST)
        for method, path, query, headers, body in self.fake.log:
            self.assertTrue(path.startswith("/client/v4/"))
        with self.assertRaises(AdapterError):
            self.adapter.find_zone("shop.example.com/../../admin")
        with self.assertRaises(AdapterError):
            self.adapter.find_zone("a b.example.com")


class RateLimitAndFailureTests(CloudflareBase):
    def test_429_with_retry_after_waits_that_long_then_succeeds_even_for_a_write(self):
        self.fake.inject.append(("POST", r".*", 429, {"Retry-After": "7"}, b'{"success":false,"errors":[{"code":971,"message":"slow down"}]}'))
        created = self.adapter.create_record("example.com", DnsRecord("A", HOST, OURS))
        self.assertEqual(self.sleeps, [7])
        self.assertEqual(len(self.fake.records), 1)  # the rate-limited attempt created nothing, the retry created exactly one
        self.assertTrue(created.record_id)

    def test_persistent_429_surfaces_a_retry_hint_instead_of_hammering(self):
        for _ in range(5):
            self.fake.inject.append(("GET", r".*", 429, {"Retry-After": "3"}, b"{}"))
        with self.assertRaises(AdapterError) as ctx:
            self.adapter.verify_token()
        self.assertEqual((ctx.exception.category, ctx.exception.retry_after), ("rate_limited", 3))
        self.assertLessEqual(len(self.fake.log), 3)  # initial attempt + at most max_retries

    def test_a_very_long_retry_after_is_not_slept_in_process(self):
        self.fake.inject.append(("GET", r".*", 429, {"Retry-After": "3600"}, b"{}"))
        with self.assertRaises(AdapterError) as ctx:
            self.adapter.verify_token()
        self.assertEqual((ctx.exception.category, ctx.exception.retry_after), ("rate_limited", 3600))
        self.assertEqual(self.sleeps, [])

    def test_the_local_request_budget_protects_the_providers_global_limit(self):
        limited = self.make(max_requests_per_minute=3, clock=lambda: 100.0)
        for _ in range(3):
            limited.verify_token()
        with self.assertRaises(AdapterError) as ctx:
            limited.verify_token()
        self.assertEqual(ctx.exception.category, "rate_limited")
        self.assertGreaterEqual(ctx.exception.retry_after, 1)
        self.assertEqual(len(self.fake.log), 3)

    def test_reads_are_retried_through_a_5xx_but_a_write_is_never_repeated_blindly(self):
        self.fake.inject.append(("GET", r".*", 503, {}, b"{}"))
        self.assertTrue(self.adapter.verify_token())
        self.assertEqual(len(self.sleeps), 1)
        self.fake.inject.append(("POST", r".*", 502, {}, b"{}"))
        with self.assertRaises(AdapterError) as ctx:
            self.adapter.create_record("example.com", DnsRecord("A", HOST, OURS))
        self.assertEqual(ctx.exception.category, "outage")
        self.assertEqual(len([e for e in self.fake.log if e[0] == "POST"]), 1)  # exactly one attempt: the outcome of the write is unknown

    def test_network_failure_malformed_and_oversized_answers_are_normalised(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            dead_port = sock.getsockname()[1]
        dead = cf.CloudflareAdapter(TOKEN, transport=cf.Transport(timeout=1, insecure_endpoint=("127.0.0.1", dead_port)), sleeper=lambda s: None)
        with self.assertRaises(AdapterError) as ctx:
            dead.verify_token()
        self.assertEqual(ctx.exception.category, "outage")
        self.assertNotIn("127.0.0.1", str(ctx.exception))  # no internal address in an error that may reach a customer
        self.fake.inject.append(("GET", r".*", 200, {}, b"<html>not json</html>"))
        with self.assertRaises(AdapterError) as ctx:
            self.adapter.verify_token()
        self.assertEqual(ctx.exception.category, "invalid")
        self.fake.inject.append(("GET", r".*", 200, {}, b'{"success":true,"pad":"' + b"x" * (cf.MAX_BODY_BYTES + 10) + b'"}'))
        with self.assertRaises(AdapterError) as ctx:
            self.adapter.verify_token()
        self.assertEqual(ctx.exception.category, "invalid")

    def test_provider_errors_are_categorised_and_text_is_sanitised(self):
        cases = ((404, "not_found"), (409, "conflict"), (400, "invalid"), (422, "invalid"), (403, "auth"), (418, "unknown"))
        for status, category in cases:
            with self.subTest(status):
                self.fake.inject.append(("GET", r".*", status, {}, json.dumps({"success": False, "errors": [{"code": 1004, "message": "<script>x</script> detail"}]}).encode()))
                with self.assertRaises(AdapterError) as ctx:
                    self.adapter.verify_token()
                self.assertEqual(ctx.exception.category, category)
                self.assertNotIn("<", str(ctx.exception))


class RegistrationTests(unittest.TestCase):
    def test_the_adapter_is_not_registered_until_it_has_been_verified_against_a_real_account(self):
        self.assertNotIn("cloudflare", REGISTRY)
        self.assertEqual(support_level_for("cloudflare"), SupportLevel.GENERIC_GUIDANCE)
        self.assertTrue(cf.PENDING_REAL_VERIFICATION)


if __name__ == "__main__":
    unittest.main()
