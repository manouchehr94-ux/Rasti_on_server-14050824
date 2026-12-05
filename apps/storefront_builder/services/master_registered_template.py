"""Use a registered R4 recipe as the base of a Master composition."""

from django.http import Http404

from apps.catalog.models import Category

from .. import layout_preset_registry
from ..composition_schema import CompositionError
from . import layout_service, preset_service, render_service


def resolve_reference(reference):
    if reference == {}:
        return None
    if isinstance(reference, dict) and reference.keys() == {"key", "version"}:
        key, version = reference["key"], reference["version"]
        if isinstance(key, str) and isinstance(version, str):
            preset = layout_preset_registry.get_layout_preset_version(key, version)
            if preset is not None:
                return preset
    raise CompositionError("registered_preset", "unknown_registered_preset")


def preview_context(request, store, preset, page_type):
    """Render a read-only commercial candidate using only the resolved Store's data."""
    from ..views import _preview_page_context, _ReadyTemplateCandidateAppearanceVersion

    draft = layout_service.get_existing_draft(store)
    if draft is None:
        raise Http404
    candidate = preset_service.resolve_preset_candidate(draft, preset)
    page = candidate.pages[page_type]
    items = render_service.build_candidate_render_items(
        page.sections, store,
        page_context=_preview_page_context(request, store, page_type),
        global_appearance=candidate.appearance_config,
        store_appearance=candidate.store_appearance,
    )
    request.storefront_appearance_version = _ReadyTemplateCandidateAppearanceVersion(candidate.appearance_config)
    return {
        "rows": render_service.build_candidate_container_rows(page, items),
        "header_config": candidate.header_config,
        "footer_config": candidate.footer_config,
        "header_variant_template": render_service.store_appearance_global_renderer_template(
            candidate.store_appearance, "header", candidate.header_config,
        ),
        "footer_variant_template": render_service.store_appearance_global_renderer_template(
            candidate.store_appearance, "footer", candidate.footer_config,
        ),
        "mobile_bottom_nav_template": render_service.store_appearance_global_renderer_template(
            candidate.store_appearance, "bottom_nav", candidate.footer_config,
        ),
        "store_appearance": candidate.store_appearance,
        "header_embedded": render_service.header_embedded_for(items),
        "nav_categories": Category.objects.filter(store=store, parent__isnull=True, is_active=True)
        .prefetch_related("children").order_by("order", "name"),
    }
