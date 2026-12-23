"""DNS-provider adapter contract and minimal, safe change planner (Phase 7, standard library only).

Every provider adapter implements ``ProviderAdapter`` and is gated by:
* ``is_protected``: mail, delegation, security and domain-ownership records (MX, NS, SOA, CAA, SPF, DKIM, DMARC, ...);
  never created, updated or deleted by any plan, apply or rollback;
* ``plan_changes``: computes the minimal, atomic RRset-aware change plan against the REAL current zone;
  unrelated TXT records coexist safely, TXT values are compared case-sensitively, CNAME exclusivity considers ALL
  existing records (including protected MX/NS/SOA), mixed valid+unexpected A/AAAA RRsets are surfaced as conflicts,
  and multiple desired records never emit duplicate updates against the same record_id;
* ``verify_plan``: reads back after apply using typed canonical comparisons;
* ``rollback``: removes only records created by this run and restores only records whose live state still equals the
  recorded after-image (never reverting an independent edit).
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import re
from dataclasses import dataclass, field
from enum import Enum


class Capability(str, Enum):
    IDENTIFY = "identify"
    READ_RECORDS = "read_records"
    CREATE_RECORD = "create_record"
    UPDATE_RECORD = "update_record"
    DELETE_RECORD = "delete_record"
    VERIFY = "verify"
    REVOKE_ACCESS = "revoke_access"


class SupportLevel(str, Enum):
    FULL_AUTOMATION = "full_automation"
    PARTIAL_AUTOMATION = "partial_automation"
    GUIDED_MANUAL = "guided_manual"
    ASSISTED_MANUAL = "assisted_manual"
    GENERIC_GUIDANCE = "generic_guidance"
    UNAVAILABLE = "unavailable"


PROTECTED_TYPES = frozenset({"MX", "NS", "SOA", "CAA", "DS", "DNSKEY", "SRV", "TLSA", "PTR"})
PROTECTED_TXT_PREFIXES = (
    "v=spf1",
    "v=dkim1",
    "v=dmarc1",
    "v=tlsrptv1",
    "v=sts",
    "google-site-verification",
    "apple-domain-verification",
    "ms=",
    "facebook-domain-verification",
)
PROTECTED_TXT_NAME_PARTS = ("_domainkey", "_dmarc", "_mta-sts", "_smtp._tls", "_acme-challenge")
_PLATFORM_TXT_PREFIXES = ("rastisi-verify=", "rastisi-verify-takeover=", "rastisi-adapter-test=")
_QUOTED_CHUNK_RE = re.compile(r'"((?:[^"\\]|\\.)*)"')


class AdapterError(Exception):
    """Normalised provider error. ``category``: auth | authorization | rate_limited | not_found | conflict | outage | invalid | unknown."""

    def __init__(self, category: str, message: str = "", retry_after: int | None = None):
        super().__init__(f"{category}: {message}")
        self.category = category
        self.retry_after = retry_after


class UnsupportedCapability(AdapterError):
    def __init__(self, capability):
        super().__init__("invalid", f"capability {getattr(capability, 'value', capability)} is not supported by this adapter")


@dataclass(frozen=True)
class DnsRecord:
    type: str
    name: str
    value: str
    ttl: int = 300
    record_id: str = ""
    proxied: bool | None = None
    comment: str | None = None


@dataclass(frozen=True)
class PlanStep:
    action: str          # create | update | delete
    record: DnsRecord
    previous: DnsRecord | None = None


@dataclass
class ChangePlan:
    steps: list = field(default_factory=list)
    untouched: list = field(default_factory=list)
    conflicts: list = field(default_factory=list)   # [(record, reason)]
    required: list = field(default_factory=list)    # full desired non-protected RRset (for no-op & full verify_plan)
    plan_hash: str = ""

    @property
    def requires_extra_authorization(self) -> bool:
        return bool(self.conflicts)

    @property
    def blocked(self) -> bool:
        return bool(self.conflicts)

    @property
    def empty(self) -> bool:
        return not self.steps and not self.conflicts


@dataclass
class ApplyResult:
    status: str          # complete | partial | failed | blocked
    applied: list = field(default_factory=list)
    not_applied: list = field(default_factory=list)
    error_category: str = ""
    retry_after: int | None = None


def canonical_name(name: str) -> str:
    return (name or "").strip().lower().rstrip(".")


def _unquote_txt(raw: str) -> str:
    """Normalize DNS TXT quoting/chunking while preserving exact character case."""
    s = (raw or "").strip()
    if not s:
        return ""
    if s.startswith('"') and s.endswith('"'):
        chunks = _QUOTED_CHUNK_RE.findall(s)
        reconstructed = " ".join(f'"{c}"' for c in chunks)
        if chunks and re.sub(r"\s+", " ", s) == reconstructed:
            return "".join(c.replace('\\"', '"').replace("\\\\", "\\") for c in chunks)
        if len(s) >= 2:
            return s[1:-1]
    return s


def canonical_value(rtype: str, value: str) -> str:
    """Typed canonical representation for safe comparison.

    * TXT: preserves exact case (ownership tokens are case-sensitive), normalizes DNS quoting/chunking.
    * A / AAAA: parsed canonical IP string (e.g. compressed IPv6).
    * CNAME / NS / PTR: lowercase FQDN without trailing dot.
    """
    t = (rtype or "").strip().upper()
    v = (value or "").strip()
    if t == "TXT":
        return _unquote_txt(v)
    if t in ("A", "AAAA"):
        try:
            return ipaddress.ip_address(v).compressed
        except ValueError:
            return v.lower()
    if t in ("CNAME", "NS", "PTR"):
        return v.lower().rstrip(".")
    return v


def _platform_txt_prefix(value: str) -> str:
    cval = canonical_value("TXT", value)
    for prefix in _PLATFORM_TXT_PREFIXES:
        if cval.startswith(prefix):
            return prefix
    return ""


def is_protected(record: DnsRecord) -> bool:
    """True for records automation must NEVER create, modify or delete (mail, delegation, security, third-party verifications)."""
    rtype = (record.type or "").strip().upper()
    name = canonical_name(record.name)
    if rtype in PROTECTED_TYPES:
        return True
    if any(part in name for part in PROTECTED_TXT_NAME_PARTS):
        return True
    if rtype == "TXT":
        val_lower = canonical_value("TXT", record.value).lower()
        if any(val_lower.startswith(p) for p in PROTECTED_TXT_PREFIXES):
            return True
    return False


def _record_dict(r: DnsRecord | None) -> dict | None:
    if r is None:
        return None
    return {
        "type": (r.type or "").strip().upper(),
        "name": canonical_name(r.name),
        "value": canonical_value(r.type, r.value),
        "ttl": r.ttl,
        "record_id": r.record_id,
        "proxied": r.proxied,
        "comment": r.comment,
    }


def _records_equal(a: DnsRecord, b: DnsRecord) -> bool:
    """Strict equality across meaningful DNS record fields and metadata."""
    return (
        (a.type or "").strip().upper() == (b.type or "").strip().upper()
        and canonical_name(a.name) == canonical_name(b.name)
        and canonical_value(a.type, a.value) == canonical_value(b.type, b.value)
        and a.ttl == b.ttl
        and a.proxied == b.proxied
        and (a.comment or None) == (b.comment or None)
    )


def _compute_plan_hash(steps: list[PlanStep], conflicts: list, required: list[DnsRecord]) -> str:
    step_items = sorted(
        [
            {
                "action": s.action,
                "record": _record_dict(s.record),
                "previous": _record_dict(s.previous),
            }
            for s in steps
        ],
        key=lambda x: (x["action"], x["record"]["type"], x["record"]["name"], x["record"]["value"], x["record"]["record_id"]),
    )
    conflict_items = sorted(
        [{"record": _record_dict(r), "reason": reason} for r, reason in conflicts],
        key=lambda x: (x["reason"], x["record"]["type"], x["record"]["name"], x["record"]["value"]),
    )
    required_items = sorted(
        [_record_dict(r) for r in required],
        key=lambda x: (x["type"], x["name"], x["value"]),
    )
    payload = {"steps": step_items, "conflicts": conflict_items, "required": required_items}
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def plan_changes(
    current: list[DnsRecord],
    required: list[DnsRecord],
    *,
    allow_endpoint_replace: bool = False,
    known_owned_record_ids: frozenset[str] | set[str] | None = None,
    known_owned_records: dict[str, DnsRecord] | None = None,
) -> ChangePlan:
    """Compute the minimal, deterministic, RRset-aware change plan from ``current`` to ``required``.

    Guarantees:
    1. Protected record intent (MX, NS, SOA, SPF, DKIM, DMARC, etc.) is rejected early as a conflict.
    2. Desired RRset is validated as a whole (e.g. requiring both CNAME and A/AAAA/TXT at one owner is blocked).
    3. TXT comparisons are case-sensitive; unrelated TXT records coexist untouched. A TXT record is ONLY updated if its
       ``record_id`` is explicitly in ``known_owned_record_ids`` (prefix alone is never ownership proof).
    4. CNAME exclusivity checks ALL records at the owner name, including protected records (e.g. MX/NS/SOA).
    5. Both address families (A and AAAA) are assessed together: unexpected alternate-family records (e.g. AAAA when
       only A is approved) and mixed valid + unexpected RRsets are surfaced as conflicts.
    6. Replacing an existing serving endpoint record (A/AAAA/CNAME with a different value) requires explicit
       ``allow_endpoint_replace=True`` consent; otherwise a conflict blocks automation.
    7. Updates preserve live ``ttl``, ``proxied``, and ``comment`` by default instead of resetting them.
    """
    owned_records = dict(known_owned_records or {})
    plan = ChangePlan(untouched=[r for r in current if is_protected(r)])
    grouped: dict[tuple[str, str], list[DnsRecord]] = {}
    desired_types_by_name: dict[str, set[str]] = {}
    seen_desired: set[tuple[str, str, str]] = set()
    clean_required: list[DnsRecord] = []

    for want in required:
        rtype = (want.type or "").strip().upper()
        cname = canonical_name(want.name)
        cval = canonical_value(rtype, want.value)
        if is_protected(want):
            plan.conflicts.append((want, "protected_record_not_allowed"))
            continue
        key = (rtype, cname, cval)
        if key in seen_desired:
            continue
        seen_desired.add(key)
        clean_required.append(DnsRecord(rtype, cname, cval, want.ttl, want.record_id, proxied=want.proxied, comment=want.comment))
        grouped.setdefault((rtype, cname), []).append(want)
        desired_types_by_name.setdefault(cname, set()).add(rtype)

    plan.required = list(clean_required)

    # Validate desired RRset as a whole: CNAME cannot coexist with any other desired type at the same owner name.
    conflicted_desired_owners: set[str] = set()
    for cname, rtypes in sorted(desired_types_by_name.items()):
        if "CNAME" in rtypes and len(rtypes) > 1:
            conflicted_desired_owners.add(cname)
            for rtype in sorted(rtypes):
                for want in grouped.get((rtype, cname), []):
                    plan.conflicts.append((want, "desired_cname_conflicts_with_other_record"))

    # Address-family completeness: if A (or AAAA) is required for an owner without the other family, block unexpected alternate family.
    for cname, rtypes in sorted(desired_types_by_name.items()):
        if cname in conflicted_desired_owners:
            continue
        if "A" in rtypes and "AAAA" not in rtypes:
            for r in current:
                if canonical_name(r.name) == cname and r.type.upper() == "AAAA":
                    plan.conflicts.append((r, "conflicting_alternate_address_family"))
        if "AAAA" in rtypes and "A" not in rtypes:
            for r in current:
                if canonical_name(r.name) == cname and r.type.upper() == "A":
                    plan.conflicts.append((r, "conflicting_alternate_address_family"))

    claimed_ids: set[str] = set()

    for (rtype, cname), wants in sorted(grouped.items()):
        if cname in conflicted_desired_owners:
            continue
        names_here = [r for r in current if canonical_name(r.name) == cname]
        have = [r for r in names_here if r.type.upper() == rtype]

        # CNAME exclusivity: RFC 1034 / RFC 2181 forbids CNAME coexisting with ANY other RRset (including MX/NS/SOA/TXT/A/AAAA).
        if rtype == "CNAME":
            if any(r.type.upper() != "CNAME" for r in names_here):
                for want in wants:
                    plan.conflicts.append((want, "cname_conflicts_with_existing_record"))
                continue
        else:
            if any(r.type.upper() == "CNAME" for r in names_here):
                for want in wants:
                    plan.conflicts.append((want, "existing_cname_conflicts_with_record"))
                continue

        if rtype == "TXT":
            if any(is_protected(r) for r in have):
                for want in wants:
                    plan.conflicts.append((want, "protected_existing_record"))
                continue
            for want in wants:
                cval = canonical_value("TXT", want.value)
                exact = [r for r in have if canonical_value("TXT", r.value) == cval]
                if exact:
                    plan.untouched.append(want)
                    continue
                want_prefix = _platform_txt_prefix(want.value)
                if want_prefix and owned_records:
                    # ONLY update a record whose ID AND full preimage match a proven prior platform-owned record.
                    # An ID or prefix alone is never permission to overwrite an independent edit.
                    owned_matches = [
                        r for r in have
                        if not is_protected(r)
                        and r.record_id in owned_records
                        and r.record_id not in claimed_ids
                        and _platform_txt_prefix(r.value) == want_prefix
                        and _records_equal(r, owned_records[r.record_id])
                    ]
                    if len(owned_matches) == 1:
                        prev = owned_matches[0]
                        claimed_ids.add(prev.record_id)
                        plan.steps.append(PlanStep(
                            "update",
                            DnsRecord(
                                "TXT", cname, cval,
                                prev.ttl if prev.ttl is not None else want.ttl,
                                prev.record_id,
                                proxied=prev.proxied if prev.proxied is not None else want.proxied,
                                comment=prev.comment if prev.comment is not None else want.comment,
                            ),
                            previous=prev,
                        ))
                        continue
                    if len(owned_matches) > 1:
                        plan.conflicts.append((want, "multiple_platform_txt_records"))
                        continue
                # Unrelated TXT records (even with similar prefix) coexist untouched: create a new TXT record.
                plan.steps.append(PlanStep(
                    "create",
                    DnsRecord("TXT", cname, cval, want.ttl, "", proxied=want.proxied, comment=want.comment),
                ))
            continue

        if rtype in ("A", "AAAA"):
            want_vals = [canonical_value(rtype, w.value) for w in wants]
            want_set = set(want_vals)
            have_by_val: dict[str, list[DnsRecord]] = {}
            for r in have:
                have_by_val.setdefault(canonical_value(rtype, r.value), []).append(r)
            have_set = set(have_by_val)

            if any(is_protected(r) for r in have):
                for want in wants:
                    plan.conflicts.append((want, "protected_existing_record"))
                continue

            if have_set == want_set and len(have) == len(want_set):
                plan.untouched.extend(wants)
                continue

            # Mixed valid + unexpected addresses (or superset with extras): block explicitly rather than hiding a conflict
            extras = have_set - want_set
            matched = have_set & want_set
            if extras and matched:
                for extra_val in sorted(extras):
                    for r in have_by_val[extra_val]:
                        plan.conflicts.append((r, "conflicting_extra_addresses"))
                continue

            missing_wants = []
            for w in wants:
                if canonical_value(rtype, w.value) in have_by_val:
                    plan.untouched.append(w)
                else:
                    missing_wants.append(w)
            replaceable_have = [
                r for r in have
                if canonical_value(rtype, r.value) not in want_set and r.record_id not in claimed_ids
            ]

            if len(replaceable_have) > len(missing_wants):
                for r in replaceable_have[len(missing_wants):]:
                    plan.conflicts.append((r, "conflicting_extra_addresses"))
                continue

            if replaceable_have and not allow_endpoint_replace:
                for r in replaceable_have:
                    plan.conflicts.append((r, "existing_endpoint_requires_replacement_consent"))
                continue

            for idx, want in enumerate(missing_wants):
                cval = canonical_value(rtype, want.value)
                if idx < len(replaceable_have):
                    prev = replaceable_have[idx]
                    if prev.record_id:
                        claimed_ids.add(prev.record_id)
                    plan.steps.append(PlanStep(
                        "update",
                        DnsRecord(
                            rtype, cname, cval,
                            prev.ttl if prev.ttl is not None else want.ttl,
                            prev.record_id,
                            proxied=prev.proxied if prev.proxied is not None else want.proxied,
                            comment=prev.comment if prev.comment is not None else want.comment,
                        ),
                        previous=prev,
                    ))
                else:
                    plan.steps.append(PlanStep(
                        "create",
                        DnsRecord(rtype, cname, cval, want.ttl, "", proxied=want.proxied, comment=want.comment),
                    ))
            continue

        # CNAME and any other non-protected record types
        if len(wants) > 1 and rtype == "CNAME":
            for want in wants:
                plan.conflicts.append((want, "multiple_cname_targets_not_allowed"))
            continue
        if rtype == "CNAME" and len(have) > 1:
            for r in have:
                plan.conflicts.append((r, "multiple_existing_cname_records"))
            continue
        for want in wants:
            cval = canonical_value(rtype, want.value)
            exact = [r for r in have if canonical_value(rtype, r.value) == cval]
            if exact:
                plan.untouched.append(want)
                continue
            unclaimed = [r for r in have if not is_protected(r) and r.record_id not in claimed_ids]
            if len(unclaimed) == 1:
                prev = unclaimed[0]
                if not allow_endpoint_replace and rtype == "CNAME":
                    plan.conflicts.append((prev, "existing_endpoint_requires_replacement_consent"))
                    continue
                if prev.record_id:
                    claimed_ids.add(prev.record_id)
                plan.steps.append(PlanStep(
                    "update",
                    DnsRecord(
                        rtype, cname, cval,
                        prev.ttl if prev.ttl is not None else want.ttl,
                        prev.record_id,
                        proxied=prev.proxied if prev.proxied is not None else want.proxied,
                        comment=prev.comment if prev.comment is not None else want.comment,
                    ),
                    previous=prev,
                ))
            elif len(unclaimed) > 1:
                plan.conflicts.append((want, "multiple_existing_records"))
            else:
                plan.steps.append(PlanStep(
                    "create",
                    DnsRecord(rtype, cname, cval, want.ttl, "", proxied=want.proxied, comment=want.comment),
                ))

    plan.plan_hash = _compute_plan_hash(plan.steps, plan.conflicts, plan.required)
    return plan


class ProviderAdapter:
    """Base class. Subclasses declare ``capabilities`` and implement exactly what they declare."""

    code = ""
    adapter_version = "1.0"
    support_level = SupportLevel.GENERIC_GUIDANCE
    capabilities: frozenset = frozenset()

    def require(self, capability: Capability) -> None:
        if capability not in self.capabilities:
            raise UnsupportedCapability(capability)

    def list_records(self, zone: str) -> list[DnsRecord]:
        raise UnsupportedCapability(Capability.READ_RECORDS)

    def create_record(self, zone: str, record: DnsRecord) -> DnsRecord:
        raise UnsupportedCapability(Capability.CREATE_RECORD)

    def update_record(self, zone: str, record: DnsRecord, previous: DnsRecord | None = None) -> DnsRecord:
        raise UnsupportedCapability(Capability.UPDATE_RECORD)

    def delete_record(self, zone: str, record: DnsRecord) -> None:
        raise UnsupportedCapability(Capability.DELETE_RECORD)

    def revoke_access(self) -> None:
        raise UnsupportedCapability(Capability.REVOKE_ACCESS)

    # -- shared, capability-checked orchestration ----------------------------------------------------------------------------
    def apply_plan(self, zone: str, plan: ChangePlan) -> ApplyResult:
        if plan.requires_extra_authorization:
            return ApplyResult("blocked", not_applied=[s for s in plan.steps], error_category="conflict")
        for step in plan.steps:
            self.require(Capability.CREATE_RECORD if step.action == "create" else Capability.UPDATE_RECORD)
        applied: list = []
        for index, step in enumerate(plan.steps):
            try:
                result = self.create_record(zone, step.record) if step.action == "create" else self.update_record(zone, step.record, previous=step.previous)
            except AdapterError as exc:
                return ApplyResult("partial" if applied else "failed", applied, list(plan.steps[index:]), exc.category, exc.retry_after)
            applied.append(PlanStep(step.action, result, step.previous))
        return ApplyResult("complete", applied)

    def verify_plan(self, zone: str, plan: ChangePlan) -> bool:
        """Read back the zone and verify ALL required records AND conflict invariants (including no-op plans)."""
        self.require(Capability.READ_RECORDS)
        live_records = self.list_records(zone)
        current = {
            (r.type.upper(), canonical_name(r.name), canonical_value(r.type, r.value))
            for r in live_records
        }
        required_checks = list(plan.required) if plan.required else [s.record for s in plan.steps if s.action != "delete"]
        if not all(
            (r.type.upper(), canonical_name(r.name), canonical_value(r.type, r.value)) in current
            for r in required_checks
        ):
            return False
        # Also verify no conflicting alternate-family or extra A/AAAA/CNAME records appeared at required owners
        req_by_owner: dict[str, dict[str, set[str]]] = {}
        for r in required_checks:
            rt = r.type.upper()
            cn = canonical_name(r.name)
            cv = canonical_value(rt, r.value)
            req_by_owner.setdefault(cn, {}).setdefault(rt, set()).add(cv)
        for cn, by_type in req_by_owner.items():
            owner_live = [r for r in live_records if canonical_name(r.name) == cn]
            if "CNAME" in by_type:
                if any(r.type.upper() != "CNAME" for r in owner_live):
                    return False
                live_cnames = [canonical_value("CNAME", r.value) for r in owner_live if r.type.upper() == "CNAME"]
                if len(live_cnames) != 1 or live_cnames[0] not in by_type["CNAME"]:
                    return False
            if "A" in by_type:
                live_a = {canonical_value("A", r.value) for r in owner_live if r.type.upper() == "A"}
                if live_a != by_type["A"]:
                    return False
                if "AAAA" not in by_type and any(r.type.upper() == "AAAA" for r in owner_live):
                    return False
            if "AAAA" in by_type:
                live_aaaa = {canonical_value("AAAA", r.value) for r in owner_live if r.type.upper() == "AAAA"}
                if live_aaaa != by_type["AAAA"]:
                    return False
                if "A" not in by_type and any(r.type.upper() == "A" for r in owner_live):
                    return False
        return True

    def rollback(self, zone: str, applied: list) -> ApplyResult:
        """Restore previous values, but never overwrite a record that changed after we wrote it."""
        self.require(Capability.READ_RECORDS)
        live = {r.record_id: r for r in self.list_records(zone) if r.record_id}
        done, left = [], []
        for step in reversed(applied):
            current = live.get(step.record.record_id)
            if current is None or not _records_equal(current, step.record):
                left.append(step)  # changed (or removed) independently since: reconcile by a human
                continue
            try:
                if step.action == "update" and step.previous is not None:
                    self.require(Capability.UPDATE_RECORD)
                    self.update_record(
                        zone,
                        DnsRecord(
                            step.previous.type,
                            step.previous.name,
                            step.previous.value,
                            step.previous.ttl,
                            step.record.record_id,
                            proxied=step.previous.proxied,
                            comment=step.previous.comment,
                        ),
                        previous=step.record,
                    )
                elif step.action == "create":
                    self.require(Capability.DELETE_RECORD)
                    self.delete_record(zone, current)
                done.append(step)
            except AdapterError as exc:
                left.append(step)
                return ApplyResult("partial", done, left, exc.category, exc.retry_after)
        return ApplyResult("complete" if not left else "blocked", done, left, "conflict" if left else "")


DnsProviderAdapter = ProviderAdapter


class SyntheticAdapter(ProviderAdapter):
    """IN-MEMORY test double. It is NOT a provider integration and must never be registered in ``REGISTRY``."""

    code = "synthetic"
    support_level = SupportLevel.UNAVAILABLE
    capabilities = frozenset({Capability.READ_RECORDS, Capability.CREATE_RECORD, Capability.UPDATE_RECORD, Capability.DELETE_RECORD, Capability.VERIFY})

    def __init__(self, records=(), *, fail_on_call: int | None = None, error: AdapterError | None = None):
        self.records = {
            r.record_id or f"r{i}": DnsRecord(r.type, r.name, r.value, r.ttl, r.record_id or f"r{i}", proxied=r.proxied, comment=r.comment)
            for i, r in enumerate(records)
        }
        self.calls = 0
        self.fail_on_call, self.error = fail_on_call, error or AdapterError("outage", "synthetic outage")
        self._next = 1000

    def _tick(self):
        self.calls += 1
        if self.fail_on_call is not None and self.calls == self.fail_on_call:
            raise self.error

    def list_records(self, zone):
        return list(self.records.values())

    def create_record(self, zone, record):
        self._tick()
        self._next += 1
        created = DnsRecord(
            record.type.upper(),
            canonical_name(record.name),
            canonical_value(record.type, record.value),
            record.ttl,
            f"r{self._next}",
            proxied=record.proxied,
            comment=record.comment,
        )
        self.records[created.record_id] = created
        return created

    def update_record(self, zone, record, previous=None):
        self._tick()
        if record.record_id not in self.records:
            raise AdapterError("not_found", "record vanished")
        live = self.records[record.record_id]
        if (live.type.upper(), canonical_name(live.name)) != (record.type.upper(), canonical_name(record.name)):
            raise AdapterError("conflict", "the record at this id is not the one expected")
        if previous is not None and not _records_equal(live, previous):
            raise AdapterError("conflict", "the record was changed independently")
        updated = DnsRecord(
            record.type.upper(),
            canonical_name(record.name),
            canonical_value(record.type, record.value),
            record.ttl,
            record.record_id,
            proxied=record.proxied if record.proxied is not None else live.proxied,
            comment=record.comment if record.comment is not None else live.comment,
        )
        self.records[record.record_id] = updated
        return updated

    def delete_record(self, zone, record):
        self._tick()
        self.records.pop(record.record_id, None)


#: Real adapters are registered here ONLY after review and a sandbox/authorized-account test. Empty on purpose.
REGISTRY: dict = {}


def adapter_for(provider_code: str):
    """The registered adapter for a provider, or ``None`` -> the caller falls back to guided/assisted connection."""
    return REGISTRY.get(provider_code)


def support_level_for(provider_code: str) -> SupportLevel:
    adapter = adapter_for(provider_code)
    return adapter.support_level if adapter else SupportLevel.GENERIC_GUIDANCE
