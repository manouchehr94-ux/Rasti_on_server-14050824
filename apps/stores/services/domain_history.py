"""Ownership transactions. Call lock_host BEFORE reading the domain for update.

The registry survives a release. Never follow an old domain id by looking up
its hostname again. Network work belongs outside these transactions.
"""
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.stores.hostnames import normalize_hostname
from apps.stores.models import (
    DomainAssistRequest, DomainInfrastructure, DomainOperation,
    DomainOwnershipChallenge, DomainOwnershipEvent, DomainOwnershipPeriod, DomainRegistry, StoreDomain,
)


def lock_host(host):
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError("Ownership lock requires an atomic block")
    key = normalize_hostname(host)
    row, _ = DomainRegistry.objects.select_for_update().get_or_create(hostname=key)
    return row


def lock_hosts(hosts):
    return [lock_host(host) for host in sorted({normalize_hostname(h) for h in hosts})]


def lock_id(pk):
    host = StoreDomain.objects.filter(pk=pk).values_list("hostname", flat=True).first()
    if host:
        registry = lock_host(host)
        if StoreDomain.objects.filter(pk=pk, hostname=host).exists():
            return registry


def event(period, kind, actor=None, *, previous=None, reason="", simulated=False, correlation=None):
    return DomainOwnershipEvent.objects.create(
        period=period, hostname=period.hostname, store_id=period.store_id,
        actor_id=getattr(actor, "pk", None), event_type=kind, source="domain_service",
        previous_state=period.state if previous is None else previous, new_state=period.state,
        reason=reason, evidence={"simulated": True} if simulated else {},
        **({"correlation_id": correlation} if correlation else {}),
    )


def current(domain, registry, actor=None):
    """Domain and registry already locked, or a new row owned by this transaction."""
    if registry.hostname != domain.hostname:
        raise ValueError("Wrong registry")
    period = DomainOwnershipPeriod.objects.select_for_update().filter(current_domain=domain).first()
    if period:
        if (period.store_id, period.hostname, period.generation) != (
            domain.store_id, registry.hostname, registry.generation
        ):
            raise ValueError("Stale ownership binding")
        return period
    registry.generation += 1
    registry.save(update_fields=["generation", "updated_at"])
    ttl = settings.RASTISI_UNVERIFIED_DOMAIN_CLAIM_TTL_HOURS
    period = DomainOwnershipPeriod.objects.create(
        hostname=domain.hostname, store_id=domain.store_id, original_domain_id=domain.pk,
        current_domain=domain, generation=registry.generation, started_at=domain.created_at,
        reservation_expires_at=domain.created_at + timedelta(hours=ttl) if ttl > 0 else None,
        state="proved" if domain.verified_at else "reserved", verified_at=domain.verified_at,
        requested_by_id=getattr(actor, "pk", None),
    )
    event(period, "reservation_created", actor, previous="")
    return period


def edge_attempt(period, operation):
    """Record the exact local binding before a new attempt can reach the agent."""
    DomainOwnershipEvent.objects.create(
        period=period, hostname=period.hostname, store_id=period.store_id,
        event_type="edge_dispatch", source="edge_spool", correlation_id=operation.operation_id,
        previous_state=period.state, new_state=period.state, evidence={
            "operation_pk": operation.pk, "attempt": operation.attempt, "kind": operation.kind,
            "edge_generation": operation.generation, "ownership_generation": period.generation,
            "domain_id": operation.domain_id,
        },
    )


def proof(period, actor, observed, simulated=False):
    previous = period.state
    event(period, "dns_proof_observed", actor, simulated=simulated)
    period.state = "proved"
    period.verified_at = observed
    period.verification_method = "simulated" if simulated else "dns_txt"
    period.evidence = {"simulated": bool(simulated)}
    period.save()
    event(period, "ownership_verified", actor, previous=previous, simulated=simulated)


def record(domain, action, actor):
    period = DomainOwnershipPeriod.objects.filter(current_domain=domain, store_id=domain.store_id).first()
    if period:
        previous = period.state
        if action == "retired" and previous != "retired":
            period.state = "retired"
            period.save(update_fields=["state", "updated_at"])
        event(period, action, actor, previous=previous)


def dependencies(domain):
    """Lock lower tiers once before touching periods and challenges."""
    infra = DomainInfrastructure.objects.select_for_update().filter(domain=domain).first()
    operations = list(DomainOperation.objects.select_for_update().filter(domain=domain).order_by("pk"))
    requests = list(DomainAssistRequest.objects.select_for_update().filter(domain=domain).order_by("pk"))
    return infra, operations, requests


def blocked(infra, operations, requests):
    # The existing agent cannot prove termination of previously dispatched I/O.
    # An expired lease, FAILED status, or a cancellation marker is insufficient.
    return bool(
        (infra and (infra.state != "not_provisioned" or infra.suspended_at or
                    (infra.dns_last_summary or {}).get("pending_edge_cleanup")))
        or any(op.status not in ("failed", "cancelled") or op.submitted_at or op.attempt for op in operations)
        or any(r.status in r.ACTIVE_STATUSES or r.external_access not in ("not_used", "revoked_confirmed")
               or any(e.get("status") not in ("failed", "committed")
                      for e in r.completion_evidence.get("journal", [])) for r in requests)
    )


def sender_busy(period):
    finished = period.events.filter(event_type="sender_finished").values("correlation_id")
    return period.events.filter(event_type="sender_started").exclude(correlation_id__in=finished).exists()


def close(domain, actor, reason, now, registry, locked):
    """Detach all history before retiring just the operational row. Fail on any extra relation."""
    from apps.notifications.models_email import EmailSenderIdentity
    from .domain_verification_service import DomainVerificationError

    infra, operations, requests = locked
    period = current(domain, registry)
    grants = domain.activation_grants.all()
    mail = EmailSenderIdentity.objects.filter(domain=domain)
    if (period.state != "reserved" or sender_busy(period) or blocked(*locked) or domain.ownership_proved
            or domain.verified_at or domain.retired_at or domain.is_primary or domain.domain_type != "custom_domain"
            or any(r.store_id != domain.store_id or r.hostname != domain.hostname for r in requests)
            or any(op.hostname != domain.hostname for op in operations)
            or grants.exclude(store_id=domain.store_id, hostname=domain.hostname).exists()
            or grants.filter(consumed_at__isnull=False).exists()
            or DomainOwnershipChallenge.objects.filter(consumed_domain=domain).exists()
            or mail.exclude(store_id=domain.store_id).exists()):
        raise DomainVerificationError("آزادسازی امن این رزرو ممکن نیست.")
    period.sender_identity_id = mail.values_list("pk", flat=True).first()
    mail.update(domain=None, status="inactive", next_check_at=None)
    grants.filter(revoked_at=None).update(revoked_at=now)
    if infra or operations:
        from .domain_provisioning_service import _fence_after_commit

        registry.edge_floor = max(registry.edge_floor, infra.edge_generation if infra else 0,
                                  *(op.generation for op in operations)) + 1
        registry.save(update_fields=["edge_floor", "updated_at"])
        _fence_after_commit(domain.hostname, registry.edge_floor)
    if infra:
        infra.edge_generation = registry.edge_floor
        infra.dns_monitor_state = "cancelled"
        infra.dns_next_check_at = None
        infra.save(update_fields=["edge_generation", "dns_monitor_state", "dns_next_check_at"])
    for qs in (DomainInfrastructure.objects.filter(domain=domain), DomainOperation.objects.filter(domain=domain),
               DomainAssistRequest.objects.filter(domain=domain), grants):
        if qs.exclude(period=None).exclude(period=period).exists():
            raise DomainVerificationError("دورهٔ مالکیت ناسازگار است.")
        qs.update(period=period, domain=None)
    period.ended_at = now
    period.current_domain = None
    period.release_reason = reason
    period.released_by_id = getattr(actor, "pk", None)
    period.state = "expired" if reason == "stale_unverified_claim_expired" else "released"
    period.save()
    event(period, "reservation_" + period.state, actor, previous="reserved", reason=reason)
    for rel in domain._meta.related_objects:
        if rel.related_model.objects.filter(**{rel.field.attname: domain.pk}).exists():
            raise DomainVerificationError("وابستگی تاریخی منتقل نشده است.")
    count, _ = StoreDomain.objects.filter(pk=domain.pk, store_id=period.store_id).delete()
    if count != 1:
        raise DomainVerificationError("انتقال دامنه ناقص است.")
    domain.released_at = now
    return period
