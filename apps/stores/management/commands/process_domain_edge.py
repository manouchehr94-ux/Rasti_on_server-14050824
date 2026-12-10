"""One scheduler tick of the edge provisioning pipeline (collect results, expire stale, queue renewals, dispatch).

Run every minute from the existing cron wrapper (deploy/cron/run_job.sh). Safe to overlap: every step is row-locked and idempotent.
"""

import json

from django.core.management.base import BaseCommand, CommandError

from apps.stores.services import domain_provisioning_service as svc
from apps.stores.services import edge_spool


class Command(BaseCommand):
    help = "Process the custom-domain edge provisioning queue once."

    def handle(self, *args, **options):
        if not edge_spool.is_configured():
            self.stdout.write(json.dumps({"skipped": "RASTISI_EDGE_SPOOL_DIR is not configured"}))
            return
        report = svc.run_cycle()
        from django.conf import settings

        if getattr(settings, "RASTISI_DNS_MONITOR_ENABLED", False):
            from apps.stores.services import domain_monitor_service
            from apps.stores.services.dns_client import DnsPythonClient

            report["dns_monitor"] = domain_monitor_service.run_due(DnsPythonClient())
        if getattr(settings, "RASTISI_DOMAIN_HEALTH_ENABLED", False):
            from apps.stores.services import domain_health_service
            from apps.stores.services.dns_client import DnsPythonClient

            report["domain_health"] = domain_health_service.run_due(DnsPythonClient())
        from apps.stores.services import domain_assist_service

        report["assist_expired"] = domain_assist_service.expire_due()
        health = edge_spool.agent_health()
        report["agent_alive"] = health.alive
        self.stdout.write(json.dumps(report, sort_keys=True))
        if not health.alive:
            raise CommandError(f"edge agent heartbeat: {health.reason}")
