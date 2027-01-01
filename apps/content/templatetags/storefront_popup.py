"""Render only eligible public pages, using the request's authoritative tenant."""
from django import template
from django.db.models import Q
from django.utils import timezone
from apps.content.models import StorefrontPopup

register = template.Library()
PAGE_GROUPS = {
    "catalog:home": "home", "catalog:product-list": "products",
    "catalog:product-detail": "products", "catalog:collection-index": "collections",
    "catalog:collection-detail": "collections", "blog:index": "journal",
    "blog:detail": "journal", "content:page-detail": "pages",
    "storefront-composition-page": "pages",
}


@register.simple_tag(takes_context=True)
def active_storefront_popup(context):
    request = context.get("request")
    store = getattr(request, "store", None)
    if not store or context.get("commercial_design_preview") or context.get("is_preview") or context.get("is_draft_preview"):
        return None
    match = getattr(request, "resolver_match", None)
    page = PAGE_GROUPS.get(getattr(match, "view_name", ""))
    if not page or request.method != "GET":
        return None
    # Never present a campaign over cart, payment, account, preview or admin.
    now = timezone.now()
    candidates = StorefrontPopup.objects.filter(store=store, is_active=True).filter(
        Q(starts_at__isnull=True) | Q(starts_at__lte=now),
        Q(ends_at__isnull=True) | Q(ends_at__gt=now),
    ).order_by("-priority", "-pk")
    for item in candidates.iterator():
        if item.scope == StorefrontPopup.Scope.ALL or (
            item.scope == StorefrontPopup.Scope.HOME and page == "home"
        ) or (item.scope == StorefrontPopup.Scope.SELECTED and page in (item.selected_pages or [])):
            return item
    return None
