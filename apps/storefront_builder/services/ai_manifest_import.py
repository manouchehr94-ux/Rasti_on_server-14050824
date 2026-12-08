"""Universal AI Template Manifest (v0.2) validator, compiler, and live v0.2
capability/stable-ID/data-binding contract builders.

Targets the exact same native R4 composition conversion infrastructure
(``v4_composition_import.convert_v4_template``) — zero parallel renderer or
separate persistence model.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from apps.core.premium_icons import CANONICAL_IDS as PREMIUM_ICON_IDS

from .. import (
    appearance_registry,
    composition_design,
    composition_navigation,
    design_block,
    global_region_registry,
    layout_preset_registry,
    section_registry,
    settings_schema,
)
from ..composition_schema import COMMERCIAL_COMPONENTS, CompositionError, ELEMENT_TYPES, PRODUCT_ELEMENTS, STRUCTURE_TYPES
from . import container_service
from .v4_composition_import import convert_v4_template


MANIFEST_FORMAT = "rastisi-ai-template-manifest"
SUPPORTED_MANIFEST_VERSIONS = frozenset({"0.2"})

_FORBIDDEN_EXPR = re.compile(r"(\{\{|\}\}|\{%|%\}|\$\{|<script\b|javascript:|vbscript:)", re.I)
_FORBIDDEN_MODEL_REFS = re.compile(
    r"\b(ShopSettings|User|Customer|Order|WarehouseInventory|StockMovement|StoreContactMessage|django\.db)\b",
)

STABLE_DATA_BINDINGS_V02 = {
    "rastisi.data.store.identity": "ready",
    "rastisi.data.store.branding": "ready",
    "rastisi.data.store.settings-public": "ready",
    "rastisi.data.store.navigation": "ready",
    "rastisi.data.store.social-links": "ready",
    "rastisi.data.product.card": "ready",
    "rastisi.data.product.price": "ready",
    "rastisi.data.product.old-price": "ready",
    "rastisi.data.product.discount": "ready",
    "rastisi.data.product.stock": "ready",
    "rastisi.data.product.media": "ready",
    "rastisi.data.product.variants": "ready",
    "rastisi.data.product.attributes.category-schema": "ready",
    "rastisi.data.catalog.categories": "ready",
    "rastisi.data.catalog.brands": "ready",
    "rastisi.data.catalog.collections": "ready",
    "rastisi.data.catalog.search": "ready",
    "rastisi.data.cart": "partial",
    "rastisi.data.wishlist": "partial",
    "rastisi.data.content-pages": "ready",
    "rastisi.data.resource-source": "ready",
}

# Exact bindings that have real, verified runtime resolution on R4 Composition nodes.
# Each entry maps binding_id -> (allowed_v4_node_types, requires_product_slot).
COMPOSITION_BINDING_NODE_REQUIREMENTS = {
    "rastisi.data.store.branding": (frozenset({"logo"}), False),
    "rastisi.data.store.identity": (frozenset({"logo", "account"}), False),
    "rastisi.data.catalog.search": (frozenset({"search"}), False),
    "rastisi.data.cart": (frozenset({"cart", "add_to_cart"}), False),
    "rastisi.data.product.card": (frozenset({"container", "frame", "group", "section", *PRODUCT_ELEMENTS}), True),
    "rastisi.data.product.price": (frozenset({"product_price"}), True),
    "rastisi.data.product.old-price": (frozenset({"product_old_price"}), True),
    "rastisi.data.product.discount": (frozenset({"product_discount"}), True),
    "rastisi.data.product.stock": (frozenset({"product_stock"}), True),
    "rastisi.data.product.media": (frozenset({"product_image"}), True),
    "rastisi.data.product.variants": (frozenset({"product_variants"}), True),
    "rastisi.data.wishlist": (frozenset({"wishlist"}), True),
}

STABLE_NODE_ID_TO_V4_TYPE = {
    "rastisi.node.container": "container",
    "rastisi.node.structure.frame": "frame",
    "rastisi.node.structure.group": "group",
    "rastisi.node.structure.section": "section",
    "rastisi.node.divider": "divider",
    "rastisi.node.spacer": "spacer",
    "rastisi.node.shape": "shape",
    "rastisi.node.heading": "heading",
    "rastisi.node.text": "text",
    "rastisi.node.image": "image",
    "rastisi.node.icon": "icon",
    "rastisi.node.logo": "logo",
    "rastisi.node.link": "link",
    "rastisi.node.social-link": "social_link",
    "rastisi.node.button": "button",
    "rastisi.node.menu": "menu",
    "rastisi.node.menu-item": "menu_item",
    "rastisi.node.search": "search",
    "rastisi.node.account": "account",
    "rastisi.node.cart": "cart",
    "rastisi.node.product-image": "product_image",
    "rastisi.node.product-title": "product_title",
    "rastisi.node.product-price": "product_price",
    "rastisi.node.product-old-price": "product_old_price",
    "rastisi.node.product-discount": "product_discount",
    "rastisi.node.product-stock": "product_stock",
    "rastisi.node.product-variants": "product_variants",
    "rastisi.node.add-to-cart": "add_to_cart",
    "rastisi.node.wishlist": "wishlist",
}

SAFE_FORMATTERS_V02 = (
    "plain_text", "toman_currency", "fa_number", "percent_fa",
    "availability_label_fa", "image_url", "safe_url", "safe_html",
)

COMPOSITION_OPERATIONS_V02 = (
    "composition.create",
    "composition.clear_shared_region",
    "composition.design_system",
    "composition.page_create",
    "composition.page_update",
    "composition.page_remove",
    "composition.page_region",
    "composition.remove_region",
    "composition.library_save",
    "composition.library_insert",
    "composition.split",
    "composition.add_cell",
    "composition.remove_cell",
    "composition.equalize_tracks",
    "composition.layout",
    "composition.duplicate",
    "composition.resize",
    "composition.insert",
    "composition.move",
    "composition.update",
    "composition.metadata",
    "composition.group",
    "composition.ungroup",
    "composition.place",
    "composition.remove",
)


class ManifestImportError(CompositionError):
    """Raised when a Universal AI Template Manifest violates contract or security rules."""


def _fail(path: str, code: str):
    raise ManifestImportError(path, code)


def _scan_strings_safe(value, path: str):
    if isinstance(value, str):
        if _FORBIDDEN_EXPR.search(value):
            _fail(path, "manifest_forbidden_expression")
        if _FORBIDDEN_MODEL_REFS.search(value):
            _fail(path, "manifest_forbidden_model_reference")
    elif isinstance(value, dict):
        for k, v in value.items():
            if k in {"__proto__", "constructor", "prototype", "script", "onclick", "onload", "onerror"}:
                _fail(f"{path}.{k}", "manifest_forbidden_key")
            _scan_strings_safe(v, f"{path}.{k}")
    elif isinstance(value, list):
        for idx, item in enumerate(value):
            _scan_strings_safe(item, f"{path}.{idx}")


def _validate_link_href(href: str, path: str):
    if not isinstance(href, str) or not href.strip():
        _fail(path, "manifest_invalid_url")
    parsed = urlsplit(href.strip())
    if parsed.scheme == "https" and parsed.hostname:
        return href.strip()
    if not parsed.scheme and not parsed.netloc and href.startswith("/") and not href.startswith("//"):
        return href.strip()
    _fail(path, "manifest_unsafe_url")


def _compile_node(node: dict, path: str, counter: list[int], inherited_slot: int | None = None) -> dict:
    if not isinstance(node, dict):
        _fail(path, "manifest_invalid_node")
    allowed_keys = {"id", "stable_id", "name", "props", "styles", "children", "layout_mode", "product_slot", "binding"}
    unknown = set(node.keys()) - allowed_keys
    if unknown:
        _fail(path, "manifest_unknown_node_property")

    stable_id = node.get("stable_id")
    if stable_id not in STABLE_NODE_ID_TO_V4_TYPE:
        _fail(f"{path}.stable_id", "manifest_unknown_stable_id")
    v4_type = STABLE_NODE_ID_TO_V4_TYPE[stable_id]

    own_slot = node.get("product_slot")
    if own_slot is not None and (type(own_slot) is not int or own_slot < 0):
        _fail(f"{path}.product_slot", "manifest_invalid_product_slot")
    active_slot = own_slot if own_slot is not None else inherited_slot

    binding = node.get("binding")
    if binding is not None:
        if not isinstance(binding, str) or binding not in STABLE_DATA_BINDINGS_V02:
            _fail(f"{path}.binding", "manifest_unknown_data_binding")
        if binding not in COMPOSITION_BINDING_NODE_REQUIREMENTS:
            _fail(f"{path}.binding", "manifest_binding_not_supported_on_composition_node")
        allowed_types, requires_slot = COMPOSITION_BINDING_NODE_REQUIREMENTS[binding]
        if v4_type not in allowed_types:
            _fail(f"{path}.binding", "manifest_binding_node_mismatch")
        if (requires_slot or (binding == "rastisi.data.cart" and v4_type == "add_to_cart")) and active_slot is None:
            _fail(f"{path}.binding", "manifest_binding_requires_product_slot")

    props = dict(node.get("props") or {})
    if "href" in props:
        props["href"] = _validate_link_href(props["href"], f"{path}.props.href")
    if v4_type == "icon":
        icon_key = props.get("key", "")
        if not composition_navigation.composition_icon(icon_key):
            _fail(f"{path}.props.key", "manifest_unknown_icon")
    if "store_id" in props or "tenant_id" in props:
        _fail(f"{path}.props", "manifest_unvalidated_tenant_reference")

    counter[0] += 1
    node_id = node.get("id") or f"ai-node-{counter[0]}"
    is_container = v4_type in (STRUCTURE_TYPES | {"container"})
    raw_children = node.get("children") or []
    if not isinstance(raw_children, list):
        _fail(f"{path}.children", "manifest_invalid_children")
    if not is_container and raw_children:
        _fail(f"{path}.children", "manifest_leaf_cannot_have_children")

    compiled_children = [
        _compile_node(child, f"{path}.children.{idx}", counter, inherited_slot=active_slot)
        for idx, child in enumerate(raw_children)
    ]
    out = {
        "id": str(node_id)[:100],
        "name": str(node.get("name") or v4_type)[:100],
        "type": v4_type,
        "props": props,
        "styles": node.get("styles") if isinstance(node.get("styles"), dict) else {},
        "children": compiled_children,
    }
    if is_container:
        out["layoutMode"] = node.get("layout_mode", "flex-col")
    if own_slot is not None:
        out["productSlot"] = own_slot
    elif binding is not None and v4_type in PRODUCT_ELEMENTS and active_slot is not None:
        # Explicitly bind product element to its resolved active product_slot
        out["productSlot"] = active_slot
    return out


def validate_and_compile_ai_manifest(manifest: dict, *, import_image=None, product_slots=None):
    """Validate a Universal AI Template Manifest v0.2 and compile to native R4."""
    if not isinstance(manifest, dict):
        _fail("manifest", "manifest_expected_object")
    if manifest.get("format") != MANIFEST_FORMAT:
        _fail("manifest.format", "manifest_invalid_format")
    if manifest.get("manifest_version") not in SUPPORTED_MANIFEST_VERSIONS:
        _fail("manifest.manifest_version", "manifest_unsupported_version")

    allowed_top = {"format", "manifest_version", "metadata", "design_system", "shared_regions", "pages"}
    if not set(manifest.keys()) <= allowed_top:
        _fail("manifest", "manifest_unknown_top_level_key")

    _scan_strings_safe(manifest, "manifest")

    meta = manifest.get("metadata") or {}
    if not isinstance(meta, dict):
        _fail("manifest.metadata", "manifest_invalid_metadata")

    pages = manifest.get("pages")
    if not isinstance(pages, list) or not pages:
        _fail("manifest.pages", "manifest_pages_required")

    counter = [0]
    compiled_pages = []
    for idx, page in enumerate(pages):
        p_path = f"manifest.pages.{idx}"
        if not isinstance(page, dict) or "slug" not in page or "body" not in page:
            _fail(p_path, "manifest_invalid_page")
        slug = _validate_link_href(page["slug"], f"{p_path}.slug")
        if not slug.startswith("/"):
            _fail(f"{p_path}.slug", "manifest_invalid_page_slug")
        compiled_pages.append({
            "id": page.get("id") or f"ai-page-{idx}",
            "name": str(page.get("name") or slug)[:80],
            "slug": slug,
            "headerMode": page.get("header_mode", "shared"),
            "footerMode": page.get("footer_mode", "shared"),
            "body": _compile_node(page["body"], f"{p_path}.body", counter),
        })

    shared = manifest.get("shared_regions") or {}
    if not isinstance(shared, dict):
        _fail("manifest.shared_regions", "manifest_invalid_shared_regions")
    empty_region = lambda rid, label: {
        "id": rid, "name": label, "type": "container", "props": {}, "styles": {}, "children": [], "layoutMode": "flex-row",
    }
    header_node = (
        _compile_node(shared["header"], "manifest.shared_regions.header", counter)
        if shared.get("header") else empty_region("ai-shared-header", "هدر")
    )
    footer_node = (
        _compile_node(shared["footer"], "manifest.shared_regions.footer", counter)
        if shared.get("footer") else empty_region("ai-shared-footer", "فوتر")
    )

    ds = manifest.get("design_system") or {}
    if not isinstance(ds, dict):
        _fail("manifest.design_system", "manifest_invalid_design_system")

    v4_payload = {
        "name": str(meta.get("name") or "قالب هوشمند راستیسی")[:120],
        "industry": str(meta.get("industry") or "")[:60],
        "style": str(meta.get("style") or "")[:60],
        "draftDoc": {
            "schemaVersion": "3.0-rastisi-universal-composition",
            "activePageId": compiled_pages[0]["id"],
            "pages": compiled_pages,
            "sharedRegions": {"header": header_node, "footer": footer_node},
            "designSystem": {
                "colors": ds.get("colors") if isinstance(ds.get("colors"), dict) else {},
                "typography": ds.get("typography") if isinstance(ds.get("typography"), dict) else {},
            },
            "components": [],
            "savedSections": [],
        },
    }
    return convert_v4_template(
        v4_payload,
        import_image=import_image,
        product_slots=product_slots,
    )


def build_capability_snapshot_v02() -> dict:
    """Build live v0.2 Capability Snapshot grounded in real R4 registries."""
    global_variants_count = (
        len(global_region_registry.GLOBAL_HEADER_REGION.variants)
        + len(global_region_registry.GLOBAL_FOOTER_REGION.variants)
        + len(global_region_registry.GLOBAL_MOBILE_NAV_REGION.variants)
    )
    return {
        "snapshot_version": "0.2.0",
        "counts": {
            "composition_node_types": len(ELEMENT_TYPES),
            "commercial_components": len(COMMERCIAL_COMPONENTS),
            "composition_structure_types": len(STRUCTURE_TYPES),
            "composition_operations": len(COMPOSITION_OPERATIONS_V02),
            "registered_sections": len(section_registry.list_definitions()),
            "registered_storefront_templates": len(layout_preset_registry.list_layout_presets()),
            "registered_storefront_template_versions": len(layout_preset_registry.LAYOUT_PRESET_VERSION_REGISTRY),
            "row_container_presets": len(container_service.LAYOUT_PRESETS) + len(container_service.STACKED_LAYOUT_PRESETS),
            "appearance_templates": len(appearance_registry.list_templates()),
            "appearance_palettes": len(appearance_registry.list_palettes()),
            "design_properties": len(design_block.DESIGN_PROPERTIES),
            "canvas_properties": len(design_block.CANVAS_PROPERTIES),
            "premium_v3_icons": len(PREMIUM_ICON_IDS),
            "data_bindings": len(STABLE_DATA_BINDINGS_V02),
            "composition_supported_bindings": len(COMPOSITION_BINDING_NODE_REQUIREMENTS),
            "settings_field_types": len(settings_schema.ALLOWED_FIELD_TYPES),
            "global_regions": 3,
            "global_variants": global_variants_count,
        },
        "architecture": "hybrid_r4_storefront_factory",
        "customization_levels": ["standard", "configurable", "custom_native"],
        "commercial_components": sorted(COMMERCIAL_COMPONENTS),
        "composition_operations": list(COMPOSITION_OPERATIONS_V02),
        "composition_supported_bindings": sorted(COMPOSITION_BINDING_NODE_REQUIREMENTS.keys()),
        "master_only_mutations": ["registered_section.update_settings"],
        "data_bindings": dict(STABLE_DATA_BINDINGS_V02),
        "safe_formatters": list(SAFE_FORMATTERS_V02),
        "font_stacks": sorted(composition_design.FONT_STACKS.keys()),
        "master_portability_restrictions": {
            "excluded_from_registered_master": ["resource_source", "menu_picker", "rich_text"],
            "requires_product_remapping_on_gallery_install": sorted(PRODUCT_ELEMENTS),
        },
        **(_authoring_snapshot_extension()),
    }


def _authoring_snapshot_extension() -> dict:
    from . import authoring_contract

    contract = authoring_contract.build_authoring_contract()
    return {
        "authoring_standard_version": contract["standard_version"],
        "engine_compatibility_id": contract["engine_compatibility_id"],
        "authoring_contract_digest": authoring_contract.authoring_contract_digest(contract),
        "authoring_limits": dict(contract["package_structure"]["limits"]),
    }
