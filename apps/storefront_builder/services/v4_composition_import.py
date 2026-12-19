"""Convert representable prototype V4 designs to the existing R4 composition schema."""

import base64
import binascii
from copy import deepcopy
from math import isfinite
import re
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile

from apps.content.models import MediaAsset

from ..composition_design import HEX_COLOR, TOKEN_NAME, font_key
from ..composition_navigation import composition_icon
from ..composition_schema import (
    COMMERCIAL_COMPONENTS,
    LINK_TYPES, MAX_DEPTH, MAX_NODES, MAX_TRACKS, PRODUCT_LIST_COMPOSITION_PATH, PRODUCT_ELEMENTS, SCHEMA_VERSION, STRUCTURE_TYPES,
    TRACK_TOTAL, CompositionError, PAGE_PATH, page_placement,
)
from .composition_commands import _equal_tracks


_STYLE_NAMES = {
    "color": "foreground", "backgroundColor": "background", "borderColor": "border_color",
    "fontSize": "font_size_px", "fontWeight": "font_weight", "borderWidth": "border_width_px",
    "gap": "gap_px", "x": "x_px", "y": "y_px",
    "alignItems": "align_items", "justifyContent": "justify_content", "flexWrap": "flex_wrap",
    "direction": "direction", "order": "order", "colSpan": "column_span", "rowSpan": "row_span",
    "position": "position", "zIndex": "z_index", "lineHeight": "line_height",
    "letterSpacing": "letter_spacing_px", "textDecoration": "text_decoration",
    "borderStyle": "border_style", "borderBottomWidth": "border_bottom_width_px",
    "borderBottomStyle": "border_bottom_style", "borderBottomColor": "border_bottom_color",
    "shadow": "custom_shadow", "overflow": "overflow",
    "whiteSpace": "white_space", "objectFit": "object_fit", "aspectRatio": "aspect_ratio",
    "flow": "flow",
}
_EDGE_GROUPS = {
    "padding_px": ("paddingTop", "paddingRight", "paddingBottom", "paddingLeft"),
    "margin_px": ("marginTop", "marginRight", "marginBottom", "marginLeft"),
    "radius_px": ("borderRadiusTL", "borderRadiusTR", "borderRadiusBR", "borderRadiusBL"),
}
_RASTER_DATA_URL = re.compile(r"data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/=]+)")
_RASTER_SIGNATURES = {"png": b"\x89PNG\r\n\x1a\n", "jpeg": b"\xff\xd8", "webp": b"RIFF"}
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


def _normalize_color(value, path):
    if value == "transparent":
        return "#00000000"
    if not isinstance(value, str):
        return value
    if re.fullmatch(r"#[a-fA-F0-9]{3,4}", value):
        return "#" + "".join(char * 2 for char in value[1:])
    match = re.fullmatch(r"rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})(?:\s*,\s*(\d?\.\d+|[01]))?\s*\)", value)
    if match:
        rgb = [int(channel) for channel in match.groups()[:3]]
        alpha = float(match[4]) if match[4] is not None else 1.0
        _check(all(channel <= 255 for channel in rgb) and 0 <= alpha <= 1, path, "v4_invalid_color")
        channels = rgb + ([round(alpha * 255)] if alpha < 1 else [])
        return "#" + "".join(f"{channel:02x}" for channel in channels)
    return value


def _style(source, path, import_image=None, inherited_edges=None):
    _check(isinstance(source, dict), path, "v4_invalid_style")
    source = dict(source)
    style = {}
    for key, target in _STYLE_NAMES.items():
        if key in source:
            value = source.pop(key)
            style[target] = value
    if "fontFamily" in source:
        family = font_key(source.pop("fontFamily"))
        _check(family is not None, path, "v4_unsupported_font_family")
        style["font_family"] = family
    resolved_edges = {}
    for target, edges, keys in (
        ("padding_px", "padding_edges", _EDGE_GROUPS["padding_px"]),
        ("margin_px", "margin_edges", _EDGE_GROUPS["margin_px"]),
        ("radius_px", "radius_corners", _EDGE_GROUPS["radius_px"]),
    ):
        base_vals = (inherited_edges or {}).get(edges) or [0, 0, 0, 0]
        if any(key in source for key in keys):
            values = [source.pop(key, base_vals[idx]) for idx, key in enumerate(keys)]
            resolved_edges[edges] = list(values)
            if type(values[0]) is int and values == [values[0]] * 4 and values[0] >= 0:
                style[target] = values[0]
            else:
                style[edges] = values
        elif edges in (inherited_edges or {}):
            resolved_edges[edges] = list(base_vals)
    for axis in ("width", "height"):
        mode = source.pop(f"{axis}Mode", None)
        value = source.pop(axis, None)
        low = source.pop(f"min{axis.title()}", None)
        high = source.pop(f"max{axis.title()}", None)
        if mode is None and value in (None, "") and low is None and high is None:
            continue
        if mode == "fill" or (mode is None and value == "100%"):
            dimension = {"mode": "fill"}
        elif mode == "hug" or (mode is None and value in ("auto", None, "")):
            dimension = {"mode": "hug"}
        else:
            _check(mode in (None, "fixed") and type(value) in (int, float), path, "v4_unsupported_dimension")
            dimension = {"mode": "fixed", "px": value}
        if low is not None:
            dimension["min_px"] = low
        if high is not None:
            dimension["max_px"] = high
        style[axis] = dimension
    if "opacity" in source:
        number = source.pop("opacity")
        _check(type(number) in (float, int) and isfinite(number) and 0 <= number <= 1, path, "v4_invalid_opacity")
        style["opacity_pct"] = round(100 * number)
    if "textAlign" in source:
        align = source.pop("textAlign")
        _check(isinstance(align, str), path, "v4_invalid_alignment")
        style["align"] = align
    if "backgroundImage" in source:
        bg_src = source.pop("backgroundImage")
        _check(isinstance(bg_src, str) and bool(bg_src) and callable(import_image), f"{path}.backgroundImage", "v4_invalid_background_image")
        style["background_asset_id"] = import_image(bg_src, f"{path}.backgroundImage")
    for name in ("foreground", "background", "border_color", "border_bottom_color"):
        if name in style:
            style[name] = _normalize_color(style[name], f"{path}.{name}")
    return style, source, resolved_edges


def embedded_image_importer(store, rollback):
    """Import a raster FileReader data URL to this Master store's library."""
    asset_ids = {}

    def import_image(source, path):
        match = _RASTER_DATA_URL.fullmatch(source) if isinstance(source, str) else None
        _check(match is not None, path, "v4_unsupported_image_source")
        if source in asset_ids:
            return asset_ids[source]
        extension, encoded = match.groups()
        try:
            content = base64.b64decode(encoded, validate=True)
        except binascii.Error as exc:
            raise CompositionError(path, "v4_invalid_image_data") from exc
        _check(content.startswith(_RASTER_SIGNATURES[extension])
               and (extension != "webp" or content[8:12] == b"WEBP"),
               path, "v4_invalid_image_data")
        upload = ContentFile(content, name=f"v4-import.{extension}")
        asset = MediaAsset(store=store, image=upload)
        try:
            asset.full_clean()
        except ValidationError as exc:
            raise CompositionError(path, "v4_invalid_image_data") from exc
        asset.image.save(upload.name, upload, save=False)
        rollback.callback(asset.image.storage.delete, asset.image.name)
        asset.save()
        asset_ids[source] = asset.pk
        return asset.pk

    return import_image


def _props(kind, props, path, page_targets, import_image):
    if kind == "image":
        _check_keys(props, {"assetSrc", "alt", "objectFit"}, path, "v4_unsupported_image_props")
        _check(import_image is not None, path, "v4_image_import_unavailable")
        result = {"asset_id": import_image(props.get("assetSrc"), f"{path}.assetSrc"), "alt": props.get("alt", "")}
        if "objectFit" in props:
            result["object_fit"] = props["objectFit"]
        return result
    if kind in {"text", "heading"}:
        _check_keys(props, {"text"} if kind == "text" else {"text", "level"}, path, "v4_unsupported_props")
        result = {"text": props.get("text")}
        if "level" in props:
            _check(props["level"] in ("h1", "h2", "h3", "h4"), path, "v4_unsupported_heading_level")
            result["level"] = props["level"]
        return result
    if kind in LINK_TYPES | {"logo"}:
        _check_keys(props, {"text", "label", "href", "url", "linkMode", "pageTarget", "target", "icon", "platform"}, path, "v4_unsupported_link_props")
        target = props.get("pageTarget")
        _check(target is None or isinstance(target, str) and target in page_targets, path, "v4_unsupported_page_link")
        href = page_targets[target] if target else props.get("href") or props.get("url") or ("/" if kind == "logo" else None)
        _check(isinstance(href, str), path, "v4_missing_link")
        result = {"text": props.get("label") or props.get("text"),
                  "link": {"kind": "internal_path" if href.startswith("/") else "external_https", "value": href}}
        if kind == "logo":
            _check(result["link"]["kind"] == "internal_path", path, "v4_unsupported_logo_target")
            if result["text"] is None:
                del result["text"]
            return result
        icon = props.get("icon") or (props.get("platform") or "instagram" if kind == "social_link" else None)
        if icon not in (None, "none"):
            result["icon"] = composition_icon(icon)
            _check(result["icon"] is not None, path, "v4_unknown_icon")
        if "target" in props and result["link"]["kind"] == "external_https":
            _check(props["target"] in ("_self", "_blank"), path, "v4_unsupported_link_target")
            result["target"] = props["target"]
        return result
    if kind == "icon":
        _check_keys(props, {"key", "icon", "size", "label"}, path, "v4_unsupported_props")
        key = composition_icon(props.get("key") or props.get("icon") or "star")
        _check(key is not None, path, "v4_unknown_icon")
        return {"key": key, **{name: props[name] for name in ("size", "label") if name in props}}
    if kind in {"search", "account", "cart"}:
        _check_keys(props, {"placeholder"} if kind == "search" else {"label"}, path, "v4_unsupported_props")
        return props
    if kind == "product_image":
        _check_keys(props, {"objectFit"}, path, "v4_unsupported_props")
        return {"object_fit": props["objectFit"]} if "objectFit" in props else {}
    if kind == "add_to_cart":
        _check_keys(props, {"label"}, path, "v4_unsupported_props")
        return {"text": props["label"]} if "label" in props else {}
    if kind in COMMERCIAL_COMPONENTS:
        allowed = {
            "label", "empty_label", "button_label", "placeholder", "item_layout",
            "show_image", "show_title", "show_variant", "show_price", "show_old_price",
            "show_discount", "show_stock", "show_qty", "show_remove", "show_gift_wrap",
            "show_add_to_cart", "show_wishlist", "show_shipping", "show_tax", "columns",
            "data_source", "limit", "source_slug",
        }
        _check_keys(props, allowed, path, "v4_unsupported_props")
        return {k: props[k] for k in props if k in allowed}
    _check(not props, path, "v4_unsupported_props")
    return {}


def convert_v4_template(imported, *, import_image=None, product_slots=None):
    product_slots = {} if product_slots is None else product_slots
    _check(isinstance(product_slots, dict), "product_slots", "v4_invalid_product_slots")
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
                           "customFooter", "body", "nativeRole", "pageMode"}, path, "v4_unsupported_page_fields")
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
    colors = {}
    for key, value in system["colors"].items():
        _check(isinstance(key, str) and TOKEN_NAME.fullmatch(key), "designSystem.colors", "v4_invalid_color_token")
        path = f"designSystem.colors.{key}"
        value = _normalize_color(value, path)
        _check(isinstance(value, str) and HEX_COLOR.fullmatch(value), path, "v4_invalid_color")
        colors[key] = value
    typography_out = {}
    for field, role in (("bodyFont", "body"), ("headingFont", "heading")):
        if field in typography:
            key = font_key(typography[field])
            _check(key is not None, f"designSystem.typography.{field}", "v4_unsupported_typography")
            typography_out[role] = key
    document = {"schema_version": SCHEMA_VERSION, "regions": {}, "library": {}}
    component_ids = {}
    library_entries = []
    for key, kind in (("components", "component"), ("savedSections", "section")):
        entries = doc.get(key, [])
        _check(isinstance(entries, list), key, "v4_invalid_library")
        _check(len(library_entries) + len(entries) <= 32, key, "v4_invalid_library")
        seen_entries = set()
        for index, entry in enumerate(entries):
            path = f"{key}.{index}"
            _check_keys(entry, {"id", "name", "node"}, path, "v4_invalid_library")
            identity = entry.get("id")
            _check(isinstance(identity, str) and identity and identity not in seen_entries,
                   f"{path}.id", "v4_invalid_library_id")
            seen_entries.add(identity)
            new_id = str(uuid4())
            if kind == "component":
                component_ids[identity] = new_id
            library_entries.append((path, new_id, kind, entry))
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
        component_id = node.get("componentId")
        _check(component_id is None or isinstance(component_id, str) and component_id in component_ids,
               f"{path}.componentId", "v4_unknown_component")
        slot = node.get("productSlot")
        _check_keys(styles, {"base", "tablet", "mobile", "hover", "focus"}, path, "v4_unsupported_style_scope")
        _check(not styles.get("hover") and not styles.get("focus"), path, "v4_unsupported_interaction_style")
        new_id = str(uuid4())
        _check(isinstance(kind, str), path, "v4_invalid_element_type")
        container = kind in STRUCTURE_TYPES | {"container"}
        node_out = {"type": "container" if container else kind, "name": node.get("name")}
        nodes[new_id] = node_out
        if component_id is not None:
            node_out["component_source_id"] = component_ids[component_id]
        if slot is not None:
            slot_path = f"{path}.productSlot"
            _check(type(slot) is int and 0 <= slot <= 2**53 - 1 and (container or kind in PRODUCT_ELEMENTS),
                   slot_path, "v4_invalid_product_slot")
            node_out["product_slot"] = slot
            if str(slot) in product_slots and product_slots[str(slot)] not in (None, ""):
                product_id = product_slots[str(slot)]
                _check(type(product_id) is int and 1 <= product_id <= 2**53 - 1,
                       slot_path, "v4_unmapped_product_slot")
                node_out["product_id"] = product_id
        for flag in ("locked", "hidden"):
            if flag in node:
                node_out[flag] = node[flag]
        tracks = []
        if container:
            _check_keys(props, {"splitAxis"}, path, "v4_unsupported_container_props")
            mode = node.get("layoutMode")
            split = props.get("splitAxis")
            _check(mode in _LAYOUT and split in (None, "col", "row"), path, "v4_unsupported_layout")

            if kind in STRUCTURE_TYPES:
                node_out["structure"] = kind
            _check(len(children) <= MAX_TRACKS, path, "v4_track_limit")
            if mode == "free" and not split:
                cell_id = str(uuid4())
                tracks.append(cell_id)
                nodes[cell_id] = {"type": "cell", "children": [
                    convert(child, nodes, f"{path}.children.{index}", depth + 2)
                    for index, child in enumerate(children)
                ]}
            else:
                for index, child in enumerate(children or [None]):
                    cell_id = str(uuid4())
                    tracks.append(cell_id)
                    cells = [] if child is None else [convert(child, nodes, f"{path}.children.{index}", depth + 2)]
                    nodes[cell_id] = {"type": "cell", "children": cells}
            node_out["children"] = tracks
            node_out["layout"] = _equal_tracks(tracks, ("block" if split == "row" else "inline") if split else _LAYOUT[mode])
            if split == "row":
                node_out["layout"]["row_sizing"] = "proportional"
        else:
            _check(not children and isinstance(kind, str), path, "v4_invalid_leaf")
            node_out["props"] = _props(kind, props, path, page_targets, import_image)
        inherited_edges = {}
        for scope in ("base", "tablet", "mobile"):
            style, layout_options, inherited_edges = _style(
                styles.get(scope, {}), f"{path}.{scope}", import_image, inherited_edges=inherited_edges,
            )
            scope_hidden = layout_options.pop("hidden", None)
            if (container and mode == "grid" and not split) or kind in {"catalog_grid", "related_products"}:
                columns = layout_options.pop("gridColumns", None)
                grid_tracks = layout_options.pop("gridTracks", None)
                if grid_tracks:
                    _check(isinstance(grid_tracks, str), path, "v4_invalid_grid_tracks")
                    style["grid_tracks"] = grid_tracks.split()
                elif (container and scope == "base") or columns is not None:
                    style["grid_columns"] = 3 if columns is None else columns
            if container and scope == "base" and not split:
                style["flow"] = {"flex-col": "column", "flex-row": "row", "free": "free", "grid": "grid"}[mode]
            _check_keys(layout_options, {"splitWeights", "splitStack"} if container else set(), f"{path}.{scope}", "v4_unsupported_style")
            patch = node_out if scope == "base" else {}
            if scope != "base" and scope_hidden is not None:
                _check(type(scope_hidden) is bool, f"{path}.{scope}.hidden", "v4_invalid_hidden")
                patch["hidden"] = scope_hidden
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
                        if scope != "base":
                            patch.setdefault("style", {})["flow"] = "column"
                patch["layout"] = layout
            if scope != "base" and patch:
                node_out.setdefault("overrides", {})[scope] = patch
        return new_id

    if colors or typography_out:
        document["design_system"] = {"colors": colors, "typography": typography_out}
    def add_region(placement, node, path):
        nodes = {}
        root = convert(node, nodes, path)
        document["regions"][str(uuid4())] = {"placement": placement, "root": root, "nodes": nodes}

    add_region("shared_header", shared.get("header"), "sharedRegions.header")
    add_region("shared_footer", shared.get("footer"), "sharedRegions.footer")
    if (
        len(pages) == 1
        and all(pages[0].get(key) == "shared" for key in ("headerMode", "footerMode"))
        and not any(pages[0].get(key) is not None for key in ("customHeader", "customFooter"))
    ):
        add_region("home_start", pages[0].get("body"), "pages.0.body")
    else:
        document["pages"] = {}
        for index, page in enumerate(pages):
            path = f"pages.{index}"
            slug = page["slug"]
            entry = {"name": page.get("name")}
            if slug == PRODUCT_LIST_COMPOSITION_PATH:
                entry["native_listing"] = True
            if "nativeRole" in page:
                entry["native_role"] = page["nativeRole"]
            if "pageMode" in page:
                entry["page_mode"] = page["pageMode"]
            document["pages"][slug] = entry
            add_region(page_placement(slug, "body"), page.get("body"), f"{path}.body")
            for slot in ("header", "footer"):
                mode = page.get(slot + "Mode")
                node = page.get("custom" + slot.title())
                _check(mode in ("shared", "override", "hidden"), path, "v4_unsupported_page_regions")
                entry[slot] = mode
                if mode == "override" or node is not None:
                    add_region(page_placement(slug, slot), node, f"{path}.{slot}")
    for path, library_id, kind, entry in library_entries:
        nodes = {}
        root = convert(entry.get("node"), nodes, f"{path}.node")
        document["library"][library_id] = {"kind": kind, "name": entry.get("name"), "root": root, "nodes": nodes}
    metadata = {field: imported[field] for field in ("name", "industry", "style") if field in imported}
    metadata.setdefault("name", "قالب واردشده")
    return metadata, document
