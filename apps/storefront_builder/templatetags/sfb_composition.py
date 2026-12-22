"""Shared rendering for version-owned composition regions."""
from django import template
from django.conf import settings

from apps.content.models import MediaAsset
from apps.core.premium_icons import icon_url
from apps.storefront_builder.composition_design import design_declarations, style_color
from apps.storefront_builder.composition_navigation import SOCIAL_ICONS, composition_icon
from apps.storefront_builder.composition_schema import COMMERCIAL_COMPONENTS, PRODUCT_ELEMENTS, CompositionError, validate_composition

from apps.storefront_builder.composition_style import extended_style_declarations

register = template.Library()

_BUTTON_BOX = frozenset({"padding_px", "padding_edges", "border_width_px", "radius_px", "radius_corners", "width", "height"})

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
    "x_px": ("x", "px"),
    "y_px": ("y", "px"),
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


def _styles(node, assets=None):
    declarations = []
    for mode in ("base", "tablet", "mobile"):
        patch = node if mode == "base" else node.get("overrides", {}).get(mode, {})
        style = patch.get("style", {})
        for key, (property_name, unit) in _STYLE.items():
            value = f"{style_color(style[key])}{unit}" if key in style else "initial"
            declarations.append(f"--sfbc-{property_name}-{mode}:{value}")
        declarations.extend(extended_style_declarations(style, mode))
        legacy_label = not _BUTTON_BOX.intersection(style)
        label_default = "initial" if legacy_label else "0"
        declarations.extend((f"--sfbc-label-padding-{mode}:{label_default}", f"--sfbc-label-border-{mode}:{label_default}"))
        declarations.append(f"--sfbc-shadow-{mode}:{_SHADOWS.get(style.get('shadow'), 'initial')}")
        size_mode = style.get("height", {}).get("mode")
        cell_align = {None: "initial", "hug": "start", "fixed": "stretch", "fill": "stretch"}[size_mode]
        declarations.append(f"--sfbc-cell-align-{mode}:{cell_align}")
        if "background_asset_id" in style and assets and style["background_asset_id"] in assets:
            bg_url = assets[style["background_asset_id"]]
            declarations.append(f"--sfbc-v4-bg-image-{mode}:url('{bg_url}')")
        else:
            declarations.append(f"--sfbc-v4-bg-image-{mode}:initial")
        for dimension, axis in (("width", "inline"), ("height", "block")):
            declarations.extend(_dimension_properties(style, dimension, axis, mode))
        columns = rows = row_sizing = "initial"
        if "layout" in patch:
            layout = patch["layout"]
            tracks = " ".join(f"minmax(0,{track['weight']}fr)" for track in layout["tracks"])
            if layout["axis"] != "block":
                columns, rows, row_sizing = tracks, "none", "inline"
            else:
                row_sizing = _row_sizing(node, layout, mode)
                rows = tracks if row_sizing == "proportional" else "auto"
                columns = "minmax(0,1fr)"
        declarations.extend((
            f"--sfbc-cols-{mode}:{columns}", f"--sfbc-rows-{mode}:{rows}", f"--sfbc-row-sizing-{mode}:{row_sizing}",
        ))
    return ";".join(declarations)


def _cell_modes(container):
    modes = {}
    base_axis = container["layout"]["axis"]
    base_height = container.get("style", {}).get("height", {})
    for mode in ("base", "tablet", "mobile"):
        patch = container if mode == "base" else container.get("overrides", {}).get(mode, {})
        axis = patch.get("layout", {}).get("axis", base_axis)
        height = patch.get("style", {}).get("height", base_height)
        modes[mode] = (axis, height.get("mode") == "fixed")
    return modes


def _cell_layout(modes):
    css = []
    for mode, (axis, fixed_height) in modes.items():
        free = axis == "free"
        row = axis == "flex_row"
        css.extend((
            f"--sfbc-cell-display-{mode}:{'flex' if row else 'grid'}",
            f"--sfbc-cell-min-{mode}:{'180px' if free and not fixed_height else '0px'}",
            f"--sfbc-cell-gap-{mode}:{'inherit' if row else '0px'}",
            f"--sfbc-cell-items-{mode}:{'center' if row else 'normal'}",
            f"--sfbc-cell-overflow-{mode}:{'clip' if free else 'visible'}",
            f"--sfbc-cell-position-{mode}:{'relative' if free else 'static'}",
            f"--sfbc-child-position-{mode}:{'absolute' if free else 'static'}",
        ))
    return ";".join(css)




def _tree_descendant_kinds(tree_node):
    kinds = []
    for child in tree_node.get("children") or ():
        kinds.append(child.get("kind"))
        kinds.extend(_tree_descendant_kinds(child))
    return kinds


def _is_mobile_hidden(node):
    if not isinstance(node, dict):
        return False
    overrides = node.get("overrides") or {}
    mob_ov = overrides.get("mobile") or {}
    if "hidden" in mob_ov:
        return bool(mob_ov["hidden"])
    tab_ov = overrides.get("tablet") or {}
    if "hidden" in tab_ov:
        return bool(tab_ov["hidden"])
    return bool(node.get("hidden"))


def _has_excessive_horizontal_padding(style):
    if not isinstance(style, dict):
        return False
    pad_px = style.get("padding_px")
    if isinstance(pad_px, (int, float)) and pad_px > 24:
        return True
    pad_edges = style.get("padding_edges")
    if isinstance(pad_edges, list) and len(pad_edges) == 4:
        return any(isinstance(pad_edges[idx], (int, float)) and pad_edges[idx] > 24 for idx in (1, 3))
    if isinstance(pad_edges, dict):
        return any(
            isinstance(pad_edges.get(side), (int, float)) and pad_edges[side] > 24
            for side in ("left", "right", "inline_start", "inline_end")
        )
    return False


def _annotate_responsive_safety(region_nodes, tree_node, *, is_header=False, has_mobile_nav=False, authored_nav_count=0):
    """Add non-destructive runtime safety flags for legacy, edited, and newly imported documents.

    Respects the base -> tablet -> mobile CSS inheritance cascade so valid tablet-inherited
    overrides are never clobbered on mobile.
    """
    raw = region_nodes.get(tree_node["id"]) or {}
    overrides = raw.get("overrides") or {}
    tab_override = overrides.get("tablet") or {}
    tab_style = tab_override.get("style") or {}
    tab_layout = tab_override.get("layout") or {}
    mob_override = overrides.get("mobile") or {}
    mob_style = mob_override.get("style") or {}
    mob_layout = mob_override.get("layout") or {}
    base_style = raw.get("style") or {}
    eff_mob_style = {**base_style, **tab_style, **mob_style}
    eff_mob_layout = {**(raw.get("layout") or {}), **tab_layout, **mob_layout}
    kind = tree_node.get("kind")
    structure = tree_node.get("structure")

    # 1. Header multi-row desktop navigation -> compact mobile disclosure on <= 767px
    if is_header and mob_override.get("hidden") is not False and kind == "container":
        is_menu_struct = structure == "menu"
        if not is_menu_struct:
            desc_kinds = _tree_descendant_kinds(tree_node)
            nav_link_count = sum(1 for k in desc_kinds if k in {"menu_item", "link"})
            non_nav_hdr = any(
                k in {"logo", "search", "cart", "account", "catalog_grid", "image", "heading", "mobile_nav"}
                for k in desc_kinds
            )
            is_menu_struct = nav_link_count >= 4 and not non_nav_hdr
        if is_menu_struct:
            if not has_mobile_nav and authored_nav_count >= 4:
                tree_node["legacy_mobile_nav"] = True
                has_mobile_nav = True
            elif has_mobile_nav:
                tree_node["legacy_collapse_only"] = True

    # 2. Auto-stack multi-column desktop containers unless mobile/tablet already stacks them
    eff_cols = eff_mob_style.get("grid_columns")
    eff_tracks = eff_mob_layout.get("tracks") or []
    eff_axis = eff_mob_layout.get("axis")
    eff_flow = eff_mob_style.get("flow")
    already_stacked = (
        eff_cols == 1
        or eff_axis == "block"
        or eff_flow == "column"
        or eff_mob_style.get("flex_direction") == "column"
    )
    if (
        kind == "container"
        and structure != "menu"
        and not tree_node.get("legacy_mobile_nav")
        and not tree_node.get("legacy_collapse_only")
        and not already_stacked
        and "grid_columns" not in mob_style
        and "axis" not in mob_layout
        and "flex_direction" not in mob_style
    ):
        is_multi_col = (
            (isinstance(eff_cols, int) and eff_cols >= 2)
            or (len(eff_tracks) >= 2 and eff_axis != "block")
        )
        if is_multi_col:
            desc_kinds = _tree_descendant_kinds(tree_node)
            compact_utility = (
                len(desc_kinds) <= 6
                and all(k in {"cell", "icon", "button", "cart", "account", "wishlist", "social_link", "link"} for k in desc_kinds)
            )
            if structure == "section" or not compact_utility:
                tree_node["auto_stack_mobile"] = True

    # 3. Clamp excessive fixed/min heights on mobile when no explicit mobile height override exists
    if kind in {"container", "cell", "spacer"} and "height" not in mob_style:
        eff_h = eff_mob_style.get("height") or {}
        h_px = eff_h.get("px") if isinstance(eff_h, dict) else None
        h_min = eff_h.get("min_px") if isinstance(eff_h, dict) else None
        if (isinstance(h_px, (int, float)) and h_px >= 180) or (isinstance(h_min, (int, float)) and h_min >= 180):
            tree_node["mobile_clamp_height"] = True

    # 4. Clamp excessive fixed inline width (> 320px) on mobile when no mobile width override exists
    if "width" not in mob_style:
        eff_w = eff_mob_style.get("width") or {}
        w_px = eff_w.get("px") if isinstance(eff_w, dict) else None
        w_min = eff_w.get("min_px") if isinstance(eff_w, dict) else None
        if (isinstance(w_px, (int, float)) and w_px > 320) or (isinstance(w_min, (int, float)) and w_min > 320):
            tree_node["mobile_clamp_width"] = True

    # 5. Clamp excessive horizontal padding (> 24px) on mobile when neither mobile nor tablet reduced it
    if kind in {"container", "cell"} and "padding_px" not in mob_style and "padding_edges" not in mob_style:
        if _has_excessive_horizontal_padding(eff_mob_style):
            tree_node["mobile_clamp_pad"] = True

    for child in tree_node.get("children") or ():
        has_mobile_nav = _annotate_responsive_safety(
            region_nodes,
            child,
            is_header=is_header,
            has_mobile_nav=has_mobile_nav,
            authored_nav_count=authored_nav_count,
        )
    return has_mobile_nav


def _extract_authored_nav_items(document, requested):
    """Extract authored header navigation hierarchy and authorized destinations for mobile_nav."""
    if not isinstance(document, dict) or not isinstance(document.get("regions"), dict):
        return []
    header_regions = []
    for _, region in requested:
        pl = region.get("placement", "")
        if pl == "shared_header" or pl.endswith(":header"):
            header_regions.append(region)
    if not header_regions:
        for region in document["regions"].values():
            if isinstance(region, dict) and region.get("placement") == "shared_header":
                header_regions.append(region)

    def _collect_links(nodes, nid, seen):
        if nid in seen or nid not in nodes:
            return []
        seen.add(nid)
        node = nodes[nid]
        if not isinstance(node, dict):
            return []
        kind = node.get("type")
        props = node.get("props") or {}
        if kind in {"menu_item", "link", "button"} and isinstance(props.get("link"), dict):
            link = props["link"]
            href = (link.get("value") or "").strip()
            text = (props.get("text") or "").strip()
            if href and text:
                return [{
                    "text": text,
                    "href": href,
                    "kind": link.get("kind", "internal_path"),
                    "target": props.get("target", "_self"),
                    "children": [],
                }]
        items = []
        for cid in node.get("children") or ():
            items.extend(_collect_links(nodes, cid, seen))
        return items

    extracted = []
    seen_hrefs = set()
    for region in header_regions:
        nodes = region.get("nodes") or {}
        # Prefer explicit menu-structured containers first so header buttons/logos aren't duplicated
        menu_roots = [
            nid for nid, node in nodes.items()
            if isinstance(node, dict) and node.get("structure") == "menu"
        ]
        if not menu_roots:
            # Fallback to menu_item nodes anywhere in header
            menu_roots = [
                nid for nid, node in nodes.items()
                if isinstance(node, dict) and node.get("type") == "menu_item"
            ]
        seen = set()
        for root_id in menu_roots:
            root_node = nodes.get(root_id) or {}
            # Check for nested menu groups inside a menu container
            child_ids = root_node.get("children") or ()
            if root_node.get("structure") == "menu" and child_ids:
                for cid in child_ids:
                    cnode = nodes.get(cid) or {}
                    links = _collect_links(nodes, cid, seen)
                    if len(links) > 1 and cnode.get("type") in {"container", "cell"}:
                        group_parent = links[0]
                        group_parent["children"] = links[1:]
                        key = (group_parent["text"], group_parent["href"])
                        if key not in seen_hrefs:
                            seen_hrefs.add(key)
                            extracted.append(group_parent)
                    else:
                        for item in links:
                            key = (item["text"], item["href"])
                            if key not in seen_hrefs:
                                seen_hrefs.add(key)
                                extracted.append(item)
            else:
                for item in _collect_links(nodes, root_id, seen):
                    key = (item["text"], item["href"])
                    if key not in seen_hrefs:
                        seen_hrefs.add(key)
                        extracted.append(item)
    return extracted


def _resolve_catalog_grid_products(store, props, *, live_products=None, mode="published", preflight=False):
    """Resolve authorized store products for a catalog_grid node.

    Returns ``None`` when runtime store context is unavailable (e.g. preflight preview
    or missing store). Returns a ``list`` (possibly empty ``[]``) for any valid resolved
    query so intentionally empty search, category, brand, collection, or discounted
    results remain empty and never fall back to unrelated products.
    """
    if preflight or store is None:
        return None
    from apps.catalog.services.availability_service import annotate_availability
    from apps.catalog.services.product_publish_service import storefront_listing_products

    data_source = (props or {}).get("data_source") or "auto"
    source_slug = ((props or {}).get("source_slug") or "").strip()
    try:
        limit = int((props or {}).get("limit") or 6)
    except (TypeError, ValueError):
        limit = 6
    limit = max(1, min(limit, 24))

    # On live listing/search/paginated pages with default data_source="auto", preserve
    # the view's filtered/paginated collection even when it is intentionally empty.
    if mode == "published" and data_source == "auto" and live_products is not None:
        return list(live_products)

    qs = storefront_listing_products(store).select_related("brand", "store", "category")
    if data_source == "newest":
        qs = qs.order_by("-created_at", "-pk")
    elif data_source == "bestsellers":
        qs = qs.order_by("-sold_count", "-created_at", "-pk")
    elif data_source == "discounted":
        qs = qs.filter(discount_percent__gt=0).order_by("-discount_percent", "-created_at", "-pk")
    elif data_source == "category":
        if not source_slug:
            return []
        qs = qs.filter(category__slug=source_slug).order_by("-created_at", "-pk")
    elif data_source == "brand":
        if not source_slug:
            return []
        qs = qs.filter(brand__slug=source_slug).order_by("-created_at", "-pk")
    elif data_source == "collection":
        if not source_slug:
            return []
        qs = qs.filter(collection_items__collection__slug=source_slug, collection_items__collection__is_active=True).distinct().order_by("-created_at", "-pk")
    else:
        qs = qs.order_by("-created_at", "-pk")

    return list(annotate_availability(qs[:limit]).prefetch_related("images"))


def _tree(nodes, node_id, assets, products, cell_modes=None, inherited_product=None, scope=None, inherited_slot=None, runtime_product=None, slot_products=None, catalog_resolver=None):
    node = nodes[node_id]
    kind = node["type"]
    props = node.get("props", {})
    base_hidden = bool(node.get("hidden", False))
    overrides = node.get("overrides", {})
    tablet_hidden = overrides.get("tablet", {}).get("hidden", base_hidden)
    mobile_hidden = overrides.get("mobile", {}).get("hidden", tablet_hidden)
    base_self_block = bool((node.get("style") or {}).get("self_block_align"))
    tablet_self_block = bool((overrides.get("tablet", {}).get("style") or {}).get("self_block_align")) or base_self_block
    mobile_self_block = bool((overrides.get("mobile", {}).get("style") or {}).get("self_block_align")) or tablet_self_block
    data = {
        "id": node_id,
        "kind": kind,
        "style": _styles(node, assets),
        "props": props,
        "hidden": base_hidden,
        "always_hidden": base_hidden and tablet_hidden and mobile_hidden,
        "hidden_base": base_hidden,
        "hidden_tablet": tablet_hidden,
        "hidden_mobile": mobile_hidden,
        "self_block_base": base_self_block,
        "self_block_tablet": tablet_self_block,
        "self_block_mobile": mobile_self_block,
    }
    if "structure" in node:
        data["structure"] = node["structure"]
    if kind == "button":
        data["sized"] = any(
            _BUTTON_BOX.intersection(patch.get("style", {}))
            for patch in (node, *node.get("overrides", {}).values())
        )
    product_id = node.get("product_id", inherited_product)
    product_slot = node.get("product_slot", inherited_slot)
    if kind == "container" and (scope is None or "product_id" in node or "product_slot" in node):
        scope = node_id
    if kind in COMMERCIAL_COMPONENTS:
        data["commercial_component"] = True
        if kind in {"catalog_grid", "related_products"} and catalog_resolver is not None:
            resolved_catalog = catalog_resolver(kind, props)
            data["catalog_resolved"] = resolved_catalog is not None
            data["catalog_products"] = resolved_catalog if resolved_catalog is not None else ()
    if kind in PRODUCT_ELEMENTS:
        data["product_element"] = True
        if runtime_product is not None:
            data["product"], data["card"] = runtime_product
            data["product_scope"] = scope
        elif product_id in products:
            data["product"], data["card"] = products[product_id]
            data["product_scope"] = scope
        elif product_slot is not None and slot_products and product_slot in slot_products:
            data["product"], data["card"] = slot_products[product_slot]
            data["product_scope"] = scope
            data["product_slot"] = product_slot
        elif product_slot is not None:
            data["product_slot"] = product_slot
    if kind == "cell" and cell_modes:
        data["style"] += ";" + _cell_layout(cell_modes)
        children = node.get("children", ())
        if len(children) == 1:
            child = nodes[children[0]]
            for mode in ("base", "tablet", "mobile"):
                patch = child if mode == "base" else child.get("overrides", {}).get(mode, {})
                spans = {key: value for key, value in patch.get("style", {}).items()
                         if key in {"column_span", "row_span", "order"}}
                if spans:
                    data["style"] += ";" + ";".join(extended_style_declarations(spans, mode))
    if "children" in node:
        modes = _cell_modes(node) if kind == "container" else None
        data["children"] = [_tree(nodes, child, assets, products, modes, product_id, scope, product_slot, runtime_product, slot_products, catalog_resolver) for child in node["children"]]
    if kind == "icon" or "icon" in props:
        key = composition_icon(props["key"] if kind == "icon" else props["icon"])
        data["icon_size"] = props.get("size") if kind == "icon" else 16
        if key in SOCIAL_ICONS:
            data["social_icon"] = key
        else:
            data["icon_url"] = icon_url(key)
        if kind == "icon":
            data["alt"] = props.get("label", "")
    if kind == "image":
        data["image_url"] = assets[props["asset_id"]]
        data["alt"] = props["alt"]
    return data


def _variant_choices(product):
    from apps.catalog.services.storefront_variant_service import build_variant_selector_context

    selector = build_variant_selector_context(product)
    if selector["mode"] == "multi_axis":
        return {
            "axes": selector["axes"], "default_key": selector["default_key"],
            "matrix": {
                key: {field: variant[field] for field in (
                    "variant_id", "price", "regular_price", "savings", "stock", "is_purchasable", "image_url",
                )}
                for key, variant in selector["matrix"].items()
            },
        }
    return [
        (value["id"], f"{group['label']}: {value['label']}")
        for group in selector["groups"] for value in group["values"] if value["is_purchasable"]
    ]


def _pair_variant_selectors(root, choices):
    pickers, targets = {}, []

    def visit(node):
        if node["hidden"]:
            return
        product = node.get("product")
        if product and product.is_variable and not node["card"].is_price_inquiry:
            key = (node["product_scope"], product.pk)
            if node["kind"] == "product_variants" and key not in pickers:
                if product.pk not in choices:
                    choices[product.pk] = _variant_choices(product)
                if choices[product.pk]:
                    variant_data = choices[product.pk]
                    picker_id = "composition-variant-" + node["id"]
                    if isinstance(variant_data, dict):
                        node["variant_axes"] = variant_data["axes"]
                        node["variant_matrix"] = variant_data
                        node["variant_data_id"] = picker_id + "-data"
                    else:
                        node["variants"] = variant_data
                    pickers[key] = (picker_id, isinstance(variant_data, dict))
            else:
                targets.append((key, node))
        for child in node.get("children", ()):
            visit(child)

    visit(root)
    for key, node in targets:
        picker = pickers.get(key)
        if picker:
            if node["kind"] == "add_to_cart":
                node["variant_selector"] = picker[0]
            if picker[1]:
                node["variant_target"] = picker[0]


@register.simple_tag(takes_context=True)
def composition_region(context, store, version, mode="published", placement="before_header"):
    if not version or not store or version.layout.store_id != store.pk:
        return ""
    return composition_document_region(context, store, version.composition, mode, placement)


@register.simple_tag(takes_context=True)
def composition_document_region(context, store, document, mode, placement, media_store=None):
    from django.template.loader import render_to_string
    from django.utils.safestring import mark_safe

    from apps.storefront_builder.services.composition_commands import _scoped_asset_ids

    if not settings.RASTISI_R4_COMPOSITION_ENABLED or not store or not document:
        return ""
    if not isinstance(document.get("regions"), dict):
        return ""
    placements = set(placement) if isinstance(placement, (list, tuple, set, frozenset)) else {placement}
    requested = [
        (idx, region_id, region)
        for idx, (region_id, region) in enumerate(document["regions"].items())
        if isinstance(region, dict) and (
            region.get("placement") in placements or (
                "before_header" in placements and mode == "editor" and region.get("placement") == "unplaced"
            )
        )
    ]
    requested.sort(key=lambda item: (item[2].get("order", 0) if isinstance(item[2].get("order"), int) else 0, item[0]))
    requested = [(region_id, region) for _idx, region_id, region in requested]
    if not requested:
        return ""
    preflight_assets = context.get("preflight_assets")
    if isinstance(preflight_assets, dict):
        # Temporary preflight preview: resolve ONLY from the tenant/user/scope-isolated
        # temporary asset map and NEVER query persistent MediaAsset records.
        allowed_ids = {int(k) for k in preflight_assets.keys()}
        try:
            validate_composition(document, asset_ids=allowed_ids)
        except (CompositionError, AttributeError, KeyError, TypeError):
            return ""
        assets = {int(k): v for k, v in preflight_assets.items()}
    else:
        media_store = media_store or store
        media_stores = tuple(media_store) if isinstance(media_store, (list, tuple, set)) else (media_store,)
        try:
            asset_ids = _scoped_asset_ids(store=media_stores, document=document)
            validate_composition(document, asset_ids=asset_ids)
        except (CompositionError, AttributeError, KeyError, TypeError):
            return ""
        assets = {
            asset.pk: asset.image.url for asset in MediaAsset.objects.filter(store__in=media_stores, pk__in=asset_ids) if asset.image
        }
        if asset_ids != assets.keys():
            return ""
    from apps.catalog.services.availability_service import annotate_availability
    from apps.catalog.services.product_card_service import build_product_card_data
    from apps.catalog.services.product_publish_service import storefront_listing_products

    product_ids = {
        node["product_id"] for _, region in requested for node in region["nodes"].values() if "product_id" in node
    }
    products = {}
    if product_ids:
        rows = storefront_listing_products(store).filter(pk__in=product_ids).select_related("brand", "store")
        products = {
            product.pk: (product, build_product_card_data(product))
            for product in annotate_availability(rows).prefetch_related("images")
        }
    runtime_product_tuple = None
    ctx_product = context.get("product")
    if mode == "published" and ctx_product is not None and getattr(ctx_product, "store_id", None) == store.pk:
        annotated = list(annotate_availability(storefront_listing_products(store).filter(pk=ctx_product.pk).select_related("brand", "store")).prefetch_related("images"))
        if annotated:
            rp = annotated[0]
            runtime_product_tuple = (rp, build_product_card_data(rp))

    # In published storefronts, automatically resolve unbound product_slot indices to distinct authorized
    # store products so repeating catalogue cards never repeat one fixed product or leak sample values.
    slot_products = {}
    if mode == "published" and not isinstance(preflight_assets, dict):
        slot_indices = sorted({
            node["product_slot"]
            for _, region in requested
            for node in region["nodes"].values()
            if "product_slot" in node and "product_id" not in node and isinstance(node["product_slot"], int)
        })
        if slot_indices:
            max_slot = max(slot_indices) + 1
            slot_qs = storefront_listing_products(store).select_related("brand", "store", "category").order_by("-created_at", "-pk")[:max_slot]
            slot_rows = list(annotate_availability(slot_qs).prefetch_related("images"))
            for idx in slot_indices:
                if 0 <= idx < len(slot_rows):
                    p_obj = slot_rows[idx]
                    slot_products[idx] = (p_obj, build_product_card_data(p_obj))

    flat_early = context.flatten()
    if "products" in flat_early and flat_early["products"] is not None:
        live_products_ctx = flat_early["products"]
    elif "page_obj" in flat_early and flat_early["page_obj"] is not None:
        live_products_ctx = flat_early["page_obj"]
    else:
        live_products_ctx = None
    live_related_ctx = (
        flat_early["related_products"]
        if ("related_products" in flat_early and flat_early["related_products"] is not None)
        else None
    )
    is_preflight = isinstance(preflight_assets, dict)
    _catalog_cache = {}

    def _catalog_resolver(kind, node_props):
        if is_preflight or store is None:
            return None
        if kind == "related_products":
            if mode == "published" and live_related_ctx is not None:
                return list(live_related_ctx)
            if mode == "published" and ctx_product is not None:
                try:
                    rel_limit = max(1, min(int((node_props or {}).get("limit") or 6), 24))
                except (TypeError, ValueError):
                    rel_limit = 6
                key = ("related", getattr(ctx_product, "pk", None), rel_limit)
                if key not in _catalog_cache:
                    rqs = storefront_listing_products(store).exclude(pk=ctx_product.pk).select_related("brand", "store", "category").order_by("-created_at", "-pk")[:rel_limit]
                    _catalog_cache[key] = list(annotate_availability(rqs).prefetch_related("images"))
                return _catalog_cache[key]
        key = (kind, (node_props or {}).get("data_source", "auto"), (node_props or {}).get("source_slug", ""), (node_props or {}).get("limit", 6))
        if key not in _catalog_cache:
            _catalog_cache[key] = _resolve_catalog_grid_products(
                store, node_props, live_products=live_products_ctx if mode == "published" else None, mode=mode, preflight=is_preflight,
            )
        return _catalog_cache[key]

    design_style = design_declarations(document)
    regions = [
        {
            "design_style": design_style,
            "id": region_id,
            "placement": region["placement"],
            "root": _tree(
                region["nodes"],
                region["root"],
                assets,
                products,
                runtime_product=runtime_product_tuple if region["placement"] == "page:/product-detail:body" else None,
                slot_products=slot_products,
                catalog_resolver=_catalog_resolver,
            ),
        }
        for region_id, region in requested
    ]
    choices = {}
    for region in regions:
        _pair_variant_selectors(region["root"], choices)

    flat = flat_early
    authored_nav_items = _extract_authored_nav_items(document, requested)
    region_node_maps = {rid: reg.get("nodes") or {} for rid, reg in requested}
    for region in regions:
        rnodes = region_node_maps.get(region["id"], {})
        is_hdr = region["placement"] == "shared_header" or region["placement"].endswith(":header")
        has_mnav = any(
            isinstance(n, dict) and n.get("type") == "mobile_nav" and not _is_mobile_hidden(n)
            for n in rnodes.values()
        )
        _annotate_responsive_safety(
            rnodes,
            region["root"],
            is_header=is_hdr,
            has_mobile_nav=has_mnav,
            authored_nav_count=len(authored_nav_items),
        )
    if mode == "published":
        req_obj = flat.get("request")
        preserved_qs = ""
        if req_obj is not None and hasattr(req_obj, "GET"):
            qcopy = req_obj.GET.copy()
            qcopy.pop("page", None)
            encoded = qcopy.urlencode()
            if encoded:
                preserved_qs = "&" + encoded
        commercial = {
            "live": True,
            "sample": False,
            "store": store,
            "request": req_obj,
            "preserved_qs": preserved_qs,
            "is_empty": flat.get("is_empty", False),
            "readiness": flat.get("readiness", {"can_place_order": True, "blockers": []}),
            "savings": flat.get("savings", 0),
            "free_shipping_threshold": flat.get("SHOP_FREE_SHIPPING_THRESHOLD", 0),
            "cart": flat.get("cart"),
            "cart_items": flat.get("cart_items", ()),
            "totals": flat.get("totals", {}),
            "item_count": flat.get("item_count", 0),
            "gift_wrap": flat.get("gift_wrap", {}),
            "address_form": flat.get("address_form"),
            "shipping_rows": flat.get("shipping_rows", ()),
            "payment_rows": flat.get("payment_rows", ()),
            "coupon": flat.get("coupon"),
            "coupon_error": flat.get("coupon_error"),
            "coupon_input": flat.get("coupon_input", ""),
            "customer": flat.get("customer"),
            "profile_form": flat.get("profile_form"),
            "addresses": flat.get("addresses", ()),
            "product": ctx_product,
            "product_images": flat.get("gallery_slides", ()),
            "product_attributes": flat.get("product_attributes", ()),
            "related_products": flat.get("related_products", ()),
            "products": flat.get("products", flat.get("page_obj", ())),
            "page_obj": flat.get("page_obj"),
            "categories": flat.get("categories", flat.get("top_level_categories", ())),
            "brands": flat.get("brands", ()),
            "posts": flat.get("posts", flat.get("page_obj", ())),
            "post": flat.get("post"),
            "orders": flat.get("orders", ()),
            "order": flat.get("order"),
            "wishlist_items": flat.get("wishlist_items", ()),
            "authored_nav_items": authored_nav_items,
        }
    else:
        store_products = ()
        if not isinstance(preflight_assets, dict):
            has_catalog_widget = any(
                node.get("type") in {"catalog_grid", "related_products"}
                for _, region in requested
                for node in region.get("nodes", {}).values()
            )
            if has_catalog_widget:
                preview_qs = storefront_listing_products(store).select_related("brand", "store", "category")[:6]
                store_products = list(annotate_availability(preview_qs).prefetch_related("images"))
        commercial = {
            "live": False,
            "sample": True,
            "store": store,
            "store_products": store_products,
            "has_store_products": bool(store_products),
            "authored_nav_items": authored_nav_items,
            "sample_cart_items": [
                {"title": "پالتو پشمی آوان (نمونه)", "variant": "سایز L · زیتونی", "price": "۲,۵۰۰,۰۰۰ تومان", "old_price": "۲,۸۵۰,۰۰۰ تومان", "qty": "۱"},
                {"title": "پیراهن کتان راسته (نمونه)", "variant": "سایز M · کرم", "price": "۱,۷۰۰,۰۰۰ تومان", "old_price": "", "qty": "۱"},
            ],
        }

    return mark_safe(render_to_string("storefront_builder/composition/region.html", {
        **flat, "regions": regions, "editor": mode == "editor", "interactive": mode == "published",
        "is_live_storefront": mode == "published", "is_builder_preview": mode != "published",
        "preview_page_paths": document.get("pages", {}) if mode == "draft" else {},
        "commercial": commercial,
    }))


@register.simple_tag(takes_context=True)
def composition_section_regions(context, item, position="before"):
    if position not in ("before", "after") or item is None:
        return ""
    section = item.get("section") if isinstance(item, dict) else getattr(item, "section", None)
    if section is None:
        return ""
    store = context.get("store")
    if not store:
        return ""
    document = None
    media_store = None
    if context.get("registered_page") and isinstance(context.get("document"), dict):
        document = context["document"]
        mode = context.get("mode", "published")
        media_store = context.get("media_store")
    else:
        ver = context.get("version") or context.get("storefront_version")
        if not ver or ver.layout.store_id != store.pk:
            return ""
        document = ver.composition
        if context.get("is_preview"):
            mode = "editor"
        elif "draft_preview_is_draft" in context:
            mode = "draft"
        else:
            mode = "published"
    if not document or not isinstance(document.get("regions"), dict) or not document["regions"]:
        return ""
    anchors = []
    stable_id = getattr(section, "stable_id", None)
    if stable_id:
        anchors.append(str(stable_id))
    slot_key = getattr(section, "template_slot_key", "")
    if slot_key and slot_key not in anchors:
        anchors.append(slot_key)
    if not anchors:
        return ""
    placements = [f"{position}_section:{anchor}" for anchor in anchors]
    return composition_document_region(context, store, document, mode, placements, media_store=media_store)
