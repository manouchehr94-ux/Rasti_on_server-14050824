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
REQUIRED_VERIFICATION_KEYS = ("provider", "verified_on", "valid_until", "adapter_version", "zone", "reviewer", "evidence_reference")
REQUIRED_VERIFICATION_CHECKS = frozenset({
    "identify", "read_records", "create_record", "update_record", "delete_record", "verify", "revoke_access",
})


class ProviderUnavailable(assist.AssistError):
    """Automation is not available for this provider (not registered, not verified, wrong zone, ...). The message is safe to show."""


def _redact_zone(zone: str) -> str:
    z = (zone or "").strip().lower().rstrip(".")
    if not z or "." not in z:
        return "***" if z else ""
    parts = z.split(".")
    return f"***{parts[0][-2:]}.{'.'.join(parts[1:])}" if len(parts[0]) > 2 else f"***.{'.'.join(parts[1:])}"


def _verification_issue(code: str, adapter_class, record: dict | None, *, today: date | None = None) -> str:
    if not record or not isinstance(record, dict):
        return "registered_but_not_verified"
    if getattr(adapter_class, "support_level", None) == SupportLevel.UNAVAILABLE or getattr(adapter_class, "code", None) == "synthetic":
        return "synthetic_adapter_not_allowed"
    for key in REQUIRED_VERIFICATION_KEYS:
        if not isinstance(record.get(key), str) or not record[key].strip():
            return "verification_incomplete"
    if record.get("provider") != code or getattr(adapter_class, "code", None) != code:
        return "verification_provider_mismatch"
    if record.get("dry_run", False) is not False or record.get("status") == "dry_run":
        return "verification_dry_run_only"
    if (record.get("all_passed") is not True or record.get("revoke_access_ok") is not True
            or record.get("status", "passed") != "passed" or record.get("leftovers", []) != []):
        return "verification_failed"
    if "checks" in record and (not isinstance(record["checks"], list) or not record["checks"]
                               or any(not isinstance(c, dict) or c.get("passed") is not True for c in record["checks"])):
        return "verification_failed"
    checks = record.get("checks_passed")
    if not isinstance(checks, (list, tuple, set, frozenset)) or not REQUIRED_VERIFICATION_CHECKS.issubset({str(c).strip() for c in checks}):
        return "verification_checks_incomplete"
    expected_ver = str(getattr(adapter_class, "adapter_version", "") or "").strip()
    rec_ver = str(record.get("adapter_version") or "").strip()
    if not expected_ver or rec_ver != expected_ver:
        return "verification_stale_adapter_version"
    ref_today = today or date.today()
    try:
        verified_on = date.fromisoformat(str(record["verified_on"]).strip())
        valid_until = date.fromisoformat(str(record["valid_until"]).strip())
    except ValueError:
        return "verification_invalid"
    if verified_on > ref_today:
        return "verification_future_date"
    if valid_until < verified_on:
        return "verification_invalid"
    if valid_until < ref_today:
        return "verification_expired"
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
            "verified_on": record.get("verified_on", "") if isinstance(record, dict) else "",
            "support_level": SupportLevel.GENERIC_GUIDANCE.value,
        }
    return {"available": False, "reason": "not_registered", "verified_on": "", "support_level": SupportLevel.GENERIC_GUIDANCE.value}


def capability_summary(provider_code: str, *, today: date | None = None) -> dict:
    """Detailed capability contract (safe for operator/wizard API responses; redacts test zone and never includes credentials)."""
    status = automation_status(provider_code, today=today)
    adapter_class = REGISTRY.get(provider_code)
    record = VERIFICATION_RECORDS.get(provider_code) or {}
    if not isinstance(record, dict):
        record = {}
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


def register_adapter(code: str, adapter_class, verification: dict, *, today: date | None = None) -> None:
    """Make ``adapter_class`` available for ``code``. Refuses unless ``verification`` records a complete, positive, non-expired
    reviewed run against an authorized real test zone matching the exact ``adapter_version`` and all required checks."""
    if not isinstance(verification, dict):
        raise ValueError("verification record must be a dict")
    if getattr(adapter_class, "support_level", None) == SupportLevel.UNAVAILABLE or getattr(adapter_class, "code", None) == "synthetic":
        raise ValueError("cannot register a synthetic or unavailable adapter")
    missing = [k for k in REQUIRED_VERIFICATION_KEYS if not str(verification.get(k, "")).strip()]
    if missing:
        raise ValueError(f"cannot register an unverified adapter; the verification record lacks: {', '.join(missing)}")
    if verification["provider"] != code or getattr(adapter_class, "code", None) != code:
        raise ValueError("the verification record and the adapter must be for the same provider")
    if verification.get("dry_run") is True or verification.get("status") == "dry_run":
        raise ValueError("cannot register an adapter using dry-run evidence")
    if verification.get("all_passed") is not True:
        raise ValueError("cannot register an adapter unless verification all_passed is strictly True")
    checks = verification.get("checks_passed")
    if not isinstance(checks, (list, tuple, set, frozenset)):
        raise ValueError("checks_passed must be a collection of verified check names")
    check_set = {str(c).strip() for c in checks if isinstance(c, str) and c.strip()}
    missing_checks = sorted(REQUIRED_VERIFICATION_CHECKS - check_set)
    if missing_checks:
        raise ValueError(f"verification record is missing required checks: {', '.join(missing_checks)}")
    expected_version = str(getattr(adapter_class, "adapter_version", "") or "").strip()
    given_version = str(verification.get("adapter_version") or "").strip()
    if not expected_version or given_version != expected_version:
        raise ValueError(f"verification adapter_version ({given_version}) does not match adapter ({expected_version})")
    ref_today = today or date.today()
    try:
        verified_on = date.fromisoformat(str(verification["verified_on"]).strip())
        valid_until = date.fromisoformat(str(verification["valid_until"]).strip())
    except ValueError as exc:
        raise ValueError("verified_on and valid_until must be ISO dates (YYYY-MM-DD)") from exc
    if verified_on > ref_today:
        raise ValueError("verified_on cannot be in the future")
    if valid_until < verified_on:
        raise ValueError("valid_until cannot precede verified_on")
    if valid_until < ref_today:
        raise ValueError("cannot register an adapter with an expired verification record")
    issue = _verification_issue(code, adapter_class, verification, today=ref_today)
    if issue:
        raise ValueError(issue)
    from copy import deepcopy
    saved = deepcopy(verification)
    saved["adapter_version"] = given_version
    saved["checks_passed"] = sorted(check_set)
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
    if not domain.ownership_proved and token:
        out.append(DnsRecord("TXT", token["host_full"].lower(), token["value"]))
    if domain.routing_status != StoreDomain.RoutingStatus.CONNECTED:
        rows = guide.routing_records(domain.hostname)["rows"]
        for row in [r for r in rows if r.get("recommended")] or rows[:1]:
            out.append(DnsRecord(row["type"], domain.hostname.lower(), row["value"]))
    return out


# --- the authorization guard -----------------------------------------------------------------------------------------------
def guard_for(req, actor, zone: str, *, plan_hash: str = "", rollback_mode: bool = False, replacement_provider=None, journal_provider=None):
    """The ``write_guard`` of an adapter: every write is authorized by ``assist.guarded_write`` and a refusal becomes an ``AdapterError``.
    When ``rollback_mode=True``, update rollbacks are authorized ONLY against the exact committed journal entry matching ``previous``."""
    @contextmanager
    def guard(operation, record, previous=None):
        rollback_of_key = ""
        if rollback_mode and operation == "update" and previous is not None:
            fresh_req = assist.Req.objects.filter(pk=req.pk).first()
            prev_fp = assist._record_fingerprint(previous)
            if fresh_req and prev_fp:
                for entry in reversed((fresh_req.completion_evidence or {}).get("journal", [])):
                    after = entry.get("expected_after") or {}
                    if (
                        entry.get("status") == "committed"
                        and entry.get("operation") == "update"
                        and after.get("value_sha256") == prev_fp.get("value_sha256")
                        and str(after.get("record_id") or "") == str(prev_fp.get("record_id") or "")
                    ):
                        rollback_of_key = str(entry.get("idempotency_key") or "")
                        break
        try:
            with assist.guarded_write(
                req, actor, operation, record, previous,
                zone=zone, plan_hash=plan_hash, rollback_of_key=rollback_of_key, replacement_provider=replacement_provider,
                journal_provider=journal_provider,
            ) as written:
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


def _bound_domain(req):
    domain = StoreDomain.objects.select_related("store").filter(
        pk=req.domain_id, hostname=req.hostname, store_id=req.store_id, retired_at=None,
    ).first()
    if not domain or (req.period_id and req.period.current_domain_id != domain.pk):
        raise ProviderUnavailable("دورهٔ مجوز بسته شده است.")
    return domain


def discover_zone(req, adapter) -> str:
    """Read-only zone discovery for an assist request whose approved_zone is not yet confirmed. Never writes; discards credentials."""
    try:
        if not automation_available(adapter.code) or type(adapter) is not REGISTRY.get(adapter.code):
            raise ProviderUnavailable("اتصال خودکار برای این سرویس هنوز در دسترس نیست؛ اتصال راهنمایی‌شده یا با کمک کارشناس انجام می‌شود.")
        domain = _bound_domain(req)
        zone = (adapter.find_zone(domain.hostname) or "").strip().lower().rstrip(".")
        host = domain.hostname.lower()
        if not zone or not (host == zone or host.endswith("." + zone)):
            raise ProviderUnavailable("زون DNS یافت‌شده با نام این دامنه سازگار نیست.")
        return zone
    finally:
        _discard(adapter)


def _prepare(req, adapter, *, allow_endpoint_replace: bool = False) -> tuple[StoreDomain, str, ChangePlan]:
    if not automation_available(adapter.code):
        raise ProviderUnavailable("اتصال خودکار برای این سرویس هنوز در دسترس نیست؛ اتصال راهنمایی‌شده یا با کمک کارشناس انجام می‌شود.")
    expected_cls = REGISTRY.get(adapter.code)
    if expected_cls is None or type(adapter) is not expected_cls:
        raise ProviderUnavailable("کلاس آداپتور با نسخهٔ تأییدشدهٔ ثبت‌شده مطابقت ندارد.")
    domain = _bound_domain(req)
    zone = adapter.find_zone(domain.hostname)
    if not req.approved_zone:
        raise ProviderUnavailable("زون DNS این دامنه هنوز توسط مشتری تأیید نشده است؛ ابتدا مشتری باید زون را تأیید کند.")
    if zone != req.approved_zone:
        raise ProviderUnavailable("زون DNS این توکن با زونی که مشتری تأیید کرده یکی نیست؛ تغییری ثبت نمی‌شود.")
    # Full preimage ownership records are not reconstructed from IDs alone; existing TXT records remain safely untouched (coexisting create).
    return domain, zone, plan_changes(
        adapter.list_records(zone),
        required_records(domain),
        allow_endpoint_replace=allow_endpoint_replace,
    )


def plan(req, adapter, *, allow_endpoint_replace: bool = False) -> Outcome:
    """Read-only: what would change. Sends no write. The credential is discarded afterwards."""
    try:
        _, zone, change_plan = _prepare(req, adapter, allow_endpoint_replace=allow_endpoint_replace)
        return _summary(change_plan, zone, "blocked" if change_plan.blocked else "planned")
    finally:
        _discard(adapter)


def connect(req, actor, adapter, *, rollback_on_partial: bool = False, allow_endpoint_replace: bool = False, expected_plan_hash: str = "") -> Outcome:
    """Apply the minimum plan on the customer's behalf. The adapter's credential is discarded when this returns, whatever happens.

    ``rollback_on_partial``: when a later step fails after earlier ones were written, remove the records THIS run created (never one that
    changed independently since: that is left and reported) before the credential is discarded."""
    try:
        _, zone, change_plan = _prepare(req, adapter, allow_endpoint_replace=allow_endpoint_replace)
        if allow_endpoint_replace and not expected_plan_hash:
            out = _summary(change_plan, zone, "blocked")
            out.error_category = "replacement_requires_plan_hash"
            return out
        if expected_plan_hash and change_plan.plan_hash != expected_plan_hash:
            out = _summary(change_plan, zone, "blocked")
            out.error_category = "plan_changed"
            return out
        out = _summary(change_plan, zone, "planned")
        if change_plan.blocked:
            out.status = "blocked"
            return out
        if not change_plan.steps:
            out.verified = adapter.verify_plan(zone, change_plan)
            out.status = "complete" if out.verified else "unverified"
            return out
        provider = adapter.code if allow_endpoint_replace else None
        if provider:
            fresh = assist.Req.objects.get(pk=req.pk)
            infra = assist.DomainInfrastructure.objects.filter(domain_id=fresh.domain_id).first()
            if not assist.approved_replacement(fresh, provider, change_plan.plan_hash, infra.edge_generation if infra else 0):
                out.status, out.error_category = "blocked", "owner_approval_required"
                return out
        adapter.write_guard = guard_for(req, actor, zone, journal_provider=adapter.code, plan_hash=change_plan.plan_hash, replacement_provider=provider)
        assist.mark_external_access_in_use(req, actor)           # a credential was used: closing must not claim it was revoked
        result = adapter.apply_plan(zone, change_plan)
        out.raw_applied = list(result.applied)
        out.applied = [(s.action, s.record.type, s.record.name, s.record.record_id) for s in result.applied]
        out.not_applied = [(s.action, s.record.type, s.record.name) for s in result.not_applied]
        out.error_category, out.status = result.error_category, result.status
        if rollback_on_partial and result.status == "partial" and result.applied:
            adapter.write_guard = guard_for(req, actor, zone, journal_provider=adapter.code, plan_hash=change_plan.plan_hash, rollback_mode=True)
            out.rollback_status = adapter.rollback(zone, result.applied).status
        if result.status == "complete":
            out.verified = adapter.verify_plan(zone, change_plan)
            out.status = "complete" if out.verified else "unverified"
        return out
    finally:
        _discard(adapter)


def rollback(req, actor, adapter, applied_steps: list) -> Outcome:
    """Remove only the records this request created (``applied_steps`` from ``Outcome.raw_applied``), only while the request is active."""
    if not automation_available(adapter.code):
        _discard(adapter)
        raise ProviderUnavailable("اتصال خودکار برای این سرویس هنوز در دسترس نیست؛ بازگردانی خودکار انجام نمی‌شود.")
    expected_cls = REGISTRY.get(adapter.code)
    if expected_cls is None or type(adapter) is not expected_cls:
        _discard(adapter)
        raise ProviderUnavailable("کلاس آداپتور با نسخهٔ تأییدشدهٔ ثبت‌شده مطابقت ندارد.")
    zone = req.approved_zone
    adapter.write_guard = guard_for(req, actor, zone, journal_provider=adapter.code, rollback_mode=True)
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


# Server-side, request-bound credential resolvers only. No token or adapter comes from a form.
REQUEST_ADAPTERS: dict = {}
#: Non-secret runtime configuration diagnostics (provider code -> status/reason). Never contains tokens.
RUNTIME_DIAGNOSTICS: dict = {}


MAX_CREDENTIAL_TTL_SECONDS = 72 * 3600
ALLOWED_READ_ONLY_PERMISSIONS = frozenset({"zone:dns:read"})
ALLOWED_SCOPED_WRITE_PERMISSIONS = frozenset({"zone:dns:read", "zone:dns:edit"})


class ScopedCredentialStore:
    """Production-capable, hardened file-backed request-bound credential store (e.g. ``/run/rastisi/dns-credentials``).

    Security controls enforced on every resolution:
      - Trusted private POSIX ownership (current UID or root) and strict permissions (mode & 0o077 == 0)
        on both ``root_dir`` and ``<request_id>.json``; symlinks are refused.
      - Strict binding to ``request_id``, ``store_id``, ``domain_id``, ``provider``, ``approved_zone``.
      - Bounded TTL (``issued_at <= now < expires_at``, TTL <= 72h) and immediate atomic ``revoke()`` scrubbing token bytes.
      - Controlled issuance & provider-verified scope boundary: self-declared ``account_wide=False`` is NEVER treated
        as sufficient proof of token permissions; requires explicit ``issued_by``, ``scope_verified_via == "provider_api_verify"``,
        ``scope_verified_at``, ``scope_verified_by``, and least-privilege ``token_permissions`` (plus optional live ``scope_verifier``).
      - Credentials are never read from DB models or HTTP forms, and never logged or included in exceptions or audit payloads."""

    def __init__(self, root_dir, *, allowed_issuers=None, scope_verifier=None):
        from pathlib import Path as _Path
        self.root_dir = _Path(root_dir)
        self.allowed_issuers = frozenset(str(x).strip() for x in (allowed_issuers or ()) if str(x).strip()) or None
        self.scope_verifier = scope_verifier

    def __repr__(self) -> str:
        return f"<ScopedCredentialStore root={self.root_dir.name!r}>"

    def _check_private_posix(self, path, *, is_dir: bool) -> None:
        import os as _os
        import stat as _stat
        if _os.name != "posix":
            return
        try:
            st = _os.lstat(path)
        except OSError:
            raise ProviderUnavailable("مسیر دسترسی موقت در دسترس نیست.") from None
        if _stat.S_ISLNK(st.st_mode):
            raise ProviderUnavailable("پیوند نمادین برای مسیر دسترسی موقت مجاز نیست.")
        if is_dir and not _stat.S_ISDIR(st.st_mode):
            raise ProviderUnavailable("پوشهٔ دسترسی موقت معتبر نیست.")
        if not is_dir and not _stat.S_ISREG(st.st_mode):
            raise ProviderUnavailable("فایل دسترسی موقت معتبر نیست.")
        euid = _os.geteuid()
        if st.st_uid not in (euid, 0):
            raise ProviderUnavailable("مالکیت مسیر دسترسی موقت معتبر نیست.")
        if _stat.S_IMODE(st.st_mode) & 0o077:
            raise ProviderUnavailable("مجوز فایل یا پوشهٔ دسترسی موقت باید کاملاً خصوصی (0700/0600) باشد.")

    def _entry_path(self, request_id):
        import re as _re
        rid = str(request_id or "").strip()
        if not _re.fullmatch(r"[0-9a-fA-F-]{32,36}", rid):
            raise ProviderUnavailable("شناسهٔ درخواست برای بازیابی دسترسی معتبر نیست.")
        self._check_private_posix(self.root_dir, is_dir=True)
        raw_path = self.root_dir / f"{rid}.json"
        if raw_path.is_symlink():
            raise ProviderUnavailable("پیوند نمادین برای فایل دسترسی موقت مجاز نیست.")
        path = raw_path.resolve()
        if path.parent != self.root_dir.resolve():
            raise ProviderUnavailable("مسیر دسترسی معتبر نیست.")
        return path

    def resolve_token(self, req, provider: str, *, read_only: bool = False, now=None) -> str:
        import json as _json
        from django.utils import timezone as _tz

        now = now or _tz.now()
        path = self._entry_path(getattr(req, "request_id", ""))
        if not path.exists():
            raise ProviderUnavailable("دسترسی موقت برای این درخواست ثبت یا فعال نشده است.")
        self._check_private_posix(path, is_dir=False)
        try:
            payload = _json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise ProviderUnavailable("خواندن تنظیمات دسترسی موقت ممکن نشد.") from None
        if not isinstance(payload, dict):
            raise ProviderUnavailable("ساختار دسترسی موقت معتبر نیست.")
        if payload.get("revoked") is True:
            raise ProviderUnavailable("دسترسی موقت این درخواست لغو شده است.")
        if payload.get("account_wide") is not False:
            raise ProviderUnavailable("توکن سطح حساب کاربری مجاز نیست؛ فقط توکن محدود به همان زون پذیرفته می‌شود.")
        # Controlled issuance boundary & provider-verified scope metadata (never trust self-declared account_wide=False alone)
        issued_by = str(payload.get("issued_by") or "").strip()
        if not issued_by or (self.allowed_issuers is not None and issued_by not in self.allowed_issuers):
            raise ProviderUnavailable("مرجع صدور دسترسی موقت معتبر نیست.")
        if str(payload.get("scope_verified_via") or "").strip() != "provider_api_verify":
            raise ProviderUnavailable("محدودهٔ دسترسی توکن توسط ارائه‌دهنده تأیید نشده است.")
        if not str(payload.get("scope_verified_by") or "").strip():
            raise ProviderUnavailable("تأییدکنندهٔ محدودهٔ دسترسی توکن ثبت نشده است.")
        if (
            str(payload.get("request_id") or "") != str(req.request_id)
            or payload.get("store_id") != req.store_id
            or payload.get("domain_id") != req.domain_id
            or str(payload.get("provider") or "") != provider
        ):
            raise ProviderUnavailable("دسترسی موقت با این درخواست یا فروشگاه مطابقت ندارد.")
        cred_zone = str(payload.get("approved_zone") or "").strip().lower().rstrip(".")
        req_zone = str(req.approved_zone or "").strip().lower().rstrip(".")
        if not req_zone or cred_zone != req_zone:
            raise ProviderUnavailable("زون دسترسی موقت با زون تأییدشدهٔ مشتری مطابقت ندارد.")
        scope = str(payload.get("scope") or "").strip()
        if scope not in ("read_only", "scoped_write"):
            raise ProviderUnavailable("سطح دسترسی توکن معتبر نیست.")
        if not read_only and scope != "scoped_write":
            raise ProviderUnavailable("این توکن فقط خواندنی است و اجازهٔ تغییر رکورد DNS ندارد.")
        raw_perms = payload.get("token_permissions")
        if not isinstance(raw_perms, list) or not raw_perms or not all(isinstance(p, str) and p.strip() for p in raw_perms):
            raise ProviderUnavailable("مجوزهای دقیق توکن ثبت نشده است.")
        perms = frozenset(p.strip().lower() for p in raw_perms)
        if any("*" in p or p.startswith("account:") for p in perms):
            raise ProviderUnavailable("مجوز گسترده یا سطح حساب برای توکن مجاز نیست.")
        if scope == "read_only":
            if perms != ALLOWED_READ_ONLY_PERMISSIONS:
                raise ProviderUnavailable("مجوزهای توکن خواندنی با حداقل دسترسی مجاز همخوانی ندارد.")
        else:
            if perms != ALLOWED_SCOPED_WRITE_PERMISSIONS:
                raise ProviderUnavailable("مجوزهای توکن تغییر DNS با حداقل دسترسی مجاز همخوانی ندارد.")
        try:
            issued_dt = assist._parse_aware_iso(str(payload.get("issued_at") or ""), "credential.issued_at")
            verified_dt = assist._parse_aware_iso(str(payload.get("scope_verified_at") or ""), "credential.scope_verified_at")
            exp_dt = assist._parse_aware_iso(str(payload.get("expires_at") or ""), "credential.expires_at")
        except assist.AssistError:
            raise ProviderUnavailable("زمان صدور، تأیید یا انقضای دسترسی موقت معتبر نیست.") from None
        if issued_dt > now or verified_dt > now or verified_dt < issued_dt:
            raise ProviderUnavailable("زمان صدور یا تأیید محدودهٔ توکن معتبر نیست.")
        if exp_dt <= now or (exp_dt - issued_dt).total_seconds() > MAX_CREDENTIAL_TTL_SECONDS:
            raise ProviderUnavailable("مهلت دسترسی موقت به پایان رسیده یا خارج از حد مجاز است.")
        token = str(payload.get("token") or "").strip()
        if not token:
            raise ProviderUnavailable("دسترسی موقت کامل نیست.")
        if callable(self.scope_verifier):
            if not self.scope_verifier(token, provider, req_zone, read_only=read_only):
                raise ProviderUnavailable("تأیید زندهٔ محدودهٔ دسترسی توکن ناموفق بود.")
        return token

    def revoke(self, request_id) -> bool:
        import json as _json
        import os as _os
        from django.utils import timezone as _tz

        path = self._entry_path(request_id)
        if not path.exists():
            return False
        self._check_private_posix(path, is_dir=False)
        try:
            payload = _json.loads(path.read_text(encoding="utf-8"))
            if isinstance(payload, dict):
                payload["revoked"] = True
                payload["revoked_at"] = _tz.now().isoformat()
                payload.pop("token", None)
                tmp = path.with_suffix(".json.tmp")
                fd = _os.open(str(tmp), _os.O_WRONLY | _os.O_CREAT | _os.O_TRUNC, 0o600)
                try:
                    with _os.fdopen(fd, "w", encoding="utf-8") as fh:
                        fh.write(_json.dumps(payload, sort_keys=True))
                except Exception:
                    try:
                        _os.unlink(str(tmp))
                    except OSError:
                        pass
                    raise
                _os.replace(str(tmp), str(path))
                return True
        except (OSError, ValueError):
            return False
        return False


def _known_production_adapters() -> dict:
    from apps.stores.services.cloudflare_adapter import CloudflareAdapter
    return {"cloudflare": CloudflareAdapter}


def _make_runtime_adapter_factory(provider_code: str, adapter_cls, *, credential_store: ScopedCredentialStore | None = None,
                                  credential_resolver=None, transport_factory=None):
    def factory(req, *, read_only: bool = False):
        if not automation_available(provider_code):
            raise ProviderUnavailable("اتصال خودکار برای این سرویس هنوز در دسترس نیست.")
        if credential_store is not None:
            token = credential_store.resolve_token(req, provider_code, read_only=read_only)
        elif callable(credential_resolver):
            token = credential_resolver(req, read_only=read_only)
        else:
            raise ProviderUnavailable("مسیر بازیابی دسترسی موقت پیکربندی نشده است.")
        if not isinstance(token, str) or not token.strip():
            raise ProviderUnavailable("دسترسی موقت معتبر برای این درخواست موجود نیست.")
        kwargs = {"write_guard": None}
        if callable(transport_factory):
            kwargs["transport"] = transport_factory()
        try:
            return adapter_cls(token, **kwargs)
        except AdapterError:
            raise ProviderUnavailable("توکن ارائه‌دهنده نامعتبر است.") from None
    factory._supports_read_only = True
    return factory


def configure_runtime_providers(config: dict | None = None, *, today: date | None = None, reset: bool = False) -> dict:
    """Controlled, fail-closed runtime provider registration.

    A provider is registered and wired into ``REQUEST_ADAPTERS`` ONLY when:
      1. ``enabled`` is strictly ``True``;
      2. the provider code is in the explicit production allowlist (never synthetic);
      3. ``verification`` passes every check in ``register_adapter`` (complete, positive, non-dry-run,
         non-expired, exact ``adapter_version`` match, all 7 required checks);
      4. a request-bound credential source (``credential_dir`` or ``credential_resolver``) is supplied
         (never a single global/account-wide token).

    Returns a non-secret status dictionary (``provider -> {"enabled": bool, "reason": str}``)."""
    known = _known_production_adapters()
    if reset:
        for code in list(known):
            unregister_adapter(code)
            REQUEST_ADAPTERS.pop(code, None)
        RUNTIME_DIAGNOSTICS.clear()
    if not isinstance(config, dict) or not config:
        return {}
    results = {}
    for code, entry in config.items():
        if not isinstance(entry, dict):
            results[code] = {"enabled": False, "reason": "invalid_config"}
            RUNTIME_DIAGNOSTICS[code] = results[code]
            continue
        if code not in known:
            results[code] = {"enabled": False, "reason": "unknown_provider"}
            RUNTIME_DIAGNOSTICS[code] = results[code]
            continue
        if entry.get("enabled") is not True:
            unregister_adapter(code)
            REQUEST_ADAPTERS.pop(code, None)
            results[code] = {"enabled": False, "reason": "disabled_by_config"}
            RUNTIME_DIAGNOSTICS[code] = results[code]
            continue
        if "token" in entry or "api_token" in entry or "global_token" in entry:
            unregister_adapter(code)
            REQUEST_ADAPTERS.pop(code, None)
            results[code] = {"enabled": False, "reason": "global_credential_forbidden"}
            RUNTIME_DIAGNOSTICS[code] = results[code]
            continue
        cred_dir = entry.get("credential_dir")
        cred_resolver = entry.get("credential_resolver")
        if not cred_dir and not callable(cred_resolver):
            unregister_adapter(code)
            REQUEST_ADAPTERS.pop(code, None)
            results[code] = {"enabled": False, "reason": "missing_request_credential_resolver"}
            RUNTIME_DIAGNOSTICS[code] = results[code]
            continue
        adapter_cls = known[code]
        verification = entry.get("verification")
        try:
            register_adapter(code, adapter_cls, verification, today=today)
        except (ValueError, TypeError) as exc:
            unregister_adapter(code)
            REQUEST_ADAPTERS.pop(code, None)
            results[code] = {"enabled": False, "reason": str(exc)[:120]}
            RUNTIME_DIAGNOSTICS[code] = results[code]
            continue
        store = ScopedCredentialStore(
            cred_dir,
            allowed_issuers=entry.get("allowed_issuers"),
            scope_verifier=entry.get("scope_verifier"),
        ) if cred_dir else None
        REQUEST_ADAPTERS[code] = _make_runtime_adapter_factory(
            code, adapter_cls, credential_store=store, credential_resolver=cred_resolver,
            transport_factory=entry.get("transport_factory"),
        )
        results[code] = {"enabled": True, "reason": "verified"}
        RUNTIME_DIAGNOSTICS[code] = results[code]
    return results


def configure_runtime_providers_from_settings(*, today: date | None = None) -> dict:
    from django.conf import settings
    cfg = getattr(settings, "RASTISI_DOMAIN_PROVIDER_RUNTIME", None)
    return configure_runtime_providers(cfg, today=today, reset=False)


def _resolve_adapter(req, code: str, *, read_only: bool = False):
    factory = REQUEST_ADAPTERS.get(code)
    if not factory:
        raise ProviderUnavailable("اتصال خودکار در دسترس نیست.")
    if getattr(factory, "_supports_read_only", False):
        adapter = factory(req, read_only=read_only)
    else:
        adapter = factory(req)
    if getattr(adapter, "code", None) != code or type(adapter) is not REGISTRY.get(code):
        if adapter is not None:
            _discard(adapter)
        raise ProviderUnavailable("ارائه‌دهنده تأیید نشده است.")
    if read_only:
        adapter.write_guard = None  # fail closed: read-only reconciliation may never mutate DNS
    return adapter


def available_for(req):
    if req.method != assist.Req.Method.SCOPED_API:
        return []
    return [code for code in REQUEST_ADAPTERS if automation_available(code)]


def _check_request(req, actor, provider):
    from django.utils import timezone
    if (provider not in available_for(req) or not req.assigned_to_id or not assist._acts_for(req, actor)
            or not req.approved_zone or req.status not in assist.Req.ACTIVE_STATUSES or req.expires_at <= timezone.now()
            or (req.completion_evidence or {}).get("cancellation_pending")):
        raise ProviderUnavailable("اتصال خودکار برای این درخواست مجاز نیست.")
    domain = _bound_domain(req)
    if assist.has_unresolved_writes_for_domain(domain):
        raise ProviderUnavailable("ابتدا نتیجهٔ عملیات نامشخص را تطبیق دهید.")
    infra = assist.DomainInfrastructure.objects.filter(domain=domain).first()
    return assist._replacement_binding(req, provider, "", infra.edge_generation if infra else 0)


def panel_operation(req, actor, provider, *, execute=False, digest=""):
    """Read outside locks. Bind the displayed snapshot and recompute it before guarded writes."""
    from django.db import transaction
    binding = _check_request(req, actor, provider)
    if execute:
        proposal = (req.completion_evidence or {}).get("proposal") or {}
        if (not digest or proposal.get("hash") != digest or proposal.get("context") != binding
                or not assist.approved_replacement(req, provider, digest, binding["generation"])):
            raise ProviderUnavailable("تأیید مالک برای همین برنامه لازم است.")
    try:
        factory = REQUEST_ADAPTERS.get(provider)
        if not factory:
            raise ProviderUnavailable("اتصال خودکار در دسترس نیست.")
        adapter = factory(req)
        if getattr(adapter, "code", None) != provider or type(adapter) is not REGISTRY.get(provider):
            if adapter is not None:
                _discard(adapter)
            raise ProviderUnavailable("ارائه‌دهنده تأیید نشده است.")
        if execute:
            return connect(req, actor, adapter, allow_endpoint_replace=True, expected_plan_hash=digest).status
        try:
            _, zone, change = _prepare(req, adapter, allow_endpoint_replace=True)
        finally:
            _discard(adapter)
    except (AdapterError, OSError):
        raise ProviderUnavailable("ارتباط با سرویس DNS برقرار نشد. نتیجه را بررسی کنید؛ درخواست محفوظ است.") from None
    if change.blocked:
        raise ProviderUnavailable("تداخل رکوردها نیاز به بررسی دستی دارد.")
    if not change.steps:
        return "unchanged"

    def display(record):
        if not record:
            return None
        # The wizard already shows the current TXT. Never duplicate its token in the journal.
        return {"value": record.value if record.type != "TXT" else "رکورد تأیید مالکیت نمایش‌داده‌شده در راهنما",
                "ttl": record.ttl, "proxy": record.proxied}

    steps = [{"action": s.action, "name": s.record.name, "type": s.record.type,
              "before": display(s.previous), "after": display(s.record)} for s in change.steps]
    with transaction.atomic():
        locked = assist._lock_active(req)
        if _check_request(locked, actor, provider) != binding:
            raise ProviderUnavailable("وضعیت درخواست تغییر کرده است.")
        evidence = dict(locked.completion_evidence or {})
        evidence.pop("replacement_approval", None)
        evidence["proposal"] = {"provider": provider, "zone": zone, "hash": change.plan_hash, "steps": steps, "context": binding}
        locked.completion_evidence = evidence
        locked.save(update_fields=["completion_evidence", "updated_at"])
        assist._audit(locked, actor, "plan_sent", provider=provider, plan_hash=change.plan_hash)
        assist._say(locked, assist.Role.SYSTEM, None, "تغییرات DNS برای بررسی و تأیید مالک آماده است.")
    return "planned"


def reconcile_from_provider(req, actor, key, *, resolution, note, recovery_grant_id: str = "", now=None):
    """Read outside database locks, then fence the attempt again under final locks when persisting.
    Records actual observation time AFTER provider read-back and re-evaluates authorization expiry,
    ownership, grant identity, and evidence freshness under the final transaction locks.
    Supports active unexpired requests OR historical (expired/cancelled/closed/cancellation-pending) requests
    ONLY when a fresh, unexpired, owner-granted read-only recovery consent exists for this exact attempt."""
    from django.utils import timezone
    pre_io_now = now or timezone.now()
    item = assist._ambiguous(req, actor, key)
    code = item.get("provider")
    zone = req.approved_zone
    if not code or code not in available_for(req) or not zone or item.get("zone") != zone or not item.get("attempt_id"):
        raise ProviderUnavailable("خواندن مجاز نیست. فقط گزارش کارشناس قابل ثبت است.")
    request_active = (
        req.status in assist.Req.ACTIVE_STATUSES
        and req.expires_at > pre_io_now
        and not (req.completion_evidence or {}).get("cancellation_pending")
    )
    grant = None
    if not request_active:
        grant = assist.active_recovery_grant(req, item, now=pre_io_now)
        if grant is None or (recovery_grant_id and grant.get("grant_id") != recovery_grant_id):
            raise ProviderUnavailable("خواندن مجاز نیست. برای تطبیق عملیات تاریخی، تأیید خواندنی تازه از مالک فروشگاه لازم است.")
    domain = _bound_domain(req)
    adapter = None
    try:
        adapter = _resolve_adapter(req, code, read_only=True)
        if adapter.find_zone(domain.hostname) != zone:
            raise ProviderUnavailable("ارائه‌دهنده یا ناحیه تأیید نشد.")
        records = adapter.list_records(zone)
        # Record actual observation time AFTER provider I/O completes (never reuse stale pre-I/O timestamp).
        observed_now = timezone.now()
        rb = assist._ProviderReadback(
            source="provider_readback", provider=code, zone=zone,
            attempt_id=item["attempt_id"], observed_at=observed_now.isoformat(), lookup_mode="zone_list",
            type=item["type"], name=item["name"],
            **({"recovery_grant_id": grant["grant_id"]} if grant is not None else {}),
        )
        matches = [r for r in records if r.type == item["type"] and assist.canonical_name(r.name) == item["name"]]
        rid = item.get("provider_record_id")
        if rid:
            id_matches = [r for r in records if r.record_id == rid]
            if len(id_matches) > 1:
                raise ProviderUnavailable("نتیجهٔ خواندن یکتا نیست.")
            if id_matches:
                rec = id_matches[0]
                if rec.type != item["type"] or assist.canonical_name(rec.name) != item["name"]:
                    raise ProviderUnavailable("رکورد یافت‌شده با نام یا نوع عملیات همخوانی ندارد.")
            matches = id_matches
        if len(matches) > 1:
            raise ProviderUnavailable("نتیجهٔ خواندن یکتا نیست.")
        if matches:
            rb.update(assist._record_fingerprint(matches[0]))
        else:
            rb["record_absent"] = True
    except ProviderUnavailable:
        raise
    except (AdapterError, OSError, ValueError, TypeError, KeyError):
        raise ProviderUnavailable("خواندن کامل رکوردها ممکن نشد.") from None
    finally:
        if adapter is not None:
            _discard(adapter)
    # Pass now=None so reconcile_journal_entry re-reads fresh wall clock AFTER acquiring final transaction locks.
    return assist.reconcile_journal_entry(req, actor, key, resolution=resolution, readback_evidence=rb, note=note, now=None)
