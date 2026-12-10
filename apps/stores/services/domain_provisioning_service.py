"""Durable, idempotent orchestration of edge provisioning (Phase 2).

Flow, all steps safe to repeat and safe to interrupt:

``request_operation``  validates the **locked, current** state and records a ``DomainOperation`` (one active row per
                       domain+kind, enforced by a partial unique index).
``dispatch_due``       re-validates, then publishes a schema-fixed job file to the edge spool (SUBMITTED).
``collect_results``    reads the agent's result file and applies it: infrastructure state, certificate metadata,
                       ``StoreDomain.tls_*`` fields, audit record, bounded retry with exponential backoff.
``expire_stale``       a SUBMITTED job with no result after its lease is re-queued (new attempt id) or failed.
``schedule_renewals``  queues RENEW for certificates inside the renewal window; failures never touch the live cert.

Nothing here can make a domain the public storefront URL: that stays behind the owner activation flow in
``domain_verification_service`` and its explicit final authorization. Provisioning only prepares the edge.
"""

import logging
import uuid
from datetime import datetime, timedelta, timezone as dt_timezone

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.core.services.audit_service import record_audit_event
from apps.stores.models import DomainInfrastructure, DomainOperation, Store, StoreDomain
from apps.stores.services import edge_spool
from apps.stores.services.connection_targets import load_connection_targets

logger = logging.getLogger(__name__)

BACKOFF_SECONDS = (300, 900, 3600, 21600, 86400)
NON_RETRYABLE = frozenset({
    "invalid_job", "forbidden_hostname", "manual_config_conflict", "capacity_exceeded", "not_managed", "bad_config",
    "tool_missing", "invalid_result", "expired_job", "certbot_failed",
})
Infra = DomainInfrastructure.State
Op = DomainOperation
V = StoreDomain.VerificationStatus


class ProvisioningError(Exception):
    """A precondition failed. ``code`` is stable; the message is safe for operators."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def renew_window() -> timedelta:
    return timedelta(days=int(getattr(settings, "RASTISI_CERT_RENEW_WINDOW_DAYS", 30)))


def _lock_domain(domain_id) -> StoreDomain:
    return StoreDomain.objects.select_for_update(of=("self",)).select_related("store").get(pk=domain_id)


def check_preconditions(domain: StoreDomain, kind: str) -> None:
    """Authoritative current-state checks. ``domain`` must be the locked row."""
    if domain.domain_type != StoreDomain.DomainType.CUSTOM_DOMAIN:
        raise ProvisioningError("not_custom_domain", "only customer custom domains are provisioned at the edge")
    if kind in (Op.Kind.REMOVE, Op.Kind.INSPECT):
        return
    if domain.retired_at is not None:
        raise ProvisioningError("retired", "the domain is retired")
    if domain.verification_status != V.VERIFIED:
        raise ProvisioningError("ownership_not_verified", "domain ownership is not verified")
    from apps.stores.resolution import domain_is_suspended

    if domain_is_suspended(domain):
        raise ProvisioningError("suspended", "the domain is suspended or disconnected; an operator must restore or reconnect it first")
    if domain.store.status != Store.Status.ACTIVE:
        raise ProvisioningError("store_not_active", "the store is not active")
    if kind == Op.Kind.PROVISION:
        targets = load_connection_targets()
        if not targets.configured:
            raise ProvisioningError("platform_config", "; ".join(targets.errors) or "connection targets are not configured")
        if domain.routing_status != StoreDomain.RoutingStatus.CONNECTED:
            raise ProvisioningError("dns_not_connected", "DNS does not yet point at the platform")
    if not edge_spool.is_configured():
        raise ProvisioningError("platform_config", "the edge spool is not configured")


def _ensure_infra(domain: StoreDomain) -> DomainInfrastructure:
    infra, _ = DomainInfrastructure.objects.select_for_update().get_or_create(domain=domain)
    return infra


def _audit(domain, actor, action, **after):
    record_audit_event(
        store=domain.store, actor=actor if getattr(actor, "pk", None) else None, action_code=action,
        object_type="StoreDomain", object_id=domain.pk, object_label=domain.hostname, after=after,
    )


@transaction.atomic
def request_operation(*, domain: StoreDomain, kind: str, actor=None, now=None) -> tuple[DomainOperation, bool]:
    """Idempotently request an edge operation. Returns ``(operation, created)``."""
    now = now or timezone.now()
    locked = _lock_domain(domain.pk)
    check_preconditions(locked, kind)
    existing = Op.objects.select_for_update().filter(domain=locked, kind=kind, status__in=Op.ACTIVE_STATUSES).first()
    if existing is not None:
        return existing, False
    try:
        with transaction.atomic():
            operation = Op.objects.create(
                domain=locked, hostname=locked.hostname, kind=kind, not_before=now,
                requested_by=actor if getattr(actor, "pk", None) else None,
            )
    except IntegrityError:
        return Op.objects.get(domain=locked, kind=kind, status__in=Op.ACTIVE_STATUSES), False
    infra = _ensure_infra(locked)
    try:
        if kind == Op.Kind.PROVISION and infra.state != Infra.CONFIG_PENDING:
            infra.transition_to(Infra.CONFIG_PENDING)
        elif kind == Op.Kind.REMOVE and infra.state not in (Infra.REMOVING, Infra.NOT_PROVISIONED, Infra.REMOVED):
            infra.transition_to(Infra.REMOVING)
    except ValidationError as exc:
        raise ProvisioningError("busy", f"the infrastructure is {infra.state}; wait for the current operation") from exc
    _audit(locked, actor, "store.custom_domain_edge_requested", kind=kind, operation_id=str(operation.operation_id))
    return operation, True


def _backoff(attempt: int, retry_after: int | None = None) -> timedelta:
    base = BACKOFF_SECONDS[min(max(attempt, 1), len(BACKOFF_SECONDS)) - 1]
    return timedelta(seconds=max(base, int(retry_after or 0)))


def dispatch_due(*, now=None, limit: int = 50) -> list[DomainOperation]:
    """Publish due PENDING operations to the spool. Re-validates current state first."""
    now = now or timezone.now()
    dispatched = []
    due = list(Op.objects.filter(status=Op.Status.PENDING, not_before__lte=now).order_by("not_before", "id").values_list("pk", flat=True)[:limit])
    for pk in due:
        with transaction.atomic():
            operation = Op.objects.select_for_update().select_related("domain").filter(pk=pk, status=Op.Status.PENDING).first()
            if operation is None:
                continue
            domain = _lock_domain(operation.domain_id)
            try:
                check_preconditions(domain, operation.kind)
                if operation.kind == Op.Kind.PROVISION:
                    _ensure_infra(domain)
                if operation.hostname != domain.hostname:
                    raise ProvisioningError("stale", "hostname changed since the request")
                job = edge_spool.build_job(op_id=operation.operation_id, kind=operation.kind, hostname=domain.hostname, now=now.timestamp())
                edge_spool.submit_job(job)
            except ProvisioningError as exc:
                _finish(operation, Op.Status.CANCELLED, now, category=exc.code, message=str(exc))
                _set_infra_failed_if_needed(domain, operation, exc.code, str(exc))
                continue
            except edge_spool.EdgeUnavailable as exc:
                logger.warning("edge spool unavailable: %s", exc)
                operation.not_before = now + _backoff(operation.attempt + 1)
                operation.error_category, operation.error_message = "edge_unavailable", "edge spool unavailable"
                operation.save(update_fields=["not_before", "error_category", "error_message", "updated_at"])
                continue
            operation.status = Op.Status.SUBMITTED
            operation.attempt += 1
            operation.submitted_at = now
            operation.expires_at = datetime.fromtimestamp(job["expires_at"], tz=dt_timezone.utc)
            operation.save(update_fields=["status", "attempt", "submitted_at", "expires_at", "updated_at"])
            dispatched.append(operation)
    return dispatched


def _finish(operation, status, now, *, category="", message=""):
    operation.status = status
    operation.finished_at = now
    operation.error_category = category[:40]
    operation.error_message = message[:255]
    operation.save(update_fields=["status", "finished_at", "error_category", "error_message", "result", "updated_at"])


def _set_infra_failed_if_needed(domain, operation, category, message):
    infra = DomainInfrastructure.objects.select_for_update().filter(domain=domain).first()
    if infra is None:
        return
    infra.last_error_category, infra.last_error_message = category[:40], message[:255]
    if operation.kind == Op.Kind.PROVISION and infra.state in (Infra.CONFIG_PENDING, Infra.HTTP_READY, Infra.CERTIFICATE_PENDING):
        infra.state = Infra.FAILED
    infra.save(update_fields=["last_error_category", "last_error_message", "state", "updated_at"])


def _epoch_to_dt(value):
    try:
        return datetime.fromtimestamp(int(value), tz=dt_timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _apply_certificate(domain, infra, result, now):
    cert = result.get("certificate") or {}
    if cert:
        infra.certificate_fingerprint_sha256 = str(cert.get("fingerprint_sha256", ""))[:64]
        infra.certificate_not_before = _epoch_to_dt(cert.get("not_before"))
        infra.certificate_not_after = _epoch_to_dt(cert.get("not_after"))
        infra.certificate_issuer = str(cert.get("issuer", ""))[:255]
    if result.get("config_sha256"):
        infra.config_sha256 = str(result["config_sha256"])[:64]
    if result.get("served_certificate_verified"):
        infra.served_certificate_verified_at = now
        domain.tls_status = StoreDomain.TlsStatus.READY
        domain.tls_checked_at = now
        domain.tls_certificate_expires_at = infra.certificate_not_after
        domain.save(update_fields=["tls_status", "tls_checked_at", "tls_certificate_expires_at", "updated_at"])


def apply_result(operation: DomainOperation, result: dict, *, now=None) -> None:
    """Fold one agent result into the database. Caller holds no locks; this takes them."""
    now = now or timezone.now()
    with transaction.atomic():
        operation = Op.objects.select_for_update().get(pk=operation.pk)
        if operation.status != Op.Status.SUBMITTED or str(operation.operation_id) != str(result.get("op_id")):
            return  # stale or duplicate result: ignore (idempotent)
        domain = _lock_domain(operation.domain_id)
        infra = _ensure_infra(domain)
        history = list(operation.result.get("attempts", []))[-9:]
        summary = {"attempt": operation.attempt, "status": result.get("status"), "category": result.get("category", ""), "steps": result.get("steps", [])}
        history.append(summary)

        if result.get("status") == "succeeded":
            operation.result = {"attempts": history, "steps": result.get("steps", [])}
            _finish(operation, Op.Status.SUCCEEDED, now)
            _on_success(operation, domain, infra, result, now)
            _audit(domain, None, "store.custom_domain_edge_succeeded", kind=operation.kind, steps=result.get("steps", []))
            return

        category = str(result.get("category", "unknown"))[:40]
        message = str(result.get("message", ""))[:255]
        retryable = category not in NON_RETRYABLE and bool(result.get("retryable", True))
        operation.result = {"attempts": history}
        if retryable and operation.attempt < operation.max_attempts and domain_still_eligible(domain, operation.kind):
            operation.status = Op.Status.PENDING
            operation.operation_id = uuid.uuid4()  # a fresh attempt id: the previous result file must never be reused
            operation.not_before = now + _backoff(operation.attempt, result.get("retry_after"))
            operation.error_category, operation.error_message = category, message
            operation.save(update_fields=["status", "operation_id", "not_before", "error_category", "error_message", "result", "updated_at"])
        else:
            _finish(operation, Op.Status.FAILED, now, category=category, message=message)
        _on_failure(operation, domain, infra, category, message, now)
        _audit(domain, None, "store.custom_domain_edge_failed", kind=operation.kind, category=category, attempt=operation.attempt, retry=retryable)


def domain_still_eligible(domain: StoreDomain, kind: str) -> bool:
    try:
        check_preconditions(domain, kind)
    except ProvisioningError:
        return False
    return True


def _on_success(operation, domain, infra, result, now):
    if operation.kind in (Op.Kind.PROVISION, Op.Kind.RENEW):
        _apply_certificate(domain, infra, result, now)
        infra.renewal_failures = 0
        infra.next_renewal_attempt_at = None
        infra.last_error_category = infra.last_error_message = ""
        if infra.state != Infra.CERTIFICATE_READY:
            _walk_to(infra, Infra.CERTIFICATE_READY)
        infra.save()
    elif operation.kind == Op.Kind.REMOVE:
        _walk_to(infra, Infra.REMOVED)
        infra.config_sha256 = ""
        infra.save()
    elif operation.kind == Op.Kind.INSPECT:
        infra.manual_config_detected = bool(result.get("manual_config_detected"))
        cert = result.get("certificate")
        if cert:
            _apply_certificate(domain, infra, {"certificate": cert, "served_certificate_verified": result.get("served_certificate_verified")}, now)
        infra.save()


def _walk_to(infra, target):
    """Move through the explicit transition table (via CONFIG_PENDING where the table requires it)."""
    if infra.state == target:
        return
    try:
        infra.transition_to(target, save=False)
    except ValidationError:  # illegal direct hop: go through the table's intermediate state
        infra.transition_to(Infra.CONFIG_PENDING, save=False)
        infra.transition_to(target, save=False)


def _on_failure(operation, domain, infra, category, message, now):
    infra.last_error_category, infra.last_error_message = category, message
    final = operation.status == Op.Status.FAILED
    if operation.kind == Op.Kind.RENEW:
        infra.renewal_failures += 1  # the currently valid certificate and config are untouched
        infra.next_renewal_attempt_at = operation.not_before if not final else now + _backoff(infra.renewal_failures)
    elif operation.kind == Op.Kind.PROVISION and final and infra.state in (Infra.CONFIG_PENDING, Infra.HTTP_READY, Infra.CERTIFICATE_PENDING):
        infra.transition_to(Infra.FAILED, save=False)
    elif operation.kind == Op.Kind.REMOVE and final and infra.state == Infra.REMOVING:
        infra.transition_to(Infra.FAILED, save=False)
    infra.save()


def collect_results(*, now=None, limit: int = 200) -> int:
    now = now or timezone.now()
    processed = 0
    for operation in Op.objects.filter(status=Op.Status.SUBMITTED).order_by("submitted_at")[:limit]:
        try:
            result = edge_spool.read_result(operation.operation_id)
        except edge_spool.EdgeUnavailable:
            continue
        if result is None:
            continue
        apply_result(operation, result, now=now)
        edge_spool.discard_result(operation.operation_id)
        processed += 1
    return processed


def expire_stale(*, now=None, grace_seconds: int = 120) -> int:
    """SUBMITTED operations whose lease ran out without a result: re-queue with a fresh attempt id, or fail."""
    now = now or timezone.now()
    count = 0
    for pk in list(Op.objects.filter(status=Op.Status.SUBMITTED, expires_at__lt=now - timedelta(seconds=grace_seconds)).values_list("pk", flat=True)):
        with transaction.atomic():
            operation = Op.objects.select_for_update().filter(pk=pk, status=Op.Status.SUBMITTED).first()
            if operation is None:
                continue
            if edge_spool.is_configured() and edge_spool.read_result(operation.operation_id) is not None:
                continue  # the result arrived just now; collect_results will take it
            if operation.attempt < operation.max_attempts:
                operation.status = Op.Status.PENDING
                operation.operation_id = uuid.uuid4()
                operation.not_before = now + _backoff(operation.attempt)
                operation.error_category, operation.error_message = "agent_timeout", "no result from the edge agent before the lease expired"
                operation.save(update_fields=["status", "operation_id", "not_before", "error_category", "error_message", "updated_at"])
            else:
                _finish(operation, Op.Status.EXPIRED, now, category="agent_timeout", message="no result from the edge agent")
            count += 1
    return count


def certificate_state(infra: DomainInfrastructure, now=None) -> str:
    """ok | renew_due | warning | critical | expired | none — thresholds fixed at 30/14/7 days."""
    now = now or timezone.now()
    if infra.certificate_not_after is None:
        return "none"
    remaining = infra.certificate_not_after - now
    if remaining <= timedelta(0):
        return "expired"
    if remaining <= timedelta(days=7):
        return "critical"
    if remaining <= timedelta(days=14):
        return "warning"
    if remaining <= renew_window():
        return "renew_due"
    return "ok"


def schedule_renewals(*, now=None, limit: int = 200) -> int:
    """Queue RENEW for managed certificates inside the renewal window. Adopted manual certificates are left to their owner."""
    now = now or timezone.now()
    queued = 0
    candidates = DomainInfrastructure.objects.filter(
        state=Infra.CERTIFICATE_READY, certificate_not_after__lte=now + renew_window(),
    ).exclude(config_sha256="").select_related("domain", "domain__store").order_by("certificate_not_after")[:limit]
    for infra in candidates:
        if infra.next_renewal_attempt_at is not None and infra.next_renewal_attempt_at > now:
            continue
        try:
            _, created = request_operation(domain=infra.domain, kind=Op.Kind.RENEW, now=now)
        except ProvisioningError:
            continue
        queued += int(created)
    return queued


def run_cycle(*, now=None) -> dict:
    """One scheduler tick (``manage.py process_domain_edge``): collect, expire, renew, dispatch."""
    now = now or timezone.now()
    collected = collect_results(now=now)
    expired = expire_stale(now=now)
    renewals = schedule_renewals(now=now)
    dispatched = len(dispatch_due(now=now))
    return {"collected": collected, "expired": expired, "renewals_queued": renewals, "dispatched": dispatched}
