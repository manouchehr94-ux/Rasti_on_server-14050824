"""«Let RastiSi connect my domain for me» (Phase 6): a scoped, expiring, auditable request for help with the EXTERNAL DNS step.

The principles, each enforced here and covered by tests:

* No credential is ever collected or stored. There is no password, token, recovery code or cookie field anywhere; every free-text
  field (the customer's note, every message) is screened and refused when it looks like a secret. Temporary credentials are not a
  supported method at all.
* The merchant authorizes a SCOPE, not an account: the exact records RastiSi may add or change (the ownership TXT and the A/AAAA/CNAME
  of the hostname itself). ``authorize_change`` is the single gate every provider adapter or specialist action must pass; anything
  else (MX, other hostnames, name servers, transfer locks) is refused and audited.
* The request expires (72 h), can be cancelled by the merchant at any time (which ends the authorization immediately), and one active
  request exists per domain.
* Staff actions use the same specific permissions as the Domain Management Center (operate/assign); the merchant side requires
  ``DOMAIN_MANAGE`` on the request's own store.
* Everything is audited on the store log and the platform log. Audit payloads contain statuses and record types, never message text.
* Authorization is strict and re-read from the database at execution time: the actor must be the specialist the request is assigned to
  (or a supervisor: the domain_ops_admin role or the superuser); the change must be inside the zone the customer approved; the record type
  and name must be in the approved scope; the operation must be a create or update (a delete only of a record this very request created);
  and the value must be exactly one the platform expects for this domain.
* Durable credential-free operation journal: Phase 1 locks the request row briefly to revalidate authorization and persist an ``in_flight``
  journal entry (idempotency key, generation, before/expected_after fingerprints including TTL/proxied, never raw tokens/credentials),
  then releases the DB lock BEFORE external HTTP I/O; Phase 2 runs the external call; Phase 3 records ``committed``, ``failed``, or
  ``ambiguous`` durably. No DB transaction is held across slow external I/O.
* Closing a request ends RastiSi's authorization to change records. It does NOT revoke an external credential (a delegated user, a scoped
  token, a shared screen): that stays "revocation required" until the customer confirms they removed it.
* Help-task completion is explicitly separated from verified DNS/SSL/activation technical evidence.
"""

from __future__ import annotations

import hashlib
import ipaddress
import re
from contextlib import contextmanager
import uuid
import time
from datetime import datetime, timedelta

from . import domain_history as history
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from apps.core.services.audit_service import record_audit_event
from apps.portal.services.platform_config_service import record_platform_audit_event
from apps.stores.models import DomainAssistMessage, DomainAssistRequest, DomainInfrastructure, Store, StoreDomain
from apps.stores.services import domain_center_service as center
from apps.stores.services import domain_guide_service as guide
from apps.stores.services.connection_targets import load_connection_targets
from apps.stores.services.dns_provider_adapters import AdapterError, canonical_name, canonical_value
from apps.stores.services.domain_verification_service import verification_record_name

Req = DomainAssistRequest
Role = DomainAssistMessage.Role
S = DomainAssistRequest.Status

REQUEST_LIFETIME = timedelta(hours=72)
MAX_MESSAGES = 60
SCOPE_TYPES = ("TXT", "A", "AAAA", "CNAME")
#: allowed status moves (staff side); the merchant can only cancel or reply
TRANSITIONS = {
    S.REQUESTED: {S.ASSIGNED, S.IN_PROGRESS, S.DECLINED},
    S.ASSIGNED: {S.IN_PROGRESS, S.AWAITING_CUSTOMER, S.DECLINED, S.COMPLETED},
    S.IN_PROGRESS: {S.AWAITING_CUSTOMER, S.COMPLETED, S.DECLINED},
    S.AWAITING_CUSTOMER: {S.IN_PROGRESS, S.COMPLETED, S.DECLINED},
}

_SECRET_PATTERNS = (
    re.compile(r"(?i)\b(password|passwd|pwd|passcode|secret|api[-_ ]?key|token|otp|2fa|recovery code)\b\s*[:=]"),
    re.compile(r"(?:رمز(?:\s*عبور)?|پسورد|گذرواژه|توکن|کلید\s*api|کد\s*(?:تأیید|تایید|یکبار\s*مصرف))\s*[:=：]"),
    re.compile(r"-----BEGIN [A-Z ]*(?:PRIVATE KEY|CERTIFICATE)-----"),
    re.compile(r"\b[A-Za-z0-9_\-]{32,}\b"),          # a long opaque string: looks like a token or a key
    re.compile(r"\b(?:sk|pk|tok|ghp|xox[abp])[-_][A-Za-z0-9_\-]{12,}"),
    re.compile(r"(?i)\b(?:cookie|sessionid|authorization)\b\s*[:=]"),
)
CREDENTIAL_REFUSAL = "برای امنیت شما، رمز عبور، توکن، کد یکبارمصرف یا کلید را اینجا ننویسید. راستیسی هرگز آنها را نمی‌خواهد؛ فقط توضیح دهید چه کمکی لازم دارید."


class AssistError(Exception):
    """A refused action; the message is safe to show to the user."""


class ScopeViolation(AssistError):
    pass


_PUBLIC_TOKEN = re.compile(r"rastisi-verify=[0-9a-fA-F]{16,64}")


def looks_like_credential(text: str) -> bool:
    """True for anything that looks like a secret. The ownership value the customer publishes in public DNS is not one."""
    text = _PUBLIC_TOKEN.sub("", text or "")
    return any(pattern.search(text) for pattern in _SECRET_PATTERNS)


def _clean_text(text: str, *, limit: int, required: bool = False) -> str:
    value = re.sub(r"\s+", " ", (text or "")).strip()
    if required and not value:
        raise AssistError("متن پیام خالی است.")
    if len(value) > limit:
        raise AssistError(f"متن بیش از {limit} نویسه است.")
    if looks_like_credential(value):
        raise AssistError(CREDENTIAL_REFUSAL)
    return value


def build_scope(domain: StoreDomain) -> list[dict]:
    """The only records an assisted connection may touch for this hostname. Built from the same helpers the wizard uses."""
    token = guide.txt_record(domain)
    scope = [{"type": "TXT", "name": (token["host_full"] if token else verification_record_name(domain.hostname)).lower()}]
    for rtype in ("A", "AAAA", "CNAME"):
        scope.append({"type": rtype, "name": domain.hostname.lower()})
    return scope


def approved_zone_for(domain: StoreDomain) -> str:
    """The DNS zone the customer approves: the authoritative zone OBSERVED for this hostname by the last DNS check. Empty when the domain was
    never checked (a guess from the host name is not an observation): then no provider write is possible until a DNS check has run or the
    customer explicitly confirms the discovered zone."""
    infra = DomainInfrastructure.objects.filter(domain=domain).first()
    zone = str(((infra.dns_last_summary or {}).get("zone") if infra else "") or "").strip().lower().rstrip(".")
    host = domain.hostname.lower()
    return zone if zone and (host == zone or host.endswith("." + zone)) else ""


def _audit(req: Req, actor, action: str, **metadata) -> None:
    actor = actor if getattr(actor, "pk", None) else None
    record_audit_event(
        store=req.store, actor=actor, action_code=f"store.domain_assist_{action}",
        object_type="DomainAssistRequest", object_id=req.pk, object_label=req.hostname, metadata={"method": req.method, "status": req.status, **metadata},
    )
    # The full customer attestation code exceeds PlatformAuditLogEntry's 60 characters.
    platform_action = action
    if action == "external_access_revoked_by_customer":
        platform_action = "customer_revoked_access"
        metadata = {**metadata, "original_action": action}
    record_platform_audit_event(
        actor=actor, action_code=f"platform_admin.domain_assist_{platform_action}", object_type="DomainAssistRequest",
        object_id=req.pk, object_label=req.hostname, metadata={"store": req.store.slug, "status": req.status, **metadata},
    )


def _say(req: Req, role: str, author, body: str) -> DomainAssistMessage:
    if req.messages.count() >= MAX_MESSAGES:
        raise AssistError("گفتگو به سقف پیام‌ها رسیده است؛ لطفاً با پشتیبانی تماس بگیرید.")
    return DomainAssistMessage.objects.create(assist=req, role=role, author=author if getattr(author, "pk", None) else None, body=body)


def active_request(domain: StoreDomain) -> Req | None:
    return Req.objects.filter(domain=domain, status__in=Req.ACTIVE_STATUSES).select_related("assigned_to").first()


def latest_request(domain: StoreDomain) -> Req | None:
    return Req.objects.filter(domain=domain).select_related("assigned_to").order_by("-id").first()


def _active_domain_needs_repair(domain: StoreDomain) -> bool:
    """True when an already-active primary custom domain has degraded/down/failed/suspended infrastructure or an explicit routing/TLS error."""
    if domain.routing_status == StoreDomain.RoutingStatus.NOT_CONNECTED or domain.tls_status == StoreDomain.TlsStatus.NOT_READY:
        return True
    infra = DomainInfrastructure.objects.filter(domain=domain).first()
    if infra is None:
        return False
    return (
        infra.suspended_at is not None
        or infra.state == DomainInfrastructure.State.FAILED
        or infra.health_state in ("degraded", "down")
    )


# --- merchant side --------------------------------------------------------------------------------------------------------
@transaction.atomic
def request_assist(*, domain: StoreDomain, actor, method: str, consent: bool, note: str = "", now=None) -> Req:
    """Create the request. The view enforces DOMAIN_MANAGE on the request's own store; the domain row is re-read under a lock here.
    Healthy active primary domains are rejected; active domains experiencing routing, TLS, or health degradation may request scoped repair help."""
    now = now or timezone.now()
    registry = history.lock_host(domain.hostname)
    locked = StoreDomain.objects.select_for_update(of=("self",)).select_related("store").filter(pk=domain.pk, store_id=domain.store_id).first()
    if not locked:
        raise AssistError("رزرو قبلی بسته شده است.")
    if locked.domain_type != StoreDomain.DomainType.CUSTOM_DOMAIN or locked.retired_at is not None or locked.released_at is not None:
        raise AssistError("این دامنه برای درخواست کمک مناسب نیست.")
    if locked.store.status != Store.Status.ACTIVE:
        raise AssistError("فروشگاه فعال نیست.")
    if locked.is_primary and locked.ownership_proved and not _active_domain_needs_repair(locked):
        raise AssistError("این دامنه همین حالا فعال است و به کمک نیاز ندارد.")
    if method not in Req.Method.values:
        raise AssistError("روش انتخاب‌شده معتبر نیست.")
    if not consent:
        raise AssistError("برای ادامه باید دامنه و دسترسی محدود را تأیید کنید.")
    note = _clean_text(note, limit=500)
    try:
        with transaction.atomic():
            req = Req.objects.create(
                store=locked.store, domain=locked, period=history.current(locked, registry), hostname=locked.hostname, requested_by=actor if getattr(actor, "pk", None) else None,
                method=method, customer_note=note, scope=build_scope(locked), consented_at=now, expires_at=now + REQUEST_LIFETIME,
                approved_zone=approved_zone_for(locked),
            )
    except IntegrityError as exc:
        raise AssistError("برای این دامنه یک درخواست کمک در جریان است.") from exc
    _say(req, Role.SYSTEM, None, "درخواست ثبت شد. مجوز راستیسی فقط برای رکوردهای فهرست‌شده و تا ۷۲ ساعت معتبر است و هر زمان می‌توانید آن را لغو کنید.")
    _audit(req, actor, "requested", scope=[f"{s['type']}:{s['name']}" for s in req.scope], zone=req.approved_zone)
    return req


@transaction.atomic
def confirm_approved_zone(req: Req, actor, zone: str, *, now=None) -> Req:
    """Explicit customer re-consent for a discovered DNS zone when ``approved_zone`` was initially unknown.
    Global lock order: StoreDomain -> DomainAssistRequest. Requires verified current store owner."""
    from apps.stores.services import domain_verification_service as dvs

    now = now or timezone.now()
    history.lock_id(req.domain_id)
    domain = StoreDomain.objects.select_for_update(of=("self",)).select_related("store").get(pk=req.domain_id)
    locked = Req.objects.select_for_update(of=("self",)).select_related("store").get(pk=req.pk)
    if locked.store_id != domain.store_id:
        raise AssistError("دامنه و درخواست متعلق به یک فروشگاه نیستند.")
    try:
        dvs._require_current_owner(actor, domain.store)
    except dvs.DomainVerificationError as exc:
        raise AssistError("فقط مالک فعلی فروشگاه می‌تواند زون DNS را تأیید کند.") from exc
    if locked.status not in Req.ACTIVE_STATUSES:
        raise AssistError("این درخواست دیگر فعال نیست.")
    if locked.expires_at <= now:
        _close(locked, S.EXPIRED, now, "مهلت درخواست به پایان رسید")
        _audit(locked, None, "expired")
        raise AssistError("مهلت این درخواست به پایان رسیده است.")
    cleaned = (zone or "").strip().lower().rstrip(".")
    host = locked.hostname.lower()
    if not cleaned or not (host == cleaned or host.endswith("." + cleaned)):
        raise AssistError("زون DNS انتخاب‌شده با نام دامنه سازگار نیست.")
    locked.approved_zone = cleaned
    locked.save(update_fields=["approved_zone", "updated_at"])
    approver = actor.get_username() if getattr(actor, "pk", None) else ""
    _say(locked, Role.SYSTEM, None, f"زون DNS ({cleaned}) با تأیید مالک فروشگاه ثبت شد.")
    _audit(locked, actor, "zone_confirmed", zone=cleaned, approved_by=approver)
    return locked


@transaction.atomic
def customer_message(req: Req, actor, text: str, *, now=None) -> DomainAssistMessage:
    locked = _lock_active(req, now)
    body = _clean_text(text, limit=1000, required=True)
    message = _say(locked, Role.CUSTOMER, actor, body)
    if locked.status == S.AWAITING_CUSTOMER:
        locked.status = S.IN_PROGRESS
        locked.save(update_fields=["status", "updated_at"])
    _audit(locked, actor, "customer_replied")
    return message


@transaction.atomic
def cancel(req: Req, actor, *, by_customer: bool = True, now=None) -> Req:
    """The merchant (or staff) ends the request; if a provider write is currently in_flight, cancellation is recorded as
    pending until the external operation resolves so cancellation never falsely reports success mid-write."""
    now = now or timezone.now()
    history.lock_id(req.domain_id)
    StoreDomain.objects.select_for_update(of=("self",)).get(pk=req.domain_id)
    locked = Req.objects.select_for_update(of=("self",)).select_related("store").get(pk=req.pk)
    if locked.status not in Req.ACTIVE_STATUSES:
        raise AssistError("این درخواست دیگر فعال نیست.")
    if not by_customer:
        center.require(actor, center.P_OPERATE)
    evidence = dict(locked.completion_evidence or {})
    journal = list(evidence.get("journal", []))
    has_in_flight = any(entry.get("status") == "in_flight" for entry in journal)
    if has_in_flight:
        evidence["cancellation_pending"] = {
            "requested_at": now.isoformat(),
            "by": "customer" if by_customer else "staff",
            "actor": actor.get_username() if getattr(actor, "pk", None) else "system",
        }
        locked.completion_evidence = evidence
        locked.save(update_fields=["completion_evidence", "updated_at"])
        _say(locked, Role.SYSTEM, None, "درخواست لغو ثبت شد اما یک عملیات DNS در حال اجراست؛ لغو پس از مشخص‌شدن نتیجهٔ عملیات نهایی می‌شود.")
        _audit(locked, actor, "cancellation_pending", by="customer" if by_customer else "staff")
        return locked
    _close(locked, S.CANCELLED, now, "لغو توسط مشتری" if by_customer else "لغو توسط راستیسی")
    _say(locked, Role.SYSTEM, None, "درخواست لغو شد و مجوز راستیسی برای تغییر رکوردها پایان یافت. " + _revocation_notice(locked))
    _audit(locked, actor, "cancelled", by="customer" if by_customer else "staff")
    return locked


# --- staff side -----------------------------------------------------------------------------------------------------------
def _lock_active(req: Req, now=None) -> Req:
    now = now or timezone.now()
    if not history.lock_id(req.domain_id):
        raise AssistError("رزرو قبلی بسته شده است.")
    StoreDomain.objects.select_for_update(of=("self",)).get(pk=req.domain_id)
    locked = Req.objects.select_for_update(of=("self",)).select_related("store").get(pk=req.pk)
    if locked.status not in Req.ACTIVE_STATUSES:
        raise AssistError("این درخواست دیگر فعال نیست.")
    if locked.expires_at <= now:
        _close(locked, S.EXPIRED, now, "مهلت درخواست به پایان رسید")
        _audit(locked, None, "expired")
        raise AssistError("مهلت این درخواست به پایان رسیده است.")
    return locked


EA = Req.ExternalAccess


def _close(req: Req, status: str, now, note: str) -> None:
    """End the request. An external access that was in use becomes «revocation required»: closing never claims it was revoked."""
    req.status, req.closed_at, req.closure_note = status, now, note[:255]
    fields = ["status", "closed_at", "closure_note", "updated_at"]
    if req.external_access == EA.IN_USE:
        req.external_access, req.external_access_updated_at = EA.REVOCATION_REQUIRED, now
        fields += ["external_access", "external_access_updated_at"]
    req.save(update_fields=fields)


def _revocation_notice(req: Req) -> str:
    if req.external_access == EA.REVOCATION_REQUIRED:
        return ("دسترسی بیرونی که در سرویس DNS خود ساخته‌اید (کاربر، توکن یا اشتراک صفحه) به‌طور خودکار لغو نمی‌شود: خودتان آن را در پنل ارائه‌دهنده "
                "حذف کنید و سپس در همین صفحه «لغو دسترسی را انجام دادم» را بزنید.")
    return ""


def _acts_for(req: Req, actor) -> bool:
    """The assigned specialist, or a supervisor: someone who holds EVERY center permission (the domain_ops_admin role, or the platform
    superuser; the specialist role holds the assign permission too, so that permission alone does not make a supervisor). Operating
    permission alone is not enough for ANOTHER specialist's request."""
    if not center.allowed(actor, center.P_OPERATE):
        return False
    return req.assigned_to_id == getattr(actor, "pk", None) or center.allowed(actor, center.P_SUSPEND)


def _require_acting(req: Req, actor) -> None:
    center.require(actor, center.P_OPERATE)
    if req.assigned_to_id is not None and not _acts_for(req, actor):
        raise AssistError("این درخواست به کارشناس دیگری سپرده شده است.")


def _move(req: Req, target: str) -> None:
    if target not in TRANSITIONS.get(req.status, set()):
        raise AssistError("این تغییر وضعیت برای حالت فعلی درخواست مجاز نیست.")
    req.status = target
    req.save(update_fields=["status", "updated_at"])


@transaction.atomic
def assign(req: Req, actor, assignee, *, now=None) -> Req:
    center.require(actor, center.P_ASSIGN)
    if assignee is None or not center.allowed(assignee, center.P_OPERATE):
        raise AssistError("کارشناس انتخاب‌شده اجازهٔ انجام این کار را ندارد.")
    locked = _lock_active(req, now)
    if locked.status == S.REQUESTED:
        _move(locked, S.ASSIGNED)
    locked.assigned_to = assignee
    locked.save(update_fields=["assigned_to", "updated_at"])
    _say(locked, Role.SYSTEM, None, "درخواست شما به یک کارشناس راستیسی سپرده شد.")
    _audit(locked, actor, "assigned", assignee=assignee.get_username())
    return locked


@transaction.atomic
def start(req: Req, actor, *, now=None) -> Req:
    center.require(actor, center.P_OPERATE)
    locked = _lock_active(req, now)
    _require_acting(locked, actor)
    if locked.assigned_to_id is None:
        locked.assigned_to = actor
        locked.save(update_fields=["assigned_to", "updated_at"])
    _move(locked, S.IN_PROGRESS)
    _say(locked, Role.SYSTEM, None, "کارشناس کار روی اتصال دامنهٔ شما را شروع کرد.")
    _audit(locked, actor, "started")
    return locked


@transaction.atomic
def ask_customer(req: Req, actor, text: str, *, now=None) -> Req:
    center.require(actor, center.P_OPERATE)
    locked = _lock_active(req, now)
    _require_acting(locked, actor)
    body = _clean_text(text, limit=1000, required=True)
    _move(locked, S.AWAITING_CUSTOMER)
    _say(locked, Role.SPECIALIST, actor, body)
    _audit(locked, actor, "question_sent")
    return locked


UNRESOLVED_JOURNAL_STATUSES = ("in_flight", "ambiguous")
IN_FLIGHT_LEASE_SECONDS = 300
READBACK_MAX_AGE_SECONDS = 600
DEFAULT_SWEEP_LIMIT = 100
SWEEP_CLOSED_LOOKBACK = timedelta(days=7)
RECOVERY_GRANT_DEFAULT_TTL_MINUTES = 60
RECOVERY_GRANT_MIN_TTL_MINUTES = 5
RECOVERY_GRANT_MAX_TTL_MINUTES = 1440


def _parse_aware_iso(value: str, label: str) -> datetime:
    raw = str(value or "").strip()
    if not raw:
        raise AssistError(f"{label} نامعتبر یا خالی است.")
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise AssistError(f"قالب زمانی {label} نامعتبر است.") from exc
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise AssistError(f"{label} باید دارای منطقه زمانی (timezone-aware) باشد.")
    return dt


def _trim_journal(journal: list[dict]) -> list[dict]:
    """Resolved writes remain evidence for the entire ownership period."""
    return journal


def has_ambiguous_writes(req: Req | None) -> bool:
    if req is None:
        return False
    journal = list((req.completion_evidence or {}).get("journal", []))
    return any(entry.get("status") in UNRESOLVED_JOURNAL_STATUSES for entry in journal)


def _finalize_pending_cancellation_if_clear(locked: Req, evidence: dict, journal: list[dict], *, actor=None, now=None, abandoned: bool = False) -> bool:
    """Finalize a pending cancellation once no ``in_flight`` writes remain."""
    now = now or timezone.now()
    if locked.status not in Req.ACTIVE_STATUSES:
        return False
    pend = evidence.get("cancellation_pending")
    if not pend or any(e.get("status") == "in_flight" for e in journal):
        return False
    _close(locked, S.CANCELLED, now, "لغو توسط مشتری" if pend.get("by") == "customer" else "لغو توسط راستیسی")
    msg = (
        "عملیات در حال اجرا به دلیل اتمام مهلت نامشخص شد و درخواست لغو نهایی گردید. "
        if abandoned
        else "عملیات در حال اجرا پایان یافت و درخواست لغو نهایی شد. "
    )
    _say(locked, Role.SYSTEM, None, msg + _revocation_notice(locked))
    _audit(locked, actor, "cancelled", by=pend.get("by", "customer"), after_in_flight=True, **({"abandoned": True} if abandoned else {}))
    return True


SWEEP_CURSOR_CACHE_KEY = "domain_assist:sweep_abandoned_cursor_pk"


def _entry_lease_expired(entry: dict, now) -> bool:
    if entry.get("status") != "in_flight":
        return False
    lease_raw = str(entry.get("lease_expires_at") or "").strip()
    if not lease_raw:
        started_raw = str(entry.get("started_at") or "").strip()
        if not started_raw:
            return False
        try:
            started_dt = _parse_aware_iso(started_raw, "started_at")
        except AssistError:
            return False
        lease_dt = started_dt + timedelta(seconds=IN_FLIGHT_LEASE_SECONDS)
    else:
        try:
            lease_dt = _parse_aware_iso(lease_raw, "lease_expires_at")
        except AssistError:
            return False
    return lease_dt <= now


def _row_needs_sweep(status: str, evidence: dict | None, now) -> bool:
    if not isinstance(evidence, dict) or not evidence:
        return False
    journal = evidence.get("journal") or []
    if isinstance(journal, list):
        if any(_entry_lease_expired(e, now) for e in journal if isinstance(e, dict)):
            return True
        if status in Req.ACTIVE_STATUSES and evidence.get("cancellation_pending") and not any(
            isinstance(e, dict) and e.get("status") == "in_flight" for e in journal
        ):
            return True
    elif status in Req.ACTIVE_STATUSES and evidence.get("cancellation_pending"):
        return True
    return False


def sweep_abandoned_in_flight(req: Req | None = None, *, now=None, limit: int = DEFAULT_SWEEP_LIMIT, deadline: float | None = None) -> int:
    """Transition ``in_flight`` journal entries whose bounded lease has expired to ``ambiguous`` so a process crash
    never permanently deadlocks writes or domain activation.

    Starvation-free & bounded:
      - Never drops old unresolved ``in_flight`` rows after prolonged worker downtime.
      - Uses keyset pagination with a fair wrapping cursor (``SWEEP_CURSOR_CACHE_KEY``) so repeated ticks
        always advance past non-eligible rows and never starve rows beyond ``limit``.
      - On PostgreSQL, pre-filters in SQL via JSONB containment to rows with ``in_flight`` or ``cancellation_pending``.
      - Counts only actually eligible rows against ``limit`` and respects ``deadline``.
      - Acquires canonical domain-first row locks so concurrent workers cannot double-process an entry."""
    from django.core.cache import cache
    from django.db import connection

    now = now or timezone.now()
    max_process = max(1, int(limit))

    if req is not None:
        candidates = list(Req.objects.filter(pk=req.pk).exclude(domain=None).values_list("pk", "domain_id"))
        use_cursor = False
    else:
        base_qs = Req.objects.exclude(domain=None).exclude(completion_evidence={})
        if connection.vendor == "postgresql":
            base_qs = base_qs.filter(
                Q(completion_evidence__journal__contains=[{"status": "in_flight"}])
                | Q(completion_evidence__cancellation_pending=True)
            )
        cursor_pk = int(cache.get(SWEEP_CURSOR_CACHE_KEY) or 0)
        page_size = max(100, max_process * 2)
        candidates = []
        last_scanned_pk = cursor_pk
        wrapped = False
        stopped_early = False

        def _scan_pass(start_pk: int, end_pk: int | None):
            nonlocal last_scanned_pk, stopped_early
            cur = start_pk
            while len(candidates) < max_process:
                if deadline is not None and time.monotonic() >= deadline:
                    stopped_early = True
                    return
                q = base_qs.filter(pk__gt=cur)
                if end_pk is not None:
                    q = q.filter(pk__lte=end_pk)
                rows = list(q.order_by("pk").values_list("pk", "domain_id", "status", "completion_evidence")[:page_size])
                if not rows:
                    return
                for pk, domain_id, status, evidence in rows:
                    cur = pk
                    last_scanned_pk = pk
                    if _row_needs_sweep(status, evidence, now):
                        candidates.append((pk, domain_id))
                        if len(candidates) >= max_process:
                            stopped_early = True
                            return
                    if deadline is not None and time.monotonic() >= deadline:
                        stopped_early = True
                        return

        _scan_pass(cursor_pk, None)
        if not stopped_early and cursor_pk > 0 and len(candidates) < max_process:
            wrapped = True
            _scan_pass(0, cursor_pk)
        if stopped_early:
            cache.set(SWEEP_CURSOR_CACHE_KEY, last_scanned_pk, timeout=86400)
        else:
            cache.set(SWEEP_CURSOR_CACHE_KEY, 0, timeout=86400)
        use_cursor = True

    transitioned = 0
    for pk, domain_id in candidates:
        if deadline is not None and time.monotonic() >= deadline:
            if use_cursor:
                cache.set(SWEEP_CURSOR_CACHE_KEY, pk - 1, timeout=86400)
            break
        with transaction.atomic():
            if not history.lock_id(domain_id):
                continue
            StoreDomain.objects.select_for_update(of=("self",)).get(pk=domain_id)
            locked = Req.objects.select_for_update(of=("self",)).select_related("store").filter(pk=pk).first()
            if locked is None:
                continue
            evidence = dict(locked.completion_evidence or {})
            journal = list(evidence.get("journal", []))
            changed = False
            row_transitioned = 0
            for entry in journal:
                if not isinstance(entry, dict) or not _entry_lease_expired(entry, now):
                    continue
                entry["status"] = "ambiguous"
                entry["abandoned_reason"] = "lease_expired"
                entry["marked_ambiguous_at"] = now.isoformat()
                row_transitioned += 1
                transitioned += 1
                changed = True
            if changed:
                evidence["journal"] = _trim_journal(journal)
                locked.completion_evidence = evidence
                locked.save(update_fields=["completion_evidence", "updated_at"])
                _audit(locked, None, "journal_lease_expired", count=row_transitioned)
                _finalize_pending_cancellation_if_clear(locked, evidence, journal, now=now, abandoned=True)
            elif locked.status in Req.ACTIVE_STATUSES and evidence.get("cancellation_pending") and not any(
                isinstance(e, dict) and e.get("status") == "in_flight" for e in journal
            ):
                _finalize_pending_cancellation_if_clear(locked, evidence, journal, now=now, abandoned=False)
    return transitioned


def historical_recovery_items(domain: StoreDomain, *, now=None) -> list[dict]:
    """Return unresolved ``ambiguous`` operations belonging to historical/expired/cancelled/cancellation-pending
    requests for ``domain``, annotated with active read-only recovery grant and escalation state."""
    now = now or timezone.now()
    items: list[dict] = []
    for req in Req.objects.filter(domain=domain).order_by("-created_at", "-id")[:50]:
        evidence = req.completion_evidence or {}
        is_active_unexpired = (
            req.status in Req.ACTIVE_STATUSES
            and req.expires_at > now
            and not evidence.get("cancellation_pending")
        )
        if is_active_unexpired:
            continue
        for entry in evidence.get("journal") or []:
            if not isinstance(entry, dict) or entry.get("status") != "ambiguous":
                continue
            grant = active_recovery_grant(req, entry, now=now)
            items.append({
                "request_id": req.pk,
                "request_status": req.get_status_display(),
                "key": entry.get("idempotency_key", ""),
                "type": entry.get("type", ""),
                "name": entry.get("name", ""),
                "provider": entry.get("provider", ""),
                "zone": entry.get("zone", ""),
                "active_grant": grant,
                "escalated": bool(entry.get("escalation")),
                "escalation": entry.get("escalation"),
            })
    return items


class _ProviderReadback(dict):
    """Internal snapshot from a trusted adapter. Never deserialize from an HTTP request."""


def _ambiguous(req, actor, key):
    if not key or not _acts_for(req, actor):
        raise AssistError("اجازهٔ تطبیق ندارید.")
    entries = [e for e in (req.completion_evidence or {}).get("journal", [])
               if e.get("status") in UNRESOLVED_JOURNAL_STATUSES and e.get("idempotency_key") == key]
    if len(entries) != 1 or entries[0]["status"] != "ambiguous":
        raise AssistError("عملیات نامشخص یکتا یافت نشد.")
    return entries[0]


@transaction.atomic
def attest_journal_entry(req, actor, key, note):
    history.lock_id(req.domain_id)
    StoreDomain.objects.select_for_update().get(pk=req.domain_id, store_id=req.store_id)
    locked = Req.objects.select_for_update().get(pk=req.pk, domain_id=req.domain_id, store_id=req.store_id)
    entry = _ambiguous(locked, actor, key)
    entry["operator_attestation"] = {"source": "operator_attestation", "actor": actor.pk,
                                     "at": timezone.now().isoformat(),
                                     "note": _clean_text(note, limit=255, required=True)}
    locked.save(update_fields=["completion_evidence", "updated_at"])
    _audit(locked, actor, "operator_attestation", idempotency_key=key[:12])


def _recovery_grant_binding(locked: Req, domain: StoreDomain, period, target: dict) -> dict:
    return {
        "mode": "read_only_reconciliation",
        "store_id": locked.store_id,
        "domain_id": locked.domain_id,
        "hostname": domain.hostname.lower(),
        "ownership_period_id": period.pk,
        "ownership_generation": period.generation,
        "historical_request_id": locked.pk,
        "provider": str(target.get("provider") or ""),
        "approved_zone": str(locked.approved_zone or "").strip().lower().rstrip("."),
        "attempt_id": str(target.get("attempt_id") or ""),
        "idempotency_key": str(target.get("idempotency_key") or ""),
        "record_scope": {"type": str(target.get("type") or ""), "name": str(target.get("name") or "")},
    }


def _valid_recovery_grant(locked: Req, domain: StoreDomain, registry, target: dict, *, now) -> dict | None:
    """Verify a fresh read-only recovery grant against all 11 required bindings, expiration, single-use, and active owner."""
    from apps.stores.models import StoreMembership

    if not registry or domain.retired_at is not None or domain.released_at is not None or domain.store.status != Store.Status.ACTIVE:
        return None
    if locked.domain_id != domain.pk or locked.store_id != domain.store_id or locked.hostname.lower() != domain.hostname.lower():
        return None
    period = history.current(domain, registry)
    if not period or not locked.period_id or locked.period_id != period.pk or period.current_domain_id != domain.pk or period.generation != registry.generation:
        return None
    attempt_id = str(target.get("attempt_id") or "")
    if not attempt_id or not locked.approved_zone or str(target.get("zone") or "").strip().lower().rstrip(".") != locked.approved_zone:
        return None
    grants = (locked.completion_evidence or {}).get("recovery_grants") or {}
    grant = grants.get(attempt_id)
    if not isinstance(grant, dict) or grant.get("used_at"):
        return None
    expected = _recovery_grant_binding(locked, domain, period, target)
    for k, v in expected.items():
        if grant.get(k) != v:
            return None
    if not in_scope(locked, target.get("type", ""), target.get("name", "")):
        return None
    try:
        exp_dt = _parse_aware_iso(str(grant.get("expires_at") or ""), "recovery_grant.expires_at")
    except AssistError:
        return None
    if exp_dt <= now:
        return None
    owners = StoreMembership.objects.filter(
        store_id=locked.store_id, role="owner", status="active",
        user_id=grant.get("granted_by"), user__is_active=True,
    )
    if transaction.get_connection().in_atomic_block:
        owners = owners.select_for_update(of=("self",))
    if not owners.exists():
        return None
    return grant


def active_recovery_grant(req: Req, target: dict, *, now=None) -> dict | None:
    """Non-locking pre-check for a valid read-only historical recovery grant before external read-back."""
    now = now or timezone.now()
    domain = StoreDomain.objects.select_related("store").filter(pk=req.domain_id, store_id=req.store_id).first()
    if not domain:
        return None
    from apps.stores.models import DomainRegistry
    registry = DomainRegistry.objects.filter(hostname=domain.hostname.lower()).first()
    if not registry:
        return None
    return _valid_recovery_grant(req, domain, registry, target, now=now)


@transaction.atomic
def authorize_historical_reconciliation(
    req: Req,
    actor,
    idempotency_key: str,
    *,
    ttl_minutes: int = RECOVERY_GRANT_DEFAULT_TTL_MINUTES,
    now=None,
) -> dict:
    """Owner-granted fresh read-only consent to reconcile ONE exact historical ambiguous operation.
    Never reactivates historical write authorization, never reopens the request, and never extends request expiry."""
    from apps.stores.services import domain_verification_service as dvs

    now = now or timezone.now()
    if not isinstance(ttl_minutes, int) or ttl_minutes < RECOVERY_GRANT_MIN_TTL_MINUTES or ttl_minutes > RECOVERY_GRANT_MAX_TTL_MINUTES:
        raise AssistError("مدت اعتبار مجوز بازیابی خواندنی معتبر نیست.")
    registry = history.lock_id(req.domain_id)
    if not registry:
        raise AssistError("رزرو دامنه معتبر نیست.")
    domain = StoreDomain.objects.select_for_update(of=("self",)).select_related("store").get(pk=req.domain_id)
    locked = Req.objects.select_for_update(of=("self",)).select_related("store").get(pk=req.pk)
    if locked.domain_id != domain.pk or locked.store_id != domain.store_id or locked.hostname.lower() != domain.hostname.lower():
        raise AssistError("دامنه و درخواست متعلق به یک فروشگاه نیستند.")
    if domain.retired_at is not None or domain.released_at is not None or domain.store.status != Store.Status.ACTIVE:
        raise AssistError("دامنه یا فروشگاه برای بازیابی فعال نیست.")
    try:
        dvs._require_current_owner(actor, domain.store)
    except dvs.DomainVerificationError as exc:
        raise AssistError("فقط مالک فعلی فروشگاه می‌تواند مجوز خواندنی بازیابی عملیات تاریخی را صادر کند.") from exc
    period = history.current(domain, registry)
    if not period or not locked.period_id or locked.period_id != period.pk or period.current_domain_id != domain.pk or period.generation != registry.generation:
        raise AssistError("این عملیات متعلق به دورهٔ مالکیت فعلی دامنه نیست.")
    evidence = dict(locked.completion_evidence or {})
    journal = list(evidence.get("journal", []))
    matches = [e for e in journal if e.get("status") in UNRESOLVED_JOURNAL_STATUSES and e.get("idempotency_key") == idempotency_key]
    if len(matches) != 1 or matches[0].get("status") != "ambiguous":
        raise AssistError("عملیات نامشخص یکتا برای بازیابی یافت نشد.")
    target = matches[0]
    if (
        not target.get("attempt_id")
        or not target.get("provider")
        or not locked.approved_zone
        or str(target.get("zone") or "").strip().lower().rstrip(".") != locked.approved_zone
        or not in_scope(locked, target.get("type", ""), target.get("name", ""))
    ):
        raise AssistError("مشخصات عملیات تاریخی برای صدور مجوز خواندنی کامل نیست.")
    binding = _recovery_grant_binding(locked, domain, period, target)
    grant = {
        **binding,
        "grant_id": uuid.uuid4().hex,
        "granted_by": actor.pk,
        "granted_at": now.isoformat(),
        "expires_at": (now + timedelta(minutes=ttl_minutes)).isoformat(),
        "used_at": "",
    }
    grants = dict(evidence.get("recovery_grants") or {})
    grants[target["attempt_id"]] = grant
    evidence["recovery_grants"] = grants
    locked.completion_evidence = evidence
    locked.save(update_fields=["completion_evidence", "updated_at"])
    _say(locked, Role.SYSTEM, None, "مجوز خواندنی تازه فقط برای تطبیق همین عملیات تاریخی توسط مالک ثبت شد (مجوز تغییر DNS فعال نمی‌شود).")
    _audit(
        locked, actor, "recovery_consent_granted",
        grant_id=grant["grant_id"][:12], attempt_id=target["attempt_id"][:12],
        provider=target["provider"], expires_at=grant["expires_at"],
    )
    return dict(grant)


@transaction.atomic
def escalate_unresolved_operation(req: Req, actor, idempotency_key: str, reason: str, *, now=None) -> dict:
    """Record a safe operator escalation when authoritative reconciliation cannot establish DNS truth.
    Never marks the unresolved operation as resolved and never unblocks unsafe activation."""
    center.require(actor, center.P_OPERATE)
    now = now or timezone.now()
    cleaned_reason = _clean_text(reason, limit=255, required=True)
    history.lock_id(req.domain_id)
    StoreDomain.objects.select_for_update(of=("self",)).get(pk=req.domain_id, store_id=req.store_id)
    locked = Req.objects.select_for_update(of=("self",)).select_related("store").get(pk=req.pk, domain_id=req.domain_id, store_id=req.store_id)
    evidence = dict(locked.completion_evidence or {})
    journal = list(evidence.get("journal", []))
    target = _ambiguous(locked, actor, idempotency_key)
    escalation = {
        "status": "escalated",
        "escalated_at": now.isoformat(),
        "escalated_by": actor.get_username() if getattr(actor, "pk", None) else "system",
        "reason": cleaned_reason,
        "next_actions": [
            "verify_live_zone_with_owner_read_only_consent",
            "confirm_independent_dns_change_with_merchant",
            "do_not_activate_until_authoritative_reconciliation",
        ],
    }
    target["escalation"] = escalation
    evidence["journal"] = _trim_journal(journal)
    locked.completion_evidence = evidence
    locked.save(update_fields=["completion_evidence", "updated_at"])
    _audit(locked, actor, "journal_escalated", idempotency_key=idempotency_key[:12])
    return dict(escalation)


def _matches_image(image, observed, *, new_id=False):
    if not isinstance(image, dict) or not re.fullmatch(r"[a-f0-9]{64}", str(image.get("value_sha256", ""))):
        return False
    if type(image.get("ttl")) is not int or image["ttl"] <= 0 or not observed.get("record_id"):
        return False
    for field in ("type", "name", "value_sha256", "record_id", "ttl", "proxied", "comment"):
        if field not in image or field not in observed:
            return False
        if field == "record_id" and new_id and image[field] == "":
            continue  # create has no assigned ID until the unique provider record is read
        if type(observed[field]) is not type(image[field]) or observed[field] != image[field]:
            return False
    return True


@transaction.atomic
def reconcile_journal_entry(
    req: Req,
    actor,
    idempotency_key: str,
    *,
    resolution: str,
    readback_evidence: dict | None = None,
    provider_record_id: str = "",
    note: str = "",
    now=None,
) -> dict:
    """Evidence-based reconciliation of an ``ambiguous`` journal entry after fresh authoritative provider read-back.

    Requires assigned-specialist or supervisor authority (``_acts_for``), timezone-aware fresh ``observed_at`` that does
    not predate the operation, exact full-SHA256 postimage + record ID for ``committed``, and structured absence or
    preimage match (never a bare boolean) for ``failed``. Locks ``StoreDomain`` FIRST."""
    center.require(actor, center.P_OPERATE)
    if resolution not in ("committed", "failed"):
        raise AssistError("نتیجهٔ تطبیق فقط می‌تواند committed یا failed باشد.")
    cleaned_note = _clean_text(note, limit=255, required=True)
    if not isinstance(readback_evidence, dict) or not str(readback_evidence.get("observed_at") or "").strip():
        raise AssistError("تطبیق نیازمند شاهد خواندن مجدد از ارائه‌دهنده (readback_evidence با observed_at) است.")
    if str(readback_evidence.get("source") or "").strip() != "provider_readback":
        raise AssistError("منبع شاهد تطبیق باید provider_readback باشد.")
    observed_dt = _parse_aware_iso(str(readback_evidence.get("observed_at")), "observed_at")
    # Canonical domain-level lock order: StoreDomain FIRST, then DomainAssistRequest
    registry = history.lock_id(req.domain_id)
    domain = StoreDomain.objects.select_for_update(of=("self",)).select_related("store").get(pk=req.domain_id)
    locked = Req.objects.select_for_update(of=("self",)).select_related("store").get(pk=req.pk)
    # Capture commit-time clock AFTER acquiring locks so expiry during provider I/O or lock wait is always caught.
    now = now or timezone.now()
    if observed_dt > now + timedelta(seconds=5):
        raise AssistError("زمان شاهد خواندن مجدد نمی‌تواند در آینده باشد.")
    if (now - observed_dt).total_seconds() > READBACK_MAX_AGE_SECONDS:
        raise AssistError("شاهد خواندن مجدد قدیمی است؛ لطفاً دوباره از ارائه‌دهنده استعلام بگیرید.")
    if not _acts_for(locked, actor):
        raise AssistError("فقط کارشناسِ سپرده‌شده به این درخواست یا سرپرست مجاز به تطبیق این رکورد است.")
    evidence = dict(locked.completion_evidence or {})
    journal = list(evidence.get("journal", []))
    target = _ambiguous(locked, actor, idempotency_key)
    if (locked.domain_id != req.domain_id or locked.store_id != req.store_id
            or type(readback_evidence) is not _ProviderReadback
            or not target.get("attempt_id") or not target.get("provider")
            or target.get("attempt_id") != readback_evidence.get("attempt_id")
            or target.get("provider") != readback_evidence.get("provider")):
        raise AssistError("شاهد تأییدشده برای همین عملیات لازم است.")
    if locked.approved_zone != req.approved_zone or locked.period_id != req.period_id:
        raise AssistError("مجوز درخواست تغییر کرده است.")
    used_recovery_grant = None
    request_active = (
        locked.status in Req.ACTIVE_STATUSES
        and locked.expires_at > now
        and not evidence.get("cancellation_pending")
    )
    if not request_active:
        grant = _valid_recovery_grant(locked, domain, registry, target, now=now)
        if grant is None or readback_evidence.get("recovery_grant_id") != grant.get("grant_id"):
            raise AssistError("مجوز درخواست تغییر کرده است.")
        used_recovery_grant = grant
    started_raw = str(target.get("started_at") or "").strip()
    if started_raw:
        started_dt = _parse_aware_iso(started_raw, "started_at")
        if observed_dt < started_dt:
            raise AssistError("شاهد خواندن مجدد قبل از شروع عملیات ثبت شده و معتبر نیست.")
    rb_zone = str(readback_evidence.get("zone") or "").strip().lower().rstrip(".")
    if not rb_zone or rb_zone != str(target.get("zone") or "").strip().lower().rstrip("."):
        raise AssistError("زون شاهد خواندن مجدد با زون عملیات مطابقت ندارد.")
    rb = readback_evidence
    op = target.get("operation")
    if (op not in ("update", "create", "delete") or not target.get("name") or not target.get("type")
            or rb.get("type") != target["type"] or rb.get("name") != target["name"]):
        raise AssistError("نام یا نوع رکورد با عملیات مطابقت ندارد.")
    absent = (op == "create" and resolution == "failed") or (op == "delete" and resolution == "committed")
    if absent:
        if (rb.get("record_absent") is not True or rb.get("lookup_mode") != "zone_list"
                or any(k in rb for k in ("value_sha256", "record_id", "ttl", "proxied", "comment"))):
            raise AssistError("شاهد معتبر نبود رکورد لازم است.")
    else:
        image = target.get("expected_after" if resolution == "committed" or op == "delete" else "before")
        rid = rb.get("record_id")
        if (rb.get("record_absent", False) is not False or not isinstance(rid, str) or not rid.strip()
                or any(known and known != rid for known in (target.get("provider_record_id"), provider_record_id))
                or not _matches_image(image, rb, new_id=op == "create")):
            raise AssistError("وضعیت کامل رکورد با عملیات مطابقت ندارد.")
        if resolution == "committed":
            target["provider_record_id"] = rid
    target["readback"] = dict(rb)
    target["status"] = resolution
    target["reconciled_at"] = now.isoformat()
    target["reconciled_by"] = actor.get_username() if getattr(actor, "pk", None) else "system"
    target["reconciliation_note"] = cleaned_note
    target["readback_observed_at"] = observed_dt.isoformat()
    if used_recovery_grant is not None:
        grants = dict(evidence.get("recovery_grants") or {})
        updated_grant = dict(used_recovery_grant)
        updated_grant["used_at"] = now.isoformat()
        grants[target["attempt_id"]] = updated_grant
        evidence["recovery_grants"] = grants
        target["reconciled_via_recovery_grant"] = updated_grant["grant_id"]
    evidence["journal"] = _trim_journal(journal)
    if resolution == "committed":
        writes = list(evidence.get("writes", []))
        writes.append({
            "operation": target.get("operation", ""),
            "type": target.get("type", ""),
            "name": target.get("name", ""),
            "record_id": target.get("provider_record_id", ""),
            "at": now.isoformat(),
            "reconciled": True,
        })
        evidence["writes"] = writes
    locked.completion_evidence = evidence
    locked.save(update_fields=["completion_evidence", "updated_at"])
    _audit(
        locked, actor, "journal_reconciled",
        resolution=resolution, idempotency_key=idempotency_key[:12],
        **({"via_recovery_grant": True} if used_recovery_grant is not None else {}),
    )
    return dict(target)


def has_unresolved_writes_for_domain(domain: StoreDomain) -> bool:
    """True if ANY assist request for ``domain`` (active, cancelled, completed, or expired) has an unresolved write."""
    for req in Req.objects.filter(domain=domain).only("completion_evidence"):
        if has_ambiguous_writes(req):
            return True
    return False


def completion_evidence(req: Req, now=None) -> dict:
    """What can actually be observed about the work, from authoritative stored state (never from the specialist's say-so).
    Explicitly separates help-task completion from verified DNS/SSL/activation technical state."""
    now = now or timezone.now()
    domain = StoreDomain.objects.get(pk=req.domain_id)
    infra = DomainInfrastructure.objects.filter(domain=domain).first()
    existing = dict(req.completion_evidence or {})
    writes = list(existing.get("writes", []))
    journal = list(existing.get("journal", []))
    ownership_verified = domain.ownership_proved
    routing_connected = domain.routing_status == StoreDomain.RoutingStatus.CONNECTED
    tls_ready = domain.tls_status == StoreDomain.TlsStatus.READY
    ambiguous = any(entry.get("status") in ("in_flight", "ambiguous") for entry in journal)
    technical_verified = bool(ownership_verified and routing_connected and tls_ready and not ambiguous)
    if technical_verified:
        evidence_status = "technical_verified"
    elif ambiguous:
        evidence_status = "ambiguous_write_pending_reconciliation"
    elif ownership_verified or routing_connected:
        evidence_status = "partial_dns_observed"
    else:
        evidence_status = "unverified"
    return {
        "observed_at": now.isoformat(),
        "ownership_verified": ownership_verified,
        "routing_connected": routing_connected,
        "tls_ready": tls_ready,
        "domain_active": bool(
            domain.is_primary and ownership_verified and routing_connected and tls_ready
            and domain.retired_at is None and not ambiguous
            and (domain.tls_certificate_expires_at is None or domain.tls_certificate_expires_at > now)
            and (infra is None or (infra.suspended_at is None and infra.health_state != "down"
                and infra.state not in (DomainInfrastructure.State.FAILED, DomainInfrastructure.State.REMOVING, DomainInfrastructure.State.REMOVED)))
        ),
        "technical_verified": technical_verified,
        "has_ambiguous_writes": ambiguous,
        "evidence_status": evidence_status,
        "last_dns_issue": infra.dns_last_issue_code if infra else "",
        "provider_writes": len(writes),
        "writes": writes[-20:],
        "journal": _trim_journal(journal),
    }


@transaction.atomic
def complete(req: Req, actor, note: str = "", *, evidence_override_reason: str = "", now=None) -> Req:
    """Close the request as completed. Distinguishes help-task completion from full verified DNS/SSL/activation.
    Completion without observed ownership or routing requires a written override reason (>= 10 chars), and never claims technical verification."""
    center.require(actor, center.P_OPERATE)
    now = now or timezone.now()
    history.lock_id(req.domain_id)
    StoreDomain.objects.select_for_update(of=("self",)).get(pk=req.domain_id)
    locked = _lock_active(req, now)
    _require_acting(locked, actor)
    if any(e.get("status") == "in_flight" for e in (locked.completion_evidence or {}).get("journal", [])):
        raise AssistError("تا پایان عملیات در حال اجرا (in_flight)، امکان بستن درخواست وجود ندارد.")
    closure = _clean_text(note, limit=255) or "انجام شد"
    if S.COMPLETED not in TRANSITIONS.get(locked.status, set()):
        raise AssistError("این تغییر وضعیت برای حالت فعلی درخواست مجاز نیست.")
    evidence = completion_evidence(locked, now)
    evidence["help_task_completed"] = True
    if not (evidence["ownership_verified"] or evidence["routing_connected"]):
        override = _clean_text(evidence_override_reason, limit=200)
        if len(override) < 10:
            raise AssistError("هنوز تأیید مالکیت یا اتصال DNS دیده نشده است؛ برای بستن بدون شاهد، دلیل را (دست‌کم ۱۰ نویسه) بنویسید.")
        evidence["closed_without_evidence"] = override
        evidence["technical_verified"] = False
    existing_ev = dict(locked.completion_evidence or {})
    merged_ev = {**existing_ev, **evidence}
    # Preserve FULL durable writes and ALL unresolved journal entries forever across completion.
    merged_ev["writes"] = list(existing_ev.get("writes", []))
    merged_ev["journal"] = _trim_journal(list(existing_ev.get("journal", [])))
    locked.completion_evidence = merged_ev
    locked.save(update_fields=["completion_evidence", "updated_at"])
    _close(locked, S.COMPLETED, now, closure)
    _say(locked, Role.SYSTEM, None, "کار پایان یافت و مجوز راستیسی برای تغییر رکوردها پایان یافت. " + _revocation_notice(locked) + " وضعیت دامنه را در همین صفحه دنبال کنید.")
    _audit(
        locked, actor, "completed",
        ownership_verified=evidence["ownership_verified"],
        routing_connected=evidence["routing_connected"],
        technical_verified=evidence["technical_verified"],
        evidence_status=evidence["evidence_status"],
        without_evidence="closed_without_evidence" in evidence,
        external_access=locked.external_access,
    )
    return locked


@transaction.atomic
def decline(req: Req, actor, reason: str, *, now=None) -> Req:
    center.require(actor, center.P_OPERATE)
    now = now or timezone.now()
    locked = _lock_active(req, now)
    _require_acting(locked, actor)
    cleaned = _clean_text(reason, limit=255, required=True)
    if S.DECLINED not in TRANSITIONS.get(locked.status, set()):
        raise AssistError("این تغییر وضعیت برای حالت فعلی درخواست مجاز نیست.")
    _close(locked, S.DECLINED, now, cleaned)
    _say(locked, Role.SPECIALIST, actor, "درخواست انجام نشد: " + cleaned + (" " + _revocation_notice(locked)).rstrip())
    _audit(locked, actor, "declined")
    return locked


def expire_due(*, now=None, limit: int = DEFAULT_SWEEP_LIMIT, deadline: float | None = None, sweep_abandoned: bool = True) -> int:
    """Sweep expired in-flight leases and close active requests whose time is up (cron tick). Bounded and idempotent."""
    now = now or timezone.now()
    if sweep_abandoned:
        sweep_abandoned_in_flight(now=now, limit=limit, deadline=deadline)
    count = 0
    qs = Req.objects.filter(status__in=Req.ACTIVE_STATUSES, expires_at__lte=now).order_by("expires_at", "id")[: max(1, int(limit))]
    for pk, domain_id in list(qs.values_list("pk", "domain_id")):
        if deadline is not None and time.monotonic() >= deadline:
            break
        with transaction.atomic():
            if not history.lock_id(domain_id):
                continue
            StoreDomain.objects.select_for_update(of=("self",)).get(pk=domain_id)
            locked = Req.objects.select_for_update(of=("self",)).select_related("store").filter(pk=pk, status__in=Req.ACTIVE_STATUSES).first()
            if locked is None:
                continue
            _close(locked, S.EXPIRED, now, "مهلت درخواست به پایان رسید")
            _say(locked, Role.SYSTEM, None, "مهلت درخواست به پایان رسید و مجوز راستیسی پایان یافت. " + _revocation_notice(locked) + " در صورت نیاز درخواست تازه‌ای ثبت کنید.")
            _audit(locked, None, "expired")
            count += 1
    return count


# --- scope protection -----------------------------------------------------------------------------------------------------
def in_scope(req: Req, record_type: str, name: str) -> bool:
    rtype, name = (record_type or "").strip().upper(), (name or "").strip().lower().rstrip(".")
    return any(entry["type"] == rtype and entry["name"].lower() == name for entry in req.scope)


def authorize_change(req: Req, actor, record_type: str, name: str, *, now=None) -> None:
    """THE gate for any change made on the merchant's behalf (a specialist's checklist, a provider adapter). Raises ``ScopeViolation``
    unless the request is active, unexpired, the actor may operate, and the record is in scope. Every refusal is audited."""
    now = now or timezone.now()
    req = Req.objects.select_related("store").get(pk=req.pk)
    reason = ""
    if not req.domain_id or req.status not in (S.ASSIGNED, S.IN_PROGRESS, S.AWAITING_CUSTOMER):
        reason = "inactive"
    elif req.expires_at <= now:
        reason = "expired"
    elif not _acts_for(req, actor):
        reason = "no_permission"
    elif (record_type or "").strip().upper() not in SCOPE_TYPES or not in_scope(req, record_type, name):
        reason = "out_of_scope"
    if reason:
        _audit(req, actor, "scope_refused", reason=reason, record_type=str(record_type)[:8])
        raise ScopeViolation({
            "inactive": "این درخواست فعال نیست؛ تغییری ثبت نمی‌شود.", "expired": "مهلت درخواست تمام شده است.",
            "no_permission": "شما کارشناس این درخواست (یا سرپرست آن) نیستید.", "out_of_scope": "این رکورد خارج از دسترسی تأییدشدهٔ مشتری است.",
        }[reason])


# --- strict authorization of a provider write ------------------------------------------------------------------------------
class _Refused(Exception):
    def __init__(self, reason: str, message: str):
        super().__init__(reason)
        self.reason, self.message = reason, message


def _canon_ip_set(values) -> set[str]:
    out = set()
    for v in values or ():
        s = (v or "").strip()
        if not s:
            continue
        try:
            out.add(str(ipaddress.ip_address(s)))
        except ValueError:
            out.add(s.lower())
    return out


def expected_values(domain: StoreDomain) -> dict:
    """The only values the platform may ask a customer's DNS to hold for this domain, by record type (typed canonical form)."""
    token = guide.txt_record(domain)
    targets = load_connection_targets()
    return {
        "TXT": {canonical_value("TXT", token["value"])} if token else set(),
        "A": _canon_ip_set(targets.a_targets),
        "AAAA": _canon_ip_set(targets.aaaa_targets),
        "CNAME": {canonical_value("CNAME", targets.cname_target)} if targets.cname_target else set(),
    }


def _record_fingerprint(record) -> dict | None:
    """Credential-free metadata fingerprint for the durable operation journal (never stores raw verification tokens or secrets)."""
    if record is None:
        return None
    rtype = (record.type or "").strip().upper()
    name = canonical_name(record.name or "")
    cval = canonical_value(rtype, record.value or "")
    digest = hashlib.sha256(f"{rtype}|{name}|{cval}".encode("utf-8")).hexdigest()
    return {
        "type": rtype,
        "name": name,
        "ttl": getattr(record, "ttl", None),
        "proxied": getattr(record, "proxied", None),
        "comment": getattr(record, "comment", None),
        "record_id": str(getattr(record, "record_id", "") or ""),
        "value_sha256": digest,
    }


def _replacement_binding(req, provider, digest, generation):
    return {"request": req.pk, "store": req.store_id, "domain": req.domain_id, "period": req.period_id,
            "provider": provider, "zone": req.approved_zone, "hash": digest, "generation": generation,
            "scope": req.scope, "consented_at": req.consented_at.isoformat()}


def approved_replacement(req, provider, digest, generation):
    from apps.stores.models import StoreMembership
    approval = (req.completion_evidence or {}).get("replacement_approval") or {}
    if approval.get("binding") != _replacement_binding(req, provider, digest, generation):
        return False
    owners = StoreMembership.objects.filter(store_id=req.store_id, role="owner", status="active",
                                             user_id=approval.get("owner"), user__is_active=True)
    if transaction.get_connection().in_atomic_block:
        owners = owners.select_for_update(of=("self",))
    return owners.exists()


@transaction.atomic
def approve_replacement(req, actor, provider, digest):
    """Owner approval for one exact plan within the current request and generation."""
    from apps.stores.services import domain_verification_service as dvs
    from apps.stores.services.domain_provider_connection import automation_available
    import re
    if not automation_available(provider) or not re.fullmatch("[0-9a-f]{64}", digest):
        raise AssistError("برنامه معتبر نیست.")
    history.lock_id(req.domain_id)
    domain = StoreDomain.objects.select_for_update().get(pk=req.domain_id)
    infra = DomainInfrastructure.objects.select_for_update().filter(domain=domain).first()
    locked = Req.objects.select_for_update().get(pk=req.pk)
    if (locked.domain_id != domain.pk or locked.store_id != domain.store_id or not locked.approved_zone
            or not locked.period_id or locked.period.current_domain_id != domain.pk
            or locked.status not in Req.ACTIVE_STATUSES or locked.expires_at <= timezone.now()
            or (locked.completion_evidence or {}).get("cancellation_pending")):
        raise AssistError("درخواست معتبر نیست.")
    dvs._require_current_owner(actor, domain.store)
    binding = _replacement_binding(locked, provider, digest, infra.edge_generation if infra else 0)
    locked.completion_evidence = {**(locked.completion_evidence or {}),
                                  "replacement_approval": {"owner": actor.pk, "binding": binding}}
    locked.save(update_fields=["completion_evidence", "updated_at"])
    _audit(locked, actor, "replacement_approved", provider=provider, plan_hash=digest)


def _evaluate_write(req: Req, actor, operation: str, record, zone: str, now, *, previous=None, rollback_of_key: str = "") -> tuple[_Refused | None, int]:
    """Every condition of a provider write, checked against the row exactly as it is NOW. ``None`` means allowed."""
    rtype = (record.type or "").strip().upper()
    if req.status not in (S.ASSIGNED, S.IN_PROGRESS, S.AWAITING_CUSTOMER):
        return _Refused("inactive", "این درخواست فعال نیست؛ تغییری ثبت نمی‌شود."), 0
    if (req.completion_evidence or {}).get("cancellation_pending"):
        return _Refused("cancellation_pending", "درخواست لغو ثبت شده است؛ شروع تغییر جدید مجاز نیست."), 0
    if req.expires_at <= now:
        return _Refused("expired", "مهلت درخواست تمام شده است."), 0
    if req.assigned_to_id is None or not _acts_for(req, actor):
        return _Refused("not_assigned", "فقط کارشناسِ سپرده‌شده به این درخواست (یا سرپرست) می‌تواند تغییر ثبت کند."), 0
    if not req.approved_zone:
        return _Refused("zone_unconfirmed", "زون DNS دامنه هنوز با یک بررسی DNS تأیید نشده؛ ابتدا «به‌روزرسانی DNS» را اجرا کنید."), 0
    if (zone or "").strip().lower().rstrip(".") != req.approved_zone:
        return _Refused("wrong_zone", "زون DNS با زونی که مشتری تأیید کرده یکی نیست."), 0
    name = canonical_name(record.name or "")
    if not (name == req.approved_zone or name.endswith("." + req.approved_zone)):
        return _Refused("outside_zone", "این رکورد خارج از زون تأییدشده است."), 0
    if rtype not in SCOPE_TYPES or not in_scope(req, rtype, name):
        return _Refused("out_of_scope", "این رکورد خارج از دسترسی تأییدشدهٔ مشتری است."), 0
    if operation not in ("create", "update", "delete"):
        return _Refused("operation", "عملیات نامعتبر است."), 0
    domain = StoreDomain.objects.select_related("store").get(pk=req.domain_id)
    infra = DomainInfrastructure.objects.filter(domain=domain).first()
    generation = int(infra.edge_generation) if infra else 0
    if domain.store_id != req.store_id or (req.period_id and (
        req.period.current_domain_id != domain.pk or req.period.store_id != req.store_id
    )):
        return _Refused("stale_period", "دورهٔ مجوز بسته شده است."), generation
    if domain.hostname.lower() != req.hostname.lower() or domain.retired_at is not None or domain.released_at is not None:
        return _Refused("domain_changed", "دامنه تغییر کرده یا بازنشسته شده است."), generation
    if domain.store.status != Store.Status.ACTIVE:
        return _Refused("store_inactive", "فروشگاه فعال نیست."), generation
    if infra is not None and infra.suspended_at is not None and infra.suspension_reason == "disconnected":
        return _Refused("domain_disconnected", "این دامنه قطع شده است؛ تغییری مجاز نیست."), generation
    if operation == "delete":
        created = {w.get("record_id") for w in (req.completion_evidence or {}).get("writes", []) if w.get("operation") == "create"}
        if not record.record_id or record.record_id not in created:
            return _Refused("delete_not_created_here", "حذف فقط برای رکوردی مجاز است که همین درخواست ساخته است."), generation
        return None, generation
    if rollback_of_key:
        if operation != "update":
            return _Refused("invalid_rollback", "بازگردانی با کلید عملیات فقط برای update مجاز است."), generation
        journal = list((req.completion_evidence or {}).get("journal", []))
        orig = next((e for e in journal if e.get("idempotency_key") == rollback_of_key), None)
        if orig is None or orig.get("status") != "committed" or orig.get("operation") != "update":
            return _Refused("rollback_source_missing", "عملیات اصلیِ قابل بازگردانی یافت نشد."), generation
        orig_before = orig.get("before") or {}
        orig_after = orig.get("expected_after") or {}
        prev_fp = _record_fingerprint(previous)
        target_fp = _record_fingerprint(record)
        if not prev_fp or not target_fp or prev_fp.get("comment") != orig_after.get("comment") or prev_fp.get("value_sha256") != orig_after.get("value_sha256") or prev_fp.get("record_id") != orig_after.get("record_id") or prev_fp.get("ttl") != orig_after.get("ttl") or prev_fp.get("proxied") != orig_after.get("proxied"):
            return _Refused("rollback_live_mismatch", "رکورد فعلی با نتیجهٔ ثبت‌شدهٔ عملیات اصلی مطابقت ندارد (تغییر مستقل)."), generation
        if target_fp.get("comment") != orig_before.get("comment") or target_fp.get("value_sha256") != orig_before.get("value_sha256") or target_fp.get("record_id") != orig_before.get("record_id") or target_fp.get("ttl") != orig_before.get("ttl") or target_fp.get("proxied") != orig_before.get("proxied"):
            return _Refused("rollback_target_mismatch", "مقدار بازگردانی با وضعیت قبلیِ ثبت‌شده مطابقت ندارد."), generation
        return None, generation
    value = canonical_value(rtype, record.value or "")
    if value not in expected_values(domain).get(rtype, set()):
        return _Refused("value_not_expected", "مقدار رکورد همان مقداری نیست که راستیسی برای این دامنه انتظار دارد."), generation
    return None, generation


@contextmanager
def guarded_write(req: Req, actor, operation: str, record, previous=None, *, zone: str, now=None, plan_hash: str = "", rollback_of_key: str = "", replacement_provider=None, journal_provider=None):
    """Authorize and durably journal ONE provider write WITHOUT holding a DB transaction or row lock across external HTTP I/O.

    Phase 1 (short DB transaction): re-reads and locks the request row, evaluates every authorization condition, and persists a
    credential-free ``in_flight`` journal entry (idempotency key, generation, before/expected_after fingerprints including TTL/proxied).
    Phase 2 (no DB lock): yields ``written`` so the adapter performs the external HTTP request.
    Phase 3 (short DB transaction): marks the journal entry ``committed`` (and appends to ``writes`` + audits) on success, or marks it
    ``failed``/``ambiguous`` on exception so crash/timeout ambiguity is never silently ignored."""
    now = now or timezone.now()
    rtype = (record.type or "").strip().upper()
    name = canonical_name(record.name or "")
    before_fp = _record_fingerprint(previous)
    after_fp = _record_fingerprint(record)
    idempotency_key = ""
    if not req.domain_id or not StoreDomain.objects.filter(pk=req.domain_id, store_id=req.store_id).exists():
        raise ScopeViolation("دورهٔ مجوز بسته شده است.")
    try:
        # Phase 1: short atomic check + durable in_flight journal write (lock released before external I/O)
        with transaction.atomic():
            registry = history.lock_id(req.domain_id)
            if not registry:
                raise _Refused("stale_period", "دورهٔ مجوز بسته شده است.")
            domain = StoreDomain.objects.select_for_update(of=("self",)).get(pk=req.domain_id)
            DomainInfrastructure.objects.select_for_update().filter(domain=domain).first()
            locked = Req.objects.select_for_update(of=("self",)).select_related("store").get(pk=req.pk)
            if locked.domain_id != domain.pk or locked.store_id != domain.store_id:
                raise _Refused("stale_period", "دورهٔ مجوز بسته شده است.")
            period = history.current(domain, registry)
            if locked.period_id and locked.period_id != period.pk:
                raise _Refused("stale_period", "دورهٔ مجوز بسته شده است.")
            if not locked.period_id:
                locked.period = period
                locked.save(update_fields=["period"])
            refusal, generation = _evaluate_write(locked, actor, operation, record, zone, now, previous=previous, rollback_of_key=rollback_of_key)
            if refusal is not None:
                raise refusal
            if replacement_provider and not approved_replacement(locked, replacement_provider, plan_hash, generation):
                raise _Refused("approval_changed", "تأیید مالک تغییر کرده است.")
            key_material = f"{locked.pk}|{operation}|{rtype}|{name}|{after_fp['value_sha256']}|{record.record_id}|{plan_hash}|{generation}"
            idempotency_key = hashlib.sha256(key_material.encode("utf-8")).hexdigest()[:24]
            evidence = dict(locked.completion_evidence or {})
            journal = list(evidence.get("journal", []))
            for existing in journal:
                if existing.get("idempotency_key") == idempotency_key:
                    ex_status = existing.get("status")
                    if ex_status in UNRESOLVED_JOURNAL_STATUSES:
                        raise _Refused("unresolved_duplicate", "این تغییر هنوز در حال بررسی است؛ تا تعیین تکلیف، تکرار مجاز نیست.")
                    if ex_status == "committed":
                        raise _Refused("already_committed", "این تغییر پیش‌تر با موفقیت ثبت شده است.")
            # Block ANY new mutation for this domain while an unresolved write exists on ANY request (even different plan/generation/request)
            if operation != "delete":
                domain_obj = StoreDomain.objects.get(pk=locked.domain_id)
                if has_unresolved_writes_for_domain(domain_obj):
                    raise _Refused("domain_has_unresolved_write", "تغییر نامشخصی برای این دامنه در حال بررسی است؛ ابتدا آن را تطبیق دهید.")
            attempt_id = uuid.uuid4().hex
            journal.append({
                "store_id": locked.store_id, "domain_id": locked.domain_id,
                "ownership_period_id": locked.period_id,
                "ownership_generation": locked.period.generation if locked.period_id else None,
                "hostname": locked.hostname,
                "idempotency_key": idempotency_key,
                "operation": operation,
                "type": rtype,
                "name": name,
                "zone": (zone or "").strip().lower().rstrip("."),
                "generation": generation,
                "plan_hash": plan_hash,
                "before": before_fp,
                "expected_after": after_fp,
                "provider_record_id": str(record.record_id or ""),
                "status": "in_flight",
                "attempt_id": attempt_id,
                "provider": journal_provider or replacement_provider,
                "started_at": now.isoformat(),
                "lease_expires_at": (now + timedelta(seconds=IN_FLIGHT_LEASE_SECONDS)).isoformat(),
                "is_rollback": bool(rollback_of_key),
                "rollback_of_key": rollback_of_key,
            })
            evidence["journal"] = _trim_journal(journal)
            locked.completion_evidence = evidence
            locked.save(update_fields=["completion_evidence", "updated_at"])
    except _Refused as refused:
        _audit(req, actor, "write_refused", reason=refused.reason, record_type=str(record.type)[:8])
        raise ScopeViolation(refused.message) from None

    # Phase 2: external HTTP I/O runs OUTSIDE any DB transaction or row lock
    written: dict = {}
    try:
        yield written
    except BaseException as exc:
        # Phase 3a: record failed vs ambiguous outcome durably
        is_definitive_failure = isinstance(exc, AdapterError) and exc.category in ("authorization", "validation", "conflict", "not_found")
        outcome_status = "failed" if is_definitive_failure else "ambiguous"
        with transaction.atomic():
            history.lock_id(req.domain_id)
            StoreDomain.objects.select_for_update(of=("self",)).get(pk=req.domain_id)
            locked = Req.objects.select_for_update(of=("self",)).select_related("store").get(pk=req.pk)
            evidence = dict(locked.completion_evidence or {})
            journal = list(evidence.get("journal", []))
            updated = False
            for entry in reversed(journal):
                if entry.get("attempt_id") == attempt_id and entry.get("idempotency_key") == idempotency_key and entry.get("status") == "in_flight":
                    entry["status"] = outcome_status
                    entry["error_type"] = type(exc).__name__
                    entry["finished_at"] = timezone.now().isoformat()
                    updated = True
                    break
            if updated:
                evidence["journal"] = _trim_journal(journal)
                locked.completion_evidence = evidence
                locked.save(update_fields=["completion_evidence", "updated_at"])
                _finalize_pending_cancellation_if_clear(locked, evidence, journal, actor=actor)
                _audit(locked, actor, "provider_write_failed", operation=operation, record_type=rtype, outcome=outcome_status)
            else:
                _audit(locked, actor, "provider_write_late_ignored", operation=operation, record_type=rtype, outcome=outcome_status)
        raise

    # Phase 3b: record committed write durably
    record_id = str(written.get("record_id") or record.record_id or "")
    finished_at = timezone.now().isoformat()
    with transaction.atomic():
        history.lock_id(req.domain_id)
        domain_obj = StoreDomain.objects.select_for_update(of=("self",)).select_related("store").get(pk=req.domain_id)
        infra_obj = DomainInfrastructure.objects.select_for_update().filter(domain=domain_obj).first()
        cur_gen = int(infra_obj.edge_generation) if infra_obj is not None else 0
        locked = Req.objects.select_for_update(of=("self",)).select_related("store").get(pk=req.pk)
        evidence = dict(locked.completion_evidence or {})
        journal = list(evidence.get("journal", []))
        domain_invalid = (
            locked.domain_id != domain_obj.pk or locked.store_id != domain_obj.store_id
            or locked.period_id != period.pk or period.generation != registry.generation
            or domain_obj.retired_at is not None
            or domain_obj.released_at is not None
            or domain_obj.store.status != Store.Status.ACTIVE
            or (infra_obj is not None and infra_obj.suspended_at is not None and infra_obj.suspension_reason == "disconnected")
        )
        req_closed = locked.status not in (S.ASSIGNED, S.IN_PROGRESS, S.AWAITING_CUSTOMER)
        gen_changed = cur_gen != generation
        transitioned = False
        stale_marked = False
        for entry in reversed(journal):
            if entry.get("attempt_id") == attempt_id and entry.get("idempotency_key") == idempotency_key and entry.get("status") == "in_flight":
                entry["provider_record_id"] = record_id
                entry["finished_at"] = finished_at
                if req_closed or domain_invalid or gen_changed:
                    entry["status"] = "ambiguous"
                    entry["stale_completion_reason"] = (
                        "request_closed" if req_closed else ("domain_invalid" if domain_invalid else "generation_changed")
                    )
                    stale_marked = True
                else:
                    entry["status"] = "committed"
                    transitioned = True
                break
        evidence["journal"] = _trim_journal(journal)
        if transitioned:
            writes = list(evidence.get("writes", []))
            writes.append({
                "operation": operation,
                "type": rtype,
                "name": name,
                "record_id": record_id,
                "at": now.isoformat(),
                **({"rollback_of_key": rollback_of_key} if rollback_of_key else {}),
            })
            evidence["writes"] = writes
        locked.completion_evidence = evidence
        locked.save(update_fields=["completion_evidence", "updated_at"])
        # Finalize pending cancellation once no in_flight writes remain
        _finalize_pending_cancellation_if_clear(locked, evidence, journal, actor=actor)
        audit_evt = "provider_write" if transitioned else ("provider_write_stale_ambiguous" if stale_marked else "provider_write_late_ignored")
        _audit(locked, actor, audit_evt, operation=operation, record_type=rtype)


# --- external access -------------------------------------------------------------------------------------------------------
@transaction.atomic
def mark_external_access_in_use(req: Req, actor, *, now=None) -> Req:
    """The specialist declares that an external access of the customer (delegated user, scoped token, shared screen) is being used. From
    then on, closing the request leaves the access marked «revocation required» until the customer confirms they removed it."""
    now = now or timezone.now()
    locked = _lock_active(req, now)
    _require_acting(locked, actor)
    if locked.external_access == EA.NOT_USED:
        locked.external_access, locked.external_access_updated_at = EA.IN_USE, now
        locked.save(update_fields=["external_access", "external_access_updated_at", "updated_at"])
        _audit(locked, actor, "external_access_in_use")
    return locked


@transaction.atomic
def confirm_external_access_revoked(req: Req, actor, *, now=None) -> Req:
    """The CUSTOMER states that they removed the external access. This is an attestation (RastiSi cannot see inside their provider account);
    it is recorded as such and is only possible after the request has ended."""
    now = now or timezone.now()
    if not history.lock_id(req.domain_id):
        raise AssistError("رزرو قبلی بسته شده است.")
    StoreDomain.objects.select_for_update(of=("self",)).get(pk=req.domain_id)
    locked = Req.objects.select_for_update(of=("self",)).select_related("store").get(pk=req.pk)
    if locked.status in Req.ACTIVE_STATUSES:
        raise AssistError("ابتدا درخواست باید پایان یابد؛ سپس لغو دسترسی را تأیید کنید.")
    if locked.external_access != EA.REVOCATION_REQUIRED:
        raise AssistError("برای این درخواست لغو دسترسی بیرونی لازم نیست.")
    locked.external_access, locked.external_access_updated_at = EA.REVOKED_CONFIRMED, now
    locked.save(update_fields=["external_access", "external_access_updated_at", "updated_at"])
    _say(locked, Role.SYSTEM, None, "لغو دسترسی بیرونی به اظهار خودِ شما ثبت شد (راستیسی نمی‌تواند داخل حساب DNS شما را ببیند).")
    _audit(locked, actor, "external_access_revoked_by_customer", attested=True)
    return locked


def pending_revocations():
    """Closed requests whose external access is not confirmed removed: shown to operators (they follow up with the customer)."""
    return Req.objects.filter(external_access=EA.REVOCATION_REQUIRED).select_related("store", "domain").order_by("closed_at")


# --- instructions to the customer ------------------------------------------------------------------------------------------
@transaction.atomic
def send_instructions(req: Req, actor, *, now=None) -> Req:
    """Post the exact records the customer must create (derived from stored state, never typed by the specialist) into the conversation the
    customer opened. Possible only inside an active, unexpired request, by its specialist or a supervisor."""
    center.require(actor, center.P_OPERATE)
    locked = _lock_active(req, now)
    _require_acting(locked, actor)
    domain = StoreDomain.objects.select_related("store").get(pk=locked.domain_id)
    lines = []
    token = guide.txt_record(domain)
    if not domain.ownership_proved and token:
        lines.append(f"TXT | نام: {token['host']} | مقدار: {token['value']}")
    routing = guide.routing_records(domain.hostname)
    if domain.routing_status != StoreDomain.RoutingStatus.CONNECTED and routing["configured"]:
        for row in routing["rows"][:3]:
            lines.append(f"{row['type']} | نام: {row['host']} | مقدار: {row['value']}")
    if not lines:
        raise AssistError("رکوردی باقی نمانده که مشتری باید بسازد.")
    body = ("لطفاً دقیقاً این رکوردها را در پنل DNS دامنه بسازید (نام و مقدار را کپی کنید؛ رمز یا توکن نفرستید):\n" + "\n".join(lines))[:1000]
    if S.AWAITING_CUSTOMER in TRANSITIONS.get(locked.status, set()):
        _move(locked, S.AWAITING_CUSTOMER)
    _say(locked, Role.SPECIALIST, actor, body)
    _audit(locked, actor, "instructions_sent", records=len(lines))
    return locked
