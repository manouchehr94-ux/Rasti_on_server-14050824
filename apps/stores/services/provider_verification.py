"""Reproducible verification of a DNS-provider adapter against an ISOLATED real test zone (Cloudflare first). Standard library only.

This is the procedure whose recorded success is the precondition for registering an adapter (``domain_provider_connection.register_adapter``).
It is run by an authorized person with a zone-scoped token for a zone created only for this purpose, through
``manage.py verify_provider_adapter``. It needs a real account; the code itself is exercised in CI against a local fake of the provider's API.

Safety of the procedure, each point asserted by tests:
* every run uses fresh run-specific labels (``adapter-test-<run_id>.<zone>`` and ``_rastisi-adapter-test-<run_id>.<zone>``), only TXT and A
  records, only the documentation address block 203.0.113.0/24 and TXT values starting ``rastisi-adapter-test=``: a ``TestZoneGuard`` is the
  adapter's write guard, so even a bug in this procedure cannot write anywhere else;
* ``TestZoneGuard`` enforces run ownership on BOTH ``update`` and ``delete`` (never permitting update or deletion of a record not created by
  this run) and refuses deleting a record whose live content was independently modified;
* it refuses a zone that already holds many records (default more than 50) or has any pre-existing collision on the run labels;
* dry-run and plan-validation failure perform ZERO external writes;
* every record that existed before is read back at the end (including TTL and proxied state) and must be unchanged;
* cleanup deletes only unmodified records created by this run, and reports independently edited leftovers with safe remediation;
* the token is read from the environment by the command, never from a command-line argument, and is never part of the evidence.
"""

from __future__ import annotations

import ipaddress
import secrets
import time
from contextlib import contextmanager
from datetime import datetime, timezone

from apps.stores.services import cloudflare_adapter as cf
from apps.stores.services.dns_provider_adapters import (
    AdapterError,
    DnsRecord,
    canonical_name,
    canonical_value,
    plan_changes,
)

TXT_LABEL, A_LABEL = "_rastisi-adapter-test", "adapter-test"
TXT_PREFIX = "rastisi-adapter-test="
TEST_NET = ipaddress.ip_network("203.0.113.0/24")
SUPPORTED = ("cloudflare",)


def make_transport():
    """The real, fixed-host HTTPS transport. A test replaces this function to point at a local fake."""
    return cf.Transport()


class TestZoneGuard:
    """The adapter's write guard for the verification run: nothing outside the run's test names, types, values and run-owned IDs can be written."""

    __test__ = False   # not a test class (the name starts with "Test")

    def __init__(self, zone: str, *, run_id: str = ""):
        self.zone = canonical_name(zone)
        self.run_id = run_id.strip().lower()
        suffix = f"-{self.run_id}" if self.run_id else ""
        self.txt_name = f"{TXT_LABEL}{suffix}.{self.zone}"
        self.a_name = f"{A_LABEL}{suffix}.{self.zone}"
        self.names = {self.txt_name, self.a_name}
        self.created: set[str] = set()
        self.expected_content: dict[str, tuple] = {}
        self.writes: list = []

    def check(self, operation: str, record: DnsRecord) -> None:
        rtype, name = record.type.upper(), canonical_name(record.name)
        cval = canonical_value(rtype, record.value)
        if name not in self.names or rtype not in ("TXT", "A"):
            raise AdapterError("authorization", f"the verification run may not write {rtype} {name}")
        if rtype == "A" and not _in_test_net(cval):
            raise AdapterError("authorization", "only documentation addresses (203.0.113.0/24) may be written")
        if rtype == "TXT" and not cval.startswith(TXT_PREFIX):
            raise AdapterError("authorization", "only rastisi-adapter-test= values may be written")
        if operation in ("update", "delete") and (not record.record_id or record.record_id not in self.created):
            raise AdapterError("authorization", f"only records created by this run may be {operation}d")
        if operation == "delete" and record.record_id in self.expected_content:
            expected = self.expected_content[record.record_id]
            actual = (rtype, name, cval, record.ttl, record.proxied, record.comment or None)
            if actual != expected:
                raise AdapterError("conflict", "refusing to delete a record whose live content or metadata was independently modified")

    def __call__(self, operation, record, previous=None):
        self.check(operation, record)
        guard = self

        @contextmanager
        def block():
            written: dict = {}
            yield written
            rid = str(written.get("record_id") or record.record_id)
            rtype = record.type.upper()
            cname = canonical_name(record.name)
            cval = canonical_value(rtype, record.value)
            eff_ttl = written.get("ttl", record.ttl)
            eff_proxied = written.get("proxied", record.proxied)
            eff_comment = (written.get("comment") if "comment" in written else record.comment) or None
            if operation == "create" and rid:
                guard.created.add(rid)
                guard.expected_content[rid] = (rtype, cname, cval, eff_ttl, eff_proxied, eff_comment)
            elif operation == "update" and rid:
                guard.expected_content[rid] = (rtype, cname, cval, eff_ttl, eff_proxied, eff_comment)
            elif operation == "delete" and rid:
                guard.expected_content.pop(rid, None)
            guard.writes.append((operation, rtype, cname))
        return block()


def _in_test_net(value: str) -> bool:
    try:
        return ipaddress.ip_address(value.strip()) in TEST_NET
    except ValueError:
        return False


def _snapshot(records) -> dict:
    return {
        r.record_id: (r.type.upper(), canonical_name(r.name), canonical_value(r.type, r.value), r.ttl, r.proxied, r.comment or None)
        for r in records
    }


def run_cloudflare_verification(
    token: str,
    zone: str,
    *,
    transport=None,
    allowed_test_zones=None,
    max_existing_records: int = 50,
    dry_run: bool = False,
    run_id: str | None = None,
    sleeper=time.sleep,
    clock=time.monotonic,
) -> dict:
    """Run the procedure. Returns the evidence document. Never raises for a failed check: a failure is evidence (``all_passed`` False).
    If ``allowed_test_zones`` is supplied, ``zone`` must match an exact entry in that allowlist before any request is sent."""
    zone = canonical_name(zone)
    run_id = (run_id or secrets.token_hex(4)).strip().lower()
    started = datetime.now(timezone.utc)
    checks: list = []
    leftovers: list = []
    guard = TestZoneGuard(zone, run_id=run_id)
    if allowed_test_zones is not None:
        allow_set = {canonical_name(z) for z in allowed_test_zones if str(z or "").strip()}
        if zone not in allow_set:
            checks.append({"check": "zone_in_dedicated_test_allowlist", "passed": False, "detail": "zone not in allowlist"})
            return {
                "provider": "cloudflare", "zone": zone, "run_id": run_id,
                "started_at": started.isoformat(), "finished_at": datetime.now(timezone.utc).isoformat(),
                "requests_sent": 0, "writes": [], "leftovers": [], "status": "blocked",
                "checks": checks, "all_passed": False, "revoke_access_ok": False,
            }

    def check(name: str, ok: bool, detail: str = "") -> bool:
        checks.append({"check": name, "passed": bool(ok), "detail": detail[:200]})
        return bool(ok)

    adapter = cf.CloudflareAdapter(token, write_guard=guard, transport=transport or make_transport(), sleeper=sleeper, clock=clock)
    before = {}
    try:
        try:
            if not check("token_is_active", adapter.verify_token()):
                return _evidence(checks, started, adapter, zone, guard, run_id=run_id, leftovers=leftovers, status="failed")
            found = adapter.find_zone(guard.a_name)
            if not check("zone_is_the_one_named_and_visible_to_the_token", found == zone, f"found {found}"):
                return _evidence(checks, started, adapter, zone, guard, run_id=run_id, leftovers=leftovers, status="failed")
            records = adapter.list_records(zone)
            before = _snapshot(records)
            if not check("zone_is_small_enough_to_be_an_isolated_test_zone", len(records) <= max_existing_records, f"{len(records)} records"):
                return _evidence(checks, started, adapter, zone, guard, run_id=run_id, leftovers=leftovers, status="blocked")

            collisions = [r for r in records if canonical_name(r.name) in guard.names]
            if not check("run_labels_have_no_preexisting_collision", not collisions, f"{len(collisions)} collisions"):
                return _evidence(checks, started, adapter, zone, guard, run_id=run_id, leftovers=leftovers, status="blocked")

            wanted = [
                DnsRecord("TXT", guard.txt_name, f"{TXT_PREFIX}{run_id}-one"),
                DnsRecord("A", guard.a_name, "203.0.113.10"),
            ]
            plan = plan_changes(records, wanted)
            plan_ok = (not plan.blocked) and sorted((s.action, s.record.type) for s in plan.steps) == [("create", "A"), ("create", "TXT")]
            if not check("plan_creates_exactly_the_two_test_records", plan_ok, f"blocked={plan.blocked} steps={len(plan.steps)}"):
                return _evidence(checks, started, adapter, zone, guard, run_id=run_id, leftovers=leftovers, status="blocked")

            if dry_run:
                check("dry_run_only_reads", True, "no write was sent")
                ev = _evidence(checks, started, adapter, zone, guard, run_id=run_id, leftovers=leftovers, status="dry_run")
                ev["all_passed"] = False
                ev["dry_run"] = True
                ev["dry_run_passed"] = True
                return ev

            applied = adapter.apply_plan(zone, plan)
            if not check("apply_plan_completes", applied.status == "complete", applied.status + " " + applied.error_category):
                raise AdapterError(applied.error_category or "apply_failed", "apply_plan did not complete")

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
                    # Revert our own simulated independent edit back to `changed` so cleanup can verify safe deletion of unmodified run records
                    # (separate unit tests verify that an un-reverted independent edit is refused by cleanup and reported as a leftover).
                    if live is not None and live.value == "203.0.113.12":
                        adapter._call("PATCH", f"/zones/{adapter._zone_id(zone)}/dns_records/{a_record.record_id}", payload={"content": "203.0.113.11"})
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
            # clean up even after a failure: delete ONLY unmodified records this run created; report independently modified leftovers safely
            if guard.created:
                try:
                    remaining = [r for r in adapter.list_records(zone) if r.record_id in guard.created]
                except AdapterError as exc:
                    remaining = []
                    check("cleanup_could_list_records", False, exc.category)
                for record in remaining:
                    expected = guard.expected_content.get(record.record_id)
                    live_tuple = (record.type.upper(), canonical_name(record.name), canonical_value(record.type, record.value), record.ttl, record.proxied, record.comment or None)
                    if expected is not None and live_tuple != expected:
                        leftovers.append({
                            "record_id": record.record_id,
                            "type": record.type.upper(),
                            "name": canonical_name(record.name),
                            "reason": "independently_modified",
                            "remediation": "inspect and remove manually in test zone if no longer needed",
                        })
                        continue
                    try:
                        adapter.delete_record(zone, record)
                    except AdapterError as exc:
                        leftovers.append({
                            "record_id": record.record_id,
                            "type": record.type.upper(),
                            "name": canonical_name(record.name),
                            "reason": exc.category,
                            "remediation": "inspect and remove manually in test zone",
                        })
                check(
                    "everything_created_by_this_run_was_removed_or_reported",
                    not leftovers,
                    "; ".join(f"{l['type']} {l['name']}: {l['reason']}" for l in leftovers),
                )
                try:
                    after = _snapshot(adapter.list_records(zone))
                    preexisting_unchanged = all(after.get(rid) == value for rid, value in before.items())
                    unexpected_extra = set(after) - set(before) - {l["record_id"] for l in leftovers}
                    check("records_that_existed_before_are_unchanged", preexisting_unchanged and not unexpected_extra)
                except AdapterError as exc:
                    check("final_read_back", False, exc.category)
    except AdapterError as exc:
        check("run_completed_without_provider_error", False, f"{exc.category}")
    overall = "passed" if (checks and all(c["passed"] for c in checks)) else ("partial" if leftovers else "failed")
    return _evidence(checks, started, adapter, zone, guard, run_id=run_id, leftovers=leftovers, status=overall)


def _evidence(checks, started, adapter, zone, guard, *, run_id: str = "", leftovers: list | None = None, status: str = "") -> dict:
    """The document a reviewer attaches. No credential, no record value other than the documented test values."""
    finished = datetime.now(timezone.utc)
    revoke_ok = False
    try:
        adapter.revoke_access()
        revoke_ok = True
    except AdapterError:
        revoke_ok = False
    checks.append({"check": "revoke_access", "passed": revoke_ok, "detail": "in-memory credential cleared" if revoke_ok else "revoke_access raised AdapterError"})
    all_passed = bool(checks) and all(c["passed"] for c in checks) and revoke_ok
    return {
        "provider": "cloudflare",
        "adapter_version": getattr(adapter, "adapter_version", "1.0"),
        "run_id": run_id,
        "zone": zone,
        "started_at": started.isoformat(),
        "finished_at": finished.isoformat(),
        "requests_sent": adapter.requests_made,
        "writes": [f"{op} {rtype} {name}" for op, rtype, name in guard.writes],
        "leftovers": list(leftovers or []),
        "status": status or ("passed" if all_passed else "failed"),
        "checks": checks,
        "all_passed": all_passed,
        "revoke_access_ok": revoke_ok,
        "credential": "read from the environment; never printed, never stored; forgotten in memory at the end",
        "not_covered": [
            "a production-sized zone",
            "provider-side token revocation (the account owner does that)",
            "rate limits beyond the documented headers",
        ],
    }
