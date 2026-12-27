"""After a DATABASE RESTORE: reconcile generation fencing with the edge that kept running (docs/domains/RECOVERY_CONTRACT.md).

Default is a read-only report. ``--apply`` raises every host's generation above everything the edge has seen, publishes the matching fence,
and cancels every operation still in flight. It changes nothing at the edge itself, activates nothing and issues nothing. It refuses while the
edge agent is running or while the normal ``process_domain_edge`` cycle holds its lock: stop the agent timer first.

Run it ONCE after restoring the database, before re-enabling the edge agent and the cron job."""

import json

from django.core.management.base import BaseCommand, CommandError

from apps.stores.services import domain_recovery_service as recovery


class Command(BaseCommand):
    help = "Report (default) or apply (--apply) the fencing reconciliation needed after a database restore."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Raise generations, publish fences, cancel in-flight operations. Needs the agent stopped.")
        parser.add_argument("--json", action="store_true", dest="as_json", help="Machine-readable output.")

    def handle(self, *args, **options):
        try:
            if options["apply"]:
                result = recovery.apply()
                payload = {"applied": True, **result}
            else:
                payload = {"applied": False, **recovery.plan()}
        except recovery.RecoveryError as exc:
            raise CommandError(str(exc)) from exc
        if options["as_json"]:
            self.stdout.write(json.dumps(payload, indent=2, sort_keys=True))
            return
        if payload["applied"]:
            self.stdout.write(f"recovery applied: {payload['fenced_hosts']} host(s) fenced, {payload['cancelled_operations']} operation(s) cancelled")
            for host in payload["unknown_to_database"]:
                self.stdout.write(f"  unknown to the database (fenced, never provisioned): {host}")
            for host in payload["needs_attention"]:
                self.stdout.write(f"  re-request or reconcile in the Domain Center: {host}")
            return
        self.stdout.write(f"agent alive: {payload['agent_alive']} (apply needs it stopped); hosts behind or unknown: {len(payload['behind'])}")
        for row in payload["hosts"]:
            marker = "BEHIND" if row["behind"] else "ok"
            self.stdout.write(f"  {marker:6} {row['hostname']}: database={row['db_generation']} fence={row['fence']} pending_jobs={row['pending_jobs']} -> {row['new_generation']}")
