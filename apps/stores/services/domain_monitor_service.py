"""Automatic DNS propagation monitoring for custom domains (Phase 3.7).

After a customer submits a domain the platform keeps checking by itself; nobody has to press "verify" repeatedly.

* Backoff schedule: 1, 2, 5, 10, 30 min, 1, 2, 4, 6 h (then every 6 h) until ``MONITOR_LIFETIME`` (7 days) expires.
* A manual re-check is always possible but rate-limited (``MANUAL_MIN_INTERVAL``).
* Ownership is only ever *gained* here, through the existing ``check_dns_verification``. No code path in this module lowers
  ``verification_status``, retires a domain or removes anything: a resolver outage only reschedules the next check.
* Canonical lock order: always lock ``StoreDomain`` BEFORE ``DomainInfrastructure`` to prevent deadlocks with verification/provisioning.
* Network I/O runs strictly outside any DB transaction; state is re-validated under locks after I/O so stale results are discarded.
* When DNS shows the platform targets and ownership is verified, the next internal step (edge provisioning) is requested
  automatically. If provisioning enqueue raises a retryable ``ProvisioningError``, monitoring stays ``WAITING`` with bounded backoff
  rather than silently stopping. Public activation stays with the owner.
"""

import logging
import time
from dataclasses import dataclass, field
from datetime import timedelta

from . import domain_history as history
from django.db import transaction
from django.utils import timezone

from apps.stores.models import DomainInfrastructure, DomainOperation, Store, StoreDomain
from apps.stores.services import dns_diagnostics as dd
from apps.stores.services import domain_provisioning_service as provisioning
from apps.stores.services.connection_targets import load_connection_targets
from apps.stores.services.domain_verification_service import (
    VERIFICATION_VALUE_PREFIX, DomainVerificationError, check_dns_verification, verification_record_name, require_domain_entitlement,
)

logger = logging.getLogger(__name__)

SCHEDULE_SECONDS = (60, 120, 300, 600, 1800, 3600, 7200, 14400, 21600)
MONITOR_LIFETIME = timedelta(days=7)
MANUAL_MIN_INTERVAL = timedelta(seconds=30)
WAITING, READY, EXPIRED, CANCELLED, IDLE = "waiting", "ready", "expired", "cancelled", "idle"
V = StoreDomain.VerificationStatus
#: ProvisioningError codes where provisioning is NOT missing (e.g. already queued or edge intentionally unconfigured in dev).
_NON_RETRYABLE_PROVISION_CODES = {"already_pending", "already_active", "edge_not_configured"}


class RecheckTooSoon(Exception):
    def __init__(self, retry_in_seconds: int):
        super().__init__(f"retry in {retry_in_seconds}s")
        self.retry_in_seconds = retry_in_seconds


@dataclass
class MonitorResult:
    outcome: str  # waiting | ready | expired | cancelled | skipped
    issues: list = field(default_factory=list)
    next_check_at: object = None
    provisioning_requested: bool = False

    @property
    def customer_messages(self) -> list:
        return [i.customer_message for i in self.issues]


def _next_delay(attempts: int) -> timedelta:
    return timedelta(seconds=SCHEDULE_SECONDS[min(max(attempts - 1, 0), len(SCHEDULE_SECONDS) - 1)])


def start_monitoring(domain: StoreDomain, *, now=None) -> DomainInfrastructure:
    """Begin (or restart) automatic checks. Idempotent; never touches ownership or edge state."""
    now = now or timezone.now()
    with transaction.atomic():
        history.lock_host(domain.hostname)
        locked = StoreDomain.objects.select_for_update().get(pk=domain.pk)
        infra, _ = DomainInfrastructure.objects.select_for_update().get_or_create(domain=locked)
        if infra.dns_monitor_state != WAITING:
            infra.dns_monitor_state = WAITING
            infra.dns_check_attempts = 0
            infra.dns_monitor_expires_at = now + MONITOR_LIFETIME
        infra.dns_next_check_at = now
        infra.save()
    return infra


@transaction.atomic
def cancel_monitoring(domain: StoreDomain) -> None:
    history.lock_host(domain.hostname)
    if not StoreDomain.objects.select_for_update().filter(pk=domain.pk, store_id=domain.store_id).exists():
        return
    DomainInfrastructure.objects.filter(domain=domain).update(dns_monitor_state=CANCELLED, dns_next_check_at=None)


def build_expected(domain: StoreDomain, *, identity_ok: bool = False) -> dd.ExpectedDns:
    targets = load_connection_targets()
    pending = domain.verification_status == V.PENDING and bool(domain.verification_token)
    return dd.ExpectedDns(
        verification_name=verification_record_name(domain.hostname) if pending else "",
        verification_value=f"{VERIFICATION_VALUE_PREFIX}{domain.verification_token}" if pending else "",
        a_targets=targets.a_targets, aaaa_targets=targets.aaaa_targets, cname_target=targets.cname_target,
        targets_configured=targets.configured, identity_ok=identity_ok,
    )


def summarize_discovery(discovery: dd.DomainDiscovery, issues) -> dict:
    """Bounded, non-secret observation snapshot for operators (no tokens, no customer data)."""
    return {
        "zone": discovery.zone, "ns": list(discovery.ns_names)[:8], "a": list(discovery.terminal_a)[:8],
        "aaaa": list(discovery.terminal_aaaa)[:8], "cname": list(discovery.cname_chain)[:8], "signed": discovery.signed,
        "caa": list(discovery.caa)[:8], "reachable_ns": list(discovery.reachable_servers)[:8],
        "lame_ns": [[n, r] for n, r in discovery.lame_servers][:8], "rejected_ns": [[n, r] for n, r in discovery.rejected_nameservers][:8],
        "issues": [{"code": i.code, "severity": i.severity, "detail": i.detail[:200]} for i in issues][:12],
    }


def _eligible(domain: StoreDomain) -> bool:
    return (
        domain.domain_type == StoreDomain.DomainType.CUSTOM_DOMAIN
        and domain.retired_at is None
        and domain.released_at is None
        and domain.store.status == Store.Status.ACTIVE
    )


def check_now(domain: StoreDomain, client, *, now=None, manual: bool = False) -> MonitorResult:
    """One diagnostic pass. Network I/O happens outside any transaction or row lock; locks StoreDomain BEFORE DomainInfrastructure."""
    now = now or timezone.now()
    domain = StoreDomain.objects.select_related("store").filter(pk=domain.pk, store_id=domain.store_id).first()
    if domain is None:
        return MonitorResult("cancelled")
    infra = DomainInfrastructure.objects.filter(domain=domain).first()
    if not _eligible(domain):
        cancel_monitoring(domain)
        return MonitorResult("cancelled")
    if manual and infra and infra.dns_last_checked_at and now - infra.dns_last_checked_at < MANUAL_MIN_INTERVAL:
        raise RecheckTooSoon(int((MANUAL_MIN_INTERVAL - (now - infra.dns_last_checked_at)).total_seconds()) + 1)

    snap_store_id = domain.store_id
    snap_hostname = domain.hostname
    snap_token = domain.verification_token
    snap_status = domain.verification_status
    snap_generation = int(infra.edge_generation) if infra is not None else None

    expected = build_expected(domain)
    discovery = dd.discover(domain.hostname, client, verification_name=expected.verification_name)
    issues = dd.classify(discovery, expected)
    txt_ok = not any(i.code in (dd.TXT_MISSING, dd.TXT_WRONG_VALUE, dd.RESOLVER_INCONSISTENCY, dd.PROPAGATION_PENDING) for i in issues)

    if domain.verification_status == V.PENDING and expected.verification_value and txt_ok:
        try:
            check_dns_verification(domain=domain, actor=None)  # the only place ownership can be gained
        except DomainVerificationError:
            logger.info("ownership check skipped for domain %s", domain.pk)
        try:
            domain.refresh_from_db()
        except StoreDomain.DoesNotExist:
            return MonitorResult("cancelled")
        if domain.ownership_proved:
            issues = [i for i in issues if i.code not in (dd.TXT_MISSING, dd.TXT_WRONG_VALUE)]

    blocking = dd.blocking(issues)
    routing_bad = [i for i in blocking if i.code in (dd.A_INCORRECT, dd.AAAA_INCORRECT, dd.CNAME_INCORRECT, dd.CNAME_LOOP, dd.CONFLICTING_RECORDS, dd.PROXY_UNVERIFIED)]

    with transaction.atomic():
        # Canonical lock order: registry first, then StoreDomain, then DomainInfrastructure (prevents deadlock with verification/provisioning).
        history.lock_host(domain.hostname)
        locked = StoreDomain.objects.select_for_update(of=("self",)).select_related("store").filter(pk=domain.pk).first()
        if locked is None:
            return MonitorResult("cancelled")
        infra, _ = DomainInfrastructure.objects.select_for_update().get_or_create(domain=locked)

        if not _eligible(locked) or locked.hostname != snap_hostname or locked.store_id != snap_store_id:
            infra.dns_monitor_state = CANCELLED
            infra.dns_next_check_at = None
            infra.save(update_fields=["dns_monitor_state", "dns_next_check_at", "updated_at"])
            return MonitorResult("cancelled")

        if infra.dns_last_checked_at and infra.dns_last_checked_at > now:
            return MonitorResult("skipped")
        try:
            require_domain_entitlement(locked.store)
        except DomainVerificationError:
            cancel_monitoring(locked)
            return MonitorResult("cancelled")

        # If verification token or edge generation changed while external DNS I/O was in flight, discard stale result and retry shortly.
        if (
            (snap_status == V.PENDING and locked.verification_status == V.PENDING and locked.verification_token != snap_token)
            or (snap_generation is not None and int(infra.edge_generation) != snap_generation)
        ):
            infra.dns_monitor_state = WAITING
            infra.dns_next_check_at = now + _next_delay(1)
            infra.save(update_fields=["dns_monitor_state", "dns_next_check_at", "updated_at"])
            return MonitorResult("waiting", [], infra.dns_next_check_at, False)

        dns_ready = locked.ownership_proved and not any(
            i.severity == "error" or i.code in dd.TRANSIENT for i in issues
        )

        infra.dns_last_checked_at = now
        infra.dns_check_attempts += 1
        top = (blocking or issues or [None])[0]
        infra.dns_last_issue_code = top.code if top else ""
        if dns_ready:
            infra.dns_last_ok_at = now
        infra.dns_provider_code = discovery.provider.code
        infra.dns_provider_confidence = discovery.provider.confidence if discovery.provider.code else ""
        # Preserve independent operational metadata (identity_check, pending_edge_cleanup, etc.)
        new_summary = dict(infra.dns_last_summary or {})
        new_summary.update(summarize_discovery(discovery, issues))
        infra.dns_last_summary = new_summary

        if dns_ready and locked.routing_status != StoreDomain.RoutingStatus.CONNECTED:
            locked.routing_status, locked.routing_checked_at = StoreDomain.RoutingStatus.CONNECTED, now
            locked.save(update_fields=["routing_status", "routing_checked_at", "updated_at"])
        elif routing_bad and locked.routing_status != StoreDomain.RoutingStatus.NOT_CONNECTED:
            locked.routing_status, locked.routing_checked_at = StoreDomain.RoutingStatus.NOT_CONNECTED, now
            locked.save(update_fields=["routing_status", "routing_checked_at", "updated_at"])
        # transient lookup failures leave routing_status as it was: an outage is not evidence of misconfiguration

        requested = False
        provisioning_retry_needed = False
        if dns_ready and infra.state in (DomainInfrastructure.State.NOT_PROVISIONED, DomainInfrastructure.State.REMOVED) and infra.adopted_at is None:
            try:
                provisioning.request_operation(domain=locked, kind=DomainOperation.Kind.PROVISION, now=now)
                requested = True
            except provisioning.ProvisioningError as exc:
                logger.info("provisioning not requested for domain %s: %s", locked.pk, exc.code)
                if exc.code not in _NON_RETRYABLE_PROVISION_CODES:
                    provisioning_retry_needed = True

        if dns_ready and not provisioning_retry_needed:
            infra.dns_monitor_state, infra.dns_next_check_at, outcome = READY, None, "ready"
        elif infra.dns_monitor_expires_at and now >= infra.dns_monitor_expires_at:
            infra.dns_monitor_state, infra.dns_next_check_at, outcome = EXPIRED, None, "expired"
        else:
            infra.dns_monitor_state, outcome = WAITING, "waiting"
            infra.dns_next_check_at = now + _next_delay(infra.dns_check_attempts)
            if infra.dns_monitor_expires_at is None:
                infra.dns_monitor_expires_at = now + MONITOR_LIFETIME
        # only the monitor's own columns: provisioning may have changed ``state`` through its own row in this transaction
        infra.save(update_fields=[
            "dns_monitor_state", "dns_next_check_at", "dns_check_attempts", "dns_last_checked_at", "dns_last_ok_at",
            "dns_last_issue_code", "dns_monitor_expires_at", "dns_provider_code", "dns_provider_confidence", "dns_last_summary", "updated_at",
        ])
    return MonitorResult(outcome, issues, infra.dns_next_check_at, requested)


def due_count(*, now=None) -> int:
    """How many domains ``run_due`` would check now (read-only; used by ``process_domain_edge --dry-run``)."""
    now = now or timezone.now()
    return DomainInfrastructure.objects.filter(domain__isnull=False, dns_monitor_state=WAITING, dns_next_check_at__lte=now, domain__released_at__isnull=True, domain__retired_at__isnull=True).count()


def run_due(client, *, now=None, limit: int = 50, deadline: float | None = None) -> dict:
    """Run due checks (cron tick). A failing domain never stops the others.

    ``deadline`` is a ``time.monotonic()`` value: once it has passed, no further domain is started (the remaining due domains stay due and are
    taken by the next tick) and the result carries ``deadline_reached: True``. Without it the whole batch runs, as before."""
    now = now or timezone.now()
    due = DomainInfrastructure.objects.filter(domain__isnull=False, dns_monitor_state=WAITING, dns_next_check_at__lte=now, domain__released_at__isnull=True, domain__retired_at__isnull=True).select_related("domain").order_by("dns_next_check_at")[:limit]
    counts = {"checked": 0, "ready": 0, "expired": 0, "errors": 0}
    for infra in list(due):
        if deadline is not None and time.monotonic() >= deadline:
            counts["deadline_reached"] = True
            break
        try:
            result = check_now(infra.domain, client, now=now)
        except Exception:  # noqa: BLE001 - isolate one domain's failure from the rest of the run
            logger.exception("domain monitor failed for domain %s", infra.domain_id)
            counts["errors"] += 1
            DomainInfrastructure.objects.filter(pk=infra.pk).update(dns_next_check_at=now + timedelta(minutes=10))
            continue
        counts["checked"] += 1
        counts["ready"] += result.outcome == "ready"
        counts["expired"] += result.outcome == "expired"
    return counts
