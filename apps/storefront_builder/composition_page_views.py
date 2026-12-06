"""Public routes for pages in a store's published R4 document."""
from django.conf import settings
from django.http import Http404
from django.shortcuts import render
from django.urls import Resolver404, resolve
from django.views.decorators.http import require_safe

from apps.stores.resolution import resolve_store_for_storefront
from .composition_schema import PRODUCT_LIST_COMPOSITION_PATH, CompositionError, page_placement
from .models import StorefrontLayout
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
    for path, page in document.get("pages", {}).items():
        if path == "/" or (path == PRODUCT_LIST_COMPOSITION_PATH and page.get("native_listing") is True):
            continue
        try:
            match = resolve(path, urlconf="shop_core.urls")
        except Resolver404:
            match = None
        if match is None or match.func is not composition_page:
            raise CompositionError(f"composition.pages.{path}", "reserved_storefront_path")


def composition_page_overrides(version, path, *, mode="published", native_listing=False):
    if not settings.RASTISI_R4_COMPOSITION_ENABLED or version is None:
        return {}
    document = version.composition
    page = document.get("pages", {}).get(path) if isinstance(document, dict) else None
    if not isinstance(page, dict) or (native_listing and page.get("native_listing") is not True):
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
