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

from . import domain_history as history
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
from apps.stores.services.domain_verification_service import DomainVerificationError, verify_ownership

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
    from apps.portal.platform_access import capability_allowed, has_managed_profile
    if has_managed_profile(user):
        return capability_allowed(user, permission) and is_platform_identity(user)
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
    live = custom_domains().filter(retired_at__isnull=True, released_at__isnull=True)
    infra = DomainInfrastructure.objects.filter(domain__domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN, domain__retired_at__isnull=True, domain__released_at__isnull=True)
    txt_wait = live.filter(verification_status=V.PENDING).filter(
        Q(infrastructure__isnull=True) | Q(infrastructure__dns_last_checked_at__isnull=True) | Q(infrastructure__dns_last_issue_code__in=TXT_CODES),
    )
    routing_wait = live.filter(verification_status__in=[V.VERIFIED, V.PROVED]).exclude(routing_status=StoreDomain.RoutingStatus.CONNECTED).filter(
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
            verification_status__in=[V.VERIFIED, V.PROVED], is_primary=False, tls_status=StoreDomain.TlsStatus.READY,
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
    if action in ("suspended", "restored", "disconnected", "reconnected"):
        history.record(domain, action, actor)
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
        lookup = verify_ownership(domain=domain, actor=actor)
    except DomainVerificationError as exc:
        raise ActionError(str(exc)) from exc
    _audit(domain, actor, "ownership_rechecked", verified=bool(lookup), result=lookup.status, simulated=lookup.simulated)
    return lookup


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


def restore_configuration(domain, actor):
    """Return the host's live Nginx configuration to the last one the edge agent applied AND verified (a ``restore`` operation). The agent
    validates it, loads it, proves the served certificate and puts the exact current file back if any of that fails. Never invents a
    configuration and never touches a host that was not provisioned here."""
    require(actor, P_OPERATE)
    infra = DomainInfrastructure.objects.filter(domain=domain).first()
    if infra is None or infra.state in (Infra.NOT_PROVISIONED, Infra.REMOVING, Infra.REMOVED):
        raise ActionError("برای این دامنه پیکربندیِ فعالی روی سرور ثبت نشده که بتوان بازگرداند.")
    return _request(domain, actor, DomainOperation.Kind.RESTORE, "configuration_restore_requested")


def request_renewal(domain, actor):
    return _request(domain, actor, DomainOperation.Kind.RENEW, "renewal_requested")


def retry_failed(domain, actor):
    """Re-queue a failed provisioning/renewal. Only valid when the domain is currently failed or has a failed last operation."""
    require(actor, P_OPERATE)
    infra = DomainInfrastructure.objects.filter(domain=domain).first()
    last = DomainOperation.objects.filter(domain=domain).order_by("-created_at").first()
    if not ((infra and infra.state == Infra.FAILED) or (last and last.status in (DomainOperation.Status.FAILED, DomainOperation.Status.EXPIRED, DomainOperation.Status.CANCELLED))):
        raise ActionError("برای این دامنه عملیات ناموفقی برای تلاش دوباره وجود ندارد.")
    kind = last.kind if last and last.kind in (DomainOperation.Kind.PROVISION, DomainOperation.Kind.RENEW, DomainOperation.Kind.REMOVE) else DomainOperation.Kind.PROVISION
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
    """Reversible: routing is denied by the admission policy; no data, DNS or certificates are touched.
    Global lock order: DomainRegistry -> StoreDomain -> DomainInfrastructure -> DomainOperation."""
    require(actor, P_SUSPEND)
    history.lock_host(domain.hostname)
    locked = StoreDomain.objects.select_for_update(of=("self",)).select_related("store").get(pk=domain.pk)
    if locked.domain_type in (StoreDomain.DomainType.PLATFORM_SUBDOMAIN, StoreDomain.DomainType.GENERATED_TRIAL):
        if dvs.eligible_platform_fallback(locked.store, exclude_pk=locked.pk, for_update=True) is None:
            raise ActionError("نمی‌توان تنها نشانیِ جایگزینِ امنِ فروشگاه را تعلیق کرد.")
    infra = DomainInfrastructure.objects.select_for_update().get_or_create(domain=locked)[0]
    if infra.suspended_at is None:
        infra.suspended_at, infra.suspension_reason = timezone.now(), (reason or "operator")[:32]
        infra.save(update_fields=["suspended_at", "suspension_reason", "updated_at"])
        dvs.revoke_activation_grants(locked)
        provisioning.fence_domain(locked, reason="suspended")  # queued/in-flight provisioning or renewal can no longer act
        _audit(locked, actor, "suspended", after={"reason": infra.suspension_reason})
    return infra


@transaction.atomic
def restore(domain, actor) -> DomainInfrastructure:
    """Lift an operator suspension. A *disconnected* domain is never restored this way (use ``reconnect``), and nothing is restored
    unless the domain is still verified, not retired and its store is active; ``is_primary`` is never touched here.
    Global lock order: DomainRegistry -> StoreDomain -> DomainInfrastructure."""
    require(actor, P_SUSPEND)
    history.lock_host(domain.hostname)
    locked = StoreDomain.objects.select_for_update(of=("self",)).select_related("store").get(pk=domain.pk)
    infra = DomainInfrastructure.objects.select_for_update().get_or_create(domain=locked)[0]
    if infra.suspended_at is None:
        return infra
    if infra.suspension_reason == "disconnected":
        raise ActionError("این دامنه قطع شده است؛ برای اتصال دوباره از «اتصال مجدد» استفاده کنید.")
    if locked.retired_at is not None or not locked.ownership_proved or locked.store.status != Store.Status.ACTIVE:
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
        history.lock_host(domain.hostname)
        locked = StoreDomain.objects.select_for_update(of=("self",)).select_related("store").get(pk=domain.pk)
        infra = DomainInfrastructure.objects.select_for_update().get_or_create(domain=locked)[0]
        if infra.suspension_reason != "disconnected" or infra.suspended_at is None:
            raise ActionError("این دامنه در وضعیت «قطع‌شده» نیست.")
        if locked.retired_at is not None or not locked.ownership_proved or locked.store.status != Store.Status.ACTIVE:
            raise ActionError("مالکیت تأییدشده و فروشگاه فعال برای اتصال مجدد لازم است.")
        if locked.routing_status != StoreDomain.RoutingStatus.CONNECTED:
            raise ActionError("DNS دامنه هنوز به راستیسی اشاره نمی‌کند؛ ابتدا بررسی DNS را انجام دهید.")
        if infra.state not in (Infra.REMOVED, Infra.NOT_PROVISIONED) or (infra.dns_last_summary or {}).get("pending_edge_cleanup"):
            raise ActionError("حذف زیرساخت قبلی هنوز کامل نشده است؛ تا تأیید حذف نهایی، اتصال مجدد مجاز نیست.")
        infra.suspended_at, infra.suspension_reason = None, ""
        infra.save(update_fields=["suspended_at", "suspension_reason", "updated_at"])
        _audit(locked, actor, "reconnected")
    return start_provisioning(locked, actor)


def _disconnect_domain_core(domain, actor, *, audit_source: str = "operator") -> dict:
    """Shared safe disconnection: stop serving, restore fallback platform address, fence obsolete edge jobs,
    and record durable pending_edge_cleanup intent if queuing REMOVE fails."""
    now = timezone.now()
    with transaction.atomic():
        history.lock_hosts(StoreDomain.objects.filter(store_id=domain.store_id).values_list("hostname", flat=True))
        locked = StoreDomain.objects.select_for_update(of=("self",)).select_related("store").get(pk=domain.pk)
        if audit_source == "merchant":
            dvs._require_current_owner(actor, locked.store)
        restored_to = ""
        if locked.is_primary:
            fallback = dvs.eligible_platform_fallback(locked.store, exclude_pk=locked.pk, for_update=True)
            if fallback is None or locked.store.status != Store.Status.ACTIVE:
                raise ActionError("نشانی جایگزین فعالی برای فروشگاه یافت نشد؛ پیش از قطع دامنه اصلی، نشانی جایگزین لازم است.")
            locked.is_primary = False
            locked.save(update_fields=["is_primary", "updated_at"])
            if fallback is not None:
                fallback.is_primary = True
                fallback.save(update_fields=["is_primary", "updated_at"])
                restored_to = fallback.hostname
        infra = DomainInfrastructure.objects.select_for_update().get_or_create(domain=locked)[0]
        dvs.revoke_activation_grants(locked)
        provisioning.fence_domain(locked, reason="disconnected")
        infra.refresh_from_db()
        infra.suspended_at, infra.suspension_reason = now, "disconnected"
        infra.dns_monitor_state, infra.dns_next_check_at = monitor.CANCELLED, None
        needs_cleanup = infra.state not in (Infra.NOT_PROVISIONED, Infra.REMOVED)
        update_fields = ["suspended_at", "suspension_reason", "dns_monitor_state", "dns_next_check_at", "updated_at"]
        if needs_cleanup:
            summary = dict(infra.dns_last_summary or {})
            summary["pending_edge_cleanup"] = {
                "requested_at": now.isoformat(),
                "reason": "pending_enqueue",
                "edge_generation": int(infra.edge_generation),
            }
            infra.dns_last_summary = summary
            update_fields.append("dns_last_summary")
        infra.save(update_fields=update_fields)
        _audit(locked, actor, "disconnected", after={"restored_primary": restored_to, "source": audit_source})
        disconnect_gen = int(infra.edge_generation)
    queued, cleanup_reason, pending_left = _enqueue_disconnect_cleanup(
        domain_id=locked.pk,
        intent_gen=disconnect_gen,
        actor=actor,
    )
    return {
        "restored_primary": restored_to,
        "edge_removal_queued": queued,
        "edge_cleanup_pending": bool(pending_left),
        "edge_cleanup_reason": cleanup_reason,
    }


def disconnect(domain, actor) -> dict:
    """Safe disconnection: stop serving, restore the previous platform address, queue edge removal. Keeps every row and all store data."""
    require(actor, P_SUSPEND)
    return _disconnect_domain_core(domain, actor, audit_source="operator")


def _enqueue_disconnect_cleanup(*, domain_id: int, intent_gen: int, actor=None) -> tuple[bool, str, bool]:
    """Single shared generation-fenced REMOVE enqueue helper used by both immediate disconnect and retry worker.
    Locks StoreDomain BEFORE DomainInfrastructure and checks generation + disconnected state atomically with enqueue.
    Returns ``(queued, error_reason, pending_left)``."""
    with transaction.atomic():
        history.lock_id(domain_id)
        locked_domain = StoreDomain.objects.select_for_update(of=("self",)).get(pk=domain_id)
        infra = DomainInfrastructure.objects.select_for_update().filter(domain=locked_domain).first()
        if infra is None:
            return False, "", False
        summary = dict(infra.dns_last_summary or {})
        pending = summary.get("pending_edge_cleanup")
        has_matching_pending = isinstance(pending, dict) and int(pending.get("edge_generation", -1)) == intent_gen
        if (
            infra.state in (Infra.NOT_PROVISIONED, Infra.REMOVED)
            or infra.suspension_reason != "disconnected"
            or int(infra.edge_generation) != intent_gen
        ):
            if has_matching_pending:
                summary.pop("pending_edge_cleanup", None)
                infra.dns_last_summary = summary
                infra.save(update_fields=["dns_last_summary", "updated_at"])
            return False, "stale_intent_cleared", False
        try:
            op, _created = provisioning.request_operation(domain=locked_domain, kind=DomainOperation.Kind.REMOVE, actor=actor)
        except provisioning.ProvisioningError as exc:
            if has_matching_pending:
                pending["reason"] = exc.code
                pending["status"] = "pending_enqueue"
                summary["pending_edge_cleanup"] = pending
                infra.dns_last_summary = summary
                infra.save(update_fields=["dns_last_summary", "updated_at"])
            return False, exc.code, has_matching_pending
        if isinstance(pending, dict):
            pending["status"] = "queued"
            pending["reason"] = "awaiting_remove_completion"
            pending["operation_id"] = str(op.operation_id)
            pending["edge_generation"] = int(op.generation)
            summary["pending_edge_cleanup"] = pending
            infra.dns_last_summary = summary
            infra.save(update_fields=["dns_last_summary", "updated_at"])
        return True, "", True


def process_pending_edge_cleanups(*, limit: int = 50) -> dict:
    """Retry durable generation-fenced ``pending_edge_cleanup`` intents written during disconnect.
    Clears an intent ONLY after REMOVE is successfully queued or when the intent is proven obsolete
    (already removed or generation advanced)."""
    counts = {"checked": 0, "queued": 0, "cleared_stale": 0, "deferred": 0}
    candidates = DomainInfrastructure.objects.filter(
        domain__isnull=False, dns_last_summary__has_key="pending_edge_cleanup"
    ).select_related("domain").order_by("updated_at")[:limit]
    for cand in list(candidates):
        counts["checked"] += 1
        pending = (cand.dns_last_summary or {}).get("pending_edge_cleanup")
        if not isinstance(pending, dict):
            continue
        if pending.get("status") == "queued" and pending.get("operation_id"):
            still_active = DomainOperation.objects.filter(
                operation_id=pending["operation_id"], status__in=DomainOperation.ACTIVE_STATUSES,
            ).exists()
            if still_active:
                counts["deferred"] += 1
                continue
        intent_gen = int(pending.get("edge_generation", -1))
        queued, reason, _pending_left = _enqueue_disconnect_cleanup(domain_id=cand.domain_id, intent_gen=intent_gen, actor=None)
        if queued:
            counts["queued"] += 1
        elif reason == "stale_intent_cleared":
            counts["cleared_stale"] += 1
        else:
            counts["deferred"] += 1
    return counts


def merchant_cancel_pending_domain(*, store: Store, domain: StoreDomain, actor) -> StoreDomain:
    """Idempotent cancellation of an unused, unverified custom-domain reservation by the current store owner."""
    from apps.stores.models import DomainAssistRequest
    from apps.stores.services import domain_assist_service as assist

    now = timezone.now()
    with transaction.atomic():
        registry = history.lock_host(domain.hostname)
        dvs._require_current_owner(actor, store)
        if store.ownership_periods.filter(original_domain_id=domain.pk, ended_at__isnull=False).exists():
            return domain
        locked = StoreDomain.objects.select_for_update(of=("self",)).select_related("store").get(pk=domain.pk)
        if locked.store_id != store.pk or locked.domain_type != StoreDomain.DomainType.CUSTOM_DOMAIN:
            raise ActionError("دامنه یافت نشد.")
        if locked.released_at is not None:
            return locked  # idempotent
        if locked.is_primary or locked.ownership_proved or locked.retired_at is not None:
            raise ActionError("دامنه تأییدشده یا اصلی را نمی‌توان لغو کرد؛ برای قطع آن از «قطع دامنه» استفاده کنید.")
        history.dependencies(locked)
        for active_req in DomainAssistRequest.objects.select_for_update().filter(domain=locked, status__in=DomainAssistRequest.ACTIVE_STATUSES):
            assist.cancel(active_req, actor, by_customer=True, now=now)
        dvs._release_unverified_reservation_locked(
            locked, actor=actor, reason="merchant_cancelled", registry=registry, locked=history.dependencies(locked),
            action_code="store.custom_domain_cancelled", ref_now=now,
        )
        return locked


def merchant_disconnect_domain(*, store: Store, domain: StoreDomain, actor, confirmed: bool = False) -> dict:
    """Owner-authorized safe disconnection of a verified/active custom domain with explicit confirmation and safe fallback."""
    dvs._require_current_owner(actor, store)
    if domain.store_id != store.pk or domain.domain_type != StoreDomain.DomainType.CUSTOM_DOMAIN:
        raise ActionError("دامنه یافت نشد.")
    if not confirmed:
        raise ActionError("برای قطع دامنه باید تأیید صریح انجام شود.")
    if domain.retired_at is not None or domain.released_at is not None:
        raise ActionError("این دامنه دیگر فعال نیست.")
    return _disconnect_domain_core(domain, actor, audit_source="merchant")


def merchant_reconnect_domain(*, store: Store, domain: StoreDomain, actor) -> StoreDomain:
    """Owner-authorized reconnect after disconnection. Returns domain to PRE-ACTIVATION (fresh readiness + fresh OTP required)."""
    dvs._require_current_owner(actor, store)
    with transaction.atomic():
        history.lock_host(domain.hostname)
        dvs._require_current_owner(actor, store)
        locked = StoreDomain.objects.select_for_update(of=("self",)).select_related("store").get(pk=domain.pk)
        if locked.store_id != store.pk or locked.domain_type != StoreDomain.DomainType.CUSTOM_DOMAIN:
            raise ActionError("دامنه یافت نشد.")
        infra = DomainInfrastructure.objects.select_for_update().get_or_create(domain=locked)[0]
        if infra.suspension_reason != "disconnected" or infra.suspended_at is None:
            raise ActionError("این دامنه در وضعیت «قطع‌شده» نیست.")
        if locked.retired_at is not None or locked.released_at is not None or not locked.ownership_proved or locked.store.status != Store.Status.ACTIVE:
            raise ActionError("مالکیت تأییدشده و فروشگاه فعال برای اتصال مجدد لازم است.")
        if infra.state not in (Infra.REMOVED, Infra.NOT_PROVISIONED) or (infra.dns_last_summary or {}).get("pending_edge_cleanup"):
            raise ActionError("حذف زیرساخت قبلی هنوز کامل نشده یا ناموفق است؛ تا تأیید حذف نهایی، اتصال مجدد مجاز نیست.")
        dvs.revoke_activation_grants(locked)
        summary = dict(infra.dns_last_summary or {})
        summary.pop("pending_edge_cleanup", None)
        summary.pop("identity_check", None)
        infra.suspended_at, infra.suspension_reason = None, ""
        infra.dns_last_summary = summary
        infra.save(update_fields=["suspended_at", "suspension_reason", "dns_last_summary", "updated_at"])
        locked.is_primary = False
        locked.routing_status = StoreDomain.RoutingStatus.UNCHECKED
        locked.routing_checked_at = None
        locked.tls_status = StoreDomain.TlsStatus.UNCHECKED
        locked.tls_checked_at = None
        locked.save(update_fields=["is_primary", "routing_status", "routing_checked_at", "tls_status", "tls_checked_at", "updated_at"])
        _audit(locked, actor, "reconnected", after={"source": "merchant"})
    monitor.start_monitoring(locked)
    return locked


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


# --- operational overview ------------------------------------------------------------------------------------------------
STUCK_AFTER = timedelta(minutes=30)
CYCLE_STALE_AFTER = timedelta(minutes=10)


def _readiness(status: str, key: str, label: str, detail: str, guidance: str = "") -> dict:
    return {"key": key, "label": label, "status": status, "detail": detail, "guidance": guidance}


def operations_overview(now=None) -> dict:
    """What the platform owner needs to run the domain feature WITHOUT a terminal: whether the edge is alive, what is queued or stuck, when the
    last full cycle succeeded, what the monitors are doing, which certificates have problems, whether the configuration is ready, which features
    are really available and what to do next. Every number comes from stored state or from the same functions the cron jobs use; secrets
    (tokens, addresses of the spool, keys, the environment file) are never included, only whether something is configured."""
    from django.conf import settings

    from apps.stores.services import domain_assist_service as assist
    from apps.stores.services import domain_health_service as health
    from apps.stores.services import domain_job_service as jobs
    from apps.stores.services import domain_provider_connection as provider_connection
    from apps.stores.services import edge_spool
    from apps.stores.services.connection_targets import load_connection_targets

    now = now or timezone.now()
    flag = lambda name: bool(getattr(settings, name, False))  # noqa: E731

    # agent
    beat = edge_spool.agent_health(now=now.timestamp())
    agent = {
        "configured": beat.configured, "alive": beat.alive, "age_seconds": beat.age_seconds, "nginx_ok": beat.nginx_ok,
        "managed_domains": beat.managed_domains, "reason": beat.reason,
        "heartbeat_at": (now - timedelta(seconds=beat.age_seconds)) if beat.age_seconds is not None else None,
    }

    # operations
    active = DomainOperation.objects.filter(status__in=DomainOperation.ACTIVE_STATUSES)
    stuck_qs = active.filter(not_before__lt=now - STUCK_AFTER)
    oldest = stuck_qs.order_by("not_before").values_list("not_before", flat=True).first()
    operations = {
        "pending": active.filter(status=DomainOperation.Status.PENDING).count(), "submitted": active.filter(status=DomainOperation.Status.SUBMITTED).count(),
        "dispatchable": active.filter(status=DomainOperation.Status.PENDING, not_before__lte=now).count(),
        "stuck": stuck_qs.count(), "oldest_stuck_minutes": int((now - oldest).total_seconds() // 60) if oldest else 0,
        "failed_24h": DomainOperation.objects.filter(status__in=(DomainOperation.Status.FAILED, DomainOperation.Status.EXPIRED), finished_at__gte=now - timedelta(hours=24)).count(),
    }

    # last processing cycle
    cycle_row = jobs.last_run(jobs.EDGE_JOB)
    cycle = {
        "last_success_at": cycle_row.last_success_at if cycle_row else None, "status": cycle_row.last_status if cycle_row else "",
        "consecutive_failures": cycle_row.consecutive_failures if cycle_row else 0, "never_ran": cycle_row is None or cycle_row.last_success_at is None,
        "stale": cycle_row is None or cycle_row.last_success_at is None or now - cycle_row.last_success_at > CYCLE_STALE_AFTER,
    }

    # DNS monitor
    waiting = DomainInfrastructure.objects.filter(dns_monitor_state=monitor.WAITING)
    dns_monitor = {
        "enabled": flag("RASTISI_DNS_MONITOR_ENABLED"), "waiting": waiting.count(), "due": monitor.due_count(now=now),
        "next_check_at": waiting.filter(dns_next_check_at__gt=now).order_by("dns_next_check_at").values_list("dns_next_check_at", flat=True).first(),
        "expired": DomainInfrastructure.objects.filter(dns_monitor_state=monitor.EXPIRED).count(),
    }

    # health monitor
    health_row = jobs.last_run(jobs.HEALTH_JOB)
    backlog = health.backlog(now)
    spd = ((health_row.last_report or {}).get("avg_seconds_per_domain") if health_row else None)
    run_seconds = int(((health_row.last_report or {}).get("run_seconds_budget") if health_row else 0) or 240)
    capacity = health.capacity(
        backlog["active"], workers=int(getattr(settings, "RASTISI_DOMAIN_HEALTH_WORKERS", 8)),
        batch_limit=int(getattr(settings, "RASTISI_DOMAIN_HEALTH_BATCH_LIMIT", 600)), run_seconds=run_seconds, seconds_per_domain=spd)
    health_status = {
        "enabled": flag("RASTISI_DOMAIN_HEALTH_ENABLED"), "backlog": backlog, "capacity": capacity, "summary": health.summary(now),
        "last_success_at": health_row.last_success_at if health_row else None, "last_status": health_row.last_status if health_row else "",
        "last_elapsed_seconds": (health_row.last_report or {}).get("elapsed_seconds") if health_row else None,
    }

    # certificates
    cert_filter = Q(renewal_failures__gt=0) | Q(last_error_category__in=CERT_ERROR_CATEGORIES) | Q(certificate_not_after__lte=now, certificate_not_after__isnull=False)
    problems = list(
        DomainInfrastructure.objects.filter(domain__domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN, domain__retired_at__isnull=True, domain__released_at__isnull=True).filter(cert_filter)
        .select_related("domain").order_by("certificate_not_after", "pk")[:10]
    )
    certificates = {
        "problems": [{
            "domain_id": i.domain_id, "hostname": i.domain.hostname, "renewal_failures": i.renewal_failures, "category": i.last_error_category,
            "expires_at": i.certificate_not_after, "expired": bool(i.certificate_not_after and i.certificate_not_after <= now),
            "next_attempt_at": i.next_renewal_attempt_at,
        } for i in problems],
        "problem_count": DomainInfrastructure.objects.filter(domain__domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN, domain__retired_at__isnull=True, domain__released_at__isnull=True).filter(cert_filter).count(),
        "expiring": DomainInfrastructure.objects.filter(certificate_not_after__gt=now, certificate_not_after__lte=now + provisioning.renew_window()).count(),
    }

    # configuration readiness (booleans and counts only)
    targets = load_connection_targets()
    spool_ok = edge_spool.is_configured()
    import os

    spool_present = bool(spool_ok and os.path.isdir(os.path.join(edge_spool.spool_dir(), "pending")))
    extra_ca = bool(getattr(settings, "RASTISI_PROBE_EXTRA_CA_FILE", ""))
    readiness = [
        _readiness("ok" if spool_ok and spool_present else "error", "edge_spool", "پوشهٔ تبادل با عامل لبه",
                   "پیکربندی و موجود است" if spool_ok and spool_present else ("پیکربندی نشده" if not spool_ok else "پیکربندی شده اما پوشه روی سرور دیده نمی‌شود"),
                   "" if spool_ok and spool_present else "RASTISI_EDGE_SPOOL_DIR را تنظیم و عامل لبه را با install.sh نصب کنید (راهنمای staging، فاز ۲ و ۴)."),
        _readiness("ok" if beat.alive else "error", "agent", "عامل لبه (Nginx و گواهی)",
                   "آنلاین" if beat.alive else (beat.reason or "آفلاین"),
                   "" if beat.alive else "وضعیت تایمر را بررسی کنید: systemctl status rastisi-domain-agent.timer (راهنمای staging، فاز ۶)."),
        _readiness("ok" if targets.configured and not targets.errors else "error", "targets", "مقصد اتصال دامنه‌ها (A / CNAME)",
                   "تنظیم شده" if targets.configured and not targets.errors else ("؛ ".join(targets.errors) or "تنظیم نشده"),
                   "" if targets.configured and not targets.errors else "RASTISI_CUSTOM_DOMAIN_A_TARGETS (و در صورت نیاز CNAME) را تنظیم کنید."),
        _readiness("ok" if not cycle["stale"] else "error", "cron_edge", "زمان‌بند process_domain_edge (هر دقیقه)",
                   "آخرین چرخهٔ موفق ثبت شده" if not cycle["stale"] else "چرخهٔ موفقِ تازه‌ای ثبت نشده",
                   "" if not cycle["stale"] else "خط domain_edge در crontab را نصب کنید و گزارش را ببینید: /var/log/rastisi/domain_edge.log."),
        _readiness("ok" if flag("RASTISI_DYNAMIC_HOST_ADMISSION_ENABLED") else "warn", "admission", "پذیرش میزبانِ دامنه‌های اختصاصی",
                   "فعال" if flag("RASTISI_DYNAMIC_HOST_ADMISSION_ENABLED") else "خاموش",
                   "" if flag("RASTISI_DYNAMIC_HOST_ADMISSION_ENABLED") else "پس از reconcile_custom_domains و نصب عامل، RASTISI_DYNAMIC_HOST_ADMISSION_ENABLED را روشن کنید."),
        _readiness("ok" if dns_monitor["enabled"] else "warn", "dns_monitor", "پایش خودکار DNS",
                   "فعال" if dns_monitor["enabled"] else "خاموش",
                   "" if dns_monitor["enabled"] else "بدون آن راه‌اندازی کاملاً خودکار دامنه ممکن نیست: RASTISI_DNS_MONITOR_ENABLED را روشن کنید."),
        _readiness("ok" if health_status["enabled"] else "warn", "health_monitor", "پایش سلامت دامنه‌های فعال",
                   "فعال" if health_status["enabled"] else "خاموش", "" if health_status["enabled"] else "RASTISI_DOMAIN_HEALTH_ENABLED را پس از آزمون staging روشن کنید."),
        _readiness("warn" if extra_ca else "ok", "probe_trust", "اعتماد به زنجیرهٔ گواهی در بررسی‌ها",
                   "یک CA اضافه (فقط staging) پذیرفته می‌شود" if extra_ca else "فقط CAهای معتبر سیستم",
                   "این تنظیم فقط برای staging است؛ در production حذفش کنید." if extra_ca else ""),
        _readiness("warn" if getattr(settings, "DEBUG", False) else "ok", "debug", "حالت اجرا", "توسعه (DEBUG)" if getattr(settings, "DEBUG", False) else "production",
                   "این محیط production نیست." if getattr(settings, "DEBUG", False) else ""),
    ]

    # features actually available
    provisioning_ready = bool(spool_ok and beat.alive and targets.configured and not targets.errors)
    cloudflare = provider_connection.automation_status("cloudflare")
    features = [
        {"key": "provisioning", "label": "آماده‌سازی خودکار Nginx و گواهی", "available": provisioning_ready,
         "reason": "" if provisioning_ready else "نیازمند: پوشهٔ تبادل، عامل آنلاین و مقصد اتصال"},
        {"key": "dns_monitor", "label": "پایش خودکار DNS", "available": dns_monitor["enabled"], "reason": "" if dns_monitor["enabled"] else "خاموش"},
        {"key": "health_monitor", "label": "پایش سلامت", "available": health_status["enabled"] and not (health_status["capacity"]["known"] and not health_status["capacity"]["sustained"]),
         "reason": "خاموش" if not health_status["enabled"] else ("ظرفیت پایش برای تعداد دامنه‌ها کافی نیست" if health_status["capacity"]["known"] and not health_status["capacity"]["sustained"] else "")},
        {"key": "assisted_connection", "label": "اتصال با کمک کارشناس", "available": True, "reason": ""},
        {"key": "owner_activation_otp", "label": "تأیید نهایی مالک با کد پیامکی (همیشه الزامی)", "available": True, "reason": ""},
        {"key": "provider_automation", "label": "اتصال خودکار با API ارائه‌دهنده (Cloudflare)", "available": bool(cloudflare["available"]),
         "reason": "" if cloudflare["available"] else "در دسترس مشتریان نیست: تأیید با حساب واقعیِ آزمایشی هنوز ثبت نشده است"},
    ]

    revocations = assist.pending_revocations().count()
    guidance = [f"{r['label']}: {r['guidance']}" for r in readiness if r["status"] != "ok" and r["guidance"]]
    if operations["stuck"]:
        guidance.append(f"{operations['stuck']} عملیات بیش از ۳۰ دقیقه مانده است؛ ابتدا عامل لبه و زمان‌بندی را بررسی کنید.")
    if certificates["problem_count"]:
        guidance.append(f"{certificates['problem_count']} دامنه مشکل گواهی دارد؛ جزئیات هر دامنه را ببینید و در صورت لزوم تمدید را دوباره درخواست کنید.")
    if health_status["enabled"] and health_status["capacity"]["known"] and not health_status["capacity"]["sustained"]:
        cap = health_status["capacity"]
        guidance.append(f"با تنظیم فعلی فاصلهٔ واقعیِ پایش حدود {cap['effective_interval_minutes']} دقیقه است (هدف ۱۵ دقیقه): RASTISI_DOMAIN_HEALTH_WORKERS و BATCH_LIMIT را بالا ببرید.")
    if backlog["late"] and health_status["enabled"]:
        guidance.append(f"{backlog['late']} بررسی سلامت عقب افتاده است.")
    if revocations:
        guidance.append(f"{revocations} درخواست کمک بسته شده اما مشتری هنوز لغو دسترسی بیرونی را تأیید نکرده است؛ پیگیری کنید.")
    return {
        "agent": agent, "operations": operations, "cycle": cycle, "dns_monitor": dns_monitor, "health": health_status, "certificates": certificates,
        "readiness": readiness, "features": features, "revocations": revocations, "guidance": guidance,
        "blocking": [r for r in readiness if r["status"] == "error"],
    }
