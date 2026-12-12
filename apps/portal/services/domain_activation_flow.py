"""The owner's final domain confirmation, shared by the owner portal and the merchant panel (U-02).

One implementation of the OTP choreography so BOTH entry points behave identically and the customer can finish the confirmation
**inside the page where the domain is managed** (the merchant panel) instead of being handed to an unrelated portal.

Security properties:
* the OTP is bound to the exact (store, domain) through ``activation_step_up_target`` and lives only in the server-side session, so a
  tampered form can neither swap the domain nor reuse an old verification;
* a successful confirmation is converted into a single-use ``DomainActivationGrant`` and the session verification is consumed;
* no caller-supplied return URL exists: each entry point returns to its own fixed page (no open redirect);
* attempt limits, expiry and rate limits are those of the existing OTP service.
"""

from dataclasses import dataclass

from apps.portal.services import step_up_service
from apps.stores.models import Store, StoreDomain
from apps.stores.services import domain_verification_service as dvs

STARTED_GRANTED, STARTED_CHALLENGE, NO_PHONE, RATE_LIMITED = "granted", "challenge", "no_phone", "rate_limited"
CONFIRMED, BAD_CODE, NO_PENDING, STALE = "confirmed", "bad_code", "no_pending", "stale"
ACTION = dvs.ACTIVATION_STEP_UP_ACTION


@dataclass
class Started:
    status: str
    grant: object = None
    message: str = ""


@dataclass
class Confirmed:
    status: str
    domain: StoreDomain | None = None
    grant: object = None


def start(request, *, store: Store, domain: StoreDomain, client_ip: str) -> Started:
    dvs._require_current_owner(request.user, store)   # refuse before any SMS is sent: only the store's current owner can confirm
    target = dvs.activation_step_up_target(store, domain)
    # The final owner confirmation is mandatory: there is no configuration under which a grant is issued without a verified OTP for exactly
    # this (store, domain). An already verified OTP of this session (not yet consumed) is the only shortcut.
    if step_up_service.is_verified(request, action=ACTION, target=target):
        return Started(STARTED_GRANTED, dvs.issue_activation_grant(request, store=store, domain=domain, actor=request.user))
    phone = getattr(getattr(request.user, "owner_profile", None), "phone", None)
    if not phone:
        return Started(NO_PHONE, message="این عملیات نیاز به شماره موبایلِ ثبت‌شده در حساب دارد.")
    try:
        step_up_service.begin_challenge(
            request, action=ACTION, target=target, phone=phone, message="کدِ تأییدِ فعال‌سازیِ دامنه‌ی اختصاصی: {code}", client_ip=client_ip,
        )
    except step_up_service.OtpRateLimitError as exc:
        return Started(RATE_LIMITED, message=str(exc))
    return Started(STARTED_CHALLENGE)


def pending_domain(request, *, store: Store) -> StoreDomain | None:
    """The domain the pending OTP was issued for (parsed from the server-side challenge, never from the request)."""
    pending = step_up_service.pending_challenge(request)
    if not pending or pending.get("action") != ACTION:
        return None
    prefix = f"{store.public_id}:"
    target = str(pending.get("target", ""))
    if not target.startswith(prefix) or not target[len(prefix):].isdigit():
        return None
    return StoreDomain.objects.filter(pk=int(target[len(prefix):]), store=store).first()


def confirm(request, *, store: Store, code: str) -> Confirmed:
    domain = pending_domain(request, store=store)
    if domain is None:
        return Confirmed(NO_PENDING)
    if not step_up_service.confirm_challenge(request, code=code):
        return Confirmed(BAD_CODE, domain)
    try:
        grant = dvs.issue_activation_grant(request, store=store, domain=domain, actor=request.user)
    except dvs.DomainVerificationError:
        return Confirmed(STALE, domain)
    return Confirmed(CONFIRMED, domain, grant)
