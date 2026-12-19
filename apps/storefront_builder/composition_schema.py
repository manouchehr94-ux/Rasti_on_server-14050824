"""Validation boundary for version-one R4 composition documents."""
import json
import re
from urllib.parse import unquote, urlsplit
from uuid import UUID

from .composition_navigation import composition_icon

from .composition_design import FONT_STACKS, HEX_COLOR, TOKEN_NAME, is_style_color

SCHEMA_VERSION = 1
TRACK_TOTAL = 10_000
MAX_TRACKS = 12
# Whole-site V4 documents include all pages plus one R4 cell for each
# authored track. Keep that representation bounded without truncating it.
MAX_NODES = 1536
MAX_DEPTH = 14
MAX_BYTES = 1024 * 1024
BREAKPOINTS = frozenset({"tablet", "mobile"})
PLACEMENTS = frozenset({"unplaced", "before_header", "shared_header", "home_start", "home_end", "shared_footer"})
SECTION_PLACEMENT_POSITIONS = frozenset({"before_section", "after_section"})
SECTION_PLACEMENT_RE = re.compile(r"^(before_section|after_section):([a-zA-Z0-9_:-]{1,120})$")


def is_section_placement(placement):
    return isinstance(placement, str) and bool(SECTION_PLACEMENT_RE.fullmatch(placement))


def section_placement(position, anchor):
    if position not in SECTION_PLACEMENT_POSITIONS:
        raise CompositionError("placement", "invalid_choice")
    value = f"{position}:{anchor}"
    if not is_section_placement(value):
        raise CompositionError("placement", "invalid_choice")
    return value


def parse_section_placement(placement):
    if not isinstance(placement, str):
        return None
    match = SECTION_PLACEMENT_RE.fullmatch(placement)
    return (match.group(1), match.group(2)) if match else None
PRODUCT_LIST_COMPOSITION_PATH = "/products"
PAGE_CUSTOMIZATION_MODES = frozenset({"standard", "configurable", "custom_native"})
OPERATIONAL_SYSTEM_ROLES = frozenset({"/cart", "/checkout", "/login", "/account", "/orders", "/wishlist", "/404"})
NATIVE_ROLE_CANONICAL_PATHS = {
    "/products": "product_listing",
    "/product-detail": "product_detail",
    "/collections": "category",
    "/brands": "brand",
    "/search": "search",
    "/cart": "cart",
    "/checkout": "checkout",
    "/login": "login",
    "/account": "account",
    "/orders": "orders",
    "/wishlist": "wishlist",
    "/journal": "blog_listing",
    "/journal-article": "blog_article",
    "/404": "not_found",
}
PAGE_PATH = re.compile(r"/(?:[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_-]+)*)?")


def page_placement(slug, slot):
    return f"page:{slug}:{slot}"


def composition_pages(document):
    pages = document.get("pages", {})
    home = ("/", pages["/"]["name"]) if "/" in pages else ("home", "خانه")
    return [home, *((slug, page["name"]) for slug, page in pages.items() if slug != "/")]


STRUCTURE_TYPES = frozenset({"frame", "group", "section", "menu"})
PRODUCT_ELEMENTS = frozenset({
    "product_image", "product_title", "product_price", "product_old_price", "product_discount",
    "product_stock", "product_variants", "add_to_cart", "wishlist",
})
PRODUCT_DETAIL_COMPONENTS = frozenset({
    "product_gallery", "product_description", "product_attributes",
    "product_quantity", "product_breadcrumbs", "related_products",
})
CATALOG_COMPONENTS = frozenset({
    "catalog_filters", "catalog_grid", "catalog_pagination",
})
CART_COMPONENTS = frozenset({
    "cart_items", "cart_coupon", "cart_summary", "cart_actions", "cart_empty_state",
})
CHECKOUT_COMPONENTS = frozenset({
    "checkout_customer", "checkout_shipping", "checkout_payment",
    "checkout_coupon", "checkout_summary", "checkout_submit",
})
ROLE_COMPONENTS = frozenset({
    "auth_form", "account_profile", "account_addresses", "account_orders",
    "wishlist_items", "blog_posts", "blog_article_body",
    "contact_info", "legal_content", "not_found_state", "mobile_nav",
})
COMMERCIAL_COMPONENTS = (
    PRODUCT_DETAIL_COMPONENTS | CATALOG_COMPONENTS | CART_COMPONENTS | CHECKOUT_COMPONENTS | ROLE_COMPONENTS
)
MANDATORY_CHECKOUT_COMPONENTS = frozenset({
    "checkout_customer", "checkout_shipping", "checkout_payment", "checkout_submit",
})
ELEMENT_TYPES = frozenset({"container", "cell", "text", "icon", "link", "button", "image", "heading", "divider", "spacer", "shape",
                           "social_link", "menu_item", "menu", "logo", "search", "account", "cart"}) | PRODUCT_ELEMENTS | COMMERCIAL_COMPONENTS
LINK_TYPES = frozenset({"link", "button", "social_link", "menu_item"})
LEAF_TYPES = ELEMENT_TYPES - {"container", "cell"}


class CompositionError(ValueError):
    def __init__(self, path, code):
        self.path = path
        self.code = code
        super().__init__(f"{path}: {code}")


def _require(condition, path, code):
    if not condition:
        raise CompositionError(path, code)


def _fields(value, path, *, required=(), optional=()):
    _require(isinstance(value, dict), path, "expected_object")
    _require(set(required) <= value.keys(), path, "missing_field")
    _require(value.keys() <= set(required) | set(optional), path, "unknown_field")


def _text(value, path, *, limit=240, required=True):
    _require(
        isinstance(value, str) and len(value) <= limit
        and (not required or bool(value.strip())),
        path, "invalid_text",
    )


def _uuid(value, path):
    _require(isinstance(value, str), path, "invalid_uuid")
    try:
        valid = str(UUID(value)) == value
    except ValueError:
        valid = False
    _require(valid, path, "invalid_uuid")


def _integer(value, low, high, path):
    _require(type(value) is int and low <= value <= high, path, "invalid_integer")


def _choice(value, choices, path):
    _require(isinstance(value, str) and value in choices, path, "invalid_choice")


def _link(link, path):
    _fields(link, path, required=("kind", "value"))
    _choice(link["kind"], {"internal_path", "external_https"}, f"{path}.kind")
    value = link["value"]
    _text(value, f"{path}.value", limit=2_048)
    for form in (value, unquote(value)):
        _require(
            all(ord(char) >= 32 and ord(char) != 127 for char in form)
            and not form.startswith((" ", "//")) and "\\" not in form,
            path, "unsafe_url",
        )
    try:
        url = urlsplit(value)
        valid_external = (
            url.scheme == "https" and bool(url.hostname)
            and url.username is None and url.password is None
            and not any(char.isspace() for char in url.netloc)
        )
        # Accessing port also rejects malformed authorities.
        url.port
    except ValueError:
        raise CompositionError(path, "unsafe_url") from None
    if link["kind"] == "internal_path":
        _require(value.startswith("/") and not url.netloc and not url.scheme, path, "unsafe_url")
    else:
        _require(valid_external, path, "unsafe_url")


def _style(style, path, asset_ids=frozenset()):
    from .composition_style import EXTENDED_STYLE_FIELDS, is_number, validate_extended_style

    colors = ("foreground", "background", "border_color")
    metrics = {
        "gap_px": (0, 64), "font_size_px": (10, 72), "font_weight": (100, 900),
        "border_width_px": (0, 32), "radius_px": (0, 256),
        "padding_px": (0, 256), "margin_px": (0, 256), "opacity_pct": (0, 100),
        "x_px": (0, 4096), "y_px": (0, 4096),
    }
    _fields(style, path, optional=(*colors, *metrics, "align", "width", "height", "shadow", "background_asset_id", *EXTENDED_STYLE_FIELDS))
    if "background_asset_id" in style:
        _integer(style["background_asset_id"], 1, 2**63 - 1, f"{path}.background_asset_id")
        _require(style["background_asset_id"] in asset_ids, f"{path}.background_asset_id", "unknown_asset")
    validate_extended_style(style, path, _require)
    for name in colors:
        if name in style:
            value = style[name]
            _require(
                is_style_color(value),
                f"{path}.{name}", "invalid_color",
            )
    for name, (low, high) in metrics.items():
        if name in style:
            if name in {"font_size_px", "gap_px", "x_px", "y_px"}:
                _require(is_number(style[name], low, high), f"{path}.{name}", "invalid_number")
            else:
                _integer(style[name], low, high, f"{path}.{name}")
    if "align" in style:
        _choice(style["align"], {"start", "center", "end", "left", "right", "justify"}, f"{path}.align")
    if "shadow" in style:
        _choice(style["shadow"], {"none", "soft", "strong"}, f"{path}.shadow")
    for axis in ("width", "height"):
        if axis not in style:
            continue
        sizing = style[axis]
        axis_path = f"{path}.{axis}"
        _fields(sizing, axis_path, required=("mode",), optional=("px", "min_px", "max_px"))
        _choice(sizing["mode"], {"hug", "fixed", "fill"}, f"{axis_path}.mode")
        _require(("px" in sizing) == (sizing["mode"] == "fixed"), axis_path, "invalid_fixed_dimension")
        for key in ("px", "min_px", "max_px"):
            if key in sizing:
                _require(is_number(sizing[key], 0, 4096), f"{axis_path}.{key}", "invalid_number")
        _require(sizing.get("min_px", 0) <= sizing.get("max_px", 4096), axis_path, "invalid_dimension_bounds")


def _layout(layout, children, path):
    _fields(layout, path, required=("axis", "tracks"), optional=("row_sizing",))
    _choice(layout["axis"], {"inline", "block", "free", "flex_row"}, f"{path}.axis")
    if "row_sizing" in layout:
        _choice(layout["row_sizing"], {"content", "proportional"}, f"{path}.row_sizing")
    tracks = layout["tracks"]
    _require(isinstance(tracks, list) and 1 <= len(tracks) <= MAX_TRACKS, path, "invalid_track_count")
    ids = []
    total = 0
    for index, track in enumerate(tracks):
        track_path = f"{path}.tracks.{index}"
        _fields(track, track_path, required=("cell", "weight"))
        _uuid(track["cell"], f"{track_path}.cell")
        _integer(track["weight"], 1, TRACK_TOTAL, f"{track_path}.weight")
        ids.append(track["cell"])
        total += track["weight"]
    _require(ids == children and total == TRACK_TOTAL, path, "invalid_track_distribution")


def _props(kind, props, path, asset_ids):
    if kind in {"text", "heading"}:
        _fields(props, path, required=("text",), optional=("level",) if kind == "heading" else ())
        _text(props["text"], f"{path}.text", limit=2_000)
        if "level" in props:
            _choice(props["level"], {"h1", "h2", "h3", "h4"}, f"{path}.level")
    elif kind == "product_image":
        _fields(props, path, optional=("object_fit",))
        if "object_fit" in props:
            _choice(props["object_fit"], {"cover", "contain", "fill", "none", "scale-down"}, f"{path}.object_fit")
    elif kind == "add_to_cart":
        _fields(props, path, optional=("text",))
        if "text" in props:
            _text(props["text"], f"{path}.text", limit=120)
    elif kind in LINK_TYPES:
        _fields(props, path, required=("text", "link"), optional=("target", "icon"))
        _text(props["text"], f"{path}.text")
        _link(props["link"], f"{path}.link")
        if "icon" in props:
            _require(composition_icon(props["icon"]) is not None, f"{path}.icon", "unknown_icon")
        if "target" in props:
            _choice(props["target"], {"_self", "_blank"}, f"{path}.target")
            _require(props["target"] != "_blank" or props["link"]["kind"] == "external_https",
                     f"{path}.target", "external_target_required")
    elif kind == "icon":
        _fields(props, path, required=("key",), optional=("label", "size"))
        _text(props["key"], f"{path}.key", limit=64)
        _require(composition_icon(props["key"]) is not None, f"{path}.key", "unknown_icon")
        if "label" in props:
            _text(props["label"], f"{path}.label")
        if "size" in props:
            _integer(props["size"], 8, 120, f"{path}.size")
    elif kind == "logo":
        _fields(props, path, optional=("text", "link"))
        if "text" in props:
            _text(props["text"], f"{path}.text", limit=120)
        if "link" in props:
            _link(props["link"], f"{path}.link")
            _require(props["link"]["kind"] == "internal_path", f"{path}.link", "internal_target_required")
    elif kind in {"account", "cart", "search"}:
        key = "placeholder" if kind == "search" else "label"
        _fields(props, path, optional=(key,))
        if key in props:
            _text(props[key], f"{path}.{key}", limit=120)
    elif kind == "image":
        _fields(props, path, required=("asset_id", "alt"), optional=("object_fit",))
        if "object_fit" in props:
            _choice(props["object_fit"], {"cover", "contain", "fill", "none", "scale-down"}, f"{path}.object_fit")
        _integer(props["asset_id"], 1, 2**63 - 1, f"{path}.asset_id")
        _require(props["asset_id"] in asset_ids, f"{path}.asset_id", "unknown_asset")
        _text(props["alt"], f"{path}.alt", required=False)
    elif kind in COMMERCIAL_COMPONENTS:
        _fields(
            props, path,
            optional=(
                "label", "empty_label", "button_label", "placeholder", "item_layout",
                "show_image", "show_title", "show_variant", "show_price", "show_old_price",
                "show_discount", "show_stock", "show_qty", "show_remove", "show_gift_wrap",
                "show_add_to_cart", "show_wishlist", "show_shipping", "show_tax", "columns",
                "data_source", "limit", "source_slug",
            ),
        )
        for text_key in ("label", "empty_label", "button_label", "placeholder"):
            if text_key in props:
                _text(props[text_key], f"{path}.{text_key}", required=False, limit=180)
        if "source_slug" in props:
            _text(props["source_slug"], f"{path}.source_slug", required=False, limit=120)
        if "data_source" in props:
            _choice(
                props["data_source"],
                {"auto", "newest", "bestsellers", "discounted", "category", "brand", "collection"},
                f"{path}.data_source",
            )
        if "limit" in props:
            _integer(props["limit"], 1, 24, f"{path}.limit")
        if "item_layout" in props:
            _choice(props["item_layout"], {"row", "card", "compact"}, f"{path}.item_layout")
        for bool_key in (
            "show_image", "show_title", "show_variant", "show_price", "show_old_price",
            "show_discount", "show_stock", "show_qty", "show_remove", "show_gift_wrap",
            "show_add_to_cart", "show_wishlist", "show_shipping", "show_tax",
        ):
            if bool_key in props:
                _require(type(props[bool_key]) is bool, f"{path}.{bool_key}", "invalid_prop_type")
        if "columns" in props:
            _integer(props["columns"], 1, 6, f"{path}.columns")
    else:
        _fields(props, path)


def _node(node, path, asset_ids):
    _fields(node, path, required=("type",), optional=("children", "props", "layout", "style", "overrides", "structure", "name", "hidden", "locked", "product_id", "product_slot", "component_source_id"))
    kind = node["type"]
    _choice(kind, ELEMENT_TYPES, f"{path}.type")
    if "component_source_id" in node:
        _uuid(node["component_source_id"], f"{path}.component_source_id")
    if "product_id" in node:
        _require(kind in PRODUCT_ELEMENTS or kind == "container", f"{path}.product_id", "invalid_product_binding")
        _integer(node["product_id"], 1, 2**53 - 1, f"{path}.product_id")
    if "product_slot" in node:
        _require(kind in PRODUCT_ELEMENTS or kind == "container", f"{path}.product_slot", "invalid_product_binding")
        _integer(node["product_slot"], 0, 2**53 - 1, f"{path}.product_slot")
    if "name" in node:
        _text(node["name"], f"{path}.name", limit=120)
    for flag in ("hidden", "locked"):
        if flag in node:
            _require(type(node[flag]) is bool, f"{path}.{flag}", "invalid_boolean")
    if "structure" in node:
        _require(kind == "container", f"{path}.structure", "unexpected_structure")
        _choice(node["structure"], STRUCTURE_TYPES, f"{path}.structure")
    if kind in LEAF_TYPES:
        _require("props" in node and "children" not in node, path, "invalid_leaf")
        _props(kind, node["props"], f"{path}.props", asset_ids)
    else:
        _require("props" not in node and isinstance(node.get("children"), list), path, "invalid_children")
        for child in node["children"]:
            _uuid(child, f"{path}.children")

    if kind == "container":
        _require("layout" in node, path, "missing_layout")
        _layout(node["layout"], node["children"], f"{path}.layout")
    else:
        _require("layout" not in node, path, "unexpected_layout")

    if "style" in node:
        _style(node["style"], f"{path}.style", asset_ids)
    overrides = node.get("overrides", {})
    _fields(overrides, f"{path}.overrides", optional=BREAKPOINTS)
    for breakpoint, patch in overrides.items():
        patch_path = f"{path}.overrides.{breakpoint}"
        _fields(patch, patch_path, optional=("style", "layout", "hidden") if kind == "container" else ("style", "hidden"))
        if "hidden" in patch:
            _require(type(patch["hidden"]) is bool, f"{patch_path}.hidden", "invalid_boolean")
        if "style" in patch:
            _style(patch["style"], f"{patch_path}.style", asset_ids)
        if "layout" in patch:
            _layout(patch["layout"], node["children"], f"{patch_path}.layout")


def _walk(nodes, root, path, *, root_types=frozenset({"container"})):
    seen = set()

    def visit(node_id, allowed, depth):
        _require(depth <= MAX_DEPTH, path, "depth_limit")
        _require(node_id in nodes, path, "unknown_child")
        _require(node_id not in seen, path, "repeated_child")
        node = nodes[node_id]
        _require(node["type"] in allowed, path, "invalid_parent_child")
        seen.add(node_id)
        child_types = {"cell"} if node["type"] == "container" else LEAF_TYPES | {"container"}
        for child in node.get("children", ()):
            visit(child, child_types, depth + 1)

    visit(root, root_types, 1)
    _require(seen == nodes.keys(), path, "orphan_node")


def _validate_design_system(system):
    path = "composition.design_system"
    _fields(system, path, optional=("colors", "typography"))
    colors = system.get("colors", {})
    _require(isinstance(colors, dict) and len(colors) <= 64, f"{path}.colors", "color_token_limit")
    for name, value in colors.items():
        _require(isinstance(name, str) and TOKEN_NAME.fullmatch(name), f"{path}.colors", "invalid_color_token")
        _require(isinstance(value, str) and HEX_COLOR.fullmatch(value), f"{path}.colors.{name}", "invalid_color")
    typography = system.get("typography", {})
    _fields(typography, f"{path}.typography", optional=("body", "heading"))
    for name, value in typography.items():
        _choice(value, FONT_STACKS, f"{path}.typography.{name}")


def validate_composition(document, *, asset_ids=frozenset()):
    """Validate an R4 document. Callers supply only assets owned by the active Store."""
    _require(isinstance(document, dict), "composition", "expected_object")
    if not document:
        return
    try:
        size = len(json.dumps(document, ensure_ascii=False, allow_nan=False).encode("utf-8"))
    except (ValueError, TypeError, RecursionError):
        raise CompositionError("composition", "invalid_json") from None
    _require(size <= MAX_BYTES, "composition", "document_size_limit")
    _fields(document, "composition", required=("schema_version", "regions"), optional=("library", "pages", "design_system"))
    if "design_system" in document:
        _validate_design_system(document["design_system"])
    _integer(document["schema_version"], SCHEMA_VERSION, SCHEMA_VERSION, "composition.schema_version")
    regions = document["regions"]
    _require(isinstance(regions, dict), "composition.regions", "expected_object")
    pages = document.get("pages", {})
    _require(isinstance(pages, dict) and len(pages) <= 100, "composition.pages", "page_limit")
    placements = set(PLACEMENTS)
    required_placements = set()
    for slug, page in pages.items():
        path = f"composition.pages.{slug}"
        _require(isinstance(slug, str) and len(slug) <= 128 and PAGE_PATH.fullmatch(slug), path, "invalid_page_path")
        _fields(page, path, required=("name", "header", "footer"), optional=("native_listing", "native_role", "page_mode", "configurable"))
        if "page_mode" in page:
            _choice(page["page_mode"], PAGE_CUSTOMIZATION_MODES, f"{path}.page_mode")
        if "configurable" in page:
            cfg = page["configurable"]
            _fields(cfg, f"{path}.configurable", optional=("density", "content_width", "card_radius"))
            if "density" in cfg:
                _choice(cfg["density"], {"compact", "normal", "spacious"}, f"{path}.configurable.density")
            if "content_width" in cfg:
                _choice(cfg["content_width"], {"narrow", "standard", "wide"}, f"{path}.configurable.content_width")
            if "card_radius" in cfg:
                _choice(cfg["card_radius"], {"sharp", "soft", "rounded"}, f"{path}.configurable.card_radius")
        if "native_listing" in page:
            _require(slug == PRODUCT_LIST_COMPOSITION_PATH and page["native_listing"] is True,
                     f"{path}.native_listing", "invalid_native_listing")
        if "native_role" in page:
            _require(
                isinstance(page["native_role"], str) and NATIVE_ROLE_CANONICAL_PATHS.get(slug) == page["native_role"],
                f"{path}.native_role", "invalid_native_role",
            )
        _text(page["name"], f"{path}.name", limit=120)
        required_placements.add(page_placement(slug, "body"))
        for slot in ("header", "footer"):
            _choice(page[slot], {"shared", "override", "hidden"}, f"{path}.{slot}")
            slot_placement = page_placement(slug, slot)
            placements.add(slot_placement)
            if page[slot] == "override":
                required_placements.add(slot_placement)
    placements.update(required_placements)
    all_ids = set()
    placed = set()
    for region_id, region in regions.items():
        path = f"composition.regions.{region_id}"
        _uuid(region_id, path)
        _fields(region, path, required=("placement", "root", "nodes"), optional=("order",))
        if "order" in region:
            _require(type(region["order"]) is int and -1000 <= region["order"] <= 10000, f"{path}.order", "invalid_order")
        placement = region["placement"]
        if is_section_placement(placement):
            pass
        else:
            _choice(placement, placements, f"{path}.placement")
            if placement != "unplaced":
                _require(placement not in placed, f"{path}.placement", "duplicate_placement")
                placed.add(placement)
        _uuid(region["root"], f"{path}.root")
        nodes = region["nodes"]
        _require(isinstance(nodes, dict) and bool(nodes), f"{path}.nodes", "expected_nodes")
        _require(len(all_ids) + len(nodes) <= MAX_NODES, f"{path}.nodes", "node_limit")
        for node_id, node in nodes.items():
            _uuid(node_id, f"{path}.nodes")
            _require(node_id not in all_ids, f"{path}.nodes", "duplicate_node_id")
            all_ids.add(node_id)
            _node(node, f"{path}.nodes.{node_id}", asset_ids)
        _walk(nodes, region["root"], path)
    _require(required_placements <= placed, "composition.pages", "missing_page_region")
    library = document.get("library", {})
    _require(isinstance(library, dict) and len(library) <= 32, "composition.library", "library_limit")
    for item_id, item in library.items():
        path = f"composition.library.{item_id}"
        _uuid(item_id, path)
        _fields(item, path, required=("kind", "name", "root", "nodes"))
        _choice(item["kind"], {"component", "section"}, f"{path}.kind")
        _text(item["name"], f"{path}.name", limit=120)
        _uuid(item["root"], f"{path}.root")
        nodes = item["nodes"]
        _require(isinstance(nodes, dict) and 1 <= len(nodes) <= MAX_NODES, f"{path}.nodes", "expected_nodes")
        for node_id, node in nodes.items():
            _uuid(node_id, f"{path}.nodes")
            _require(node_id not in all_ids, f"{path}.nodes", "duplicate_node_id")
            all_ids.add(node_id)
            _node(node, f"{path}.nodes.{node_id}", asset_ids)
        _walk(nodes, item["root"], path, root_types=LEAF_TYPES | {"container"})


    for group in (*regions.values(), *library.values()):
        for node in group["nodes"].values():
            if "component_source_id" in node:
                source = library.get(node["component_source_id"])
                _require(source is not None and source["kind"] == "component",
                         "composition.library", "unknown_component_source")


ROLE_REQUIRED_COMPONENTS = {
    "/cart": frozenset({"cart_items", "cart_summary", "cart_actions"}),
    "/checkout": frozenset({"checkout_customer", "checkout_shipping", "checkout_payment", "checkout_summary", "checkout_submit"}),
    "/product-detail": frozenset({"product_title", "product_price"}),
    "/products": frozenset({"catalog_grid"}),
    "/collections": frozenset({"catalog_grid"}),
    "/brands": frozenset({"catalog_grid"}),
    "/search": frozenset({"catalog_grid"}),
    "/wishlist": frozenset({"wishlist_items"}),
    "/journal": frozenset({"blog_posts"}),
    "/journal-article": frozenset({"blog_article_body"}),
    "/account": frozenset({"account_profile", "account_addresses", "account_orders"}),
    "/orders": frozenset({"account_orders"}),
    "/login": frozenset({"auth_form"}),
}

ROLE_ALLOWED_COMMERCIAL_COMPONENTS = {
    "/cart": CART_COMPONENTS | {"related_products"},
    "/checkout": CHECKOUT_COMPONENTS,
    "/product-detail": PRODUCT_DETAIL_COMPONENTS | PRODUCT_ELEMENTS,
    "/products": CATALOG_COMPONENTS,
    "/collections": CATALOG_COMPONENTS,
    "/brands": CATALOG_COMPONENTS,
    "/search": CATALOG_COMPONENTS,
    "/wishlist": frozenset({"wishlist_items", "related_products"}),
    "/journal": frozenset({"blog_posts"}),
    "/journal-article": frozenset({"blog_article_body", "blog_posts"}),
    "/account": frozenset({"account_profile", "account_addresses", "account_orders", "wishlist_items"}),
    "/orders": frozenset({"account_orders"}),
    "/login": frozenset({"auth_form"}),
    "/404": frozenset({"not_found_state", "related_products"}),
}

ROLE_SINGLETON_COMPONENTS = frozenset({
    "cart_items", "checkout_customer", "checkout_shipping", "checkout_payment",
    "checkout_submit", "auth_form", "account_profile", "account_addresses",
})


def _effective_hidden_at_breakpoint(node, breakpoint="base"):
    base_hidden = bool(node.get("hidden", False))
    if breakpoint == "base":
        return base_hidden
    overrides = node.get("overrides") if isinstance(node.get("overrides"), dict) else {}
    tablet_override = overrides.get("tablet") if isinstance(overrides.get("tablet"), dict) else {}
    tablet_hidden = bool(tablet_override.get("hidden", base_hidden))
    if breakpoint == "tablet":
        return tablet_hidden
    mobile_override = overrides.get("mobile") if isinstance(overrides.get("mobile"), dict) else {}
    return bool(mobile_override.get("hidden", tablet_hidden))


def reachable_visible_nodes(region, *, breakpoint="base"):
    """Yield (node_id, node) reachable from region['root'] with no hidden ancestor at breakpoint."""
    if not isinstance(region, dict):
        return
    nodes = region.get("nodes")
    root_id = region.get("root")
    if not isinstance(nodes, dict) or root_id not in nodes:
        return
    visited = set()
    stack = [root_id]
    while stack:
        nid = stack.pop()
        if nid in visited:
            continue
        visited.add(nid)
        node = nodes.get(nid)
        if not isinstance(node, dict) or _effective_hidden_at_breakpoint(node, breakpoint):
            continue
        yield nid, node
        for cid in reversed(node.get("children") or ()):
            if cid in nodes:
                stack.append(cid)


def _reachable_all_nodes(region):
    """Yield (node_id, node) reachable from region['root'] regardless of hidden state."""
    if not isinstance(region, dict):
        return
    nodes = region.get("nodes")
    root_id = region.get("root")
    if not isinstance(nodes, dict) or root_id not in nodes:
        return
    visited = set()
    stack = [root_id]
    while stack:
        nid = stack.pop()
        if nid in visited:
            continue
        visited.add(nid)
        node = nodes.get(nid)
        if not isinstance(node, dict):
            continue
        yield nid, node
        for cid in reversed(node.get("children") or ()):
            if cid in nodes:
                stack.append(cid)


def evaluate_role_contract(document, role_path):
    """Evaluate whether a role page's body satisfies its operational contract across Desktop, Tablet, and Mobile."""
    result = {
        "complete": False,
        "has_commercial": False,
        "has_any_commercial_in_tree": False,
        "missing": [],
        "missing_by_breakpoint": {"base": [], "tablet": [], "mobile": []},
        "hidden_mandatory": [],
        "incompatible": [],
        "duplicates": [],
    }
    if not isinstance(document, dict) or role_path not in NATIVE_ROLE_CANONICAL_PATHS:
        return result
    pages = document.get("pages")
    regions = document.get("regions")
    if not isinstance(pages, dict) or role_path not in pages or not isinstance(regions, dict):
        return result
    body_placement = page_placement(role_path, "body")
    body_regions = [r for r in regions.values() if isinstance(r, dict) and r.get("placement") == body_placement]
    if not body_regions:
        return result

    allowed = ROLE_ALLOWED_COMMERCIAL_COMPONENTS.get(role_path, frozenset())
    required = ROLE_REQUIRED_COMPONENTS.get(role_path, frozenset())

    tree_commercial_kinds = set()
    for region in body_regions:
        for _, node in _reachable_all_nodes(region):
            kind = node.get("type")
            if kind in COMMERCIAL_COMPONENTS or (role_path == "/product-detail" and kind in PRODUCT_ELEMENTS):
                tree_commercial_kinds.add(kind)
    result["has_any_commercial_in_tree"] = bool(tree_commercial_kinds)

    incompatible = set()
    duplicates_set = set()
    missing_union = set()
    hidden_mandatory = []

    for bp in ("base", "tablet", "mobile"):
        counts = {}
        for region in body_regions:
            for _, node in reachable_visible_nodes(region, breakpoint=bp):
                kind = node.get("type")
                if kind in COMMERCIAL_COMPONENTS or (role_path == "/product-detail" and kind in PRODUCT_ELEMENTS):
                    if bp == "base":
                        result["has_commercial"] = True
                    counts[kind] = counts.get(kind, 0) + 1
                    if kind in COMMERCIAL_COMPONENTS and kind != "mobile_nav" and kind not in allowed:
                        incompatible.add(kind)
        for k, c in counts.items():
            if k in ROLE_SINGLETON_COMPONENTS and c > 1:
                duplicates_set.add(k)
        bp_missing = sorted(required - set(counts.keys()))
        result["missing_by_breakpoint"][bp] = bp_missing
        missing_union.update(bp_missing)
        for comp in bp_missing:
            if comp in tree_commercial_kinds:
                hidden_mandatory.append({"component": comp, "breakpoint": bp})

    result["incompatible"] = sorted(incompatible)
    result["duplicates"] = sorted(duplicates_set)
    result["missing"] = sorted(missing_union)
    result["hidden_mandatory"] = hidden_mandatory
    result["complete"] = (
        result["has_commercial"]
        and not result["incompatible"]
        and not result["duplicates"]
        and not result["missing"]
    )
    return result


def validate_commercial_publication_requirements(document):
    """Enforce role-specific operational contracts across Desktop, Tablet, and Mobile before publishing."""
    if not isinstance(document, dict):
        return
    pages = document.get("pages")
    regions = document.get("regions")
    if not isinstance(pages, dict) or not isinstance(regions, dict):
        return
    for role_path in pages:
        if role_path not in NATIVE_ROLE_CANONICAL_PATHS:
            continue
        status = evaluate_role_contract(document, role_path)
        if not status["has_commercial"] and not status["has_any_commercial_in_tree"]:
            continue
        if status["incompatible"]:
            raise CompositionError(
                f"composition.pages.{role_path}.{status['incompatible'][0]}",
                "incompatible_role_component",
            )
        if status["duplicates"]:
            raise CompositionError(
                f"composition.pages.{role_path}.{status['duplicates'][0]}",
                "duplicate_protected_component",
            )
        if role_path == "/checkout" and status["missing"]:
            raise CompositionError(
                f"composition.pages./checkout.{status['missing'][0]}",
                "missing_mandatory_checkout_component",
            )
        if status["hidden_mandatory"]:
            first = status["hidden_mandatory"][0]
            raise CompositionError(
                f"composition.pages.{role_path}.{first['component']}.{first['breakpoint']}",
                "hidden_mandatory_commercial_component",
            )
