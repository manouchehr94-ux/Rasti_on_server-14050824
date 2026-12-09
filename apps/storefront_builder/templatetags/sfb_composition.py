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


def _tree(nodes, node_id, assets, products, cell_modes=None, inherited_product=None, scope=None, inherited_slot=None, runtime_product=None):
    node = nodes[node_id]
    kind = node["type"]
    props = node.get("props", {})
    base_hidden = bool(node.get("hidden", False))
    overrides = node.get("overrides", {})
    tablet_hidden = overrides.get("tablet", {}).get("hidden", base_hidden)
    mobile_hidden = overrides.get("mobile", {}).get("hidden", tablet_hidden)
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
    if kind in PRODUCT_ELEMENTS:
        data["product_element"] = True
        if runtime_product is not None:
            data["product"], data["card"] = runtime_product
            data["product_scope"] = scope
        elif product_id in products:
            data["product"], data["card"] = products[product_id]
            data["product_scope"] = scope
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
        data["children"] = [_tree(nodes, child, assets, products, modes, product_id, scope, product_slot, runtime_product) for child in node["children"]]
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
        try:
            asset_ids = _scoped_asset_ids(store=media_store, document=document)
            validate_composition(document, asset_ids=asset_ids)
        except (CompositionError, AttributeError, KeyError, TypeError):
            return ""
        assets = {
            asset.pk: asset.image.url for asset in MediaAsset.objects.filter(store=media_store, pk__in=asset_ids) if asset.image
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
            ),
        }
        for region_id, region in requested
    ]
    choices = {}
    for region in regions:
        _pair_variant_selectors(region["root"], choices)

    flat = context.flatten()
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
