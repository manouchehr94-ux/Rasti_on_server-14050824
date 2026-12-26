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
* an INCONCLUSIVE observation (our own DNS step failed) never raises an alert and never clears one: while a DNS incident is open, every
  check repeats the DNS comparison and only a conclusive good result counts towards recovery;
* an incident starts when its FIRST bad observation was made (not when the third one confirmed it) and every timestamp is taken when the
  observation was made, not when a long batch started;
* capacity is explicit: a run claims domains oldest-due first, reserves part of every run for unhealthy domains so an outage never starves
  the healthy sweep (and the healthy sweep never starves an outage), observes them with a bounded worker pool (network only; every database
  write happens in the calling thread), and stops starting new checks at its deadline. A claim (a short lease on ``health_next_check_at``)
  keeps two overlapping runs from observing the same domain;
* certificate expiry is announced at 14, 7, 3 and 1 days for the exact certificate (a renewed certificate starts a fresh series);
* notices go through the existing inbox/notification engine and contain a status and the host name, never a token, address or stack trace.
"""

from __future__ import annotations

import logging
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from . import domain_history as history
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from apps.stores.models import DomainInfrastructure, Store, StoreDomain
from apps.stores.services import dns_diagnostics as dd
from apps.stores.services import domain_identity_service as identity
from apps.stores.resolution import exclude_suspended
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
#: how often the cron job runs (deploy/cron/rastisi.crontab; a test keeps the two in step) and how long a claimed domain stays reserved
RUN_EVERY_MINUTES = 5
CLAIM_LEASE = timedelta(minutes=10)
#: a domain whose next check is this far in the past is LATE (the monitoring interval is not being kept)
LATE_AFTER = timedelta(minutes=10)
#: at most this share of one run is reserved for unhealthy domains (the rest goes to the healthy sweep; unused shares flow to the other side)
UNHEALTHY_SHARE = 0.5
MAX_WORKERS = 32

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
    inconclusive: bool = False         # the DNS comparison was requested but could not run: neither a verdict nor a recovery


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
    if not isinstance(cert_expires, datetime) or timezone.is_naive(cert_expires):
        cert_expires = None
    if not isinstance(fingerprint, str):
        fingerprint = ""
    from .domain_verification_service import _certificate_matches
    if (not tls.reachable or not cert_expires or cert_expires <= now
            or not _certificate_matches(None, fingerprint)):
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
            return Observation(HEALTHY, OK, cert_expires, fingerprint, dns_checked=False, inconclusive=True)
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


def apply_observation(domain: StoreDomain, obs: Observation, *, now=None, expected_generation=None) -> Transition | None:
    """Fold one observation into the stored state under a row lock and send the notices that this change warrants."""
    now = now or timezone.now()
    notices = []
    with transaction.atomic():
        history.lock_host(domain.hostname)
        if not StoreDomain.objects.select_for_update().filter(pk=domain.pk, store_id=domain.store_id).exists():
            return None
        infra, _ = DomainInfrastructure.objects.select_for_update().get_or_create(domain=domain)
        if expected_generation is not None and (
            infra.edge_generation != expected_generation or not eligible(StoreDomain.objects.select_related("store", "infrastructure").get(pk=domain.pk))
        ):
            return None
        if infra.health_checked_at is not None and now < infra.health_checked_at:
            return None  # a newer observation of this domain is already recorded (a duplicate or out-of-order run): never fold it in
        if obs.state == HEALTHY and infra.certificate_fingerprint_sha256:
            from .domain_verification_service import _certificate_matches
            if not _certificate_matches(infra, obs.cert_fingerprint):
                obs.state, obs.code, obs.detail = DOWN, TLS_UNREACHABLE, "certificate_mismatch"
        previous = infra.health_state
        infra.health_checked_at = now
        if obs.dns_checked:
            infra.health_dns_checked_at = now
        current = previous
        if obs.inconclusive and previous in (DEGRADED, DOWN):
            # Inconclusive observations must never count as successful recovery evidence:
            # preserve the unhealthy state (DOWN or DEGRADED), reset the consecutive recovery
            # streak so recovery requires RECOVER_THRESHOLD consecutive conclusive healthy
            # observations, and look again soon.
            infra.health_ok_streak = 0
            infra.health_next_check_at = now + CHECK_EVERY_UNHEALTHY
            infra.save(update_fields=["health_checked_at", "health_ok_streak", "health_next_check_at", "updated_at"])
            return None
        if obs.state == HEALTHY:
            infra.health_failure_started_at = None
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
            if infra.health_failures == 0 or infra.health_failure_started_at is None:
                infra.health_failure_started_at = now     # the incident began with THIS observation, whenever it is confirmed
            infra.health_failures += 1
            infra.health_issue_code = obs.code
            if infra.health_failures >= FAIL_THRESHOLD or previous == DOWN:
                started = infra.health_incident_started_at or infra.health_failure_started_at or now
                infra.health_incident_started_at = started
                # one notice per incident and per 24 hours of it (a rolling bucket relative to the incident, never a calendar day)
                bucket = int((now - started).total_seconds() // 86400)
                incident = f"{int(started.timestamp())}:{bucket}"
                # Once DOWN is confirmed, never downgrade to DEGRADED on another unsuccessful
                # observation (identity failure, DNS drift, etc.): stay DOWN until RECOVER_THRESHOLD
                # consecutive conclusive healthy checks confirm recovery.
                effective_state = DOWN if previous == DOWN else obs.state
                if previous != effective_state:
                    current = effective_state
                notices.append((effective_state, incident, HUMAN.get(obs.code, "")))
                if effective_state == DOWN and now - started >= ESCALATE_AFTER:
                    notices.append(("escalate", str(int(started.timestamp())), ""))
        infra.health_state = current
        infra.health_next_check_at = now + (CHECK_EVERY_HEALTHY if obs.state == HEALTHY and current == HEALTHY else CHECK_EVERY_UNHEALTHY)
        infra.save(update_fields=[
            "health_state", "health_issue_code", "health_checked_at", "health_dns_checked_at", "health_next_check_at", "health_failures",
            "health_ok_streak", "health_last_ok_at", "health_incident_started_at", "health_failure_started_at", "updated_at",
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
    dns_incident_open = bool(infra and infra.health_state in (DEGRADED, DOWN) and infra.health_issue_code == DNS_CHANGED)
    include_dns = dns_incident_open or infra is None or infra.health_dns_checked_at is None or now - infra.health_dns_checked_at >= DNS_EVERY
    obs = observe(domain, client, include_dns=include_dns, probes=probes, now=now)
    apply_observation(domain, obs, now=now, expected_generation=infra.edge_generation if infra else 0)
    return obs


def _eligible_queryset():
    """Domains that are monitored at all: the same conditions as ``eligible`` plus NOT suspended or disconnected. A suspended domain is excluded
    here, in SQL, so it can never occupy a slot of a run (it used to be selected, skipped and left due, over and over)."""
    return exclude_suspended(
        StoreDomain.objects.filter(
            domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN, retired_at__isnull=True, released_at__isnull=True, is_primary=True,
            verification_status=StoreDomain.VerificationStatus.VERIFIED, store__status=Store.Status.ACTIVE,
        )
    )


def _due_queryset(now):
    return (
        _eligible_queryset()
        .filter(Q(infrastructure__isnull=True) | Q(infrastructure__health_next_check_at__isnull=True) | Q(infrastructure__health_next_check_at__lte=now))
        .select_related("store").order_by(F("infrastructure__health_next_check_at").asc(nulls_first=True), "pk")
    )


UNHEALTHY_STATES = (DEGRADED, DOWN)


def due_count(*, now=None) -> int:
    """How many domains ``run_due`` would check now, before the ``limit`` (read-only; used by ``check_domain_health --dry-run``)."""
    return _due_queryset(now or timezone.now()).count()


def select_due(now, limit: int) -> list:
    """The domains to observe in one run: unhealthy first (at most ``UNHEALTHY_SHARE`` of the run while healthy ones are waiting), then the
    healthy ones oldest-due first; anything one side does not use flows to the other. Deterministic: ties break on the primary key."""
    limit = max(1, int(limit))
    due = _due_queryset(now)
    bad = list(due.filter(infrastructure__health_state__in=UNHEALTHY_STATES)[:limit])
    reserve = max(1, int(limit * UNHEALTHY_SHARE))
    chosen = bad[:reserve]
    good = list(due.exclude(infrastructure__health_state__in=UNHEALTHY_STATES)[: limit - len(chosen)])
    chosen += good
    if len(chosen) < limit:
        chosen += bad[reserve: reserve + (limit - len(chosen))]
    return chosen


@transaction.atomic
def _claim(domain: StoreDomain, now) -> bool:
    """Reserve ``domain`` for this run (a lease on ``health_next_check_at``). False when another run claimed it or it is no longer due."""
    history.lock_host(domain.hostname)
    if not StoreDomain.objects.select_for_update().filter(pk=domain.pk, store_id=domain.store_id).exists():
        return False
    infra, _ = DomainInfrastructure.objects.get_or_create(domain=domain)
    claimed = DomainInfrastructure.objects.filter(pk=infra.pk).filter(
        Q(health_next_check_at__isnull=True) | Q(health_next_check_at__lte=now),
    ).update(health_next_check_at=now + CLAIM_LEASE)
    return claimed == 1


def _observe_in_worker(domain, client, include_dns, probes, now):
    """The only code that runs in a worker thread: network probes, no database access. A crash is returned, never raised."""
    try:
        return observe(domain, client, include_dns=include_dns, probes=probes, now=now), None
    except Exception as exc:  # noqa: BLE001
        return None, exc


def _include_dns_for(domain, now) -> bool:
    infra = DomainInfrastructure.objects.filter(domain=domain).first()
    open_dns_incident = bool(infra and infra.health_state in UNHEALTHY_STATES and infra.health_issue_code == DNS_CHANGED)
    return open_dns_incident or infra is None or infra.health_dns_checked_at is None or now - infra.health_dns_checked_at >= DNS_EVERY


def run_due(client, *, now=None, limit: int = 100, probes: Probes | None = None, deadline: float | None = None, workers: int = 1) -> dict:
    """Cron tick: claim and observe due active domains with at most ``workers`` probes in flight. One domain's failure never stops the others.

    ``deadline`` is a ``time.monotonic()`` value: once it has passed, no further domain is started (the rest stay due, oldest first, for the
    next run) and the result carries ``deadline_reached: True``. Probes already running are allowed to finish (each is bounded by the
    network timeouts of ``netsafe``). With an explicit ``now`` (tests) every timestamp is that instant; otherwise each observation is stamped
    with the time it was made."""
    fixed_now = now
    clock = (lambda: fixed_now) if fixed_now is not None else timezone.now
    start = clock()
    workers = max(1, min(MAX_WORKERS, int(workers)))
    counts = {"checked": 0, "healthy": 0, "degraded": 0, "down": 0, "skipped": 0, "errors": 0}
    candidates = select_due(start, limit)
    counts["selected"] = len(candidates)
    began = time.monotonic()

    def fail(domain):
        counts["errors"] += 1
        infra, _ = DomainInfrastructure.objects.get_or_create(domain=domain)  # a domain that has never been checked has no row yet
        DomainInfrastructure.objects.filter(pk=infra.pk).update(health_next_check_at=clock() + CHECK_EVERY_UNHEALTHY)

    def fold(domain, obs, error):
        if error is not None or obs is None:
            logger.error("domain health check failed for domain %s (%s)", domain.pk, type(error).__name__ if error else "no result")
            fail(domain)
            return
        try:
            apply_observation(domain, obs, now=domain._probe_started, expected_generation=domain._probe_generation)
        except Exception:  # noqa: BLE001
            logger.exception("domain health result could not be recorded for domain %s", domain.pk)
            fail(domain)
            return
        counts["checked"] += 1
        counts[obs.state] += 1

    def prepare(domain):
        """Claim, re-check eligibility on a fresh row; returns the include_dns flag or None when the domain must not be observed now."""
        if not _claim(domain, clock()):
            counts["contended"] = counts.get("contended", 0) + 1
            return None
        fresh = StoreDomain.objects.select_related("store").get(pk=domain.pk)
        if not eligible(fresh):
            DomainInfrastructure.objects.filter(domain=fresh).update(health_next_check_at=clock() + CHECK_EVERY_HEALTHY)
            counts["skipped"] += 1
            return None
        fresh._probe_started = clock()
        fresh._probe_generation = fresh.infrastructure.edge_generation
        return fresh, _include_dns_for(fresh, fresh._probe_started)

    iterator = iter(candidates)
    expired = False

    def next_prepared():
        nonlocal expired
        for domain in iterator:
            if deadline is not None and time.monotonic() >= deadline:
                expired = True
                counts["deadline_reached"] = True
                return None
            prepared = prepare(domain)
            if prepared is not None:
                return prepared
        return None

    if workers == 1:
        while (prepared := next_prepared()) is not None:
            domain, include_dns = prepared
            obs, error = _observe_in_worker(domain, client, include_dns, probes, clock())
            fold(domain, obs, error)
    else:
        pending: dict = {}
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="domain-health") as pool:
            exhausted = False
            while True:
                while not exhausted and len(pending) < workers * 2:
                    prepared = next_prepared()
                    if prepared is None:
                        exhausted = True
                        break
                    domain, include_dns = prepared
                    pending[pool.submit(_observe_in_worker, domain, client, include_dns, probes, clock())] = domain
                if not pending:
                    break
                done, _ = wait(pending, return_when=FIRST_COMPLETED)
                for future in done:
                    domain = pending.pop(future)
                    obs, error = future.result()
                    fold(domain, obs, error)
    elapsed = time.monotonic() - began
    counts["workers"] = workers
    counts["elapsed_seconds"] = round(elapsed, 2)
    if counts["checked"] + counts["errors"]:
        counts["avg_seconds_per_domain"] = round(elapsed / (counts["checked"] + counts["errors"]), 3)
    return counts


def backlog(now=None) -> dict:
    """Read-only monitoring-backlog numbers for the Domain Center and ``check_background_jobs`` (one place defines «late»)."""
    now = now or timezone.now()
    base = _eligible_queryset()
    active = base.count()
    never = base.filter(Q(infrastructure__isnull=True) | Q(infrastructure__health_checked_at__isnull=True)).count()
    late_qs = base.filter(infrastructure__health_next_check_at__lt=now - LATE_AFTER)
    oldest = base.filter(infrastructure__health_next_check_at__lt=now).order_by("infrastructure__health_next_check_at").values_list(
        "infrastructure__health_next_check_at", flat=True).first()
    return {
        "active": active, "due": _due_queryset(now).count(), "never_checked": never, "late": late_qs.count(),
        "oldest_late_minutes": max(0, int((now - oldest).total_seconds() // 60)) if oldest else 0,
        "unhealthy": base.filter(infrastructure__health_state__in=UNHEALTHY_STATES).count(),
        "excluded_suspended": StoreDomain.objects.filter(
            domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN, retired_at__isnull=True, released_at__isnull=True, infrastructure__suspended_at__isnull=False).count(),
    }


def capacity(active: int, *, workers: int, batch_limit: int, run_seconds: int, seconds_per_domain: float | None) -> dict:
    """What the configured monitor can sustain. ``seconds_per_domain`` MUST be a measurement (the last run's average); without one the
    capacity is unknown and nothing is claimed. A run checks at most ``batch_limit`` domains and at most ``run_seconds * workers / seconds_per_domain``."""
    runs_per_interval = max(1, int(CHECK_EVERY_HEALTHY.total_seconds() // 60) // RUN_EVERY_MINUTES)
    out = {"active": active, "workers": workers, "batch_limit": batch_limit, "run_seconds": run_seconds, "interval_minutes": int(CHECK_EVERY_HEALTHY.total_seconds() // 60),
           "measured_seconds_per_domain": seconds_per_domain, "known": False, "sustained": None, "effective_interval_minutes": None, "per_interval": None}
    if not seconds_per_domain or seconds_per_domain <= 0:
        return out
    by_time = int(run_seconds * workers / seconds_per_domain)
    per_run = min(batch_limit, by_time)
    per_interval = per_run * runs_per_interval
    out.update(known=True, per_run=per_run, per_interval=per_interval, sustained=per_interval >= active)
    if per_interval and active:
        out["effective_interval_minutes"] = max(out["interval_minutes"], -(-out["interval_minutes"] * active // per_interval))
    return out


def summary(now=None) -> dict:
    """Numbers for the operations center."""
    now = now or timezone.now()
    qs = DomainInfrastructure.objects.filter(domain__domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN, domain__retired_at__isnull=True, domain__released_at__isnull=True, domain__is_primary=True)
    return {
        "healthy": qs.filter(health_state=HEALTHY).count(), "degraded": qs.filter(health_state=DEGRADED).count(),
        "down": qs.filter(health_state=DOWN).count(), "never_checked": qs.filter(health_state="").count(),
        "overdue": qs.filter(health_next_check_at__lt=now - timedelta(minutes=30)).count(),
    }
