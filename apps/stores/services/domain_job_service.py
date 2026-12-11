"""A small record of the scheduled custom-domain jobs: when each last started, when it last SUCCEEDED, how it ended and a bounded report.

Read by the Domain Center («last successful processing cycle»), by ``check_background_jobs`` and by the health-capacity calculation (measured
seconds per domain). It is written only by the jobs themselves and is never consulted to decide anything about routing, security or billing.
A failed run keeps the previous ``last_success_at``, so «the last good cycle was 3 hours ago» stays true while a job keeps failing."""

from __future__ import annotations

import json
from contextlib import contextmanager

from django.db.models import F
from django.utils import timezone

from apps.stores.models import DomainJobRun

EDGE_JOB = "process_domain_edge"
HEALTH_JOB = "check_domain_health"
MAX_REPORT_BYTES = 4000


def _bounded(report: dict) -> dict:
    """A JSON-safe copy of ``report`` small enough to store; anything larger is replaced by a marker instead of being truncated mid-value."""
    try:
        text = json.dumps(report, default=str, sort_keys=True)
    except (TypeError, ValueError):
        return {"unserialisable": True}
    return json.loads(text) if len(text) <= MAX_REPORT_BYTES else {"truncated": True}


class _Handle:
    def __init__(self):
        self.report: dict = {}


@contextmanager
def tracked(job: str, *, now=None):
    """``with tracked(JOB) as run: ...; run.report = {...}``. An exception marks the run failed and propagates unchanged."""
    started = now or timezone.now()
    row, _ = DomainJobRun.objects.get_or_create(job=job)
    DomainJobRun.objects.filter(pk=row.pk).update(last_started_at=started, last_status="running")
    handle = _Handle()
    try:
        yield handle
    except BaseException:
        DomainJobRun.objects.filter(pk=row.pk).update(
            last_finished_at=timezone.now(), last_status="failed", consecutive_failures=F("consecutive_failures") + 1, last_report=_bounded(handle.report))
        raise
    DomainJobRun.objects.filter(pk=row.pk).update(
        last_finished_at=timezone.now(), last_success_at=timezone.now(), last_status="ok", consecutive_failures=0, last_report=_bounded(handle.report))


def last_run(job: str) -> DomainJobRun | None:
    return DomainJobRun.objects.filter(job=job).first()
