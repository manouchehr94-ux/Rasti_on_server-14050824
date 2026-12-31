"""RS-HERO-002 — Canonical Live Hero Slide Content Service.

Single source of truth for reading, managing, adopting, and duplicating live
HeroSlide content decoupled from versioned StorefrontLayoutVersion lifecycles.

Architectural contract:
- Design Studio owns layout, structure, appearance, and slider settings (versioned).
- Live Hero Content owns slide items (images, text, CTA, destination, order, active)
  keyed by ``(store, page_type, resource_key, section_stable_id)``.
- Every live ``HeroSlide`` belongs to a ``HeroSlideContentSet`` (``content_set`` FK,
  ``section=None``), so ``discard_draft()``, ``publish()``, and ``restore_version()``
  never CASCADE-delete live hero slides.
- Store-wide legacy defaults are strictly ``section__isnull=True, content_set__isnull=True``.
- Lock order always acquires ``layout_service._lock_layout(store)`` BEFORE locking
  ``HeroSlideContentSet`` via ``select_for_update()``.
"""

from __future__ import annotations

import hashlib
import json

from django.db import transaction
from django.db.models import Max
from django.http import Http404

from apps.content.models import HeroSlide, MediaAsset

from ..models import HeroSlideContentSet, StorefrontLayout, StorefrontLayoutVersion, StorefrontSection
from ..section_media_contract import ASSET_FK_FIELDS, PLACEMENT_CONTENT_FIELDS

HERO_SLIDE_SECTION_KEYS = frozenset({"hero_banner", "image_slider"})
HERO_LEGACY_DRAFT_RESOLVED_ACTION = "hero_legacy_draft_resolved"


def archive_payload_fingerprint(archived: list) -> str:
    """Deterministic SHA-256 fingerprint of an archived legacy_draft_slides payload."""
    serialized = json.dumps(archived or [], sort_keys=True, ensure_ascii=True, default=str)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def is_intentional_empty_archive(archived: list) -> bool:
    return bool(archived) and all(
        isinstance(item, dict) and item.get("_intentional_empty_draft") is True
        for item in archived
    )


def _record_legacy_draft_resolution(
    store, section: StorefrontSection, archived: list, resolution: str, *, actor=None
) -> None:
    """Persist an immutable store-scoped decision tombstone in AuditLogEntry (core.0008).

    Survives schema rollback to content.0028 / storefront_builder.0030 and forward
    re-apply so discarded or recovered legacy draft snapshots are never resurrected (P24).
    """
    from apps.core.models import AuditLogEntry

    fp = archive_payload_fingerprint(archived)
    page = section.page
    AuditLogEntry.objects.create(
        store=store,
        actor=actor if (actor is not None and getattr(actor, "is_authenticated", False)) else None,
        action_code=HERO_LEGACY_DRAFT_RESOLVED_ACTION,
        object_type="HeroSlideContentSet",
        object_id=str(section.stable_id),
        object_label=f"{page.page_type}:{page.resource_key}:{section.stable_id}",
        metadata={
            "page_type": page.page_type,
            "resource_key": page.resource_key,
            "section_stable_id": str(section.stable_id),
            "resolution": resolution,
            "archive_fingerprint": fp,
        },
        result=AuditLogEntry.ResultStatus.SUCCESS,
    )

_DESTINATION_AND_ASSET_SELECT_RELATED = (
    "destination_category",
    "destination_product",
    "destination_brand",
    "destination_collection",
    "desktop_asset",
    "mobile_asset",
)


def section_identity(section: StorefrontSection) -> tuple[int, str, str, object]:
    """Return canonical logical identity ``(store_id, page_type, resource_key, stable_id)``."""
    page = section.page
    store_id = page.version.layout.store_id
    return (store_id, page.page_type, page.resource_key, section.stable_id)


def is_section_published(section: StorefrontSection) -> bool:
    """True iff this logical hero section exists in the store's current Published version."""
    if section is None or section.pk is None:
        return False
    layout = section.page.version.layout
    if not layout.published_version_id:
        return False
    if section.page.version_id == layout.published_version_id:
        return True
    return StorefrontSection.objects.filter(
        page__version_id=layout.published_version_id,
        page__page_type=section.page.page_type,
        page__resource_key=section.page.resource_key,
        stable_id=section.stable_id,
        section_key__in=HERO_SLIDE_SECTION_KEYS,
    ).exists()


def resolve_hero_media_section(store, pk: int) -> StorefrontSection:
    """Resolve a hero slider section for live media CRUD without relaxing
    ``views._get_scoped_section``.

    1. Prefer the section in the store's current DRAFT version (normal path).
    2. If ``pk`` belonged to a section that was just published (stale tab after
       Publish), resolve cleanly to the current Published version's section (or
       its matching Draft counterpart if a new Draft exists).
    3. Fail closed (Http404) for Archived sections, deleted sections, non-hero
       sections, or sections belonging to any other store.
    """
    qs = StorefrontSection.objects.select_related("page__version__layout")
    draft_section = qs.filter(
        pk=pk,
        page__version__layout__store=store,
        page__version__status=StorefrontLayoutVersion.Status.DRAFT,
    ).first()
    if draft_section is not None:
        return draft_section

    pub_section = qs.filter(
        pk=pk,
        page__version__layout__store=store,
        page__version__status=StorefrontLayoutVersion.Status.PUBLISHED,
        section_key__in=HERO_SLIDE_SECTION_KEYS,
    ).first()
    if pub_section is not None:
        layout = pub_section.page.version.layout
        if layout.draft_version_id:
            matching_draft = qs.filter(
                page__version_id=layout.draft_version_id,
                page__page_type=pub_section.page.page_type,
                page__resource_key=pub_section.page.resource_key,
                stable_id=pub_section.stable_id,
                section_key__in=HERO_SLIDE_SECTION_KEYS,
            ).first()
            if matching_draft is not None:
                return matching_draft
        return pub_section

    raise Http404


def revalidate_section_under_lock(store, section: StorefrontSection) -> StorefrontSection:
    """Re-verify inside an atomic locked transaction that ``section`` still belongs
    to ``store``'s active Draft or Published version (guards against concurrent
    delete/publish/template-switch)."""
    live = resolve_hero_media_section(store, section.pk)
    if live.section_key not in HERO_SLIDE_SECTION_KEYS:
        raise Http404
    return live


def get_content_set(store, section: StorefrontSection) -> HeroSlideContentSet | None:
    """Read-only lookup of the canonical ``HeroSlideContentSet`` for ``section``."""
    if section is None or section.pk is None or getattr(section, "page_id", None) is None:
        return None
    page = section.page
    return HeroSlideContentSet.objects.filter(
        store=store,
        page_type=page.page_type,
        resource_key=page.resource_key,
        section_stable_id=section.stable_id,
    ).first()


def _copy_legacy_slides_to_content_set(store, source_slides, content_set: HeroSlideContentSet) -> dict[int, int]:
    """Copy legacy section-scoped HeroSlides into ``content_set`` without mutating historical rows.

    Returns ``{old_legacy_pk: new_live_pk}`` so canonical write views can remap an initial
    edit/delete/toggle/move/reorder request seamlessly under the layout lock (P19).
    """
    pk_map: dict[int, int] = {}
    for row in source_slides:
        kwargs = {
            "store_id": store.pk,
            "section": None,
            "content_set": content_set,
        }
        for field in PLACEMENT_CONTENT_FIELDS["hero_slides"]:
            kwargs[field] = getattr(row, field)
        for asset_field in ASSET_FK_FIELDS["hero_slides"]:
            kwargs[asset_field] = getattr(row, asset_field)
        if row.desktop_image:
            kwargs["desktop_image"] = row.desktop_image.name
        if row.mobile_image:
            kwargs["mobile_image"] = row.mobile_image.name
        clone = HeroSlide.objects.create(**kwargs)
        pk_map[row.pk] = clone.pk
    return pk_map


def _published_counterpart(store, section: StorefrontSection) -> StorefrontSection | None:
    layout = StorefrontLayout.objects.filter(store=store).first()
    if not layout or not layout.published_version_id:
        return None
    if section.page.version_id == layout.published_version_id:
        return section
    return StorefrontSection.objects.filter(
        page__version_id=layout.published_version_id,
        page__page_type=section.page.page_type,
        page__resource_key=section.page.resource_key,
        stable_id=section.stable_id,
        section_key__in=HERO_SLIDE_SECTION_KEYS,
    ).first()


def get_or_create_content_set_locked(
    store, section: StorefrontSection, *, return_pk_map: bool = False
):
    """Acquire or create the canonical ``HeroSlideContentSet`` under the layout lock.

    MUST be called inside ``transaction.atomic()`` after ``layout_service._lock_layout(store)``.

    Invariants (P01/P02/P09/P19):
    - Once a ``HeroSlideContentSet`` already exists (``created=False``), NEVER adopt
      or merge legacy ``section=`` rows.
    - When creating a brand-new content set (``created=True``):
      * If a Published counterpart exists (``pub_match is not None``), COPY its legacy
        rows into ``content_set`` so historical ``section=`` rows remain untouched (P19),
        returning ``pk_map`` when ``return_pk_map=True`` for canonical remapping.
      * If draft-only (``pub_match is None``), adopt ``section``'s draft-only legacy rows
        in-place (no published historical row exists; PKs stay stable).
    """
    page = section.page
    content_set, created = HeroSlideContentSet.objects.select_for_update().get_or_create(
        store=store,
        page_type=page.page_type,
        resource_key=page.resource_key,
        section_stable_id=section.stable_id,
        defaults={"is_customized": True},
    )
    pk_map: dict[int, int] = {}
    if created and not HeroSlide.objects.filter(content_set=content_set).exists():
        pub_match = _published_counterpart(store, section)
        if pub_match is not None:
            legacy_rows = list(
                HeroSlide.objects.filter(
                    store=store,
                    section=pub_match,
                    content_set__isnull=True,
                ).order_by("display_order", "id")
            )
            if legacy_rows:
                pk_map = _copy_legacy_slides_to_content_set(store, legacy_rows, content_set)
        else:
            HeroSlide.objects.filter(
                store=store,
                section=section,
                content_set__isnull=True,
            ).update(content_set=content_set, section=None)
    if not content_set.is_customized:
        content_set.is_customized = True
        content_set.save(update_fields=["is_customized", "updated_at"])
    if return_pk_map:
        return content_set, pk_map
    return content_set


def promote_legacy_hero_sections_on_publish(store, published_version) -> None:
    """Ensure any published hero section with legacy ``section=`` slides gets a live content set.

    Copies legacy rows into ``HeroSlideContentSet`` while leaving the published historical
    ``section=`` rows completely untouched (P19). Called under ``_lock_layout(store)``.
    """
    hero_sections = list(
        StorefrontSection.objects.filter(
            page__version=published_version,
            section_key__in=HERO_SLIDE_SECTION_KEYS,
        ).select_related("page").order_by("order", "id")
    )
    for sec in hero_sections:
        if get_content_set(store, sec) is not None:
            continue
        legacy_rows = list(
            HeroSlide.objects.filter(
                store=store,
                section=sec,
                content_set__isnull=True,
            ).order_by("display_order", "id")
        )
        if not legacy_rows:
            continue
        content_set, created = HeroSlideContentSet.objects.select_for_update().get_or_create(
            store=store,
            page_type=sec.page.page_type,
            resource_key=sec.page.resource_key,
            section_stable_id=sec.stable_id,
            defaults={"is_customized": True},
        )
        if created and not HeroSlide.objects.filter(content_set=content_set).exists():
            _copy_legacy_slides_to_content_set(store, legacy_rows, content_set)


def store_default_hero_slides(store):
    """Canonical query for store-wide legacy default HeroSlides (neither section-scoped nor live-set-scoped)."""
    return (
        HeroSlide.objects.filter(
            store=store,
            section__isnull=True,
            content_set__isnull=True,
            is_active=True,
        )
        .select_related(*_DESTINATION_AND_ASSET_SELECT_RELATED)
        .order_by("display_order", "id")
    )


def resolve_live_hero_slides(store, section: StorefrontSection, *, include_inactive: bool = False):
    """Canonical slide queryset for public rendering, Draft preview, and snapshot preview.

    Resolution precedence:
    1. Unsaved candidate preview (``section.pk is None``) -> store-wide defaults.
    2. Archived historical snapshot -> own historical ``section=section`` rows if any.
    3. Live ``HeroSlideContentSet`` keyed by ``(store, page_type, resource_key, stable_id)``:
       - When ``is_customized=True``: strictly returns this set's slides (even if empty —
         explicit empty state, never resurrecting store-wide defaults).
    4. Backward compatibility: own legacy ``section=section, content_set__isnull=True`` rows.
    5. Store-wide defaults (when ``not include_inactive``).
    """
    if section is None or section.pk is None:
        return HeroSlide.objects.none() if include_inactive else store_default_hero_slides(store)

    version_status = getattr(getattr(getattr(section, "page", None), "version", None), "status", None)
    if version_status == StorefrontLayoutVersion.Status.ARCHIVED:
        archived_qs = HeroSlide.objects.filter(
            store=store, section=section, content_set__isnull=True,
        )
        if not include_inactive:
            archived_qs = archived_qs.filter(is_active=True)
        if archived_qs.exists():
            return archived_qs.select_related(*_DESTINATION_AND_ASSET_SELECT_RELATED).order_by("display_order", "id")
        # Historical/archived previews must NOT fall through to live content unintentionally.
        return HeroSlide.objects.none() if include_inactive else store_default_hero_slides(store)

    content_set = get_content_set(store, section)
    if content_set is not None:
        live_qs = HeroSlide.objects.filter(store=store, content_set=content_set)
        if not include_inactive:
            live_qs = live_qs.filter(is_active=True)
        live_qs = live_qs.select_related(*_DESTINATION_AND_ASSET_SELECT_RELATED).order_by("display_order", "id")
        if content_set.is_customized or live_qs.exists():
            return live_qs
        # P23: Once a canonical HeroSlideContentSet exists in inherited state (is_customized=False,
        # 0 live slides), NEVER fall through to stale raw section= rows (such as a discarded draft).
        return HeroSlide.objects.none() if include_inactive else store_default_hero_slides(store)

    # Backward compatibility for legacy/direct ORM HeroSlide(section=section) rows
    own_legacy = HeroSlide.objects.filter(store=store, section=section, content_set__isnull=True)
    if not include_inactive:
        own_legacy = own_legacy.filter(is_active=True)
    if own_legacy.exists():
        return own_legacy.select_related(*_DESTINATION_AND_ASSET_SELECT_RELATED).order_by("display_order", "id")

    if version_status == StorefrontLayoutVersion.Status.DRAFT:
        pub_match = _published_counterpart(store, section)
        if pub_match is not None and pub_match.pk != section.pk:
            pub_legacy = HeroSlide.objects.filter(store=store, section=pub_match, content_set__isnull=True)
            if not include_inactive:
                pub_legacy = pub_legacy.filter(is_active=True)
            if pub_legacy.exists():
                return pub_legacy.select_related(*_DESTINATION_AND_ASSET_SELECT_RELATED).order_by("display_order", "id")

    if include_inactive:
        return HeroSlide.objects.none()
    return store_default_hero_slides(store)


def list_managed_hero_slides(store, section: StorefrontSection):
    """Canonical list of ALL live slides (active + inactive) shown in the media manager and R4 Inspector.

    Never mixes divergent legacy ``section=`` draft rows once a ``HeroSlideContentSet`` exists (P11).
    """
    if section is None or section.pk is None:
        return HeroSlide.objects.none()
    content_set = get_content_set(store, section)
    if content_set is not None:
        return (
            HeroSlide.objects.filter(store=store, content_set=content_set)
            .select_related(*_DESTINATION_AND_ASSET_SELECT_RELATED)
            .order_by("display_order", "id")
        )
    # Before a live content set exists, prefer Published counterpart over divergent Draft rows.
    pub_match = _published_counterpart(store, section)
    source = pub_match if pub_match is not None else section
    legacy = HeroSlide.objects.filter(store=store, section=source, content_set__isnull=True)
    if legacy.exists():
        return legacy.select_related(*_DESTINATION_AND_ASSET_SELECT_RELATED).order_by("display_order", "id")
    return HeroSlide.objects.none()


def discard_legacy_draft_slides(store, section: StorefrontSection, *, actor=None) -> bool:
    """Explicitly discard archived divergent legacy draft slides recorded during migration.

    Under locks, verifies an existing content set with a non-empty archive before writing
    and records a persistent AuditLogEntry tombstone (P21, P24).
    """
    from . import layout_service

    with transaction.atomic():
        layout_service._lock_layout(store)
        live_section = revalidate_section_under_lock(store, section)
        page = live_section.page
        content_set = (
            HeroSlideContentSet.objects.select_for_update()
            .filter(
                store=store,
                page_type=page.page_type,
                resource_key=page.resource_key,
                section_stable_id=live_section.stable_id,
            )
            .first()
        )
        if content_set is None or not content_set.legacy_draft_slides:
            return False
        archived = list(content_set.legacy_draft_slides)
        content_set.legacy_draft_slides = []
        content_set.save(update_fields=["legacy_draft_slides", "updated_at"])
        _record_legacy_draft_resolution(store, live_section, archived, "discard", actor=actor)
        return True


def _is_intentional_empty_archive(archived: list) -> bool:
    return is_intentional_empty_archive(archived)


def recover_legacy_draft_slides(
    store,
    section: StorefrontSection,
    *,
    replace_existing: bool = False,
    actor=None,
    return_acted: bool = False,
):
    """Explicitly recover archived divergent legacy draft slides into the live content set (P17, P21, P24).

    - Under locks, checks existence and a non-empty archive BEFORE adopting or customizing
      anything. When no content set or no pending archive exists, returns without creating
      rows, flipping flags, or altering storefront fallback (P21).
    - Never constructs a blank HeroSlide from the ``_intentional_empty_draft`` sentinel.
      If the archive represents an intentional empty draft:
      * ``replace_existing=True`` clears live slides and marks the set customized-empty.
      * ``replace_existing=False`` clears the archive notice without creating blank rows
        or altering ``is_customized``.
    - Validates destination FK & MediaAsset store ownership and ``full_clean()`` on every
      recovered slide inside ``transaction.atomic()``; on validation failure the transaction
      rolls back and ``legacy_draft_slides`` stays preserved.
    - Records a persistent AuditLogEntry tombstone on completion so reverse+reapply never
      resurrects already-recovered snapshots (P24).
    """
    from apps.catalog.models import Brand, Category, MerchantCollection, Product
    from apps.content.models import MediaAsset
    from . import layout_service

    fk_models = {
        "destination_brand_id": Brand,
        "destination_category_id": Category,
        "destination_collection_id": MerchantCollection,
        "destination_product_id": Product,
    }
    resolution_label = "recover_replace" if replace_existing else "recover_append"

    with transaction.atomic():
        layout_service._lock_layout(store)
        live_section = revalidate_section_under_lock(store, section)
        page = live_section.page
        content_set = (
            HeroSlideContentSet.objects.select_for_update()
            .filter(
                store=store,
                page_type=page.page_type,
                resource_key=page.resource_key,
                section_stable_id=live_section.stable_id,
            )
            .first()
        )
        if content_set is None or not content_set.legacy_draft_slides:
            return (False, 0) if return_acted else 0

        archived = list(content_set.legacy_draft_slides)

        if is_intentional_empty_archive(archived):
            update_fields = ["legacy_draft_slides", "updated_at"]
            if replace_existing:
                HeroSlide.objects.filter(store=store, content_set=content_set).delete()
                if not content_set.is_customized:
                    content_set.is_customized = True
                    update_fields.append("is_customized")
            content_set.legacy_draft_slides = []
            content_set.save(update_fields=update_fields)
            _record_legacy_draft_resolution(store, live_section, archived, resolution_label, actor=actor)
            return (True, 0) if return_acted else 0

        real_snaps = [
            s for s in archived
            if isinstance(s, dict) and not s.get("_intentional_empty_draft")
        ]
        if not real_snaps:
            content_set.legacy_draft_slides = []
            content_set.save(update_fields=["legacy_draft_slides", "updated_at"])
            _record_legacy_draft_resolution(store, live_section, archived, resolution_label, actor=actor)
            return (True, 0) if return_acted else 0

        if replace_existing:
            HeroSlide.objects.filter(store=store, content_set=content_set).delete()
            base = 0
        else:
            last = HeroSlide.objects.filter(content_set=content_set).aggregate(m=Max("display_order"))["m"]
            base = 0 if last is None else last + 1

        created_count = 0
        for idx, snap in enumerate(real_snaps):
            kwargs = {
                "store_id": store.pk,
                "section": None,
                "content_set": content_set,
                "display_order": base + idx,
            }
            for field in PLACEMENT_CONTENT_FIELDS["hero_slides"]:
                if field in snap and field != "display_order":
                    kwargs[field] = snap[field]
            # Validate tenant-scoped destination FKs still exist in this store.
            for fk_field, fk_model in fk_models.items():
                fk_val = kwargs.get(fk_field)
                if fk_val is not None:
                    if not fk_model.objects.filter(pk=fk_val, store=store).exists():
                        kwargs[fk_field] = None
                        kwargs["destination_type"] = "none"
            # Validate MediaAsset FKs still exist in this store.
            for asset_field in ("desktop_asset_id", "mobile_asset_id"):
                asset_id = snap.get(asset_field)
                if asset_id and MediaAsset.objects.filter(pk=asset_id, store=store).exists():
                    kwargs[asset_field] = asset_id
            if snap.get("desktop_image"):
                kwargs["desktop_image"] = snap["desktop_image"]
            if snap.get("mobile_image"):
                kwargs["mobile_image"] = snap["mobile_image"]

            slide = HeroSlide(**kwargs)
            slide.full_clean()
            slide.save()
            created_count += 1

        content_set.is_customized = True
        content_set.legacy_draft_slides = []
        content_set.save(update_fields=["is_customized", "legacy_draft_slides", "updated_at"])
        _record_legacy_draft_resolution(store, live_section, archived, resolution_label, actor=actor)
        return (True, created_count) if return_acted else created_count


def section_has_live_hero_content(section: StorefrontSection) -> bool:
    """True if this hero section has a customized live content set or legacy slides."""
    if section is None or section.pk is None or section.section_key not in HERO_SLIDE_SECTION_KEYS:
        return False
    store = section.page.version.layout.store
    content_set = get_content_set(store, section)
    if content_set is not None:
        return bool(content_set.is_customized or HeroSlide.objects.filter(content_set=content_set).exists())
    return HeroSlide.objects.filter(store=store, section=section, content_set__isnull=True).exists()


def clone_live_hero_content_for_duplicate(
    source_section: StorefrontSection, target_section: StorefrontSection,
) -> HeroSlideContentSet | None:
    """Clone live hero slides into an independent ``HeroSlideContentSet`` for a
    duplicated section (new ``stable_id``). Editing the duplicate never mutates
    the original slider's content set."""
    if source_section.section_key not in HERO_SLIDE_SECTION_KEYS:
        return None
    store = source_section.page.version.layout.store
    source_set = get_content_set(store, source_section)
    if source_set is not None:
        source_slides = list(
            HeroSlide.objects.filter(store=store, content_set=source_set).order_by("display_order", "id")
        )
        is_customized = source_set.is_customized
    else:
        source_slides = list(
            HeroSlide.objects.filter(store=store, section=source_section, content_set__isnull=True).order_by("display_order", "id")
        )
        is_customized = bool(source_slides)

    if not is_customized and not source_slides:
        return None

    target_set, _ = HeroSlideContentSet.objects.get_or_create(
        store=store,
        page_type=target_section.page.page_type,
        resource_key=target_section.page.resource_key,
        section_stable_id=target_section.stable_id,
        defaults={"is_customized": is_customized},
    )
    if source_slides and not HeroSlide.objects.filter(content_set=target_set).exists():
        _copy_legacy_slides_to_content_set(store, source_slides, target_set)
    return target_set


def adopt_store_defaults_to_live_hero(store, section: StorefrontSection, *, asset_fields: dict):
    """Copy active store-wide default HeroSlides into the section's live content set."""
    from . import layout_service
    from .media_defaults_service import AdoptResult

    with transaction.atomic():
        layout_service._lock_layout(store)
        live_section = revalidate_section_under_lock(store, section)
        existing_set = get_content_set(store, live_section)
        if existing_set is not None and (
            existing_set.is_customized or HeroSlide.objects.filter(content_set=existing_set, is_active=True).exists()
        ):
            return AdoptResult()

        defaults = list(store_default_hero_slides(store))
        if not defaults:
            return AdoptResult()

        content_set = get_or_create_content_set_locked(store, live_section)
        if HeroSlide.objects.filter(content_set=content_set, is_active=True).exists():
            return AdoptResult()

        last = HeroSlide.objects.filter(content_set=content_set).aggregate(m=Max("display_order"))["m"]
        base = 0 if last is None else last + 1

        clones, skipped = [], 0
        for index, row in enumerate(defaults):
            kwargs = {
                "store_id": store.pk,
                "section": None,
                "content_set": content_set,
            }
            for name in PLACEMENT_CONTENT_FIELDS["hero_slides"]:
                kwargs[name] = getattr(row, name)
            kwargs["display_order"] = base + index
            kwargs["is_active"] = True

            has_media = False
            for file_field, asset_field in asset_fields.items():
                asset_id = getattr(row, f"{asset_field}_id", None)
                if not asset_id:
                    stored = getattr(row, file_field)
                    if stored:
                        asset_id = MediaAsset.objects.create(store_id=store.pk, image=stored.name).pk
                if asset_id:
                    kwargs[f"{asset_field}_id"] = asset_id
                    has_media = True
            if not has_media:
                skipped += 1
                continue
            clones.append(HeroSlide(**kwargs))

        if clones:
            HeroSlide.objects.bulk_create(clones)
        return AdoptResult(created=len(clones), skipped=skipped)
