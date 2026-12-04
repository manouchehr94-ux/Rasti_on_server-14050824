"""Shared rendering for version-owned composition regions."""
from django import template
from django.conf import settings

from apps.content.models import MediaAsset
from apps.core.premium_icons import icon_url
from apps.storefront_builder.composition_schema import CompositionError, validate_composition

register = template.Library()

_BUTTON_BOX = frozenset({"padding_px", "border_width_px", "radius_px", "width", "height"})

_STYLE = {
    "foreground": ("color", ""),
    "background": ("background-color", ""),
    "gap_px": ("gap", "px"),
    "font_size_px": ("font-size", "px"),
    "font_weight": ("font-weight", ""),
    "align": ("text-align", ""),
    "border_color": ("border-color", ""),
    "border_width_px": ("border-width", "px"),
    "radius_px": ("border-radius", "px"),
    "padding_px": ("padding", "px"),
    "margin_px": ("margin", "px"),
    "opacity_pct": ("opacity", "%"),
}
_SHADOWS = {"none": "none", "soft": "0 2px 8px #0002", "strong": "0 6px 20px #0004"}


def _row_sizing(node, layout, mode):
    if "row_sizing" in layout:
        return layout["row_sizing"]
    if mode == "base" or node["layout"]["axis"] == "block":
        return "proportional"
    weights = [track["weight"] for track in layout["tracks"]]
    base_weights = [track["weight"] for track in node["layout"]["tracks"]]
    # Older responsive documents stored edited proportions without a row-sizing flag.
    if weights != base_weights and max(weights) - min(weights) > 1:
        return "proportional"
    return "content"


def _dimension_properties(style, dimension, axis, mode):
    sizing = style.get(dimension)
    properties = dict.fromkeys(("size", "icon", "min", "max"), "initial")
    if sizing:
        sizing_mode = sizing["mode"]
        properties["size"] = {"hug": "fit-content", "fill": "100%"}.get(sizing_mode)
        if sizing_mode == "fixed":
            properties["size"] = f"{sizing['px']}px"
        properties["icon"] = "100%"
        if sizing_mode == "hug":
            properties["icon"] = "1.25em" if axis == "inline" else "auto"
        properties["min"] = f"{sizing.get('min_px', 0)}px"
        properties["max"] = "100%" if axis == "inline" else "none"
        if "max_px" in sizing:
            properties["max"] = f"{sizing['max_px']}px"
    return [f"--sfbc-{key}-{axis}-{mode}:{value}" for key, value in properties.items()]


def _styles(node):
    declarations = []
    for mode in ("base", "tablet", "mobile"):
        patch = node if mode == "base" else node.get("overrides", {}).get(mode, {})
        style = patch.get("style", {})
        for key, (property_name, unit) in _STYLE.items():
            value = f"{style[key]}{unit}" if key in style else "initial"
            declarations.append(f"--sfbc-{property_name}-{mode}:{value}")
        legacy_label = not _BUTTON_BOX.intersection(style)
        label_default = "initial" if legacy_label else "0"
        declarations.extend((f"--sfbc-label-padding-{mode}:{label_default}", f"--sfbc-label-border-{mode}:{label_default}"))
        declarations.append(f"--sfbc-shadow-{mode}:{_SHADOWS.get(style.get('shadow'), 'initial')}")
        size_mode = style.get("height", {}).get("mode")
        cell_align = {None: "initial", "hug": "start", "fixed": "stretch", "fill": "stretch"}[size_mode]
        declarations.append(f"--sfbc-cell-align-{mode}:{cell_align}")
        for dimension, axis in (("width", "inline"), ("height", "block")):
            declarations.extend(_dimension_properties(style, dimension, axis, mode))
        columns = rows = row_sizing = "initial"
        if "layout" in patch:
            layout = patch["layout"]
            tracks = " ".join(f"minmax(0,{track['weight']}fr)" for track in layout["tracks"])
            if layout["axis"] == "inline":
                columns, rows, row_sizing = tracks, "none", "inline"
            else:
                row_sizing = _row_sizing(node, layout, mode)
                rows = tracks if row_sizing == "proportional" else "auto"
                columns = "minmax(0,1fr)"
        declarations.extend((
            f"--sfbc-cols-{mode}:{columns}", f"--sfbc-rows-{mode}:{rows}", f"--sfbc-row-sizing-{mode}:{row_sizing}",
        ))
    return ";".join(declarations)


def _tree(nodes, node_id, assets):
    node = nodes[node_id]
    kind = node["type"]
    props = node.get("props", {})
    data = {"id": node_id, "kind": kind, "style": _styles(node), "props": props}
    if "structure" in node:
        data["structure"] = node["structure"]
    if kind == "button":
        data["sized"] = any(
            _BUTTON_BOX.intersection(patch.get("style", {}))
            for patch in (node, *node.get("overrides", {}).values())
        )
    if "children" in node:
        data["children"] = [_tree(nodes, child, assets) for child in node["children"]]
    if kind == "icon":
        data["image_url"] = icon_url(props["key"])
        data["alt"] = props.get("label", "")
    if kind == "image":
        data["image_url"] = assets[props["asset_id"]]
        data["alt"] = props["alt"]
    return data


@register.simple_tag(takes_context=True)
def composition_region(context, store, version, mode="published", placement="before_header"):
    from django.template.loader import render_to_string
    from django.utils.safestring import mark_safe
    if not settings.RASTISI_R4_COMPOSITION_ENABLED or not store or not version or not version.composition:
        return ""
    if version.layout.store_id != store.pk:
        return ""
    from apps.storefront_builder.services.composition_commands import _scoped_asset_ids

    document = version.composition
    if not isinstance(document.get("regions"), dict):
        return ""
    requested = [
        (region_id, region)
        for region_id, region in document["regions"].items()
        if isinstance(region, dict) and (
            region.get("placement") == placement or (
                placement == "before_header" and mode == "editor" and region.get("placement") == "unplaced"
            )
        )
    ]
    if not requested:
        return ""
    try:
        asset_ids = _scoped_asset_ids(store=store, document=document)
        validate_composition(document, asset_ids=asset_ids)
    except (CompositionError, AttributeError, KeyError, TypeError):
        return ""
    assets = {
        asset.pk: asset.image.url for asset in MediaAsset.objects.filter(store=store, pk__in=asset_ids) if asset.image
    }
    if asset_ids != assets.keys():
        return ""
    regions = [
        {"id": region_id, "placement": region["placement"], "root": _tree(region["nodes"], region["root"], assets)}
        for region_id, region in requested
    ]
    return mark_safe(render_to_string("storefront_builder/composition/region.html", {
        **context.flatten(), "regions": regions, "editor": mode == "editor", "interactive": mode == "published",
        "is_live_storefront": mode == "published", "is_builder_preview": mode != "published",
    }))
