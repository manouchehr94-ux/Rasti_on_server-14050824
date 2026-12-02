"""Shared rendering for version-owned composition regions."""
from django import template
from django.conf import settings

from apps.content.models import MediaAsset
from apps.core.premium_icons import icon_url
from apps.storefront_builder.composition_schema import CompositionError, validate_composition

register = template.Library()

_STYLE = {
    "foreground": ("color", ""),
    "background": ("background-color", ""),
    "gap_px": ("gap", "px"),
    "font_size_px": ("font-size", "px"),
    "font_weight": ("font-weight", ""),
    "align": ("text-align", ""),
}


def _styles(node):
    declarations = []
    for mode in ("base", "tablet", "mobile"):
        patch = node if mode == "base" else node.get("overrides", {}).get(mode, {})
        style = patch.get("style", {})
        for key, (property_name, unit) in _STYLE.items():
            value = f"{style[key]}{unit}" if key in style else "initial"
            declarations.append(f"--sfbc-{property_name}-{mode}:{value}")
        columns = rows = "initial"
        if "layout" in patch:
            layout = patch["layout"]
            tracks = " ".join(f"minmax(0,{track['weight']}fr)" for track in layout["tracks"])
            if layout["axis"] == "inline":
                columns, rows = tracks, "none"
            else:
                columns, rows = "minmax(0,1fr)", tracks
        declarations.extend((f"--sfbc-cols-{mode}:{columns}", f"--sfbc-rows-{mode}:{rows}"))
    return ";".join(declarations)


def _tree(nodes, node_id, assets):
    node = nodes[node_id]
    kind = node["type"]
    props = node.get("props", {})
    data = {"id": node_id, "kind": kind, "style": _styles(node), "props": props}
    if "children" in node:
        data["children"] = [_tree(nodes, child, assets) for child in node["children"]]
    if kind == "icon":
        data["image_url"] = icon_url(props["key"])
        data["alt"] = props.get("label", "")
    if kind == "image":
        data["image_url"] = assets[props["asset_id"]]
        data["alt"] = props["alt"]
    return data


@register.inclusion_tag("storefront_builder/composition/region.html")
def composition_region(store, version, mode="published"):
    if not settings.RASTISI_R4_COMPOSITION_ENABLED or not store or not version or not version.composition:
        return {}
    if version.layout.store_id != store.pk:
        return {}
    from apps.storefront_builder.services.composition_commands import _scoped_asset_ids

    document = version.composition
    if not isinstance(document.get("regions"), dict):
        return {}
    try:
        asset_ids = _scoped_asset_ids(store=store, document=document)
        validate_composition(document, asset_ids=asset_ids)
    except (CompositionError, AttributeError, KeyError, TypeError):
        return {}
    assets = {
        asset.pk: asset.image.url for asset in MediaAsset.objects.filter(store=store, pk__in=asset_ids) if asset.image
    }
    if asset_ids != assets.keys():
        return {}
    return {
        "regions": [
            {"id": region_id, "placement": region["placement"], "root": _tree(region["nodes"], region["root"], assets)}
            for region_id, region in document["regions"].items()
            if region["placement"] == "before_header" or mode == "editor"
        ],
        "editor": mode == "editor",
        "interactive": mode == "published",
    }
