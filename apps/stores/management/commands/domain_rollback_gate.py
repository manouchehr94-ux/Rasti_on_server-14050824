"""Offline application rollback boundary. Run under the deployment maintenance lock."""
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from apps.stores.models import DomainInfrastructure, DomainOperation, StoreDomain
from apps.stores.services import domain_history as history
from apps.stores.services.domain_assist_service import has_unresolved_writes_for_domain
from apps.stores.services.domain_verification_service import custom_domain_is_ready_for_activation, revoke_outstanding_approvals


def gate(cursor, enable):
    if connection.vendor == "postgresql":
        cursor.execute("DROP TRIGGER IF EXISTS freeze_custom_domains ON stores_storedomain")
        if enable:
            cursor.execute("""
                CREATE OR REPLACE FUNCTION prevent_legacy_domain_write() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                    IF OLD.domain_type = 'custom_domain' OR NEW.domain_type = 'custom_domain' THEN
                        RAISE EXCEPTION 'Custom domain management offline' USING ERRCODE = '23514';
                    END IF;
                    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
                    RETURN NEW;
                END $$;
                CREATE TRIGGER freeze_custom_domains BEFORE INSERT OR UPDATE OR DELETE
                ON stores_storedomain FOR EACH ROW EXECUTE FUNCTION prevent_legacy_domain_write();
            """)
        else:
            cursor.execute("DROP FUNCTION IF EXISTS prevent_legacy_domain_write()")
    elif connection.vendor == "sqlite":
        for op, columns in (("INSERT", ["NEW"]), ("UPDATE", ["OLD", "NEW"]), ("DELETE", ["OLD"])):
            cursor.execute(f"DROP TRIGGER IF EXISTS freeze_custom_{op}")
            if enable:
                condition = " OR ".join(f"{row}.domain_type = 'custom_domain'" for row in columns)
                cursor.execute(f"""CREATE TRIGGER freeze_custom_{op} BEFORE {op} ON stores_storedomain
                    WHEN {condition} BEGIN SELECT RAISE(ABORT, 'Custom domain management offline'); END""")
    else:
        raise CommandError("Unsupported database")


class Command(BaseCommand):
    help = "Quiesce all web and worker processes before entering N-1 or returning to N."

    def add_arguments(self, parser):
        parser.add_argument("mode", choices=["freeze", "resume"])

    @transaction.atomic
    def handle(self, mode, **kwargs):
        with connection.cursor() as cursor:
            if connection.vendor == "postgresql":
                cursor.execute("LOCK TABLE stores_storedomain IN ACCESS EXCLUSIVE MODE")
            if mode == "resume":
                gate(cursor, False)
                self.stdout.write("Writers enabled. Revalidate held domains before owner activation.")
                return
            if DomainOperation.objects.filter(status__in=DomainOperation.ACTIVE_STATUSES).exists():
                raise CommandError("Drain outstanding edge operations before rollback.")
            held = 0
            for d in StoreDomain.objects.filter(domain_type="custom_domain").order_by("hostname"):
                period = history.DomainOwnershipPeriod.objects.filter(current_domain=d).first()
                if (period and history.sender_busy(period)) or has_unresolved_writes_for_domain(d):
                    raise CommandError(f"Unresolved provider I/O on domain {d.pk}")
                if d.verification_status != "verified" or d.retired_at:
                    continue
                infra = DomainInfrastructure.objects.filter(domain=d).first()
                if (d.is_primary and (not infra or infra.state == "certificate_ready")
                        and custom_domain_is_ready_for_activation(d)):
                    continue
                period = history.current(d, history.lock_host(d.hostname))
                if not period.verified_at:
                    raise CommandError(f"Missing proof for domain {d.pk}")
                history.event(period, "rollback_hold")
                d.verification_status = "proved"
                d.is_primary = False
                d.verified_at = None
                d.save(update_fields=["verification_status", "verified_at", "is_primary", "updated_at"])
                held += 1
            revoke_outstanding_approvals()
            gate(cursor, True)
            self.stdout.write(f"Custom domain writes frozen. Held {held} domain(s).")
