"""Platform Domain Management Center: real counters, inventory and permission-checked operator actions (Phase 5).

* Every counter is a database query over persisted state; nothing is estimated or invented.
* Every action calls a real backend operation, checks a **specific** permission (no blanket "staff can do anything"),
  and writes both a store-level audit record and a platform audit record (actor, operation, store, domain, before/after,
  operation id). Audit payloads never contain tokens, OTP codes, keys or provider credentials.
* Actions that touch the customer's public address are limited to the ones that are safe and reversible: suspension is a
  flag that denies routing (reversible), disconnection removes edge config and restores the previous platform address;
  nothing deletes store data, customers, orders or the hostname row.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone

from apps.core.models import AuditLogEntry
from apps.core.services.audit_service import record_audit_event
from apps.portal.services.platform_config_service import record_platform_audit_event
from apps.stores.models import DomainInfrastructure, DomainOperation, Store, StoreDomain
from apps.stores.services import dns_diagnostics as dd
from apps.stores.services import domain_monitor_service as monitor
from apps.stores.services import domain_provisioning_service as provisioning
from apps.stores.services import domain_verification_service as dvs
from apps.stores.services.domain_verification_service import DomainVerificationError, check_dns_verification

V = StoreDomain.VerificationStatus
Infra = DomainInfrastructure.State

P_VIEW = "stores.domain_center_view"
P_OPERATE = "stores.domain_center_operate"
P_SUSPEND = "stores.domain_center_suspend"
P_ASSIGN = "stores.domain_center_assign"
P_AUDIT = "stores.domain_center_audit"
ALL_PERMISSIONS = (P_VIEW, P_OPERATE, P_SUSPEND, P_ASSIGN, P_AUDIT)

#: Group name -> permissions. The platform owner is a superuser and needs no group.
ROLES = {
    "domain_ops_admin": ALL_PERMISSIONS,
    "domain_support_specialist": (P_VIEW, P_OPERATE, P_ASSIGN),
    "domain_readonly_support": (P_VIEW,),
    "domain_security_auditor": (P_VIEW, P_AUDIT),
}

TXT_CODES = (dd.TXT_MISSING, dd.TXT_WRONG_VALUE)
ROUTING_CODES = (dd.A_INCORRECT, dd.AAAA_INCORRECT, dd.CNAME_INCORRECT, dd.CNAME_LOOP, dd.CONFLICTING_RECORDS, dd.PROXY_UNVERIFIED)
DNS_PROBLEM_CODES = ROUTING_CODES + (dd.NXDOMAIN, dd.INCORRECT_DELEGATION, dd.CAA_BLOCKS, dd.PROHIBITED_NAMESERVER, dd.PLATFORM_CONFIG)
CERT_ERROR_CATEGORIES = ("ca_rate_limited", "acme_validation_failed", "served_certificate_mismatch", "certbot_failed", "challenge_route_failed")


class PermissionDenied(Exception):
    pass


class ActionError(Exception):
    """A refused or failed action; the message is safe to show to the operator."""


def is_platform_identity(user) -> bool:
    """The center is operated by PLATFORM staff accounts only. A merchant identity (an owner profile or an active store membership) is
    never a center operator unless it is the platform superuser: the center lists every store's domains, so a merchant account that was
    granted a center permission by mistake (or by a wide group assignment) must not turn into a cross-tenant reader. Platform staff who
    also run a shop use a separate account. Evaluated once per user object."""
    cached = getattr(user, "_domain_center_platform_identity", None)
    if cached is None:
        if getattr(user, "is_superuser", False):
            cached = True
        else:
            from apps.portal.models import OwnerProfile
            from apps.stores.models import StoreMembership

            cached = not (
                OwnerProfile.objects.filter(user=user).exists()
                or StoreMembership.objects.filter(user=user, status=StoreMembership.MembershipStatus.ACTIVE).exists()
            )
        user._domain_center_platform_identity = cached
    return cached


def allowed(user, permission: str) -> bool:
    return bool(
        getattr(user, "is_authenticated", False) and getattr(user, "is_active", False) and user.is_staff
        and user.has_perm(permission) and is_platform_identity(user)
    )


def require(user, permission: str) -> None:
    if not allowed(user, permission):
        raise PermissionDenied(permission)


def custom_domains():
    return StoreDomain.objects.filter(domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN)


# ---------------------------------------------------------------------------------------------------------------------------
def counters(now=None) -> dict:
    """Definitions are fixed here and shown next to the numbers in the UI."""
    now = now or timezone.now()
    live = custom_domains().filter(retired_at__isnull=True)
    infra = DomainInfrastructure.objects.filter(domain__domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN, domain__retired_at__isnull=True)
    txt_wait = live.filter(verification_status=V.PENDING).filter(
        Q(infrastructure__isnull=True) | Q(infrastructure__dns_last_checked_at__isnull=True) | Q(infrastructure__dns_last_issue_code__in=TXT_CODES),
    )
    routing_wait = live.filter(verification_status=V.VERIFIED).exclude(routing_status=StoreDomain.RoutingStatus.CONNECTED).filter(
        infrastructure__dns_last_issue_code__in=ROUTING_CODES,
    )
    horizon = now + provisioning.renew_window()
    return {
        "total": custom_domains().count(),
        "active": live.filter(verification_status=V.VERIFIED, is_primary=True).count(),
        "pending_requests": live.filter(verification_status__in=[V.UNVERIFIED, V.PENDING, V.FAILED]).count(),
        "awaiting_customer_action": txt_wait.count() + routing_wait.count(),
        "awaiting_ownership": live.filter(verification_status=V.PENDING).count(),
        "provisioning": infra.filter(state__in=[Infra.CONFIG_PENDING, Infra.HTTP_READY, Infra.CERTIFICATE_PENDING]).count(),
        "awaiting_final_confirmation": live.filter(
            verification_status=V.VERIFIED, is_primary=False, tls_status=StoreDomain.TlsStatus.READY,
            infrastructure__state=Infra.CERTIFICATE_READY,
        ).count(),
        "failed_operations": infra.filter(state=Infra.FAILED).count(),
        "dns_problems": infra.filter(dns_last_issue_code__in=DNS_PROBLEM_CODES).count(),
        "certificate_problems": infra.filter(
            Q(renewal_failures__gt=0) | Q(last_error_category__in=CERT_ERROR_CATEGORIES) | Q(certificate_not_after__lte=now, certificate_not_after__isnull=False),
        ).count(),
        "certificates_expiring": infra.filter(certificate_not_after__isnull=False, certificate_not_after__gt=now, certificate_not_after__lte=horizon).count(),
        "needs_specialist": infra.filter(Q(state=Infra.FAILED) | Q(dns_monitor_state=monitor.EXPIRED) | Q(assigned_to__isnull=False)).count(),
        "suspended": infra.filter(suspended_at__isnull=False).count(),
    }


COUNTER_LABELS = (
    ("total", "همه دامنه‌های اختصاصی ثبت‌شده"), ("active", "فعال"), ("pending_requests", "درخواست‌های در انتظار"),
    ("awaiting_customer_action", "منتظر اقدام مشتری"), ("awaiting_ownership", "منتظر تأیید مالکیت"), ("provisioning", "در حال آماده‌سازی"),
    ("awaiting_final_confirmation", "منتظر تأیید نهایی"), ("failed_operations", "عملیات ناموفق"), ("dns_problems", "مشکل DNS"),
    ("certificate_problems", "مشکل گواهی"), ("certificates_expiring", "گواهی نزدیک انقضا"), ("needs_specialist", "نیازمند کارشناس"),
    ("suspended", "تعلیق‌شده"),
)


@dataclass(frozen=True)
class InventoryFilter:
    q: str = ""
    state: str = ""          # infrastructure state
    verification: str = ""
    provider: str = ""
    problem: str = ""        # dns | certificate | failed | expiring
    assigned: str = ""       # me:<id> | any | none


def inventory(flt: InventoryFilter | None = None, *, now=None):
    now = now or timezone.now()
    flt = flt or InventoryFilter()
    qs = custom_domains().select_related("store", "infrastructure", "infrastructure__assigned_to").order_by("-created_at", "-id")
    if flt.q:
        qs = qs.filter(Q(hostname__icontains=flt.q) | Q(store__name__icontains=flt.q) | Q(store__slug__icontains=flt.q))
    if flt.state in Infra.values:
        qs = qs.filter(infrastructure__state=flt.state)
    if flt.verification in V.values:
        qs = qs.filter(verification_status=flt.verification)
    if flt.provider:
        qs = qs.filter(infrastructure__dns_provider_code=flt.provider) if flt.provider != "unknown" else qs.filter(
            Q(infrastructure__isnull=True) | Q(infrastructure__dns_provider_code=""),
        )
    if flt.problem == "dns":
        qs = qs.filter(infrastructure__dns_last_issue_code__in=DNS_PROBLEM_CODES)
    elif flt.problem == "certificate":
        qs = qs.filter(Q(infrastructure__renewal_failures__gt=0) | Q(infrastructure__last_error_category__in=CERT_ERROR_CATEGORIES))
    elif flt.problem == "failed":
        qs = qs.filter(infrastructure__state=Infra.FAILED)
    elif flt.problem == "expiring":
        qs = qs.filter(infrastructure__certificate_not_after__gt=now, infrastructure__certificate_not_after__lte=now + provisioning.renew_window())
    if flt.assigned == "any":
        qs = qs.filter(infrastructure__assigned_to__isnull=False)
    elif flt.assigned == "none":
        qs = qs.filter(Q(infrastructure__isnull=True) | Q(infrastructure__assigned_to__isnull=True))
    elif flt.assigned.startswith("me:") and flt.assigned[3:].isdigit():
        qs = qs.filter(infrastructure__assigned_to_id=int(flt.assigned[3:]))
    return qs


def row_status(domain: StoreDomain, now=None) -> dict:
    """Display fields for one inventory row, all derived from persisted state."""
    now = now or timezone.now()
    try:
        infra = domain.infrastructure
    except DomainInfrastructure.DoesNotExist:
        infra = None
    return {
        "provider": (infra.dns_provider_code or "unknown") if infra else "unknown",
        "provider_confidence": infra.dns_provider_confidence if infra else "",
        "edge_state": infra.state if infra else "not_provisioned",
        "cert_state": provisioning.certificate_state(infra, now) if infra else "none",
        "cert_expires": infra.certificate_not_after if infra else None,
        "last_check": infra.dns_last_checked_at if infra else None,
        "last_issue": infra.dns_last_issue_code if infra else "",
        "assigned_to": infra.assigned_to if infra else None,
        "suspended": bool(infra and infra.suspended_at),
        "last_error_category": infra.last_error_category if infra else "",
    }


def detail(domain: StoreDomain, user, now=None) -> dict:
    """Everything an operator may see, filtered by permission. Never includes keys, tokens or provider credentials."""
    require(user, P_VIEW)
    now = now or timezone.now()
    infra = DomainInfrastructure.objects.select_related("assigned_to").filter(domain=domain).first()
    data = {
        "domain": domain, "store": domain.store, "infra": infra, "row": row_status(domain, now),
        "expected": monitor.build_expected(domain), "can_audit": allowed(user, P_AUDIT),
        "ownership_evidence": {"verified_at": domain.verified_at, "status": domain.verification_status, "requested_at": domain.verification_requested_at},
        "operations": [], "audit": [], "observations": None,
    }
    if data["can_audit"]:
        data["operations"] = list(DomainOperation.objects.filter(domain=domain).order_by("-created_at")[:20])
        data["audit"] = list(AuditLogEntry.objects.filter(store=domain.store, object_type="StoreDomain", object_id=str(domain.pk)).order_by("-created_at")[:30])
        data["observations"] = infra.dns_last_summary if infra else None
    elif infra and infra.dns_last_summary:
        summary = dict(infra.dns_last_summary)
        summary["issues"] = [{"code": i["code"], "severity": i["severity"]} for i in summary.get("issues", [])]  # no operator detail text
        data["observations"] = summary
    return data


# --- actions ---------------------------------------------------------------------------------------------------------------
def _audit(domain, actor, action, before=None, after=None, **metadata):
    record_audit_event(
        store=domain.store, actor=actor, action_code=f"store.domain_center_{action}", object_type="StoreDomain",
        object_id=domain.pk, object_label=domain.hostname, before=before, after=after, metadata=metadata,
    )
    record_platform_audit_event(
        actor=actor, action_code=f"platform_admin.domain_center_{action}", object_type="StoreDomain", object_id=domain.pk,
        object_label=domain.hostname, before=before, after=after, metadata={"store": domain.store.slug, **metadata},
    )


def _infra(domain) -> DomainInfrastructure:
    infra, _ = DomainInfrastructure.objects.get_or_create(domain=domain)
    return infra


def refresh_dns(domain, actor, client):
    require(actor, P_OPERATE)
    try:
        result = monitor.check_now(domain, client, manual=True)
    except monitor.RecheckTooSoon as exc:
        raise ActionError(f"بررسی دستی بیش از حد پشت‌سرهم است؛ {exc.retry_in_seconds} ثانیه دیگر تلاش کنید.") from exc
    _audit(domain, actor, "dns_refreshed", outcome=result.outcome, issues=[i.code for i in result.issues])
    return result


def recheck_ownership(domain, actor):
    require(actor, P_OPERATE)
    try:
        verified = check_dns_verification(domain=domain, actor=actor)
    except DomainVerificationError as exc:
        raise ActionError(str(exc)) from exc
    _audit(domain, actor, "ownership_rechecked", verified=bool(verified))
    return verified


def _request(domain, actor, kind, action):
    require(actor, P_OPERATE)
    try:
        operation, created = provisioning.request_operation(domain=domain, kind=kind, actor=actor)
    except provisioning.ProvisioningError as exc:
        raise ActionError(f"درخواست انجام نشد: {exc.code}") from exc
    _audit(domain, actor, action, operation_id=str(operation.operation_id), created=created)
    return operation, created


def start_provisioning(domain, actor):
    return _request(domain, actor, DomainOperation.Kind.PROVISION, "provisioning_requested")


def reconcile_domain(domain, actor):
    return _request(domain, actor, DomainOperation.Kind.INSPECT, "inspect_requested")


def request_renewal(domain, actor):
    return _request(domain, actor, DomainOperation.Kind.RENEW, "renewal_requested")


def retry_failed(domain, actor):
    """Re-queue a failed provisioning/renewal. Only valid when the domain is currently failed or has a failed last operation."""
    require(actor, P_OPERATE)
    infra = DomainInfrastructure.objects.filter(domain=domain).first()
    last = DomainOperation.objects.filter(domain=domain).order_by("-created_at").first()
    if not ((infra and infra.state == Infra.FAILED) or (last and last.status in (DomainOperation.Status.FAILED, DomainOperation.Status.EXPIRED, DomainOperation.Status.CANCELLED))):
        raise ActionError("برای این دامنه عملیات ناموفقی برای تلاش دوباره وجود ندارد.")
    kind = last.kind if last and last.kind in (DomainOperation.Kind.PROVISION, DomainOperation.Kind.RENEW) else DomainOperation.Kind.PROVISION
    return _request(domain, actor, kind, "operation_retried")


@transaction.atomic
def assign_support(domain, actor, specialist) -> DomainInfrastructure:
    require(actor, P_ASSIGN)
    if specialist is not None and not allowed(specialist, P_VIEW):
        raise ActionError("کاربر انتخاب‌شده دسترسی مرکز دامنه ندارد.")
    infra = _infra(domain)
    before = infra.assigned_to.get_username() if infra.assigned_to else None
    infra.assigned_to = specialist
    infra.save(update_fields=["assigned_to", "updated_at"])
    _audit(domain, actor, "support_assigned", before={"assigned_to": before}, after={"assigned_to": specialist.get_username() if specialist else None})
    return infra


@transaction.atomic
def suspend(domain, actor, reason: str = "operator") -> DomainInfrastructure:
    """Reversible: routing is denied by the admission policy; no data, DNS or certificates are touched."""
    require(actor, P_SUSPEND)
    infra = DomainInfrastructure.objects.select_for_update().get_or_create(domain=domain)[0]
    if infra.suspended_at is None:
        infra.suspended_at, infra.suspension_reason = timezone.now(), (reason or "operator")[:32]
        infra.save(update_fields=["suspended_at", "suspension_reason", "updated_at"])
        dvs.revoke_activation_grants(domain)
        provisioning.fence_domain(domain, reason="suspended")  # queued/in-flight provisioning or renewal can no longer act
        _audit(domain, actor, "suspended", after={"reason": infra.suspension_reason})
    return infra


@transaction.atomic
def restore(domain, actor) -> DomainInfrastructure:
    """Lift an operator suspension. A *disconnected* domain is never restored this way (use ``reconnect``), and nothing is restored
    unless the domain is still verified, not retired and its store is active; ``is_primary`` is never touched here."""
    require(actor, P_SUSPEND)
    infra = DomainInfrastructure.objects.select_for_update().get_or_create(domain=domain)[0]
    if infra.suspended_at is None:
        return infra
    if infra.suspension_reason == "disconnected":
        raise ActionError("این دامنه قطع شده است؛ برای اتصال دوباره از «اتصال مجدد» استفاده کنید.")
    locked = StoreDomain.objects.select_for_update().select_related("store").get(pk=domain.pk)
    if locked.retired_at is not None or locked.verification_status != V.VERIFIED or locked.store.status != Store.Status.ACTIVE:
        raise ActionError("دامنه در وضعیت امن برای بازگشت نیست (مالکیت تأییدشده، فعال‌بودن فروشگاه و عدم بازنشستگی لازم است).")
    if infra.state in (Infra.FAILED, Infra.REMOVING, Infra.REMOVED):
        raise ActionError("زیرساخت این دامنه سالم نیست؛ ابتدا آن را بازیابی کنید.")
    infra.suspended_at, infra.suspension_reason = None, ""
    infra.save(update_fields=["suspended_at", "suspension_reason", "updated_at"])
    _audit(domain, actor, "restored")
    return infra


def reconnect(domain, actor):
    """Start over after a disconnection: clears the disconnection only when ownership is verified and DNS points at the platform, then
    queues a fresh provisioning. The domain returns to PRE-ACTIVATION; the owner must still confirm activation."""
    require(actor, P_SUSPEND)
    with transaction.atomic():
        locked = StoreDomain.objects.select_for_update().select_related("store").get(pk=domain.pk)
        infra = DomainInfrastructure.objects.select_for_update().get_or_create(domain=locked)[0]
        if infra.suspension_reason != "disconnected" or infra.suspended_at is None:
            raise ActionError("این دامنه در وضعیت «قطع‌شده» نیست.")
        if locked.retired_at is not None or locked.verification_status != V.VERIFIED or locked.store.status != Store.Status.ACTIVE:
            raise ActionError("مالکیت تأییدشده و فروشگاه فعال برای اتصال مجدد لازم است.")
        if locked.routing_status != StoreDomain.RoutingStatus.CONNECTED:
            raise ActionError("DNS دامنه هنوز به راستیسی اشاره نمی‌کند؛ ابتدا بررسی DNS را انجام دهید.")
        if infra.state not in (Infra.REMOVED, Infra.NOT_PROVISIONED, Infra.FAILED):
            raise ActionError("حذف زیرساخت قبلی هنوز کامل نشده است.")
        infra.suspended_at, infra.suspension_reason = None, ""
        infra.save(update_fields=["suspended_at", "suspension_reason", "updated_at"])
        _audit(locked, actor, "reconnected")
    return start_provisioning(locked, actor)


def disconnect(domain, actor) -> dict:
    """Safe disconnection: stop serving, restore the previous platform address, queue edge removal. Keeps every row and all store data."""
    require(actor, P_SUSPEND)
    with transaction.atomic():
        locked = StoreDomain.objects.select_for_update().select_related("store").get(pk=domain.pk)
        infra = DomainInfrastructure.objects.select_for_update().get_or_create(domain=locked)[0]
        restored_to = ""
        if locked.is_primary:
            fallback = (
                StoreDomain.objects.select_for_update()
                .filter(store=locked.store, retired_at__isnull=True, verification_status=V.VERIFIED)
                .exclude(domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN).exclude(pk=locked.pk)
                .order_by("domain_type", "hostname").first()
            )
            locked.is_primary = False
            locked.save(update_fields=["is_primary", "updated_at"])
            if fallback is not None:
                fallback.is_primary = True
                fallback.save(update_fields=["is_primary", "updated_at"])
                restored_to = fallback.hostname
        dvs.revoke_activation_grants(locked)
        provisioning.fence_domain(locked, reason="disconnected")
        infra.refresh_from_db()
        infra.suspended_at, infra.suspension_reason = timezone.now(), "disconnected"
        infra.dns_monitor_state, infra.dns_next_check_at = monitor.CANCELLED, None
        infra.save(update_fields=["suspended_at", "suspension_reason", "dns_monitor_state", "dns_next_check_at", "updated_at"])
        _audit(locked, actor, "disconnected", after={"restored_primary": restored_to})
    queued = False
    try:
        provisioning.request_operation(domain=locked, kind=DomainOperation.Kind.REMOVE, actor=actor)
        queued = True
    except provisioning.ProvisioningError:
        pass  # edge not configured or nothing to remove: the domain is already denied by the suspension flag
    return {"restored_primary": restored_to, "edge_removal_queued": queued}


def cancel_operation(domain, actor, operation_id) -> bool:
    require(actor, P_OPERATE)
    operation = DomainOperation.objects.filter(domain=domain, pk=operation_id).first()
    if operation is None:
        raise ActionError("عملیات یافت نشد.")
    cancelled = provisioning.cancel_operation(operation, reason="operator_cancelled")
    if not cancelled:
        raise ActionError("این عملیات دیگر فعال نیست.")
    _audit(domain, actor, "operation_cancelled", operation_id=str(operation.operation_id), kind=operation.kind)
    return True


def escalate(domain, actor, note: str = "") -> None:
    """Flag for a specialist: assignment stays manual, but the domain shows up in the 'needs specialist' counter and platform inbox."""
    require(actor, P_OPERATE)
    from apps.notifications.services import admin_events

    note = (note or "")[:200]
    admin_events.automation_failed(domain.store, f"domain:{domain.hostname}", note or "escalated by an operator")
    _audit(domain, actor, "escalated", note=note)


def counts_by_state() -> dict:
    return dict(DomainInfrastructure.objects.values_list("state").annotate(n=Count("id")))
