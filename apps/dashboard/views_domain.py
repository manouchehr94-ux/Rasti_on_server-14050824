"""Custom-domain actions INSIDE the seller panel (this store's own admin host) — the seller no longer has to leave the panel to start
connecting a domain.

No new domain logic lives here: every action calls the ONE domain service (``domain_verification_service``) that the owner portal
calls, behind the same canonical permission (``DOMAIN_MANAGE``), tenant scoping (the Store comes from the request host, the domain from
THAT Store), audit logging and anti-takeover rules (a hostname can belong to one Store only). Activation as the shop's main address
stays behind the Step-Up confirmation of the owner portal — the single place the seller is handed over, and it is said so on the page."""

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_GET, require_POST

from apps.core.services.audit_service import record_audit_event
from apps.core.services.rate_limit import RateLimitExceeded, RateLimitUnavailable, enforce_rate_limit
from apps.stores.models import StoreDomain
from apps.stores.resolution import resolve_store_for_service
from apps.stores.authorization import DOMAIN_MANAGE
from apps.stores.services import dns_simulation, ownership_lookup
from apps.stores.services import domain_verification_service as dvs
from apps.stores.services.domain_typo_service import suggest_domain_typo
from apps.stores.hostnames import normalize_hostname
from django.core.exceptions import ValidationError

from .decorators import permission_required, staff_required

DOMAIN_PAGE = "/admin-portal/settings/?section=domain"


#: DNS / HTTPS look-ups are made on every «check status»: bounded per Store+domain so a seller (or a stuck page) cannot hammer resolvers
_CHECK_RATE_LIMIT = {"max_attempts": 8, "window_seconds": 60}


def _check_allowed(request, store, domain) -> bool:
    """False (with a message) when this domain was checked too often in the last minute."""
    try:
        enforce_rate_limit("domain.check", f"{store.public_id}:{domain.pk}", **_CHECK_RATE_LIMIT)
    except RateLimitExceeded:
        messages.warning(request, "بررسی‌ها پشت‌سرهم انجام شد؛ یک دقیقه صبر کنید و دوباره بزنید.")
        return False
    except RateLimitUnavailable as exc:
        messages.error(request, str(exc))
        return False
    return True


def _custom_domain_or_404(store, domain_id) -> StoreDomain:
    domain = StoreDomain.objects.filter(
        pk=domain_id, store=store, domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN, retired_at__isnull=True, released_at__isnull=True,
    ).first()
    if domain is None:
        raise Http404("domain not found")
    return domain


@require_POST
@staff_required
@permission_required(DOMAIN_MANAGE)
def settings_domain_add(request):
    store = resolve_store_for_service(request)
    hostname = (request.POST.get("hostname") or "").strip()
    try:
        dvs.request_custom_domain(store=store, hostname=hostname, actor=request.user)
    except dvs.DomainVerificationError as exc:
        messages.error(request, str(exc))
        return redirect(DOMAIN_PAGE)
    domain = StoreDomain.objects.filter(store=store, hostname=normalize_hostname(hostname), retired_at__isnull=True, released_at__isnull=True).first()
    try:
        if domain is not None:
            dvs.begin_dns_verification(domain=domain, actor=request.user)     # only generates the record: no network call, nothing activated
    except dvs.DomainVerificationError:
        domain = None
    if domain is not None:
        messages.success(request, "دامنه ثبت شد و رکوردِ تأییدِ مالکیت آماده است؛ آن را در پنلِ DNSِ دامنه‌تان اضافه کنید و «بررسی وضعیت» را بزنید.")
    else:
        messages.success(request, "دامنه ثبت شد؛ مرحلهٔ بعد تأییدِ مالکیت است — «شروع تأیید مالکیت» را بزنید.")
    try:
        suggestion = suggest_domain_typo(store=store, hostname=normalize_hostname(hostname))
    except ValidationError:
        suggestion = None
    if suggestion:
        messages.warning(request, f"⚠️ این دامنه شبیهِ «{suggestion}» به نظر می‌رسد — اگر اشتباهِ تایپی بوده، دامنهٔ درست را جداگانه اضافه کنید.")
    return redirect(DOMAIN_PAGE)


@require_POST
@staff_required
@permission_required(DOMAIN_MANAGE)
def settings_domain_begin(request, domain_id):
    store = resolve_store_for_service(request)
    domain = _custom_domain_or_404(store, domain_id)
    try:
        dvs.begin_dns_verification(domain=domain, actor=request.user)
    except dvs.DomainVerificationError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "رکورد TXT آماده شد؛ آن را در پنلِ DNSِ دامنه‌تان اضافه کنید و بعد «بررسی مجدد» را بزنید.")
    return redirect(DOMAIN_PAGE)


@require_POST
@staff_required
@permission_required(DOMAIN_MANAGE)
def settings_domain_check(request, domain_id):
    store = resolve_store_for_service(request)
    domain = _custom_domain_or_404(store, domain_id)
    if not _check_allowed(request, store, domain):
        return redirect(DOMAIN_PAGE)
    ownership_lookup.pop_last()
    try:
        verified = dvs.check_dns_verification(domain=domain, actor=request.user)
    except dvs.DomainVerificationError as exc:
        messages.error(request, str(exc))
    else:
        lookup = ownership_lookup.pop_last()
        prefix = dns_simulation.SIMULATION_PREFIX if lookup is not None and lookup.simulated else ""
        if verified:
            messages.success(request, prefix + "مالکیتِ دامنه تأیید شد؛ حالا رکوردهای اتصال (A یا CNAME) را ثبت کنید.")
        else:
            messages.warning(request, ownership_lookup.describe_failure(lookup))
    return redirect(DOMAIN_PAGE)


@require_POST
@staff_required
@permission_required(DOMAIN_MANAGE)
def settings_domain_readiness(request, domain_id):
    store = resolve_store_for_service(request)
    domain = _custom_domain_or_404(store, domain_id)
    if not _check_allowed(request, store, domain):
        return redirect(DOMAIN_PAGE)
    try:
        result = dvs.refresh_custom_domain_readiness(domain=domain, actor=request.user)
    except dvs.DomainVerificationError as exc:
        messages.error(request, str(exc))
        return redirect(DOMAIN_PAGE)
    if not result.routing.configured:
        messages.warning(request, "مقصدِ اتصالِ دامنه‌های اختصاصی هنوز توسطِ راستی‌سی تنظیم نشده؛ تا آن زمان فعال‌سازی ممکن نیست.")
    elif not result.routing.connected:
        messages.warning(request, f"رکوردهای A/CNAME دامنهٔ «{domain.hostname}» هنوز به راستی‌سی نرسیده‌اند؛ پس از ثبت، کمی صبر کنید و دوباره بررسی کنید.")
    elif result.tls and result.tls.reachable:
        messages.success(request, f"DNS و HTTPS دامنهٔ «{domain.hostname}» آماده است؛ فقط فعال‌سازیِ نهایی (با تأییدِ دوباره) مانده است.")
    else:
        messages.warning(request, f"DNS دامنهٔ «{domain.hostname}» متصل است و راستی‌سی در حال آماده‌سازیِ HTTPS است؛ چند دقیقه بعد دوباره بررسی کنید.")
    return redirect(DOMAIN_PAGE)


#: what the seller is told after ONE «check status» press (level, text)
_ADVANCE_MESSAGES = {
    "txt_issued": (messages.SUCCESS, "رکوردِ تأییدِ مالکیت ساخته شد؛ آن را در پنلِ DNSِ دامنه‌تان اضافه کنید و دوباره «بررسی وضعیت» را بزنید."),
    # each of these is said ONLY when that is what the check really found; ``DomainAdvanceResult.simulated`` adds the preview prefix
    "txt_missing": (messages.WARNING, ownership_lookup.TXT_RESULT_TEXT[ownership_lookup.TXT_MISSING]),
    "txt_wrong_value": (messages.WARNING, ownership_lookup.TXT_RESULT_TEXT[ownership_lookup.TXT_WRONG_VALUE]),
    "txt_pending": (messages.INFO, ownership_lookup.TXT_RESULT_TEXT[ownership_lookup.TXT_PENDING]),
    "txt_unavailable": (messages.WARNING, ownership_lookup.TXT_RESULT_TEXT[ownership_lookup.TXT_UNAVAILABLE]),
    "routing_unconfigured": (messages.INFO, "مقصدِ اتصالِ دامنه‌های اختصاصی هنوز توسطِ راستی‌سی تنظیم نشده؛ تا آن زمان ادامهٔ مسیر ممکن نیست و کاری از شما برنمی‌آید."),
    "routing_pending": (messages.WARNING, "رکوردِ اتصال هنوز به راستی‌سی نرسیده است؛ پس از ثبتِ رکورد کمی صبر کنید و دوباره بررسی کنید."),
    "tls_pending": (messages.INFO, "DNS متصل است و راستی‌سی در حال آماده‌سازیِ HTTPS است؛ چند دقیقه بعد دوباره بررسی کنید. فعلاً نیازی به انجام کاری از طرف شما نیست."),
    "ready": (messages.SUCCESS, "DNS و HTTPS آماده است؛ فقط تأییدِ نهایی (با کدِ پیامکی) مانده است."),
    "active": (messages.INFO, "این دامنه همین حالا آدرسِ اصلیِ فروشگاه است."),
}


@require_GET
@staff_required
@permission_required(DOMAIN_MANAGE)
def settings_domain_status(request, domain_id):
    """Silent status poll for the wizard: reads the database only (no DNS lookup, no edge access), tenant-scoped, never cached."""
    from apps.dashboard.services import domain_wizard_service

    store = resolve_store_for_service(request)
    domain = _custom_domain_or_404(store, domain_id)
    response = JsonResponse(domain_wizard_service.status_payload(domain))
    response["Cache-Control"] = "no-store, private"
    return response


@require_POST
@staff_required
@permission_required(DOMAIN_MANAGE)
def settings_domain_refresh(request, domain_id):
    """THE one «check status» button: issues the ownership record, verifies it, checks DNS and HTTPS — whatever the domain's current state
    needs next (``domain_verification_service.advance_domain_connection``). Activation is never done here (owner-level Step-Up)."""
    store = resolve_store_for_service(request)
    domain = _custom_domain_or_404(store, domain_id)
    wants_json = request.headers.get("x-requested-with") == "fetch"
    if not _check_allowed(request, store, domain):
        return JsonResponse({"ok": False, "reason": "rate_limited"}, status=429) if wants_json else redirect(DOMAIN_PAGE)
    try:
        result = dvs.advance_domain_connection(domain=domain, actor=request.user)
    except dvs.DomainVerificationError as exc:
        messages.error(request, str(exc))
        return JsonResponse({"ok": False, "reason": "error"}, status=400) if wants_json else redirect(DOMAIN_PAGE)
    level, text = _ADVANCE_MESSAGES[result.outcome]
    if result.ownership_just_verified:
        text = "مالکیتِ دامنه تأیید شد. " + text
    if result.simulated:
        text = dns_simulation.SIMULATION_PREFIX + text
    # the page's own background re-check stays silent unless something actually moved forward (no message spam every few seconds)
    if not wants_json or result.ownership_just_verified or result.outcome == "ready":
        messages.add_message(request, level, text)
    return JsonResponse({"ok": True, "outcome": result.outcome}) if wants_json else redirect(DOMAIN_PAGE)


# ---------------------------------------------------------------------------------------------------------------------------
# Final owner confirmation INSIDE the merchant panel (U-02): the OTP, its failure and its success all stay on this page
# ---------------------------------------------------------------------------------------------------------------------------
def _require_store_owner(request, store):
    """Final activation is the OWNER's act (not any member with DOMAIN_MANAGE)."""
    from apps.stores.authorization import get_active_membership
    from apps.stores.models import StoreMembership

    membership = get_active_membership(request.user, store)
    if membership is None or membership.role != StoreMembership.Role.OWNER:
        raise PermissionDenied("owner confirmation required")


@require_POST
@staff_required
@permission_required(DOMAIN_MANAGE)
def settings_domain_activate(request, domain_id):
    from apps.core.services.client_ip import get_client_ip_bucket
    from apps.portal.services import domain_activation_flow as flow

    store = resolve_store_for_service(request)
    _require_store_owner(request, store)
    domain = _custom_domain_or_404(store, domain_id)
    try:
        started = flow.start(request, store=store, domain=domain, client_ip=get_client_ip_bucket(request))
    except dvs.DomainVerificationError as exc:
        messages.error(request, str(exc))
        return redirect(DOMAIN_PAGE)
    if started.status in (flow.NO_PHONE, flow.RATE_LIMITED):
        messages.error(request, started.message)
        return redirect(DOMAIN_PAGE)
    if started.status == flow.STARTED_CHALLENGE:
        messages.info(request, "کدِ تأیید به موبایلِ ثبت‌شده‌ی حساب شما پیامک شد.")
        return redirect("dashboard:settings-domain-activate-confirm")
    return _finish_activation(request, store, domain, started.grant)


def _finish_activation(request, store, domain, grant):
    try:
        dvs.activate_custom_domain(store=store, domain=domain, actor=request.user, grant=grant)
    except dvs.DomainVerificationError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "دامنه‌ی اختصاصی اکنون آدرسِ اصلیِ فروشگاه است.")
    return redirect(DOMAIN_PAGE)


@staff_required
@permission_required(DOMAIN_MANAGE)
def settings_domain_activate_confirm(request):
    from django.shortcuts import render

    from apps.portal.services import domain_activation_flow as flow

    store = resolve_store_for_service(request)
    _require_store_owner(request, store)
    domain = flow.pending_domain(request, store=store)
    if domain is None:
        return redirect(DOMAIN_PAGE)
    if request.method == "POST":
        outcome = flow.confirm(request, store=store, code=request.POST.get("code", ""))
        if outcome.status == flow.CONFIRMED:
            return _finish_activation(request, store, outcome.domain, outcome.grant)
        if outcome.status in (flow.STALE, flow.NO_PENDING):
            messages.error(request, "درخواستِ فعال‌سازی معتبر نیست؛ دوباره از صفحه‌ی دامنه شروع کنید.")
            return redirect(DOMAIN_PAGE)
        messages.error(request, "کدِ واردشده نادرست یا منقضی است.")
    return render(request, "dashboard/domain_activate_confirm.html", {"domain": domain, "cancel_url": DOMAIN_PAGE})


# ---------------------------------------------------------------------------------------------------------------------------
# «Let RastiSi connect my domain for me» (Phase 6): a scoped, expiring request. No credential is ever accepted or stored.
# ---------------------------------------------------------------------------------------------------------------------------
_ASSIST_RATE_LIMIT = {"max_attempts": 10, "window_seconds": 3600}


def _assist_allowed(request, store, domain) -> bool:
    try:
        enforce_rate_limit("domain.assist", f"{store.public_id}:{domain.pk}", **_ASSIST_RATE_LIMIT)
    except RateLimitExceeded:
        messages.warning(request, "درخواست‌ها پشت‌سرهم ثبت شد؛ کمی بعد دوباره تلاش کنید.")
        return False
    except RateLimitUnavailable as exc:
        messages.error(request, str(exc))
        return False
    return True


@require_POST
@staff_required
@permission_required(DOMAIN_MANAGE)
def settings_domain_assist(request, domain_id):
    from apps.stores.services import domain_assist_service as assist

    store = resolve_store_for_service(request)
    domain = _custom_domain_or_404(store, domain_id)
    if not _assist_allowed(request, store, domain):
        return redirect(DOMAIN_PAGE)
    try:
        assist.request_assist(
            domain=domain, actor=request.user, method=request.POST.get("method", ""), consent=request.POST.get("consent") == "on",
            note=request.POST.get("note", ""),
        )
    except assist.AssistError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "درخواست شما ثبت شد؛ یک کارشناس راستیسی آن را بررسی می‌کند. هر زمان بخواهید می‌توانید آن را لغو کنید.")
    return redirect(DOMAIN_PAGE)


def _active_assist_or_404(store, domain):
    from apps.stores.services import domain_assist_service as assist

    req = assist.active_request(domain)
    if req is None or req.store_id != store.pk:
        raise Http404("no active request")
    return req


@require_POST
@staff_required
@permission_required(DOMAIN_MANAGE)
def settings_domain_review(request, domain_id):
    from django.db import transaction
    from apps.stores.services import domain_assist_service as assist, domain_provider_connection as conn

    store = resolve_store_for_service(request)
    _require_store_owner(request, store)
    domain = _custom_domain_or_404(store, domain_id)
    req = _active_assist_or_404(store, domain)
    if not _assist_allowed(request, store, domain):
        return redirect(DOMAIN_PAGE)
    try:
        if request.POST.get("request_id") != str(req.pk) or request.POST.get("consent") != "on":
            raise assist.AssistError("درخواست و رضایت مالک را دوباره بررسی کنید.")
        with transaction.atomic():
            locked = assist._lock_active(req)
            if not locked.approved_zone:
                zone = assist.approved_zone_for(domain)
                if not zone or request.POST.get("zone") != zone:
                    raise assist.AssistError("زون DNS را دوباره بررسی کنید.")
                assist.confirm_approved_zone(locked, request.user, zone)
            else:
                plan = (locked.completion_evidence or {}).get("proposal") or {}
                provider = plan.get("provider")
                digest = request.POST.get("digest")
                if not digest or plan.get("hash") != digest or provider not in conn.available_for(locked):
                    raise assist.AssistError("برنامه تغییر کرده است. دوباره بررسی کنید.")
                assist.approve_replacement(locked, request.user, provider, digest)
                locked.refresh_from_db()
                binding = locked.completion_evidence["replacement_approval"]["binding"]
                if {**binding, "hash": ""} != plan.get("context"):
                    raise assist.AssistError("نسل یا دامنهٔ مجوز تغییر کرده است.")
        messages.success(request, "تأیید ثبت شد. فعال‌سازی نهایی همچنان به تأیید مالک نیاز دارد.")
    except (assist.AssistError, dvs.DomainVerificationError) as exc:
        messages.error(request, str(exc))
    return redirect(DOMAIN_PAGE)


@require_POST
@staff_required
@permission_required(DOMAIN_MANAGE)
def settings_domain_assist_message(request, domain_id):
    from apps.stores.services import domain_assist_service as assist

    store = resolve_store_for_service(request)
    domain = _custom_domain_or_404(store, domain_id)
    req = _active_assist_or_404(store, domain)
    if not _assist_allowed(request, store, domain):
        return redirect(DOMAIN_PAGE)
    try:
        assist.customer_message(req, request.user, request.POST.get("message", ""))
    except assist.AssistError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "پیام شما ثبت شد.")
    return redirect(DOMAIN_PAGE)


@require_POST
@staff_required
@permission_required(DOMAIN_MANAGE)
def settings_domain_assist_cancel(request, domain_id):
    from apps.stores.services import domain_assist_service as assist

    store = resolve_store_for_service(request)
    domain = _custom_domain_or_404(store, domain_id)
    req = _active_assist_or_404(store, domain)
    try:
        assist.cancel(req, request.user)
    except assist.AssistError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "درخواست لغو شد و مجوز راستیسی برای تغییر رکوردها پایان یافت. اگر به راستیسی دسترسی بیرونی داده‌اید، آن را خودتان در سرویس DNS لغو کنید.")
    return redirect(DOMAIN_PAGE)


@require_POST
@staff_required
@permission_required(DOMAIN_MANAGE)
def settings_domain_assist_access_revoked(request, domain_id):
    """The customer states that they removed the external access they had given (RastiSi cannot see inside their DNS account)."""
    from apps.stores.services import domain_assist_service as assist

    store = resolve_store_for_service(request)
    domain = _custom_domain_or_404(store, domain_id)
    req = assist.latest_request(domain)
    if req is None or req.store_id != store.pk:
        raise Http404("no request")
    try:
        assist.confirm_external_access_revoked(req, request.user)
    except assist.AssistError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "ثبت شد که دسترسی بیرونی را خودتان لغو کرده‌اید. سپاس.")
    return redirect(DOMAIN_PAGE)


@require_POST
@staff_required
@permission_required(DOMAIN_MANAGE)
def settings_domain_assist_recovery_consent(request, domain_id):
    """Owner-only fresh read-only consent to reconcile ONE exact historical ambiguous DNS operation.
    Never reactivates historical write authorization."""
    from apps.stores.services import domain_assist_service as assist

    store = resolve_store_for_service(request)
    _require_store_owner(request, store)
    domain = _custom_domain_or_404(store, domain_id)
    req_id = (request.POST.get("request_id") or "").strip()
    key = (request.POST.get("key") or "").strip()
    if not req_id.isdigit():
        messages.error(request, "شناسهٔ درخواست معتبر نیست.")
        return redirect(DOMAIN_PAGE)
    req = assist.Req.objects.filter(pk=int(req_id), store=store, domain=domain).first()
    if req is None:
        raise Http404("no request")
    try:
        assist.authorize_historical_reconciliation(req, request.user, key)
    except assist.AssistError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "مجوز خواندنی تازه فقط برای تطبیق همین عملیات تاریخی ثبت شد (مجوز تغییر DNS فعال نمی‌شود).")
    return redirect(DOMAIN_PAGE)


@require_POST
@staff_required
@permission_required(DOMAIN_MANAGE)
def settings_domain_provider(request, domain_id):
    """The customer chooses (or clears) which DNS service they use, so the matching guide is shown. It selects a guide only: it is never
    treated as a fact about the domain's DNS and changes nothing else."""
    from apps.stores.models import DomainInfrastructure
    from apps.stores.services import domain_provider_guides as guides

    store = resolve_store_for_service(request)
    domain = _custom_domain_or_404(store, domain_id)
    choice = (request.POST.get("provider") or "").strip()
    if choice and choice not in guides.CHOICE_CODES:
        messages.error(request, "سرویس انتخاب‌شده معتبر نیست.")
        return redirect(DOMAIN_PAGE)
    infra, _ = DomainInfrastructure.objects.get_or_create(domain=domain)
    DomainInfrastructure.objects.filter(pk=infra.pk).update(customer_provider_code=choice)
    record_audit_event(
        store=store, actor=request.user, action_code="store.custom_domain_provider_selected", object_type="StoreDomain",
        object_id=domain.pk, object_label=domain.hostname, after={"provider": choice or "cleared"},
    )
    messages.success(request, "راهنمای سرویس انتخابی شما نمایش داده می‌شود." if choice else "انتخاب شما برداشته شد.")
    return redirect(DOMAIN_PAGE)


# ---------------------------------------------------------------------------------------------------------------------------
# Proof-based takeover of an unverified reservation held by another store (one-time TXT challenge; never activates primary)
# ---------------------------------------------------------------------------------------------------------------------------
_TAKEOVER_RATE_LIMIT = {"max_attempts": 8, "window_seconds": 60}


def _takeover_allowed(request, store) -> bool:
    try:
        enforce_rate_limit("domain.takeover", f"{store.public_id}:{request.user.pk}", **_TAKEOVER_RATE_LIMIT)
    except RateLimitExceeded:
        messages.warning(request, "درخواست‌های بازپس‌گیری پشت‌سرهم ارسال شد؛ یک دقیقه صبر کنید و دوباره تلاش کنید.")
        return False
    except RateLimitUnavailable as exc:
        messages.error(request, str(exc))
        return False
    return True


def _render_takeover_confirm(request, *, challenge, error_message: str = ""):
    response = render(
        request,
        "dashboard/domain_takeover_confirm.html",
        {
            "challenge": challenge,
            "error_message": error_message,
            "cancel_url": DOMAIN_PAGE,
        },
    )
    response["Cache-Control"] = "no-store, private"
    return response


@require_POST
@staff_required
@permission_required(DOMAIN_MANAGE)
def settings_domain_takeover_challenge(request):
    """Issue a one-time, actor-bound TXT challenge to reclaim an unverified
    hostname reserved by another store. Raw challenge token is rendered ONLY
    in the no-store POST response and is never stored in DB, session, or URLs."""
    store = resolve_store_for_service(request)
    if not _takeover_allowed(request, store):
        return redirect(DOMAIN_PAGE)
    hostname = (request.POST.get("hostname") or "").strip()
    try:
        challenge = dvs.build_takeover_challenge(store=store, hostname=hostname, actor=request.user)
    except dvs.DomainVerificationError as exc:
        messages.error(request, str(exc))
        return redirect(DOMAIN_PAGE)
    return _render_takeover_confirm(request, challenge=challenge)


@require_POST
@staff_required
@permission_required(DOMAIN_MANAGE)
def settings_domain_takeover_confirm(request):
    """Verify the published TXT takeover record and claim the domain for this
    store as PROVED (non-primary). Final activation still requires the
    owner-only Step-Up/OTP confirmation flow."""
    from django.utils import timezone
    from apps.stores.models import DomainOwnershipChallenge

    store = resolve_store_for_service(request)
    if not _takeover_allowed(request, store):
        return redirect(DOMAIN_PAGE)
    hostname = (request.POST.get("hostname") or "").strip()
    token = (request.POST.get("token") or "").strip()
    raw_challenge_id = (request.POST.get("challenge_id") or "").strip()
    try:
        challenge_id = int(raw_challenge_id)
    except (TypeError, ValueError):
        messages.error(request, "شناسه چالش مالکیت دامنه معتبر نیست.")
        return redirect(DOMAIN_PAGE)

    try:
        domain = dvs.claim_unverified_domain_with_proof(
            store=store,
            hostname=hostname,
            actor=request.user,
            challenge_id=challenge_id,
            token=token,
        )
    except dvs.DomainVerificationError as exc:
        row = DomainOwnershipChallenge.objects.filter(
            pk=challenge_id,
            store=store,
            actor=request.user,
            consumed_at__isnull=True,
            invalidated_at__isnull=True,
            expires_at__gt=timezone.now(),
        ).first()
        if row is not None and token:
            challenge = dvs.TakeoverChallenge(
                challenge_id=row.pk,
                hostname=row.hostname,
                record_name=dvs.verification_record_name(row.hostname),
                expected_value=f"{dvs.TAKEOVER_VALUE_PREFIX}{token}",
                token=token,
                expires_at=row.expires_at,
            )
            return _render_takeover_confirm(request, challenge=challenge, error_message=str(exc))
        messages.error(request, str(exc))
        return redirect(DOMAIN_PAGE)

    messages.success(
        request,
        f"مالکیت دامنه‌ی «{domain.hostname}» تأیید و به فروشگاه شما منتقل شد. برای فعال‌سازی به‌عنوان آدرس اصلی، رکوردهای اتصال را تنظیم و تأیید نهایی مالک را انجام دهید.",
    )
    return redirect(DOMAIN_PAGE)


# ---------------------------------------------------------------------------------------------------------------------------
# Merchant-side domain lifecycle management (INF-09): cancel pending, owner-authorized disconnect with fallback, reconnect
# ---------------------------------------------------------------------------------------------------------------------------
@require_POST
@staff_required
@permission_required(DOMAIN_MANAGE)
def settings_domain_cancel(request, domain_id):
    """Idempotently cancel an unused, unverified custom-domain reservation."""
    from apps.stores.services import domain_center_service as center

    store = resolve_store_for_service(request)
    domain = StoreDomain.objects.filter(
        pk=domain_id, store=store, domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN, retired_at__isnull=True,
    ).first()
    if domain is None:
        raise Http404("domain not found")
    try:
        center.merchant_cancel_pending_domain(store=store, domain=domain, actor=request.user)
    except (center.ActionError, dvs.DomainVerificationError) as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "درخواست اتصال دامنه لغو شد.")
    return redirect(DOMAIN_PAGE)


@require_POST
@staff_required
@permission_required(DOMAIN_MANAGE)
def settings_domain_disconnect(request, domain_id):
    """Owner-authorized safe disconnection of a custom domain with explicit confirmation and fallback to platform address."""
    from apps.stores.services import domain_center_service as center

    store = resolve_store_for_service(request)
    _require_store_owner(request, store)
    domain = _custom_domain_or_404(store, domain_id)
    confirm_value = (request.POST.get("confirm") or "").strip().lower()
    confirm_host = (request.POST.get("confirm_hostname") or "").strip().lower()
    confirmed = confirm_value in ("disconnect", "yes", "true", "1") or (confirm_host and confirm_host == domain.hostname.lower())
    try:
        result = center.merchant_disconnect_domain(store=store, domain=domain, actor=request.user, confirmed=confirmed)
    except (center.ActionError, dvs.DomainVerificationError) as exc:
        messages.error(request, str(exc))
    else:
        restored = result.get("restored_primary") or ""
        if restored:
            messages.success(request, f"دامنه قطع شد و فروشگاه اکنون روی نشانی جایگزین «{restored}» در دسترس است.")
        else:
            messages.success(request, "دامنه با موفقیت قطع شد.")
    return redirect(DOMAIN_PAGE)


@require_POST
@staff_required
@permission_required(DOMAIN_MANAGE)
def settings_domain_reconnect(request, domain_id):
    """Owner-authorized reconnect after disconnection. Returns domain to pre-activation (requires fresh check + OTP)."""
    from apps.stores.services import domain_center_service as center

    store = resolve_store_for_service(request)
    _require_store_owner(request, store)
    domain = _custom_domain_or_404(store, domain_id)
    try:
        center.merchant_reconnect_domain(store=store, domain=domain, actor=request.user)
    except (center.ActionError, dvs.DomainVerificationError) as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "اتصال مجدد دامنه آغاز شد؛ پس از بررسی DNS و SSL، فعال‌سازی نهایی با کد پیامکی انجام می‌شود.")
    return redirect(DOMAIN_PAGE)
