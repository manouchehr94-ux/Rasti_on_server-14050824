"""Convert representable prototype V4 designs to the existing R4 composition schema."""

from copy import deepcopy
from math import isfinite
from uuid import uuid4

from ..composition_schema import (
    LINK_TYPES, MAX_DEPTH, MAX_NODES, MAX_TRACKS, SCHEMA_VERSION, STRUCTURE_TYPES,
    TRACK_TOTAL, CompositionError, PAGE_PATH, page_placement,
)
from .composition_commands import _equal_tracks


_STYLE_NAMES = {
    "color": "foreground", "backgroundColor": "background", "borderColor": "border_color",
    "fontSize": "font_size_px", "fontWeight": "font_weight", "borderWidth": "border_width_px",
    "gap": "gap_px", "x": "x_px", "y": "y_px",
}
_EDGE_GROUPS = {
    "padding_px": ("paddingTop", "paddingRight", "paddingBottom", "paddingLeft"),
    "margin_px": ("marginTop", "marginRight", "marginBottom", "marginLeft"),
    "radius_px": ("borderRadiusTL", "borderRadiusTR", "borderRadiusBR", "borderRadiusBL"),
}
_LAYOUT = {"flex-col": "block", "flex-row": "inline", "grid": "inline", "free": "free"}


def _check(condition, path, code):
    if not condition:
        raise CompositionError(path, code)


def _check_keys(value, keys, path, code):
    _check(isinstance(value, dict) and value.keys() <= set(keys), path, code)


def _safe_tree(value, depth=0):
    _check(depth <= 48, "document", "v4_document_depth")
    if isinstance(value, dict):
        for key, child in value.items():
            _check(key not in {"__proto__", "constructor", "prototype"}, "document", "v4_unsafe_key")
            _safe_tree(child, depth + 1)
    elif isinstance(value, list):
        for child in value:
            _safe_tree(child, depth + 1)


def _style(source, colors, path):
    _check(isinstance(source, dict), path, "v4_invalid_style")
    source = dict(source)
    style = {}
    for key, target in _STYLE_NAMES.items():
        if key in source:
            value = source.pop(key)
            if isinstance(value, str) and value.startswith("token:"):
                value = colors.get(value[6:])
            if target in {"foreground", "background", "border_color"} and isinstance(value, str) and len(value) == 4 and value.startswith("#"):
                value = "#" + "".join(char * 2 for char in value[1:])
            style[target] = value
    for target, keys in _EDGE_GROUPS.items():
        if any(key in source for key in keys):
            values = [source.pop(key, 0) for key in keys]
            _check(all(value == values[0] for value in values), path, "v4_asymmetric_box")
            style[target] = values[0]
    for axis in ("width", "height"):
        mode = source.pop(f"{axis}Mode", None)
        value = source.pop(axis, None)
        if mode is None and value is None:
            continue
        if mode == "fill" or (mode is None and value == "100%"):
            style[axis] = {"mode": "fill"}
        elif mode == "hug" or (mode is None and value == "auto"):
            style[axis] = {"mode": "hug"}
        else:
            _check(mode in (None, "fixed") and type(value) is int, path, "v4_unsupported_dimension")
            style[axis] = {"mode": "fixed", "px": value}
    if "opacity" in source:
        number = source.pop("opacity")
        _check(type(number) in (float, int) and isfinite(number) and 0 <= number <= 1, path, "v4_invalid_opacity")
        style["opacity_pct"] = round(100 * number)
    if "textAlign" in source:
        align = source.pop("textAlign")
        _check(isinstance(align, str), path, "v4_invalid_alignment")
        style["align"] = {"right": "start", "left": "end"}.get(align, align)
    return style, source


def _props(kind, props, path, page_targets):
    if kind in {"text", "heading"}:
        _check_keys(props, {"text"} if kind == "text" else {"text", "level"}, path, "v4_unsupported_props")
        _check(kind != "heading" or props.get("level", "h2") == "h2", path, "v4_unsupported_heading_level")
        return {"text": props.get("text")}
    if kind in LINK_TYPES:
        _check_keys(props, {"text", "label", "href", "url", "linkMode", "pageTarget"}, path, "v4_unsupported_link_props")
        target = props.get("pageTarget")
        _check(target is None or isinstance(target, str) and target in page_targets, path, "v4_unsupported_page_link")
        href = page_targets[target] if target else props.get("href") or props.get("url")
        _check(isinstance(href, str), path, "v4_missing_link")
        return {"text": props.get("label") or props.get("text"),
                "link": {"kind": "internal_path" if href.startswith("/") else "external_https", "value": href}}
    if kind == "product_image":
        _check_keys(props, {"objectFit"}, path, "v4_unsupported_props")
        return {"object_fit": props["objectFit"]} if "objectFit" in props else {}
    if kind == "add_to_cart":
        _check_keys(props, {"label"}, path, "v4_unsupported_props")
        return {"text": props["label"]} if "label" in props else {}
    _check(not props, path, "v4_unsupported_props")
    return {}


def convert_v4_template(imported):
    _safe_tree(imported)
    _check(isinstance(imported, dict), "document", "v4_expected_document")
    doc = imported.get("draftDoc", imported.get("doc", imported))
    _check(isinstance(doc, dict) and doc.get("schemaVersion") == "3.0-rastisi-universal-composition",
           "document", "v4_unknown_format")
    _check_keys(doc, {"schemaVersion", "activePageId", "pages", "sharedRegions", "designSystem",
                      "components", "savedSections"}, "document", "v4_unsupported_document_fields")
    pages = doc.get("pages")
    _check(isinstance(pages, list) and 1 <= len(pages) <= 100, "pages", "v4_page_limit")
    page_targets = {}
    seen_slugs = set()
    for index, page in enumerate(pages):
        path = f"pages.{index}"
        _check_keys(page, {"id", "name", "slug", "headerMode", "footerMode", "customHeader",
                           "customFooter", "body"}, path, "v4_unsupported_page_fields")
        slug, identity = page.get("slug"), page.get("id")
        _check(isinstance(slug, str) and len(slug) <= 128 and PAGE_PATH.fullmatch(slug)
               and slug not in seen_slugs, path, "v4_invalid_page_path")
        _check(isinstance(identity, str) and identity and identity not in page_targets,
               path, "v4_invalid_page_id")
        page_targets[identity] = slug
        seen_slugs.add(slug)
    _check("/" in seen_slugs, "pages", "v4_missing_home_page")
    shared = doc.get("sharedRegions")
    system = doc.get("designSystem")
    _check_keys(shared, {"header", "footer"}, "sharedRegions", "v4_unsupported_shared_regions")
    _check_keys(system, {"colors", "typography"}, "designSystem", "v4_unsupported_design_system")
    _check(isinstance(system.get("colors"), dict), "designSystem.colors", "v4_invalid_colors")
    typography = system.get("typography", {})
    _check_keys(typography, {"headingFont", "bodyFont"}, "designSystem.typography", "v4_unsupported_typography")
    _check(all(font in ("'Vazirmatn', sans-serif", "'Vazirmatn', 'Segoe UI', Tahoma, sans-serif")
               for font in typography.values()), "designSystem.typography", "v4_unsupported_typography")
    seen = set()

    def convert(node, nodes, path, depth=0):
        _check(depth < MAX_DEPTH and len(seen) < MAX_NODES and isinstance(node, dict), path, "v4_node_limit")
        _check_keys(node, {"id", "name", "type", "props", "styles", "children", "locked",
                           "hidden", "layoutMode", "componentId", "productSlot"}, path, "v4_unsupported_node_fields")
        old_id = node.get("id")
        _check(isinstance(old_id, str) and old_id and len(old_id) <= 100 and old_id not in seen, path, "v4_invalid_node_id")
        seen.add(old_id)
        kind = node.get("type")
        props, styles, children = node.get("props"), node.get("styles"), node.get("children")
        _check(isinstance(props, dict) and isinstance(children, list), path, "v4_invalid_node")
        _check(not node.get("componentId") and node.get("productSlot") is None, path, "v4_unmapped_binding")
        _check_keys(styles, {"base", "tablet", "mobile", "hover", "focus"}, path, "v4_unsupported_style_scope")
        _check(not styles.get("hover") and not styles.get("focus"), path, "v4_unsupported_interaction_style")
        new_id = str(uuid4())
        container = kind in STRUCTURE_TYPES | {"container"}
        node_out = {"type": "container" if container else kind, "name": node.get("name")}
        nodes[new_id] = node_out
        for flag in ("locked", "hidden"):
            if flag in node:
                node_out[flag] = node[flag]
        tracks = []
        if container:
            _check_keys(props, {"splitAxis"}, path, "v4_unsupported_container_props")
            mode = node.get("layoutMode")
            split = props.get("splitAxis")
            _check(mode in _LAYOUT and split in (None, "col", "row"), path, "v4_unsupported_layout")
            _check(mode != "grid" or split or len(children) <= 1, path, "v4_unsupported_grid")
            if kind in STRUCTURE_TYPES:
                node_out["structure"] = kind
            _check(len(children) <= MAX_TRACKS, path, "v4_track_limit")
            for index, child in enumerate(children or [None]):
                cell_id = str(uuid4())
                tracks.append(cell_id)
                cells = [] if child is None else [convert(child, nodes, f"{path}.children.{index}", depth + 2)]
                nodes[cell_id] = {"type": "cell", "children": cells}
            node_out["children"] = tracks
            node_out["layout"] = _equal_tracks(tracks, ("block" if split == "row" else "inline") if split else _LAYOUT[mode])
        else:
            _check(not children and isinstance(kind, str), path, "v4_invalid_leaf")
            node_out["props"] = _props(kind, props, path, page_targets)
        for scope in ("base", "tablet", "mobile"):
            style, layout_options = _style(styles.get(scope, {}), system["colors"], f"{path}.{scope}")
            _check_keys(layout_options, {"splitWeights", "splitStack"} if container else set(), path, "v4_unsupported_style")
            patch = node_out if scope == "base" else {}
            if style:
                patch["style"] = style
            if layout_options:
                layout = deepcopy(node_out["layout"])
                weights = layout_options.get("splitWeights")
                if weights is not None:
                    _check(isinstance(weights, list) and len(weights) == len(tracks)
                           and all(type(value) in (int, float) and isfinite(value) and 0 < value <= 100 for value in weights),
                           path, "v4_invalid_track_weights")
                    normalized = [round(weight * TRACK_TOTAL / sum(weights)) for weight in weights]
                    normalized[-1] += TRACK_TOTAL - sum(normalized)
                    for track, weight in zip(layout["tracks"], normalized, strict=True):
                        track["weight"] = weight
                if "splitStack" in layout_options:
                    _check(type(layout_options["splitStack"]) is bool, path, "v4_invalid_stack")
                    if layout_options["splitStack"]:
                        layout.update(axis="block", row_sizing="content")
                patch["layout"] = layout
            if scope != "base" and patch:
                node_out.setdefault("overrides", {})[scope] = patch
        return new_id

    document = {"schema_version": SCHEMA_VERSION, "regions": {}, "library": {}}
    def add_region(placement, node, path):
        nodes = {}
        root = convert(node, nodes, path)
        document["regions"][str(uuid4())] = {"placement": placement, "root": root, "nodes": nodes}

    add_region("shared_header", shared.get("header"), "sharedRegions.header")
    add_region("shared_footer", shared.get("footer"), "sharedRegions.footer")
    if len(pages) == 1 and all(pages[0].get(key) == "shared" for key in ("headerMode", "footerMode")):
        _check(not pages[0].get("customHeader") and not pages[0].get("customFooter"),
               "pages.0", "v4_inactive_page_region")
        add_region("home_start", pages[0].get("body"), "pages.0.body")
    else:
        document["pages"] = {}
        for index, page in enumerate(pages):
            path = f"pages.{index}"
            slug = page["slug"]
            entry = {"name": page.get("name")}
            document["pages"][slug] = entry
            add_region(page_placement(slug, "body"), page.get("body"), f"{path}.body")
            for slot in ("header", "footer"):
                mode = page.get(slot + "Mode")
                node = page.get("custom" + slot.title())
                _check(mode in ("shared", "override", "hidden"), path, "v4_unsupported_page_regions")
                entry[slot] = mode
                if mode == "override":
                    add_region(page_placement(slug, slot), node, f"{path}.{slot}")
                else:
                    _check(not node, path, "v4_inactive_page_region")
    for key, kind in (("components", "component"), ("savedSections", "section")):
        entries = doc.get(key, [])
        _check(isinstance(entries, list) and len(entries) <= 32, key, "v4_invalid_library")
        for index, entry in enumerate(entries):
            _check_keys(entry, {"id", "name", "node"}, key, "v4_invalid_library")
            nodes = {}
            root = convert(entry.get("node"), nodes, f"{key}.{index}")
            document["library"][str(uuid4())] = {"kind": kind, "name": entry.get("name"), "root": root, "nodes": nodes}
    metadata = {field: imported[field] for field in ("name", "industry", "style") if field in imported}
    metadata.setdefault("name", "قالب واردشده")
    return metadata, document
