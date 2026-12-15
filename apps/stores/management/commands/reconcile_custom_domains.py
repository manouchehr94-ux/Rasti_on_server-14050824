"""Read-only inventory of custom domains, plus explicit adoption of reviewed legacy domains.

    manage.py reconcile_custom_domains                      # report only (default, changes nothing)
    manage.py reconcile_custom_domains --json
    manage.py reconcile_custom_domains --adopt HOST --note "reviewed 2026-12-09" --apply
    manage.py reconcile_custom_domains --unadopt HOST --apply

Never promotes a domain to primary, never retires one, never queues an edge operation, never issues or replaces a certificate.
"""

import json

from django.core.management.base import BaseCommand, CommandError

from apps.stores.hostnames import normalize_hostname
from apps.stores.models import StoreDomain
from apps.stores.services import domain_reconciliation_service as svc


class Command(BaseCommand):
    help = "Classify existing custom domains (read-only) and optionally adopt/unadopt a reviewed domain."

    def add_arguments(self, parser):
        parser.add_argument("--json", action="store_true", dest="as_json")
        parser.add_argument("--adopt", metavar="HOSTNAME")
        parser.add_argument("--unadopt", metavar="HOSTNAME")
        parser.add_argument("--note", default="")
        parser.add_argument("--apply", action="store_true", help="Actually write the adoption change (default: dry run).")

    def _domain(self, raw):
        try:
            hostname = normalize_hostname(raw)
        except Exception as exc:  # noqa: BLE001
            raise CommandError(f"invalid hostname: {exc}") from exc
        domain = StoreDomain.objects.select_related("store").filter(hostname=hostname, domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN, released_at__isnull=True).first()
        if domain is None:
            raise CommandError(f"no custom domain {hostname}")
        return domain

    def handle(self, *args, **opts):
        if opts["adopt"] and opts["unadopt"]:
            raise CommandError("use --adopt or --unadopt, not both")
        if opts["adopt"] or opts["unadopt"]:
            domain = self._domain(opts["adopt"] or opts["unadopt"])
            finding = svc.classify(domain)
            self.stdout.write(f"{domain.hostname}: {finding.classification} ({'; '.join(finding.reasons)})")
            if not opts["apply"]:
                self.stdout.write("dry run: nothing changed (add --apply to record the change)")
                return
            if opts["adopt"]:
                try:
                    svc.adopt(domain=domain, note=opts["note"])
                except svc.AdoptionError as exc:
                    raise CommandError(str(exc)) from exc
                self.stdout.write("adopted (no promotion, no certificate, no edge operation)")
            else:
                self.stdout.write("unadopted" if svc.unadopt(domain=domain) else "was not adopted")
            return

        findings = svc.reconcile()
        if opts["as_json"]:
            self.stdout.write(json.dumps({"summary": svc.summarize(findings), "domains": [f.as_dict() for f in findings]}, ensure_ascii=False, indent=2, sort_keys=True))
            return
        self.stdout.write(f"{len(findings)} custom domains; summary: {svc.summarize(findings)}")
        for f in findings:
            flags = ("static" if f.statically_allowed else "dynamic") + (",adopted" if f.adopted else "")
            self.stdout.write(f"{f.classification:26} {f.hostname}  store={f.store_slug}  [{flags}]  {f.recommendation}")
