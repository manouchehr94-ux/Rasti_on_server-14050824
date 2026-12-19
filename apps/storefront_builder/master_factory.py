"""Authorized Master operations over the existing R4 composition format."""

from contextlib import ExitStack
from copy import deepcopy
import base64
import json
import secrets
from tempfile import TemporaryFile

from django.core.cache import cache

from django.conf import settings
from django.core.files.base import File
from django.db import transaction
from django.http import FileResponse, Http404, JsonResponse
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


from apps.stores.internal_store import (
    PLATFORM_MASTER_STORE_SLUG,
    PLATFORM_MASTER_STORE_SUBDOMAIN,
    PlatformMasterStoreCollisionError,
    get_or_create_platform_master_store,
)


def _normalized_publish_snapshot(*, document, name="", industry="", style="", thumbnail_page="", registered_preset=None):
    """Canonical representation of all publish-relevant Master template state.

    Excludes incidental release notes and version numbers while normalizing
    absent/empty optional fields so equivalent states never cause false dirty diffs.
    """
    return {
        "document": document if isinstance(document, dict) else {},
        "name": (name or "").strip(),
        "industry": (industry or "").strip(),
        "style": (style or "").strip(),
        "thumbnail_page": (thumbnail_page or "").strip(),
        "registered_preset": registered_preset if isinstance(registered_preset, dict) else {},
    }


def _template_has_unpublished_changes(template, latest_gallery_release):
    if template.archived:
        return False
    if latest_gallery_release is None:
        return True
    meta = latest_gallery_release.metadata if isinstance(latest_gallery_release.metadata, dict) else {}
    rel_snap = _normalized_publish_snapshot(
        document=latest_gallery_release.document,
        name=meta.get("name", ""),
        industry=meta.get("industry", ""),
        style=meta.get("style", ""),
        thumbnail_page=meta.get("thumbnail_page", ""),
        registered_preset=meta.get("registered_preset", {}),
    )
    tpl_snap = _normalized_publish_snapshot(
        document=template.draft,
        name=template.name,
        industry=template.industry,
        style=template.style,
        thumbnail_page=template.thumbnail_page,
        registered_preset=template.registered_preset,
    )
    return rel_snap != tpl_snap


def _document_referenced_asset_ids(document, registered_preset=None) -> set[int]:
    """Extract all integer MediaAsset IDs referenced in a composition document and its registered overrides."""
    if not isinstance(document, dict) or not document:
        return set()
    composition, overrides = master_registered_template.split_document(document)
    ids: set[int] = set()
    if isinstance(composition, dict):
        for entry in (*(composition.get("regions") or {}).values(), *(composition.get("library") or {}).values()):
            if not isinstance(entry, dict):
                continue
            for node in (entry.get("nodes") or {}).values():
                if not isinstance(node, dict):
                    continue
                props = node.get("props")
                if node.get("type") == "image" and isinstance(props, dict):
                    asset_id = props.get("asset_id")
                    if type(asset_id) is int and 1 <= asset_id <= 2**63 - 1:
                        ids.add(asset_id)
                for style_obj in (
                    node.get("style"),
                    *(ov.get("style") for ov in (node.get("overrides") or {}).values() if isinstance(ov, dict)),
                ):
                    if isinstance(style_obj, dict):
                        bg_id = style_obj.get("background_asset_id")
                        if type(bg_id) is int and 1 <= bg_id <= 2**63 - 1:
                            ids.add(bg_id)
    if registered_preset and isinstance(overrides, dict):
        for slot_patch in overrides.values():
            if not isinstance(slot_patch, dict):
                continue
            for key, val in slot_patch.items():
                if isinstance(val, int) and not isinstance(val, bool) and "media_asset_id" in key:
                    ids.add(val)
                elif key == "background" and isinstance(val, dict):
                    mid = val.get("media_asset_id")
                    if isinstance(mid, int) and not isinstance(mid, bool):
                        ids.add(mid)
                elif key == "items" and isinstance(val, list):
                    for item in val:
                        if isinstance(item, dict):
                            mid = item.get("image_media_asset_id")
                            if isinstance(mid, int) and not isinstance(mid, bool):
                                ids.add(mid)
    return ids


def _historical_template_asset_ids(template) -> set[int]:
    """Return all MediaAsset IDs already referenced in a template's draft, history, or releases."""
    ids = _document_referenced_asset_ids(template.draft, template.registered_preset)
    for hist_doc in (*(template.undo_documents or ()), *(template.redo_documents or ())):
        ids |= _document_referenced_asset_ids(hist_doc, template.registered_preset)
    for rel_doc in template.releases.values_list("document", flat=True):
        ids |= _document_referenced_asset_ids(rel_doc, template.registered_preset)
    return ids


def _platform_media_stores(template, platform_store=None):
    """Return deduplicated allowed media stores for a Platform Master template.

    Pre-upgrade platform templates created on a merchant store can still read
    their historical assets from ``template.store`` while all newly uploaded
    platform assets live on the sealed ``platform_store``.
    """
    p_store = platform_store or get_or_create_platform_master_store()
    if template is not None and template.store_id and template.store_id != p_store.pk:
        return (p_store, template.store)
    return (p_store,)


def _remap_document_media_ids(document, registered_preset, copies):
    """Remap MediaAsset IDs in a composition document and its registered overrides."""
    if not isinstance(document, dict) or not document or not copies:
        return document
    composition, overrides = master_registered_template.split_document(document)
    changed = False
    next_composition = deepcopy(composition) if isinstance(composition, dict) else composition
    if isinstance(next_composition, dict):
        for node in _design_nodes(next_composition):
            if node.get("type") == "image" and isinstance(node.get("props"), dict):
                aid = node["props"].get("asset_id")
                if aid in copies:
                    node["props"]["asset_id"] = copies[aid]
                    changed = True
            if isinstance(node.get("style"), dict):
                bg_id = node["style"].get("background_asset_id")
                if bg_id in copies:
                    node["style"]["background_asset_id"] = copies[bg_id]
                    changed = True
            for ov in (node.get("overrides") or {}).values():
                if isinstance(ov, dict) and isinstance(ov.get("style"), dict):
                    bg_id = ov["style"].get("background_asset_id")
                    if bg_id in copies:
                        ov["style"]["background_asset_id"] = copies[bg_id]
                        changed = True
    next_overrides = overrides
    if overrides and isinstance(overrides, dict):
        all_ids = _document_referenced_asset_ids(document, registered_preset)
        full_map = {aid: copies.get(aid, aid) for aid in all_ids}
        if registered_preset:
            remapped = master_registered_template.remap_media(registered_preset, overrides, full_map)
            if remapped != overrides:
                next_overrides = remapped
                changed = True
        else:
            remapped = deepcopy(overrides)
            for slot_patch in remapped.values():
                if not isinstance(slot_patch, dict):
                    continue
                for key, val in list(slot_patch.items()):
                    if isinstance(val, int) and not isinstance(val, bool) and "media_asset_id" in key and val in copies:
                        slot_patch[key] = copies[val]
                        changed = True
                    elif key == "background" and isinstance(val, dict) and val.get("media_asset_id") in copies:
                        val["media_asset_id"] = copies[val["media_asset_id"]]
                        changed = True
                    elif key == "items" and isinstance(val, list):
                        for item in val:
                            if isinstance(item, dict) and item.get("image_media_asset_id") in copies:
                                item["image_media_asset_id"] = copies[item["image_media_asset_id"]]
                                changed = True
            next_overrides = remapped
    if not changed:
        return document
    return _with_registered_settings(next_composition, next_overrides)


def _safe_delete_storage_file(storage, name: str) -> None:
    if not name:
        return
    try:
        storage.delete(name)
    except Exception:
        pass


def _verify_asset_readable(asset, *, store_slug: str, label: str) -> None:
    if not getattr(asset, "image", None) or not getattr(asset.image, "name", ""):
        raise RuntimeError(
            f"Cannot safely purge store {store_slug!r}: {label} media asset {asset.pk} has no storage file."
        )
    try:
        with asset.image.open("rb") as fh:
            fh.read(1)
    except (OSError, ValueError) as exc:
        raise RuntimeError(
            f"Cannot safely purge store {store_slug!r}: {label} media asset {asset.pk} is unreadable."
        ) from exc


def migrate_platform_master_templates_off_store(store, *, cleanup_stack: ExitStack | None = None):
    """Non-destructively transition pre-upgrade PLATFORM Master templates off a merchant store.

    Preserves all historical drafts, undo/redo history, published releases, and
    referenced media assets by cloning store-owned MediaAssets into the sealed
    internal platform master store and remapping asset references atomically.
    Fails closed (raising an exception so the surrounding transaction rolls back)
    if the sealed platform store cannot be resolved or any referenced media asset
    is missing, foreign-owned, or unreadable. When ``cleanup_stack`` is provided
    by an outer transaction (e.g. store purge), newly created storage files are
    registered on that stack so late failures or commit errors leave no orphans.
    """
    from apps.content.models import MediaAsset
    from apps.stores.internal_store import is_internal_platform_store

    if is_internal_platform_store(store):
        raise ValueError("cannot_migrate_internal_platform_store")

    local_stack = ExitStack() if cleanup_stack is None else None
    active_stack = cleanup_stack if cleanup_stack is not None else local_stack
    try:
        with transaction.atomic():
            templates = list(
                MasterCompositionTemplate.objects.select_for_update()
                .filter(store=store, library=MasterCompositionTemplate.Library.PLATFORM)
                .order_by("pk")
            )
            if not templates:
                return {"migrated_templates": 0, "migrated_releases": 0, "copied_media_assets": 0}

            platform_store = get_or_create_platform_master_store()
            if platform_store.pk == store.pk:
                raise ValueError("cannot_migrate_internal_platform_store")

            referenced_ids: set[int] = set()
            releases_by_tpl: dict[int, list] = {}
            release_presets: dict[int, dict] = {}
            for tpl in templates:
                referenced_ids |= _document_referenced_asset_ids(tpl.draft, tpl.registered_preset)
                for hist_doc in (*(tpl.undo_documents or ()), *(tpl.redo_documents or ())):
                    referenced_ids |= _document_referenced_asset_ids(hist_doc, tpl.registered_preset)
                rels = list(tpl.releases.select_for_update().order_by("number"))
                releases_by_tpl[tpl.pk] = rels
                for rel in rels:
                    rel_preset = (rel.metadata or {}).get("registered_preset") or tpl.registered_preset
                    release_presets[rel.pk] = rel_preset
                    referenced_ids |= _document_referenced_asset_ids(rel.document, rel_preset)

            allowed_store_ids = {store.pk, platform_store.pk}
            found_assets = list(
                MediaAsset.objects.select_for_update()
                .filter(pk__in=referenced_ids)
                .order_by("pk")
            ) if referenced_ids else []
            found_by_id = {asset.pk: asset for asset in found_assets}

            missing_ids = sorted(referenced_ids - set(found_by_id))
            if missing_ids:
                raise RuntimeError(
                    f"Cannot safely purge store {store.slug!r}: missing referenced media asset record(s) {missing_ids}."
                )

            foreign_ids = sorted(
                asset.pk for asset in found_assets if asset.store_id not in allowed_store_ids
            )
            if foreign_ids:
                raise RuntimeError(
                    f"Cannot safely purge store {store.slug!r}: foreign-owned media asset reference(s) {foreign_ids}."
                )

            platform_assets = [asset for asset in found_assets if asset.store_id == platform_store.pk]
            for p_asset in platform_assets:
                _verify_asset_readable(p_asset, store_slug=store.slug, label="platform")

            store_assets = [asset for asset in found_assets if asset.store_id == store.pk]
            copies: dict[int, int] = {}
            for source in store_assets:
                name = source.display_name
                _verify_asset_readable(source, store_slug=store.slug, label="historical")
                try:
                    with source.image.open("rb") as image:
                        copy = MediaAsset(store=platform_store)
                        copy.image.save(name, File(image, name=name), save=False)
                        active_stack.callback(_safe_delete_storage_file, copy.image.storage, copy.image.name)
                        copy.save()
                except (OSError, ValueError) as exc:
                    raise RuntimeError(
                        f"Cannot safely purge store {store.slug!r}: failed to copy historical "
                        f"platform template media asset {source.pk}."
                    ) from exc
                _verify_asset_readable(copy, store_slug=store.slug, label="remapped platform")
                copies[source.pk] = copy.pk

            migrated_releases = 0
            post_referenced_ids: set[int] = set()
            for tpl in templates:
                tpl.draft = _remap_document_media_ids(tpl.draft, tpl.registered_preset, copies)
                tpl.undo_documents = [
                    _remap_document_media_ids(doc, tpl.registered_preset, copies)
                    for doc in (tpl.undo_documents or [])
                ]
                tpl.redo_documents = [
                    _remap_document_media_ids(doc, tpl.registered_preset, copies)
                    for doc in (tpl.redo_documents or [])
                ]
                tpl.store = platform_store
                tpl.revision = (tpl.revision or 0) + 1
                tpl.save(update_fields=["store", "draft", "undo_documents", "redo_documents", "revision", "updated_at"])

                post_referenced_ids |= _document_referenced_asset_ids(tpl.draft, tpl.registered_preset)
                for hist_doc in (*(tpl.undo_documents or ()), *(tpl.redo_documents or ())):
                    post_referenced_ids |= _document_referenced_asset_ids(hist_doc, tpl.registered_preset)
                for rel in releases_by_tpl[tpl.pk]:
                    rel_preset = release_presets[rel.pk]
                    remapped_doc = _remap_document_media_ids(rel.document, rel_preset, copies)
                    if remapped_doc != rel.document:
                        rel.document = remapped_doc
                        rel.save(update_fields=["document", "updated_at"])
                    post_referenced_ids |= _document_referenced_asset_ids(rel.document, rel_preset)
                    migrated_releases += 1

            if post_referenced_ids:
                verified_platform_ids = set(
                    MediaAsset.objects.filter(store=platform_store, pk__in=post_referenced_ids)
                    .values_list("pk", flat=True)
                )
                unverified = sorted(post_referenced_ids - verified_platform_ids)
                if unverified:
                    raise RuntimeError(
                        f"Cannot safely purge store {store.slug!r}: unverified remapped media asset(s) {unverified}."
                    )

            remaining = MasterCompositionTemplate.objects.filter(
                store=store, library=MasterCompositionTemplate.Library.PLATFORM,
            ).count()
            if remaining:
                raise RuntimeError(
                    f"Store {store.slug!r} still owns {remaining} PLATFORM MasterCompositionTemplate record(s)."
                )

        if local_stack is not None:
            local_stack.pop_all()
        return {
            "migrated_templates": len(templates),
            "migrated_releases": migrated_releases,
            "copied_media_assets": len(copies),
        }
    finally:
        if local_stack is not None:
            local_stack.close()

def protect_platform_master_templates_on_store_delete(sender, instance, **kwargs):
    """Fail-closed pre_delete guard preventing CASCADE loss of PLATFORM Master templates."""
    from django.db.models import ProtectedError
    from apps.stores.internal_store import is_internal_platform_store

    if is_internal_platform_store(instance):
        raise ProtectedError(
            "The sealed internal platform master store cannot be deleted.",
            {instance},
        )
    platform_templates = list(
        MasterCompositionTemplate.objects.filter(
            store_id=instance.pk,
            library=MasterCompositionTemplate.Library.PLATFORM,
        )
    )
    if platform_templates:
        raise ProtectedError(
            "Cannot delete Store while it still owns PLATFORM MasterCompositionTemplate records; "
            "transition them to the sealed internal platform master store first.",
            platform_templates,
        )


def compute_master_metrics():
    """Authoritative KPI metrics shared by Platform Admin Hub and Master Studio."""
    from .layout_preset_registry import list_layout_presets, list_selectable_templates

    active_templates = list(
        MasterCompositionTemplate.objects.filter(
            library=MasterCompositionTemplate.Library.PLATFORM,
            archived=False,
        ).prefetch_related("releases")
    )
    master_templates_count = len(active_templates)
    published_gallery_count = 0
    unpublished_changes_count = 0
    for tpl in active_templates:
        releases = sorted(tpl.releases.all(), key=lambda r: r.number, reverse=True)
        latest_gallery = next((r for r in releases if r.gallery_visible), None)
        if latest_gallery is not None:
            published_gallery_count += 1
        if _template_has_unpublished_changes(tpl, latest_gallery):
            unpublished_changes_count += 1
    total_releases_count = MasterCompositionRelease.objects.filter(
        template__library=MasterCompositionTemplate.Library.PLATFORM,
    ).count()
    return {
        "master_templates_count": master_templates_count,
        "published_gallery_count": published_gallery_count,
        "unpublished_changes_count": unpublished_changes_count,
        "total_releases_count": total_releases_count,
        "registered_presets_count": len(list_layout_presets()),
        "selectable_presets_count": len(list_selectable_templates()),
    }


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


_MASTER_ERROR_MESSAGES_FA = {
    "unplaced_region": "کانتینر بدون جایگاه مشخص در صفحه قابل انتشار نیست؛ ابتدا جایگاه همه کانتینرها را تعیین کنید.",
    "empty_master_template": "قالب Master خالی است و هیچ کانتینر یا قالب پایه ثبت‌شده‌ای ندارد.",
    "unknown_registered_preset": "قالب پایه ثبت‌شده یا نسخه انتخاب‌شده در رجیستری قالب‌ها یافت نشد.",
    "unknown_appearance_template": "قالب پایه انتخاب‌شده در فهرست قالب‌های مجاز یافت نشد.",
    "template_version_mismatch": "نسخه قالب پایه ثبت‌شده با نسخه مجاز رجیستری مطابقت ندارد.",
    "template_not_selectable": "قالب پایه انتخاب‌شده در سیاست فعلی گالری مجاز به انتخاب نیست.",
    "commercial_home_conflict": "تداخل صفحه اصلی: قالب پایه تجاری نمی‌تواند هم‌زمان صفحه آزاد «/» داشته باشد.",
    "unknown_section_anchor": "لنگر سکشن انتخاب‌شده در قالب پایه ثبت‌شده وجود ندارد؛ جایگاه کانتینر را اصلاح کنید.",
    "missing_template_slot": "بخش متناظر در قالب مقصد یافت نشد؛ جایگاه کانتینر یا تنظیمات بخش ثبت‌شده را بررسی کنید.",
    "locked_template_slot": "یکی از بخش‌های مقصد قفل شده است و امکان اعمال تنظیمات قالب روی آن وجود ندارد.",
    "unknown_product": "محصول ارجاع‌شده در این قالب در فروشگاه مجاز یافت نشد.",
    "unavailable_template_media": "رسانه استفاده‌شده در این قالب در دسترس یا متعلق به این دامنه نیست.",
    "design_conflict": "تداخل شناسه یا جایگاه صفحه اصلی با چیدمان فعلی فروشگاه وجود دارد.",
    "confirmation_required": "برای جایگزینی چیدمان فعلی، تأیید صریح الزامی است.",
    "document_size_limit": "حجم سند قالب از سقف مجاز بیشتر است.",
    "name": "نام قالب نامعتبر یا خالی است.",
    "version": "شماره نسخه انتخاب‌شده معتبر نیست.",
    "action": "عملیات درخواستی برای قالب Master معتبر نیست.",
    "invalid_payload": "ساختار درخواست ارسالی معتبر نیست.",
    "invalid_master_change": "درخواست تغییر قالب Master معتبر نیست؛ داده‌های قالب و نسخه جاری را بررسی کنید.",
    "invalid_template_install": "نصب قالب در فروشگاه انجام نشد؛ وضعیت قالب و بخش‌های صفحه را بررسی کنید.",
}


def _master_error_message(code):
    return _MASTER_ERROR_MESSAGES_FA.get(code, _MASTER_ERROR_MESSAGES_FA["invalid_master_change"])


def _resolve_master_registered_preset(store, reference):
    """Resolve a Master template's registered preset for Gallery publish and Customer install.

    Validates exact ``{"key", "version"}`` identity via ``master_registered_template.resolve_reference``.
    Ready Templates (``is_ready_template=True``) continue through ``ensure_template_selectable`` and
    ``_resolve_ready_template``; registered structural base presets (``is_ready_template=False``,
    e.g. ``clean_minimal:v1``) are verified against ``template_gallery_policy.is_available_in_catalog``.
    """
    from . import template_gallery_policy
    from .services import r4_mutation_service

    preset = master_registered_template.resolve_reference(reference)
    if preset is None:
        raise CompositionError("registered_preset", "unknown_registered_preset")
    if preset.is_ready_template:
        try:
            r4_mutation_service.ensure_template_selectable(store=store, template_key=reference["key"])
            return r4_mutation_service._resolve_ready_template(reference["key"], reference["version"])
        except r4_mutation_service.R4MutationError as exc:
            raise CompositionError("registered_preset", exc.code) from exc
    if not template_gallery_policy.is_available_in_catalog(reference["key"]):
        raise CompositionError("registered_preset", "template_not_selectable")
    return preset


def _validate_section_anchors(document, valid_section_anchors):
    if valid_section_anchors is None or not isinstance(document, dict):
        return
    for rid, region in (document.get("regions") or {}).items():
        placement = region.get("placement", "")
        if isinstance(placement, str) and (
            placement.startswith("before_section:") or placement.startswith("after_section:")
        ):
            _, anchor = placement.split(":", 1)
            if anchor not in valid_section_anchors:
                raise CompositionError(f"regions.{rid}.placement", "unknown_section_anchor")


def _validate_document(store, document, *, extra_stores=None, valid_section_anchors=None):
    validate_composition(
        document,
        asset_ids=_scoped_asset_ids(store=store, document=document, extra_stores=extra_stores) if document else set(),
    )
    _validate_section_anchors(document, valid_section_anchors)
    from apps.catalog.services.product_publish_service import storefront_listing_products

    ids = {
        node["product_id"]
        for entry in (*document.get("regions", {}).values(), *document.get("library", {}).values())
        for node in entry["nodes"].values() if "product_id" in node
    }
    if ids and set(storefront_listing_products(store).filter(pk__in=ids).values_list("pk", flat=True)) != ids:
        raise ValueError("unknown_product")


def _validate_master_document(store, document, reference, *, extra_stores=None):
    composition, overrides = master_registered_template.split_document(document)
    anchors = master_registered_template.valid_section_anchors(reference) if reference else None
    _validate_document(store, composition, extra_stores=extra_stores, valid_section_anchors=anchors)
    master_registered_template.validate_overrides(reference, overrides, store=store, extra_stores=extra_stores)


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
    gallery_release = template.releases.filter(gallery_visible=True).order_by("-number").first()
    state = template.storefront_state if isinstance(template.storefront_state, dict) else {}
    diagnostics = state.get("import_diagnostics")
    has_unpublished_changes = _template_has_unpublished_changes(template, gallery_release)
    return {
        "id": template.pk, "revision": template.revision, "archived": template.archived,
        "scope": "private" if template.library == MasterCompositionTemplate.Library.PRIVATE else "platform",
        "published_version": release.number if release else None,
        "has_gallery_release": gallery_release is not None,
        "has_unpublished_changes": has_unpublished_changes,
        "pages": master_pages(template.draft, template.registered_preset),
        "registered_preset": template.registered_preset, "thumbnail_page": template.thumbnail_page,
        **({"import_diagnostics": diagnostics} if isinstance(diagnostics, dict) else {}),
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


def is_r4_authoring_host_allowed(request):
    """Authorize R4 Studio/Library/Overlay requests on local DEBUG hosts or explicitly enabled verified real domains."""
    if not settings.RASTISI_R4_COMPOSITION_ENABLED:
        return False
    host, _ = split_domain_port(request.get_host())
    host_l = (host or "").strip().lower().rstrip(".")
    if not host_l:
        return False
    platform_hosts = {
        h.strip().lower().rstrip(".")
        for h in getattr(settings, "RASTISI_PLATFORM_ADMIN_HOSTS", ())
        if isinstance(h, str) and h.strip()
    }
    if host_l in platform_hosts:
        user = getattr(request, "user", None)
        return bool(user and user.is_authenticated and user.is_superuser)
    if settings.DEBUG and host_l.endswith(".localhost"):
        return True
    if not getattr(settings, "RASTISI_R4_REAL_DOMAIN_AUTHORING_ENABLED", False):
        return False
    user = getattr(request, "user", None)
    if not (user and user.is_authenticated):
        return False
    from apps.stores.models import Store, StoreDomain, StoreMembership

    matched_store = None
    verified_domain = (
        StoreDomain.objects.filter(
            hostname__iexact=host_l,
            verification_status=StoreDomain.VerificationStatus.VERIFIED,
            store__status=Store.Status.ACTIVE,
        )
        .select_related("store")
        .first()
    )
    if verified_domain is not None:
        matched_store = verified_domain.store
    else:
        suffix = (getattr(settings, "RASTISI_ADMIN_DOMAIN_SUFFIX", "") or "").strip().lower().strip(".")
        if suffix and host_l.endswith(f".{suffix}"):
            subdomain = host_l[: -(len(suffix) + 1)]
            if subdomain and "." not in subdomain:
                matched_store = Store.objects.filter(
                    admin_subdomain__iexact=subdomain,
                    status=Store.Status.ACTIVE,
                ).first()

    if matched_store is None:
        return False

    req_store = getattr(request, "store", None)
    if req_store is not None:
        if req_store.pk != matched_store.pk or req_store.status != Store.Status.ACTIVE:
            return False

    if user.is_superuser:
        return True
    return StoreMembership.objects.filter(
        store=matched_store,
        user=user,
        status=StoreMembership.MembershipStatus.ACTIVE,
    ).exists()


def is_platform_admin_host(request):
    host, _ = split_domain_port(request.get_host())
    host_l = (host or "").strip().lower().rstrip(".")
    if not host_l:
        return False
    platform_hosts = {
        h.strip().lower().rstrip(".")
        for h in getattr(settings, "RASTISI_PLATFORM_ADMIN_HOSTS", ())
        if isinstance(h, str) and h.strip()
    }
    return host_l in platform_hosts


def can_use_libraries(request):
    return is_r4_authoring_host_allowed(request)


def can_author_master(request):
    user = getattr(request, "user", None)
    return bool(
        user
        and user.is_authenticated
        and user.is_active
        and user.is_superuser
        and getattr(settings, "RASTISI_R4_COMPOSITION_ENABLED", False)
        and is_platform_admin_host(request)
    )


def _library_templates(store, *, private):
    library = MasterCompositionTemplate.Library.PRIVATE if private else MasterCompositionTemplate.Library.PLATFORM
    templates = MasterCompositionTemplate.objects.filter(library=library)
    return templates.filter(store=store) if private else templates


def authoring_template(request, store, identity, *, private=False):
    if not (can_use_libraries(request) if private else can_author_master(request)):
        raise Http404
    return _find(_library_templates(store, private=private).filter(archived=False), _read_positive_integer(identity))


def _remember_document(template, document):
    if template.draft == document:
        return
    template.undo_documents = [*template.undo_documents[-19:], template.draft]
    template.redo_documents = []
    template.draft = document


def master_preview_regions(request, document, registered_preset=None, *, page=None):
    pages = document.get("pages", {})
    slug = page if page is not None else request.GET.get("page", "/" if "/" in pages else "home")
    if registered_preset and slug not in pages:
        preset = master_registered_template.resolve_reference(registered_preset)
        if slug in preset.pages:
            base = (
                ["before_header", "shared_header", "home_start", "home_end", "shared_footer"]
                if slug == "home"
                else ["before_header", "shared_header", "shared_footer"]
            )
            for anchor in sorted(master_registered_template.valid_section_anchors(registered_preset, page=slug)):
                base.append(f"before_section:{anchor}")
                base.append(f"after_section:{anchor}")
            return tuple(base)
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



_PREFLIGHT_PREVIEW_TTL_SECONDS = 900


def _preflight_preview_cache_key(store, user, *, private: bool, token: str) -> str:
    scope = "private" if private else "platform"
    return f"sfb:preflight_preview:{store.pk}:{user.pk}:{scope}:{token}"


def _render_preview(request, store, document, title, *, canvas=None, registered_preset=None, media_store=None,
                    thumbnail_page="", preflight_assets=None, page_document_settings=None):
    from django.conf import settings as django_settings
    from django.urls import get_urlconf, set_urlconf

    prev_urlconf = get_urlconf()
    switched_urlconf = prev_urlconf is not None and prev_urlconf != django_settings.ROOT_URLCONF
    prev_resolver_match = getattr(request, "resolver_match", None)
    if switched_urlconf:
        set_urlconf(django_settings.ROOT_URLCONF)
        request.resolver_match = None
    try:
        return _render_preview_inner(
            request, store, document, title,
            canvas=canvas, registered_preset=registered_preset, media_store=media_store,
            thumbnail_page=thumbnail_page, preflight_assets=preflight_assets,
            page_document_settings=page_document_settings,
        )
    finally:
        if switched_urlconf:
            request.resolver_match = prev_resolver_match
            set_urlconf(prev_urlconf)


def _render_preview_inner(request, store, document, title, *, canvas=None, registered_preset=None, media_store=None,
                          thumbnail_page="", preflight_assets=None, page_document_settings=None):
    document, overrides = master_registered_template.split_document(document)
    page = request.GET.get("page")
    if request.GET.get("thumbnail") == "1":
        pages = [slug for slug, _ in master_pages(document, registered_preset)]
        visible = {
            region["placement"] for region in document.get("regions", {}).values()
            if any(node["type"] not in {"container", "cell"} for node in region["nodes"].values())
        }
        page = thumbnail_page if thumbnail_page in pages else next(
            (slug for slug in pages if visible.intersection(
                master_preview_regions(request, document, registered_preset, page=slug)
            )), pages[0],
        )
    document_settings = (page_document_settings or {}).get(page or "/", {})
    context = {
        "store": store, "document": document, "title": title, "canvas": canvas, "media_store": media_store,
        "mode": "editor" if canvas else "draft",
        "is_editor_canvas": bool(canvas),
        "preview_locale": document_settings.get("locale", "fa"),
        "preview_direction": document_settings.get("direction", "rtl"),
        "placements": master_preview_regions(request, document, registered_preset, page=page),
        **({"preflight_assets": preflight_assets} if isinstance(preflight_assets, dict) else {}),
    }
    template_name = "storefront_builder/composition/master_preview.html"
    if registered_preset:
        preset = master_registered_template.resolve_reference(registered_preset)
        page_type = page or "home"
        if page_type in preset.pages:
            context.update(master_registered_template.preview_context(
                request, store, preset, page_type, overrides, media_store=media_store,
            ))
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
def master_templates(request, *, private=False):
    if not private:
        raise Http404
    if not can_use_libraries(request):
        raise Http404
    store = resolve_store_for_service(request)
    return handle_master_templates_for_store(request, store=store, private=True)


def handle_master_templates_for_store(request, *, store, private=False):
    if not (can_use_libraries(request) if private else can_author_master(request)):
        raise Http404
    templates = _library_templates(store, private=private)
    if request.method == "GET":
        preflight_token = (request.GET.get("preflight_preview") or "").strip()
        if preflight_token:
            from django.http import HttpResponse

            bundle = cache.get(_preflight_preview_cache_key(store, request.user, private=private, token=preflight_token))
            if not isinstance(bundle, dict) or "document" not in bundle:
                raise Http404
            if request.GET.get("preflight_original") == "1":
                original_pages = bundle.get("original_pages") or {}
                req_page = (request.GET.get("page") or "/").strip() or "/"
                safe_html = original_pages.get(req_page) or next(iter(original_pages.values()), None)
                if not isinstance(safe_html, str):
                    raise Http404
                orig_resp = HttpResponse(safe_html, content_type="text/html; charset=utf-8")
                orig_resp["Content-Security-Policy"] = (
                    "default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; "
                    "script-src 'none'; object-src 'none'; form-action 'none'; base-uri 'none'; frame-ancestors 'self'"
                )
                orig_resp["Cache-Control"] = "private, no-store"
                orig_resp["X-Content-Type-Options"] = "nosniff"
                return orig_resp
            data_uri_assets = bundle.get("data_uri_assets") or {}
            preflight_asset = (request.GET.get("preflight_asset") or "").strip()
            if preflight_asset:
                asset_id = _read_positive_integer(preflight_asset)
                data_uri = data_uri_assets.get(asset_id) or data_uri_assets.get(str(asset_id))
                if not isinstance(data_uri, str) or not data_uri.startswith("data:image/") or ";base64," not in data_uri:
                    raise Http404
                header, b64 = data_uri.split(";base64,", 1)
                mime = header.removeprefix("data:")
                if mime not in {"image/png", "image/jpeg", "image/webp"}:
                    raise Http404
                raw_bytes = base64.b64decode(b64)
                img_resp = HttpResponse(raw_bytes, content_type=mime)
                img_resp["Cache-Control"] = "private, no-store"
                img_resp["X-Content-Type-Options"] = "nosniff"
                return img_resp
            asset_url_map = {
                int(aid): f"{request.path}?preflight_preview={preflight_token}&preflight_asset={int(aid)}"
                for aid in data_uri_assets.keys()
            }
            response = _render_preview(
                request,
                store,
                bundle["document"],
                bundle.get("title") or "پیش‌نمایش پیش‌سنجی",
                preflight_assets=asset_url_map,
                page_document_settings=bundle.get("page_document_settings"),
            )
            response["Content-Security-Policy"] = (
                "default-src 'self' 'unsafe-inline' data:; script-src 'none'; object-src 'none'; "
                "form-action 'none'; frame-ancestors 'self'"
            )
            return response
        canvas = request.GET.get("canvas")
        if canvas is not None:
            template = authoring_template(request, store, canvas, private=private)
            store = template.store
            if (slot := request.GET.get("registered_section")) is not None:
                _, overrides = master_registered_template.split_document(template.draft)
                try:
                    return JsonResponse(master_registered_template.inspector(template.registered_preset, overrides, slot))
                except CompositionError as exc:
                    raise Http404 from exc
            media_stores = store if private else _platform_media_stores(template)
            return _render_preview(
                request, store, template.draft, template.name,
                canvas=template, registered_preset=template.registered_preset,
                media_store=media_stores,
            )
        preview = request.GET.get("preview")
        versions = request.GET.get("versions")
        identity = next((value for value in (preview, versions, request.GET.get("export")) if value is not None), None)
        if identity is None:
            from .layout_preset_registry import list_layout_presets

            customer_draft_info = None
            if private:
                from .services import layout_service

                active_draft = layout_service.get_existing_draft(store)
                if active_draft is not None:
                    customer_draft_info = {"id": active_draft.pk, "revision": active_draft.edit_revision}
            return JsonResponse({
                "templates": [_summary(template) for template in templates.order_by("-id")],
                "registered_presets": [
                    {"key": preset.key, "version": preset.version, "name": preset.label_fa}
                    for preset in list_layout_presets()
                ],
                **({"metrics": compute_master_metrics()} if not private else {}),
                **({"customer_draft": customer_draft_info} if customer_draft_info else {}),
            })
        template = _find(templates, _read_positive_integer(identity))
        store = template.store
        if versions is not None:
            return JsonResponse({"versions": list(template.releases.order_by("-number").values_list("number", flat=True)),
                                 "pages": {release.number: master_pages(release.document, release.metadata.get("registered_preset"))
                                           for release in template.releases.all()}})
        document = template.draft
        metadata = {field: getattr(template, field) for field in _METADATA}
        thumbnail_page = template.thumbnail_page
        registered_preset = template.registered_preset
        number = request.GET.get("version")
        if number is not None:
            release = template.releases.filter(number=_read_positive_integer(number)).first()
            if release is None:
                raise Http404
            document, metadata = release.document, release.metadata
            registered_preset = metadata.get("registered_preset", {})
            thumbnail_page = metadata.get("thumbnail_page", "")
        if preview is not None or request.GET.get("format") == "html":
            media_stores = store if private else _platform_media_stores(template)
            response = _render_preview(
                request, store, document, metadata["name"], registered_preset=registered_preset,
                media_store=media_stores, thumbnail_page=thumbnail_page,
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

    from .services import r4_mutation_service

    if (request.content_type or "").startswith("multipart/form-data"):
        return _handle_master_html_multipart(request, templates=templates, store=store, private=private)

    try:
        if len(request.body) > _MASTER_REQUEST_MAX_BYTES:
            raise ValueError("document_size_limit")
        payload = json.loads(request.body)
        if not isinstance(payload, dict):
            raise ValueError("invalid_payload")
        applied_draft_meta = {}
        with ExitStack() as rollback:
            with transaction.atomic():
                template = _write(
                    templates, store, payload, rollback=rollback, private=private, actor=request.user,
                    applied_meta=applied_draft_meta,
                )
                if template == "deleted":
                    result = {"id": applied_draft_meta.get("deleted_id"), "revision": 0, "deleted": True}
                else:
                    result = _summary(template) if template is not None else None
            rollback.pop_all()
    except r4_mutation_service.R4MutationError as exc:
        return JsonResponse(r4_mutation_service.error_response_body(exc), status=409)
    except CompositionError as exc:
        return JsonResponse(
            {"error": exc.code, "code": exc.code, "path": exc.path, "message": _master_error_message(exc.code)},
            status=400,
        )
    except ValueError as exc:
        raw_code = str(exc).strip()
        code = raw_code if raw_code in _MASTER_ERROR_MESSAGES_FA else "invalid_master_change"
        return JsonResponse({"error": code, "code": code, "message": _master_error_message(code)}, status=400)
    except (KeyError, TypeError, AttributeError, RecursionError):
        return JsonResponse(
            {"error": "invalid_master_change", "code": "invalid_master_change", "message": _master_error_message("invalid_master_change")},
            status=400,
        )
    if result is None:
        return JsonResponse({"error": "stale_revision"}, status=409)
    return JsonResponse({"ok": True, **result, "new_revision": result["revision"], **applied_draft_meta})


def _handle_master_html_multipart(request, *, templates, store, private=False):
    """Handle secure multipart HTML/ZIP preflight analysis and native draft import.

    Ownership and destination library are derived strictly from the server-side
    authorized endpoint (``private=False`` -> PLATFORM Master Studio;
    ``private=True`` -> PRIVATE Customer Studio scoped to ``store``).
    """
    from .services import authoring_contract
    from .services.html_template_import import (
        HtmlImportError,
        analyze_html_package_with_preview,
        convert_html_package,
        describe_import_error,
        write_diagnostic_report,
    )

    try:
        _assert_no_scope_tampering(request.POST, private=private)
    except CompositionError as exc:
        return JsonResponse({"error": exc.code, "path": exc.path, **describe_import_error(exc.code, exc.path)}, status=403)

    action = (request.POST.get("action") or "").strip()
    if action == "discard_preflight_preview":
        token = (request.POST.get("token") or "").strip()
        if token:
            cache.delete(_preflight_preview_cache_key(store, request.user, private=private, token=token))
        return JsonResponse({"ok": True})

    upload = request.FILES.get("file")
    if action not in {"analyze_html", "download_diagnostics", "import_html"} or upload is None:
        return JsonResponse({"error": "invalid_html_import_request"}, status=400)
    if action == "download_diagnostics":
        stream = TemporaryFile()
        try:
            report = write_diagnostic_report(upload, stream)
            if request.POST.get("analyzed_package_sha256") != report["package_sha256"]:
                stream.close()
                return JsonResponse({"error": "package_mismatch"}, status=409)
            stream.seek(0)
            return FileResponse(stream, as_attachment=True, filename="rastisi-import-diagnostics.ndjson")
        except HtmlImportError as exc:
            stream.close()
            return JsonResponse(describe_import_error(exc.code, exc.path), status=400)
        except BaseException:
            stream.close()
            raise
    if action == "analyze_html":
        try:
            analysis, preview_bundle = analyze_html_package_with_preview(upload)
        except HtmlImportError as exc:
            err = describe_import_error(exc.code, exc.path)
            fallback = {
                "acceptance_outcome": "CORRECTION_REQUIRED",
                "status": "not_convertible",
                "convertible": False,
                "pages": [],
                "page_count": 0,
                "asset_count": 0,
                "source_nodes": 0,
                "native_nodes": 0,
                "native_depth": 0,
                "blocking_errors": [err],
                "diagnostics": [],
            }
            return JsonResponse({
                "error": exc.code,
                "path": exc.path,
                **err,
                "acceptance_outcome": "CORRECTION_REQUIRED",
                "blocking_errors": [err],
                "correction_instruction_fa": authoring_contract.build_correction_instruction(fallback, lang="fa"),
                "correction_instruction_en": authoring_contract.build_correction_instruction(fallback, lang="en"),
            }, status=400)
        preview_fields = {}
        if preview_bundle is not None:
            token = secrets.token_urlsafe(24)
            cache.set(
                _preflight_preview_cache_key(store, request.user, private=private, token=token),
                preview_bundle,
                timeout=_PREFLIGHT_PREVIEW_TTL_SECONDS,
            )
            preview_fields["preflight_preview_token"] = token
            preview_fields["preflight_preview_url"] = f"{request.path}?preflight_preview={token}"
            if preview_bundle.get("original_pages"):
                preview_fields["preflight_original_preview_url"] = (
                    f"{request.path}?preflight_preview={token}&preflight_original=1"
                )
        return JsonResponse({"ok": True, "scope": "private" if private else "platform", **analysis, **preview_fields})

    raw_slots = (request.POST.get("product_slots") or "").strip()
    product_slots = {}
    if raw_slots:
        try:
            parsed = json.loads(raw_slots)
            if not isinstance(parsed, dict):
                raise ValueError("invalid_product_slots")
            product_slots = {str(k): int(v) for k, v in parsed.items()}
        except (ValueError, TypeError):
            return JsonResponse({"error": "invalid_product_slots", "path": "product_slots", **describe_import_error("invalid_product_slots", "product_slots")}, status=400)

    if product_slots:
        from apps.catalog.services.product_publish_service import storefront_listing_products

        requested_ids = set(product_slots.values())
        allowed_ids = set(storefront_listing_products(store).filter(pk__in=requested_ids).values_list("pk", flat=True))
        if requested_ids != allowed_ids:
            return JsonResponse(
                {"error": "unknown_product", "path": "product_slots", **describe_import_error("unknown_product", "product_slots")},
                status=400,
            )

    metadata_override = {
        field: (request.POST.get(field) or "").strip()
        for field in _METADATA
    }
    target_library = (
        MasterCompositionTemplate.Library.PRIVATE
        if private
        else MasterCompositionTemplate.Library.PLATFORM
    )
    # Independently enforce the exact same blocking validation contract on final import
    # and verify package correspondence when analyzed_package_sha256 is supplied.
    expected_sha256 = (request.POST.get("analyzed_package_sha256") or "").strip().lower()
    warnings_accepted = (request.POST.get("warnings_accepted") or "").strip().lower() in {"1", "true", "yes"}
    if not expected_sha256 or len(expected_sha256) != 64:
        return JsonResponse({
            "error": "preflight_identity_required",
            "path": "analyzed_package_sha256",
            "acceptance_outcome": "CORRECTION_REQUIRED",
            "message_fa": "ابتدا باید بسته را در مرحله پیش‌سنجی بررسی کنید تا شناسه معتبر آن ثبت شود.",
            "message_en": "Analyzed package identity (SHA-256) from preflight validation is required before import.",
        }, status=400)
    try:
        preflight_check, _ = analyze_html_package_with_preview(upload)
    except HtmlImportError as exc:
        err = describe_import_error(exc.code, exc.path)
        fallback = {
            "acceptance_outcome": "CORRECTION_REQUIRED",
            "status": "not_convertible",
            "convertible": False,
            "pages": [], "page_count": 0, "asset_count": 0,
            "source_nodes": 0, "native_nodes": 0, "native_depth": 0,
            "blocking_errors": [err], "diagnostics": [],
        }
        return JsonResponse({
            "error": exc.code, "path": exc.path, **err,
            "acceptance_outcome": "CORRECTION_REQUIRED",
            "blocking_errors": [err],
            "correction_instruction_fa": authoring_contract.build_correction_instruction(fallback, lang="fa"),
            "correction_instruction_en": authoring_contract.build_correction_instruction(fallback, lang="en"),
        }, status=400)

    if expected_sha256 and preflight_check.get("package_sha256") != expected_sha256:
        return JsonResponse({
            "error": "package_mismatch",
            "path": "file",
            "acceptance_outcome": "CORRECTION_REQUIRED",
            "message_fa": "فایل ارسالی با بسته بررسی‌شده در مرحله پیش‌سنجی مطابقت ندارد. لطفاً ابتدا پیش‌سنجی را مجدداً اجرا کنید.",
            "message_en": "Uploaded package does not match the previously analyzed package. Re-run preflight validation first.",
        }, status=409)

    if preflight_check.get("acceptance_outcome") == "UNVERIFIED":
        return JsonResponse({
            "error": "unverified_preflight",
            "acceptance_outcome": "UNVERIFIED",
            "message_en": "Preflight did not verify the package. Review the full diagnostics and re-run preflight.",
        }, status=400)

    if preflight_check.get("acceptance_outcome") == "READY_WITH_WARNINGS" and not warnings_accepted:
        return JsonResponse({
            "error": "warnings_acceptance_required",
            "path": "warnings_accepted",
            "acceptance_outcome": "READY_WITH_WARNINGS",
            "message_fa": "برای ورود بسته‌های دارای هشدار، تأیید صریح هشدارها الزامی است.",
            "message_en": "Explicit acceptance of disclosed warnings is required before importing this package.",
        }, status=400)

    if preflight_check.get("acceptance_outcome") == "CORRECTION_REQUIRED" or preflight_check.get("blocking_errors"):
        first_err = (preflight_check.get("blocking_errors") or [describe_import_error("invalid_html_import", "document")])[0]
        return JsonResponse({
            "error": first_err.get("code", "invalid_html_import"),
            "path": first_err.get("path", "document"),
            **first_err,
            "acceptance_outcome": "CORRECTION_REQUIRED",
            "blocking_errors": preflight_check.get("blocking_errors", []),
            "diagnostics": preflight_check.get("diagnostics", []),
            "diagnostics_truncated": preflight_check.get("diagnostics_truncated", False),
            "correction_instruction_fa": preflight_check.get("correction_instruction_fa", ""),
            "correction_instruction_en": preflight_check.get("correction_instruction_en", ""),
        }, status=400)

    if hasattr(upload, "seek"):
        upload.seek(0)

    apply_to_draft = private and (request.POST.get("apply_to_draft") or "").strip().lower() in {"1", "true", "yes"}
    try:
        with ExitStack() as rollback:
            with transaction.atomic():
                metadata, document, report = convert_html_package(
                    upload, store=store, rollback=rollback,
                    product_slots=product_slots, metadata_override=metadata_override,
                )
                if private:
                    _validate_document(store, document)
                else:
                    _validate_master_document(store, document, {})
                report_with_scope = {
                    **report,
                    "scope": "private" if private else "platform",
                    "acceptance_outcome": preflight_check.get("acceptance_outcome"),
                    "blocking_errors": preflight_check.get("blocking_errors", []),
                    "diagnostics": preflight_check.get("diagnostics", report.get("diagnostics", [])),
                    "diagnostics_truncated": preflight_check.get("diagnostics_truncated", False),
                    "diagnostics_cap": preflight_check.get("diagnostics_cap"),
                    "correction_instruction_fa": preflight_check.get("correction_instruction_fa", ""),
                    "correction_instruction_en": preflight_check.get("correction_instruction_en", ""),
                }
                template = templates.create(
                    store=store,
                    library=target_library,
                    draft=document,
                    registered_preset={},
                    storefront_state={"import_diagnostics": report_with_scope},
                    **_metadata(metadata),
                )
                applied_draft_revision = None
                if apply_to_draft:
                    from .services import edit_history_service

                    if (request.POST.get("confirm_replace") or "").strip().lower() not in {"1", "true", "yes"}:
                        raise CompositionError("confirm_replace", "confirmation_required")
                    draft_payload = {
                        "draft_id": int(request.POST.get("draft_id") or 0),
                        "base_revision": int(request.POST.get("base_revision") or -1),
                    }
                    draft = _lock_customer_draft(store, draft_payload)
                    before = edit_history_service.snapshot_draft(draft)
                    draft.composition = document
                    draft.save(update_fields=["composition"])
                    edit_history_service.record_change(
                        draft=draft, actor=request.user, action_label="ورود بسته HTML/ZIP خصوصی", before_state=before,
                    )
                    draft.refresh_from_db(fields=["edit_revision"])
                    applied_draft_revision = draft.edit_revision
                result = _summary(template)
            rollback.pop_all()
    except HtmlImportError as exc:
        return JsonResponse({"error": exc.code, "path": exc.path, **describe_import_error(exc.code, exc.path)}, status=400)
    except CompositionError as exc:
        return JsonResponse({"error": exc.code, "path": exc.path, **describe_import_error(exc.code, exc.path)}, status=400)
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return JsonResponse({"error": "invalid_html_import", "path": "document", **describe_import_error("invalid_html_import", "document")}, status=400)
    response_body = {"ok": True, **result, "new_revision": result["revision"], "import_report": report_with_scope}
    if applied_draft_revision is not None:
        response_body["applied_draft_revision"] = applied_draft_revision
    return JsonResponse(response_body)


def _lock_customer_draft(store, payload):
    from .services import r4_mutation_service

    for key in ("base_revision", "draft_id"):
        if type(payload.get(key)) is not int:
            raise CompositionError(key, "required")
    return r4_mutation_service._lock_active_draft(
        store=store, base_revision=payload["base_revision"], expected_draft_id=payload["draft_id"],
    )


_FORBIDDEN_SCOPE_OVERRIDE_KEYS = frozenset({
    "library", "store", "store_id", "owner_store_id", "target_scope", "template_type", "gallery_visible",
})


def _assert_no_scope_tampering(mapping, *, private: bool):
    for key in _FORBIDDEN_SCOPE_OVERRIDE_KEYS:
        if key in mapping and mapping.get(key) not in (None, ""):
            raise CompositionError(key, "scope_override_forbidden")
    if private and mapping.get("gallery") not in (None, "", False, "false", "0"):
        raise CompositionError("gallery", "scope_override_forbidden")


_RESTORABLE_SNAPSHOT_REQUIRED_KEYS = frozenset({
    "header_config",
    "footer_config",
    "appearance_config",
    "pages",
    "containers",
    "resource_pages",
    "template_provenance",
})


def _extract_restorable_storefront_snapshot(storefront_state):
    """Return a clean restorable snapshot dict ONLY when storefront_state is a complete snapshot.

    Diagnostics-only or incomplete metadata dicts (e.g. ``{"import_diagnostics": ...}``)
    must NEVER be passed to ``edit_history_service.restore_draft_state`` because doing so
    would wipe existing header/footer/appearance/sections/resource_pages/provenance.
    """
    if not isinstance(storefront_state, dict):
        return None
    candidate = {k: v for k, v in storefront_state.items() if k != "import_diagnostics"}
    if not _RESTORABLE_SNAPSHOT_REQUIRED_KEYS <= candidate.keys():
        return None
    return candidate


def _write(templates, store, payload, *, rollback, private=False, actor=None, applied_meta=None):
    if private and payload.get("action") in {"publish", "import", "from_registered", "restore"}:
        raise Http404
    _assert_no_scope_tampering(payload, private=private)
    library = MasterCompositionTemplate.Library.PRIVATE if private else MasterCompositionTemplate.Library.PLATFORM
    action = payload.get("action")
    if action in ("create", "from_customer"):
        if action == "from_customer" and not private:
            raise Http404
        document = {}
        storefront_state = {}
        if action == "from_customer":
            from .services import edit_history_service

            source = _lock_customer_draft(store, payload)
            if source is None:
                raise CompositionError("draft_id", "no_active_draft")
            document = source.composition
            _validate_document(store, document)
            storefront_state = edit_history_service.snapshot_draft(source)
            storefront_state.pop("composition")
        return templates.create(store=store, library=library, draft=document, storefront_state=storefront_state,
                                **_metadata(payload))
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
        elif imported.get("format") == "rastisi-ai-template-manifest":
            from .services.ai_manifest_import import validate_and_compile_ai_manifest
            from .services.v4_composition_import import embedded_image_importer

            metadata, document = validate_and_compile_ai_manifest(
                imported,
                import_image=embedded_image_importer(store, rollback),
                product_slots=payload.get("product_slots"),
            )
        else:
            from .services.v4_composition_import import convert_v4_template, embedded_image_importer

            metadata, document = convert_v4_template(
                imported, import_image=embedded_image_importer(store, rollback),
                product_slots=payload.get("product_slots"),
            )
        _validate_master_document(store, document, reference)
        return templates.create(store=store, draft=document, registered_preset=reference, **_metadata(metadata))

    template = _find(templates.select_for_update(), payload.get("id"))
    platform_store = None if private else store
    extra_media_stores = () if private else tuple(s for s in _platform_media_stores(template, platform_store) if s.pk != template.store_id)
    store = template.store
    if type(payload.get("revision")) is not int or payload["revision"] != template.revision:
        return None
    if action == "duplicate":
        dup_store = store if private else platform_store
        dup_draft = template.draft
        if not private and template.store_id != platform_store.pk and dup_draft:
            dup_comp, dup_overrides = master_registered_template.split_document(dup_draft)
            src_stores = _platform_media_stores(template, platform_store)
            dup_assets = _scoped_asset_ids(store=src_stores, document=dup_comp) if dup_comp else set()
            dup_assets |= master_registered_template.validate_overrides(
                template.registered_preset, dup_overrides, store=platform_store, extra_stores=(template.store,),
            )
            if dup_assets:
                dup_comp, dup_overrides = _copy_release_media(
                    dup_comp, dup_overrides, template.registered_preset, src_stores, platform_store, dup_assets, rollback,
                )
                dup_draft = _with_registered_settings(dup_comp, dup_overrides)
        return templates.create(
            store=dup_store, library=library, draft=dup_draft, storefront_state=template.storefront_state,
            name=template.name[:113] + " (کپی)",
            industry=template.industry, style=template.style, registered_preset=template.registered_preset,
            thumbnail_page=template.thumbnail_page,
        )
    fields = ["revision", "updated_at"]
    if action == "delete" and private:
        if payload.get("confirm_delete") is not True:
            raise CompositionError("confirm_delete", "confirmation_required")
        deleted_id = template.pk
        template.delete()
        if isinstance(applied_meta, dict):
            applied_meta["deleted"] = True
            applied_meta["deleted_id"] = deleted_id
        return "deleted"
    if action == "archive":
        template.archived = not template.archived
        fields.append("archived")
    elif template.archived:
        raise ValueError("archived")
    elif action == "update_from_customer" and private:
        from .services import edit_history_service

        draft = _lock_customer_draft(store, payload)
        _validate_document(store, draft.composition)
        existing_diag = (
            template.storefront_state.get("import_diagnostics")
            if isinstance(template.storefront_state, dict) else None
        )
        new_state = edit_history_service.snapshot_draft(draft)
        new_state.pop("composition")
        if isinstance(existing_diag, dict):
            new_state["import_diagnostics"] = existing_diag
        template.storefront_state = new_state
        _remember_document(template, draft.composition)
        fields.extend(("draft", "storefront_state", "undo_documents", "redo_documents"))
    elif action == "apply" and private:
        from .services import edit_history_service

        if payload.get("confirm_replace") is not True:
            raise CompositionError("confirm_replace", "confirmation_required")
        draft = _lock_customer_draft(store, payload)
        _validate_document(store, template.draft)
        _validate_portable(store, template.draft)
        before = edit_history_service.snapshot_draft(draft)
        restorable_snapshot = _extract_restorable_storefront_snapshot(template.storefront_state)
        if restorable_snapshot is not None:
            state = {**restorable_snapshot, "composition": deepcopy(template.draft)}
            if state != {**before, "composition": deepcopy(template.draft)}:
                if draft.sections.filter(is_locked=True).exists():
                    raise CompositionError("sections", "locked_layer")
                edit_history_service.restore_draft_state(draft, state)
            else:
                draft.composition = deepcopy(template.draft)
                draft.save(update_fields=["composition"])
        else:
            # Diagnostics-only or composition-only private template: replace ONLY the native
            # composition while preserving existing header, footer, appearance, sections,
            # resource pages, template provenance, and merchant content.
            draft.composition = deepcopy(template.draft)
            draft.save(update_fields=["composition"])
        edit_history_service.record_change(
            draft=draft, actor=actor, action_label="اعمال قالب خصوصی", before_state=before,
        )
        draft.refresh_from_db(fields=["edit_revision"])
        if isinstance(applied_meta, dict):
            applied_meta["applied_customer_draft_id"] = draft.pk
            applied_meta["applied_customer_revision"] = draft.edit_revision
        return template
    elif action == "metadata":
        metadata = _metadata(payload)
        for field, value in metadata.items():
            setattr(template, field, value)
        fields.extend(metadata)
        if "thumbnail_page" in payload:
            thumbnail_page = payload["thumbnail_page"]
            if not isinstance(thumbnail_page, str) or (
                thumbnail_page and thumbnail_page not in dict(master_pages(template.draft, template.registered_preset))
            ):
                raise CompositionError("thumbnail_page", "unknown_page")
            template.thumbnail_page = thumbnail_page
            fields.append("thumbnail_page")
    elif action == "edit":
        composition, overrides = master_registered_template.split_document(template.draft)
        mutation = payload["mutation"]
        def _apply_reg_resize_payload(slot_settings: dict, resize_data: dict) -> dict:
            if not isinstance(resize_data, dict):
                raise ValueError("invalid_resize_value")
            unknown = set(resize_data) - {"type", "slot", "breakpoint", "height", "width", "align"}
            changes = {k: resize_data[k] for k in ("height", "width", "align") if k in resize_data}
            bp = resize_data.get("breakpoint") or "base"
            if unknown or not changes or bp not in ("base", "tablet", "mobile"):
                raise ValueError("invalid_resize_value")
            suffix = "" if bp == "base" else f"_{bp}"
            mh_key, wp_key, wa_key = f"min_height{suffix}", f"width_pct{suffix}", f"width_align{suffix}"
            current_slot = dict(slot_settings)
            design = dict(current_slot.get("design") or {})
            for dim, val in changes.items():
                if dim == "height":
                    if val is None:
                        design.pop(mh_key, None)
                    elif isinstance(val, int) and not isinstance(val, bool) and 0 <= val <= 1600:
                        if val == 0:
                            if bp != "base" and ("min_height" in design or (bp == "mobile" and "min_height_tablet" in design)):
                                design[mh_key] = 0
                            else:
                                design.pop(mh_key, None)
                        else:
                            design[mh_key] = val
                    else:
                        raise ValueError("invalid_resize_value")
                elif dim == "width":
                    if val is None:
                        design.pop(wp_key, None)
                        design.pop(wa_key, None)
                    elif isinstance(val, int) and not isinstance(val, bool) and 30 <= val <= 100:
                        if val == 100:
                            design.pop(wa_key, None)
                            if bp != "base" and ("width_pct" in design or (bp == "mobile" and "width_pct_tablet" in design)):
                                design[wp_key] = 100
                            else:
                                design.pop(wp_key, None)
                        else:
                            design[wp_key] = val
                    else:
                        raise ValueError("invalid_resize_value")
                elif dim == "align":
                    if val is None or val in ("", "center"):
                        design.pop(wa_key, None)
                    elif val in ("start", "end"):
                        design[wa_key] = val
                    else:
                        raise ValueError("invalid_resize_value")
            if design:
                current_slot["design"] = design
            else:
                current_slot.pop("design", None)
            return current_slot

        if mutation.get("type") == "registered_section.update_settings":
            slot, patch = mutation.get("slot"), mutation.get("patch")
            if not isinstance(slot, str) or not isinstance(patch, dict):
                raise ValueError("invalid_section_settings")
            updated = {**overrides.get(slot, {}), **patch}
            if mutation.get("resize") is not None:
                updated = _apply_reg_resize_payload(updated, mutation["resize"])
            master_registered_template.validate_overrides(
                template.registered_preset, {slot: updated}, store=store, extra_stores=extra_media_stores,
            )
            overrides = {**overrides, slot: updated}
        elif mutation.get("type") == "registered_section.resize":
            slot = mutation.get("slot")
            if not isinstance(slot, str) or not slot:
                raise ValueError("invalid_resize_value")
            current_slot = _apply_reg_resize_payload(overrides.get(slot, {}), mutation)
            master_registered_template.validate_overrides(
                template.registered_preset, {slot: current_slot}, store=store, extra_stores=extra_media_stores,
            )
            overrides = {**overrides, slot: current_slot}
        else:
            valid_section_anchors = master_registered_template.valid_section_anchors(template.registered_preset)
            composition = transform_document(
                store=store, source=composition, mutation=mutation,
                extra_stores=extra_media_stores, valid_section_anchors=valid_section_anchors,
            )
        next_document = _with_registered_settings(composition, overrides)
        if not private and platform_store is not None and template.store_id != platform_store.pk:
            from apps.content.models import MediaAsset

            added_asset_ids = _document_referenced_asset_ids(
                next_document, template.registered_preset,
            ) - _historical_template_asset_ids(template)
            if added_asset_ids:
                owned_by_platform = MediaAsset.objects.filter(
                    store=platform_store, pk__in=added_asset_ids,
                ).count()
                if owned_by_platform != len(added_asset_ids):
                    raise CompositionError("asset_id", "forbidden_merchant_asset")
        _remember_document(template, next_document)
        fields.extend(("draft", "undo_documents", "redo_documents"))
    elif action in ("undo", "redo"):
        source, destination = (
            (template.undo_documents, template.redo_documents) if action == "undo"
            else (template.redo_documents, template.undo_documents)
        )
        if not source:
            raise ValueError("history_empty")
        _validate_master_document(store, source[-1], template.registered_preset, extra_stores=extra_media_stores)
        destination.append(template.draft)
        template.draft = source.pop()
        fields.extend(("draft", "undo_documents", "redo_documents"))
    elif action == "save_version" and private:
        _validate_document(store, template.draft)
        latest = template.releases.order_by("-number").first()
        template.releases.create(
            number=latest.number + 1 if latest else 1,
            document=template.draft,
            gallery_visible=False,
            metadata={
                **{field: getattr(template, field) for field in _METADATA},
                "thumbnail_page": template.thumbnail_page,
            },
        )
    elif action == "restore_version" and private:
        number = payload.get("number")
        if type(number) is not int or not 1 <= number <= 2**31 - 1:
            raise ValueError("version")
        release = template.releases.filter(number=number, gallery_visible=False).first()
        if release is None:
            raise Http404
        _validate_document(store, release.document)
        _remember_document(template, release.document)
        fields.extend(("draft", "undo_documents", "redo_documents"))
    elif action == "restore":
        number = payload.get("number")
        if type(number) is not int or not 1 <= number <= 2**31 - 1:
            raise ValueError("version")
        release = template.releases.filter(number=number).first()
        if release is None:
            raise Http404
        _validate_master_document(store, release.document, template.registered_preset, extra_stores=extra_media_stores)
        _remember_document(template, release.document)
        fields.extend(("draft", "undo_documents", "redo_documents"))
    elif action == "publish":
        _validate_master_document(store, template.draft, template.registered_preset, extra_stores=extra_media_stores)
        regions = template.draft.get("regions", {})
        if not regions and not template.registered_preset:
            raise CompositionError("regions", "empty_master_template")
        if any(region["placement"] == "unplaced" for region in regions.values()):
            raise CompositionError("regions", "unplaced_region")
        release_document = template.draft
        if payload.get("gallery") is True:
            composition, _ = master_registered_template.split_document(release_document)
            anchors = master_registered_template.valid_section_anchors(template.registered_preset) if template.registered_preset else None
            _validate_portable(store, composition, extra_stores=extra_media_stores, valid_section_anchors=anchors)
            if template.registered_preset:
                _resolve_master_registered_preset(store, template.registered_preset)
                if "/" in release_document.get("pages", {}):
                    raise CompositionError("pages./", "commercial_home_conflict")
        latest = template.releases.order_by("-number").first()
        template.releases.create(
            number=latest.number + 1 if latest else 1, document=release_document,
            gallery_visible=payload.get("gallery") is True,
            metadata={
                **{field: getattr(template, field) for field in _METADATA},
                "thumbnail_page": template.thumbnail_page,
                **({"registered_preset": template.registered_preset} if template.registered_preset else {}),
                **({"note": payload["note"].strip()[:120]} if isinstance(payload.get("note"), str) and payload["note"].strip() else {}),
            },
        )
    else:
        raise ValueError("action")
    template.revision += 1
    template.save(update_fields=fields)
    return template


def _validate_portable(source_store, document, *, extra_stores=None, valid_section_anchors=None):
    from .composition_page_views import validate_public_page_routes
    asset_ids = _scoped_asset_ids(store=source_store, document=document, extra_stores=extra_stores) if document else set()
    validate_composition(document, asset_ids=asset_ids)
    _validate_section_anchors(document, valid_section_anchors)
    validate_public_page_routes(document)
    from .composition_schema import validate_commercial_publication_requirements
    validate_commercial_publication_requirements(document)
    return asset_ids


def _design_nodes(document):
    for group in (*document.get("regions", {}).values(), *document.get("library", {}).values()):
        yield from group["nodes"].values()


def gallery_product_ids(document):
    return sorted({node["product_id"] for node in _design_nodes(document) if "product_id" in node})


def gallery_product_slots(document):
    return sorted({node["product_slot"] for node in _design_nodes(document) if "product_slot" in node and "product_id" not in node})


def _map_release_products(document, store, targets, *, preview=False, product_slots=None):
    from apps.catalog.services.product_publish_service import storefront_listing_products

    source_ids = gallery_product_ids(document)
    unresolved_slots = gallery_product_slots(document)
    if not source_ids and not unresolved_slots:
        return document
    mapping = {}
    slot_mapping = {}
    if source_ids:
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
    if product_slots is not None and not isinstance(product_slots, dict):
        raise CompositionError("product_slots", "invalid_product_slots")
    if isinstance(product_slots, dict) and product_slots:
        candidate_ids = []
        for slot_key, raw_pk in product_slots.items():
            try:
                parsed_slot = int(slot_key) if type(slot_key) is int or (isinstance(slot_key, str) and slot_key.isdigit()) else -1
            except (ValueError, TypeError):
                parsed_slot = -1
            if not 0 <= parsed_slot <= 2**53 - 1 or parsed_slot not in unresolved_slots:
                raise CompositionError("product_slots", "invalid_product_slots")
            if raw_pk in (None, ""):
                continue
            if type(raw_pk) is not int or not 1 <= raw_pk <= 2**53 - 1:
                raise CompositionError("product_slots", "unknown_product")
            candidate_ids.append(raw_pk)
            slot_mapping[parsed_slot] = raw_pk
        if candidate_ids:
            available_slots = set(storefront_listing_products(store).filter(pk__in=candidate_ids).values_list("pk", flat=True))
            if set(candidate_ids) != available_slots:
                raise CompositionError("product_slots", "unknown_product")
    design = deepcopy(document)
    for node in _design_nodes(design):
        source_id = node.pop("product_id", None)
        if source_id in mapping:
            node["product_id"] = mapping[source_id]
        elif "product_slot" in node and node["product_slot"] in slot_mapping:
            node["product_id"] = slot_mapping[node["product_slot"]]
    return design


def _copy_release_media(document, overrides, reference, source_store, target_store, asset_ids, rollback):
    from apps.content.models import MediaAsset

    if not asset_ids:
        return document, overrides
    copies = {}
    source_stores = tuple(source_store) if isinstance(source_store, (list, tuple, set)) else (source_store,)
    sources = MediaAsset.objects.filter(store__in=source_stores, pk__in=asset_ids).order_by("pk")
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
        if isinstance(node.get("style"), dict) and "background_asset_id" in node["style"]:
            node["style"]["background_asset_id"] = copies[node["style"]["background_asset_id"]]
        for ov in (node.get("overrides") or {}).values():
            if isinstance(ov, dict) and isinstance(ov.get("style"), dict) and "background_asset_id" in ov["style"]:
                ov["style"]["background_asset_id"] = copies[ov["style"]["background_asset_id"]]
    return design, master_registered_template.remap_media(reference, overrides, copies)


def gallery_releases():
    return MasterCompositionRelease.objects.filter(
        gallery_visible=True, template__archived=False, template__library=MasterCompositionTemplate.Library.PLATFORM,
    ).select_related("template").order_by("template_id", "-number")


def latest_gallery_releases():
    from django.db.models import Exists, OuterRef

    releases = gallery_releases()
    return releases.filter(~Exists(releases.filter(template_id=OuterRef("template_id"), number__gt=OuterRef("number"))))


def gallery_catalogue(*, url_name="dashboard:storefront-builder-v4-master-gallery", include_install=True):
    from django.urls import reverse

    entries = []
    for release in latest_gallery_releases():
        pages = master_pages(release.document, release.metadata.get("registered_preset"))
        url = reverse(url_name, args=[release.pk])
        entries.append({
            "key": f"master-{release.pk}", "release_id": release.pk, "source": "master_release",
            "version": release.number, "label": release.metadata["name"],
            "description": release.metadata["industry"], "industry": release.metadata["industry"],
            "style": release.metadata["style"], "page_count": len(pages), "pages": pages, "colors": {},
            "preview_url": url, "thumbnail_url": url + "?thumbnail=1",
            "install_url": url if include_install else "",
            "product_count": len(gallery_product_ids(release.document)),
            "unresolved_product_slots": gallery_product_slots(release.document),
        })
    return entries


@never_cache
@require_http_methods(["GET"])
@staff_required
@permission_required(STOREFRONT_LAYOUT_MANAGE)
def master_gallery_catalogue(request):
    if not can_use_libraries(request):
        raise Http404
    return JsonResponse({"templates": gallery_catalogue()})


@never_cache
@xframe_options_sameorigin
@require_http_methods(["GET", "POST"])
@staff_required
@permission_required(STOREFRONT_LAYOUT_MANAGE)
def master_gallery(request, release_id):
    from .services import edit_history_service, preset_service, r4_mutation_service

    if not can_use_libraries(request):
        raise Http404
    store = resolve_store_for_service(request)
    try:
        with ExitStack() as rollback:
            with transaction.atomic():
                release = gallery_releases().select_for_update().filter(pk=release_id).first()
                if release is None:
                    raise Http404
                reference = release.metadata.get("registered_preset", {})
                source_stores = _platform_media_stores(release.template)
                extra_source_stores = tuple(s for s in source_stores if s.pk != release.template.store_id)
                if request.method == "GET":
                    selected = [int(pk) for pk in request.GET.getlist("product")]
                    slot_params = {}
                    for raw_pair in request.GET.getlist("product_slot"):
                        if ":" in raw_pair:
                            s_key, s_val = raw_pair.split(":", 1)
                            slot_params[s_key] = int(s_val)
                    design = _map_release_products(
                        release.document, store, selected, preview=True,
                        product_slots=slot_params or None,
                    )
                    return _render_preview(
                        request, store, design, release.metadata["name"],
                        registered_preset=reference, media_store=source_stores,
                        thumbnail_page=release.metadata.get("thumbnail_page", ""),
                    )
                if len(request.body) > _MASTER_REQUEST_MAX_BYTES:
                    raise CompositionError("document", "document_size_limit")
                payload = json.loads(request.body)
                if not isinstance(payload, dict) or payload.get("confirm_replace") is not True:
                    raise CompositionError("confirm_replace", "confirmation_required")
                release_design, registered_overrides = master_registered_template.split_document(release.document)
                master_anchors = master_registered_template.valid_section_anchors(reference) if reference else None
                asset_ids = _validate_portable(
                    release.template.store, release_design, extra_stores=extra_source_stores,
                    valid_section_anchors=master_anchors,
                )
                asset_ids |= master_registered_template.validate_overrides(
                    reference, registered_overrides, store=release.template.store, extra_stores=extra_source_stores,
                )
                draft = _lock_customer_draft(store, payload)
                from .composition_design import merge_design_system

                mapped = _map_release_products(release_design, store, payload.get("product_ids"), product_slots=payload.get("product_slots"))
                incoming_document, registered_overrides = _copy_release_media(
                    mapped, registered_overrides, reference, source_stores, store, asset_ids, rollback,
                )
                if payload.get("replace_composition") is True:
                    document = incoming_document
                    if payload.get("preserve_customer_design_system") is True and isinstance(draft.composition, dict):
                        existing_ds = draft.composition.get("design_system")
                        if isinstance(existing_ds, dict) and existing_ds:
                            incoming_ds = dict(document.get("design_system") or {})
                            merged_ds = {**incoming_ds, **existing_ds}
                            if isinstance(incoming_ds.get("colors"), dict) and isinstance(existing_ds.get("colors"), dict):
                                merged_ds["colors"] = {**incoming_ds["colors"], **existing_ds["colors"]}
                            if isinstance(incoming_ds.get("typography"), dict) and isinstance(existing_ds.get("typography"), dict):
                                merged_ds["typography"] = {**incoming_ds["typography"], **existing_ds["typography"]}
                            document = {**document, "design_system": merged_ds}
                else:
                    document = dict(draft.composition or {"schema_version": 1, "regions": {}})
                    if design_system := merge_design_system(document, incoming_document):
                        document["design_system"] = design_system
                    for field in ("regions", "library"):
                        current = document.get(field, {})
                        incoming = incoming_document.get(field, {})
                        if current.keys() & incoming.keys():
                            raise CompositionError("composition", "design_conflict")
                        if current or incoming:
                            document[field] = {**current, **incoming}
                    current_pages = document.get("pages", {})
                    incoming_pages = incoming_document.get("pages", {})
                    if current_pages.keys() & incoming_pages.keys():
                        raise CompositionError("composition", "design_conflict")
                    protected_home = {"home_start", "home_end"}
                    if (
                        "/" in incoming_pages and any(
                            region["placement"] in protected_home for region in document.get("regions", {}).values()
                        )
                        or "/" in current_pages and any(
                            region["placement"] in protected_home for region in incoming_document["regions"].values()
                        )
                    ):
                        raise CompositionError("composition", "design_conflict")
                    if incoming_pages:
                        document["pages"] = {**current_pages, **incoming_pages}
                _validate_document(store, document, valid_section_anchors=master_anchors)
                before = edit_history_service.snapshot_draft(draft)
                if reference:
                    if "/" in document.get("pages", {}):
                        raise CompositionError("pages./", "commercial_home_conflict")
                    preset = _resolve_master_registered_preset(store, reference)
                    if preset.is_ready_template:
                        preset_service.switch_ready_template_preserving(draft, preset)
                    else:
                        preset_service.apply_preset(draft, preset)
                    for slot, patch in registered_overrides.items():
                        section = StorefrontSection.objects.filter(page__version=draft, template_slot_key=slot).first()
                        if section is None:
                            raise CompositionError("registered_sections", "missing_template_slot")
                        if section.is_locked:
                            raise CompositionError("registered_sections", "locked_template_slot")
                        r4_mutation_service._apply_section_update_settings(store=store, draft=draft, mutation={
                            "section_id": section.pk, "patch": patch,
                        })
                    # Remap registered template_slot_key section anchors to this customer store's live section stable_ids
                    slot_to_stable_id = {
                        sec.template_slot_key: str(sec.stable_id)
                        for sec in StorefrontSection.objects.filter(page__version=draft).exclude(template_slot_key="")
                    }
                    customer_anchors = {
                        str(sid)
                        for sid in StorefrontSection.objects.filter(page__version=draft).values_list("stable_id", flat=True)
                    }
                    if document.get("regions"):
                        remapped_regions = {}
                        for rid, region in document["regions"].items():
                            placement = region.get("placement", "")
                            if isinstance(placement, str) and (
                                placement.startswith("before_section:") or placement.startswith("after_section:")
                            ):
                                prefix, anchor = placement.split(":", 1)
                                if anchor in slot_to_stable_id:
                                    region = {**region, "placement": f"{prefix}:{slot_to_stable_id[anchor]}"}
                                elif anchor not in customer_anchors:
                                    raise CompositionError(f"regions.{rid}.placement", "missing_template_slot")
                            remapped_regions[rid] = region
                        document = {**document, "regions": remapped_regions}
                    _validate_document(store, document, valid_section_anchors=customer_anchors)
                draft.composition = document
                provenance = dict(draft.template_provenance or {})
                provenance["master_release"] = {
                    "template_id": release.template_id,
                    "release_id": release.pk,
                    "number": release.number,
                    "name": release.metadata.get("name", ""),
                }
                draft.template_provenance = provenance
                draft.save(update_fields=["composition", "template_provenance"])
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
        return JsonResponse(
            {"ok": False, "code": exc.code, "path": exc.path, "message": _master_error_message(exc.code)},
            status=400,
        )
    except (ValueError, preset_service.InvalidPresetError, RecursionError):
        return JsonResponse(
            {"ok": False, "code": "invalid_template_install", "message": _master_error_message("invalid_template_install")},
            status=400,
        )
    return JsonResponse({"ok": True})


@never_cache
@require_http_methods(["GET", "POST"])
@staff_required
@permission_required(STOREFRONT_LAYOUT_MANAGE)
def instruction_builder_api(request, *, private=False):
    """Server-scoped Instruction Builder & Technical Standard download endpoint.

    Automatically derives template scope (platform vs private) from the
    authorized environment without exposing any template-type selector.
    """
    if not (can_use_libraries(request) if private else can_author_master(request)):
        raise Http404
    resolve_store_for_service(request)
    return handle_instruction_builder(request, private=private)


def handle_instruction_builder(request, *, private=False):
    if not (can_use_libraries(request) if private else can_author_master(request)):
        raise Http404

    from django.http import HttpResponse
    from .services import authoring_contract

    scope = "private" if private else "platform"
    contract = authoring_contract.build_authoring_contract()

    if request.method == "GET":
        download = (request.GET.get("download") or "").strip().lower()
        lang = (request.GET.get("lang") or "fa").strip().lower()
        if lang not in {"fa", "en"}:
            lang = "fa"
        if download == "standard_fa":
            resp = HttpResponse(authoring_contract.render_technical_standard_fa(contract), content_type="text/markdown; charset=utf-8")
            resp["Content-Disposition"] = content_disposition_header(True, "RASTISI_TEMPLATE_AUTHORING_STANDARD_FA.md")
            return resp
        if download == "standard_en":
            resp = HttpResponse(authoring_contract.render_technical_standard_en(contract), content_type="text/markdown; charset=utf-8")
            resp["Content-Disposition"] = content_disposition_header(True, "RASTISI_TEMPLATE_AUTHORING_STANDARD_EN.md")
            return resp
        if download == "dev_guide":
            resp = HttpResponse(authoring_contract.render_frontend_developer_guide(contract), content_type="text/markdown; charset=utf-8")
            resp["Content-Disposition"] = content_disposition_header(True, "RASTISI_FRONTEND_DEVELOPER_GUIDE.md")
            return resp
        if download == "catalog":
            resp = JsonResponse(contract, json_dumps_params={"ensure_ascii": False, "indent": 2, "sort_keys": True})
            resp["Content-Disposition"] = content_disposition_header(True, "rastisi-authoring-capability-catalog.json")
            return resp
        if download == "example_zip":
            payload_bytes = authoring_contract.build_minimal_compatible_example_zip(lang=lang)
            resp = HttpResponse(payload_bytes, content_type="application/zip")
            resp["Content-Disposition"] = content_disposition_header(True, f"rastisi-compatible-example-{lang}.zip")
            return resp
        from .services import instruction_compiler
        return JsonResponse({
            "ok": True,
            "scope": scope,
            "standard_version": contract["standard_version"],
            "engine_compatibility_id": contract["engine_compatibility_id"],
            "contract_schema_version": instruction_compiler.CONTRACT_SCHEMA_VERSION,
            "registry_digest": authoring_contract.authoring_contract_digest(contract)[:16],
            "principal_pages": contract["page_architecture"]["principal_pages"],
            "standard_system_pages": contract["page_architecture"]["standard_system_pages"],
        })

    try:
        if len(request.body) > 256 * 1024:
            return JsonResponse({"error": "payload_too_large"}, status=400)
        payload = json.loads(request.body or b"{}")
        if not isinstance(payload, dict):
            return JsonResponse({"error": "invalid_payload"}, status=400)
        _assert_no_scope_tampering(payload, private=private)
        if "scope" in payload and payload.get("scope") not in (None, ""):
            raise CompositionError("scope", "scope_override_forbidden")
    except CompositionError as exc:
        return JsonResponse({"error": exc.code, "path": exc.path}, status=403)
    except (ValueError, TypeError):
        return JsonResponse({"error": "invalid_payload"}, status=400)

    from .services.instruction_compiler import STORE_LOCALE_DIRECTIONS

    language_defaulted = "instruction_language" not in payload and "lang" not in payload
    lang = payload.get("instruction_language", payload.get("lang", "fa"))
    for field, allowed, value in (
        ("instruction_language", ("fa", "en"), lang),
        ("store_locale", tuple(STORE_LOCALE_DIRECTIONS), payload.get("store_locale", "fa")),
        ("direction", ("rtl", "ltr", "", None), payload.get("direction")),
    ):
        if value not in allowed:
            return JsonResponse({"error": f"invalid_{field}", "path": field}, status=400)
    # Keep the legacy field spellings accepted and surface unrecognized fields.
    for old, current in (("business_desc", "business_description"), ("typography", "typography_preferences")):
        if old in payload:
            if current in payload and payload[current] != payload[old]:
                return JsonResponse({"error": "conflicting_instruction_field", "path": current}, status=400)
            payload[current] = payload.pop(old)
    text_fields = {
        "template_name", "industry", "style", "business_description", "target_audience",
        "store_identity", "visual_references", "header_requirements", "footer_requirements",
        "navigation_structure", "mobile_navigation", "homepage_sections", "product_card_requirements",
        "product_detail_requirements", "page_requirements", "category_brand_presentation",
        "promotional_banners", "data_binding_expectations", "color_preferences",
        "typography_preferences", "media_requirements", "responsive_requirements",
        "special_restrictions", "additional_instructions", "extra_requirements",
    }
    other_fields = {
        "lang", "instruction_language", "store_locale", "direction", "scope", "provider", "download",
        "pages", "palette", "custom_assets", "requested_elements", "requested_bindings",
        "product_slots_count", "expected_registry_digest", "expected_standard_version",
        "expected_contract_schema_version",
    }
    unknown = sorted(payload.keys() - text_fields - other_fields)
    if unknown:
        return JsonResponse({"error": "unknown_instruction_fields", "fields": unknown}, status=400)
    for field in sorted(text_fields.intersection(payload)):
        if not isinstance(payload[field], (str, type(None))):
            return JsonResponse({"error": "invalid_instruction_field", "path": field}, status=400)
    for field in ("requested_elements", "requested_bindings"):
        value = payload.get(field)
        if value is not None and not isinstance(value, (str, list)):
            return JsonResponse({"error": "invalid_instruction_field", "path": field}, status=400)
    elements = payload.get("requested_elements")
    if isinstance(elements, list) and any(not isinstance(item, str) or not item.strip() for item in elements):
        return JsonResponse({"error": "invalid_instruction_field", "path": "requested_elements"}, status=400)
    bindings = payload.get("requested_bindings")
    if isinstance(bindings, list) and any(not isinstance(item, (str, dict)) for item in bindings):
        return JsonResponse({"error": "invalid_instruction_field", "path": "requested_bindings"}, status=400)
    for field, item_type in (("palette", dict), ("custom_assets", list)):
        value = payload.get(field)
        if value is not None and not isinstance(value, item_type):
            return JsonResponse({"error": "invalid_instruction_field", "path": field}, status=400)
    custom_assets = payload.get("custom_assets") or []
    if any(
        not isinstance(asset, dict) or not isinstance(asset.get("relative_path"), str)
        or not asset["relative_path"].strip()
        for asset in custom_assets
    ):
        return JsonResponse({"error": "invalid_instruction_field", "path": "custom_assets"}, status=400)
    pages = payload.get("pages")
    if pages is not None and not (
        isinstance(pages, str)
        or isinstance(pages, list) and all(isinstance(page, str) and page.strip() for page in pages)
    ):
        return JsonResponse({"error": "invalid_pages", "path": "pages"}, status=400)
    provider = str(payload.get("provider") or "universal").strip().lower()
    if provider not in {"universal", "developer", "chatgpt", "gemini", "claude"}:
        provider = "universal"

    compiled = authoring_contract.compile_instruction_package(
        payload,
        scope=scope,
        instruction_language=lang,
        provider=provider,
        expected_registry_digest=payload.get("expected_registry_digest"),
        expected_standard_version=payload.get("expected_standard_version"),
        expected_contract_schema_version=payload.get("expected_contract_schema_version"),
    )
    instruction_text = compiled["instruction"]
    canonical_contract = compiled["contract"]
    review = compiled["review_summary"]
    if language_defaulted:
        review["defaults_applied"] = sorted([*review["defaults_applied"], "instruction_language"])
    download_json = request.GET.get("download") == "json" or payload.get("download") == "json"
    download_text = request.GET.get("download") == "1" or payload.get("download") is True
    if (download_json or download_text) and not compiled["validation"]["valid"]:
        return JsonResponse({"error": "contract_validation_failed", "validation": compiled["validation"]}, status=422)
    if download_json:
        resp = JsonResponse(canonical_contract, json_dumps_params={"ensure_ascii": False, "indent": 2, "sort_keys": True})
        resp["Content-Disposition"] = content_disposition_header(True, f"rastisi-canonical-contract-{lang}.json")
        return resp
    if download_text:
        resp = HttpResponse(instruction_text, content_type="text/markdown; charset=utf-8")
        resp["Content-Disposition"] = content_disposition_header(True, f"rastisi-template-instruction-{lang}.md")
        return resp
    return JsonResponse({
        "ok": True,
        "scope": scope,
        "standard_version": canonical_contract["standard_version"],
        "engine_compatibility_id": canonical_contract["engine_compatibility_id"],
        "contract_schema_version": canonical_contract["contract_schema_version"],
        "registry_digest": canonical_contract["registry_digest_short"],
        "contract_digest": canonical_contract["canonical_contract_digest_short"],
        "lang": lang,
        "instruction_language": lang,
        "store_locale": compiled["review_summary"]["store_locale"],
        "direction": compiled["review_summary"]["direction"],
        "provider": provider,
        "instruction": instruction_text,
        "instruction_fa": compiled["instruction_fa"],
        "instruction_en": compiled["instruction_en"],
        "validation": compiled["validation"],
        "review_summary": review,
        "canonical_contract": canonical_contract,
    })
