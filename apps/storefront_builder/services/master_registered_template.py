"""Use a registered R4 recipe as the base of a Master composition."""

from django.http import Http404

from apps.catalog.models import Category

from .. import global_region_registry, layout_preset_registry, section_registry, settings_schema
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


_PORTABLE_FIELDS = {"text", "textarea", "integer", "boolean", "choice", "color", "design", "appearance_override", "media"}


def split_document(document):
    overrides = document.get("registered_sections")
    if overrides is None:
        return document, {}
    if not isinstance(overrides, dict):
        raise CompositionError("registered_sections", "invalid_section_settings")
    return {key: value for key, value in document.items() if key != "registered_sections"}, overrides


def _section_for_slot(preset, slot):
    if preset is not None and isinstance(slot, str):
        for page, entries in preset.pages.items():
            for index, entry in enumerate(preset_service._visible_preset_entries(entries)):
                if preset_service._template_slot_key(preset, page, index) == slot:
                    return entry
    raise CompositionError("registered_sections", "unknown_section_slot")


def valid_section_anchors(reference, *, page=None):
    if not reference:
        return set()
    if isinstance(reference, str):
        preset = layout_preset_registry.get_layout_preset(reference)
    else:
        preset = resolve_reference(reference)
    if preset is None:
        return set()
    items = [(page, preset.pages.get(page, ()))] if page is not None else preset.pages.items()
    return {
        preset_service._template_slot_key(preset, p_slug, index)
        for p_slug, entries in items
        for index, _entry in enumerate(preset_service._visible_preset_entries(entries))
    }


def _editable_fields(definition):
    if definition.settings_schema is None:
        return []
    return [field for field in definition.settings_schema.fields if (
        field.field_type in _PORTABLE_FIELDS or field.field_type == "background"
        or field.field_type == "repeater" and all(item.field_type in _PORTABLE_FIELDS for item in field.repeater_item_fields)
    )]


def clean_settings(preset, slot, patch):
    entry = _section_for_slot(preset, slot)
    definition = section_registry.get_definition(entry.section_key)
    fields = _editable_fields(definition)
    if not isinstance(patch, dict) or not patch.keys() <= {field.key for field in fields}:
        raise CompositionError(f"registered_sections.{slot}", "invalid_section_settings")
    original = definition.default_settings() if entry.settings is None else definition.validate_settings(entry.settings)
    try:
        cleaned = settings_schema.clean_section_schema_patch(definition, patch, original)
    except ValueError as exc:
        raise CompositionError(f"registered_sections.{slot}", "invalid_section_settings") from exc
    return definition, fields, cleaned


def validate_overrides(reference, overrides, *, store, extra_stores=None):
    from .section_data_service import BackgroundAssetOwnershipError, validate_background_asset_ownership

    candidate_stores = [store, *(extra_stores or ())]
    candidate_stores = [s for s in candidate_stores if s is not None]
    assets = set()
    if overrides:
        preset = resolve_reference(reference)
        for slot, patch in overrides.items():
            _, fields, _ = clean_settings(preset, slot, patch)
            for values, key in settings_schema.section_media_locations(fields, patch):
                identity = values[key]
                if type(identity) is not int or not 1 <= identity <= 2**53 - 1:
                    raise CompositionError(f"registered_sections.{slot}.{key}", "invalid_section_settings")
                matched = False
                last_exc = None
                for cand_store in candidate_stores:
                    try:
                        validate_background_asset_ownership(store=cand_store, background={"mode": "image", "media_asset_id": identity})
                        matched = True
                        break
                    except BackgroundAssetOwnershipError as exc:
                        last_exc = exc
                if not matched:
                    raise CompositionError(f"registered_sections.{slot}.{key}", "unavailable_template_media") from last_exc
                assets.add(identity)
    return assets


def remap_media(reference, overrides, copied_ids):
    from copy import deepcopy

    result = deepcopy(overrides)
    if result:
        preset = resolve_reference(reference)
        for slot, patch in result.items():
            entry = _section_for_slot(preset, slot)
            fields = _editable_fields(section_registry.get_definition(entry.section_key))
            for values, key in settings_schema.section_media_locations(fields, patch):
                values[key] = copied_ids[values[key]]
    return result


def inspector(reference, overrides, slot):
    from ..r4_views import _with_variant_choice_labels, serialize_v4_section_field
    from ..workspace_layout import TAB_LABELS_FA

    definition, fields, settings = clean_settings(resolve_reference(reference), slot, overrides.get(slot, {}))
    fields = _with_variant_choice_labels(fields, definition)
    values = {field.key: settings.get(field.key, field.default) for field in fields}
    visible = settings_schema.compute_field_visibility(fields, values)
    hidden = {key for key, value in visible.items() if not value}
    controls = [
        serialize_v4_section_field(field, values[field.key], section_key=definition.key, settings=settings, hidden=hidden)
        for field in fields
    ]
    return {"label": definition.label_fa, "tabs": TAB_LABELS_FA, "fields": controls}


def preview_context(request, store, preset, page_type, overrides, *, media_store=None):
    """Render a read-only commercial candidate using only the resolved Store's data."""
    from ..views import _preview_page_context, _ReadyTemplateCandidateAppearanceVersion

    draft = layout_service.get_existing_draft(store)
    if draft is None:
        from apps.stores.internal_store import is_internal_platform_store

        if is_internal_platform_store(store):
            draft = layout_service.get_or_create_draft(store, user=getattr(request, "user", None))
        else:
            raise Http404
    candidate = preset_service.resolve_preset_candidate(draft, preset)
    page = candidate.pages[page_type]
    for section in page.sections:
        slot = section.template_slot_key
        if slot in overrides:
            _, _, section.settings = clean_settings(preset, slot, overrides[slot])
    items = render_service.build_candidate_render_items(
        page.sections, store,
        page_context=_preview_page_context(request, store, page_type),
        global_appearance=candidate.appearance_config,
        store_appearance=candidate.store_appearance,
        media_store=media_store,
    )
    request.storefront_appearance_version = _ReadyTemplateCandidateAppearanceVersion(candidate.appearance_config)

    def global_template(family, region, config):
        if candidate.store_appearance is None:
            return global_region_registry.resolve_global_renderer_template(region, config)
        return render_service.store_appearance_global_renderer_template(candidate.store_appearance, family, config)

    return {
        "rows": render_service.build_candidate_container_rows(page, items),
        "header_config": candidate.header_config,
        "footer_config": candidate.footer_config,
        "header_variant_template": global_template(
            "header", global_region_registry.GLOBAL_HEADER_REGION, candidate.header_config,
        ),
        "footer_variant_template": global_template(
            "footer", global_region_registry.GLOBAL_FOOTER_REGION, candidate.footer_config,
        ),
        "mobile_bottom_nav_template": global_template(
            "bottom_nav", global_region_registry.GLOBAL_MOBILE_NAV_REGION, candidate.footer_config,
        ),
        "store_appearance": candidate.store_appearance,
        "header_embedded": render_service.header_embedded_for(items),
        "nav_categories": Category.objects.filter(store=store, parent__isnull=True, is_active=True)
        .prefetch_related("children").order_by("order", "name"),
    }
