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


def _compute_plan_hash(steps: list[PlanStep], conflicts: list) -> str:
    payload = {
        "steps": [
            {
                "action": s.action,
                "type": s.record.type.upper(),
                "name": canonical_name(s.record.name),
                "value": canonical_value(s.record.type, s.record.value),
                "ttl": s.record.ttl,
                "record_id": s.record.record_id,
                "proxied": s.record.proxied,
                "previous_id": s.previous.record_id if s.previous else "",
            }
            for s in steps
        ],
        "conflicts": [
            {
                "type": r.type.upper(),
                "name": canonical_name(r.name),
                "value": canonical_value(r.type, r.value),
                "reason": reason,
            }
            for r, reason in conflicts
        ],
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def plan_changes(current: list[DnsRecord], required: list[DnsRecord]) -> ChangePlan:
    """Compute the minimal, deterministic, RRset-aware change plan from ``current`` to ``required``.

    Guarantees:
    1. Protected record intent (MX, NS, SOA, SPF, DKIM, DMARC, etc.) is rejected early as a conflict.
    2. TXT comparisons are case-sensitive; unrelated TXT records at the same owner name are preserved (coexist).
    3. CNAME exclusivity checks ALL records at the owner name, including protected records (e.g. MX).
    4. Mixed valid + unexpected A/AAAA RRsets are surfaced as conflicts instead of returning an empty plan.
    5. Multiple desired records for the same (type, name) never emit duplicate updates targeting the same record_id.
    """
    plan = ChangePlan(untouched=[r for r in current if is_protected(r)])
    grouped: dict[tuple[str, str], list[DnsRecord]] = {}
    seen_desired: set[tuple[str, str, str]] = set()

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
        grouped.setdefault((rtype, cname), []).append(want)

    claimed_ids: set[str] = set()
    touched_ids: set[str] = set()

    for (rtype, cname), wants in grouped.items():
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
                if want_prefix:
                    # Only replace a proven platform-owned prior challenge with the same prefix; never overwrite unrelated TXTs.
                    same_prefix_have = [
                        r for r in have
                        if not is_protected(r)
                        and _platform_txt_prefix(r.value) == want_prefix
                        and r.record_id
                        and r.record_id not in claimed_ids
                    ]
                    if len(same_prefix_have) == 1:
                        prev = same_prefix_have[0]
                        claimed_ids.add(prev.record_id)
                        touched_ids.add(prev.record_id)
                        plan.steps.append(PlanStep(
                            "update",
                            DnsRecord("TXT", cname, cval, want.ttl, prev.record_id, proxied=want.proxied, comment=want.comment),
                            previous=prev,
                        ))
                        continue
                    if len(same_prefix_have) > 1:
                        plan.conflicts.append((want, "multiple_platform_txt_records"))
                        continue
                # Unrelated TXT records (if any) coexist untouched: create a new TXT record.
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

            for idx, want in enumerate(missing_wants):
                cval = canonical_value(rtype, want.value)
                if idx < len(replaceable_have):
                    prev = replaceable_have[idx]
                    if prev.record_id:
                        claimed_ids.add(prev.record_id)
                        touched_ids.add(prev.record_id)
                    plan.steps.append(PlanStep(
                        "update",
                        DnsRecord(
                            rtype, cname, cval,
                            want.ttl if want.ttl is not None else prev.ttl,
                            prev.record_id,
                            proxied=want.proxied if want.proxied is not None else prev.proxied,
                            comment=want.comment if want.comment is not None else prev.comment,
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
        for want in wants:
            cval = canonical_value(rtype, want.value)
            exact = [r for r in have if canonical_value(rtype, r.value) == cval]
            if exact:
                continue
            unclaimed = [r for r in have if not is_protected(r) and r.record_id not in claimed_ids]
            if len(unclaimed) == 1:
                prev = unclaimed[0]
                if prev.record_id:
                    claimed_ids.add(prev.record_id)
                    touched_ids.add(prev.record_id)
                plan.steps.append(PlanStep(
                    "update",
                    DnsRecord(
                        rtype, cname, cval,
                        want.ttl if want.ttl is not None else prev.ttl,
                        prev.record_id,
                        proxied=want.proxied if want.proxied is not None else prev.proxied,
                        comment=want.comment if want.comment is not None else prev.comment,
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

    # plan.untouched holds desired records that were already satisfied in current
    plan.plan_hash = _compute_plan_hash(plan.steps, plan.conflicts)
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
        """Read back the zone and verify every planned record is present using typed canonical comparison."""
        self.require(Capability.READ_RECORDS)
        current = {
            (r.type.upper(), canonical_name(r.name), canonical_value(r.type, r.value))
            for r in self.list_records(zone)
        }
        return all(
            (s.record.type.upper(), canonical_name(s.record.name), canonical_value(s.record.type, s.record.value)) in current
            for s in plan.steps
            if s.action != "delete"
        )

    def rollback(self, zone: str, applied: list) -> ApplyResult:
        """Restore previous values, but never overwrite a record that changed after we wrote it."""
        self.require(Capability.READ_RECORDS)
        live = {r.record_id: r for r in self.list_records(zone) if r.record_id}
        done, left = [], []
        for step in reversed(applied):
            current = live.get(step.record.record_id)
            if (
                current is None
                or current.type.upper() != step.record.type.upper()
                or canonical_name(current.name) != canonical_name(step.record.name)
                or canonical_value(current.type, current.value) != canonical_value(step.record.type, step.record.value)
                or (step.record.proxied is not None and current.proxied is not None and bool(current.proxied) != bool(step.record.proxied))
            ):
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
        if previous is not None and canonical_value(live.type, live.value) != canonical_value(previous.type, previous.value):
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
