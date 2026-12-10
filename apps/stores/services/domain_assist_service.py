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
"""

from __future__ import annotations

import re
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.core.services.audit_service import record_audit_event
from apps.portal.services.platform_config_service import record_platform_audit_event
from apps.stores.models import DomainAssistMessage, DomainAssistRequest, Store, StoreDomain
from apps.stores.services import domain_center_service as center
from apps.stores.services import domain_guide_service as guide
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
    if locked.domain_type != StoreDomain.DomainType.CUSTOM_DOMAIN or locked.retired_at is not None:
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
            )
    except IntegrityError as exc:
        raise AssistError("برای این دامنه یک درخواست کمک در جریان است.") from exc
    _say(req, Role.SYSTEM, None, "درخواست ثبت شد. دسترسی فقط برای رکوردهای فهرست‌شده و تا ۷۲ ساعت معتبر است و هر زمان می‌توانید آن را لغو کنید.")
    _audit(req, actor, "requested", scope=[f"{s['type']}:{s['name']}" for s in req.scope])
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
    _say(locked, Role.SYSTEM, None, "درخواست لغو شد و دسترسی شما به پایان رسید.")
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


def _close(req: Req, status: str, now, note: str) -> None:
    req.status, req.closed_at, req.closure_note = status, now, note[:255]
    req.save(update_fields=["status", "closed_at", "closure_note", "updated_at"])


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
    body = _clean_text(text, limit=1000, required=True)
    _move(locked, S.AWAITING_CUSTOMER)
    _say(locked, Role.SPECIALIST, actor, body)
    _audit(locked, actor, "question_sent")
    return locked


@transaction.atomic
def complete(req: Req, actor, note: str = "", *, now=None) -> Req:
    center.require(actor, center.P_OPERATE)
    now = now or timezone.now()
    locked = _lock_active(req, now)
    closure = _clean_text(note, limit=255) or "انجام شد"
    if S.COMPLETED not in TRANSITIONS.get(locked.status, set()):
        raise AssistError("این تغییر وضعیت برای حالت فعلی درخواست مجاز نیست.")
    _close(locked, S.COMPLETED, now, closure)
    _say(locked, Role.SYSTEM, None, "کار پایان یافت و دسترسی شما به پایان رسید. وضعیت دامنه را در همین صفحه دنبال کنید.")
    _audit(locked, actor, "completed")
    return locked


@transaction.atomic
def decline(req: Req, actor, reason: str, *, now=None) -> Req:
    center.require(actor, center.P_OPERATE)
    now = now or timezone.now()
    locked = _lock_active(req, now)
    cleaned = _clean_text(reason, limit=255, required=True)
    if S.DECLINED not in TRANSITIONS.get(locked.status, set()):
        raise AssistError("این تغییر وضعیت برای حالت فعلی درخواست مجاز نیست.")
    _close(locked, S.DECLINED, now, cleaned)
    _say(locked, Role.SPECIALIST, actor, "درخواست انجام نشد: " + cleaned)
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
            _say(locked, Role.SYSTEM, None, "مهلت درخواست به پایان رسید و دسترسی شما پایان یافت. در صورت نیاز درخواست تازه‌ای ثبت کنید.")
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
    elif not center.allowed(actor, center.P_OPERATE):
        reason = "no_permission"
    elif (record_type or "").strip().upper() not in SCOPE_TYPES or not in_scope(req, record_type, name):
        reason = "out_of_scope"
    if reason:
        _audit(req, actor, "scope_refused", reason=reason, record_type=str(record_type)[:8])
        raise ScopeViolation({
            "inactive": "این درخواست فعال نیست؛ تغییری ثبت نمی‌شود.", "expired": "مهلت درخواست تمام شده است.",
            "no_permission": "شما اجازهٔ انجام این کار را ندارید.", "out_of_scope": "این رکورد خارج از دسترسی تأییدشدهٔ مشتری است.",
        }[reason])
