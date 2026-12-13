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
* Authorization is strict and re-read from the database at the moment of every change: the actor must be the specialist the request is
  assigned to (or a supervisor: the domain_ops_admin role or the superuser); the change must be inside the zone the customer approved; the record type
  and name must be in the approved scope; the operation must be a create or update (a delete only of a record this very request created);
  and the value must be exactly one the platform expects for this domain. A write holds the request row locked, so a cancellation lands
  before a write starts or after it finishes, never in the middle of one.
* Closing a request ends RastiSi's authorization to change records. It does NOT revoke an external credential (a delegated user, a scoped
  token, a shared screen): that stays "revocation required" until the customer confirms they removed it.
"""

from __future__ import annotations

import re
from contextlib import contextmanager
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.core.services.audit_service import record_audit_event
from apps.portal.services.platform_config_service import record_platform_audit_event
from apps.stores.models import DomainAssistMessage, DomainAssistRequest, DomainInfrastructure, Store, StoreDomain
from apps.stores.services import domain_center_service as center
from apps.stores.services import domain_guide_service as guide
from apps.stores.services.connection_targets import load_connection_targets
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
    never checked (a guess from the host name is not an observation): then no provider write is possible until a DNS check has run."""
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
    record_platform_audit_event(
        actor=actor, action_code=f"platform_admin.domain_assist_{action}", object_type="DomainAssistRequest",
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


# --- merchant side --------------------------------------------------------------------------------------------------------
@transaction.atomic
def request_assist(*, domain: StoreDomain, actor, method: str, consent: bool, note: str = "", now=None) -> Req:
    """Create the request. The view enforces DOMAIN_MANAGE on the request's own store; the domain row is re-read under a lock here."""
    now = now or timezone.now()
    locked = StoreDomain.objects.select_for_update(of=("self",)).select_related("store").get(pk=domain.pk)
    if locked.domain_type != StoreDomain.DomainType.CUSTOM_DOMAIN or locked.retired_at is not None or locked.released_at is not None:
        raise AssistError("این دامنه برای درخواست کمک مناسب نیست.")
    if locked.store.status != Store.Status.ACTIVE:
        raise AssistError("فروشگاه فعال نیست.")
    if locked.is_primary and locked.verification_status == StoreDomain.VerificationStatus.VERIFIED:
        raise AssistError("این دامنه همین حالا فعال است و به کمک نیاز ندارد.")
    if method not in Req.Method.values:
        raise AssistError("روش انتخاب‌شده معتبر نیست.")
    if not consent:
        raise AssistError("برای ادامه باید دامنه و دسترسی محدود را تأیید کنید.")
    note = _clean_text(note, limit=500)
    try:
        with transaction.atomic():
            req = Req.objects.create(
                store=locked.store, domain=locked, hostname=locked.hostname, requested_by=actor if getattr(actor, "pk", None) else None,
                method=method, customer_note=note, scope=build_scope(locked), consented_at=now, expires_at=now + REQUEST_LIFETIME,
                approved_zone=approved_zone_for(locked),
            )
    except IntegrityError as exc:
        raise AssistError("برای این دامنه یک درخواست کمک در جریان است.") from exc
    _say(req, Role.SYSTEM, None, "درخواست ثبت شد. مجوز راستیسی فقط برای رکوردهای فهرست‌شده و تا ۷۲ ساعت معتبر است و هر زمان می‌توانید آن را لغو کنید.")
    _audit(req, actor, "requested", scope=[f"{s['type']}:{s['name']}" for s in req.scope], zone=req.approved_zone)
    return req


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
    """The merchant (or staff) ends the request; the authorization ends with it."""
    now = now or timezone.now()
    locked = Req.objects.select_for_update().select_related("store").get(pk=req.pk)
    if locked.status not in Req.ACTIVE_STATUSES:
        raise AssistError("این درخواست دیگر فعال نیست.")
    if not by_customer:
        center.require(actor, center.P_OPERATE)
    _close(locked, S.CANCELLED, now, "لغو توسط مشتری" if by_customer else "لغو توسط راستیسی")
    _say(locked, Role.SYSTEM, None, "درخواست لغو شد و مجوز راستیسی برای تغییر رکوردها پایان یافت. " + _revocation_notice(locked))
    _audit(locked, actor, "cancelled", by="customer" if by_customer else "staff")
    return locked


# --- staff side -----------------------------------------------------------------------------------------------------------
def _lock_active(req: Req, now=None) -> Req:
    now = now or timezone.now()
    locked = Req.objects.select_for_update().select_related("store").get(pk=req.pk)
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


def completion_evidence(req: Req, now=None) -> dict:
    """What can actually be observed about the work, from authoritative stored state (never from the specialist's say-so)."""
    now = now or timezone.now()
    domain = StoreDomain.objects.get(pk=req.domain_id)
    infra = DomainInfrastructure.objects.filter(domain=domain).first()
    writes = list((req.completion_evidence or {}).get("writes", []))
    return {
        "observed_at": now.isoformat(), "ownership_verified": domain.verification_status == StoreDomain.VerificationStatus.VERIFIED,
        "routing_connected": domain.routing_status == StoreDomain.RoutingStatus.CONNECTED,
        "tls_ready": domain.tls_status == StoreDomain.TlsStatus.READY, "last_dns_issue": infra.dns_last_issue_code if infra else "",
        "provider_writes": len(writes), "writes": writes[-20:],
    }


@transaction.atomic
def complete(req: Req, actor, note: str = "", *, evidence_override_reason: str = "", now=None) -> Req:
    """Close the request as completed. Completion is only recorded as such when the platform OBSERVES the result (ownership verified or DNS
    routing connected); otherwise the specialist must state why the request is being closed without evidence, and that is recorded."""
    center.require(actor, center.P_OPERATE)
    now = now or timezone.now()
    locked = _lock_active(req, now)
    _require_acting(locked, actor)
    closure = _clean_text(note, limit=255) or "انجام شد"
    if S.COMPLETED not in TRANSITIONS.get(locked.status, set()):
        raise AssistError("این تغییر وضعیت برای حالت فعلی درخواست مجاز نیست.")
    evidence = completion_evidence(locked, now)
    if not (evidence["ownership_verified"] or evidence["routing_connected"]):
        override = _clean_text(evidence_override_reason, limit=200)
        if len(override) < 10:
            raise AssistError("هنوز تأیید مالکیت یا اتصال DNS دیده نشده است؛ برای بستن بدون شاهد، دلیل را (دست‌کم ۱۰ نویسه) بنویسید.")
        evidence["closed_without_evidence"] = override
    locked.completion_evidence = {**(locked.completion_evidence or {}), **evidence}
    locked.save(update_fields=["completion_evidence", "updated_at"])
    _close(locked, S.COMPLETED, now, closure)
    _say(locked, Role.SYSTEM, None, "کار پایان یافت و مجوز راستیسی برای تغییر رکوردها پایان یافت. " + _revocation_notice(locked) + " وضعیت دامنه را در همین صفحه دنبال کنید.")
    _audit(locked, actor, "completed", ownership_verified=evidence["ownership_verified"], routing_connected=evidence["routing_connected"],
           without_evidence="closed_without_evidence" in evidence, external_access=locked.external_access)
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


def expire_due(*, now=None) -> int:
    """Close every active request whose time is up (cron tick). Idempotent; the authorization ends at ``expires_at`` regardless."""
    now = now or timezone.now()
    count = 0
    for pk in list(Req.objects.filter(status__in=Req.ACTIVE_STATUSES, expires_at__lte=now).values_list("pk", flat=True)):
        with transaction.atomic():
            locked = Req.objects.select_for_update().select_related("store").filter(pk=pk, status__in=Req.ACTIVE_STATUSES).first()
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
    if req.status not in (S.ASSIGNED, S.IN_PROGRESS, S.AWAITING_CUSTOMER):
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


def expected_values(domain: StoreDomain) -> dict:
    """The only values the platform may ask a customer's DNS to hold for this domain, by record type (lower-cased for comparison)."""
    token = guide.txt_record(domain)
    targets = load_connection_targets()
    return {
        "TXT": {token["value"].lower()} if token else set(),
        "A": {v.lower() for v in targets.a_targets}, "AAAA": {v.lower() for v in targets.aaaa_targets},
        "CNAME": {targets.cname_target.lower().rstrip(".")} if targets.cname_target else set(),
    }


def _evaluate_write(req: Req, actor, operation: str, record, zone: str, now) -> _Refused | None:
    """Every condition of a provider write, checked against the row exactly as it is NOW. ``None`` means allowed."""
    rtype = (record.type or "").strip().upper()
    if req.status not in (S.ASSIGNED, S.IN_PROGRESS, S.AWAITING_CUSTOMER):
        return _Refused("inactive", "این درخواست فعال نیست؛ تغییری ثبت نمی‌شود.")
    if req.expires_at <= now:
        return _Refused("expired", "مهلت درخواست تمام شده است.")
    if req.assigned_to_id is None or not _acts_for(req, actor):
        return _Refused("not_assigned", "فقط کارشناسِ سپرده‌شده به این درخواست (یا سرپرست) می‌تواند تغییر ثبت کند.")
    if not req.approved_zone:
        return _Refused("zone_unconfirmed", "زون DNS دامنه هنوز با یک بررسی DNS تأیید نشده؛ ابتدا «به‌روزرسانی DNS» را اجرا کنید.")
    if (zone or "").strip().lower().rstrip(".") != req.approved_zone:
        return _Refused("wrong_zone", "زون DNS با زونی که مشتری تأیید کرده یکی نیست.")
    name = (record.name or "").strip().lower().rstrip(".")
    if not (name == req.approved_zone or name.endswith("." + req.approved_zone)):
        return _Refused("outside_zone", "این رکورد خارج از زون تأییدشده است.")
    if rtype not in SCOPE_TYPES or not in_scope(req, rtype, name):
        return _Refused("out_of_scope", "این رکورد خارج از دسترسی تأییدشدهٔ مشتری است.")
    if operation not in ("create", "update", "delete"):
        return _Refused("operation", "عملیات نامعتبر است.")
    if operation == "delete":
        created = {w.get("record_id") for w in (req.completion_evidence or {}).get("writes", []) if w.get("operation") == "create"}
        if not record.record_id or record.record_id not in created:
            return _Refused("delete_not_created_here", "حذف فقط برای رکوردی مجاز است که همین درخواست ساخته است.")
        return None
    domain = StoreDomain.objects.get(pk=req.domain_id)
    if domain.hostname.lower() != req.hostname.lower() or domain.retired_at is not None:
        return _Refused("domain_changed", "دامنه تغییر کرده یا بازنشسته شده است.")
    value = (record.value or "").strip().lower()
    value = value.rstrip(".") if rtype == "CNAME" else value
    if value not in expected_values(domain).get(rtype, set()):
        return _Refused("value_not_expected", "مقدار رکورد همان مقداری نیست که راستیسی برای این دامنه انتظار دارد.")
    return None


@contextmanager
def guarded_write(req: Req, actor, operation: str, record, previous=None, *, zone: str, now=None):
    """Hold the request row locked for the duration of ONE provider write, after re-checking everything against the database.

    A cancellation (or the expiry sweep) takes the same lock, so it lands before the write starts or after it finishes, never in the
    middle. Usage by an adapter: ``with guarded_write(...) as written: <call the provider>; written["record_id"] = <provider id>``. A block
    that finishes records the write as completion evidence (operation, type, name, provider record id: never a value); a block that raises
    records nothing. A refusal is audited durably (outside the transaction) and raised as ``ScopeViolation``."""
    now = now or timezone.now()
    refusal = None
    try:
        with transaction.atomic():
            locked = Req.objects.select_for_update(of=("self",)).select_related("store").get(pk=req.pk)   # only this request's row, never the store's
            refusal = _evaluate_write(locked, actor, operation, record, zone, now)
            if refusal is not None:
                raise refusal
            written: dict = {}
            yield written
            evidence = dict(locked.completion_evidence or {})
            writes = list(evidence.get("writes", []))[-49:]
            writes.append({
                "operation": operation, "type": record.type.upper(), "name": record.name.lower().rstrip("."),
                "record_id": str(written.get("record_id") or record.record_id or ""), "at": now.isoformat(),
            })
            evidence["writes"] = writes
            locked.completion_evidence = evidence
            locked.save(update_fields=["completion_evidence", "updated_at"])
            _audit(locked, actor, "provider_write", operation=operation, record_type=record.type.upper())
    except _Refused as refused:
        _audit(req, actor, "write_refused", reason=refused.reason, record_type=str(record.type)[:8])
        raise ScopeViolation(refused.message) from None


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
    locked = Req.objects.select_for_update().select_related("store").get(pk=req.pk)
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
    if domain.verification_status != StoreDomain.VerificationStatus.VERIFIED and token:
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
