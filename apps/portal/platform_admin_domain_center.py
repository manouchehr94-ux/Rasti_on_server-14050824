"""Platform admin: Custom Domain Management Center (Phase 5). Thin views over ``apps.stores.services.domain_center_service``.

Kept in its own module (not ``platform_admin_views``) so it does not collide with concurrent work on that large file. Access is by
specific permission (``stores.domain_center_*``), never by a blanket staff flag; superusers hold every permission implicitly.
"""

import re
from functools import wraps

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.paginator import Paginator
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render

from apps.stores.models import DomainInfrastructure, StoreDomain
from apps.stores.services import domain_assist_service as assist
from apps.stores.services import domain_center_service as svc
from apps.stores.services.dns_client import DnsPythonClient, SimulatedDnsMode
from apps.stores.services import dns_simulation, domain_provider_connection as provider
from apps.stores.services import ownership_lookup

HIGH_RISK = frozenset({"suspend", "disconnect", "restore_configuration"})
ACTIONS = ("assist_plan", "assist_execute", "assist_readback", "assist_escalate", "refresh_dns", "recheck_ownership", "start_provisioning", "retry", "reconcile", "renew", "assign", "unassign",
           "suspend", "restore", "disconnect", "reconnect", "cancel", "escalate",
           "restore_configuration", "assist_assign", "assist_start", "assist_ask", "assist_instructions", "assist_access_in_use",
           "assist_complete", "assist_decline", "assist_cancel")
ACTION_PERMISSION = {
    "assist_plan": svc.P_OPERATE, "assist_execute": svc.P_OPERATE, "assist_readback": svc.P_OPERATE, "assist_escalate": svc.P_OPERATE,
    "refresh_dns": svc.P_OPERATE, "recheck_ownership": svc.P_OPERATE, "start_provisioning": svc.P_OPERATE, "retry": svc.P_OPERATE,
    "reconcile": svc.P_OPERATE, "renew": svc.P_OPERATE, "restore_configuration": svc.P_OPERATE, "assist_instructions": svc.P_OPERATE,
    "assist_access_in_use": svc.P_OPERATE, "escalate": svc.P_OPERATE, "assign": svc.P_ASSIGN, "unassign": svc.P_ASSIGN,
    "cancel": svc.P_OPERATE, "assist_assign": svc.P_ASSIGN, "assist_start": svc.P_OPERATE, "assist_ask": svc.P_OPERATE,
    "assist_complete": svc.P_OPERATE, "assist_decline": svc.P_OPERATE, "assist_cancel": svc.P_OPERATE, "suspend": svc.P_SUSPEND, "restore": svc.P_SUSPEND, "disconnect": svc.P_SUSPEND, "reconnect": svc.P_SUSPEND,
}


def center_required(permission):
    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect("portal_platform_admin:login")
            if not svc.allowed(request.user, permission):
                return HttpResponseForbidden("دسترسی به مرکز دامنه برای حساب شما مجاز نیست.")
            return view(request, *args, **kwargs)
        return wrapper
    return decorator


@center_required(svc.P_VIEW)
def domain_center(request):
    flt = svc.InventoryFilter(
        q=(request.GET.get("q") or "").strip(), state=(request.GET.get("state") or "").strip(),
        verification=(request.GET.get("verification") or "").strip(), provider=(request.GET.get("provider") or "").strip(),
        problem=(request.GET.get("problem") or "").strip(), assigned=(request.GET.get("assigned") or "").strip(),
    )
    page = Paginator(svc.inventory(flt), 25).get_page(request.GET.get("page"))
    ops = svc.operations_overview()
    rows = [{"domain": d, **svc.row_status(d)} for d in page.object_list]
    counters = svc.counters()
    return render(request, "portal/platform_admin/domain_center.html", {
        "page": page, "rows": rows, "flt": flt, "counters": [(label, counters[key], key) for key, label in svc.COUNTER_LABELS],
        "state_choices": DomainInfrastructure.State.choices, "verification_choices": StoreDomain.VerificationStatus.choices,
        "can_operate": svc.allowed(request.user, svc.P_OPERATE), "active_nav": "domain-center", "ops": ops,
    })


def _apply_assist_action(request, domain, action):
    """Staff side of the assisted connection. The request must belong to THIS domain (never a caller-supplied id from another store)."""
    post = request.POST
    if action == "assist_readback":
        if not re.fullmatch(r"[1-9][0-9]{0,17}", post.get("request_id", "")):
            raise assist.AssistError("شناسهٔ درخواست معتبر نیست.")
        req = get_object_or_404(assist.Req, domain=domain, store_id=domain.store_id, pk=post["request_id"])
        key = post.get("key")
        if post.get("mode") == "provider":
            provider.reconcile_from_provider(
                req, request.user, key,
                resolution=post.get("resolution"), note=post.get("note", ""),
                recovery_grant_id=(post.get("recovery_grant_id") or "").strip(),
            )
            messages.success(request, "نتیجه با خواندن مستقیم از ارائه‌دهنده تأیید شد.")
        else:
            assist.attest_journal_entry(req, request.user, key, post.get("note", ""))
            messages.info(request, "گزارش کارشناس ثبت شد. عملیات همچنان نامشخص است.")
        return
    if action == "assist_escalate":
        if not re.fullmatch(r"[1-9][0-9]{0,17}", post.get("request_id", "")):
            raise assist.AssistError("شناسهٔ درخواست معتبر نیست.")
        req = get_object_or_404(assist.Req, domain=domain, store_id=domain.store_id, pk=post["request_id"])
        assist.escalate_unresolved_operation(req, request.user, post.get("key", ""), (post.get("note") or post.get("reason") or ""))
        messages.warning(request, "عملیات نامشخص برای بررسی ایمن ارجاع شد و فعال‌سازی همچنان مسدود است.")
        return
    req = assist.active_request(domain)
    if req is None:
        raise assist.AssistError("برای این دامنه درخواست کمک فعالی وجود ندارد.")
    if action in ("assist_plan", "assist_execute"):
        if str(req.pk) != post.get("request_id"):
            raise assist.AssistError("درخواست تغییر کرده است.")
        status = provider.panel_operation(req, request.user, post.get("provider"), execute=action == "assist_execute",
                                          digest=post.get("digest", ""))
        if status == "planned":
            messages.success(request, "برنامه برای تأیید مالک ارسال شد.")
        elif status == "unchanged":
            messages.info(request, "برنامه تغییری ندارد. وضعیت DNS را بررسی کنید.")
        else:
            text = {"complete": "تغییر ثبت شد؛ انتشار DNS و اتصال باید جداگانه بررسی شوند.",
                    "partial": "فقط بخشی از تغییرات ثبت شد. نتیجه را پیش از ادامه بررسی کنید.",
                    "blocked": "برنامه تغییر کرده یا مجوز کافی نیست. دوباره بررسی کنید."}.get(status, "نتیجه تأیید نشد. شواهد را بررسی کنید.")
            assist._say(req, assist.Role.SYSTEM, None, text)
            messages.info(request, text)
        return
    if action == "assist_assign":
        specialist = get_user_model().objects.filter(pk=request.POST.get("specialist_id") or 0, is_staff=True, is_active=True).first()
        assist.assign(req, request.user, specialist)
        messages.success(request, "درخواست به کارشناس سپرده شد.")
    elif action == "assist_start":
        assist.start(req, request.user)
        messages.success(request, "کار شروع شد.")
    elif action == "assist_ask":
        assist.ask_customer(req, request.user, request.POST.get("message", ""))
        messages.success(request, "پرسش برای مشتری ارسال شد.")
    elif action == "assist_instructions":
        assist.send_instructions(req, request.user)
        messages.success(request, "رکوردهای لازم برای مشتری ارسال شد.")
    elif action == "assist_access_in_use":
        assist.mark_external_access_in_use(req, request.user)
        messages.success(request, "ثبت شد: دسترسی بیرونی مشتری در حال استفاده است و پس از پایان کار باید مشتری لغو آن را تأیید کند.")
    elif action == "assist_complete":
        assist.complete(req, request.user, request.POST.get("note", ""), evidence_override_reason=request.POST.get("override_reason", ""))
        messages.success(request, "درخواست کمک پایان یافت و دسترسی بسته شد.")
    elif action == "assist_decline":
        assist.decline(req, request.user, request.POST.get("note", ""))
        messages.success(request, "درخواست رد شد و دسترسی بسته شد.")
    elif action == "assist_cancel":
        assist.cancel(req, request.user, by_customer=False)
        messages.success(request, "درخواست لغو شد و دسترسی بسته شد.")


def _apply_action(request, domain):
    action = request.POST.get("action", "")
    back = redirect("portal_platform_admin:domain-center-detail", domain.pk)
    if action not in ACTIONS:
        messages.error(request, "عملیات نامعتبر است.")
        return back
    if not svc.allowed(request.user, ACTION_PERMISSION[action]):
        return HttpResponseForbidden("این عملیات برای حساب شما مجاز نیست.")
    if action in HIGH_RISK and request.POST.get("confirm_hostname", "").strip().lower() != domain.hostname:
        messages.error(request, "برای این عملیات باید نام دامنه را عیناً تأیید کنید.")
        return back
    try:
        if action == "refresh_dns":
            try:
                client = DnsPythonClient()
            except SimulatedDnsMode:
                messages.info(request, "حالت پیش‌نمایش: DNS واقعی پرسیده نمی‌شود و این عملیات هیچ کاری نکرد. نتیجهٔ سناریوها را از دکمهٔ «بررسی وضعیت» در تنظیمات دامنهٔ فروشگاه ببینید.")
                return back
            result = svc.refresh_dns(domain, request.user, client)
            messages.success(request, f"بررسی DNS انجام شد: {result.outcome}.")
        elif action == "recheck_ownership":
            lookup = svc.recheck_ownership(domain, request.user)
            prefix = dns_simulation.SIMULATION_PREFIX if lookup.simulated else ""
            if lookup.found:
                messages.success(request, prefix + "مالکیت تأیید شد.")
            else:
                messages.warning(request, ownership_lookup.describe_failure(lookup))
        elif action == "start_provisioning":
            _, created = svc.start_provisioning(domain, request.user)
            messages.success(request, "درخواست آماده‌سازی ثبت شد." if created else "درخواست آماده‌سازی از قبل در جریان است.")
        elif action == "retry":
            svc.retry_failed(domain, request.user)
            messages.success(request, "عملیات دوباره در صف قرار گرفت.")
        elif action == "reconcile":
            svc.reconcile_domain(domain, request.user)
            messages.success(request, "درخواست بررسی وضعیت لبه ثبت شد.")
        elif action == "renew":
            svc.request_renewal(domain, request.user)
            messages.success(request, "درخواست تمدید گواهی ثبت شد.")
        elif action == "restore_configuration":
            svc.restore_configuration(domain, request.user)
            messages.success(request, "درخواست بازگردانیِ پیکربندی به آخرین نسخهٔ تأییدشده ثبت شد؛ عامل لبه آن را اعتبارسنجی و بررسی می‌کند.")
        elif action in ("assign", "unassign"):
            specialist = None
            if action == "assign":
                specialist = get_user_model().objects.filter(pk=request.POST.get("specialist_id") or 0, is_staff=True, is_active=True).first()
                if specialist is None:
                    raise svc.ActionError("کارشناس انتخاب‌شده یافت نشد.")
            svc.assign_support(domain, request.user, specialist)
            messages.success(request, "کارشناس پشتیبانی ثبت شد." if specialist else "تخصیص کارشناس برداشته شد.")
        elif action == "suspend":
            svc.suspend(domain, request.user, request.POST.get("reason", "operator"))
            messages.success(request, "دامنه تعلیق شد؛ هیچ داده‌ای حذف نشد.")
        elif action == "restore":
            svc.restore(domain, request.user)
            messages.success(request, "تعلیق دامنه برداشته شد.")
        elif action == "disconnect":
            outcome = svc.disconnect(domain, request.user)
            messages.success(request, "دامنه قطع شد و آدرس قبلی فروشگاه بازگردانده شد." if outcome["restored_primary"] else "دامنه قطع شد.")
        elif action == "cancel":
            svc.cancel_operation(domain, request.user, request.POST.get("operation_id") or 0)
            messages.success(request, "عملیات لغو شد.")
        elif action == "reconnect":
            svc.reconnect(domain, request.user)
            messages.success(request, "اتصال مجدد آغاز شد؛ فعال‌سازی نهایی همچنان با مالک فروشگاه است.")
        elif action == "escalate":
            svc.escalate(domain, request.user, request.POST.get("note", ""))
            messages.success(request, "برای کارشناس ارجاع داده شد.")
        elif action.startswith("assist_"):
            _apply_assist_action(request, domain, action)
    except (svc.ActionError, assist.AssistError) as exc:
        messages.error(request, str(exc))
    return back


@center_required(svc.P_VIEW)
def domain_center_detail(request, domain_id):
    """GET: the detail page. POST: one whitelisted, permission-checked operator action (same URL, so there is a single route)."""
    domain = get_object_or_404(StoreDomain.objects.select_related("store"), pk=domain_id, domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN)
    if request.method == "POST":
        return _apply_action(request, domain)
    context = svc.detail(domain, request.user)
    User = get_user_model()
    specialists = [u for u in User.objects.filter(is_staff=True, is_active=True).order_by("username")[:200] if svc.allowed(u, svc.P_VIEW)] if svc.allowed(request.user, svc.P_ASSIGN) else []
    context.update({
        "perms_view": {
            "operate": svc.allowed(request.user, svc.P_OPERATE), "suspend": svc.allowed(request.user, svc.P_SUSPEND),
            "assign": svc.allowed(request.user, svc.P_ASSIGN),
        },
        "specialists": specialists, "active_nav": "domain-center",
        "assist": assist.latest_request(domain), "assist_active": assist.active_request(domain) is not None,
    })
    if context["perms_view"]["operate"]:
        req = context["assist"]
        if req and context["assist_active"] and req.assigned_to_id and assist._acts_for(req, request.user):
            context["adapters"] = provider.available_for(req)
        from django.utils import timezone as _tz
        _now = _tz.now()
        ambiguous_pairs = []
        ambiguous_items = []
        for r in assist.Req.objects.filter(domain=domain, store_id=domain.store_id).order_by("-created_at", "-id"):
            if not assist._acts_for(r, request.user):
                continue
            ev = r.completion_evidence or {}
            is_active_req = (
                r.status in assist.Req.ACTIVE_STATUSES
                and r.expires_at > _now
                and not ev.get("cancellation_pending")
            )
            r_adapters = provider.available_for(r)
            for entry in ev.get("journal", []):
                if entry.get("status") != "ambiguous":
                    continue
                grant = None if is_active_req else assist.active_recovery_grant(r, entry, now=_now)
                ambiguous_pairs.append((r.pk, entry))
                ambiguous_items.append({
                    "rid": r.pk,
                    "req_status": r.get_status_display(),
                    "item": entry,
                    "is_active_req": is_active_req,
                    "active_grant": grant,
                    "can_provider_readback": bool(entry.get("provider") and entry.get("provider") in r_adapters and (is_active_req or grant is not None)),
                    "escalated": bool(entry.get("escalation")),
                    "escalation": entry.get("escalation"),
                })
        context["ambiguous"] = ambiguous_pairs
        context["ambiguous_items"] = ambiguous_items
    context["assist_messages"] = list(context["assist"].messages.all()[:60]) if context["assist"] else []
    return render(request, "portal/platform_admin/domain_center_detail.html", context)
