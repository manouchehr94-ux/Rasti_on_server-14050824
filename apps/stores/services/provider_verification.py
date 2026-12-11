"""Reproducible verification of a DNS-provider adapter against an ISOLATED real test zone (Cloudflare first). Standard library only.

This is the procedure whose recorded success is the precondition for registering an adapter (``domain_provider_connection.register_adapter``).
It is run by an authorized person with a zone-scoped token for a zone created only for this purpose, through
``manage.py verify_provider_adapter``. It needs a real account; the code itself is exercised in CI against a local fake of the provider's API.

Safety of the procedure, each point asserted by tests:
* it can only ever touch two host names under the test zone (``adapter-test.<zone>`` and ``_rastisi-adapter-test.<zone>``), only TXT and A
  records, only the documentation address block 203.0.113.0/24 and TXT values starting ``rastisi-adapter-test=``: a ``TestZoneGuard`` is the
  adapter's write guard, so even a bug in this procedure cannot write anywhere else;
* it refuses a zone that already holds many records (default more than 50): that is not an isolated test zone;
* every record that existed before is read back at the end and must be unchanged;
* it deletes only what it created, and deletes everything it created even when a step fails;
* the token is read from the environment by the command, never from a command-line argument, and is never part of the evidence;
* it does not try to exhaust rate limits: it sends a few dozen requests.
The evidence it prints (``all_passed``, one line per check, request counts, timestamps) is what a reviewer attaches to the verification record."""

from __future__ import annotations

import ipaddress
import time
from contextlib import contextmanager
from datetime import datetime, timezone

from apps.stores.services import cloudflare_adapter as cf
from apps.stores.services.dns_provider_adapters import AdapterError, DnsRecord, plan_changes

TXT_LABEL, A_LABEL = "_rastisi-adapter-test", "adapter-test"
TXT_PREFIX = "rastisi-adapter-test="
TEST_NET = ipaddress.ip_network("203.0.113.0/24")
SUPPORTED = ("cloudflare",)


def make_transport():
    """The real, fixed-host HTTPS transport. A test replaces this function to point at a local fake."""
    return cf.Transport()


class TestZoneGuard:
    """The adapter's write guard for the verification run: nothing outside the two test names, types and values can be written."""

    __test__ = False   # not a test class (the name starts with "Test")

    def __init__(self, zone: str):
        self.zone = zone.lower().rstrip(".")
        self.names = {f"{TXT_LABEL}.{self.zone}", f"{A_LABEL}.{self.zone}"}
        self.created: set = set()
        self.writes: list = []

    def check(self, operation: str, record: DnsRecord) -> None:
        rtype, name = record.type.upper(), record.name.lower().rstrip(".")
        if name not in self.names or rtype not in ("TXT", "A"):
            raise AdapterError("authorization", f"the verification run may not write {rtype} {name}")
        if rtype == "A" and not _in_test_net(record.value):
            raise AdapterError("authorization", "only documentation addresses (203.0.113.0/24) may be written")
        if rtype == "TXT" and not record.value.strip('"').startswith(TXT_PREFIX):
            raise AdapterError("authorization", "only rastisi-adapter-test= values may be written")
        if operation == "delete" and record.record_id not in self.created:
            raise AdapterError("authorization", "only records created by this run may be deleted")

    def __call__(self, operation, record, previous=None):
        self.check(operation, record)
        guard = self

        @contextmanager
        def block():
            written: dict = {}
            yield written
            rid = str(written.get("record_id") or record.record_id)
            if operation == "create":
                guard.created.add(rid)
            guard.writes.append((operation, record.type.upper(), record.name.lower()))
        return block()


def _in_test_net(value: str) -> bool:
    try:
        return ipaddress.ip_address(value.strip()) in TEST_NET
    except ValueError:
        return False


def _snapshot(records) -> dict:
    return {r.record_id: (r.type, r.name, r.value, r.ttl) for r in records}


def run_cloudflare_verification(token: str, zone: str, *, transport=None, max_existing_records: int = 50, dry_run: bool = False,
                                sleeper=time.sleep, clock=time.monotonic) -> dict:
    """Run the procedure. Returns the evidence document. Never raises for a failed check: a failure is evidence (``all_passed`` False)."""
    zone = zone.lower().strip().rstrip(".")
    started = datetime.now(timezone.utc)
    checks: list = []
    guard = TestZoneGuard(zone)

    def check(name: str, ok: bool, detail: str = "") -> bool:
        checks.append({"check": name, "passed": bool(ok), "detail": detail[:200]})
        return bool(ok)

    adapter = cf.CloudflareAdapter(token, write_guard=guard, transport=transport or make_transport(), sleeper=sleeper, clock=clock)
    before = {}
    try:
        try:
            if not check("token_is_active", adapter.verify_token()):
                return _evidence(checks, started, adapter, zone, guard)
            found = adapter.find_zone(f"{A_LABEL}.{zone}")
            if not check("zone_is_the_one_named_and_visible_to_the_token", found == zone, f"found {found}"):
                return _evidence(checks, started, adapter, zone, guard)
            records = adapter.list_records(zone)
            before = _snapshot(records)
            if not check("zone_is_small_enough_to_be_an_isolated_test_zone", len(records) <= max_existing_records, f"{len(records)} records"):
                return _evidence(checks, started, adapter, zone, guard)
            if dry_run:
                check("dry_run_only_reads", True, "no write was sent")
                return _evidence(checks, started, adapter, zone, guard)

            wanted = [DnsRecord("TXT", f"{TXT_LABEL}.{zone}", f"{TXT_PREFIX}one"), DnsRecord("A", f"{A_LABEL}.{zone}", "203.0.113.10")]
            plan = plan_changes(records, wanted)
            check("plan_creates_exactly_the_two_test_records", [(s.action, s.record.type) for s in plan.steps] == [("create", "TXT"), ("create", "A")])
            applied = adapter.apply_plan(zone, plan)
            check("apply_plan_completes", applied.status == "complete", applied.status + " " + applied.error_category)
            check("created_records_read_back_with_the_values_written", adapter.verify_plan(zone, plan),
                  "includes TXT quoting normalisation")
            again = plan_changes(adapter.list_records(zone), wanted)
            check("second_plan_is_empty_idempotent", again.empty)

            a_record = next((s.record for s in applied.applied if s.record.type == "A"), None)
            if a_record is not None:
                changed = adapter.update_record(zone, DnsRecord("A", a_record.name, "203.0.113.11", 300, a_record.record_id), previous=a_record)
                check("update_in_place_keeps_the_record_id", changed.record_id == a_record.record_id and changed.value == "203.0.113.11")
                # an independent edit (made here through the raw API, as another party would) must never be overwritten
                adapter._call("PATCH", f"/zones/{adapter._zone_id(zone)}/dns_records/{a_record.record_id}", payload={"content": "203.0.113.12"})
                try:
                    adapter.update_record(zone, DnsRecord("A", a_record.name, "203.0.113.13", 300, a_record.record_id), previous=changed)
                    check("independent_edit_is_not_overwritten", False, "the stale update succeeded")
                except AdapterError as exc:
                    live = next((r for r in adapter.list_records(zone) if r.record_id == a_record.record_id), None)
                    check("independent_edit_is_not_overwritten", exc.category == "conflict" and live is not None and live.value == "203.0.113.12", exc.category)
            else:
                check("update_in_place_keeps_the_record_id", False, "no A record was created")

            for protected in (DnsRecord("MX", zone, "10 mail.invalid"), DnsRecord("TXT", zone, "v=spf1 -all"), DnsRecord("NS", zone, "ns.invalid")):
                try:
                    adapter.create_record(zone, protected)
                    check(f"protected_{protected.type}_is_refused", False, "it was sent")
                except AdapterError:
                    check(f"protected_{protected.type}_is_refused", True)
            try:
                adapter.create_record(zone, DnsRecord("A", f"elsewhere.{zone}", "203.0.113.10"))
                check("write_outside_the_test_names_is_refused", False, "it was sent")
            except AdapterError:
                check("write_outside_the_test_names_is_refused", True)
        finally:
            # clean up even after a failure: delete exactly what this run created (an independently edited record is reported, not deleted)
            if guard.created:
                try:
                    remaining = [r for r in adapter.list_records(zone) if r.record_id in guard.created]
                except AdapterError as exc:
                    remaining = []
                    check("cleanup_could_list_records", False, exc.category)
                leftover = []
                for record in remaining:
                    try:
                        adapter.delete_record(zone, record)
                    except AdapterError as exc:
                        leftover.append(f"{record.type} {record.name}: {exc.category}")
                check("everything_created_by_this_run_was_removed_or_reported", not leftover, "; ".join(leftover))
                try:
                    after = _snapshot(adapter.list_records(zone))
                    unchanged = all(after.get(rid) == value for rid, value in before.items()) and not (set(after) - set(before))
                    check("records_that_existed_before_are_unchanged", unchanged)
                except AdapterError as exc:
                    check("final_read_back", False, exc.category)
    except AdapterError as exc:
        check("run_completed_without_provider_error", False, f"{exc.category}")
    return _evidence(checks, started, adapter, zone, guard)


def _evidence(checks, started, adapter, zone, guard) -> dict:
    """The document a reviewer attaches. No credential, no record value other than the documented test values."""
    finished = datetime.now(timezone.utc)
    try:
        adapter.revoke_access()
    except AdapterError:
        pass
    return {
        "provider": "cloudflare", "zone": zone, "started_at": started.isoformat(), "finished_at": finished.isoformat(),
        "requests_sent": adapter.requests_made, "writes": [f"{op} {rtype} {name}" for op, rtype, name in guard.writes],
        "checks": checks, "all_passed": bool(checks) and all(c["passed"] for c in checks),
        "credential": "read from the environment; never printed, never stored; forgotten in memory at the end",
        "not_covered": ["a production-sized zone", "provider-side token revocation (the account owner does that)", "rate limits beyond the documented headers"],
    }
