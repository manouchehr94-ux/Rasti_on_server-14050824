from django.core.management.base import BaseCommand
from django.db.models import Q

from apps.core.job_lock import single_instance

from apps.catalog.models import StockAlertRequest
from apps.catalog.services.stock_alert_service import queue_if_available


class Command(BaseCommand):
    help = "Queue requested back-in-stock emails in the standard notification outbox."

    def handle(self, *args, **options):
        with single_instance("queue_stock_alerts") as acquired:
            if not acquired:
                self.stdout.write("skipped: another queue_stock_alerts is running")
                return
            pending = StockAlertRequest.objects.filter(queued_at__isnull=True).filter(
                Q(variant__isnull=True, product__stock__gt=0)
                | Q(variant__is_active=True, variant__stock__gt=0),
            ).order_by("pk")
            count = sum(queue_if_available(pk) for pk in pending.values_list("pk", flat=True).iterator())
        self.stdout.write(f"Stock alerts queued: {count}")
