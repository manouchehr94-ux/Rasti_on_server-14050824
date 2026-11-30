"""Apply a storefront's chosen retention period to CMS contact messages."""

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.content.models import StoreContactMessage
from apps.stores.models import Store


class Command(BaseCommand):
    help = "Count or delete expired contact messages for one store."

    def add_arguments(self, parser):
        parser.add_argument("--store", required=True, help="Store slug")
        parser.add_argument("--retention-days", required=True, type=int)
        parser.add_argument("--apply", action="store_true", help="Delete the matching messages")

    def handle(self, *args, **options):
        days = options["retention_days"]
        if not 1 <= days <= 3650:
            raise CommandError("Retention must be between 1 and 3650 days.")

        try:
            store = Store.objects.get(slug=options["store"])
        except Store.DoesNotExist as exc:
            raise CommandError("Store not found.") from exc

        cutoff = timezone.now() - timezone.timedelta(days=days)
        expired = StoreContactMessage.objects.filter(page__store=store, created_at__lt=cutoff)
        if not options["apply"]:
            self.stdout.write(f"Matching contact messages: {expired.count()}")
            return

        label = StoreContactMessage._meta.label
        _, deleted_by_model = expired.delete()
        self.stdout.write(f"Deleted contact messages: {deleted_by_model.get(label, 0)}")
