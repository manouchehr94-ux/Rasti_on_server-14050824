"""Public routes for pages in a store's published R4 document."""
from django.conf import settings
from django.http import Http404
from django.shortcuts import render
from django.urls import Resolver404, resolve
from django.views.decorators.http import require_safe

from apps.stores.resolution import resolve_store_for_storefront
from .composition_schema import NATIVE_ROLE_CANONICAL_PATHS, PRODUCT_LIST_COMPOSITION_PATH, CompositionError, page_placement
from .models import StorefrontLayout
from .services.canonical_routes import normalize_canonical_route
from .services.storefront_context_service import build_composition_page_context

# Reserve existing storefront, platform and static URL namespaces, including
# their slashless forms so Django's APPEND_SLASH behavior remains intact.
PUBLIC_PAGE_ROUTE = (
    r"^(?!(?:account|admin|admin-panel|admin-portal|billing|cart|checkout|"
    r"collections|journal|media|pages|products|sms|static)(?:/|$))"
    r"(?P<slug>[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_-]+)*)$"
)


def validate_public_page_routes(document):
    """Reject paths claimed by the existing storefront URL configuration."""
    seen_canonical_routes = set()
    for path, page in document.get("pages", {}).items():
        try:
            canonical, _ = normalize_canonical_route(path)
        except ValueError as exc:
            raise CompositionError(f"composition.pages.{path}", "reserved_storefront_path") from exc
        if canonical in seen_canonical_routes:
            raise CompositionError(f"composition.pages.{path}", "duplicate_canonical_route")
        seen_canonical_routes.add(canonical)
        if path == "/" or (path == PRODUCT_LIST_COMPOSITION_PATH and page.get("native_listing") is True) or (path in NATIVE_ROLE_CANONICAL_PATHS and page.get("native_role") == NATIVE_ROLE_CANONICAL_PATHS[path]):
            continue
        try:
            match = resolve(path, urlconf="shop_core.urls")
        except Resolver404:
            match = None
        if match is None or match.func is not composition_page:
            raise CompositionError(f"composition.pages.{path}", "reserved_storefront_path")


def composition_page_overrides(version, path, *, mode="published", native_listing=False, native_role=None):
    if not settings.RASTISI_R4_COMPOSITION_ENABLED or version is None:
        return {}
    document = version.composition
    page = document.get("pages", {}).get(path) if isinstance(document, dict) else None
    if not isinstance(page, dict) or (native_listing and page.get("native_listing") is not True and page.get("native_role") != "product_listing") or (native_role and page.get("native_role") != native_role):
        return {}
    context = {
        "composition_page_title": page["name"],
        "composition_page_mode": mode,
        "composition_body_placement": page_placement(path, "body"),
    }
    for slot in ("header", "footer"):
        region_mode = page[slot]
        context[f"composition_{slot}_hidden"] = region_mode == "hidden"
        context[f"composition_{slot}_placement"] = (
            page_placement(path, slot) if region_mode == "override" else f"shared_{slot}"
        )
    return context


def render_composition_page(request, store, version, path, *, mode="published"):
    overrides = composition_page_overrides(version, path, mode=mode)
    if not overrides:
        return None
    context = build_composition_page_context(request, store, version)
    context.update(overrides, is_draft_preview=mode != "published")
    return render(request, "storefront_builder/composition/public_page.html", context)


@require_safe
def composition_page(request, slug):
    if not settings.RASTISI_R4_COMPOSITION_ENABLED or len(slug) > 127:
        raise Http404
    store = resolve_store_for_storefront(request)
    layout = StorefrontLayout.objects.select_related("published_version").filter(store=store).first()
    if layout is None:
        raise Http404
    response = render_composition_page(request, store, layout.published_version, f"/{slug}")
    if response is None:
        raise Http404
    return response


_VIEW_TO_NATIVE_ROLE_PATH = {
    "catalog:product-list": "/products",
    "catalog:product-detail": "/product-detail",
    "catalog:collection-index": "/collections",
    "catalog:collection-detail": "/collections",
    "cart:detail": "/cart",
    "cart:item-update": "/cart",
    "cart:item-remove": "/cart",
    "cart:item-gift-wrap": "/cart",
    "orders:checkout-step1": "/checkout",
    "orders:checkout-set-shipping": "/checkout",
    "orders:checkout-set-payment": "/checkout",
    "orders:checkout-coupon-apply": "/checkout",
    "orders:checkout-coupon-remove": "/checkout",
    "orders:checkout-item-update": "/checkout",
    "orders:checkout-item-remove": "/checkout",
    "orders:checkout-pay": "/checkout",
    "customers:login": "/login",
    "customers:otp-login": "/login",
    "customers:account": "/account",
    "customers:account-order-detail": "/orders",
    "customers:wishlist": "/wishlist",
    "blog:index": "/journal",
    "blog:detail": "/journal-article",
}


def resolve_native_role_path(request, document):
    if not isinstance(document, dict):
        return None
    pages = document.get("pages")
    if not isinstance(pages, dict) or not pages:
        return None
    match = getattr(request, "resolver_match", None)
    view_name = getattr(match, "view_name", None) if match else None
    if view_name == "catalog:product-list":
        if request.GET.get("q") and "/search" in pages:
            return "/search"
        if request.GET.get("brand") and "/brands" in pages:
            return "/brands"
    candidate = _VIEW_TO_NATIVE_ROLE_PATH.get(view_name)
    if candidate and candidate in pages:
        return candidate
    return None
