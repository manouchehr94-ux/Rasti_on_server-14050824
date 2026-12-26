"""One scheduler tick of the edge provisioning pipeline (collect results, expire stale, queue renewals, dispatch).

Scheduled every minute from the existing cron wrapper (deploy/cron/rastisi.crontab, ``--max-seconds 45``). Single instance: an overlapping
run prints «skipped: another process_domain_edge is still running» and exits 0 (apps.core.job_lock). Every step is also row-locked and idempotent.

Exit status. The cron wrapper alerts on every non-zero exit, so this command exits non-zero only for a real failure (an exception). A stopped or
stale edge agent is NOT an exit failure: it is reported as ``agent_alive: false`` here and as a graded symptom (WARNING after 5 minutes, CRITICAL
after 30) by ``check_background_jobs``, which alerts once per condition instead of every minute.

Assisted-connection expiry/revocation reconciliation always runs even when ``RASTISI_EDGE_SPOOL_DIR`` is not configured (unless ``--dry-run``).

``--dry-run`` reads and reports only: no result is collected, no operation is queued, dispatched or expired, no DNS query is made.
The slower, flag-gated domain health probes run in their own job, ``check_domain_health``, so this tick stays short."""

import json
import time

from django.conf import settings
from django.core.management.base import BaseCommand

from apps.core.job_lock import exclusive
from apps.stores.services import domain_provisioning_service as svc
from apps.stores.services import edge_spool

DEFAULT_MAX_SECONDS = 45


class Command(BaseCommand):
    help = "Process the custom-domain edge provisioning queue once."

    def add_arguments(self, parser):
        parser.add_argument("--max-seconds", type=int, default=DEFAULT_MAX_SECONDS,
                            help="Stop starting optional work (DNS monitor checks) after this many seconds, so ticks never pile up (default %(default)s).")
        parser.add_argument("--dry-run", action="store_true", help="Report what is due and the agent state; change nothing.")

    @exclusive("process_domain_edge")
    def handle(self, *args, **options):
        if not edge_spool.is_configured():
            payload = {"skipped": "RASTISI_EDGE_SPOOL_DIR is not configured", "dry_run": bool(options["dry_run"])}
            if not options["dry_run"]:
                from apps.stores.services import domain_assist_service

                deadline = time.monotonic() + max(1, options["max_seconds"])
                payload["assist_abandoned_swept"] = domain_assist_service.sweep_abandoned_in_flight(deadline=deadline)
                payload["assist_expired"] = domain_assist_service.expire_due(deadline=deadline, sweep_abandoned=False)
            self.stdout.write(json.dumps(payload, sort_keys=True))
            return
        started = time.monotonic()
        deadline = started + max(1, options["max_seconds"])
        health = edge_spool.agent_health()
        monitor_enabled = bool(getattr(settings, "RASTISI_DNS_MONITOR_ENABLED", False))
        if options["dry_run"]:
            report = self.dry_run_report(monitor_enabled)
        else:
            from apps.stores.services import domain_job_service as jobs

            with jobs.tracked(jobs.EDGE_JOB) as run:  # the Domain Center shows the last SUCCESSFUL cycle from this record
                report = svc.run_cycle()
                if monitor_enabled:
                    from apps.stores.services import domain_monitor_service
                    from apps.stores.services.dns_client import DnsPythonClient, SimulatedDnsMode

                    try:
                        report["dns_monitor"] = domain_monitor_service.run_due(DnsPythonClient(), deadline=deadline)
                    except SimulatedDnsMode:
                        report["dns_monitor"] = {"skipped": "simulated DNS mode: the preview never queries real DNS"}
                from apps.stores.services import domain_assist_service

                from apps.stores.services import domain_center_service

                report["assist_abandoned_swept"] = domain_assist_service.sweep_abandoned_in_flight(deadline=deadline)
                report["assist_expired"] = domain_assist_service.expire_due(deadline=deadline, sweep_abandoned=False)
                report["pending_edge_cleanups"] = domain_center_service.process_pending_edge_cleanups()
                report["agent_alive"] = health.alive
                run.report = report
        report["agent_alive"] = health.alive
        report["agent_reason"] = health.reason
        report["agent_heartbeat_age_seconds"] = health.age_seconds
        report["dry_run"] = bool(options["dry_run"])
        report["elapsed_seconds"] = round(time.monotonic() - started, 2)
        self.stdout.write(json.dumps(report, sort_keys=True))

    @staticmethod
    def dry_run_report(monitor_enabled: bool) -> dict:
        from django.db.models import Count
        from django.utils import timezone

        from apps.stores.models import DomainOperation as Op
        from apps.stores.services import domain_monitor_service

        now = timezone.now()
        counts = dict(Op.objects.filter(status__in=Op.ACTIVE_STATUSES).order_by().values_list("status").annotate(n=Count("pk")))
        report = {
            "operations_pending": counts.get(Op.Status.PENDING, 0),
            "operations_submitted": counts.get(Op.Status.SUBMITTED, 0),
            "operations_dispatchable": Op.objects.filter(status=Op.Status.PENDING, not_before__lte=now).count(),
            "operations_lease_expired": Op.objects.filter(status=Op.Status.SUBMITTED, expires_at__lt=now).count(),
        }
        if monitor_enabled:
            report["dns_monitor_due"] = domain_monitor_service.due_count(now=now)
        return report
