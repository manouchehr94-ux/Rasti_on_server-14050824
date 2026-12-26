"""Audit (default) or safely recover (--apply) retired RastiSi platform fallback addresses
for active stores affected by earlier custom-domain activation logic.

Read-only by default. Never restores released, suspended, cross-tenant, reserved,
colliding, or ownership-transferred hostnames, and never alters ``is_primary``.
"""

import json

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from apps.stores.models import Store, StoreDomain
from apps.stores.services import domain_verification_service as dvs


class Command(BaseCommand):
    help = "Audit (default) or safely recover (--apply) retired same-store platform fallbacks for active stores."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Apply safe, audited recovery to affected active stores.")
        parser.add_argument("--store-slug", default="", help="Restrict to a single store slug.")
        parser.add_argument("--actor", default="", help="Username of the platform operator for audit attribution.")
        parser.add_argument("--reason", default="", help="Audit reason (required with --apply).")
        parser.add_argument("--json", action="store_true", dest="as_json", help="Emit machine-readable JSON.")

    def handle(self, *args, **options):
        apply_changes = bool(options["apply"])
        reason = (options["reason"] or "").strip()
        if apply_changes and not reason:
            raise CommandError("--reason is required when using --apply.")

        actor = None
        if options["actor"]:
            User = get_user_model()
            actor = User.objects.filter(username=options["actor"]).first()
            if actor is None:
                raise CommandError(f"Actor user not found: {options['actor']}")

        stores = Store.objects.filter(status=Store.Status.ACTIVE).order_by("pk")
        if options["store_slug"]:
            stores = stores.filter(slug=options["store_slug"])

        report = {"applied": apply_changes, "checked": 0, "already_healthy": 0, "affected": [], "recovered": [], "unrecoverable": []}
        for store in stores:
            report["checked"] += 1
            if dvs.eligible_platform_fallback(store) is not None:
                report["already_healthy"] += 1
                continue
            has_primary_custom = StoreDomain.objects.filter(
                store=store, domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN, is_primary=True, retired_at__isnull=True,
            ).exists()
            if not has_primary_custom:
                continue
            report["affected"].append(store.slug)
            if not apply_changes:
                continue
            try:
                res = dvs.recover_retired_platform_fallback(store=store, actor=actor, reason=reason)
                if res["recovered"]:
                    report["recovered"].append({"store": store.slug, "hostname": res["hostname"]})
            except dvs.DomainVerificationError as exc:
                report["unrecoverable"].append({"store": store.slug, "error": str(exc)})

        if options["as_json"]:
            self.stdout.write(json.dumps(report, ensure_ascii=False))
        else:
            self.stdout.write(
                f"checked={report['checked']} already_healthy={report['already_healthy']} "
                f"affected={len(report['affected'])} recovered={len(report['recovered'])} "
                f"unrecoverable={len(report['unrecoverable'])}"
            )
