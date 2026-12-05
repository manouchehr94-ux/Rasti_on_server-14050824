"""Authorized Master operations over the existing R4 composition format."""

from contextlib import ExitStack
from copy import deepcopy
import json

from django.conf import settings
from django.core.files.base import File
from django.db import transaction
from django.http import Http404, JsonResponse
from django.http.request import split_domain_port
from django.shortcuts import render
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.utils.http import content_disposition_header
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from apps.dashboard.decorators import permission_required, staff_required
from apps.stores.authorization import STOREFRONT_LAYOUT_MANAGE
from apps.stores.resolution import resolve_store_for_service

from .composition_schema import CompositionError, composition_pages, page_placement, validate_composition
from .models import MasterCompositionRelease, MasterCompositionTemplate, StorefrontPage, StorefrontSection
from .services import master_registered_template
from .services.composition_commands import _scoped_asset_ids, transform_document


# V4 JSON may embed media. The converted R4 composition keeps its separate schema size limit.
_MASTER_REQUEST_MAX_BYTES = 2 * 1024 * 1024


_METADATA = {"name": 120, "industry": 60, "style": 60}


def _metadata(values):
    result = {}
    for field, limit in _METADATA.items():
        value = values.get(field, "")
        if not isinstance(value, str) or len(value.strip()) > limit:
            raise ValueError(field)
        result[field] = value.strip()
    if not result["name"]:
        raise ValueError("name")
    return result


def _validate_document(store, document):
    validate_composition(document, asset_ids=_scoped_asset_ids(store=store, document=document) if document else set())
    from apps.catalog.services.product_publish_service import storefront_listing_products

    ids = {
        node["product_id"]
        for entry in (*document.get("regions", {}).values(), *document.get("library", {}).values())
        for node in entry["nodes"].values() if "product_id" in node
    }
    if ids and set(storefront_listing_products(store).filter(pk__in=ids).values_list("pk", flat=True)) != ids:
        raise ValueError("unknown_product")


def _validate_master_document(store, document, reference):
    composition, overrides = master_registered_template.split_document(document)
    _validate_document(store, composition)
    master_registered_template.validate_overrides(reference, overrides)


def _with_registered_settings(composition, overrides):
    if not overrides:
        return composition
    return {**(composition or {"schema_version": 1, "regions": {}}), "registered_sections": overrides}


def master_pages(document, registered_preset=None):
    pages = composition_pages(document)
    if not registered_preset:
        return pages
    preset = master_registered_template.resolve_reference(registered_preset)
    known = {value for value, _ in pages}
    return [*pages, *(choice for choice in StorefrontPage.PageType.choices
                     if choice[0] in preset.pages and choice[0] not in known)]


def _summary(template):
    release = template.releases.order_by("-number").first()
    return {
        "id": template.pk, "revision": template.revision, "archived": template.archived,
        "published_version": release.number if release else None,
        "pages": master_pages(template.draft, template.registered_preset),
        "registered_preset": template.registered_preset,
        **{field: getattr(template, field) for field in _METADATA},
    }


def _find(queryset, identity):
    if type(identity) is not int or identity < 1:
        raise ValueError("template")
    try:
        return queryset.get(pk=identity)
    except MasterCompositionTemplate.DoesNotExist as exc:
        raise Http404 from exc


def _read_positive_integer(value):
    if not value.isascii() or not value.isdecimal() or len(value) > 18 or int(value) < 1:
        raise Http404
    return int(value)


def can_author_master(request):
    host, _ = split_domain_port(request.get_host())
    return (
        request.user.is_superuser and settings.RASTISI_R4_COMPOSITION_ENABLED
        and settings.DEBUG and host.endswith(".localhost")
    )


def authoring_template(request, store, identity):
    if not can_author_master(request):
        raise Http404
    return _find(MasterCompositionTemplate.objects.filter(store=store, archived=False), _read_positive_integer(identity))


def _remember_document(template, document):
    if template.draft == document:
        return
    template.undo_documents = [*template.undo_documents[-19:], template.draft]
    template.redo_documents = []
    template.draft = document


def master_preview_regions(request, document, registered_preset=None):
    pages = document.get("pages", {})
    slug = request.GET.get("page", "/" if "/" in pages else "home")
    if registered_preset and slug not in pages:
        preset = master_registered_template.resolve_reference(registered_preset)
        if slug in preset.pages and slug != "home":
            return ("before_header", "shared_header", "shared_footer")
    if not pages or (slug == "home" and "/" not in pages):
        return ("before_header", "shared_header", "home_start", "home_end", "shared_footer")
    page = pages.get(slug)
    if page is None:
        raise Http404
    placements = ["before_header"]
    for slot in ("header", "body", "footer"):
        mode = page.get(slot, "override")
        if mode == "shared":
            placements.append(f"shared_{slot}")
        elif mode == "override":
            placements.append(page_placement(slug, slot))
    return placements


def _render_preview(request, store, document, title, *, canvas=None, registered_preset=None, media_store=None):
    document, overrides = master_registered_template.split_document(document)
    context = {
        "store": store, "document": document, "title": title, "canvas": canvas, "media_store": media_store,
        "mode": "editor" if canvas else "draft",
        "placements": master_preview_regions(request, document, registered_preset),
    }
    template_name = "storefront_builder/composition/master_preview.html"
    if registered_preset:
        preset = master_registered_template.resolve_reference(registered_preset)
        page_type = request.GET.get("page", "home")
        if page_type in preset.pages:
            context.update(master_registered_template.preview_context(request, store, preset, page_type, overrides))
            context["registered_page"] = page_type
            template_name = "storefront_builder/composition/master_registered_preview.html"
    response = render(request, template_name, context)
    if "registered_page" in context:
        response["Content-Security-Policy"] = "form-action 'none'; connect-src 'none'; frame-ancestors 'self'"
    return response


@never_cache
@xframe_options_sameorigin
@require_http_methods(["GET", "POST"])
@staff_required
@permission_required(STOREFRONT_LAYOUT_MANAGE)
def master_templates(request):
    if not can_author_master(request):
        raise Http404
    store = resolve_store_for_service(request)
    templates = MasterCompositionTemplate.objects.filter(store=store)
    if request.method == "GET":
        canvas = request.GET.get("canvas")
        if canvas is not None:
            template = authoring_template(request, store, canvas)
            if (slot := request.GET.get("registered_section")) is not None:
                _, overrides = master_registered_template.split_document(template.draft)
                try:
                    return JsonResponse(master_registered_template.inspector(template.registered_preset, overrides, slot))
                except CompositionError as exc:
                    raise Http404 from exc
            return _render_preview(
                request, store, template.draft, template.name,
                canvas=template, registered_preset=template.registered_preset,
            )
        preview = request.GET.get("preview")
        versions = request.GET.get("versions")
        identity = next((value for value in (preview, versions, request.GET.get("export")) if value is not None), None)
        if identity is None:
            from .layout_preset_registry import list_layout_presets

            return JsonResponse({
                "templates": [_summary(template) for template in templates.order_by("-id")],
                "registered_presets": [
                    {"key": preset.key, "version": preset.version, "name": preset.label_fa}
                    for preset in list_layout_presets()
                ],
            })
        template = _find(templates, _read_positive_integer(identity))
        if versions is not None:
            return JsonResponse({"versions": list(template.releases.order_by("-number").values_list("number", flat=True)),
                                 "pages": {release.number: master_pages(release.document, release.metadata.get("registered_preset"))
                                           for release in template.releases.all()}})
        document = template.draft
        metadata = {field: getattr(template, field) for field in _METADATA}
        registered_preset = template.registered_preset
        number = request.GET.get("version")
        if number is not None:
            release = template.releases.filter(number=_read_positive_integer(number)).first()
            if release is None:
                raise Http404
            document, metadata = release.document, release.metadata
            registered_preset = metadata.get("registered_preset", {})
        if preview is not None or request.GET.get("format") == "html":
            response = _render_preview(
                request, store, document, metadata["name"], registered_preset=registered_preset,
            )
            if preview is not None:
                return response
            from .v4_workspace import _static_html_export

            response = _static_html_export(request, response.content)
            response["Content-Disposition"] = content_disposition_header(True, f"rastisi-master-{template.pk}.html")
            return response
        response = JsonResponse({
            "format": "rastisi-r4-master", "version": 1,
            "metadata": metadata, "document": document,
            **({"registered_preset": registered_preset} if registered_preset else {}),
        })
        response["Content-Disposition"] = content_disposition_header(True, f"rastisi-master-{template.pk}.json")
        return response

    try:
        if len(request.body) > _MASTER_REQUEST_MAX_BYTES:
            raise ValueError("document_size_limit")
        payload = json.loads(request.body)
        if not isinstance(payload, dict):
            raise ValueError("invalid_payload")
        with ExitStack() as rollback:
            with transaction.atomic():
                template = _write(templates, store, payload, rollback=rollback)
                result = _summary(template) if template is not None else None
            rollback.pop_all()
    except CompositionError as exc:
        return JsonResponse({"error": exc.code, "path": exc.path}, status=400)
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return JsonResponse({"error": "invalid_master_change"}, status=400)
    if result is None:
        return JsonResponse({"error": "stale_revision"}, status=409)
    return JsonResponse({"ok": True, **result, "new_revision": result["revision"]})


def _write(templates, store, payload, *, rollback):
    action = payload.get("action")
    if action in ("create", "from_customer"):
        document = {}
        if action == "from_customer":
            from .services.layout_service import get_existing_draft

            source = get_existing_draft(store)
            if source is None:
                raise ValueError("no_customer_draft")
            document = source.composition
            _validate_document(store, document)
        return templates.create(store=store, draft=document, **_metadata(payload))
    if action == "from_registered":
        reference = payload.get("registered_preset")
        preset = master_registered_template.resolve_reference(reference)
        if preset is None:
            raise ValueError("registered_preset")
        metadata = _metadata({**payload, "name": payload.get("name") or preset.label_fa})
        return templates.create(store=store, registered_preset=reference, **metadata)
    if action == "import":
        imported = payload["template"]
        if not isinstance(imported, dict):
            raise ValueError("format")
        reference = {}
        if imported.get("format") == "rastisi-r4-master":
            if type(imported.get("version")) is not int or imported["version"] != 1:
                raise ValueError("format")
            metadata, document = imported["metadata"], imported["document"]
            reference = imported.get("registered_preset", {})
            master_registered_template.resolve_reference(reference)
        else:
            from .services.v4_composition_import import convert_v4_template, embedded_image_importer

            metadata, document = convert_v4_template(
                imported, import_image=embedded_image_importer(store, rollback),
                product_slots=payload.get("product_slots"),
            )
        _validate_master_document(store, document, reference)
        return templates.create(store=store, draft=document, registered_preset=reference, **_metadata(metadata))

    template = _find(templates.select_for_update(), payload.get("id"))
    if type(payload.get("revision")) is not int or payload["revision"] != template.revision:
        return None
    if action == "duplicate":
        return templates.create(
            store=store, draft=template.draft, name=template.name[:113] + " (کپی)",
            industry=template.industry, style=template.style, registered_preset=template.registered_preset,
        )
    fields = ["revision", "updated_at"]
    if action == "archive":
        template.archived = not template.archived
        fields.append("archived")
    elif template.archived:
        raise ValueError("archived")
    elif action == "metadata":
        metadata = _metadata(payload)
        for field, value in metadata.items():
            setattr(template, field, value)
        fields.extend(metadata)
    elif action == "edit":
        composition, overrides = master_registered_template.split_document(template.draft)
        mutation = payload["mutation"]
        if mutation.get("type") == "registered_section.update_settings":
            slot, patch = mutation.get("slot"), mutation.get("patch")
            if not isinstance(slot, str) or not isinstance(patch, dict):
                raise ValueError("invalid_section_settings")
            updated = {**overrides.get(slot, {}), **patch}
            preset = master_registered_template.resolve_reference(template.registered_preset)
            master_registered_template.clean_settings(preset, slot, updated)
            overrides = {**overrides, slot: updated}
        else:
            composition = transform_document(store=store, source=composition, mutation=mutation)
        _remember_document(template, _with_registered_settings(composition, overrides))
        fields.extend(("draft", "undo_documents", "redo_documents"))
    elif action in ("undo", "redo"):
        source, destination = (
            (template.undo_documents, template.redo_documents) if action == "undo"
            else (template.redo_documents, template.undo_documents)
        )
        if not source:
            raise ValueError("history_empty")
        _validate_master_document(store, source[-1], template.registered_preset)
        destination.append(template.draft)
        template.draft = source.pop()
        fields.extend(("draft", "undo_documents", "redo_documents"))
    elif action == "restore":
        number = payload.get("number")
        if type(number) is not int or not 1 <= number <= 2**31 - 1:
            raise ValueError("version")
        release = template.releases.filter(number=number).first()
        if release is None:
            raise Http404
        _validate_master_document(store, release.document, template.registered_preset)
        _remember_document(template, release.document)
        fields.extend(("draft", "undo_documents", "redo_documents"))
    elif action == "publish":
        _validate_master_document(store, template.draft, template.registered_preset)
        regions = template.draft.get("regions", {})
        if (not regions and not template.registered_preset) or any(
            region["placement"] == "unplaced" for region in regions.values()
        ):
            raise ValueError("unplaced")
        if payload.get("gallery") is True:
            composition, _ = master_registered_template.split_document(template.draft)
            _validate_portable(store, composition)
            if template.registered_preset:
                from .services import r4_mutation_service

                reference = template.registered_preset
                try:
                    r4_mutation_service.ensure_template_selectable(store=store, template_key=reference["key"])
                    r4_mutation_service._resolve_ready_template(reference["key"], reference["version"])
                except r4_mutation_service.R4MutationError as exc:
                    raise CompositionError("registered_preset", exc.code) from exc
                if "/" in template.draft.get("pages", {}):
                    raise CompositionError("pages./", "commercial_home_conflict")
        latest = template.releases.order_by("-number").first()
        template.releases.create(
            number=latest.number + 1 if latest else 1, document=template.draft,
            gallery_visible=payload.get("gallery") is True,
            metadata={
                **{field: getattr(template, field) for field in _METADATA},
                **({"registered_preset": template.registered_preset} if template.registered_preset else {}),
            },
        )
    else:
        raise ValueError("action")
    template.revision += 1
    template.save(update_fields=fields)
    return template


def _validate_portable(source_store, document):
    from .composition_page_views import validate_public_page_routes
    asset_ids = _scoped_asset_ids(store=source_store, document=document) if document else set()
    validate_composition(document, asset_ids=asset_ids)
    validate_public_page_routes(document)
    return asset_ids


def _design_nodes(document):
    for group in (*document.get("regions", {}).values(), *document.get("library", {}).values()):
        yield from group["nodes"].values()


def gallery_product_ids(document):
    return sorted({node["product_id"] for node in _design_nodes(document) if "product_id" in node})


def _map_release_products(document, store, targets, *, preview=False):
    from apps.catalog.services.product_publish_service import storefront_listing_products

    source_ids = gallery_product_ids(document)
    if not source_ids:
        return document
    if preview and not targets:
        mapping = {}
    else:
        if (not isinstance(targets, list) or len(targets) != len(source_ids)
                or any(type(pk) is not int or not 1 <= pk <= 2**53 - 1 for pk in targets)):
            raise CompositionError("product_ids", "template_product_mapping_required")
        available = set(storefront_listing_products(store).filter(pk__in=targets).values_list("pk", flat=True))
        if set(targets) != available:
            raise CompositionError("product_ids", "unknown_product")
        mapping = dict(zip(source_ids, targets, strict=True))
    design = deepcopy(document)
    for node in _design_nodes(design):
        source_id = node.pop("product_id", None)
        if source_id in mapping:
            node["product_id"] = mapping[source_id]
    return design


def _copy_release_media(document, source_store, target_store, asset_ids, rollback):
    from apps.content.models import MediaAsset

    if not asset_ids:
        return document
    copies = {}
    sources = MediaAsset.objects.filter(store=source_store, pk__in=asset_ids).order_by("pk")
    for source in sources:
        name = source.display_name
        try:
            with source.image.open("rb") as image:
                copy = MediaAsset(store=target_store)
                copy.image.save(name, File(image, name=name), save=False)
                rollback.callback(copy.image.storage.delete, copy.image.name)
                copy.save()
        except (OSError, ValueError) as exc:
            raise CompositionError("composition", "unavailable_template_media") from exc
        copies[source.pk] = copy.pk
    if copies.keys() != asset_ids:
        raise CompositionError("composition", "unavailable_template_media")
    design = deepcopy(document)
    for node in _design_nodes(design):
        if node["type"] == "image":
            node["props"]["asset_id"] = copies[node["props"]["asset_id"]]
    return design


def gallery_releases():
    return MasterCompositionRelease.objects.filter(
        gallery_visible=True, template__archived=False,
    ).select_related("template").order_by("template_id", "-number")


@never_cache
@xframe_options_sameorigin
@require_http_methods(["GET", "POST"])
@staff_required
@permission_required(STOREFRONT_LAYOUT_MANAGE)
def master_gallery(request, release_id):
    from .services import edit_history_service, preset_service, r4_mutation_service

    host, _ = split_domain_port(request.get_host())
    if not settings.DEBUG or not host.endswith(".localhost") or not settings.RASTISI_R4_COMPOSITION_ENABLED:
        raise Http404
    store = resolve_store_for_service(request)
    try:
        with ExitStack() as rollback:
            with transaction.atomic():
                release = gallery_releases().select_for_update().filter(pk=release_id).first()
                if release is None:
                    raise Http404
                reference = release.metadata.get("registered_preset", {})
                source_store = release.template.store
                if request.method == "GET":
                    selected = [int(pk) for pk in request.GET.getlist("product")]
                    design = _map_release_products(release.document, store, selected, preview=True)
                    return _render_preview(
                        request, store, design, release.metadata["name"],
                        registered_preset=reference, media_store=source_store,
                    )
                payload = json.loads(request.body)
                if (not isinstance(payload, dict) or payload.get("confirm_replace") is not True
                        or type(payload.get("draft_id")) is not int or type(payload.get("base_revision")) is not int):
                    raise ValueError("confirmation_required")
                release_design, registered_overrides = master_registered_template.split_document(release.document)
                asset_ids = _validate_portable(source_store, release_design)
                master_registered_template.validate_overrides(reference, registered_overrides)
                draft = r4_mutation_service._lock_active_draft(
                    store=store, base_revision=payload["base_revision"], expected_draft_id=payload["draft_id"],
                )
                from .composition_design import merge_design_system

                mapped = _map_release_products(release_design, store, payload.get("product_ids"))
                incoming_document = _copy_release_media(mapped, source_store, store, asset_ids, rollback)
                document = dict(draft.composition or {"schema_version": 1, "regions": {}})
                if design_system := merge_design_system(document, incoming_document):
                    document["design_system"] = design_system
                for field in ("regions", "library"):
                    current = document.get(field, {})
                    incoming = incoming_document.get(field, {})
                    if current.keys() & incoming.keys():
                        raise ValueError("design_conflict")
                    if current or incoming:
                        document[field] = {**current, **incoming}
                current_pages = document.get("pages", {})
                incoming_pages = incoming_document.get("pages", {})
                if current_pages.keys() & incoming_pages.keys():
                    raise ValueError("design_conflict")
                protected_home = {"home_start", "home_end"}
                if (
                    "/" in incoming_pages and any(
                        region["placement"] in protected_home for region in document.get("regions", {}).values()
                    )
                    or "/" in current_pages and any(
                        region["placement"] in protected_home for region in incoming_document["regions"].values()
                    )
                ):
                    raise ValueError("design_conflict")
                if incoming_pages:
                    document["pages"] = {**current_pages, **incoming_pages}
                _validate_document(store, document)
                before = edit_history_service.snapshot_draft(draft)
                if reference:
                    if "/" in document.get("pages", {}):
                        raise ValueError("commercial_home_conflict")
                    r4_mutation_service.ensure_template_selectable(store=store, template_key=reference["key"])
                    preset = r4_mutation_service._resolve_ready_template(reference["key"], reference["version"])
                    preset_service.switch_ready_template_preserving(draft, preset)
                    for slot, patch in registered_overrides.items():
                        section = StorefrontSection.objects.filter(page__version=draft, template_slot_key=slot).first()
                        if section is None:
                            raise CompositionError("registered_sections", "missing_template_slot")
                        if section.is_locked:
                            raise CompositionError("registered_sections", "locked_template_slot")
                        r4_mutation_service._apply_section_update_settings(store=store, draft=draft, mutation={
                            "section_id": section.pk, "patch": patch,
                        })
                draft.composition = document
                draft.save(update_fields=["composition"])
                edit_history_service.record_change(
                    draft=draft, actor=request.user, action_label="نصب قالب Master", before_state=before,
                )
                if payload.get("install_and_publish") is True:
                    draft.refresh_from_db(fields=["edit_revision"])
                    r4_mutation_service.publish_draft(
                        store=store, actor=request.user, base_revision=draft.edit_revision, expected_draft_id=draft.pk,
                    )
            rollback.pop_all()
    except r4_mutation_service.R4MutationError as exc:
        return JsonResponse(r4_mutation_service.error_response_body(exc), status=409)
    except CompositionError as exc:
        return JsonResponse({"ok": False, "code": exc.code, "path": exc.path}, status=400)
    except (ValueError, preset_service.InvalidPresetError, RecursionError):
        return JsonResponse({"ok": False, "code": "invalid_template_install"}, status=400)
    return JsonResponse({"ok": True})
