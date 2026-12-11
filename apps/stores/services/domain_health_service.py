"""Continuous post-activation health of custom domains (Phase 8): detect, confirm, notify, escalate, recover. No state of the shop is changed here.

Every active custom domain is probed on a schedule through the shared safe-network boundary (``netsafe``): a verified TLS handshake, the
store-identity proof served by this deployment, the certificate's remaining life, and (hourly) the authoritative DNS. The service only
OBSERVES and NOTIFIES. It never suspends, disconnects, re-points or re-provisions anything: those stay explicit operator decisions.

Alerting is built to be trustworthy rather than loud:
* a state change is confirmed only after ``FAIL_THRESHOLD`` consecutive bad observations (and recovery after ``RECOVER_THRESHOLD`` good
  ones), so one dropped packet or one resolver hiccup never pages anybody;
* a failure of OUR OWN DNS step (resolver outage) is inconclusive: it neither raises nor clears an alert;
* every notice is de-duplicated by (domain, incident, kind): the same incident never produces the same notice twice, a long outage
  gives one reminder per day, an incident that is not resolved within ``ESCALATE_AFTER`` is escalated once to the platform team, and
  the recovery is announced once;
* certificate expiry is announced at 14, 7, 3 and 1 days for the exact certificate (a renewed certificate starts a fresh series);
* notices go through the existing inbox/notification engine and contain a status and the host name, never a token, address or stack trace.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from apps.stores.models import DomainInfrastructure, Store, StoreDomain
from apps.stores.services import dns_diagnostics as dd
from apps.stores.services import domain_identity_service as identity
from apps.stores.services import netsafe
from apps.stores.services.domain_monitor_service import build_expected

logger = logging.getLogger(__name__)

HEALTHY, DEGRADED, DOWN = "healthy", "degraded", "down"
FAIL_THRESHOLD = 3
RECOVER_THRESHOLD = 2
CHECK_EVERY_HEALTHY = timedelta(minutes=15)
CHECK_EVERY_UNHEALTHY = timedelta(minutes=5)
DNS_EVERY = timedelta(hours=1)
ESCALATE_AFTER = timedelta(minutes=60)
CERT_THRESHOLDS = (1, 3, 7, 14)

# observation codes (stored in ``health_issue_code``; mapped to customer text by the notification, never raw)
OK = ""
DNS_CHANGED = "dns_changed"
TLS_UNREACHABLE = "tls_unreachable"
IDENTITY_WRONG_STORE = "wrong_store"
IDENTITY_PROBLEM = "identity_problem"
CERT_EXPIRED = "certificate_expired"

DNS_DRIFT_CODES = (dd.A_INCORRECT, dd.AAAA_INCORRECT, dd.CNAME_INCORRECT, dd.CNAME_LOOP, dd.CONFLICTING_RECORDS, dd.NXDOMAIN, dd.INCORRECT_DELEGATION)

HUMAN = {
    DNS_CHANGED: "بخشی از تنظیمات DNS دامنه با راستیسی هم‌خوان نیست؛ ممکن است بعضی بازدیدکنندگان به فروشگاه نرسند.",
    TLS_UNREACHABLE: "اتصال امن (HTTPS) دامنه برقرار نمی‌شود.",
    IDENTITY_WRONG_STORE: "دامنه اکنون به سرویس یا فروشگاه دیگری اشاره می‌کند.",
    IDENTITY_PROBLEM: "دامنه پاسخ درستی از فروشگاه نمی‌دهد.",
    CERT_EXPIRED: "گواهی امن دامنه منقضی شده است.",
}


@dataclass
class Observation:
    state: str                         # healthy | degraded | down
    code: str = OK
    cert_expires_at: datetime | None = None
    cert_fingerprint: str = ""
    dns_checked: bool = False
    detail: str = ""                   # operator-only


@dataclass
class Probes:
    """Injectable probes: production uses the real ones, tests use fakes. Every probe goes through ``netsafe``."""
    tls: object = netsafe.probe_tls
    identity: object = identity.verify_storefront_identity
    discover: object = dd.discover


@dataclass
class Transition:
    domain: StoreDomain
    previous: str
    current: str
    code: str
    notices: list = field(default_factory=list)


def eligible(domain: StoreDomain) -> bool:
    from apps.stores.resolution import domain_is_suspended

    return bool(
        domain.domain_type == StoreDomain.DomainType.CUSTOM_DOMAIN and domain.retired_at is None and domain.is_primary
        and domain.verification_status == StoreDomain.VerificationStatus.VERIFIED and domain.store.status == Store.Status.ACTIVE
        and not domain_is_suspended(domain)
    )


def observe(domain: StoreDomain, client, *, include_dns: bool, probes: Probes | None = None, now=None) -> Observation:
    """One pass. Network I/O only; no database writes, no locks."""
    probes = probes or Probes()
    now = now or timezone.now()
    tls = probes.tls(domain.hostname)
    cert_expires, fingerprint = tls.certificate_expires_at, tls.fingerprint_sha256
    if not tls.reachable:
        if cert_expires and cert_expires <= now:
            return Observation(DOWN, CERT_EXPIRED, cert_expires, fingerprint, detail=tls.category)
        return Observation(DOWN, TLS_UNREACHABLE, cert_expires, fingerprint, detail=f"{tls.category}")
    proof = probes.identity(domain)
    if not proof.ok:
        if proof.code == identity.WRONG_STORE:
            return Observation(DOWN, IDENTITY_WRONG_STORE, cert_expires, fingerprint, detail=proof.code)
        return Observation(DEGRADED, IDENTITY_PROBLEM, cert_expires, fingerprint, detail=proof.code)
    if include_dns:
        try:
            discovery = probes.discover(domain.hostname, client)
            issues = dd.classify(discovery, build_expected(domain, identity_ok=True))
        except Exception:  # noqa: BLE001 - a failure of our own lookup is inconclusive, never a verdict about the customer's DNS
            logger.info("health DNS step inconclusive for domain %s", domain.pk, exc_info=True)
            return Observation(HEALTHY, OK, cert_expires, fingerprint, dns_checked=False)
        # The identity proof already showed that THIS deployment answers for THIS store. A remaining DNS discrepancy therefore means only part
        # of the visitors may be sent elsewhere (a stray record, a second address): degraded, never "down". A drift that sends everybody away
        # fails the identity proof above and is reported as down there.
        drift = [i for i in issues if i.code in DNS_DRIFT_CODES and not i.transient]
        if drift:
            return Observation(DEGRADED, DNS_CHANGED, cert_expires, fingerprint, dns_checked=True, detail=drift[0].code)
        return Observation(HEALTHY, OK, cert_expires, fingerprint, dns_checked=True)
    return Observation(HEALTHY, OK, cert_expires, fingerprint)


def _notify(domain, kind: str, incident: str, detail: str = "") -> None:
    from apps.notifications.services import admin_events

    admin_events.domain_health_changed(domain, kind, incident=incident, detail=detail)


def _escalate(domain, incident: str) -> None:
    from apps.notifications.services import admin_events

    admin_events.domain_incident_escalated(domain, incident=incident)


def apply_observation(domain: StoreDomain, obs: Observation, *, now=None) -> Transition | None:
    """Fold one observation into the stored state under a row lock and send the notices that this change warrants."""
    now = now or timezone.now()
    notices = []
    with transaction.atomic():
        infra, _ = DomainInfrastructure.objects.select_for_update().get_or_create(domain=domain)
        previous = infra.health_state
        infra.health_checked_at = now
        if obs.dns_checked:
            infra.health_dns_checked_at = now
        current = previous
        if obs.state == HEALTHY:
            infra.health_failures, infra.health_ok_streak, infra.health_last_ok_at = 0, infra.health_ok_streak + 1, now
            if previous in (DEGRADED, DOWN):
                if infra.health_ok_streak >= RECOVER_THRESHOLD:
                    current = HEALTHY
                    notices.append(("recovered", f"{int(infra.health_incident_started_at.timestamp()) if infra.health_incident_started_at else 0}", ""))
                    infra.health_incident_started_at, infra.health_issue_code = None, OK
            else:
                current = HEALTHY
                infra.health_issue_code = OK
        else:
            infra.health_ok_streak = 0
            infra.health_failures += 1
            infra.health_issue_code = obs.code
            if infra.health_failures >= FAIL_THRESHOLD:
                started = infra.health_incident_started_at or now
                infra.health_incident_started_at = started
                # one notice per incident and per 24 hours of it (a rolling bucket relative to the incident, never a calendar day)
                bucket = int((now - started).total_seconds() // 86400)
                incident = f"{int(started.timestamp())}:{bucket}"
                if previous != obs.state:
                    current = obs.state
                notices.append((obs.state, incident, HUMAN.get(obs.code, "")))
                if obs.state == DOWN and now - started >= ESCALATE_AFTER:
                    notices.append(("escalate", str(int(started.timestamp())), ""))
        infra.health_state = current
        infra.health_next_check_at = now + (CHECK_EVERY_HEALTHY if obs.state == HEALTHY and current == HEALTHY else CHECK_EVERY_UNHEALTHY)
        infra.save(update_fields=[
            "health_state", "health_issue_code", "health_checked_at", "health_dns_checked_at", "health_next_check_at", "health_failures",
            "health_ok_streak", "health_last_ok_at", "health_incident_started_at", "updated_at",
        ])
        # certificate life: independent of the up/down state; de-duplicated per exact certificate and threshold
        if obs.cert_expires_at and current != DOWN:
            days_left = (obs.cert_expires_at - now).total_seconds() / 86400
            for threshold in CERT_THRESHOLDS:
                if 0 < days_left <= threshold:
                    notices.append(("certificate_expiring", f"{obs.cert_fingerprint[:16]}:{threshold}", f"{max(1, int(days_left))}"))
                    break
        for kind, incident, detail in notices:
            if kind == "escalate":
                _escalate(domain, incident)
            else:
                _notify(domain, kind, incident, detail)
    if previous != current:
        logger.info("domain health %s: %s -> %s (%s)", domain.pk, previous or "new", current, obs.code)
        return Transition(domain, previous, current, obs.code, [n[0] for n in notices])
    return None


def check_domain(domain: StoreDomain, client, *, probes: Probes | None = None, now=None) -> Observation | None:
    """Observe and record one domain. Returns ``None`` when the domain is not (or no longer) eligible."""
    now = now or timezone.now()
    domain = StoreDomain.objects.select_related("store").get(pk=domain.pk)
    if not eligible(domain):
        DomainInfrastructure.objects.filter(domain=domain).update(health_next_check_at=None)
        return None
    infra = DomainInfrastructure.objects.filter(domain=domain).first()
    include_dns = infra is None or infra.health_dns_checked_at is None or now - infra.health_dns_checked_at >= DNS_EVERY
    obs = observe(domain, client, include_dns=include_dns, probes=probes, now=now)
    apply_observation(domain, obs, now=now)
    return obs


def _due_queryset(now):
    return (
        StoreDomain.objects.filter(
            domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN, retired_at__isnull=True, is_primary=True,
            verification_status=StoreDomain.VerificationStatus.VERIFIED, store__status=Store.Status.ACTIVE,
        )
        .filter(Q(infrastructure__isnull=True) | Q(infrastructure__health_next_check_at__isnull=True) | Q(infrastructure__health_next_check_at__lte=now))
        .select_related("store").order_by(F("infrastructure__health_next_check_at").asc(nulls_first=True), "pk")
    )


def due_count(*, now=None) -> int:
    """How many domains ``run_due`` would check now, before the ``limit`` (read-only; used by ``check_domain_health --dry-run``)."""
    return _due_queryset(now or timezone.now()).count()


def run_due(client, *, now=None, limit: int = 100, probes: Probes | None = None, deadline: float | None = None) -> dict:
    """Cron tick: check due active domains, oldest first. One domain's failure never stops the others.

    ``deadline`` is a ``time.monotonic()`` value: once it has passed, no further domain is started (the rest stay due, oldest first, for the
    next tick) and the result carries ``deadline_reached: True``."""
    now = now or timezone.now()
    due = _due_queryset(now)[:limit]
    counts = {"checked": 0, "healthy": 0, "degraded": 0, "down": 0, "skipped": 0, "errors": 0}
    for domain in list(due):
        if deadline is not None and time.monotonic() >= deadline:
            counts["deadline_reached"] = True
            break
        try:
            obs = check_domain(domain, client, probes=probes, now=now)
        except Exception:  # noqa: BLE001
            logger.exception("domain health check failed for domain %s", domain.pk)
            counts["errors"] += 1
            infra, _ = DomainInfrastructure.objects.get_or_create(domain=domain)  # a domain that has never been checked has no row yet
            DomainInfrastructure.objects.filter(pk=infra.pk).update(health_next_check_at=now + CHECK_EVERY_UNHEALTHY)
            continue
        if obs is None:
            counts["skipped"] += 1
            continue
        counts["checked"] += 1
        counts[obs.state] += 1
    return counts


def summary(now=None) -> dict:
    """Numbers for the operations center."""
    now = now or timezone.now()
    qs = DomainInfrastructure.objects.filter(domain__domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN, domain__retired_at__isnull=True, domain__is_primary=True)
    return {
        "healthy": qs.filter(health_state=HEALTHY).count(), "degraded": qs.filter(health_state=DEGRADED).count(),
        "down": qs.filter(health_state=DOWN).count(), "never_checked": qs.filter(health_state="").count(),
        "overdue": qs.filter(health_next_check_at__lt=now - timedelta(minutes=30)).count(),
    }
