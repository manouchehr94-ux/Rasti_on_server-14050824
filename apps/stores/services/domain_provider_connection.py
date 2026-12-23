"""Guarded connection of a DNS-provider adapter to the domain onboarding and assisted-connection architecture.

STATUS: wired, tested against a local fake of the provider API, and UNAVAILABLE to customers by default. A provider is offered for automation
only when BOTH hold: an adapter is registered for it (``dns_provider_adapters.REGISTRY``) and a complete, non-expired verification record
matching the exact ``adapter_version`` exists (``VERIFICATION_RECORDS``). ``register_adapter`` is the only way to make that true and it
refuses an incomplete or mismatched record. No provider has been verified against a real live test zone, so nothing here is reachable by a
customer today; ``automation_status`` and ``capability_summary`` say so honestly in one place.

The workflow (``plan`` / ``connect``), for a request the customer opened and a specialist was assigned to:
1. the adapter must be registered AND verified for its current ``adapter_version`` (fail closed), and the zone the provider finds for the
   hostname must be the zone the customer explicitly approved (if initially unknown, customer re-consent is required);
2. the minimum change plan is computed from the provider's REAL current records (nothing unrelated is touched, protected records are never
   changed, a conflict stops the plan and asks for a human decision);
3. every write runs inside ``domain_assist_service.guarded_write``: strictly re-authorized against the database row at execution time,
   journaled durably (credential-free) without holding DB locks across external HTTP I/O;
4. a partial failure is reported exactly (what was applied, what was not), nothing is silently retried, and a rollback removes only records this
   request created and only while the request is still active and live content still matches;
5. the credential the specialist used is discarded from memory at the end; the customer's external access stays «revocation required» when
   the request closes, until the customer confirms they removed it.
No credential is stored by this module or logged by it."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date

from apps.stores.models import StoreDomain
from apps.stores.services import domain_assist_service as assist
from apps.stores.services import domain_guide_service as guide
from apps.stores.services.dns_provider_adapters import (
    REGISTRY, AdapterError, ChangePlan, DnsRecord, SupportLevel, plan_changes,
)

#: provider code -> the recorded, reviewed run against an authorized real test zone. EMPTY: no provider has been verified.
VERIFICATION_RECORDS: dict = {}
REQUIRED_VERIFICATION_KEYS = ("provider", "verified_on", "zone", "reviewer", "evidence_reference")


class ProviderUnavailable(assist.AssistError):
    """Automation is not available for this provider (not registered, not verified, wrong zone, ...). The message is safe to show."""


def _redact_zone(zone: str) -> str:
    z = (zone or "").strip().lower().rstrip(".")
    if not z or "." not in z:
        return "***" if z else ""
    parts = z.split(".")
    return f"***{parts[0][-2:]}.{'.'.join(parts[1:])}" if len(parts[0]) > 2 else f"***.{'.'.join(parts[1:])}"


def _verification_issue(code: str, adapter_class, record: dict | None, *, today: date | None = None) -> str:
    if not record:
        return "registered_but_not_verified"
    if record.get("all_passed") is False:
        return "verification_failed"
    expected_ver = str(getattr(adapter_class, "adapter_version", "1.0") or "1.0")
    rec_ver = str(record.get("adapter_version") or "").strip()
    if rec_ver and rec_ver != expected_ver:
        return "verification_stale_adapter_version"
    valid_until = str(record.get("valid_until") or "").strip()
    if valid_until:
        try:
            if date.fromisoformat(valid_until) < (today or date.today()):
                return "verification_expired"
        except ValueError:
            return "verification_invalid"
    return ""


def automation_status(provider_code: str, *, today: date | None = None) -> dict:
    """One honest statement of what is offered for ``provider_code``. Used by the wizard (customers) and the Domain Center (operators)."""
    registered = provider_code in REGISTRY
    record = VERIFICATION_RECORDS.get(provider_code)
    if registered:
        adapter_class = REGISTRY[provider_code]
        issue = _verification_issue(provider_code, adapter_class, record, today=today)
        if not issue and record:
            return {
                "available": True,
                "reason": "verified",
                "verified_on": record["verified_on"],
                "support_level": adapter_class.support_level.value,
            }
        return {
            "available": False,
            "reason": issue or "registered_but_not_verified",
            "verified_on": record["verified_on"] if record else "",
            "support_level": SupportLevel.GENERIC_GUIDANCE.value,
        }
    return {"available": False, "reason": "not_registered", "verified_on": "", "support_level": SupportLevel.GENERIC_GUIDANCE.value}


def capability_summary(provider_code: str, *, today: date | None = None) -> dict:
    """Detailed capability contract (safe for operator/wizard API responses; redacts test zone and never includes credentials)."""
    status = automation_status(provider_code, today=today)
    adapter_class = REGISTRY.get(provider_code)
    record = VERIFICATION_RECORDS.get(provider_code) or {}
    return {
        "provider": provider_code,
        **status,
        "adapter_version": str(getattr(adapter_class, "adapter_version", "")) if adapter_class else "",
        "verified_adapter_version": str(record.get("adapter_version", "")),
        "redacted_zone": _redact_zone(str(record.get("zone", ""))) if record else "",
        "evidence_reference": str(record.get("evidence_reference", "")),
        "valid_until": str(record.get("valid_until", "")),
        "checks_passed": list(record.get("checks_passed", [])) if isinstance(record.get("checks_passed"), (list, tuple)) else [],
    }


def automation_available(provider_code: str, *, today: date | None = None) -> bool:
    return bool(automation_status(provider_code, today=today)["available"])


def register_adapter(code: str, adapter_class, verification: dict) -> None:
    """Make ``adapter_class`` available for ``code``. Refuses unless ``verification`` records a complete, dated run against a real test zone."""
    missing = [k for k in REQUIRED_VERIFICATION_KEYS if not str(verification.get(k, "")).strip()]
    if missing:
        raise ValueError(f"cannot register an unverified adapter; the verification record lacks: {', '.join(missing)}")
    if verification["provider"] != code or getattr(adapter_class, "code", None) != code:
        raise ValueError("the verification record and the adapter must be for the same provider")
    try:
        date.fromisoformat(str(verification["verified_on"]))
    except ValueError as exc:
        raise ValueError("verified_on must be an ISO date (YYYY-MM-DD)") from exc
    if "valid_until" in verification and str(verification["valid_until"]).strip():
        try:
            date.fromisoformat(str(verification["valid_until"]))
        except ValueError as exc:
            raise ValueError("valid_until must be an ISO date (YYYY-MM-DD)") from exc
    if verification.get("all_passed") is False:
        raise ValueError("cannot register an adapter whose verification run did not pass all checks")
    expected_version = str(getattr(adapter_class, "adapter_version", "1.0") or "1.0")
    given_version = str(verification.get("adapter_version") or "").strip()
    if given_version and given_version != expected_version:
        raise ValueError(f"verification adapter_version ({given_version}) does not match adapter ({expected_version})")
    checks = verification.get("checks_passed")
    if checks is not None:
        if not isinstance(checks, (list, tuple)) or not checks or not all(isinstance(c, str) and c.strip() for c in checks):
            raise ValueError("checks_passed must be a non-empty list of check names")
    saved = dict(verification)
    saved["adapter_version"] = given_version or expected_version
    REGISTRY[code] = adapter_class
    VERIFICATION_RECORDS[code] = saved


def unregister_adapter(code: str) -> None:
    REGISTRY.pop(code, None)
    VERIFICATION_RECORDS.pop(code, None)


# --- required records ------------------------------------------------------------------------------------------------------
def required_records(domain: StoreDomain) -> list[DnsRecord]:
    """The records the platform needs the customer's DNS to hold, from the same helpers the wizard uses. Ownership TXT until verified, then
    the routing record (CNAME for a sub-domain when a CNAME target exists, otherwise A/AAAA records)."""
    out = []
    token = guide.txt_record(domain)
    if domain.verification_status != StoreDomain.VerificationStatus.VERIFIED and token:
        out.append(DnsRecord("TXT", token["host_full"].lower(), token["value"]))
    if domain.routing_status != StoreDomain.RoutingStatus.CONNECTED:
        rows = guide.routing_records(domain.hostname)["rows"]
        for row in [r for r in rows if r.get("recommended")] or rows[:1]:
            out.append(DnsRecord(row["type"], domain.hostname.lower(), row["value"]))
    return out


# --- the authorization guard -----------------------------------------------------------------------------------------------
def guard_for(req, actor, zone: str, *, plan_hash: str = ""):
    """The ``write_guard`` of an adapter: every write is authorized by ``assist.guarded_write`` and a refusal becomes an ``AdapterError``."""
    @contextmanager
    def guard(operation, record, previous=None):
        try:
            with assist.guarded_write(req, actor, operation, record, previous, zone=zone, plan_hash=plan_hash) as written:
                yield written
        except assist.ScopeViolation as exc:
            raise AdapterError("authorization", str(exc)) from None
    return guard


@dataclass
class Outcome:
    status: str                                    # planned | complete | partial | failed | blocked | unverified
    steps: list = field(default_factory=list)      # [(action, type, name)] planned
    conflicts: list = field(default_factory=list)  # [(type, name, why)]: a human must decide
    untouched: int = 0
    applied: list = field(default_factory=list)    # [(action, type, name, record_id)]
    not_applied: list = field(default_factory=list)
    raw_applied: list = field(default_factory=list)  # the adapter's PlanStep objects (for a rollback); never persisted
    rollback_status: str = ""                        # '' (not attempted) | complete | blocked | partial: what the rollback of a partial run achieved
    verified: bool | None = None
    error_category: str = ""
    zone: str = ""
    plan_hash: str = ""


def _summary(plan_: ChangePlan, zone: str, status: str) -> Outcome:
    return Outcome(
        status=status,
        steps=[(s.action, s.record.type, s.record.name) for s in plan_.steps],
        conflicts=[(r.type, r.name, why) for r, why in plan_.conflicts],
        untouched=len(plan_.untouched),
        zone=zone,
        plan_hash=plan_.plan_hash,
    )


def discover_zone(req, adapter) -> str:
    """Read-only zone discovery for an assist request whose approved_zone is not yet confirmed. Never writes; discards credentials."""
    try:
        if not automation_available(adapter.code):
            raise ProviderUnavailable("اتصال خودکار برای این سرویس هنوز در دسترس نیست؛ اتصال راهنمایی‌شده یا با کمک کارشناس انجام می‌شود.")
        domain = StoreDomain.objects.select_related("store").get(pk=req.domain_id)
        zone = (adapter.find_zone(domain.hostname) or "").strip().lower().rstrip(".")
        host = domain.hostname.lower()
        if not zone or not (host == zone or host.endswith("." + zone)):
            raise ProviderUnavailable("زون DNS یافت‌شده با نام این دامنه سازگار نیست.")
        return zone
    finally:
        _discard(adapter)


def _prepare(req, adapter) -> tuple[StoreDomain, str, ChangePlan]:
    if not automation_available(adapter.code):
        raise ProviderUnavailable("اتصال خودکار برای این سرویس هنوز در دسترس نیست؛ اتصال راهنمایی‌شده یا با کمک کارشناس انجام می‌شود.")
    domain = StoreDomain.objects.select_related("store").get(pk=req.domain_id)
    zone = adapter.find_zone(domain.hostname)
    if not req.approved_zone:
        raise ProviderUnavailable("زون DNS این دامنه هنوز توسط مشتری تأیید نشده است؛ ابتدا مشتری باید زون را تأیید کند.")
    if zone != req.approved_zone:
        raise ProviderUnavailable("زون DNS این توکن با زونی که مشتری تأیید کرده یکی نیست؛ تغییری ثبت نمی‌شود.")
    return domain, zone, plan_changes(adapter.list_records(zone), required_records(domain))


def plan(req, adapter) -> Outcome:
    """Read-only: what would change. Sends no write. The credential is discarded afterwards."""
    try:
        _, zone, change_plan = _prepare(req, adapter)
        return _summary(change_plan, zone, "blocked" if change_plan.blocked else "planned")
    finally:
        _discard(adapter)


def connect(req, actor, adapter, *, rollback_on_partial: bool = False) -> Outcome:
    """Apply the minimum plan on the customer's behalf. The adapter's credential is discarded when this returns, whatever happens.

    ``rollback_on_partial``: when a later step fails after earlier ones were written, remove the records THIS run created (never one that
    changed independently since: that is left and reported) before the credential is discarded."""
    try:
        _, zone, change_plan = _prepare(req, adapter)
        out = _summary(change_plan, zone, "planned")
        if change_plan.blocked:
            out.status = "blocked"
            return out
        if not change_plan.steps:
            out.status, out.verified = "complete", True
            return out
        adapter.write_guard = guard_for(req, actor, zone, plan_hash=change_plan.plan_hash)
        assist.mark_external_access_in_use(req, actor)           # a credential was used: closing must not claim it was revoked
        result = adapter.apply_plan(zone, change_plan)
        out.raw_applied = list(result.applied)
        out.applied = [(s.action, s.record.type, s.record.name, s.record.record_id) for s in result.applied]
        out.not_applied = [(s.action, s.record.type, s.record.name) for s in result.not_applied]
        out.error_category, out.status = result.error_category, result.status
        if rollback_on_partial and result.status == "partial" and result.applied:
            out.rollback_status = adapter.rollback(zone, result.applied).status
        if result.status == "complete":
            out.verified = adapter.verify_plan(zone, change_plan)
            out.status = "complete" if out.verified else "unverified"
        return out
    finally:
        _discard(adapter)


def rollback(req, actor, adapter, applied_steps: list) -> Outcome:
    """Remove only the records this request created (``applied_steps`` from ``Outcome.raw_applied``), only while the request is active."""
    zone = req.approved_zone
    adapter.write_guard = guard_for(req, actor, zone)
    try:
        result = adapter.rollback(zone, applied_steps)
        return Outcome(
            status=result.status, applied=[(s.action, s.record.type, s.record.name) for s in result.applied],
            not_applied=[(s.action, s.record.type, s.record.name) for s in result.not_applied], error_category=result.error_category, zone=zone,
        )
    finally:
        _discard(adapter)


def _discard(adapter) -> None:
    try:
        adapter.revoke_access()           # forget the credential in memory; revoking the token itself is the customer's action
    except AdapterError:
        pass
