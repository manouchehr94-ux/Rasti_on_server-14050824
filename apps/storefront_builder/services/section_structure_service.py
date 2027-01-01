"""R4 Task 8 — semantic Section structure mutations: add/remove/duplicate/move.

A server-side domain adapter, NOT an HTTP/R4 module: no request object, no
messages framework, no user-facing HTML. ``r4_mutation_service`` is the only
caller — it converts ``SectionStructureError.code`` into the stable
``R4MutationError`` codes the mutation boundary already returns.

Phase 4 (Task 3B) generalized every function here from Home-only to all six
``StorefrontPage.PageType`` values — ``add_section`` takes an explicit,
caller-validated ``page_type``; ``remove_section``/``duplicate_section``/
``move_section`` infer their page from the resolved ``section_id`` itself
(a section already uniquely belongs to exactly one page on exactly one
Draft, so no separate page_type input is needed or asked for — the same
principle the legacy editor's per-section views already use). None of these
ever call ``container_service.rebuild_page_from_legacy_rows``, which would
destroy empty Cells, multi-block Cells, and merchant-chosen layouts (see the
architecture ruling in the Task 8 plan) — that invariant is unchanged by the
page-type generalization.
"""

from __future__ import annotations

import copy

from django.db.models import F

from .. import section_registry
from ..models import StorefrontCell, StorefrontContainer, StorefrontPage, StorefrontSection
from . import container_service, layout_service, row_service


class SectionStructureError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _scoped_section(draft, section_id) -> StorefrontSection:
    """The one strict scoping rule every mutation must use: a crafted
    ``section_id`` belonging to another Store, another page, or a
    non-active-Draft version is indistinguishable from "does not exist".

    Phase 4 (Task 3B): scoped by ``page__version=draft`` only — not by a
    specific ``page_type`` — because the section_id itself already uniquely
    identifies exactly one page on this exact Draft; requiring a second,
    redundant page_type match here would just be a copy of that same fact,
    never a real additional safety boundary."""
    try:
        return StorefrontSection.objects.select_for_update().get(
            pk=section_id,
            page__version=draft,
        )
    except StorefrontSection.DoesNotExist:
        raise SectionStructureError("section_not_found") from None


def find_placement_cell(section: StorefrontSection):
    """Same-Cell resolution the rest of the codebase already uses: prefer
    the new multi-block FK, fall back to the legacy single-block OneToOne
    reverse pointer. Public (R4 Task 8, Batch 2) — ``views.py``'s legacy
    ``storefront_section_remove``/``storefront_section_move`` reuse this
    SAME resolution to check container-level locks, matching what this
    module's own ``remove_section``/``duplicate_section``/``move_section``
    already enforce, rather than re-deriving cell placement a second way."""
    cell = section.cell
    if cell is None:
        cell = StorefrontCell.objects.filter(section=section).select_related("container").first()
    return cell


def _get_definition(section_key: str):
    try:
        return section_registry.get_definition(section_key)
    except section_registry.UnknownSectionTypeError:
        return None


def _next_page_order(page) -> int:
    """The page-level ``order`` field has no database uniqueness constraint
    on (page, order), yet it remains an active legacy/row-layout
    compatibility contract — a newly-created logical Section must never
    collide with a surviving one's order. ``len(sections)`` is unsafe once
    orders are sparse (e.g. after a prior remove left a gap); the only safe
    value is one past the current maximum. Sparse orders themselves are
    fine and never renumbered here — Container/Cell visual positioning
    stays authoritative regardless of this field's exact values."""
    last = page.sections.order_by("-order", "-id").only("order").first()
    return (last.order + 1) if last is not None else 0


def add_section(*, draft, section_key: str, page_type: str, resource_key: str = "") -> StorefrontSection:
    if not isinstance(section_key, str) or not section_key:
        raise SectionStructureError("invalid_section_key")
    if page_type not in StorefrontPage.PageType.values:
        raise SectionStructureError("invalid_page_type")

    definition = _get_definition(section_key)
    if definition is None:
        raise SectionStructureError("invalid_section_key")

    page = draft.pages.filter(page_type=page_type, resource_key=resource_key).first()
    if page is None:
        raise SectionStructureError("invalid_composition_target")
    if not section_registry.is_section_allowed_on_page(section_key, page.page_type):
        raise SectionStructureError("section_not_allowed_on_page")
    if definition.hidden_from_library:
        raise SectionStructureError("section_hidden_from_library")

    if definition.max_instances is not None:
        existing_count = page.sections.filter(section_key=section_key).count()
        if existing_count >= definition.max_instances:
            raise SectionStructureError("max_instances_exceeded")

    container_service.ensure_page_containers(page)

    new_section = StorefrontSection.objects.create(
        page=page, section_key=section_key, order=_next_page_order(page),
        settings=definition.default_settings(),
    )
    container = container_service.create_empty_container(page, "single")
    cell = container.cells.order_by("order", "id").first()
    container_service.place_section(cell, new_section)
    return new_section


#: V5-LAYOUT-ATOMIC — bounds of one ``add_container`` request (a layout has at most ``container_service.MAX_CELLS`` cells).
MAX_BLOCKS_PER_CELL = 4
MAX_BLOCKS_PER_CONTAINER = 8


def add_container(*, draft, page_type: str, layout_key: str, cells=None, spans=None, resource_key: str = "") -> StorefrontContainer:
    """V5-LAYOUT-ATOMIC — create ONE new Container (at the end of the page) with the Cells of an EXISTING layout preset, optionally
    with initial Blocks per Cell. Everything runs inside the caller's single ``apply_mutation`` transaction, so a refusal in ANY
    Block (page/type legality, single-instance limit, ...) rolls the whole build back: no half-built layout, one Revision, one
    history step. Reuses only existing primitives — ``create_empty_container`` for the layout and ``add_section_to_cell`` for each
    Block, i.e. every per-Block validation (page type, hidden-from-library, max instances, container lock, draft scoping) is the
    SAME code path as ``cell.add_section``; nothing is re-implemented or relaxed here.

    ``cells`` is optional: ``None``/``[]``/empty lists create fully EMPTY Cells (the merchant fills them later through
    ``cell.add_section``). Otherwise it is a list (at most one entry per Cell of the preset) of lists of section keys; a Cell with
    two keys becomes a multi-block Cell whose Blocks are independent Sections (own id, own settings).

    ``spans`` is optional too: one width per Cell (the Cell count of the preset), applied through the SAME validated
    ``container_service.resize_container`` the drag handles use (sum 12, minimum usable width, locked/stacked rules) — so an
    asymmetric row such as 4/2/4/2 is still ONE ``container.add`` with ONE Revision."""
    if page_type not in StorefrontPage.PageType.values:
        raise SectionStructureError("invalid_page_type")
    preset_spans = container_service.layout_spans(layout_key)
    if preset_spans is None or len(preset_spans) < 2:
        raise SectionStructureError("invalid_container_layout")

    if cells is None:
        cells = []
    if not isinstance(cells, (list, tuple)) or len(cells) > len(preset_spans):
        raise SectionStructureError("invalid_cells")
    plan = []
    total = 0
    for entry in cells:
        keys = list(entry) if isinstance(entry, (list, tuple)) else None
        if keys is None or len(keys) > MAX_BLOCKS_PER_CELL or any(not isinstance(k, str) or not k for k in keys):
            raise SectionStructureError("invalid_cells")
        total += len(keys)
        plan.append(keys)
    if total > MAX_BLOCKS_PER_CONTAINER:
        raise SectionStructureError("invalid_cells")

    page = draft.pages.filter(page_type=page_type, resource_key=resource_key).first()
    if page is None:
        raise SectionStructureError("invalid_composition_target")
    container_service.ensure_page_containers(page)
    try:
        container = container_service.create_empty_container(page, layout_key)
    except container_service.ContainerLayoutError as exc:
        raise SectionStructureError("invalid_container_layout") from exc
    if spans is not None:
        try:
            container_service.resize_container(container, spans=spans)
        except container_service.ContainerResizeError as exc:
            raise SectionStructureError(exc.code) from exc
        except (container_service.ContainerLayoutError, TypeError, ValueError) as exc:
            raise SectionStructureError("invalid_resize_value") from exc
    created_cells = list(container.cells.order_by("order", "id"))
    for cell, keys in zip(created_cells, plan):
        for section_key in keys:
            add_section_to_cell(draft=draft, section_key=section_key, cell_id=cell.pk)
    return container


def _scoped_cell(draft, cell_id) -> StorefrontCell:
    """Same strict scoping rule as ``_scoped_section`` above, for a Cell
    id instead of a Section id."""
    try:
        return StorefrontCell.objects.select_for_update().select_related("container", "container__page").get(
            pk=cell_id, container__page__version=draft,
        )
    except StorefrontCell.DoesNotExist:
        raise SectionStructureError("cell_not_found") from None


def add_section_to_cell(*, draft, section_key: str, cell_id: int) -> StorefrontSection:
    """R4 Task 7 (final-review fix, IMPORTANT-2; sixth-reviewer fix,
    MINOR-2) — place a NEW section into a specific, possibly-EMPTY Cell,
    reusing the legacy ``storefront_cell_add_section`` view's own checks
    (``views.py``) and canonical placement calls
    (``container_service.place_section`` for a truly empty Cell,
    ``add_block`` for a Cell that already holds a Block) — never a second
    composition authority. The CHECKS are the same set (section_key ->
    allowed-on-page -> hidden_from_library -> max_instances) plus one this
    Draft-scoped entry point additionally enforces (``container_locked``,
    which the legacy view has no equivalent of); the ORDER differs, since
    here the Cell must be resolved (and therefore its Container's lock
    state known, and its page derived) before any section-level check can
    run — the legacy view instead receives page_type as a separate
    parameter and can validate section-key/page/max-instances before ever
    touching the target Cell. Stricter here, never looser. Without this
    function, ``container.change_layout``'s grow branch can create an
    empty Cell that no other R4 mutation could ever fill — the exact gap
    the second independent Task-7 reviewer found."""
    if not isinstance(section_key, str) or not section_key:
        raise SectionStructureError("invalid_section_key")

    definition = _get_definition(section_key)
    if definition is None:
        raise SectionStructureError("invalid_section_key")

    cell = _scoped_cell(draft, cell_id)
    if cell.container.is_locked:
        raise SectionStructureError("container_locked")
    page = cell.container.page

    if not section_registry.is_section_allowed_on_page(section_key, page.page_type):
        raise SectionStructureError("section_not_allowed_on_page")
    if definition.hidden_from_library:
        raise SectionStructureError("section_hidden_from_library")
    if definition.max_instances is not None:
        existing_count = page.sections.filter(section_key=section_key).count()
        if existing_count >= definition.max_instances:
            raise SectionStructureError("max_instances_exceeded")

    if container_service.child_container(cell) is not None:
        raise SectionStructureError("cell_hosts_group")

    new_section = StorefrontSection.objects.create(
        page=page, section_key=section_key, order=_next_page_order(page),
        settings=definition.default_settings(),
    )
    if container_service.get_cell_blocks(cell):
        container_service.add_block(cell, new_section)
    else:
        container_service.place_section(cell, new_section)
    return new_section


def remove_section(*, draft, section_id: int) -> None:
    section = _scoped_section(draft, section_id)

    if section.is_locked:
        raise SectionStructureError("section_locked")

    definition = _get_definition(section.section_key)
    if definition is not None and not definition.removable:
        raise SectionStructureError("section_not_removable")
    if definition is not None and definition.min_instances > 0:
        page = section.page
        remaining = page.sections.filter(section_key=section.section_key).exclude(pk=section.pk).count()
        if remaining < definition.min_instances:
            raise SectionStructureError("min_instances_violation")

    if row_service.is_row_member(section):
        raise SectionStructureError("row_member")

    page = section.page
    container_service.ensure_page_containers(page)
    section.refresh_from_db()

    cell = find_placement_cell(section)
    if cell is not None and cell.container.is_locked:
        raise SectionStructureError("container_locked")

    container_service.remove_block(section)
    section.delete()


def duplicate_section(*, draft, section_id: int) -> StorefrontSection:
    section = _scoped_section(draft, section_id)

    definition = _get_definition(section.section_key)
    if definition is not None and not definition.duplicable:
        raise SectionStructureError("section_not_duplicable")
    if definition is not None and definition.max_instances is not None:
        existing_count = section.page.sections.filter(section_key=section.section_key).count()
        if existing_count >= definition.max_instances:
            raise SectionStructureError("max_instances_exceeded")

    page = section.page
    container_service.ensure_page_containers(page)
    section.refresh_from_db()

    cell = find_placement_cell(section)
    if cell is not None and cell.container.is_locked:
        raise SectionStructureError("container_locked")

    new_section = StorefrontSection.objects.create(
        page=page, section_key=section.section_key, order=_next_page_order(page),
        is_active=section.is_active, settings=copy.deepcopy(section.settings or {}),
        # stable_id intentionally left to its default (uuid4) — a
        # duplicate is a NEW logical Section, not the same one cloned
        # across versions.
    )
    layout_service._clone_section_scoped_media(section, new_section)
    from . import live_hero_service
    live_hero_service.clone_live_hero_content_for_duplicate(section, new_section)

    if cell is None:
        # Unreachable in practice — ensure_page_containers above guarantees
        # every page-level Section has a placement — but fail closed rather
        # than ever calling rebuild_page_from_legacy_rows.
        raise SectionStructureError("section_not_placed")

    # Compatibility case (Task 8 plan, Section 12): if this Cell is still
    # represented only by the legacy OneToOne pointer, adopt the SOURCE
    # into the new multi-block FK first — otherwise placing the duplicate
    # via the new FK would make the source disappear from
    # get_cell_blocks() (only the new FK's rows would be considered).
    if section.cell_id != cell.pk:
        container_service.add_block(cell, section, at_index=0)

    source_index = section.cell_order
    container_service.add_block(cell, new_section, at_index=source_index + 1)
    return new_section


def toggle_section_active(*, draft, section_id: int) -> StorefrontSection:
    """R4 Task 7 (Batch 1) — the exact same flag/effect as the legacy
    ``storefront_section_toggle`` view (``views.py``): flips ``is_active``
    only. Independent of ``is_locked``/duplicable/removable, exactly like
    the legacy view's own field-level independence."""
    section = _scoped_section(draft, section_id)
    section.is_active = not section.is_active
    section.save(update_fields=["is_active", "updated_at"])
    return section


def toggle_section_locked(*, draft, section_id: int) -> StorefrontSection:
    """R4 Task 7 (Batch 1) — the exact same flag as the legacy
    ``storefront_section_lock_toggle`` view (spec §37): only the flag is
    toggled here; the actual lock EFFECT (refusing move/remove) is enforced
    where it already is, in ``remove_section``/``move_section`` above."""
    section = _scoped_section(draft, section_id)
    section.is_locked = not section.is_locked
    section.save(update_fields=["is_locked", "updated_at"])
    return section


def _scoped_container(draft, container_id) -> StorefrontContainer:
    """Same strict scoping rule as ``_scoped_section`` above, for a
    Container id instead of a Section id."""
    try:
        return StorefrontContainer.all_objects.select_for_update().get(
            pk=container_id, page__version=draft,
        )
    except StorefrontContainer.DoesNotExist:
        raise SectionStructureError("container_not_found") from None


def change_container_layout(*, draft, container_id: int, layout_key: str) -> StorefrontContainer:
    """R4 Task 7 (Batch 1) — multi-column composition, wired to the EXACT
    SAME canonical service the legacy editor's own layout-preset UI already
    uses (``container_service.change_container_layout``): content-preserving
    grow/shrink, never a second implementation of the merge-on-shrink/
    locked-container rules that already live there."""
    container = _scoped_container(draft, container_id)
    try:
        return container_service.change_container_layout(container, layout_key)
    except container_service.ContainerLayoutError as exc:
        raise SectionStructureError("invalid_container_layout") from exc


#: V5-RESIZE — the section size dimensions a visual drag may change, and the ``settings["design"]`` key each one is stored under. «Auto» =
#: the key is ABSENT (every legacy section is Auto); a dimension passed as ``None`` (or its neutral value) removes the key again.
RESIZE_DIMENSIONS = {"height": "min_height", "width": "width_pct", "align": "width_align"}
RESIZE_BREAKPOINTS = ("base", "tablet", "mobile")


def resize_design_key(dimension: str, breakpoint: str = "base") -> str:
    base_key = RESIZE_DIMENSIONS[dimension]
    if breakpoint in ("tablet", "mobile"):
        return f"{base_key}_{breakpoint}"
    return base_key


def resize_section(*, draft, section_id: int, changes: dict, breakpoint: str = "base") -> StorefrontSection:
    """V5-RESIZE — set / clear a Section's manual size. One central contract for EVERY section type: the three values live in the existing
    sparse ``settings["design"]`` block (``min_height`` = a floor, never a clip; ``width_pct`` = share of the Cell; ``width_align``), are
    merged INTO it (every other design key is kept) and validated by ``design_block.validate_design_settings`` against the section's registered capabilities — the same validator every
    settings write goes through; no other setting of the Section is read back or rewritten. Refused with no change for a locked Section or a Section in a locked Container."""
    from .. import design_block

    section = _scoped_section(draft, section_id)
    if section.is_locked:
        raise SectionStructureError("section_locked")
    container_service.ensure_page_containers(section.page)
    section.refresh_from_db()
    cell = find_placement_cell(section)
    if cell is not None and cell.container.is_locked:
        raise SectionStructureError("container_locked")
    definition = _get_definition(section.section_key)
    if definition is None:
        raise SectionStructureError("section_not_found")

    if breakpoint not in RESIZE_BREAKPOINTS:
        raise SectionStructureError("invalid_resize_value")
    current = dict(section.settings or {})
    design = dict(current.get("design") or {})
    for dimension, value in changes.items():
        key = resize_design_key(dimension, breakpoint)
        align_key = resize_design_key("align", breakpoint)
        if breakpoint == "base":
            neutral = value is None or (dimension == "height" and value == 0) or (dimension == "width" and value == 100) \
                or (dimension == "align" and value in ("", "center"))
            if neutral:
                design.pop(key, None)
                if dimension == "width":
                    design.pop(align_key, None)          # a section at full width has no placement to remember
            else:
                design[key] = value
        else:
            if value is None or (dimension == "align" and value in ("", "center")):
                design.pop(key, None)
                if dimension == "width":
                    design.pop(align_key, None)
            elif dimension == "height" and value == 0:
                if "min_height" in design or (breakpoint == "mobile" and "min_height_tablet" in design):
                    design[key] = 0
                else:
                    design.pop(key, None)
            elif dimension == "width" and value == 100:
                design.pop(align_key, None)
                if "width_pct" in design or (breakpoint == "mobile" and "width_pct_tablet" in design):
                    design[key] = 100
                else:
                    design.pop(key, None)
            else:
                design[key] = value
    applicable = design_block.all_properties_for_capabilities(definition.capabilities)
    dormant = design_block.dormant_design_keys(current.get("design"), applicable)
    try:
        cleaned = design_block.validate_design_settings(design_block.split_resubmitted_dormant(design, dormant), applicable)
    except ValueError as exc:
        raise SectionStructureError("invalid_resize_value") from exc
    final_design = design_block.restore_dormant(cleaned, dormant)
    # ONLY the design block is rewritten: every content value of the Section stays exactly as the merchant left it
    if final_design:
        current["design"] = final_design
    else:
        current.pop("design", None)
    section.settings = current
    section.save(update_fields=["settings", "updated_at"])
    return section


def remove_container(*, draft, container_id: int) -> None:
    """V5-LAYOUT-011 — remove a Container (see ``container_service.remove_container``): an empty one is deleted; one with content is
    dissolved into independent single-Cell rows, never deleting a Section. Refused WITHOUT any change when the Container is locked, when
    any of its Blocks is locked, or when a Block is a legacy row member (same guards as ``section.move_to_cell``)."""
    container = _scoped_container(draft, container_id)
    if container.is_locked:
        raise SectionStructureError("container_locked")
    for block in container_service.collect_blocks(container):
        if block.is_locked:
            raise SectionStructureError("container_has_locked_section")
        if row_service.is_row_member(block):
            raise SectionStructureError("container_has_row_member")
    try:
        container_service.remove_container(container)
    except container_service.ContainerLayoutError as exc:
        raise SectionStructureError("invalid_placement") from exc


def resize_container(*, draft, container_id: int, spans=None, stack_split=None, set_split: bool = False) -> StorefrontContainer:
    """V5-RESIZE — scoped wrapper over ``container_service.resize_container`` (column widths / stacked height split)."""
    container = _scoped_container(draft, container_id)
    try:
        return container_service.resize_container(container, spans=spans, stack_split=stack_split, set_split=set_split)
    except container_service.ContainerResizeError as exc:
        raise SectionStructureError(exc.code) from exc
    except container_service.ContainerLayoutError as exc:
        raise SectionStructureError("invalid_resize_layout") from exc


def build_structure_projection(page) -> list[dict]:
    """The exact visual order Preview renders: Container.order -> Cell.order -> Block.cell_order, descending into the Groups nested in a Cell
    (V5) at the position of that Cell. A purely-read projection — never mutates the page (no ``ensure_page_containers`` call here; callers
    that need placement initialized first must do that themselves before calling this)."""
    containers = list(
        page.containers.order_by("order", "id")
        .prefetch_related("cells__section", "cells__blocks")
    )
    nested = {}
    for child in StorefrontContainer.all_objects.filter(page=page, parent_cell__isnull=False).prefetch_related("cells__section", "cells__blocks").order_by("order", "id"):
        nested.setdefault(child.parent_cell_id, []).append(child)
    items: list[dict] = []
    seen_ids: set[int] = set()

    def walk(container) -> None:
        cells = sorted(container.cells.all(), key=lambda c: (c.order, c.id))
        for cell in cells:
            for block in container_service.blocks_from_prefetched_cell(cell):
                items.append({"section": block, "container": container, "cell": cell})
                seen_ids.add(block.pk)
            for child in nested.get(cell.pk, []):
                walk(child)

    for container in containers:
        walk(container)
    # Compatibility fallback: a genuinely unplaced legacy Section (should
    # not exist after ensure_page_containers, but the projection stays
    # correct even if one slips through) is appended in page-level order.
    for section in page.sections.order_by("order", "id"):
        if section.pk not in seen_ids:
            items.append({"section": section, "container": None, "cell": None})
            seen_ids.add(section.pk)
    return items


def build_layout_tree(page) -> list[dict]:
    """The Studio's read model of the page's whole layout tree — rows, Cells, nested Groups, Blocks — in render order (a pure read).

    ``cells[].group`` is the nested Group hosted by that Cell (a Cell holds Blocks XOR one Group). Everything the on-canvas toolbar, the
    layers tree and the Group inspector need comes from here, so none of them parses markup or keeps a second copy of the structure."""
    from .. import group_style

    nested = {}
    for child in StorefrontContainer.all_objects.filter(page=page, parent_cell__isnull=False).prefetch_related(
        "cells__section", "cells__blocks",
    ).order_by("order", "id"):
        nested.setdefault(child.parent_cell_id, []).append(child)

    def label(block):
        definition = _get_definition(block.section_key)
        return definition.label_fa if definition is not None else block.section_key

    def node(container, depth: int) -> dict:
        settings = container_service.effective_container_settings(container.settings)
        cells = []
        for cell in sorted(container.cells.all(), key=lambda c: (c.order, c.id)):
            blocks = container_service.blocks_from_prefetched_cell(cell)
            hosted = [node(child, depth + 1) for child in nested.get(cell.pk, [])]
            cells.append({
                "id": cell.pk, "span": cell.span,
                "blocks": [{"id": b.pk, "key": b.section_key, "label": label(b), "active": bool(b.is_active), "locked": bool(b.is_locked)} for b in blocks],
                "group": hosted[0] if hosted else None,
            })
        return {
            "id": container.pk, "depth": depth, "layout_key": container.layout_key, "locked": bool(container.is_locked),
            "is_group": container_service.is_group(container) or container.parent_cell_id is not None,
            "axis": settings.get("axis", "horizontal"), "title": settings.get("title", ""),
            "settings": settings, "cells": cells,
            "can_add_cell": len(cells) < container_service.cell_cap(container),
            "style": group_style.validate_style(settings.get("style")) if settings.get("style") else {},
        }

    rows = page.containers.order_by("order", "id").prefetch_related("cells__section", "cells__blocks")
    return [node(row, 0) for row in rows]


def move_section(*, draft, section_id: int, direction: str) -> None:
    if direction not in ("up", "down"):
        raise SectionStructureError("invalid_direction")

    section = _scoped_section(draft, section_id)
    if section.is_locked:
        raise SectionStructureError("section_locked")

    page = section.page
    container_service.ensure_page_containers(page)
    section.refresh_from_db()

    projection = build_structure_projection(page)
    index = next((i for i, item in enumerate(projection) if item["section"].pk == section.pk), None)
    if index is None:
        raise SectionStructureError("section_not_found")

    adjacent_index = index - 1 if direction == "up" else index + 1
    if adjacent_index < 0 or adjacent_index >= len(projection):
        raise SectionStructureError("move_boundary")

    source_item = projection[index]
    target_item = projection[adjacent_index]
    target_section = target_item["section"]

    if target_section.is_locked:
        raise SectionStructureError("target_locked")

    source_cell = source_item["cell"]
    target_cell = target_item["cell"]
    source_container = source_item["container"]
    target_container = target_item["container"]
    if source_cell is None or target_cell is None:
        raise SectionStructureError("unsupported_placement")

    if source_container.is_locked:
        raise SectionStructureError("container_locked")
    if target_container.is_locked:
        raise SectionStructureError("target_container_locked")

    source_blocks = container_service.get_cell_blocks(source_cell)
    target_blocks = container_service.get_cell_blocks(target_cell)
    source_index_in_cell = next(i for i, b in enumerate(source_blocks) if b.pk == section.pk)
    target_index_in_cell = next(i for i, b in enumerate(target_blocks) if b.pk == target_section.pk)

    # Legacy row-layout compatibility (Task 8 plan, Section 16): simulate
    # the page-level ``order`` swap and validate it BEFORE any structural
    # write. A move that would break a legacy composite row is rejected
    # whole — no partial Container/Cell mutation.
    simulated = list(page.sections.order_by("order", "id"))
    sim_source = next(s for s in simulated if s.pk == section.pk)
    sim_target = next(s for s in simulated if s.pk == target_section.pk)
    sim_source.order, sim_target.order = sim_target.order, sim_source.order
    try:
        row_service.validate_page_row_layout(sorted(simulated, key=lambda s: (s.order, s.id)))
    except row_service.RowAssignmentError:
        raise SectionStructureError("row_layout_invalid") from None

    # Atomic visual position swap: move source into target's former Cell at
    # target's former index, then move target into source's former Cell at
    # source's former index. For a same-Cell adjacent pair this collapses
    # into the exact same result a single reorder would give (the second
    # call is a harmless no-op reorder); for different Cells this is the
    # only sequence that avoids a moment where the destination Cell has to
    # hold both Blocks under a "just append" semantics permanently.
    container_service.move_block(section, target_cell, at_index=target_index_in_cell)
    container_service.move_block(target_section, source_cell, at_index=source_index_in_cell)

    StorefrontSection.objects.filter(pk=section.pk).update(order=sim_source.order)
    StorefrontSection.objects.filter(pk=target_section.pk).update(order=sim_target.order)


def move_section_to_cell(*, draft, section_id: int, cell_id: int, at_index: int | None = None) -> StorefrontSection:
    """Pre-Task-10 remediation (composition parity closure) — arbitrary/
    non-adjacent valid section placement, the gap Task 7's own B1 audit
    (item #5) explicitly left open: ``move_section`` above only ever swaps
    a section with its immediately-ADJACENT slot in the structure
    projection. This is the same "place section X into cell Y at index Z"
    primitive ``add_section_to_cell`` already established for a brand-new
    section (Task 7 final-review fix, IMPORTANT-2), applied here to an
    EXISTING section instead — reusing the exact same canonical
    ``container_service.move_block`` the adjacent-swap path above already
    calls, never a second placement authority.

    A locked source/target Container, or a legacy row member (whose linear
    adjacency the row-compat system depends on — the same guard
    ``remove_section`` already enforces), is rejected rather than silently
    breaking that other system."""
    section = _scoped_section(draft, section_id)
    if section.is_locked:
        raise SectionStructureError("section_locked")
    if row_service.is_row_member(section):
        raise SectionStructureError("row_member")

    page = section.page
    container_service.ensure_page_containers(page)
    section.refresh_from_db()

    source_cell = find_placement_cell(section)
    if source_cell is not None and source_cell.container.is_locked:
        raise SectionStructureError("container_locked")

    target_cell = _scoped_cell(draft, cell_id)
    if target_cell.container.page_id != page.pk:
        raise SectionStructureError("cell_not_found")
    if target_cell.container.is_locked:
        raise SectionStructureError("target_container_locked")

    try:
        container_service.move_block(section, target_cell, at_index=at_index)
    except container_service.ContainerLayoutError as exc:
        raise SectionStructureError("invalid_placement") from exc
    StorefrontSection.objects.filter(pk=section.pk).update(order=_next_page_order(page))
    section.refresh_from_db()
    return section


# ====================================================================================================================================
# V5 Groups — scoped wrappers over the nested-layout operations of ``container_service`` (see its «V5 Groups» section). Every one of them
# runs inside the caller's single ``apply_mutation`` transaction: a refusal anywhere rolls the whole operation back (one Revision, one Undo step).
# ====================================================================================================================================
def _group_call(function, *args, **kwargs):
    try:
        return function(*args, **kwargs)
    except container_service.GroupOperationError as exc:
        raise SectionStructureError(exc.code) from exc
    except container_service.ContainerResizeError as exc:
        raise SectionStructureError(exc.code) from exc
    except container_service.ContainerLayoutError as exc:
        raise SectionStructureError("invalid_container_layout") from exc


def add_row(*, draft, page_type: str, resource_key: str = "") -> StorefrontContainer:
    """«ردیف ساده»: ONE empty single-Cell row at the end of the page — the starting point of a free layout (no preset implied)."""
    if page_type not in StorefrontPage.PageType.values:
        raise SectionStructureError("invalid_page_type")
    page = draft.pages.filter(page_type=page_type, resource_key=resource_key).first()
    if page is None:
        raise SectionStructureError("invalid_composition_target")
    container_service.ensure_page_containers(page)
    return _group_call(container_service.create_empty_container, page, "single")


def split_cell(*, draft, cell_id: int, axis: str, count: int) -> StorefrontContainer:
    cell = _scoped_cell(draft, cell_id)
    return _group_call(container_service.split_cell, cell, axis=axis, count=count)


def set_group_layout(*, draft, container_id: int, axis: str, count: int) -> StorefrontContainer:
    container = _scoped_container(draft, container_id)
    return _group_call(container_service.set_group_layout, container, axis=axis, count=count)


def add_group_cell(*, draft, container_id: int) -> StorefrontCell:
    container = _scoped_container(draft, container_id)
    return _group_call(container_service.add_group_cell, container)


def move_cell(*, draft, cell_id: int, direction: str) -> None:
    cell = _scoped_cell(draft, cell_id)
    _group_call(container_service.move_group_cell, cell, direction)


def move_container(*, draft, container_id: int, direction: str) -> None:
    container = _scoped_container(draft, container_id)
    _group_call(container_service.move_top_level_container, container, direction)


def _delete_blocks(draft, blocks) -> None:
    """Delete Sections with the SAME checks as ``section.remove`` (locked / not removable / minimum instances / legacy row member)."""
    for block in blocks:
        remove_section(draft=draft, section_id=block.pk)


def remove_cell(*, draft, cell_id: int) -> None:
    """Delete one Cell AND everything in it (its Blocks, or the nested Group with all of its Blocks). The Studio asks for confirmation first
    when there is content; the Sections obey every ``section.remove`` rule, so a locked / required Section refuses the whole operation."""
    cell = _scoped_cell(draft, cell_id)
    container = cell.container
    if container.is_locked:
        raise SectionStructureError("container_locked")
    hosted = container_service.child_container(cell)
    blocks = list(container_service.get_cell_blocks(cell))
    if hosted is not None:
        blocks.extend(container_service.collect_blocks(hosted))
    _delete_blocks(draft, blocks)
    if hosted is not None:
        StorefrontContainer.all_objects.filter(pk=hosted.pk).delete()
    cell.refresh_from_db()
    if StorefrontCell.objects.filter(container=container).count() > 1:
        _group_call(container_service.remove_group_cell, cell)
    elif container.parent_cell_id is not None:
        parent_container = container.parent_cell.container
        container.delete()
        container_service.validate_container(parent_container)
    else:
        container.delete()


def remove_group(*, draft, container_id: int) -> None:
    """Delete a Group (or a page row) together with everything inside it; same rules as ``remove_cell``."""
    container = _scoped_container(draft, container_id)
    if container.is_locked:
        raise SectionStructureError("container_locked")
    _delete_blocks(draft, container_service.collect_blocks(container))
    if container.parent_cell_id is not None:
        # the hosting Cell stays (empty); if its Group was the last thing keeping a wrapper alive, the wrapper dissolves
        host_container = container.parent_cell.container
        container.delete()
        if host_container.parent_cell_id is not None:
            remaining = StorefrontCell.objects.filter(container=host_container).count()
            if remaining == 1:
                container_service._hoist_single_cell_group(host_container)
    else:
        container.delete()


def _copy_section(source: StorefrontSection, page) -> StorefrontSection:
    definition = _get_definition(source.section_key)
    if definition is not None and not definition.duplicable:
        raise SectionStructureError("section_not_duplicable")
    if definition is not None and definition.max_instances is not None:
        if page.sections.filter(section_key=source.section_key).count() >= definition.max_instances:
            raise SectionStructureError("max_instances_exceeded")
    new_section = StorefrontSection.objects.create(
        page=page, section_key=source.section_key, order=_next_page_order(page), is_active=source.is_active,
        settings=copy.deepcopy(source.settings or {}),
    )
    layout_service._clone_section_scoped_media(source, new_section)
    from . import live_hero_service
    live_hero_service.clone_live_hero_content_for_duplicate(source, new_section)
    return new_section


def _copy_cell_content(source_cell, target_cell, page) -> None:
    hosted = container_service.child_container(source_cell)
    if hosted is not None:
        _copy_container_tree(hosted, page, target_cell, order=0)
        return
    for block in container_service.get_cell_blocks(source_cell):
        container_service.add_block(target_cell, _copy_section(block, page))


def _copy_container_tree(source, page, parent_cell, *, order: int) -> StorefrontContainer:
    clone = StorefrontContainer.objects.create(
        page=page, parent_cell=parent_cell, order=order, layout_key=source.layout_key,
        settings=copy.deepcopy(source.settings or {}), is_locked=False,
    )
    source_cells = list(source.cells.order_by("order", "id"))
    for source_cell in source_cells:
        new_cell = StorefrontCell.objects.create(
            container=clone, order=source_cell.order, span=source_cell.span, settings=copy.deepcopy(source_cell.settings or {}),
        )
        _copy_cell_content(source_cell, new_cell, page)
    return clone


def duplicate_container(*, draft, container_id: int) -> StorefrontContainer:
    """Copy a page ROW (with every Block and nested Group, each Block a NEW Section with its own copy of the settings and media) right after it."""
    source = _scoped_container(draft, container_id)
    if source.parent_cell_id is not None:
        raise SectionStructureError("not_top_level")
    if source.is_locked:
        raise SectionStructureError("container_locked")
    page = source.page
    container_service._page_cell_budget(source, StorefrontCell.objects.filter(container__in=[source, *container_service.descendant_containers(source)]).count())
    StorefrontContainer.objects.filter(page=page, order__gt=source.order).update(order=F("order") + 1)
    return _copy_container_tree(source, page, None, order=source.order + 1)


def duplicate_cell(*, draft, cell_id: int) -> StorefrontCell:
    """Copy one Cell (its Blocks or nested Group, deeply) as its next sibling; the proportions are rescaled to make room."""
    cell = _scoped_cell(draft, cell_id)
    container = cell.container
    if container.is_locked:
        raise SectionStructureError("container_locked")
    if container.parent_cell_id is None and not container_service.is_group(container):
        raise SectionStructureError("not_group_cell")
    cells = list(StorefrontCell.objects.select_for_update().filter(container=container).order_by("order", "id"))
    if len(cells) >= container_service.MAX_GROUP_CELLS:
        raise SectionStructureError("cell_limit")
    page = container.page
    weights = []
    for c in cells:
        weights.append(float(c.span))
        if c.pk == cell.pk:
            weights.append(float(c.span))
    spans = container_service.scale_spans(weights)
    position = next(i for i, c in enumerate(cells) if c.pk == cell.pk) + 1
    for index in range(len(cells) - 1, position - 1, -1):
        StorefrontCell.objects.filter(pk=cells[index].pk).update(order=index + 1)
    new_cell = StorefrontCell.objects.create(container=container, order=position, span=1, settings=copy.deepcopy(cell.settings or {}))
    ordered = [c for c in StorefrontCell.objects.filter(container=container).order_by("order", "id")]
    for c, span in zip(ordered, spans):
        c.span = span
    StorefrontCell.objects.bulk_update(ordered, ["span"])
    _copy_cell_content(cell, new_cell, page)
    axis = (container.settings or {}).get("axis", "horizontal")
    container.layout_key = container_service._spans_layout_key(spans, axis)
    container.settings = container_service._group_settings(container)
    container.save(update_fields=["layout_key", "settings", "updated_at"])
    container_service.validate_container(container)
    return new_cell
