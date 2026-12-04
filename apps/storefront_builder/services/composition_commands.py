"""Transform a versioned composition inside an R4 mutation transaction."""
import hashlib
import json
from copy import deepcopy
from datetime import timedelta
from uuid import UUID, uuid4

from django.conf import settings
from django.utils import timezone

from apps.content.models import MediaAsset

from ..composition_schema import (
    BREAKPOINTS,
    LEAF_TYPES,
    STRUCTURE_TYPES,
    MAX_BYTES,
    SCHEMA_VERSION,
    TRACK_TOTAL,
    CompositionError,
    validate_composition,
)


def _new_id():
    return str(uuid4())


def _empty_cell():
    return {"type": "cell", "children": []}


def _equal_tracks(cells, axis):
    base, remainder = divmod(TRACK_TOTAL, len(cells))
    return {
        "axis": axis,
        **({"row_sizing": "content"} if axis == "block" else {}),
        "tracks": [
            {"cell": cell, "weight": base + (index < remainder)}
            for index, cell in enumerate(cells)
        ],
    }


def _fail(path, code):
    raise CompositionError(path, code)


def _region(document, command):
    target = command.get("region_id")
    if not isinstance(target, str) or target not in document["regions"]:
        _fail("region_id", "unknown_target")
    return document["regions"][target]


def _target(nodes, node_id, expected=None):
    if not isinstance(node_id, str) or node_id not in nodes:
        _fail("node_id", "unknown_target")
    node = nodes[node_id]
    if expected and node["type"] != expected:
        _fail("node_id", "invalid_target_type")
    return node


def _index(children, anchor):
    if anchor is None:
        return len(children)
    if anchor not in children:
        _fail("before_id", "invalid_anchor")
    return children.index(anchor)


def _create(document, command):
    region_id, root, cell = _new_id(), _new_id(), _new_id()
    document["regions"][region_id] = {
        "placement": command.get("placement", "unplaced"),
        "root": root,
        "nodes": {
            root: {
                "type": "container",
                "children": [cell],
                "layout": _equal_tracks([cell], "inline"),
            },
            cell: _empty_cell(),
        },
    }


def _split(region, command):
    nodes = region["nodes"]
    cell_id = command.get("cell_id")
    cell = _target(nodes, cell_id, "cell")
    count, axis = command.get("count"), command.get("axis")
    if type(count) is not int or count not in (2, 3, 4) or axis not in ("inline", "block"):
        _fail("split", "invalid_split")
    root = nodes[region["root"]]
    if root["children"] == [cell_id]:
        container = root
        old_ids = [cell_id]
    else:
        new_id = _new_id()
        first_id = _new_id()
        nodes[first_id] = {"type": "cell", "children": cell["children"]}
        cell["children"] = [new_id]
        container = nodes[new_id] = {"type": "container"}
        old_ids = [first_id]
    children = list(old_ids)
    for _ in range(count - len(children)):
        new_id = _new_id()
        children.append(new_id)
        nodes[new_id] = _empty_cell()
    container["children"] = children
    container["layout"] = _equal_tracks(children, axis)
    for patch in container.get("overrides", {}).values():
        if "layout" in patch:
            layout = patch["layout"]
            resized = _equal_tracks(children, layout["axis"])
            if "row_sizing" in layout:
                resized["row_sizing"] = layout["row_sizing"]
            patch["layout"] = resized


def _relayout(region, command):
    container = _target(region["nodes"], command.get("container_id"), "container")
    axis, count = command.get("axis"), command.get("count")
    if type(count) is not int or count not in (2, 3, 4) or axis not in ("inline", "block"):
        _fail("layout", "invalid_split")
    children = container["children"]
    if count < len(children):
        _fail("layout", "would_remove_cells")
    while len(children) < count:
        _add_cell(region, command)
    container["layout"] = _equal_tracks(children, axis)



def _add_cell(region, command):
    nodes = region["nodes"]
    container = _target(nodes, command.get("container_id"), "container")
    children = container["children"]
    if len(children) >= 4:
        _fail("container_id", "track_limit")
    cell_id = _new_id()
    nodes[cell_id] = _empty_cell()
    children.append(cell_id)
    layouts = [container["layout"]]
    layouts.extend(patch["layout"] for patch in container.get("overrides", {}).values() if "layout" in patch)
    for layout in layouts:
        new_weight = TRACK_TOTAL // len(children)
        available = TRACK_TOTAL - new_weight
        tracks = layout["tracks"]
        weights = [max(1, item["weight"] * available // TRACK_TOTAL) for item in tracks]
        largest = max(range(len(weights)), key=weights.__getitem__)
        weights[largest] += available - sum(weights)
        for track, weight in zip(tracks, weights):
            track["weight"] = weight
        tracks.append({"cell": cell_id, "weight": new_weight})


def _duplicate(region, command):
    nodes = region["nodes"]
    node_id = command.get("node_id")
    node = _target(nodes, node_id)
    if node["type"] == "cell" or node_id == region["root"]:
        _fail("node_id", "invalid_target_type")

    def copy_branch(source_id):
        copy_id = _new_id()
        node_copy = deepcopy(nodes[source_id])
        if "children" in node_copy:
            mapping = {child: copy_branch(child) for child in node_copy["children"]}
            node_copy["children"] = list(mapping.values())
            layouts = [node_copy.get("layout")]
            layouts.extend(patch.get("layout") for patch in node_copy.get("overrides", {}).values())
            for layout in filter(None, layouts):
                for track in layout["tracks"]:
                    track["cell"] = mapping[track["cell"]]
        nodes[copy_id] = node_copy
        return copy_id

    children = next(item["children"] for item in nodes.values() if node_id in item.get("children", ()))
    children.insert(children.index(node_id) + 1, copy_branch(node_id))



def _layout_for_edit(node, breakpoint):
    if breakpoint == "base":
        return node["layout"]
    if breakpoint not in BREAKPOINTS:
        _fail("breakpoint", "invalid_breakpoint")
    patch = node.setdefault("overrides", {}).setdefault(breakpoint, {})
    if "layout" not in patch:
        patch["layout"] = deepcopy(node["layout"])
    return patch["layout"]


def _resize(region, command):
    container = _target(region["nodes"], command.get("container_id"), "container")
    children = container["children"]
    leading, trailing = command.get("leading_cell"), command.get("trailing_cell")
    if leading not in children or trailing not in children:
        _fail("boundary", "unknown_target")
    index = children.index(leading)
    if index + 1 >= len(children) or children[index + 1] != trailing:
        _fail("boundary", "nonadjacent_tracks")
    weight = command.get("leading_weight")
    breakpoint = command.get("breakpoint", "base")
    if not isinstance(breakpoint, str):
        _fail("breakpoint", "invalid_breakpoint")
    layout = _layout_for_edit(container, breakpoint)
    if layout["axis"] == "block":
        layout["row_sizing"] = "proportional"
    tracks = layout["tracks"]
    total = tracks[index]["weight"] + tracks[index + 1]["weight"]
    if type(weight) is not int or not 1 <= weight < total:
        _fail("leading_weight", "invalid_weight")
    tracks[index]["weight"] = weight
    tracks[index + 1]["weight"] = total - weight


def _insert(region, command):
    nodes = region["nodes"]
    children = _target(nodes, command.get("parent_cell_id"), "cell")["children"]
    kind = command.get("element_type")
    if not isinstance(kind, str) or kind not in LEAF_TYPES | STRUCTURE_TYPES | {"container"}:
        _fail("element_type", "invalid_element_type")
    index = _index(children, command.get("before_id"))
    node_id = _new_id()
    if kind == "container" or kind in STRUCTURE_TYPES:
        new_cell = _new_id()
        nodes[new_cell] = _empty_cell()
        nodes[node_id] = {"type": "container", "children": [new_cell], "layout": _equal_tracks([new_cell], "inline")}
        if kind in STRUCTURE_TYPES:
            nodes[node_id]["structure"] = kind
    else:
        nodes[node_id] = {"type": kind, "props": command.get("props")}
        if kind == "spacer":
            nodes[node_id]["style"] = {"height": {"mode": "fixed", "px": 16}}
        elif kind == "shape":
            nodes[node_id]["style"] = {
                "background": "#AEBFB7",
                "width": {"mode": "fixed", "px": 24},
                "height": {"mode": "fixed", "px": 24},
            }
        elif kind == "heading":
            nodes[node_id]["style"] = {"font_size_px": 24, "font_weight": 700}
    children.insert(index, node_id)


def _move(region, command):
    nodes = region["nodes"]
    node_id = command.get("node_id")
    node = _target(nodes, node_id)
    if node["type"] == "cell" or node_id == region["root"]:
        _fail("node_id", "invalid_target_type")
    destination = _target(nodes, command.get("parent_cell_id"), "cell")["children"]
    anchor = command.get("before_id")
    if anchor == node_id:
        if node_id in destination:
            return
        _fail("before_id", "invalid_anchor")
    for parent in nodes.values():
        children = parent.get("children", [])
        if node_id in children:
            children.remove(node_id)
            break
    destination.insert(_index(destination, anchor), node_id)


def _update(region, command):
    node = _target(region["nodes"], command.get("node_id"))
    breakpoint = command.get("breakpoint", "base")
    if breakpoint != "base" and (not isinstance(breakpoint, str) or breakpoint not in BREAKPOINTS):
        _fail("breakpoint", "invalid_breakpoint")
    if "props" in command:
        if breakpoint != "base":
            _fail("props", "base_only")
        node["props"] = command["props"]
    if "style" in command:
        target = node if breakpoint == "base" else node.setdefault("overrides", {}).setdefault(breakpoint, {})
        if command["style"] is None:
            target.pop("style", None)
        else:
            target["style"] = command["style"]
    if "axis" in command or "row_sizing" in command:
        if node["type"] != "container":
            _fail("axis", "invalid_target_type")
        layout = _layout_for_edit(node, breakpoint)
        if "axis" in command:
            layout["axis"] = command["axis"]
        if "row_sizing" in command:
            if command["row_sizing"] is None:
                layout.pop("row_sizing", None)
            else:
                layout["row_sizing"] = command["row_sizing"]


def _place(region, command):
    region["placement"] = command.get("placement")


def _remove(region, command):
    nodes = region["nodes"]
    node_id = command.get("node_id")
    node = _target(nodes, node_id)
    if node["type"] == "cell" or node_id == region["root"]:
        _fail("node_id", "invalid_target_type")
    if node.get("children") and command.get("confirm_subtree") is not True:
        _fail("node_id", "confirmation_required")
    for parent in nodes.values():
        children = parent.get("children", [])
        if node_id in children:
            children.remove(node_id)
            break
    pending = [node_id]
    while pending:
        pending.extend(nodes.pop(pending.pop()).get("children", ()))


_OPERATIONS = {
    "composition.split": _split,
    "composition.add_cell": _add_cell,
    "composition.layout": _relayout,
    "composition.duplicate": _duplicate,
    "composition.resize": _resize,
    "composition.insert": _insert,
    "composition.move": _move,
    "composition.update": _update,
    "composition.place": _place,
    "composition.remove": _remove,
}


def _scoped_asset_ids(*, store, document):
    ids = set()
    for region in document["regions"].values():
        for node in region["nodes"].values():
            props = node.get("props")
            if node["type"] == "image" and isinstance(props, dict):
                asset_id = props.get("asset_id")
                if type(asset_id) is int and 1 <= asset_id <= 2**63 - 1:
                    ids.add(asset_id)
    if not ids:
        return set()
    return set(MediaAsset.objects.filter(store=store, pk__in=ids).values_list("pk", flat=True))


def apply_command(*, draft, store, mutation):
    """Update only the locked draft. Revision, receipts and history belong to R4."""
    if draft.layout.store_id != store.pk:
        _fail("draft_id", "unknown_target")
    document = deepcopy(draft.composition) or {"schema_version": SCHEMA_VERSION, "regions": {}}
    validate_composition(document, asset_ids=_scoped_asset_ids(store=store, document=document))
    command_type = mutation["type"]
    if command_type == "composition.create":
        _create(document, mutation)
    elif command_type == "composition.remove_region":
        _region(document, mutation)
        if mutation.get("confirm_subtree") is not True:
            _fail("region_id", "confirmation_required")
        del document["regions"][mutation["region_id"]]
    elif command_type in _OPERATIONS:
        _OPERATIONS[command_type](_region(document, mutation), mutation)
    else:
        _fail("type", "unknown_mutation_type")
    validate_composition(document, asset_ids=_scoped_asset_ids(store=store, document=document))
    if not document["regions"]:
        document = {}
    if document != draft.composition:
        draft.composition = document
        draft.save(update_fields=["composition"])


def apply_r4_mutation(*, store, actor, base_revision, mutation):
    """Run under apply_mutation's transaction and lock the active version identity."""
    from ..models import StorefrontCompositionReceipt
    from . import edit_history_service, r4_mutation_service as r4

    if not settings.RASTISI_R4_COMPOSITION_ENABLED:
        raise r4.R4MutationError("unknown_mutation_type")
    try:
        operation = UUID(mutation.get("operation_id", ""))
        draft_id = mutation["draft_id"]
        if type(draft_id) is not int or draft_id < 1:
            raise ValueError
        normalized = json.dumps(
            {"base_revision": base_revision, "mutation": mutation},
            sort_keys=True, separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")
        if len(normalized) > MAX_BYTES:
            raise ValueError
    except (AttributeError, KeyError, ValueError, TypeError, RecursionError):
        raise r4.R4MutationError("invalid_composition_command") from None
    digest = hashlib.sha256(normalized).hexdigest()
    draft = r4._lock_active_draft(store=store, base_revision=None, expected_draft_id=draft_id)
    receipts = StorefrontCompositionReceipt.objects.filter(draft=draft)
    cutoff = timezone.now() - timedelta(hours=24)
    receipt = receipts.filter(actor=actor, operation_id=operation, created_at__gte=cutoff).first()
    if receipt is not None:
        if receipt.request_digest != digest:
            raise r4.R4MutationError("operation_id_conflict")
        return receipt.revision
    if draft.edit_revision != base_revision:
        raise r4.R4StaleRevision(draft.edit_revision, current_draft_id=draft.pk)

    before = edit_history_service.snapshot_draft(draft)
    try:
        apply_command(draft=draft, store=store, mutation=mutation)
    except CompositionError as exc:
        raise r4.R4MutationError(exc.code, payload={"path": exc.path}) from None
    edit_history_service.record_change(
        draft=draft, actor=actor, action_label="ویرایش ترکیب عناصر", before_state=before,
    )
    receipts.filter(created_at__lt=cutoff).delete()
    receipts.create(draft=draft, actor=actor, operation_id=operation, request_digest=digest, revision=draft.edit_revision)
    overflow_ids = list(receipts.order_by("-created_at", "-pk").values_list("pk", flat=True)[1024:])
    receipts.filter(pk__in=overflow_ids).delete()
    return draft.edit_revision


def validate_publish(*, draft, store):
    from . import r4_mutation_service as r4

    document = draft.composition
    try:
        validate_composition(document, asset_ids=_scoped_asset_ids(store=store, document=document))
        if any(region["placement"] == "unplaced" for region in document["regions"].values()):
            _fail("placement", "composition_unplaced")
    except CompositionError as exc:
        raise r4.R4MutationError(exc.code, payload={"path": exc.path}) from None
