"""Transform a versioned composition inside an R4 mutation transaction."""
import hashlib
import json
from copy import deepcopy
from datetime import timedelta
from urllib.parse import unquote, urlsplit, urlunsplit
from uuid import UUID, uuid4

from django.conf import settings
from django.utils import timezone

from apps.content.models import MediaAsset

from ..composition_schema import (
    BREAKPOINTS,
    LEAF_TYPES,
    PAGE_PATH,
    PRODUCT_ELEMENTS,
    STRUCTURE_TYPES,
    MAX_BYTES,
    MAX_TRACKS,
    SCHEMA_VERSION,
    TRACK_TOTAL,
    CompositionError,
    is_section_placement,
    page_placement,
    parse_section_placement,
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
    region = {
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
    if command.get("order") is not None:
        region["order"] = command["order"]
    document["regions"][region_id] = region


def _clear_shared_region(document, mutation):
    placement = mutation.get("placement")
    if placement not in ("shared_header", "shared_footer"):
        _fail("placement", "invalid_shared_region")
    if mutation.get("confirm_subtree") is not True:
        _fail("placement", "confirmation_required")
    region = next((region for region in document["regions"].values() if region["placement"] == placement), None)
    if region is None:
        _create(document, mutation)
        return
    _check_layer_locks(region, {"type": "composition.remove_region"})
    root = region["root"]
    nodes = region["nodes"]
    keep = {root: nodes[root]}
    for cell in nodes[root]["children"]:
        keep[cell] = {**nodes[cell], "children": []}
    region["nodes"] = keep


def _new_page_path(document, path):
    from ..composition_page_views import validate_public_page_routes

    if not isinstance(path, str) or len(path) > 128 or not PAGE_PATH.fullmatch(path):
        _fail("path", "invalid_page_path")
    if path == "/" or path in document.get("pages", {}):
        _fail("path", "page_path_in_use")
    validate_public_page_routes({"pages": {path: {}}})
    return path


def _page_links(document, path):
    for group in (*document["regions"].values(), *document.get("library", {}).values()):
        for node_id, node in group["nodes"].items():
            link = node.get("props", {}).get("link")
            if link and link["kind"] == "internal_path" and unquote(urlsplit(link["value"]).path) == path:
                yield group, node_id, link


def _edit_page(document, command):
    pages = document.setdefault("pages", {})
    operation = command["type"]
    path = command.get("path")
    if operation == "composition.page_create":
        path = _new_page_path(document, path)
        pages[path] = {"name": command.get("name"), "header": "shared", "footer": "shared"}
        _create(document, {"placement": page_placement(path, "body")})
        return
    if not isinstance(path, str) or path not in pages:
        _fail("path", "unknown_page")
    page = pages[path]
    regions = document["regions"]
    page_regions = {
        key: region for key, region in regions.items()
        if region["placement"] in {page_placement(path, slot) for slot in ("body", "header", "footer")}
    }
    if operation == "composition.page_remove":
        if path == "/":
            _fail("path", "home_page_required")
        if command.get("confirm_subtree") is not True:
            _fail("path", "confirmation_required")
        for key, region in page_regions.items():
            _check_layer_locks(region, {"type": "composition.remove_region"})
            del regions[key]
        if next(_page_links(document, path), None):
            _fail("path", "page_referenced")
        del pages[path]
        if not pages:
            del document["pages"]
        return
    if operation == "composition.page_update":
        if "name" in command:
            page["name"] = command["name"]
        if "page_mode" in command:
            if command["page_mode"] is None:
                page.pop("page_mode", None)
            else:
                page["page_mode"] = command["page_mode"]
        if "configurable" in command:
            if command["configurable"] in (None, {}):
                page.pop("configurable", None)
            else:
                page["configurable"] = command["configurable"]
        new_path = command.get("new_path", path)
        if new_path == path:
            return
        if path == "/":
            _fail("path", "home_page_required")
        new_path = _new_page_path(document, new_path)
        page.pop("native_listing", None)
        document["pages"] = {
            new_path if key == path else key: value for key, value in pages.items()
        }
        for region in page_regions.values():
            slot = region["placement"].rsplit(":", 1)[1]
            region["placement"] = page_placement(new_path, slot)
        for group, node_id, link in _page_links(document, path):
            _check_layer_locks(group, {"type": "composition.update", "node_id": node_id})
            link["value"] = urlunsplit(urlsplit(link["value"])._replace(path=new_path))
        return
    slot, mode = command.get("slot"), command.get("mode")
    if slot not in ("header", "footer") or mode not in ("shared", "override", "hidden"):
        _fail("mode", "invalid_page_region")
    placement = page_placement(path, slot)
    if mode == "override" and not any(region["placement"] == placement for region in page_regions.values()):
        shared = next((region for region in regions.values() if region["placement"] == f"shared_{slot}"), None)
        if shared is None:
            _create(document, {"placement": placement})
        else:
            nodes = {}
            root = _copy_branch(shared["nodes"], shared["root"], nodes)
            regions[_new_id()] = {"placement": placement, "root": root, "nodes": nodes}
    page[slot] = mode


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
        nodes = region["nodes"]
        destination = nodes[children[count - 1]]["children"]
        for cell_id in children[count:]:
            cell_children = nodes[cell_id]["children"]
            destination.extend(cell_children)
            cell_children.clear()
            _remove_empty_cell(region, {**command, "cell_id": cell_id})
    while len(children) < count:
        _add_cell(region, command)
    container["layout"] = _equal_tracks(children, axis)



def _add_cell(region, command):
    nodes = region["nodes"]
    container = _target(nodes, command.get("container_id"), "container")
    children = container["children"]
    if len(children) >= MAX_TRACKS:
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


def _remove_empty_cell(region, command):
    nodes = region["nodes"]
    container = _target(nodes, command.get("container_id"), "container")
    cell_id = command.get("cell_id")
    cell = _target(nodes, cell_id, "cell")
    children = container["children"]
    if cell_id not in children or len(children) == 1 or cell["children"]:
        _fail("cell_id", "not_removable_cell")
    index = children.index(cell_id)
    children.pop(index)
    del nodes[cell_id]
    layouts = [container["layout"]]
    layouts.extend(patch["layout"] for patch in container.get("overrides", {}).values() if "layout" in patch)
    for layout in layouts:
        tracks = layout["tracks"]
        removed = tracks.pop(index)
        total = TRACK_TOTAL - removed["weight"]
        allocated = 0
        covered = 0
        for track in tracks:
            covered += track["weight"]
            boundary = covered * TRACK_TOTAL // total
            track["weight"] = boundary - allocated
            allocated = boundary


def _equalize_tracks(region, command):
    container = _target(region["nodes"], command.get("container_id"), "container")
    mode = command.get("breakpoint", "base")
    if mode != "base" and (not isinstance(mode, str) or mode not in BREAKPOINTS):
        _fail("breakpoint", "invalid_breakpoint")
    layout = _layout_for_edit(container, mode)
    layout["tracks"] = _equal_tracks(container["children"], layout["axis"])["tracks"]


def _copy_branch(source, source_id, destination):
    copy_id = _new_id()
    node = deepcopy(source[source_id])
    if "children" in node:
        mapping = {child: _copy_branch(source, child, destination) for child in node["children"]}
        node["children"] = list(mapping.values())
        layouts = [node.get("layout")]
        layouts.extend(patch.get("layout") for patch in node.get("overrides", {}).values())
        for layout in filter(None, layouts):
            for track in layout["tracks"]:
                track["cell"] = mapping[track["cell"]]
    destination[copy_id] = node
    return copy_id


def _duplicate(region, command):
    nodes = region["nodes"]
    node_id = command.get("node_id")
    node = _target(nodes, node_id)
    if node["type"] == "cell" or node_id == region["root"]:
        _fail("node_id", "invalid_target_type")
    children = next(item["children"] for item in nodes.values() if node_id in item.get("children", ()))
    children.insert(children.index(node_id) + 1, _copy_branch(nodes, node_id, nodes))


def _save_library_item(document, region, command):
    node_id = command.get("node_id")
    node = _target(region["nodes"], node_id)
    if node["type"] == "cell":
        _fail("node_id", "invalid_target_type")
    nodes = {}
    root = _copy_branch(region["nodes"], node_id, nodes)
    document.setdefault("library", {})[_new_id()] = {
        "kind": command.get("kind"), "name": command.get("name"), "root": root, "nodes": nodes,
    }


def _set_product_binding(node, command):
    if "product_id" in command:
        if command["product_id"] is None:
            node.pop("product_id", None)
        else:
            node["product_id"] = command["product_id"]
    if "product_slot" in command:
        if command["product_slot"] is None:
            node.pop("product_slot", None)
        else:
            node["product_slot"] = command["product_slot"]


def _insert_library_item(document, region, command):
    item_id = command.get("item_id")
    item = document.get("library", {}).get(item_id) if isinstance(item_id, str) else None
    if item is None:
        _fail("item_id", "unknown_target")
    nodes = region["nodes"]
    cell = _target(nodes, command.get("parent_cell_id"), "cell")
    instance = _copy_branch(item["nodes"], item["root"], nodes)
    if item["kind"] == "component":
        nodes[instance]["component_source_id"] = item_id
    _set_product_binding(nodes[instance], command)
    cell["children"].append(instance)


def _layout_for_edit(node, breakpoint):
    if breakpoint == "base":
        return node["layout"]
    if breakpoint not in BREAKPOINTS:
        _fail("breakpoint", "invalid_breakpoint")
    patch = node.setdefault("overrides", {}).setdefault(breakpoint, {})
    if "layout" not in patch:
        patch["layout"] = deepcopy(node["layout"])
    return patch["layout"]


def _has_inherited_grid_columns(container, breakpoint):
    if breakpoint == "base":
        return False
    ancestors = ("base",) if breakpoint == "tablet" else ("base", "tablet")
    for mode in ancestors:
        st = container.get("style") if mode == "base" else container.get("overrides", {}).get(mode, {}).get("style")
        if isinstance(st, dict) and ("grid_columns" in st or "grid_tracks" in st):
            return True
    return False


def _reconcile_inline_track_style(container, breakpoint, tracks):
    if breakpoint == "base":
        style_target = container.get("style")
        if isinstance(style_target, dict):
            style_target.pop("grid_columns", None)
            style_target.pop("grid_tracks", None)
        return
    if _has_inherited_grid_columns(container, breakpoint):
        style_target = container.setdefault("overrides", {}).setdefault(breakpoint, {}).setdefault("style", {})
        style_target.pop("grid_columns", None)
        style_target["grid_tracks"] = [f"{track['weight']}fr" for track in tracks]
    else:
        ov = container.get("overrides", {}).get(breakpoint)
        style_target = ov.get("style") if isinstance(ov, dict) else None
        if isinstance(style_target, dict):
            style_target.pop("grid_columns", None)
            style_target.pop("grid_tracks", None)
            if not style_target:
                ov.pop("style", None)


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
    if layout["axis"] == "inline":
        _reconcile_inline_track_style(container, breakpoint, tracks)


def _set_drop_position(region, node, command):
    coordinates = command.get("coordinates")
    if coordinates is None:
        return
    mode = command.get("breakpoint", "base")
    if not isinstance(mode, str) or mode not in BREAKPOINTS | {"base"}:
        _fail("breakpoint", "invalid_breakpoint")
    if not isinstance(coordinates, dict) or set(coordinates) != {"x_px", "y_px"}:
        _fail("coordinates", "invalid_position")
    cell_id = command["parent_cell_id"]
    container = next(parent for parent in region["nodes"].values() if cell_id in parent.get("children", ()))
    layout = container.get("overrides", {}).get(mode, {}).get("layout", container["layout"])
    if layout["axis"] != "free":
        _fail("coordinates", "invalid_position")
    target = node if mode == "base" else node.setdefault("overrides", {}).setdefault(mode, {})
    target.setdefault("style", {}).update(coordinates)


_BUILTIN_LAYOUTS = {
    "three_columns": ("کانتینر ۳ ستونه", "inline", ("ستون چپ", "ستون وسط", "ستون راست"), 18),
    "two_rows": ("کانتینر ۲ ردیفه", "block", ("ردیف اول", "ردیف دوم"), 12),
}


def _preset_container(nodes, key):
    if not isinstance(key, str) or key not in _BUILTIN_LAYOUTS:
        _fail("preset", "invalid_layout_preset")
    name, axis, labels, gap = _BUILTIN_LAYOUTS[key]
    tracks = []
    for label in labels:
        track, child, content = _new_id(), _new_id(), _new_id()
        tracks.append(track)
        nodes[track] = {"type": "cell", "children": [child]}
        nodes[child] = {
            "type": "container", "name": label, "children": [content],
            "layout": _equal_tracks([content], "block" if axis == "inline" else "inline"),
        }
        nodes[content] = _empty_cell()
    container = {
        "type": "container", "name": name, "children": tracks,
        "layout": _equal_tracks(tracks, axis), "style": {"gap_px": gap},
    }
    if axis == "inline":
        container["overrides"] = {"mobile": {"layout": _equal_tracks(tracks, "block")}}
    return container


def _insert(region, command):
    nodes = region["nodes"]
    children = _target(nodes, command.get("parent_cell_id"), "cell")["children"]
    kind = command.get("element_type")
    if not isinstance(kind, str) or kind not in LEAF_TYPES | STRUCTURE_TYPES | {"container"}:
        _fail("element_type", "invalid_element_type")
    index = _index(children, command.get("before_id"))
    node_id = _new_id()
    if "preset" in command:
        if kind != "container":
            _fail("preset", "invalid_target_type")
        nodes[node_id] = _preset_container(nodes, command["preset"])
    elif kind == "container" or (kind in STRUCTURE_TYPES and (kind != "menu" or command.get("authored_menu") is True)):
        new_cell = _new_id()
        nodes[new_cell] = _empty_cell()
        nodes[node_id] = {"type": "container", "children": [new_cell], "layout": _equal_tracks([new_cell], "inline")}
        if kind in STRUCTURE_TYPES:
            nodes[node_id]["structure"] = kind
        if kind == "frame":
            nodes[node_id]["layout"]["axis"] = "free"
        if kind == "menu":
            nodes[node_id]["layout"]["axis"] = "flex_row"
            nodes[node_id]["style"] = {"gap_px": 16}
            for label, path in (("خانه", "/"), ("محصولات", "/products/")):
                link_id = _new_id()
                nodes[link_id] = {"type": "menu_item", "props": {
                    "text": label, "link": {"kind": "internal_path", "value": path},
                }}
                nodes[new_cell]["children"].append(link_id)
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
    _set_product_binding(nodes[node_id], command)
    _set_drop_position(region, nodes[node_id], command)
    children.insert(index, node_id)


def _collect_subtree_ids(nodes, root_id):
    order = []
    stack = [root_id]
    seen = set()
    while stack:
        current = stack.pop()
        if current in seen or current not in nodes:
            continue
        seen.add(current)
        order.append(current)
        stack.extend(nodes[current].get("children", ()))
    return order


def _move_cross_region(document, source_region, command):
    target_region_id = command.get("target_region_id")
    if not isinstance(target_region_id, str) or target_region_id not in document["regions"]:
        _fail("target_region_id", "unknown_target")
    target_region = document["regions"][target_region_id]
    _check_layer_locks(source_region, {"type": "composition.move", "node_id": command.get("node_id")})
    _check_layer_locks(target_region, {"type": "composition.insert", "parent_cell_id": command.get("parent_cell_id")})
    source_nodes = source_region["nodes"]
    target_nodes = target_region["nodes"]
    node_id = command.get("node_id")
    node = _target(source_nodes, node_id)
    if node["type"] == "cell" or node_id == source_region["root"]:
        _fail("node_id", "invalid_target_type")
    destination_cell = _target(target_nodes, command.get("parent_cell_id"), "cell")
    destination = destination_cell["children"]
    anchor = command.get("before_id")
    insert_at = _index(destination, anchor)
    subtree_ids = _collect_subtree_ids(source_nodes, node_id)
    if any(sid in target_nodes for sid in subtree_ids):
        _fail("node_id", "invalid_target_type")
    for parent in source_nodes.values():
        children = parent.get("children", [])
        if node_id in children:
            children.remove(node_id)
            break
    for sid in subtree_ids:
        target_nodes[sid] = source_nodes.pop(sid)
    destination.insert(insert_at, node_id)
    _set_drop_position(target_region, target_nodes[node_id], command)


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
            _set_drop_position(region, node, command)
            return
        _fail("before_id", "invalid_anchor")
    for parent in nodes.values():
        children = parent.get("children", [])
        if node_id in children:
            children.remove(node_id)
            break
    destination.insert(_index(destination, anchor), node_id)
    _set_drop_position(region, node, command)


def _update(region, command):
    node = _target(region["nodes"], command.get("node_id"))
    breakpoint = command.get("breakpoint", "base")
    if breakpoint != "base" and (not isinstance(breakpoint, str) or breakpoint not in BREAKPOINTS):
        _fail("breakpoint", "invalid_breakpoint")
    _set_product_binding(node, command)
    if "name" in command:
        node["name"] = command["name"]
    if "props" in command:
        if breakpoint != "base":
            _fail("props", "base_only")
        node["props"] = command["props"]
    if "hidden" in command:
        hidden_val = command["hidden"]
        if hidden_val is None:
            if breakpoint == "base":
                node.pop("hidden", None)
            else:
                ov = node.get("overrides", {}).get(breakpoint)
                if isinstance(ov, dict):
                    ov.pop("hidden", None)
                    if not ov:
                        node["overrides"].pop(breakpoint, None)
                        if not node["overrides"]:
                            node.pop("overrides", None)
        elif type(hidden_val) is bool:
            target = node if breakpoint == "base" else node.setdefault("overrides", {}).setdefault(breakpoint, {})
            if breakpoint == "base" and not hidden_val:
                target.pop("hidden", None)
            else:
                target["hidden"] = hidden_val
        else:
            _fail("hidden", "invalid_boolean")
    if command.get("reset_all") and breakpoint != "base":
        if isinstance(node.get("overrides"), dict):
            node["overrides"].pop(breakpoint, None)
            if not node["overrides"]:
                node.pop("overrides", None)
    if "style" in command:
        target = node if breakpoint == "base" else node.setdefault("overrides", {}).setdefault(breakpoint, {})
        if command["style"] is None:
            target.pop("style", None)
            if breakpoint != "base" and command.get("reset_all"):
                target.pop("hidden", None)
                target.pop("layout", None)
            if breakpoint != "base" and not target:
                node["overrides"].pop(breakpoint, None)
                if not node["overrides"]:
                    node.pop("overrides", None)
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
    if "placement" in command:
        region["placement"] = command.get("placement")
    if "order" in command:
        if command["order"] is None:
            region.pop("order", None)
        else:
            region["order"] = command["order"]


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


def _group(region, command):
    nodes = region["nodes"]
    parent = _target(nodes, command.get("parent_cell_id"), "cell")
    selected = command.get("node_ids")
    if (not isinstance(selected, list) or len(selected) < 2 or
            not all(isinstance(node_id, str) for node_id in selected) or len(set(selected)) != len(selected)):
        _fail("node_ids", "invalid_group_selection")
    children = parent["children"]
    members = [node_id for node_id in children if node_id in selected]
    if len(members) != len(selected):
        _fail("node_ids", "invalid_group_selection")
    group_id = _new_id()
    cell_id = _new_id()
    nodes[cell_id] = {"type": "cell", "children": members}
    nodes[group_id] = {
        "type": "container", "structure": "group", "name": "گروه جدید",
        "children": [cell_id], "layout": _equal_tracks([cell_id], "flex_row"), "style": {"gap_px": 10},
    }
    index = children.index(members[0])
    children[:] = [child for child in children if child not in members]
    children.insert(index, group_id)


def _ungroup(region, command):
    nodes = region["nodes"]
    group_id = command.get("node_id")
    group = _target(nodes, group_id, "container")
    if group_id == region["root"]:
        _fail("node_id", "invalid_target_type")
    parent = next(node for node in nodes.values() if group_id in node.get("children", ()))
    index = parent["children"].index(group_id)
    children = [child for cell in group["children"] for child in nodes.pop(cell)["children"]]
    if "product_id" in group:
        for child in children:
            if nodes[child]["type"] in PRODUCT_ELEMENTS | {"container"}:
                nodes[child].setdefault("product_id", group["product_id"])
    parent["children"][index:index + 1] = children
    del nodes[group_id]


def _metadata(region, command):
    node = _target(region["nodes"], command.get("node_id"))
    for field in ("name", "hidden", "locked"):
        if field in command:
            node[field] = command[field]


def _check_layer_locks(region, command):
    nodes = region["nodes"]
    if not any(node.get("locked") for node in nodes.values()):
        return
    parents = {child: key for key, node in nodes.items() for child in node.get("children", ())}
    kind = command["type"]
    targets = [command.get(key) for key in ("node_id", "cell_id", "container_id", "parent_cell_id", "leading_cell", "trailing_cell")]
    if kind == "composition.group" and isinstance(command.get("node_ids"), list):
        targets.extend(command["node_ids"])
    if kind in {"composition.place", "composition.remove_region"}:
        targets.append(region["root"])
    only_unlock = kind == "composition.metadata" and command.get("locked") is False and not ({"name", "hidden"} & command.keys())
    for target in targets:
        if not isinstance(target, str) or target not in nodes:
            continue
        ancestor = parents.get(target) if only_unlock else target
        while ancestor is not None:
            if nodes[ancestor].get("locked"):
                _fail("node_id", "locked_layer")
            ancestor = parents.get(ancestor)
        if kind in {"composition.place", "composition.remove_region", "composition.remove", "composition.move", "composition.duplicate", "composition.split", "composition.layout", "composition.group", "composition.ungroup"}:
            if (kind == "composition.move" and target != command.get("node_id") or
                    kind == "composition.group" and target == command.get("parent_cell_id")):
                continue
            pending = list(nodes[target].get("children", ()))
            while pending:
                child = nodes[pending.pop()]
                if child.get("locked"):
                    _fail("node_id", "locked_layer")
                pending.extend(child.get("children", ()))


_OPERATIONS = {
    "composition.split": _split,
    "composition.add_cell": _add_cell,
    "composition.remove_cell": _remove_empty_cell,
    "composition.equalize_tracks": _equalize_tracks,
    "composition.layout": _relayout,
    "composition.duplicate": _duplicate,
    "composition.resize": _resize,
    "composition.insert": _insert,
    "composition.move": _move,
    "composition.update": _update,
    "composition.metadata": _metadata,
    "composition.group": _group,
    "composition.ungroup": _ungroup,
    "composition.place": _place,
    "composition.remove": _remove,
}

_SAFE_BATCH_SCHEMAS = {
    "composition.update": (
        frozenset({"type", "node_id", "style"}),
        frozenset({"type", "node_id", "breakpoint", "style"}),
    ),
    "composition.equalize_tracks": (
        frozenset({"type", "container_id"}),
        frozenset({"type", "container_id", "breakpoint"}),
    ),
    "composition.remove_cell": (
        frozenset({"type", "container_id", "cell_id"}),
        frozenset({"type", "container_id", "cell_id"}),
    ),
}


def _scoped_asset_ids(*, store, document, extra_stores=None):
    ids = set()
    for entry in (*document["regions"].values(), *document.get("library", {}).values()):
        for node in entry["nodes"].values():
            props = node.get("props")
            if node["type"] == "image" and isinstance(props, dict):
                asset_id = props.get("asset_id")
                if type(asset_id) is int and 1 <= asset_id <= 2**63 - 1:
                    ids.add(asset_id)
            for style_obj in (node.get("style"), *(ov.get("style") for ov in (node.get("overrides") or {}).values() if isinstance(ov, dict))):
                if isinstance(style_obj, dict):
                    bg_id = style_obj.get("background_asset_id")
                    if type(bg_id) is int and 1 <= bg_id <= 2**63 - 1:
                        ids.add(bg_id)
    if not ids:
        return set()
    stores = list(store) if isinstance(store, (list, tuple, set)) else [store]
    if extra_stores:
        stores.extend(extra_stores)
    stores = [s for s in stores if s is not None]
    if not stores:
        return set()
    return set(MediaAsset.objects.filter(store__in=stores, pk__in=ids).values_list("pk", flat=True))


def _draft_section_anchors(draft):
    anchors = set()
    for stable_id, slot_key in draft.sections.values_list("stable_id", "template_slot_key"):
        if stable_id:
            anchors.add(str(stable_id))
        if slot_key:
            anchors.add(slot_key)
    return anchors


def apply_command(*, draft, store, mutation):
    """Update only the locked draft. Revision, receipts and history belong to R4."""
    if draft.layout.store_id != store.pk:
        _fail("draft_id", "unknown_target")
    valid_anchors = None
    if mutation.get("type") in {"composition.create", "composition.place"} and is_section_placement(mutation.get("placement")):
        valid_anchors = _draft_section_anchors(draft)
    document = transform_document(
        store=store, source=draft.composition, mutation=mutation, valid_section_anchors=valid_anchors,
    )
    if document != draft.composition:
        draft.composition = document
        draft.save(update_fields=["composition"])


def transform_document(*, store, source, mutation, extra_stores=None, valid_section_anchors=None):
    """Apply the shared composition grammar without changing document ownership."""
    document = deepcopy(source) or {"schema_version": SCHEMA_VERSION, "regions": {}}
    validate_composition(document, asset_ids=_scoped_asset_ids(store=store, document=document, extra_stores=extra_stores))
    command_type = mutation["type"]
    if mutation.get("product_id") is not None:
        from apps.catalog.services.product_publish_service import storefront_listing_products

        product_id = mutation["product_id"]
        if (type(product_id) is not int or not 1 <= product_id <= 2**53 - 1
                or not storefront_listing_products(store).filter(pk=product_id).exists()):
            _fail("product_id", "unknown_product")
    if command_type == "composition.design_system":
        field = mutation.get("field")
        patch = mutation.get("patch")
        if field not in ("colors", "typography") or not isinstance(patch, dict) or not patch:
            _fail("design_system", "invalid_design_patch")
        system = document.setdefault("design_system", {})
        values = system.setdefault(field, {})
        for key, value in patch.items():
            if field == "typography" and key in ("body", "heading") and value is None:
                values.pop(key, None)
            else:
                values[key] = value
        if not values:
            system.pop(field)
        if not system:
            document.pop("design_system")
    elif command_type == "composition.create":
        placement = mutation.get("placement", "unplaced")
        if is_section_placement(placement) and valid_section_anchors is not None:
            _, anchor_key = parse_section_placement(placement)
            if anchor_key not in valid_section_anchors:
                _fail("placement", "unknown_section_anchor")
        _create(document, mutation)
    elif command_type == "composition.clear_shared_region":
        _clear_shared_region(document, mutation)
    elif command_type in {
        "composition.page_create", "composition.page_update", "composition.page_remove", "composition.page_region",
    }:
        _edit_page(document, mutation)
    elif command_type == "composition.remove_region":
        _check_layer_locks(_region(document, mutation), mutation)
        if mutation.get("confirm_subtree") is not True:
            _fail("region_id", "confirmation_required")
        del document["regions"][mutation["region_id"]]
    elif command_type in {"composition.library_save", "composition.library_insert"}:
        region = _region(document, mutation)
        _check_layer_locks(region, mutation)
        if command_type == "composition.library_save":
            _save_library_item(document, region, mutation)
        else:
            _insert_library_item(document, region, mutation)
    elif command_type == "composition.batch":
        _BATCH_TOP_KEYS = frozenset({"type", "draft_id", "operation_id", "region_id", "operations"})
        if not mutation.keys() <= _BATCH_TOP_KEYS:
            _fail("operations", "disallowed_batch_field")
        region = _region(document, mutation)
        ops = mutation.get("operations")
        if not isinstance(ops, list) or not 1 <= len(ops) <= 32:
            _fail("operations", "invalid_batch_operations")
        for sub_op in ops:
            if not isinstance(sub_op, dict):
                _fail("operations", "unknown_mutation_type")
            sub_type = sub_op.get("type")
            schema = _SAFE_BATCH_SCHEMAS.get(sub_type)
            if schema is None:
                _fail("operations", "disallowed_batch_operation")
            required_keys, allowed_keys = schema
            if not (required_keys <= sub_op.keys() <= allowed_keys):
                _fail("operations", "disallowed_batch_field")
            if sub_type == "composition.update" and not isinstance(sub_op.get("style"), dict):
                _fail("operations", "invalid_style_value")
            _check_layer_locks(region, sub_op)
            _OPERATIONS[sub_type](region, sub_op)
    elif command_type == "composition.move" and mutation.get("target_region_id") and mutation.get("target_region_id") != mutation.get("region_id"):
        region = _region(document, mutation)
        _move_cross_region(document, region, mutation)
    elif command_type == "composition.place":
        region = _region(document, mutation)
        _check_layer_locks(region, mutation)
        placement = mutation.get("placement")
        if is_section_placement(placement) and valid_section_anchors is not None:
            _, anchor_key = parse_section_placement(placement)
            if anchor_key not in valid_section_anchors:
                _fail("placement", "unknown_section_anchor")
        _place(region, mutation)
        region_placements = mutation.get("region_placements")
        if region_placements is not None:
            if not isinstance(region_placements, dict):
                _fail("region_placements", "invalid_placement")
            for rid, r_placement in region_placements.items():
                if not isinstance(rid, str) or rid not in document["regions"]:
                    _fail("region_placements", "unknown_target")
                if not isinstance(r_placement, str):
                    _fail("region_placements", "invalid_placement")
                if is_section_placement(r_placement) and valid_section_anchors is not None:
                    _, anchor_key = parse_section_placement(r_placement)
                    if anchor_key not in valid_section_anchors:
                        _fail("region_placements", "unknown_section_anchor")
                _check_layer_locks(document["regions"][rid], {"type": "composition.place"})
                document["regions"][rid]["placement"] = r_placement
        region_orders = mutation.get("region_orders")
        if region_orders is not None:
            if not isinstance(region_orders, dict):
                _fail("region_orders", "invalid_order")
            for rid, order_val in region_orders.items():
                if not isinstance(rid, str) or rid not in document["regions"]:
                    _fail("region_orders", "unknown_target")
                _check_layer_locks(document["regions"][rid], {"type": "composition.place"})
                document["regions"][rid]["order"] = order_val
    elif command_type in _OPERATIONS:
        region = _region(document, mutation)
        _check_layer_locks(region, mutation)
        _OPERATIONS[command_type](region, mutation)
    else:
        _fail("type", "unknown_mutation_type")
    validate_composition(document, asset_ids=_scoped_asset_ids(store=store, document=document, extra_stores=extra_stores))
    if not document["regions"] and not document.get("library") and not document.get("design_system"):
        document = {}
    return document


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
    from ..composition_page_views import validate_public_page_routes
    from . import r4_mutation_service as r4

    document = draft.composition
    try:
        validate_composition(document, asset_ids=_scoped_asset_ids(store=store, document=document))
        validate_public_page_routes(document)
        from ..composition_schema import validate_commercial_publication_requirements
        validate_commercial_publication_requirements(document)
        if any(region["placement"] == "unplaced" for region in document["regions"].values()):
            _fail("placement", "composition_unplaced")
    except CompositionError as exc:
        raise r4.R4MutationError(exc.code, payload={"path": exc.path}) from None
