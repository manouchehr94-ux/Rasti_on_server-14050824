"""Provider adapter contract and DNS change planning (Phase 7). Standard library only.

This module is the CONTRACT plus a safe planning engine. It contains **no real provider integration**: no HTTP client, no
credentials, no browser automation. A real adapter (Cloudflare API token, Domain Connect, ...) is a subclass that must be
reviewed and tested against the provider's sandbox or an authorized account before it may be registered; until then the provider
stays at ``generic`` guidance and the assisted-manual path.

Guarantees enforced here and tested:
* capabilities are explicit; calling an unsupported one raises ``UnsupportedCapability`` and can never report success;
* ``plan_changes`` computes the MINIMUM change set from the real current records: it never proposes deleting unrelated records,
  and it refuses (``blocked``) to touch protected record types (MX, SPF, DKIM, DMARC, CAA, NS, SOA) or conflicting data without an
  explicit operator decision;
* ``apply_plan`` applies create/update steps one by one, stops at the first failure and reports exactly what was and was not
  changed (``partial``), never "done" for a half-applied plan;
* rollback restores a previous value only if the record still holds the value we wrote; if a later independent change is found
  it stops and asks for reconciliation instead of overwriting it;
* errors are normalised; credentials are never part of any result.
"""

from __future__ import annotations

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


PROTECTED_TYPES = frozenset({"MX", "NS", "SOA", "CAA", "DS", "DNSKEY", "SRV"})
PROTECTED_TXT_PREFIXES = ("v=spf1", "v=dkim1", "v=dmarc1", "google-site-verification", "ms=", "facebook-domain-verification")
PROTECTED_TXT_NAME_PARTS = ("_domainkey", "_dmarc")


class AdapterError(Exception):
    """Normalised provider error. ``category``: auth | rate_limited | not_found | conflict | outage | invalid | unknown."""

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
    name: str      # fully qualified, lower case, no trailing dot
    value: str
    ttl: int = 300
    record_id: str = ""


@dataclass(frozen=True)
class PlanStep:
    action: str            # create | update
    record: DnsRecord
    previous: DnsRecord | None = None


@dataclass
class ChangePlan:
    steps: list = field(default_factory=list)
    conflicts: list = field(default_factory=list)   # (record, reason): needs a human decision
    untouched: list = field(default_factory=list)   # everything we deliberately leave alone
    blocked: bool = False

    @property
    def empty(self) -> bool:
        return not self.steps and not self.conflicts

    @property
    def requires_extra_authorization(self) -> bool:
        return self.blocked or bool(self.conflicts)


def is_protected(record: DnsRecord) -> bool:
    if record.type.upper() in PROTECTED_TYPES:
        return True
    if record.type.upper() == "TXT":
        value = record.value.strip().strip('"').lower()
        if value.startswith(PROTECTED_TXT_PREFIXES) or any(part in record.name for part in PROTECTED_TXT_NAME_PARTS):
            return True
    return False


def plan_changes(current: list[DnsRecord], required: list[DnsRecord]) -> ChangePlan:
    """Minimum change set that makes every ``required`` record true, touching nothing else.

    For each required (type, name): already present -> nothing; same type+name with other values -> update the single such record
    (several => conflict, we do not guess which to change); a CNAME that would coexist with other data at the same name -> conflict;
    protected records are never changed.
    """
    plan = ChangePlan()
    by_key: dict = {}
    for record in current:
        by_key.setdefault((record.type.upper(), record.name.lower()), []).append(record)
    for want in required:
        key = (want.type.upper(), want.name.lower())
        have = by_key.get(key, [])
        names_here = [r for r in current if r.name.lower() == want.name.lower()]
        if any(r.value.lower().rstrip(".") == want.value.lower().rstrip(".") for r in have):
            plan.untouched.append(want)
            continue
        if want.type.upper() == "CNAME" and any(r.type.upper() != "CNAME" and not is_protected(r) for r in names_here):
            plan.conflicts.append((want, "a CNAME cannot coexist with other records at this name"))
            continue
        if want.type.upper() != "CNAME" and any(r.type.upper() == "CNAME" for r in names_here):
            plan.conflicts.append((want, "a CNAME already exists at this name"))
            continue
        if not have:
            plan.steps.append(PlanStep("create", want))
        elif len(have) == 1 and not is_protected(have[0]):
            plan.steps.append(PlanStep("update", DnsRecord(want.type, want.name, want.value, want.ttl, have[0].record_id), have[0]))
        else:
            plan.conflicts.append((want, "multiple or protected records of this type exist; choose which to change"))
    for record in current:
        if is_protected(record):
            plan.untouched.append(record)
    plan.blocked = bool(plan.conflicts)
    return plan


@dataclass
class ApplyResult:
    status: str                      # complete | partial | failed | blocked
    applied: list = field(default_factory=list)
    not_applied: list = field(default_factory=list)
    error_category: str = ""
    retry_after: int | None = None


class ProviderAdapter:
    """Base class. Subclasses declare ``capabilities`` and implement exactly what they declare."""

    code = ""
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
        """Change the record with ``record.record_id``. ``previous`` is what the caller last SAW there: a real adapter must refuse (``conflict``)
        when the live record no longer holds it, so an independent edit is never overwritten."""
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
        self.require(Capability.READ_RECORDS)
        current = {(r.type.upper(), r.name.lower(), r.value.lower().rstrip(".")) for r in self.list_records(zone)}
        return all((s.record.type.upper(), s.record.name.lower(), s.record.value.lower().rstrip(".")) in current for s in plan.steps)

    def rollback(self, zone: str, applied: list) -> ApplyResult:
        """Restore previous values, but never overwrite a record that changed after we wrote it."""
        self.require(Capability.READ_RECORDS)
        live = {r.record_id: r for r in self.list_records(zone) if r.record_id}
        done, left = [], []
        for step in reversed(applied):
            current = live.get(step.record.record_id)
            if current is None or current.value.lower().rstrip(".") != step.record.value.lower().rstrip("."):
                left.append(step)  # changed (or removed) independently since: reconcile by a human
                continue
            try:
                if step.action == "update" and step.previous is not None:
                    self.require(Capability.UPDATE_RECORD)
                    self.update_record(
                        zone, DnsRecord(step.previous.type, step.previous.name, step.previous.value, step.previous.ttl, step.record.record_id),
                        previous=step.record,
                    )
                elif step.action == "create":
                    self.require(Capability.DELETE_RECORD)
                    self.delete_record(zone, step.record)
                done.append(step)
            except AdapterError as exc:
                left.append(step)
                return ApplyResult("partial", done, left, exc.category, exc.retry_after)
        return ApplyResult("complete" if not left else "blocked", done, left, "conflict" if left else "")


class SyntheticAdapter(ProviderAdapter):
    """IN-MEMORY test double. It is NOT a provider integration and must never be registered in ``REGISTRY``."""

    code = "synthetic"
    support_level = SupportLevel.UNAVAILABLE
    capabilities = frozenset({Capability.READ_RECORDS, Capability.CREATE_RECORD, Capability.UPDATE_RECORD, Capability.DELETE_RECORD, Capability.VERIFY})

    def __init__(self, records=(), *, fail_on_call: int | None = None, error: AdapterError | None = None):
        self.records = {r.record_id or f"r{i}": DnsRecord(r.type, r.name, r.value, r.ttl, r.record_id or f"r{i}") for i, r in enumerate(records)}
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
        created = DnsRecord(record.type, record.name, record.value, record.ttl, f"r{self._next}")
        self.records[created.record_id] = created
        return created

    def update_record(self, zone, record, previous=None):
        self._tick()
        if record.record_id not in self.records:
            raise AdapterError("not_found", "record vanished")
        live = self.records[record.record_id]
        if (live.type.upper(), live.name.lower()) != (record.type.upper(), record.name.lower()):
            raise AdapterError("conflict", "the record at this id is not the one expected")
        if previous is not None and live.value.lower().rstrip(".") != previous.value.lower().rstrip("."):
            raise AdapterError("conflict", "the record was changed independently")
        self.records[record.record_id] = record
        return record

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
