"""Container/Cell layout foundation for Storefront Builder.

The legacy builder grouped adjacent sections with ``row_key``/``row_span``.
That makes content itself responsible for layout, which is awkward for a real
site builder: a merchant cannot create an empty two-column layout first and put
content into each slot later.

This service introduces a separate placement layer:

    StorefrontPage -> StorefrontContainer -> StorefrontCell -> StorefrontSection

``StorefrontSection`` remains the content object (registry/settings/media and
page scoping stay intact).  A Cell may be empty.  The Cell ``span`` values are
the actual desktop layout source of truth; ``layout_key`` is only a preset hint
for the editor.

During the migration window ``row_key``/``row_span`` remain available for
backward compatibility.  Helpers in this module can mirror legacy rows into the
new structure without changing public rendering yet.

Phase 2B — multi-block Cell runtime foundation
-----------------------------------------------
Phase 2A added two transitional, purely-additive fields to ``StorefrontSection``:
``cell`` (nullable FK, ``related_name="blocks"``) and ``cell_order`` (int,
meaningful only when ``cell`` is set).  ``StorefrontCell.section`` (the
original OneToOne) is deliberately **kept unchanged** during Phase 2B — it
remains the only relationship every pre-Phase-2B call site reads/writes.

This module now also owns the single authoritative read path for "what is in
this Cell" (``get_cell_blocks``) and the mutating multi-block operations (add/
remove/move/reorder) a future editor UI will call.  The read path's precedence
rule is intentionally simple and matches the owner's explicit spec: if the new
``cell`` relationship has *any* blocks, use it exclusively; only fall back to
the legacy ``section`` OneToOne when the new relationship is completely empty
for that Cell.  A Section that both relationships happen to reference (the
normal state left behind by the Phase 2A migration backfill) is therefore
always returned exactly once, never twice — see ``get_cell_blocks`` below for
the precise rule and ``_clear_stale_legacy_pointer`` for how every mutating
operation keeps the two relationships from ever describing two *different*
placements for the same Section (which would otherwise resurrect a stale
legacy pointer into a duplicate render after a block moves away).

Phase 2C — content-preserving layout transitions
--------------------------------------------------
``change_container_layout``'s shrink branch now merges every removed Cell's
Blocks into the last surviving Cell (see its docstring) instead of refusing
the operation — the approved V3 prototype requires a layout change to never
silently destroy content. ``clear_cell`` was added as the explicit
multi-block "clear this whole Cell" primitive, kept distinct from
``remove_block``'s "remove exactly one Block" (views.py's existing
``storefront_cell_clear`` endpoint is unmodified and still means what it
always has for the current single-block UI).

``place_section`` remains the compatibility operation every pre-existing
single-block call site (views.py, tests) uses unmodified, but — since Phase
2B — it also keeps the new multi-block FK synchronized with the same
outcome, so it can never leave the two relationships disagreeing.
``StorefrontCell.section`` (the legacy OneToOne) is deliberately still NOT
removed from the database in this phase — Phase 2C's goal is only to make
``StorefrontSection.cell``/``cell_order`` the PRIMARY runtime composition
model (every read goes through ``get_cell_blocks``, which prefers the new
FK and only falls back to the legacy OneToOne for a genuinely untouched
old-style Cell); the legacy field remains as a compatibility mirror/
fallback for old rows. See the Phase 2C report for the complete audit of
every remaining runtime use of the legacy field and whether a later Phase
2D migration removing it is recommended.
"""

from __future__ import annotations

from copy import deepcopy

from django.db import transaction
from django.db.models import F

from ..models import StorefrontCell, StorefrontContainer, StorefrontLayout, StorefrontLayoutVersion, StorefrontSection

GRID_UNITS = 12
MAX_CELLS = 4

#: V5 Groups — a Container that is NESTED in a Cell (or flagged ``settings["group"]`` after a free split) may hold more than the four cells of a
#: layout preset; depth and the page-wide cell count are bounded so a tree can never grow into a resource problem. Spans stay integers of the
#: same 12-unit grid at every level (the proportions of a Group are always LOCAL to its parent, never page coordinates).
MAX_GROUP_CELLS = 6
MAX_GROUP_DEPTH = 8
MAX_PAGE_CELLS = 240
GROUP_MIN_SPAN = 2

LAYOUT_PRESETS: dict[str, tuple[int, ...]] = {
    "single": (12,),
    "half": (6, 6),
    "quarter_left": (3, 9),
    "quarter_right": (9, 3),
    "third_left": (4, 8),
    "third_right": (8, 4),
    "thirds": (4, 4, 4),
    "quarters": (3, 3, 3, 3),
}

#: V5-LAYOUT-011 — presets whose Cells are NOT all side by side: «one big column + two small Cells stacked beside it». Each stacked slot is a
#: REAL Cell (own id, own order), so an empty slot can exist, be filled and be reordered independently — unlike a 2-Cell 8/4 row whose narrow
#: Cell merely holds two Blocks (an empty top/bottom position cannot be represented there). Kept apart from ``LAYOUT_PRESETS`` on purpose:
#: that registry is the side-by-side composition vocabulary the appearance/Design-Lab component catalogue is built from; this one adds
#: layout keys without touching it. Spans are the Cells' own widths (the CHECK constraint stays 1..12); ``STACKED_LAYOUT_COLUMNS`` are the
#: visual column widths the 12-unit total is validated against. The placement itself is central CSS keyed by ``data-layout``
#: (storefront_builder.css), shared by Preview and the published page — no per-template rule.
STACKED_LAYOUT_PRESETS: dict[str, tuple[int, ...]] = {
    "big_right_two_left": (8, 4, 4),
}
STACKED_LAYOUT_COLUMNS: dict[str, tuple[int, ...]] = {
    "big_right_two_left": (8, 4),
}


#: V5-RESIZE — the big column of a stacked layout may be dragged within these spans (the small column is always ``12 - big``), and the
#: top small Cell's share of the column height (``settings["stack_split"]``, in %) within these bounds. Auto = the key is absent.
STACKED_BIG_SPAN_RANGE = (4, 9)
STACK_SPLIT_RANGE = (25, 75)


def layout_spans(layout_key):
    """Cell spans of any KNOWN preset (side-by-side or stacked), else ``None``."""
    if not isinstance(layout_key, str):
        return None
    return LAYOUT_PRESETS.get(layout_key) or STACKED_LAYOUT_PRESETS.get(layout_key)


#: Persian labels for the container layout presets (Studio layout picker).
LAYOUT_PRESET_LABELS_FA: dict[str, str] = {
    "big_right_two_left": "بزرگ راست + دو کوچک چپ",
    "single": "۱۰۰٪",
    "half": "۵۰/۵۰",
    "quarter_left": "۲۵/۷۵",
    "quarter_right": "۷۵/۲۵",
    "third_left": "۳۳/۶۷",
    "third_right": "۶۷/۳۳",
    "thirds": "سه‌ستونه",
    "quarters": "چهارستونه",
}

CONTAINER_SETTINGS_DEFAULTS = {
    "gap": 14,
    "mobile_mode": "stack",   # stack | same | slider (cells become horizontal one-at-a-time cards on a phone)
    "mobile_order": "normal",  # normal | reverse (the cells' order when they stack on a phone)
    "content_width": "standard",  # standard | full
    # Independent content blocks should keep their natural height.  The old
    # ``stretch`` default made a short Slider Cell look as tall as a long
    # product grid beside it, which visually looked like broken layout.
    "vertical_align": "start",  # start | center | end
    # ``natural`` keeps each Cell at its own content height. ``equal`` is an
    # explicit composition tool for deliberately matched siblings such as a
    # Hero + compact side offer or two same-kind product panels.
    "height_mode": "natural",  # natural | equal
    # Optional surface owned by the layout itself.  Section backgrounds remain
    # independent, so a merchant can color either one content rail or a whole
    # multi-cell composition.
    "background_mode": "transparent",  # transparent | color | pattern
    "background_color": "",
    "background_pattern": "",
}


class ContainerLayoutError(ValueError):
    """Invalid Container/Cell assignment; safe to show to the merchant."""


def layout_key_for_spans(spans) -> str:
    spans = tuple(int(value) for value in spans)
    for key, preset in LAYOUT_PRESETS.items():
        if spans == preset:
            return key
    for key, preset in STACKED_LAYOUT_PRESETS.items():
        if spans == preset:
            return key
    return "custom"


def effective_container_settings(raw: dict | None) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    cleaned = dict(CONTAINER_SETTINGS_DEFAULTS)

    try:
        gap = int(raw.get("gap", cleaned["gap"]))
    except (TypeError, ValueError):
        gap = cleaned["gap"]
    cleaned["gap"] = max(0, min(64, gap))

    # Optional weight for the second cell of a two-cell row with equal spans.
    # Preserve the absent key in historical layouts and baseline snapshots.
    weight = raw.get("second_cell_weight")
    if type(weight) is int and 50 <= weight <= 200:
        cleaned["second_cell_weight"] = weight

    if raw.get("overlay_header") is True:
        cleaned["overlay_header"] = True

    mobile_mode = raw.get("mobile_mode", cleaned["mobile_mode"])
    if mobile_mode not in {"stack", "stack_phone", "same", "slider"}:
        mobile_mode = cleaned["mobile_mode"]
    cleaned["mobile_mode"] = mobile_mode

    mobile_order = raw.get("mobile_order", cleaned["mobile_order"])
    if mobile_order not in {"normal", "reverse"}:
        mobile_order = cleaned["mobile_order"]
    cleaned["mobile_order"] = mobile_order

    content_width = raw.get("content_width", cleaned["content_width"])
    if content_width not in {"standard", "full"}:
        content_width = cleaned["content_width"]
    cleaned["content_width"] = content_width

    vertical_align = raw.get("vertical_align", cleaned["vertical_align"])
    # Phase 3.2: old Container rows were persisted with ``stretch`` as their
    # implicit default.  Treat that legacy value as the safer natural-height
    # top alignment without requiring a data migration.
    if vertical_align == "stretch":
        vertical_align = "start"
    if vertical_align not in {"start", "center", "end"}:
        vertical_align = cleaned["vertical_align"]
    cleaned["vertical_align"] = vertical_align

    height_mode = raw.get("height_mode", cleaned["height_mode"])
    if height_mode not in {"natural", "equal"}:
        height_mode = cleaned["height_mode"]
    cleaned["height_mode"] = height_mode

    background_mode = raw.get("background_mode", cleaned["background_mode"])
    if background_mode not in {"transparent", "color", "pattern", "gradient", "image"}:
        background_mode = cleaned["background_mode"]

    background_color = str(raw.get("background_color", cleaned["background_color"]) or "").strip()
    if background_mode in {"color", "pattern", "gradient"}:
        if background_color:
            from django.core.exceptions import ValidationError as DjangoValidationError
            from apps.core.models import validate_hex_color
            try:
                validate_hex_color(background_color)
            except DjangoValidationError:
                background_mode = "transparent"
                background_color = ""
        elif background_mode in {"color", "gradient"}:
            background_mode = "transparent"

    background_pattern = str(raw.get("background_pattern", cleaned["background_pattern"]) or "").strip()
    if background_mode == "pattern":
        from ..section_registry import PATTERN_REGISTRY
        if background_pattern not in PATTERN_REGISTRY:
            background_mode = "transparent"
            background_pattern = ""

    cleaned["background_mode"] = background_mode
    cleaned["background_color"] = background_color
    cleaned["background_pattern"] = background_pattern

    # V5 Groups — every key below is SPARSE (absent for any Container that never used it), so a pre-existing row cleans to exactly what it did.
    if background_mode == "gradient":
        second = str(raw.get("background_color2") or "").strip()
        if second:
            from django.core.exceptions import ValidationError as DjangoValidationError
            from apps.core.models import validate_hex_color
            try:
                validate_hex_color(second)
                cleaned["background_color2"] = second
            except DjangoValidationError:
                pass
    if background_mode == "image":
        asset = raw.get("background_media_asset_id")
        if isinstance(asset, int) and not isinstance(asset, bool) and asset > 0:
            cleaned["background_media_asset_id"] = asset
        else:
            cleaned["background_mode"] = "transparent"
    if raw.get("axis") == "vertical":
        cleaned["axis"] = "vertical"
    if raw.get("group") is True:
        cleaned["group"] = True
    from .. import group_style

    title = raw.get("title")
    if isinstance(title, str) and title.strip():
        cleaned["title"] = " ".join(title.split())[:group_style.MAX_TITLE_LENGTH]
    description = raw.get("description")
    if isinstance(description, str) and description.strip():
        cleaned["description"] = " ".join(description.split())[:group_style.MAX_DESCRIPTION_LENGTH]
    if raw.get("title_visible") is False:
        cleaned["title_visible"] = False
    try:
        style = group_style.validate_style(raw.get("style"))
    except group_style.GroupStyleError:
        style = {}
    if style:
        cleaned["style"] = style

    # V5-RESIZE — optional, sparse: present only when a merchant dragged the stacked layout's height divider (Auto otherwise)
    split = raw.get("stack_split")
    if isinstance(split, int) and not isinstance(split, bool) and STACK_SPLIT_RANGE[0] <= split <= STACK_SPLIT_RANGE[1]:
        cleaned["stack_split"] = split
        cleaned["stack_top"] = split
        cleaned["stack_bottom"] = 100 - split
    return cleaned


def is_group(container: StorefrontContainer) -> bool:
    """A free-layout Group: nested in a Cell, or a row flagged by a free split. Only Groups may exceed the four cells of a layout preset."""
    return container.parent_cell_id is not None or bool((container.settings or {}).get("group"))


def cell_cap(container: StorefrontContainer) -> int:
    return MAX_GROUP_CELLS if is_group(container) else MAX_CELLS


def child_container(cell: StorefrontCell):
    """The nested Group hosted by ``cell`` (a Cell holds either Blocks or exactly one Group), else ``None``."""
    return StorefrontContainer.all_objects.filter(parent_cell=cell).order_by("order", "id").first()


def container_depth(container: StorefrontContainer) -> int:
    """0 for a page row, +1 for every Group above it (bounded walk: a corrupted cycle can never loop forever)."""
    depth = 0
    node = container
    while node.parent_cell_id is not None and depth <= MAX_GROUP_DEPTH + 2:
        node = StorefrontContainer.all_objects.select_related("parent_cell").get(pk=node.parent_cell.container_id)
        depth += 1
    return depth


def descendant_containers(container: StorefrontContainer) -> list[StorefrontContainer]:
    """Every Group below ``container`` (depth-first, reading order), excluding ``container`` itself."""
    out: list[StorefrontContainer] = []
    for cell in container.cells.order_by("order", "id"):
        for child in StorefrontContainer.all_objects.filter(parent_cell=cell).order_by("order", "id"):
            out.append(child)
            out.extend(descendant_containers(child))
    return out


def collect_blocks(container: StorefrontContainer) -> list[StorefrontSection]:
    """Every Block under ``container`` in reading order — its own Cells first-to-last, descending into hosted Groups."""
    blocks: list[StorefrontSection] = []
    for cell in container.cells.select_related("section").prefetch_related("blocks").order_by("order", "id"):
        blocks.extend(get_cell_blocks(cell))
        for child in StorefrontContainer.all_objects.filter(parent_cell=cell).order_by("order", "id"):
            blocks.extend(collect_blocks(child))
    return blocks


def validate_container(container: StorefrontContainer, cells=None) -> None:
    cells = list(cells if cells is not None else container.cells.select_related("section").order_by("order", "id"))
    cap = cell_cap(container)
    if not 1 <= len(cells) <= cap:
        raise ContainerLayoutError(
            f"هر چیدمان باید بین ۱ تا {cap} خانه داشته باشد"
        )
    for cell in cells:
        if cell.pk and StorefrontContainer.all_objects.filter(parent_cell=cell).exists() and (
            cell.section_id or StorefrontSection.objects.filter(cell_id=cell.pk).exists()
        ):
            raise ContainerLayoutError("یک خانه نمی‌تواند هم‌زمان محتوای مستقیم و گروه تودرتو داشته باشد")

    total = 0
    seen_orders = set()
    for cell in cells:
        if cell.order in seen_orders:
            raise ContainerLayoutError("ترتیب خانه‌های یک چیدمان تکراری است")
        seen_orders.add(cell.order)
        if not 1 <= int(cell.span) <= GRID_UNITS:
            raise ContainerLayoutError("عرض هر خانه باید بین ۱ تا ۱۲ باشد")
        total += int(cell.span)
        if cell.section_id and cell.section.page_id != container.page_id:
            raise ContainerLayoutError("محتوای یک خانه باید متعلق به همان صفحه باشد")
        # Phase 2B: the new multi-block FK's Blocks must obey the exact same
        # page-scoping invariant as the legacy single-block OneToOne above —
        # a Block placed via ``add_block``/``move_block`` can never belong to
        # a different Page than its Cell's Container. Since every Page
        # belongs to exactly one Version which belongs to exactly one Store
        # (``StorefrontPage -> StorefrontLayoutVersion -> StorefrontLayout
        # -> Store``), this single page-equality check transitively rules
        # out cross-store AND cross-version placement too — no separate
        # store/version check is needed on top of it.
        cell_blocks = list(cell.blocks.all())
        for block in cell_blocks:
            if block.page_id != container.page_id:
                raise ContainerLayoutError("محتوای یک خانه باید متعلق به همان صفحه باشد")
        # Phase 2C: the new FK's ordering must be normalized (0..N-1, no
        # gaps) for every Cell — the database's own conditional
        # ``UniqueConstraint(cell, cell_order)`` from Phase 2A already rules
        # out two Blocks in the same Cell sharing a ``cell_order``, so this
        # only needs to additionally confirm there's no *gap* (e.g. 0, 2
        # with no 1) — every mutating operation in this module
        # (``add_block``/``remove_block``/``move_block``/reorder/merge-on-
        # shrink) already keeps this true by construction; this check is a
        # cheap, direct proof of that invariant rather than trusting it.
        if cell_blocks:
            actual_orders = sorted(block.cell_order for block in cell_blocks)
            if actual_orders != list(range(len(cell_blocks))):
                raise ContainerLayoutError("ترتیب بلاک‌های یک خانه باید نرمال‌شده (بدون شکاف) باشد")
    columns = STACKED_LAYOUT_COLUMNS.get(container.layout_key)
    if columns is not None:
        # a stacked layout: «big | small / small» — the two small Cells share ONE column, so their spans are equal and the 12-unit
        # total is that of its two visual COLUMNS (V5-RESIZE: the big/small column boundary can be dragged, the Cell count cannot change)
        spans = [int(cell.span) for cell in cells]
        if len(spans) != len(STACKED_LAYOUT_PRESETS[container.layout_key]) or spans[1] != spans[2] \
                or not STACKED_BIG_SPAN_RANGE[0] <= spans[0] <= STACKED_BIG_SPAN_RANGE[1]:
            raise ContainerLayoutError("خانه‌های این چیدمان با الگوی انتخاب‌شده هم‌خوان نیستند")
        total = spans[0] + spans[1]
    if total != GRID_UNITS:
        raise ContainerLayoutError(
            f"مجموع عرض خانه‌های چیدمان باید دقیقاً {GRID_UNITS} باشد — مقدار فعلی: {total}"
        )


def validate_page_containers(page) -> None:
    placed_sections = set()
    container_orders = set()
    for container in page.containers.order_by("order", "id").prefetch_related("cells__section", "cells__blocks"):
        if container.order in container_orders:
            raise ContainerLayoutError("ترتیب Containerهای صفحه تکراری است")
        container_orders.add(container.order)
        cells = list(container.cells.all().order_by("order", "id"))
        validate_container(container, cells)
        for cell in cells:
            cell_section_ids = {block.pk for block in cell.blocks.all()} or (
                {cell.section_id} if cell.section_id else set()
            )
            overlap = cell_section_ids & placed_sections
            if overlap:
                raise ContainerLayoutError("یک بخش نمی‌تواند هم‌زمان در دو خانه باشد")
            placed_sections |= cell_section_ids
    # V5 Groups: the nested tree obeys the same invariants, plus the depth / size guards.
    total_cells = StorefrontCell.objects.filter(container__page=page).count()
    if total_cells > MAX_PAGE_CELLS:
        raise ContainerLayoutError(f"تعداد خانه‌های یک صفحه حداکثر {MAX_PAGE_CELLS} است")
    for nested in StorefrontContainer.all_objects.filter(page=page, parent_cell__isnull=False).prefetch_related("cells__section", "cells__blocks"):
        if container_depth(nested) > MAX_GROUP_DEPTH:
            raise ContainerLayoutError(f"عمق گروه‌های تودرتو حداکثر {MAX_GROUP_DEPTH} سطح است")
        if nested.parent_cell.container.page_id != page.pk:
            raise ContainerLayoutError("گروه تودرتو باید در همان صفحهٔ والد خود باشد")
        cells = list(nested.cells.all().order_by("order", "id"))
        validate_container(nested, cells)
        for cell in cells:
            cell_section_ids = {block.pk for block in cell.blocks.all()} or ({cell.section_id} if cell.section_id else set())
            if cell_section_ids & placed_sections:
                raise ContainerLayoutError("یک بخش نمی‌تواند هم‌زمان در دو خانه باشد")
            placed_sections |= cell_section_ids


def _legacy_runs(page):
    """Yield legacy row runs exactly in visual order, without mutating them."""
    ordered = list(page.sections.order_by("order", "id"))
    i = 0
    while i < len(ordered):
        first = ordered[i]
        key = first.row_key or ""
        if not key:
            yield [first]
            i += 1
            continue
        run = [first]
        i += 1
        while i < len(ordered) and (ordered[i].row_key or "") == key:
            run.append(ordered[i])
            i += 1
        yield run


@transaction.atomic
def rebuild_page_from_legacy_rows(page) -> None:
    """Mirror the current legacy row metadata into Container/Cell rows.

    This is intentionally a transition helper.  It makes no public-rendering
    decision and does not edit ``row_key``/``row_span``.  Existing Container
    rows are replaced so the shadow model exactly matches the old builder state.
    """
    page.containers.all().delete()
    container_order = 0
    for run in _legacy_runs(page):
        spans = [section.row_span if section.row_key else 12 for section in run]
        container = StorefrontContainer.objects.create(
            page=page,
            order=container_order,
            layout_key=layout_key_for_spans(spans),
            settings=dict(CONTAINER_SETTINGS_DEFAULTS),
        )
        StorefrontCell.objects.bulk_create([
            StorefrontCell(
                container=container,
                order=index,
                span=span,
                section=section,
            )
            for index, (section, span) in enumerate(zip(run, spans))
        ])
        container_order += 1


def page_needs_container_heal(page) -> bool:
    """Fast read-only check: returns True only if ``page`` has sections that are not yet placed in a Container/Cell."""
    if not page.sections.exists():
        return False
    if not page.containers.exists():
        return True
    placed_ids = set(
        StorefrontCell.objects.filter(
            container__page=page,
            section__isnull=False,
        ).values_list("section_id", flat=True)
    )
    placed_ids |= set(
        StorefrontSection.objects.filter(page=page, cell__isnull=False).values_list("pk", flat=True)
    )
    return page.sections.exclude(pk__in=placed_ids).exists()


def version_needs_container_heal(version) -> bool:
    """Fast read-only check across all pages of ``version`` (zero write transactions / savepoints)."""
    for page in version.pages.all():
        if page_needs_container_heal(page):
            return True
    return False


def ensure_page_containers(page) -> None:
    if not page_needs_container_heal(page):
        return
    _ensure_page_containers_locked(page)


@transaction.atomic
def _ensure_page_containers_locked(page) -> None:
    """Ensure a page has placements without destroying an existing new layout.

    If there are no containers at all, legacy rows are mirrored.  If containers
    already exist, only sections that currently have no Cell are appended in
    new single-column containers.  Empty Cells are preserved.

    Concurrency: the Studio page and its Preview iframe open together, so two requests can heal the SAME page at the same moment (a freshly
    applied template has Sections but no Cells yet). Locking the Store's layout row serialises them — the second request waits, then finds
    the placements already made — instead of both inserting a Cell for the same Section (a unique-constraint 500 on PostgreSQL).
    The LAYOUT row (not the page row) is the lock because it is the first lock every R4 mutation, undo/redo, publish and
    ``get_or_create_draft`` takes (layout → draft → section/cell): locking the page first would invert that order and let a heal and a
    mutation deadlock on PostgreSQL. Re-locking the same row inside a transaction that already holds it is free.
    """
    layout_id = StorefrontLayoutVersion.objects.filter(pk=page.version_id).values_list("layout_id", flat=True).first()
    if layout_id is not None:
        StorefrontLayout.objects.select_for_update().filter(pk=layout_id).first()
    if not page.containers.exists():
        if page.sections.exists():
            rebuild_page_from_legacy_rows(page)
        return

    placed_ids = set(
        StorefrontCell.objects.filter(
            container__page=page,
            section__isnull=False,
        ).values_list("section_id", flat=True)
    )
    # Phase 2B: a Section placed via the new multi-block FK (``add_block``/
    # ``move_block``) is just as "placed" as one via the legacy OneToOne —
    # the publish invariant (§13) requires it counts as correctly placed too,
    # so it must never be treated as orphaned/unplaced and wrapped into a
    # brand-new single-column Container here.
    placed_ids |= set(
        StorefrontSection.objects.filter(page=page, cell__isnull=False).values_list("pk", flat=True)
    )
    last_order = page.containers.order_by("-order").values_list("order", flat=True).first()
    next_order = (last_order + 1) if last_order is not None else 0
    for section in page.sections.exclude(pk__in=placed_ids).order_by("order", "id"):
        container = StorefrontContainer.objects.create(
            page=page,
            order=next_order,
            layout_key="single",
            settings=dict(CONTAINER_SETTINGS_DEFAULTS),
        )
        StorefrontCell.objects.create(container=container, order=0, span=12, section=section)
        next_order += 1


def ensure_version_containers(version) -> None:
    for page in version.pages.all():
        ensure_page_containers(page)


@transaction.atomic
def create_empty_container(page, layout_key: str = "single", *, order: int | None = None, settings=None):
    spans = layout_spans(layout_key)
    if spans is None:
        raise ContainerLayoutError("چینش انتخاب‌شده معتبر نیست")

    if order is None:
        last = page.containers.order_by("-order").first()
        order = (last.order + 1) if last else 0

    container = StorefrontContainer.objects.create(
        page=page,
        order=order,
        layout_key=layout_key,
        settings=effective_container_settings(settings),
    )
    StorefrontCell.objects.bulk_create([
        StorefrontCell(container=container, order=index, span=span)
        for index, span in enumerate(spans)
    ])
    return container


@transaction.atomic
def place_section(cell: StorefrontCell, section: StorefrontSection) -> StorefrontCell:
    """Place ``section`` as the sole occupant of ``cell`` — the pre-Phase-2B,
    single-block compatibility operation every existing Builder write path
    (views.py's ``storefront_cell_add_section``, and every pre-Phase-2B test)
    calls unmodified.

    Phase 2B correction (real-environment verification found the original
    Phase 2B design left this function's contract incomplete): this function
    keeps writing the legacy ``StorefrontCell.section`` OneToOne exactly as
    before — that write, and this function's externally-visible single-
    occupant behaviour/error conditions, are UNCHANGED. What changes is that
    it now also keeps the new multi-block FK synchronized with the same
    outcome, so ``get_cell_blocks`` (the single authoritative read path) can
    never disagree with what this call just established:

    - Any OTHER Section currently attached to ``cell`` via the new FK (a
      leftover multi-block Block that no longer reflects reality once this
      call makes ``section`` the Cell's sole occupant) is detached — never
      deleted, only unlinked from this Cell — exactly like ``remove_block``
      never deletes a Section it detaches.
    - ``section`` itself becomes this Cell's sole new-FK Block
      (``cell_order=0``), regardless of where it previously was attached
      via the new FK (nowhere, this same Cell, or a different Cell) — if it
      was attached elsewhere, that other Cell's remaining Blocks are
      compacted (0..N-1, no gaps), the same guarantee ``remove_block``/
      ``move_block`` already make.

    This does not change ``place_section``'s single-occupant contract or its
    two existing rejection conditions (cross-page; Cell already holds a
    *different* Section) — it only makes sure that contract is honoured by
    BOTH relationships at once, not just the legacy one, since the current
    Builder UI still calls this function directly and its result must be
    trustworthy through the new read path too.
    """
    cell = StorefrontCell.objects.select_for_update().select_related("container").get(pk=cell.pk)
    if cell.container.page_id != section.page_id:
        raise ContainerLayoutError("این محتوا متعلق به صفحه دیگری است")
    if cell.section_id and cell.section_id != section.pk:
        raise ContainerLayoutError("این خانه از قبل محتوا دارد")
    if child_container(cell) is not None:
        raise ContainerLayoutError("این خانه یک گروه تودرتو دارد؛ محتوا را داخل یکی از خانه‌های همان گروه قرار دهید")

    # OneToOne prevents two cells from owning the same section.  Explicitly
    # clear the old placement to make a future drag-between-cells operation
    # atomic and predictable.
    StorefrontCell.objects.filter(section=section).exclude(pk=cell.pk).update(section=None)
    cell.section = section
    cell.save(update_fields=["section", "updated_at"])

    old_cell_id = section.cell_id
    stale_siblings = list(
        StorefrontSection.objects.select_for_update()
        .filter(cell_id=cell.pk).exclude(pk=section.pk)
    )
    for row in stale_siblings:
        row.cell = None
        row.cell_order = 0
    if stale_siblings:
        StorefrontSection.objects.bulk_update(stale_siblings, ["cell", "cell_order"])

    section.cell = cell
    section.cell_order = 0
    section.save(update_fields=["cell", "cell_order", "updated_at"])

    if old_cell_id is not None and old_cell_id != cell.pk:
        remaining = list(
            StorefrontSection.objects.select_for_update()
            .filter(cell_id=old_cell_id)
            .order_by("cell_order", "id")
        )
        for index, row in enumerate(remaining):
            row.cell_order = index
        _persist_cell_order(remaining)

    return cell


def get_cell_blocks(cell: StorefrontCell) -> list[StorefrontSection]:
    """Authoritative read path: the ordered list of Blocks placed in ``cell``.

    Precedence rule (Phase 2B, matches the owner's explicit spec): if the new
    ``cell.blocks`` relationship has *any* rows, they are the whole answer —
    ordered by ``cell_order`` then ``id`` for a deterministic tie-break
    (``StorefrontSection.Meta.ordering`` is ``["order", "id"]``, which is the
    unrelated *page-level* ordering — never used here). Only when
    ``cell.blocks`` is completely empty for this Cell does this function fall
    back to the legacy ``cell.section`` OneToOne, so a Cell that has never
    been touched by any Phase 2B-aware code (i.e. every Cell today, until a
    caller starts using ``add_block``/``move_block`` below) keeps behaving
    exactly as it always has.

    This single rule is what guarantees a Section is never rendered twice
    even though, immediately after the Phase 2A migration backfill, both
    relationships legitimately point at the same Section — that state is
    exactly "``cell.blocks`` has one row", so the legacy branch is never
    reached for it.
    """
    blocks = list(cell.blocks.order_by("cell_order", "id"))
    if blocks:
        return blocks
    # Fallback: read the legacy single-block placement FRESH from the
    # database rather than trusting `cell.section_id`/`cell.section` on
    # whatever Python instance the caller happened to pass in.
    #
    # `cell.blocks.order_by(...)` above is always a live query regardless of
    # caller staleness (Django never serves `.order_by()` on a related
    # manager from a prefetch cache — only a bare `.all()` can do that), but
    # a plain FK attribute like `cell.section_id` is exactly whatever value
    # was loaded onto THIS specific instance when it was fetched. Several
    # existing call sites — most notably `place_section` — intentionally
    # re-fetch and mutate their OWN internal `StorefrontCell` instance
    # rather than the caller's (`cell = StorefrontCell.objects...get(...)`
    # shadows the parameter), so a caller that keeps using the object it
    # already had (exactly what today's real Builder call sites do) can be
    # legitimately stale immediately after such a call returns. Verified
    # against a real Django run: this was the exact cause of
    # ``get_cell_blocks`` returning ``[]`` right after
    # ``place_section(cell, section)`` in the caller's own test.
    #
    # Since this is meant to be THE single authoritative composition-read
    # entry point, it must never answer wrong merely because of which
    # specific Python object was passed in — one extra, cheap, PK-scoped
    # query (only ever executed in this fallback branch, i.e. only for a
    # Cell that has no new-FK Blocks yet — the overwhelming majority of
    # Cells today) is a fully justified, small cost for that guarantee,
    # and is far safer than requiring every caller to remember to call
    # ``refresh_from_db()`` first.
    fresh_cell = StorefrontCell.objects.filter(pk=cell.pk).select_related("section").first()
    if fresh_cell is not None and fresh_cell.section_id:
        return [fresh_cell.section]
    return []


def blocks_from_prefetched_cell(cell: StorefrontCell) -> list[StorefrontSection]:
    """U11 — the same read-time precedence rule as ``get_cell_blocks``
    (``cell.blocks`` wins when non-empty, else the legacy ``cell.section``),
    but trusting the caller's already-loaded relations instead of issuing a
    fresh query for every Cell.

    ``get_cell_blocks`` is deliberately *always* a live query — its own
    docstring documents exactly why: a caller can hold a stale
    ``StorefrontCell`` instance right after a write elsewhere (e.g.
    ``place_section``) mutated the same Cell's placement through a
    different Python object, and ``get_cell_blocks`` is the one
    authoritative read path several write-adjacent call sites depend on
    for correctness, not just performance. That guarantee is exactly right
    for those callers and must not be weakened.

    This function exists for the one call shape where that guarantee is
    unnecessary and its cost is a real, confirmed N+1: rendering a page
    (``render_service.build_page_render_items``), where the whole
    ``containers`` queryset — Containers, Cells, Cells' Blocks, Cells'
    legacy Section — was fetched together via
    ``page.containers.prefetch_related("cells__section", "cells__blocks")``
    moments earlier in the same call, so every Cell here is already
    guaranteed fresh; issuing ``cell.blocks.order_by(...)`` again per Cell
    (which never honors a prefetch cache, only a bare ``.all()`` does) was
    pure wasted, repeated querying, not a correctness safeguard. Callers
    that did NOT prefetch ``cells__blocks``/``cells__section`` on the
    Cell's own queryset must keep using ``get_cell_blocks`` instead — this
    function does not detect a missing prefetch, it simply trusts one was
    done, exactly like every other prefetch-dependent read path in this
    codebase (e.g. ``Product.cover_image``)."""
    blocks = sorted(cell.blocks.all(), key=lambda block: (block.cell_order, block.pk))
    if blocks:
        return blocks
    if cell.section_id:
        return [cell.section]
    return []


# Any two-phase temporary `cell_order` value must be larger than any real
# value the application ever assigns (single-digit-to-low-hundreds per Cell
# in practice) while staying comfortably inside `PositiveIntegerField`'s
# range (0..2_147_483_647). Offsetting by each row's own primary key keeps
# the temporary values trivially unique across a batch without an extra
# query.
_CELL_ORDER_TEMP_OFFSET = 1_000_000_000


def _persist_cell_order(rows: list[StorefrontSection]) -> None:
    """Collision-safe write of ``cell_order`` for every row in ``rows`` (all
    belonging to the same Cell), where each row's ``.cell_order`` attribute
    has ALREADY been set in memory to its desired FINAL value by the caller.

    Why this exists (root-caused against a real Django+SQLite run, not
    assumed): ``StorefrontSection`` carries a database-level conditional
    ``UniqueConstraint(fields=["cell", "cell_order"], condition=Q(cell__isnull=False))``
    from Phase 2A — correct, and never removed by this fix. A naive single
    ``bulk_update`` that writes several rows' FINAL values directly (e.g.
    swapping two rows' positions, or shifting several rows up by one to make
    room for an insert) can violate that constraint *mid-statement*: neither
    SQLite nor PostgreSQL guarantees a multi-row UPDATE applies every row
    "as if simultaneously" — one row being set to a new value can transiently
    collide with *another* row's still-old value before that other row's own
    update is applied within the very same statement. This is exactly the
    ``IntegrityError`` a real Django+SQLite test run reproduced for every
    reorder/shift/compaction path in this module (``reorder_block``,
    ``reorder_blocks_in_cell``, ``add_block``'s insert-shift, ``remove_block``'s
    compaction).

    The fix is the standard collision-free reorder technique: write every
    participating row into a disjoint SCRATCH range first (Phase 1), then —
    only once every row's *persisted* value is safely outside the small real
    ``cell_order`` range — write the real final values (Phase 2). Because the
    scratch range and the real range never overlap, no row's new value can
    ever equal another row's not-yet-updated value in *either* phase,
    regardless of what order the database applies the rows in. Two plain
    ``bulk_update`` calls (two separate SQL statements, run strictly
    sequentially inside the caller's ``transaction.atomic()``) are enough;
    this works identically on SQLite and PostgreSQL because it never depends
    on intra-statement row-processing order at all.

    Callers pass the FULL set of rows whose ``cell_order`` may need to
    change for a given operation (not just the subset that actually differs
    from its old value) — writing a row's already-correct value again is a
    harmless no-op, and always operating on the full set keeps this one
    helper trivially correct for every call site rather than requiring each
    call site to reason about partial-update edge cases independently.
    """
    if not rows:
        return
    final_orders = [row.cell_order for row in rows]
    for row in rows:
        # Every row's primary key is already unique, so offsetting by ``pk``
        # needs no extra query to guarantee distinct temporary values.
        row.cell_order = _CELL_ORDER_TEMP_OFFSET + row.pk
    StorefrontSection.objects.bulk_update(rows, ["cell_order"])
    for row, order in zip(rows, final_orders):
        row.cell_order = order
    StorefrontSection.objects.bulk_update(rows, ["cell_order"])


def _persist_cell_placement(rows: list[StorefrontSection], target_cell: StorefrontCell) -> None:
    """Collision-safe write of BOTH ``cell`` and ``cell_order`` for every row
    in ``rows`` — moves all of them onto ``target_cell`` with final
    ``cell_order`` set to exactly ``0..len(rows)-1`` in the given list order.

    Phase 2C sibling of ``_persist_cell_order`` above, needed specifically
    for merge-on-shrink: unlike a same-Cell reorder (where only
    ``cell_order`` changes), a merge moves rows that currently belong to
    *several different* Cells (the ones being removed) — and possibly
    already-correct rows already in ``target_cell`` — into one single
    Cell at once. The same two-phase scratch-range technique applies for
    exactly the same reason (no multi-row UPDATE is guaranteed to apply "as
    if simultaneously" on either SQLite or PostgreSQL): Phase 1 sets both
    ``cell`` (its real final value, safe on its own since it's typically a
    different Cell per row already) and ``cell_order`` (a per-row-unique
    scratch value, via the same ``pk`` offset) together; Phase 2 then
    writes the real final ``cell_order`` — and by that point every row
    ``rows`` care about is already sitting at a large, disjoint scratch
    value, so the small final values can never collide with each other or
    with any value still held by a row this call already touched.

    ``rows`` must be the COMPLETE final Block list for ``target_cell`` —
    i.e. its own pre-existing Blocks (if any) plus every Block being merged
    in, in the desired final order — never a partial subset, for the exact
    same reason ``_persist_cell_order`` requires the full set.
    """
    if not rows:
        return
    for row in rows:
        row.cell_id = target_cell.pk
        row.cell_order = _CELL_ORDER_TEMP_OFFSET + row.pk
    StorefrontSection.objects.bulk_update(rows, ["cell", "cell_order"])
    for index, row in enumerate(rows):
        row.cell_order = index
    StorefrontSection.objects.bulk_update(rows, ["cell_order"])


def _clear_stale_legacy_pointer(section: StorefrontSection, *, keep_cell_id: int | None) -> None:
    """Prevent a Section from being reachable through *two different*
    placements at once (new FK vs. legacy OneToOne) after a Phase 2B
    mutation moves/removes it.

    Immediately after the Phase 2A backfill, and for any Section a
    Phase-2B-unaware call site has ever placed via ``place_section``, a
    Section's legacy ``placement_cell`` (``StorefrontCell.section``, reverse
    OneToOne) and its new ``cell`` FK point at the very same Cell — this is
    the intended, harmless steady state ``get_cell_blocks`` relies on (one
    Cell, one set of blocks, no duplication).  But once a Phase 2B operation
    moves that Section to a *different* Cell (or detaches it entirely) via
    the new FK, the stale legacy OneToOne would otherwise keep pointing at
    the Cell the Section just left — which would make that now-vacated Cell's
    ``get_cell_blocks`` fall back to a Section that no longer belongs there
    once (in a future step) the new relationship's row for it disappears too,
    or, more subtly, would let *that original Cell* still "see" the Section
    via the legacy branch on a request that races the transaction boundary.
    Clearing the stale pointer whenever the new FK changes a Section's Cell
    keeps the two relationships from ever describing two different
    placements for the same Section at once — never left in a state where
    both are simultaneously true but disagree.

    ``keep_cell_id=None`` means "detach the Section from Cell placement
    entirely" (used by ``remove_block``); any other value means "the legacy
    pointer is only allowed to keep pointing at *this* Cell going forward".
    """
    try:
        legacy_cell = section.placement_cell
    except StorefrontCell.DoesNotExist:
        legacy_cell = None
    if legacy_cell is not None and legacy_cell.pk != keep_cell_id:
        legacy_cell.section = None
        legacy_cell.save(update_fields=["section", "updated_at"])


@transaction.atomic
def add_block(cell: StorefrontCell, section: StorefrontSection, *, at_index: int | None = None) -> StorefrontSection:
    """Place ``section`` into ``cell`` as one Block among (possibly several)
    others already there — the multi-block-capable sibling of
    ``place_section``, which stays untouched as the single-block compatibility
    operation.

    Same tenant/page/lock invariants as ``place_section``: the Section must
    belong to the same Page as the Cell's Container, and a locked Container
    is rejected — but, unlike ``place_section``, an already-occupied Cell is
    not itself an error; that is the entire point of this operation.

    ``at_index`` controls the insertion position among the Cell's *existing*
    blocks (``None``/omitted appends at the end — the common "add one more
    block" case); every following existing block's ``cell_order`` shifts up
    by one to make room, so relative order is always preserved and no two
    blocks in one Cell ever end up sharing a ``cell_order`` value (the exact
    invariant ``StorefrontSection``'s conditional ``UniqueConstraint`` on
    ``(cell, cell_order)`` from Phase 2A enforces at the database level).

    If ``section`` is the Cell's own pre-existing legacy single block (i.e.
    ``cell.section_id == section.pk``, the normal post-Phase-2A-backfill
    steady state), this call *adopts* that same content into the new FK at
    position 0 rather than double-placing it — so calling ``add_block`` on a
    freshly-migrated single-content Cell with its own current content is a
    safe, idempotent way to "start managing this Cell as multi-block", not a
    duplicate.
    """
    cell = StorefrontCell.objects.select_for_update().select_related("container").get(pk=cell.pk)
    if cell.container.page_id != section.page_id:
        raise ContainerLayoutError("این محتوا متعلق به صفحه دیگری است")
    if cell.container.is_locked:
        raise ContainerLayoutError("این چیدمان قفل است — ابتدا قفل آن را باز کنید")
    if child_container(cell) is not None:
        raise ContainerLayoutError("این خانه یک گروه تودرتو دارد؛ محتوا را داخل یکی از خانه‌های همان گروه قرار دهید")

    existing = list(
        StorefrontSection.objects.select_for_update()
        .filter(cell_id=cell.pk)
        .order_by("cell_order", "id")
    )
    if section.pk in {row.pk for row in existing}:
        # Already one of this Cell's Blocks (new FK) — nothing to add, and
        # never treated as an error: repeating an add is a safe no-op.
        return section

    if not existing and cell.section_id == section.pk:
        # Adopt the Cell's own legacy single block into the new FK instead of
        # creating a second placement for the same Section.
        section.cell = cell
        section.cell_order = 0
        section.save(update_fields=["cell", "cell_order", "updated_at"])
        return section

    if existing:
        insert_at = len(existing) if at_index is None else max(0, min(at_index, len(existing)))
        for index, row in enumerate(existing):
            row.cell_order = index + 1 if index >= insert_at else index
        _persist_cell_order(existing)
        new_order = insert_at
    else:
        new_order = 0

    _clear_stale_legacy_pointer(section, keep_cell_id=cell.pk)
    section.cell = cell
    section.cell_order = new_order
    section.save(update_fields=["cell", "cell_order", "updated_at"])
    return section


@transaction.atomic
def remove_block(section: StorefrontSection) -> None:
    """Detach ``section`` from whichever Cell currently holds it as a Block —
    the multi-block sibling of ``storefront_cell_clear``'s legacy behaviour,
    except this never deletes the Section itself (the legacy view-level
    ``cell_clear`` endpoint intentionally does delete the Section — see the
    module docstring's Phase 2B note and ``views.storefront_cell_clear``,
    which is left completely unmodified in this phase).  Removing one Block
    must never destroy the Cell or Container, and must never destroy any
    *other* Block still in the same Cell — only this one Section's placement
    is cleared, and the remaining Blocks' ``cell_order`` values are
    compacted (0..N-1, no gaps) so a future insert-at-index stays predictable.
    """
    has_new_placement = section.cell_id is not None
    has_legacy_placement = _has_legacy_placement(section)
    if not has_new_placement and not has_legacy_placement:
        return

    cell_id = section.cell_id
    _clear_stale_legacy_pointer(section, keep_cell_id=None)
    if has_new_placement:
        section.cell = None
        section.cell_order = 0
        section.save(update_fields=["cell", "cell_order", "updated_at"])

    if cell_id is not None:
        remaining = list(
            StorefrontSection.objects.select_for_update()
            .filter(cell_id=cell_id)
            .order_by("cell_order", "id")
        )
        for index, row in enumerate(remaining):
            row.cell_order = index
        _persist_cell_order(remaining)


def _has_legacy_placement(section: StorefrontSection) -> bool:
    try:
        return section.placement_cell is not None
    except StorefrontCell.DoesNotExist:
        return False


@transaction.atomic
def clear_cell(cell: StorefrontCell) -> list[StorefrontSection]:
    """Detach EVERY Block currently placed in ``cell`` — the multi-block
    generalization of "clear this Cell entirely".

    Phase 2C explicitly keeps two conceptual operations distinct at the
    service layer: ``remove_block(section)`` detaches exactly one specific
    Block; this function detaches ALL of a Cell's current Blocks (however
    many there are, and regardless of whether each one is currently placed
    through the legacy OneToOne fallback or the new multi-block FK — both
    are resolved once via ``get_cell_blocks``, the single authoritative
    read path). Neither function ever deletes a Section — only detaches
    it, leaving the Cell and Container alive, exactly like
    ``remove_block``'s own already-established "never delete" contract.

    This is intentionally NOT the same thing as the existing Builder view
    ``views.storefront_cell_clear``, which additionally DELETES the
    detached Section outright (a view-layer/UI decision, not a service-
    layer one — the view is unmodified by Phase 2C and continues to mean
    exactly what it always has for a merchant using the current UI).
    Callers that need that stronger "delete too" behaviour, or need to
    correctly clear a Cell that may now legitimately hold more than one
    Block (a state Phase 2C's merge-on-shrink can create even though no UI
    yet lets a merchant place a second Block directly), should call this
    function and then decide what to do with the returned, now-detached
    Sections themselves — exactly mirroring what the existing view already
    does for its single-Section case.

    Refuses the WHOLE operation (raises ``ContainerLayoutError``, safe to
    show to the merchant) if ANY currently-placed Block is locked — the
    multi-block generalization of the existing single-block refusal in
    ``views.storefront_cell_clear``: an all-or-nothing clear must never
    silently detach some Blocks while leaving a locked one behind with no
    clear indication of why the Cell wasn't fully cleared.

    Returns the list of Sections that were detached (still existing,
    merely unattached), in their prior ``cell_order``.
    """
    blocks = get_cell_blocks(cell)
    if any(block.is_locked for block in blocks):
        raise ContainerLayoutError("این خانه محتوای قفل‌شده دارد — ابتدا قفل آن را باز کنید")
    for block in blocks:
        remove_block(block)
    return blocks


@transaction.atomic
def move_block(section: StorefrontSection, target_cell: StorefrontCell, *, at_index: int | None = None) -> StorefrontSection:
    """Move ``section`` from wherever it currently is into ``target_cell`` —
    Cell A -> Cell B, preserving the Section's identity (``stable_id``/PK)
    and re-homing it to the end of ``target_cell``'s Blocks (or a specific
    ``at_index``) while compacting the source Cell's remaining Blocks'
    ``cell_order`` values, exactly like ``remove_block``.

    Same tenant/page/lock invariants as ``add_block``: ``target_cell`` must
    belong to the same Page as ``section``, and its Container must not be
    locked.  Moving *within* the same Cell (``target_cell.pk == section.cell_id``)
    is accepted as a same-Cell reorder-to-position rather than an error.

    R4 Task 8 (Batch 2, lifecycle-lock parity) — the SOURCE Cell's
    Container must ALSO not be locked: before this fix, only the target
    side was checked, so a Block could be moved OUT of a locked Container
    by targeting any unlocked one — exactly the kind of bypass a "locked =
    untouchable" guarantee must not have. Resolved with a FRESH query
    (never ``section.cell``'s possibly-stale cached relation — ``section``
    is caller-supplied and may have been fetched before a concurrent lock
    flip), same two-step preference as
    ``section_structure_service.find_placement_cell`` (new multi-block FK,
    then the legacy single-block reverse pointer) — inlined here rather
    than imported, since that module already imports THIS one (importing
    back would be circular).
    """
    target_cell = StorefrontCell.objects.select_for_update().select_related("container").get(pk=target_cell.pk)
    if target_cell.container.page_id != section.page_id:
        raise ContainerLayoutError("این محتوا متعلق به صفحه دیگری است")
    if target_cell.container.is_locked:
        raise ContainerLayoutError("این چیدمان قفل است — ابتدا قفل آن را باز کنید")

    if section.cell_id is not None:
        source_cell = StorefrontCell.objects.select_related("container").get(pk=section.cell_id)
    else:
        source_cell = StorefrontCell.objects.filter(section=section).select_related("container").first()
    if source_cell is not None and source_cell.container.is_locked:
        raise ContainerLayoutError("چیدمانِ فعلیِ این محتوا قفل است — ابتدا قفل آن را باز کنید")

    source_cell_id = section.cell_id
    if source_cell_id == target_cell.pk:
        # Same-Cell move is just a reorder to a new position.
        return reorder_block(section, at_index=at_index)

    remove_block(section)
    return add_block(target_cell, section, at_index=at_index)


@transaction.atomic
def reorder_block(section: StorefrontSection, *, at_index: int | None = None) -> StorefrontSection:
    """Move ``section`` to position ``at_index`` among the *other* Blocks
    already in its own current Cell — the same-Cell special case of
    ``reorder_blocks_in_cell`` below, expressed in terms of a single moved
    Block rather than a full target ordering (a convenient primitive for a
    drag-and-drop editor gesture that only knows "this Block moved to this
    position", not the whole resulting list). ``at_index=None`` leaves the
    Block at its own current position (a safe no-op — used by ``move_block``
    when a same-Cell "move" was requested without a specific target index).
    """
    if section.cell_id is None:
        raise ContainerLayoutError("این محتوا داخل هیچ خانه‌ای نیست")
    if at_index is None:
        return section
    cell_id = section.cell_id
    siblings = list(
        StorefrontSection.objects.select_for_update()
        .filter(cell_id=cell_id)
        .exclude(pk=section.pk)
        .order_by("cell_order", "id")
    )
    insert_at = max(0, min(at_index, len(siblings)))
    siblings.insert(insert_at, section)
    for index, row in enumerate(siblings):
        row.cell_order = index
    _persist_cell_order(siblings)
    return section


@transaction.atomic
def reorder_blocks_in_cell(cell: StorefrontCell, section_ids_in_order: list[int]) -> None:
    """Rewrite the ``cell_order`` of every Block currently in ``cell`` to
    match ``section_ids_in_order`` exactly — the batch/"drop this whole new
    order" primitive (e.g. after a full drag-and-drop reorder gesture that
    already knows the complete resulting sequence), as opposed to
    ``reorder_block``'s single-item "moved to position N" primitive above.

    Rejects (raises ``ContainerLayoutError``, safe to show to the merchant)
    unless ``section_ids_in_order`` is *exactly* the same set of ids
    currently in the Cell — no partial reorder, no silently dropping or
    smuggling in a Section that doesn't already belong to this Cell, no
    duplicate ids. This mirrors the existing ``storefront_section_reorder``
    view's own "reject the whole operation on any mismatch, all-or-nothing"
    convention (see ``views.py``) rather than inventing a new one.
    """
    cell = StorefrontCell.objects.select_for_update().select_related("container").get(pk=cell.pk)
    current = list(
        StorefrontSection.objects.select_for_update()
        .filter(cell_id=cell.pk)
        .order_by("cell_order", "id")
    )
    current_by_id = {row.pk: row for row in current}
    if len(section_ids_in_order) != len(set(section_ids_in_order)):
        raise ContainerLayoutError("شناسه‌های تکراری در ترتیب جدید مجاز نیست")
    if set(section_ids_in_order) != set(current_by_id):
        raise ContainerLayoutError("ترتیب جدید باید دقیقاً همان بلاک‌های موجود در این خانه باشد")

    for index, section_id in enumerate(section_ids_in_order):
        current_by_id[section_id].cell_order = index
    # All participating rows are passed through the collision-safe helper,
    # not only the ones whose value actually changes — re-writing an
    # already-correct value is a harmless no-op, and this keeps the helper
    # trivially correct for every caller without needing per-call-site
    # partial-update reasoning (see ``_persist_cell_order`` docstring).
    _persist_cell_order(current)


@transaction.atomic
def clone_page_containers(source_page, target_page, target_sections_by_stable_id: dict) -> None:
    """Clone layout placement while preserving logical Container/Cell IDs.

    Phase 2B: also clones the new multi-block FK placement (``cell``/
    ``cell_order``) for every Block a source Cell holds, in exactly the same
    ``cell_order`` sequence, matched onto the already-cloned target Sections
    by ``stable_id`` — the same identity-preservation mechanism the legacy
    single-block ``section=`` line above already uses (``target_sections_by_stable_id``
    is the caller's ``cloned_by_stable_id`` map built from freshly-cloned
    target Sections, keyed by the *shared* ``stable_id`` both the source and
    target Section rows carry). Stable IDs are never invented or reassigned
    here — only looked up.
    """
    target_page.containers.all().delete()      # top-level rows; their nested Groups go with them (the Cell FK cascades)
    source_containers = list(
        source_page.containers.prefetch_related("cells__section", "cells__blocks").order_by("order", "id")
    )
    if not source_containers:
        rebuild_page_from_legacy_rows(target_page)
        return

    for source_container in source_containers:
        _clone_container_tree(source_container, target_page, None, target_sections_by_stable_id)


def _clone_container_tree(source_container, target_page, target_parent_cell, target_sections_by_stable_id: dict):
    """Clone one Container (and, recursively, every Group nested in its Cells) keeping every stable id; returns the new Container."""
    target_container = StorefrontContainer.objects.create(
        page=target_page,
        parent_cell=target_parent_cell,
        order=source_container.order,
        stable_id=source_container.stable_id,
        layout_key=source_container.layout_key,
        settings=deepcopy(source_container.settings or {}),
        is_locked=source_container.is_locked,
    )
    cells = []
    source_cells = list(source_container.cells.all().order_by("order", "id"))
    for source_cell in source_cells:
        target_section = None
        if source_cell.section_id:
            target_section = target_sections_by_stable_id.get(source_cell.section.stable_id)
        cells.append(StorefrontCell(
            container=target_container,
            order=source_cell.order,
            stable_id=source_cell.stable_id,
            span=source_cell.span,
            section=target_section,
            settings=deepcopy(source_cell.settings or {}),
        ))
    StorefrontCell.objects.bulk_create(cells)

    # Second pass (mirrors ``layout_service._clone_version_content``'s own re-fetch-by-stable_id pattern): bulk_create above does not
    # reliably populate PKs on every backend, so the just-created target Cells are re-fetched by ``stable_id`` before wiring up the
    # multi-block FK on the matching target Sections.
    target_cells_by_stable_id = {cell.stable_id: cell for cell in target_container.cells.all()}
    blocks_to_update = []
    for source_cell in source_cells:
        target_cell = target_cells_by_stable_id.get(source_cell.stable_id)
        if target_cell is None:
            continue
        for source_block in source_cell.blocks.order_by("cell_order", "id"):
            target_block = target_sections_by_stable_id.get(source_block.stable_id)
            if target_block is None:
                continue
            target_block.cell_id = target_cell.pk
            target_block.cell_order = source_block.cell_order
            blocks_to_update.append(target_block)
    if blocks_to_update:
        StorefrontSection.objects.bulk_update(blocks_to_update, ["cell", "cell_order"])
    # V5 Groups: the nested tree, level by level (a Cell hosts Blocks OR Groups, never both).
    for source_cell in source_cells:
        target_cell = target_cells_by_stable_id.get(source_cell.stable_id)
        if target_cell is None:
            continue
        for child in StorefrontContainer.all_objects.filter(parent_cell=source_cell).prefetch_related("cells__section", "cells__blocks").order_by("order", "id"):
            _clone_container_tree(child, target_page, target_cell, target_sections_by_stable_id)
    return target_container


class ContainerResizeError(ContainerLayoutError):
    """A refused ``resize_container`` request; ``code`` is the stable R4 refusal code (nothing was changed)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@transaction.atomic
def resize_container(container: StorefrontContainer, *, spans=None, stack_split=None, set_split: bool = False) -> StorefrontContainer:
    """V5-RESIZE — change the column widths (``Cell.span``, the single width truth) and/or the stacked layout's height split of ONE Container.

    Cells keep their ids, order, Blocks and settings — only the integer widths change, and the preset label follows them
    (``layout_key_for_spans``; a stacked layout keeps its structural key). The 12-unit total, the minimum usable width, the Cell count
    and the stacked shape are re-validated; a locked Container is refused. Everything is one transaction inside the caller's mutation."""
    container = StorefrontContainer.all_objects.select_for_update().get(pk=container.pk)
    if container.is_locked:
        raise ContainerResizeError("container_locked", "این چیدمان قفل است")
    cells = list(StorefrontCell.objects.select_for_update().filter(container=container).order_by("order", "id"))
    stacked = container.layout_key in STACKED_LAYOUT_COLUMNS

    if spans is not None:
        spans = [int(v) for v in spans]
        if len(spans) != len(cells):
            raise ContainerResizeError("invalid_resize_value", "تعداد عرض‌ها با تعداد خانه‌ها یکی نیست")
        if stacked:
            big, first, second = spans if len(spans) == 3 else (0, 0, 1)
            if first != second or big + first != GRID_UNITS or not STACKED_BIG_SPAN_RANGE[0] <= big <= STACKED_BIG_SPAN_RANGE[1]:
                raise ContainerResizeError("invalid_resize_value", "عرض ستون‌ها در این چیدمان معتبر نیست")
        else:
            floor = 3 if len(spans) == 2 else 2
            if len(spans) < 2 or sum(spans) != GRID_UNITS or min(spans) < floor:
                raise ContainerResizeError("invalid_resize_value", "مجموع عرض‌ها باید ۱۲ باشد و هر ستون حداقل عرض قابل‌استفاده را داشته باشد")
        for cell, span in zip(cells, spans):
            cell.span = span
        StorefrontCell.objects.bulk_update(cells, ["span"])
        if not stacked:
            container.layout_key = layout_key_for_spans(spans)

    if set_split:
        settings = dict(container.settings or {})
        if stack_split is None:
            settings.pop("stack_split", None)
        else:
            if not stacked:
                raise ContainerResizeError("invalid_resize_layout", "نسبت ارتفاع فقط برای چیدمان «بزرگ + دو کوچک» است")
            if not STACK_SPLIT_RANGE[0] <= int(stack_split) <= STACK_SPLIT_RANGE[1]:
                raise ContainerResizeError("invalid_resize_value", "نسبت ارتفاع خارج از محدودهٔ مجاز است")
            settings["stack_split"] = int(stack_split)
        container.settings = settings

    container.save(update_fields=["layout_key", "settings", "updated_at"])
    validate_container(container, list(StorefrontCell.objects.filter(container=container).select_related("section").order_by("order", "id")))
    return container


@transaction.atomic
def remove_container(container: StorefrontContainer) -> list[StorefrontContainer]:
    """V5-LAYOUT-011 — delete one Container WITHOUT ever deleting user content.

    · an EMPTY Container (no Blocks, hidden/inactive ones count as content) is simply deleted;
    · a Container that holds Blocks is dissolved: every Block (hidden ones included) keeps its Section row — same id, settings, media and
      Draft/Publish lifecycle — and is re-homed, in reading order (Cell.order -> Block.cell_order), into its OWN new single-Cell Container
      that takes the removed Container's place in the page order (inheriting its container settings). Later Containers are shifted
      down to make room; nothing else on the page moves.

    The caller (``section_structure_service.remove_container``) enforces the lock / row-member / scoping refusals BEFORE this runs; the whole
    operation sits inside the caller's single ``apply_mutation`` transaction, so any failure leaves the page untouched. Returns the new
    Containers (empty list when the Container was empty)."""
    container = StorefrontContainer.all_objects.select_for_update().get(pk=container.pk)
    # V5 Groups: «its Blocks» means every Block under it in reading order, descending into nested Groups (they go away with the row)
    blocks: list[StorefrontSection] = collect_blocks(container)

    if not blocks:
        container.delete()
        return []

    page = container.page
    base_order = container.order
    shift = len(blocks) - 1
    if shift:
        StorefrontContainer.objects.filter(page=page, order__gt=base_order).update(order=F("order") + shift)

    created: list[StorefrontContainer] = []
    homes: list[tuple[StorefrontSection, StorefrontCell]] = []
    for index, block in enumerate(blocks):
        row = StorefrontContainer.objects.create(
            page=page, order=base_order + index, layout_key="single", settings=deepcopy(container.settings or {}),
        )
        cell = StorefrontCell.objects.create(container=row, order=0, span=GRID_UNITS)
        created.append(row)
        homes.append((block, cell))
    for block, cell in homes:
        move_block(block, cell)
    container.delete()
    for row in created:
        validate_container(row)
    return created


def change_container_layout(container: StorefrontContainer, layout_key: str) -> StorefrontContainer:
    """Change one Container preset without treating content as the layout.

    Existing leading Cells keep their content. Ratio-only changes at the
    same Cell count (e.g. 50/50 -> 33/67) never move content between Cells —
    only ``span``/``layout_key`` change; Cell identities and their Blocks
    stay exactly where they were. Growing adds real empty Cells; existing
    content is never automatically redistributed into the new Cells.
    Shrinking merges every removed Cell's Blocks into the last surviving
    Cell, preserving relative order (Phase 2C — see ``change_container_layout``'s
    shrink branch below for the full rationale: content must never be
    silently destroyed, per the approved V3 prototype). This is the core
    merchant UX: choose the shape first, and content follows safely.
    """
    spans = layout_spans(layout_key)
    if spans is None:
        raise ContainerLayoutError("چینش انتخاب‌شده معتبر نیست")

    container = StorefrontContainer.all_objects.select_for_update().get(pk=container.pk)
    if container.is_locked:
        raise ContainerLayoutError("این چیدمان قفل است — ابتدا قفل آن را باز کنید")

    cells = list(
        # PostgreSQL cannot lock the nullable section side of this join.
        # The owning container and its cells are the mutation lock targets.
        StorefrontCell.objects.select_for_update(of=("self",))
        .filter(container=container)
        .select_related("section")
        .prefetch_related("blocks")
        .order_by("order", "id")
    )
    target_count = len(spans)
    current_count = len(cells)
    if target_count != current_count and any(child_container(cell) is not None for cell in cells):
        raise ContainerLayoutError("این چیدمان گروه تودرتو دارد؛ تعداد خانه‌ها را با ابزار «چیدمان» همان گروه تغییر دهید")

    if current_count == target_count and tuple(cell.span for cell in cells) == tuple(spans):
        if container.layout_key != layout_key:
            container.layout_key = layout_key
            container.save(update_fields=["layout_key", "updated_at"])
        return container

    if target_count < current_count:
        # Phase 2C — merge-on-shrink (approved V3 prototype requirement:
        # a layout change must NEVER silently destroy content). This
        # REPLACES the previous Phase 2B behaviour of refusing the shrink
        # whenever a trailing Cell held content ("خانه‌های اضافی هنوز محتوا
        # دارند..."). That refusal was a deliberate, temporary, narrower
        # guard put in place specifically because Phase 2B had not yet
        # built the multi-block infrastructure a safe merge needs — see the
        # Phase 2B report's explicit note that it was "left for Phase 2C".
        # Now that multi-block Cells and the collision-safe ordering
        # primitive exist, silently refusing is no longer the safest
        # available behaviour: moving every removed Cell's content into the
        # last surviving Cell (preserving relative order, never dropping
        # hidden/inactive content) is strictly more useful to the merchant
        # than blocking the resize entirely, and is exactly what the
        # approved prototype's own ``applyLayout()`` does.
        trailing = cells[target_count:]
        surviving = cells[:target_count]
        last_survivor = surviving[-1]

        # ``get_cell_blocks`` (not raw ``cell.section_id``/``cell.blocks``)
        # is used for every Cell here — it is the single authoritative read
        # path and correctly returns content regardless of whether that
        # Cell's content currently lives only through the legacy OneToOne
        # (e.g. a Cell created by ``ensure_page_containers``/
        # ``rebuild_page_from_legacy_rows``, which write ``cell.section=``
        # directly and never touch the new FK) or through the new FK. This
        # merge is therefore also the point at which any such legacy-only
        # content gets adopted into the new FK — advancing the new FK
        # toward being the sole *runtime* source of truth without altering
        # any externally-visible behaviour.
        merged_blocks = list(get_cell_blocks(last_survivor))
        for removed_cell in trailing:
            merged_blocks.extend(get_cell_blocks(removed_cell))

        if merged_blocks:
            _persist_cell_placement(merged_blocks, last_survivor)

        StorefrontCell.objects.filter(pk__in=[cell.pk for cell in trailing]).delete()
        cells = surviving
    elif target_count > current_count:
        new_cells = [
            StorefrontCell(container=container, order=index, span=spans[index])
            for index in range(current_count, target_count)
        ]
        StorefrontCell.objects.bulk_create(new_cells)
        cells = list(container.cells.select_related("section").order_by("order", "id"))

    for index, (cell, span) in enumerate(zip(cells, spans)):
        cell.order = index
        cell.span = span
    StorefrontCell.objects.bulk_update(cells, ["order", "span"])

    container.layout_key = layout_key
    container.save(update_fields=["layout_key", "updated_at"])
    validate_container(container, list(container.cells.select_related("section").order_by("order", "id")))
    return container



# ====================================================================================================================================
# V5 Groups — a Container may be NESTED in a Cell (``Container.parent_cell``): a free, recursive layout tree.
#
# Model: Container -> Cells -> (Blocks | exactly one nested Container) -> Cells -> ...  Every level keeps the existing invariants (integer spans of
# the 12-unit grid that sum to 12, normalised block order, same-page placement); a nested Group's axis (``settings["axis"]``: horizontal by
# default, ``"vertical"`` = its Cells are stacked and their spans are HEIGHT proportions) and presentation live in ``Container.settings``.
# Content is never lost by a layout operation: splitting a Cell moves its Blocks into the first new Cell; shrinking a Group merges the removed
# Cells' Blocks into the last surviving one; a Group that is left with one Cell dissolves into its parent. Deleting content is a separate,
# explicit operation (``section_structure_service``), because Sections own media and lifecycle rules this module must not duplicate.
# ====================================================================================================================================
class GroupOperationError(ContainerLayoutError):
    """A refused Group operation; ``code`` is the stable R4 refusal code (nothing was changed — the caller's transaction rolls back)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


GROUP_AXES = ("horizontal", "vertical")
GROUP_SPLIT_COUNTS = (2, 3)


def even_spans(count: int) -> list[int]:
    """``count`` integer spans of the 12-unit grid that sum to 12 and differ by at most one unit (6,6 · 4,4,4 · 3,3,3,3 · 3,3,2,2,2 · 2×6)."""
    base, extra = divmod(GRID_UNITS, count)
    return [base + (1 if index < extra else 0) for index in range(count)]


def scale_spans(weights: list[float], *, floor: int = GROUP_MIN_SPAN, total: int = GRID_UNITS) -> list[int]:
    """Proportionally rescale ``weights`` to integer spans that sum to ``total`` with none below ``floor`` (largest-remainder method)."""
    count = len(weights)
    if count == 0:
        return []
    if count * floor > total:
        floor = max(1, total // count)
    weight_sum = float(sum(weights)) or float(count)
    raw = [max(float(w), 0.0) * total / weight_sum for w in weights]
    spans = [max(floor, int(value)) for value in raw]
    while sum(spans) > total:
        index = max(range(count), key=lambda i: (spans[i] - floor, spans[i]))
        if spans[index] <= floor:
            break
        spans[index] -= 1
    remainders = sorted(range(count), key=lambda i: raw[i] - int(raw[i]), reverse=True)
    position = 0
    while sum(spans) < total:
        spans[remainders[position % count]] += 1
        position += 1
    return spans


def _spans_layout_key(spans: list[int], axis: str) -> str:
    return layout_key_for_spans(spans) if axis == "horizontal" else "custom"


def _group_settings(container: StorefrontContainer, *, axis: str | None = None, group: bool = True) -> dict:
    settings = dict(container.settings or {})
    if group:
        settings["group"] = True
    if axis == "vertical":
        settings["axis"] = "vertical"
    elif axis == "horizontal":
        settings.pop("axis", None)
    return settings


def _refuse_if_locked(container: StorefrontContainer) -> None:
    node = container
    for _ in range(MAX_GROUP_DEPTH + 3):
        if node.is_locked:
            raise GroupOperationError("container_locked", "این چیدمان قفل است — ابتدا قفل آن را باز کنید")
        if node.parent_cell_id is None:
            return
        node = StorefrontContainer.all_objects.get(pk=node.parent_cell.container_id)


def _lock_cell(cell_id: int) -> StorefrontCell:
    try:
        return StorefrontCell.objects.select_for_update().select_related("container", "container__parent_cell").get(pk=cell_id)
    except StorefrontCell.DoesNotExist:
        raise GroupOperationError("cell_not_found", "این خانه پیدا نشد") from None


def _lock_container(container_id: int) -> StorefrontContainer:
    try:
        return StorefrontContainer.all_objects.select_for_update().select_related("parent_cell").get(pk=container_id)
    except StorefrontContainer.DoesNotExist:
        raise GroupOperationError("container_not_found", "این گروه پیدا نشد") from None


def _page_cell_budget(container: StorefrontContainer, extra: int) -> None:
    if StorefrontCell.objects.filter(container__page_id=container.page_id).count() + extra > MAX_PAGE_CELLS:
        raise GroupOperationError("page_cell_limit", f"تعداد خانه‌های یک صفحه حداکثر {MAX_PAGE_CELLS} است")


@transaction.atomic
def split_cell(cell: StorefrontCell, *, axis: str, count: int) -> StorefrontContainer:
    """Split ONE Cell into ``count`` (2 or 3) independent Cells side by side (``horizontal``) or one below the other (``vertical``).

    · the Cell's own Container has only this Cell -> the Container itself becomes the Group (no extra level is created);
    · the Cell hosts a nested Group -> that Group is re-laid out (``set_group_layout``);
    · otherwise a new nested Group is created inside the Cell and the Cell's Blocks move, in order, into its FIRST Cell.
    Returns the Container that now holds the new Cells. Nothing is ever deleted; a locked Block / Container refuses the whole operation."""
    if axis not in GROUP_AXES:
        raise GroupOperationError("invalid_axis", "جهت تقسیم نامعتبر است")
    if count not in GROUP_SPLIT_COUNTS:
        raise GroupOperationError("invalid_split_count", "تقسیم فقط به دو یا سه قسمت ممکن است")
    cell = _lock_cell(cell.pk)
    container = _lock_container(cell.container_id)
    _refuse_if_locked(container)

    hosted = child_container(cell)
    if hosted is not None:
        return set_group_layout(hosted, axis=axis, count=count)

    blocks = get_cell_blocks(cell)
    if any(block.is_locked for block in blocks):
        raise GroupOperationError("block_locked", "یکی از بخش‌های این خانه قفل است — ابتدا قفل آن را باز کنید")

    spans = even_spans(count)
    if StorefrontCell.objects.filter(container=container).count() == 1:
        _page_cell_budget(container, count - 1)
        cell.span = spans[0]
        cell.save(update_fields=["span", "updated_at"])
        StorefrontCell.objects.bulk_create([
            StorefrontCell(container=container, order=index, span=spans[index]) for index in range(1, count)
        ])
        container.layout_key = _spans_layout_key(spans, axis)
        container.settings = _group_settings(container, axis=axis)
        container.save(update_fields=["layout_key", "settings", "updated_at"])
        validate_container(container)
        return container

    if container_depth(container) + 1 > MAX_GROUP_DEPTH:
        raise GroupOperationError("group_depth_limit", f"عمق گروه‌های تودرتو حداکثر {MAX_GROUP_DEPTH} سطح است")
    _page_cell_budget(container, count)
    group = StorefrontContainer.objects.create(
        page=container.page, parent_cell=cell, order=0, layout_key=_spans_layout_key(spans, axis),
        settings=_group_settings(StorefrontContainer(settings={}), axis=axis),
    )
    StorefrontCell.objects.bulk_create([StorefrontCell(container=group, order=index, span=spans[index]) for index in range(count)])
    first = group.cells.order_by("order", "id").first()
    for block in blocks:
        move_block(block, first)
    validate_container(group)
    return group


@transaction.atomic
def set_group_layout(container: StorefrontContainer, *, axis: str, count: int) -> StorefrontContainer:
    """Re-lay out an existing Group: a new axis and/or ``count`` Cells (spans reset to even). Growing adds empty Cells; shrinking merges the
    removed Cells' Blocks, in order, into the last surviving Cell — and refuses when a removed (or the surviving) Cell hosts a nested Group,
    because that content must be moved or deleted explicitly rather than guessed at."""
    if axis not in GROUP_AXES:
        raise GroupOperationError("invalid_axis", "جهت تقسیم نامعتبر است")
    if not 1 <= count <= MAX_GROUP_CELLS:
        raise GroupOperationError("invalid_split_count", f"تعداد خانه‌های گروه باید بین ۱ تا {MAX_GROUP_CELLS} باشد")
    container = _lock_container(container.pk)
    _refuse_if_locked(container)
    cells = list(StorefrontCell.objects.select_for_update().filter(container=container).order_by("order", "id"))
    current = len(cells)
    if count > current:
        _page_cell_budget(container, count - current)
        StorefrontCell.objects.bulk_create([StorefrontCell(container=container, order=index, span=GRID_UNITS) for index in range(current, count)])
    elif count < current:
        survivors, trailing = cells[:count], cells[count:]
        last = survivors[-1]
        if child_container(last) is not None or any(child_container(cell) is not None for cell in trailing):
            raise GroupOperationError("group_has_children", "برای کم‌کردن خانه‌ها، ابتدا گروه‌های داخل خانه‌های حذفی را جابه‌جا یا حذف کنید")
        merged = list(get_cell_blocks(last))
        for cell in trailing:
            merged.extend(get_cell_blocks(cell))
        if any(block.is_locked for block in merged):
            raise GroupOperationError("block_locked", "یکی از بخش‌های این خانه‌ها قفل است — ابتدا قفل آن را باز کنید")
        for block in merged:
            if block.cell_id != last.pk:
                move_block(block, last)
        StorefrontCell.objects.filter(pk__in=[cell.pk for cell in trailing]).delete()
    cells = list(StorefrontCell.objects.filter(container=container).order_by("order", "id"))
    spans = even_spans(len(cells))
    for index, (cell, span) in enumerate(zip(cells, spans)):
        cell.order, cell.span = index, span
    StorefrontCell.objects.bulk_update(cells, ["order", "span"])
    container.layout_key = _spans_layout_key(spans, axis)
    container.settings = _group_settings(container, axis=axis)
    container.save(update_fields=["layout_key", "settings", "updated_at"])
    validate_container(container)
    return container


@transaction.atomic
def add_group_cell(container: StorefrontContainer) -> StorefrontCell:
    """Add one empty Cell to a Group; the others keep their proportions (rescaled to make room)."""
    container = _lock_container(container.pk)
    _refuse_if_locked(container)
    cells = list(StorefrontCell.objects.select_for_update().filter(container=container).order_by("order", "id"))
    if len(cells) >= MAX_GROUP_CELLS:
        raise GroupOperationError("cell_limit", f"هر گروه حداکثر {MAX_GROUP_CELLS} خانه دارد؛ برای بیشتر، یکی از خانه‌ها را دوباره تقسیم کنید")
    _page_cell_budget(container, 1)
    weights = [float(cell.span) for cell in cells] + [sum(cell.span for cell in cells) / len(cells)]
    spans = scale_spans(weights)
    new_cell = StorefrontCell.objects.create(container=container, order=len(cells), span=spans[-1])
    for cell, span in zip(cells, spans):
        cell.span = span
    StorefrontCell.objects.bulk_update(cells, ["span"])
    axis = (container.settings or {}).get("axis", "horizontal")
    container.layout_key = _spans_layout_key(spans, axis)
    container.settings = _group_settings(container)
    container.save(update_fields=["layout_key", "settings", "updated_at"])
    validate_container(container)
    return new_cell


def _hoist_single_cell_group(container: StorefrontContainer) -> None:
    """A nested Group left with ONE Cell is just a wrapper: its content moves up into the parent Cell and the Group disappears."""
    if container.parent_cell_id is None:
        return
    cells = list(StorefrontCell.objects.filter(container=container).order_by("order", "id"))
    if len(cells) != 1:
        return
    only, parent = cells[0], StorefrontCell.objects.select_for_update().get(pk=container.parent_cell_id)
    inner = child_container(only)
    blocks = [] if inner is not None else list(get_cell_blocks(only))
    # detach the wrapper first: while it still hangs in ``parent`` that Cell «hosts a Group» and may not receive Blocks directly
    StorefrontContainer.all_objects.filter(pk=container.pk).update(parent_cell=None)
    if inner is not None:
        StorefrontContainer.all_objects.filter(pk=inner.pk).update(parent_cell=parent)
    for block in blocks:
        move_block(block, parent)
    StorefrontContainer.all_objects.filter(pk=container.pk).delete()


@transaction.atomic
def remove_group_cell(cell: StorefrontCell) -> None:
    """Remove one Cell of a Group (its Blocks / nested Groups must already be gone — the caller deletes content explicitly); the others
    absorb the width. A nested Group left with a single Cell dissolves into its parent."""
    cell = _lock_cell(cell.pk)
    container = _lock_container(cell.container_id)
    _refuse_if_locked(container)
    cells = list(StorefrontCell.objects.select_for_update().filter(container=container).order_by("order", "id"))
    if len(cells) < 2:
        raise GroupOperationError("last_cell", "آخرین خانهٔ یک گروه حذف نمی‌شود؛ خودِ گروه را حذف کنید")
    if get_cell_blocks(cell) or child_container(cell) is not None:
        raise GroupOperationError("cell_not_empty", "خانهٔ دارای محتوا مستقیماً حذف نمی‌شود")
    remaining = [c for c in cells if c.pk != cell.pk]
    cell.delete()
    spans = scale_spans([float(c.span) for c in remaining])
    for index, (c, span) in enumerate(zip(remaining, spans)):
        c.order, c.span = index, span
    StorefrontCell.objects.bulk_update(remaining, ["order", "span"])
    axis = (container.settings or {}).get("axis", "horizontal")
    container.layout_key = _spans_layout_key(spans, axis)
    container.save(update_fields=["layout_key", "updated_at"])
    if len(remaining) == 1 and container.parent_cell_id is not None:
        _hoist_single_cell_group(container)
    else:
        validate_container(container)


@transaction.atomic
def move_group_cell(cell: StorefrontCell, direction: str) -> None:
    """Swap a Cell with its neighbour inside its Container (``up``/``left`` = earlier, ``down``/``right`` = later). A Cell's span travels with it."""
    if direction not in ("up", "down"):
        raise GroupOperationError("invalid_direction", "جهت جابه‌جایی نامعتبر است")
    cell = _lock_cell(cell.pk)
    container = _lock_container(cell.container_id)
    _refuse_if_locked(container)
    cells = list(StorefrontCell.objects.select_for_update().filter(container=container).order_by("order", "id"))
    index = next(i for i, c in enumerate(cells) if c.pk == cell.pk)
    other = index - 1 if direction == "up" else index + 1
    if not 0 <= other < len(cells):
        raise GroupOperationError("move_boundary", "این خانه در همین جایگاه پایان مسیر خود است")
    cells[index], cells[other] = cells[other], cells[index]
    for position, c in enumerate(cells):          # ``Cell.order`` carries no uniqueness constraint (unlike a Block's ``cell_order``)
        c.order = position
    StorefrontCell.objects.bulk_update(cells, ["order"])


@transaction.atomic
def move_top_level_container(container: StorefrontContainer, direction: str) -> None:
    """Swap a page ROW with its neighbour (``up``/``down``)."""
    if direction not in ("up", "down"):
        raise GroupOperationError("invalid_direction", "جهت جابه‌جایی نامعتبر است")
    container = _lock_container(container.pk)
    if container.parent_cell_id is not None:
        raise GroupOperationError("not_top_level", "فقط ردیف‌های صفحه با این عملیات جابه‌جا می‌شوند")
    _refuse_if_locked(container)
    rows = list(StorefrontContainer.objects.select_for_update().filter(page=container.page).order_by("order", "id"))
    index = next(i for i, c in enumerate(rows) if c.pk == container.pk)
    other = index - 1 if direction == "up" else index + 1
    if not 0 <= other < len(rows):
        raise GroupOperationError("move_boundary", "این ردیف در همین جایگاه پایان مسیر خود است")
    rows[index], rows[other] = rows[other], rows[index]
    for position, row in enumerate(rows):
        row.order = position
    StorefrontContainer.objects.bulk_update(rows, ["order"])
