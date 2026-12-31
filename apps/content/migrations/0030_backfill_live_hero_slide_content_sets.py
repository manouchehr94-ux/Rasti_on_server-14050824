"""RS-HERO-002 — Conservative, idempotent, forward-only backfill of HeroSlideContentSet.

Forward Migration Contract:
- Published hero slides are the sole source of live content for published sections.
- Unpublished Draft hero slides that diverge from Published (including an intentional
  empty legacy draft when Published had slides) are NEVER auto-published; they are
  recorded in ``HeroSlideContentSet.legacy_draft_slides`` while original rows remain untouched.
- P06/P18: If a section's legacy slides are ALL inactive and the store has active store-wide
  defaults (``section IS NULL, content_set IS NULL, is_active=True``), the section fell
  back to store-wide defaults before migration; we preserve that exact effective output
  (``is_customized=False``) while still archiving any divergent draft.
- P08: Once a ``HeroSlideContentSet`` already exists for an identity (``created=False``),
  replaying this backfill NEVER resurrects intentionally deleted live slides.
- Historical ``ARCHIVED`` layout versions and their ``HeroSlide`` PKs are never modified.

Forward-Only Irreversibility Contract (Product Owner Approved):
- ``reverse_backfill_live_hero_content_sets`` unconditionally refuses execution with
  ``IrreversibleHeroMigrationError(IrreversibleError, RuntimeError)`` before any DB write.
- All lossy rollback overrides (including ``RASTISI_ALLOW_LOSSY_HERO_ROLLBACK``) are removed.
- Whole-plan preflight refusal before any ``pre_migrate`` signal, schema change, or
  recorder write (including ``migrate <app> zero`` and ``--fake``) is enforced at the
  supported project ``migrate`` command boundary (``apps/core/management/commands/migrate.py``).
"""

import hashlib
import json

from django.db import migrations, transaction
from django.db.migrations.exceptions import IrreversibleError


class IrreversibleHeroMigrationError(IrreversibleError, RuntimeError):
    """Unconditional fail-closed refusal for reversing content.0030."""



HERO_SECTION_KEYS = ("hero_banner", "image_slider")
HERO_LEGACY_DRAFT_RESOLVED_ACTION = "hero_legacy_draft_resolved"
HERO_CONTENT_SET_ROLLBACK_STATE_ACTION = "hero_content_set_rollback_state"
HERO_ORPHAN_ROLLBACK_AUDIT_ACTION = "hero_orphan_live_slides_rollback"

SLIDE_COPY_FIELDS = (
    "title",
    "subtitle",
    "button_label",
    "show_button",
    "is_active",
    "display_order",
    "destination_type",
    "destination_category_id",
    "destination_product_id",
    "destination_brand_id",
    "destination_collection_id",
    "destination_external_url",
    "open_in_new_tab",
    "desktop_asset_id",
    "mobile_asset_id",
)


def _db_alias(schema_editor) -> str:
    return schema_editor.connection.alias if schema_editor is not None else "default"


def _slide_signature(slide) -> dict:
    sig = {field: getattr(slide, field) for field in SLIDE_COPY_FIELDS}
    sig["desktop_image"] = slide.desktop_image.name if slide.desktop_image else ""
    sig["mobile_image"] = slide.mobile_image.name if slide.mobile_image else ""
    return sig


def _archive_fingerprint(archived: list) -> str:
    serialized = json.dumps(archived or [], sort_keys=True, ensure_ascii=True, default=str)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _is_archive_resolved(
    AuditLogEntry, db_alias: str, store_id, page_type, resource_key, stable_id, archived: list
) -> bool:
    if not archived:
        return False
    fp = _archive_fingerprint(archived)
    stable_str = str(stable_id)
    for entry in (
        AuditLogEntry.objects.using(db_alias)
        .filter(
            store_id=store_id,
            action_code=HERO_LEGACY_DRAFT_RESOLVED_ACTION,
            object_id=stable_str,
            result="success",
        )
        .only("metadata")
    ):
        meta = entry.metadata or {}
        if (
            meta.get("page_type") == page_type
            and meta.get("resource_key", "") == (resource_key or "")
            and meta.get("section_stable_id") == stable_str
            and meta.get("archive_fingerprint") == fp
        ):
            return True
    return False


def _has_any_resolved_archive_for_stable_id(
    AuditLogEntry, db_alias: str, store_id, page_type, resource_key, stable_id
) -> bool:
    stable_str = str(stable_id)
    for entry in (
        AuditLogEntry.objects.using(db_alias)
        .filter(
            store_id=store_id,
            action_code=HERO_LEGACY_DRAFT_RESOLVED_ACTION,
            object_id=stable_str,
            result="success",
        )
        .only("metadata")
    ):
        meta = entry.metadata or {}
        if (
            meta.get("page_type") == page_type
            and meta.get("resource_key", "") == (resource_key or "")
            and meta.get("section_stable_id") == stable_str
        ):
            return True
    return False


def _clone_slide_to_section(HeroSlide, db_alias: str, slide, store_id, section_id, display_order: int):
    kwargs = {field: getattr(slide, field) for field in SLIDE_COPY_FIELDS}
    kwargs["display_order"] = display_order
    kwargs["store_id"] = store_id
    kwargs["section_id"] = section_id
    kwargs["content_set_id"] = None
    if slide.desktop_image:
        kwargs["desktop_image"] = slide.desktop_image.name
    if slide.mobile_image:
        kwargs["mobile_image"] = slide.mobile_image.name
    return HeroSlide.objects.using(db_alias).create(**kwargs)


def _was_empty_customized_before_rollback(
    AuditLogEntry, db_alias: str, store_id, page_type, resource_key, stable_id
) -> bool:
    stable_str = str(stable_id)
    for entry in (
        AuditLogEntry.objects.using(db_alias)
        .filter(
            store_id=store_id,
            action_code=HERO_CONTENT_SET_ROLLBACK_STATE_ACTION,
            object_id=stable_str,
            result="success",
        )
        .order_by("-id")
        .only("metadata")
    ):
        meta = entry.metadata or {}
        if (
            meta.get("page_type") == page_type
            and meta.get("resource_key", "") == (resource_key or "")
            and meta.get("section_stable_id") == stable_str
        ):
            return bool(meta.get("empty_customized"))
    return False


def _copy_slide_to_content_set(HeroSlide, slide, store_id, content_set):
    kwargs = {
        "store_id": store_id,
        "section": None,
        "content_set": content_set,
    }
    for field in SLIDE_COPY_FIELDS:
        kwargs[field] = getattr(slide, field)
    if slide.desktop_image:
        kwargs["desktop_image"] = slide.desktop_image.name
    if slide.mobile_image:
        kwargs["mobile_image"] = slide.mobile_image.name
    return HeroSlide(**kwargs)


def backfill_live_hero_content_sets(apps, schema_editor):
    db_alias = _db_alias(schema_editor)
    StorefrontLayout = apps.get_model("storefront_builder", "StorefrontLayout")
    StorefrontSection = apps.get_model("storefront_builder", "StorefrontSection")
    HeroSlideContentSet = apps.get_model("storefront_builder", "HeroSlideContentSet")
    HeroSlide = apps.get_model("content", "HeroSlide")
    AuditLogEntry = apps.get_model("core", "AuditLogEntry")

    with transaction.atomic(using=db_alias):
        for layout in (
            StorefrontLayout.objects.using(db_alias)
            .select_related("published_version", "draft_version")
            .iterator()
        ):
            store_id = layout.store_id
            published_identities = set()
            has_active_store_defaults = (
                HeroSlide.objects.using(db_alias)
                .filter(
                    store_id=store_id,
                    section__isnull=True,
                    content_set__isnull=True,
                    is_active=True,
                )
                .exists()
            )

            # 1. Published sections first — authoritative live truth.
            if layout.published_version_id:
                pub_sections = list(
                    StorefrontSection.objects.using(db_alias)
                    .filter(
                        page__version_id=layout.published_version_id,
                        section_key__in=HERO_SECTION_KEYS,
                    )
                    .select_related("page")
                    .order_by("order", "id")
                )
                draft_sections_by_identity = {}
                if layout.draft_version_id:
                    for ds in (
                        StorefrontSection.objects.using(db_alias)
                        .filter(
                            page__version_id=layout.draft_version_id,
                            section_key__in=HERO_SECTION_KEYS,
                        )
                        .select_related("page")
                    ):
                        draft_sections_by_identity[
                            (ds.page.page_type, ds.page.resource_key, ds.stable_id)
                        ] = ds

                for pub_sec in pub_sections:
                    identity = (pub_sec.page.page_type, pub_sec.page.resource_key, pub_sec.stable_id)
                    published_identities.add(identity)

                    # P08: Idempotent replay — if a content set already exists for this identity,
                    # NEVER mutate it or resurrect intentionally deleted live slides.
                    if (
                        HeroSlideContentSet.objects.using(db_alias)
                        .filter(
                            store_id=store_id,
                            page_type=pub_sec.page.page_type,
                            resource_key=pub_sec.page.resource_key,
                            section_stable_id=pub_sec.stable_id,
                        )
                        .exists()
                    ):
                        continue

                    pub_slides = list(
                        HeroSlide.objects.using(db_alias)
                        .filter(
                            section_id=pub_sec.pk,
                            content_set__isnull=True,
                            store_id=store_id,
                        )
                        .order_by("display_order", "id")
                    )

                    draft_sec = draft_sections_by_identity.get(identity)
                    draft_slides = (
                        list(
                            HeroSlide.objects.using(db_alias)
                            .filter(
                                section_id=draft_sec.pk,
                                content_set__isnull=True,
                                store_id=store_id,
                            )
                            .order_by("display_order", "id")
                        )
                        if draft_sec is not None
                        else []
                    )

                    # P06 & P18: Before RS-HERO-002, a section whose legacy slides were ALL inactive
                    # fell back to active store-wide defaults. Preserve that exact effective output
                    # (is_customized=False, 0 live slides), AND if a divergent legacy draft exists
                    # (pending OR previously resolved), still create the canonical content set so
                    # draft isolation is preserved across publish/roundtrip (P18, P23, P27).
                    pub_has_active = any(s.is_active for s in pub_slides)
                    inactive_fallback = bool(pub_slides and not pub_has_active and has_active_store_defaults)
                    if inactive_fallback:
                        has_any_resolved = _has_any_resolved_archive_for_stable_id(
                            AuditLogEntry,
                            db_alias,
                            store_id,
                            pub_sec.page.page_type,
                            pub_sec.page.resource_key,
                            pub_sec.stable_id,
                        )
                        if draft_slides or has_any_resolved:
                            draft_sigs = [_slide_signature(s) for s in draft_slides]
                            resolved = (
                                _is_archive_resolved(
                                    AuditLogEntry,
                                    db_alias,
                                    store_id,
                                    pub_sec.page.page_type,
                                    pub_sec.page.resource_key,
                                    pub_sec.stable_id,
                                    draft_sigs,
                                )
                                if draft_slides
                                else True
                            )
                            HeroSlideContentSet.objects.using(db_alias).get_or_create(
                                store_id=store_id,
                                page_type=pub_sec.page.page_type,
                                resource_key=pub_sec.page.resource_key,
                                section_stable_id=pub_sec.stable_id,
                                defaults={
                                    "is_customized": False,
                                    "legacy_draft_slides": [] if resolved else draft_sigs,
                                },
                            )
                        continue

                    pub_sigs = [_slide_signature(s) for s in pub_slides]
                    draft_sigs = [_slide_signature(s) for s in draft_slides]
                    if draft_slides and draft_sigs != pub_sigs:
                        candidate_archive = draft_sigs
                    elif draft_sec is not None and pub_slides and not draft_slides:
                        candidate_archive = [{"_intentional_empty_draft": True}]
                    else:
                        candidate_archive = []

                    was_archive_resolved = False
                    if candidate_archive and _is_archive_resolved(
                        AuditLogEntry,
                        db_alias,
                        store_id,
                        pub_sec.page.page_type,
                        pub_sec.page.resource_key,
                        pub_sec.stable_id,
                        candidate_archive,
                    ):
                        was_archive_resolved = True
                        candidate_archive = []
                    elif not candidate_archive and _has_any_resolved_archive_for_stable_id(
                        AuditLogEntry,
                        db_alias,
                        store_id,
                        pub_sec.page.page_type,
                        pub_sec.page.resource_key,
                        pub_sec.stable_id,
                    ):
                        was_archive_resolved = True

                    # P29: Restore explicit empty-customized state persisted before safe rollback.
                    was_empty_customized = (
                        not pub_slides
                        and _was_empty_customized_before_rollback(
                            AuditLogEntry,
                            db_alias,
                            store_id,
                            pub_sec.page.page_type,
                            pub_sec.page.resource_key,
                            pub_sec.stable_id,
                        )
                    )

                    # P27 & P29: Matching a resolved-archive tombstone or an empty-customized
                    # rollback marker MUST NOT skip creating the canonical HeroSlideContentSet.
                    if (
                        not pub_slides
                        and not candidate_archive
                        and not was_archive_resolved
                        and not was_empty_customized
                    ):
                        # Uncustomized section (using store-wide defaults) — preserve legacy behavior.
                        continue

                    content_set, created = HeroSlideContentSet.objects.using(db_alias).get_or_create(
                        store_id=store_id,
                        page_type=pub_sec.page.page_type,
                        resource_key=pub_sec.page.resource_key,
                        section_stable_id=pub_sec.stable_id,
                        defaults={
                            "is_customized": bool(pub_slides) or was_empty_customized,
                            "legacy_draft_slides": candidate_archive,
                        },
                    )
                    if not created:
                        continue

                    if pub_slides:
                        HeroSlide.objects.using(db_alias).bulk_create([
                            _copy_slide_to_content_set(HeroSlide, s, store_id, content_set)
                            for s in pub_slides
                        ])

            # 2. Draft-only sections (not present in Published) — prepared content, still hidden from public.
            if layout.draft_version_id:
                draft_sections = list(
                    StorefrontSection.objects.using(db_alias)
                    .filter(
                        page__version_id=layout.draft_version_id,
                        section_key__in=HERO_SECTION_KEYS,
                    )
                    .select_related("page")
                    .order_by("order", "id")
                )
                for draft_sec in draft_sections:
                    identity = (draft_sec.page.page_type, draft_sec.page.resource_key, draft_sec.stable_id)
                    if identity in published_identities:
                        continue
                    if (
                        HeroSlideContentSet.objects.using(db_alias)
                        .filter(
                            store_id=store_id,
                            page_type=draft_sec.page.page_type,
                            resource_key=draft_sec.page.resource_key,
                            section_stable_id=draft_sec.stable_id,
                        )
                        .exists()
                    ):
                        continue
                    draft_slides = list(
                        HeroSlide.objects.using(db_alias)
                        .filter(
                            section_id=draft_sec.pk,
                            content_set__isnull=True,
                            store_id=store_id,
                        )
                        .order_by("display_order", "id")
                    )
                    was_empty_customized = (
                        not draft_slides
                        and _was_empty_customized_before_rollback(
                            AuditLogEntry,
                            db_alias,
                            store_id,
                            draft_sec.page.page_type,
                            draft_sec.page.resource_key,
                            draft_sec.stable_id,
                        )
                    )
                    if not draft_slides and not was_empty_customized:
                        continue
                    if draft_slides and not any(s.is_active for s in draft_slides) and has_active_store_defaults:
                        continue
                    content_set, created = HeroSlideContentSet.objects.using(db_alias).get_or_create(
                        store_id=store_id,
                        page_type=draft_sec.page.page_type,
                        resource_key=draft_sec.page.resource_key,
                        section_stable_id=draft_sec.stable_id,
                        defaults={"is_customized": True},
                    )
                    if not created:
                        continue
                    if draft_slides:
                        HeroSlide.objects.using(db_alias).bulk_create([
                            _copy_slide_to_content_set(HeroSlide, s, store_id, content_set)
                            for s in draft_slides
                        ])


def reverse_backfill_live_hero_content_sets(apps, schema_editor):
    """Unconditional fail-closed refusal (Product Owner approved Round 7 forward-only contract).

    Schema 0028 + pre-RS-HERO-002 application code cannot faithfully represent independent
    live hero slide content sets, pending legacy draft archive dispositions (P35), explicit
    empty suppression (P13/P22/P29/P31), removed/archived section isolation (P28/P32/P34),
    discarded draft promotion (P33), or legacy file-only clone semantics (P36) across an
    old-code operating interval.

    All reverse migration paths (including RASTISI_ALLOW_LOSSY_HERO_ROLLBACK) are
    unconditionally refused before any database write. Use forward-repair for post-release
    incidents or controlled offline recovery from a verified pre-migration snapshot into an
    isolated destination per OPERATIONAL_RECOVERY_RUNBOOK_R7.md.
    """
    raise IrreversibleHeroMigrationError(
        "Irreversible migration: content.0030_backfill_live_hero_slide_content_sets is "
        "strictly forward-only under the approved RS-HERO-001/002 recovery contract. "
        "Reverse execution of content.0030 is unconditionally refused (including when "
        "RASTISI_ALLOW_LOSSY_HERO_ROLLBACK is set); whole-plan preflight refusal across "
        "supported migrate commands is enforced by apps/core/management/commands/migrate.py. "
        "For pre-traffic failures, remain under the verified writer fence and recover from a "
        "verified pre-migration snapshot into an isolated destination; for post-traffic "
        "incidents, apply a forward repair."
    )


class Migration(migrations.Migration):

    dependencies = [
        ("content", "0029_live_hero_slide_content_set"),
        ("core", "0008_auditlogentry"),
        ("storefront_builder", "0031_live_hero_slide_content_set"),
    ]

    operations = [
        migrations.RunPython(
            backfill_live_hero_content_sets,
            reverse_backfill_live_hero_content_sets,
        ),
    ]
