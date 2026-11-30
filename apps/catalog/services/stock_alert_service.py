"""One-shot, customer-requested notifications using the notification outbox."""

from django.db import transaction
from django.db.models import Count, IntegerField, OuterRef, Subquery, Value
from django.db.models.functions import Coalesce
from django.utils import timezone

from apps.catalog.models import StockAlertRequest
from apps.catalog.services.inventory_service import get_available_quantity
from apps.catalog.services.product_publish_service import storefront_visible_products
from apps.notifications.events import EMAIL
from apps.notifications.services.dispatcher import dispatch_event


def annotate_demand(products):
    counts = StockAlertRequest.objects.filter(
        product_id=OuterRef("pk"), queued_at__isnull=True,
    ).order_by().values("product_id").annotate(total=Count("customer", distinct=True))
    return products.annotate(stock_demand=Coalesce(
        Subquery(counts.values("total"), output_field=IntegerField()), Value(0),
    ))


def is_eligible(product, variant):
    if product.is_price_inquiry:
        return False
    if variant is not None:
        return product.is_variable and variant.product_id == product.pk and variant.is_active
    return not product.is_variable


@transaction.atomic
def request_alert(*, product, variant, customer):
    if not customer.email or not is_eligible(product, variant):
        return False
    if get_available_quantity(product=product, variant=variant) > 0:
        return False
    StockAlertRequest.objects.get_or_create(
        product=product, variant=variant, customer=customer, queued_at=None,
    )
    return True


@transaction.atomic
def queue_if_available(alert_id):
    alert = StockAlertRequest.objects.select_for_update().filter(pk=alert_id, queued_at__isnull=True).first()
    if alert is None:
        return False

    product = alert.product
    variant = alert.variant
    if not is_eligible(product, variant) or not alert.customer.email:
        return False
    if not storefront_visible_products(product.store).filter(pk=product.pk).exists():
        return False
    if get_available_quantity(product=product, variant=variant) <= 0:
        return False

    queued = dispatch_event(
        "catalog.stock_available", store=product.store, customer=alert.customer,
        context={"product_title": f"{product.name} — {variant.value}" if variant else product.name},
        channels=(EMAIL,), dedupe_key=f"stock-alert:{alert.pk}",
    )
    if not queued:
        return False
    alert.queued_at = timezone.now()
    alert.save(update_fields=("queued_at", "updated_at"))
    return True
