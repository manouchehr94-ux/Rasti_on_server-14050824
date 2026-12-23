"""Run the reproducible verification of a DNS-provider adapter against an ISOLATED real test zone (docs/domains/CLOUDFLARE_VERIFICATION_PROCEDURE.md).

    CLOUDFLARE_TEST_TOKEN=... python manage.py verify_provider_adapter cloudflare --zone rastisi-test.example \\
        --i-confirm-this-is-an-isolated-test-zone --output evidence.json

The token is read from an environment variable (never from an argument, which would end up in the process list and the shell history). Only
the two documented test host names of the zone are written; everything created is removed; the evidence printed contains no credential.
Exit status 0 only when every check passed. This command does NOT register the adapter: that is a reviewed code change
(``domain_provider_connection.register_adapter`` with the evidence reference)."""

import json
import os

from django.core.management.base import BaseCommand, CommandError

from apps.stores.services import provider_verification as pv


class Command(BaseCommand):
    help = "Verify a DNS-provider adapter against an isolated real test zone (never production zones)."

    def add_arguments(self, parser):
        parser.add_argument("provider", choices=pv.SUPPORTED)
        parser.add_argument("--zone", required=True, help="The ISOLATED test zone (for example rastisi-test.example).")
        parser.add_argument("--token-env", default="CLOUDFLARE_TEST_TOKEN", help="Name of the environment variable holding a zone-scoped DNS:Edit token.")
        parser.add_argument("--allowlist-env", default="RASTISI_CLOUDFLARE_TEST_ZONE_ALLOWLIST", help="Env var holding comma-separated exact dedicated test zones allowed for live verification.")
        parser.add_argument("--i-confirm-this-is-an-isolated-test-zone", action="store_true", dest="confirmed")
        parser.add_argument("--max-existing-records", type=int, default=50, help="Refuse a zone with more records than this (default %(default)s).")
        parser.add_argument("--dry-run", action="store_true", help="Read only: token, zone and record count; nothing is written.")
        parser.add_argument("--output", default="", help="Also write the evidence JSON to this file.")

    def handle(self, *args, **options):
        if not options["confirmed"]:
            raise CommandError("refusing to run: pass --i-confirm-this-is-an-isolated-test-zone (the zone must be created only for this verification)")
        raw_allowlist = os.environ.get(options["allowlist_env"], "")
        allowed_zones = [z.strip().lower().rstrip(".") for z in raw_allowlist.split(",") if z.strip()]
        if not allowed_zones:
            raise CommandError(
                f"refusing to run: {options['allowlist_env']} must list exact dedicated test zones (production/customer zones are forbidden)"
            )
        target_zone = options["zone"].strip().lower().rstrip(".")
        if target_zone not in allowed_zones:
            raise CommandError(f"refusing to run: zone '{target_zone}' is not in {options['allowlist_env']}")
        token = os.environ.get(options["token_env"], "")
        if not token:
            raise CommandError(f"the environment variable {options['token_env']} is empty or not set")
        evidence = pv.run_cloudflare_verification(
            token, target_zone, allowed_test_zones=allowed_zones,
            max_existing_records=options["max_existing_records"], dry_run=options["dry_run"],
        )
        text = json.dumps(evidence, indent=2, sort_keys=True, ensure_ascii=False)
        self.stdout.write(text)
        if options["output"]:
            with open(options["output"], "w", encoding="utf-8") as handle:
                handle.write(text + "\n")
        if not evidence["all_passed"]:
            raise CommandError("verification FAILED: see the evidence above; do not register the adapter")
