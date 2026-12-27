"""Observe the health of active custom domains (DNS, TLS, HTTP, identity) and notify the owner / the platform on a confirmed incident.

Scheduled every 5 minutes from the cron wrapper (deploy/cron/rastisi.crontab). Flag-gated: ``RASTISI_DOMAIN_HEALTH_ENABLED`` is off by default and
the command then prints a skip line and exits 0. It only observes and notifies; it never changes a domain's routing, certificate or state.
Single instance (overlap exits 0). Capacity: ``--workers`` probes run at once (network only), at most ``--limit`` domains per run, and no new
check starts after ``--max-seconds``; unhealthy domains are served first but never take more than half of a run, and domains not reached stay due
and are taken oldest first by the next run. The measured seconds per domain of every run are stored and shown in the Domain Center, which says
plainly when the configured capacity cannot keep the 15-minute interval for the number of active domains.
``--dry-run`` performs no probe and writes nothing; it reports how many domains are due."""

import json
import time

from django.conf import settings
from django.core.management.base import BaseCommand

from apps.core.job_lock import exclusive

DEFAULT_MAX_SECONDS = 240


class Command(BaseCommand):
    help = "Run the custom-domain health probes that are due (flag-gated, bounded, single instance)."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=None, help="Most domains observed in one run (default: RASTISI_DOMAIN_HEALTH_BATCH_LIMIT).")
        parser.add_argument("--workers", type=int, default=None, help="Probes in flight at once, 1..32 (default: RASTISI_DOMAIN_HEALTH_WORKERS).")
        parser.add_argument("--max-seconds", type=int, default=DEFAULT_MAX_SECONDS, help="Start no new domain check after this many seconds (default %(default)s).")
        parser.add_argument("--dry-run", action="store_true", help="Report how many domains are due; probe and write nothing.")

    @exclusive("check_domain_health")
    def handle(self, *args, **options):
        if not getattr(settings, "RASTISI_DOMAIN_HEALTH_ENABLED", False):
            self.stdout.write(json.dumps({"skipped": "RASTISI_DOMAIN_HEALTH_ENABLED is off"}))
            return
        from apps.stores.services import domain_health_service as health
        from apps.stores.services import domain_job_service as jobs

        limit = max(1, options["limit"] if options["limit"] is not None else int(getattr(settings, "RASTISI_DOMAIN_HEALTH_BATCH_LIMIT", 600)))
        workers = max(1, min(health.MAX_WORKERS, options["workers"] if options["workers"] is not None else int(getattr(settings, "RASTISI_DOMAIN_HEALTH_WORKERS", 8))))
        started = time.monotonic()
        if options["dry_run"]:
            self.stdout.write(json.dumps({"dry_run": True, "due": health.due_count(), "limit": limit, "workers": workers}, sort_keys=True))
            return
        from apps.stores.services.dns_client import DnsPythonClient, SimulatedDnsMode

        try:
            client = DnsPythonClient()
        except SimulatedDnsMode:
            self.stdout.write(json.dumps({"skipped": "simulated DNS mode: the preview never queries real DNS or real hosts"}))
            return
        with jobs.tracked(jobs.HEALTH_JOB) as run:
            report = health.run_due(client, limit=limit, workers=workers, deadline=started + max(1, options["max_seconds"]))
            report["dry_run"] = False
            report["run_seconds_budget"] = max(1, options["max_seconds"])
            report["elapsed_seconds"] = round(time.monotonic() - started, 2)
            run.report = report
        self.stdout.write(json.dumps(report, sort_keys=True))
