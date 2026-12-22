"""Single-source-of-truth RastiSi Template Authoring Standard & Capability Contract.

Every supported element, commercial component, CSS property, Design System token,
data binding, page role, and archive limit is derived directly from the live R4
composition engine and HTML/ZIP compiler registries so documentation, AI
instructions, machine-readable catalogs, and validator diagnostics cannot drift.
"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile

from PIL import Image

from .. import (
    composition_design,
    composition_style,
)
from ..composition_schema import (
    BREAKPOINTS,
    CART_COMPONENTS,
    CATALOG_COMPONENTS,
    CHECKOUT_COMPONENTS,
    COMMERCIAL_COMPONENTS,
    ELEMENT_TYPES,
    MANDATORY_CHECKOUT_COMPONENTS,
    MAX_BYTES as NATIVE_MAX_BYTES,
    MAX_DEPTH as NATIVE_MAX_DEPTH,
    MAX_NODES as NATIVE_MAX_NODES,
    MAX_TRACKS,
    NATIVE_ROLE_CANONICAL_PATHS,
    OPERATIONAL_SYSTEM_ROLES,
    PAGE_CUSTOMIZATION_MODES,
    PRODUCT_DETAIL_COMPONENTS,
    PRODUCT_ELEMENTS,
    ROLE_COMPONENTS,
    STRUCTURE_TYPES,
)
from . import ai_manifest_import, html_template_import
from .canonical_routes import normalize_canonical_route

AUTHORING_STANDARD_VERSION = "1.0.0"
ENGINE_COMPATIBILITY_ID = "rastisi-r4-composition-v1/ai-manifest-v0.2"
CONTACT_FORM_LIMIT_EN = (
    "Uploaded generic forms and form controls do not become functional R4 forms. "
    "Use the native contact_info component for contact details. For submissions, link to "
    "a published store content page with its platform contact form enabled. Use the actual page link, such as /pages/support/, after the merchant enables the form."
)
CONTACT_FORM_LIMIT_FA = (
    "فرم‌های عمومی و فیلدهای بارگذاری‌شده به فرم عملیاتی R4 تبدیل نمی‌شوند. "
    "برای اطلاعات تماس از مؤلفه contact_info استفاده کنید. برای ارسال پیام، به صفحه محتوای "
    "منتشرشده فروشگاه که فرم تماس پلتفرم در آن فعال است پیوند دهید. پس از فعال‌سازی فرم، از مسیر واقعی صفحه، مانند /pages/support/، استفاده کنید."
)


SUPPORT_TIERS = (
    "fully_supported",
    "supported_with_restrictions",
    "partially_supported",
    "unsupported",
    "not_yet_verified",
)

# Verified HTML/CSS -> Native R4 mapping table anchored directly to html_template_import
_VERIFIED_CSS_PROPERTY_NOTES = {
    "color": ("foreground", "fully_supported", "Hex (#RRGGBB) or :root CSS variable resolving to hex"),
    "background-color": ("background", "fully_supported", "Hex (#RRGGBB) or :root CSS variable resolving to hex"),
    "border-color": ("border_color", "fully_supported", "Hex (#RRGGBB) or :root CSS variable"),
    "border-bottom-color": ("border_bottom_color", "fully_supported", "Hex (#RRGGBB) or :root CSS variable"),
    "font-size": ("font_size_px", "fully_supported", "10px..72px (px or rem converted at 16px base)"),
    "font-weight": ("font_weight", "fully_supported", "100..900 integer or normal/bold"),
    "font-family": ("font_family", "supported_with_restrictions", "Mapped to approved FONT_STACKS keys"),
    "gap": ("gap_px", "fully_supported", "0px..64px"),
    "row-gap": ("gap_px", "supported_with_restrictions", "Normalized to unified gap_px (0..64px)"),
    "column-gap": ("gap_px", "supported_with_restrictions", "Normalized to unified gap_px (0..64px)"),
    "align-items": ("align_items", "fully_supported", "stretch, center, start, end, flex-start, flex-end, baseline, normal"),
    "justify-content": ("justify_content", "fully_supported", "stretch, center, start, end, flex-start, flex-end, space-between, space-around, space-evenly, normal"),
    "flex-wrap": ("flex_wrap", "fully_supported", "wrap, nowrap, wrap-reverse"),
    "direction": ("direction", "fully_supported", "rtl or ltr"),
    "order": ("order", "fully_supported", "-100..100 integer"),
    "position": ("position", "supported_with_restrictions", "static, relative, absolute only (fixed/sticky normalized or warned)"),
    "z-index": ("z_index", "fully_supported", "-100..100 integer"),
    "line-height": ("line_height", "fully_supported", "0.25..10 unitless"),
    "opacity": ("opacity_pct", "fully_supported", "0..1 normalized to 0..100%"),
    "letter-spacing": ("letter_spacing_px", "fully_supported", "-20px..64px"),
    "text-decoration": ("text_decoration", "fully_supported", "none, underline, overline, line-through"),
    "text-align": ("align", "fully_supported", "start, center, end, left, right, justify"),
    "border-width": ("border_width_px", "fully_supported", "0px..32px"),
    "border-style": ("border_style", "fully_supported", "none, solid, dashed, dotted, double"),
    "border-bottom-width": ("border_bottom_width_px", "fully_supported", "0px..32px"),
    "border-bottom-style": ("border_bottom_style", "fully_supported", "none, solid, dashed, dotted, double"),
    "overflow": ("overflow", "fully_supported", "visible, hidden, clip, auto, scroll"),
    "left": ("x_px", "supported_with_restrictions", "0px..4096px (free/absolute positioning)"),
    "top": ("y_px", "supported_with_restrictions", "0px..4096px (free/absolute positioning)"),
    "padding": ("padding_edges", "fully_supported", "1-4 length values, 0px..256px per edge"),
    "margin": ("margin_edges", "supported_with_restrictions", "1-4 numeric px/rem values (-256px..256px); auto is UNSUPPORTED (use parent flex alignment)"),
    "border-radius": ("radius_corners", "fully_supported", "1-4 length values, 0px..256px per corner"),
    "box-shadow": ("custom_shadow", "supported_with_restrictions", "Single outer shadow (0 or px offsets + #hex/rgb/rgba) or none; inset/multi-shadow unsupported"),
    "display": ("flow", "supported_with_restrictions", "flex (row/column) and grid (1..12 tracks); inline-block/table normalized"),
    "grid-template-columns": ("grid_tracks", "supported_with_restrictions", "1..12 tracks using fr, px, %, auto, or repeat(N, 1fr)"),
    "background-image": ("background_asset_id", "supported_with_restrictions", "Local raster asset url(...) imported into target store MediaAsset"),
    "width": ("width", "supported_with_restrictions", "fixed px (0..4096), 100% -> fill, auto -> hug"),
    "height": ("height", "supported_with_restrictions", "fixed px (0..4096), 100% -> fill, auto -> hug"),
}

_UNSUPPORTED_CSS_FEATURES = [
    {"feature": "Pseudo-elements (::before, ::after)", "status": "unsupported", "reason": "Compiled to static R4 nodes; decorative pseudo-elements are not preserved."},
    {"feature": "CSS Animations & Keyframes (@keyframes, animation)", "status": "unsupported", "reason": "Not part of deterministic R4 style schema."},
    {"feature": "position: fixed / position: sticky", "status": "unsupported", "reason": "Only static, relative, and absolute are supported on R4 nodes."},
    {"feature": "CSS calc(), clamp(), min(), max()", "status": "unsupported", "reason": "Use explicit px, rem, %, or fr track values."},
    {"feature": "External @import / @font-face remote URLs", "status": "unsupported", "reason": "Use approved built-in FONT_STACKS keys to guarantee offline/RTL typography."},
    {"feature": "Complex grid-template-areas / subgrid", "status": "unsupported", "reason": "Use grid-template-columns with 1..12 explicit tracks."},
    {"feature": "Universal selector '*' resets (non-box-sizing)", "status": "unsupported", "reason": "Triggers unsupported_css_selector; apply resets to body or explicit classes."},
    {"feature": "margin-left: auto / margin-right: auto / margin: 0 auto", "status": "unsupported", "reason": "R4 length parser accepts numeric px/rem only; use parent flex centering."},
    {"feature": "border-top-* / border-left-* / border-right-*", "status": "unsupported", "reason": "Only all-sides border-* and border-bottom-* are supported in R4 style schema."},
]

_PROHIBITED_SECURITY_ITEMS = [
    {"item": "Executable JavaScript (<script>, inline on* handlers, javascript: URLs, .js files)", "enforcement": "stripped_or_blocked"},
    {"item": "Embedded frames & plugins (<iframe>, <frame>, <object>, <embed>)", "enforcement": "stripped_or_blocked"},
    {"item": "Django / server template expressions ({{ }}, {% %}, {# #})", "enforcement": "blocked"},
    {"item": "Imported payment logic, checkout form action overrides, or client-controlled prices/totals", "enforcement": "blocked"},
    {"item": "External executable dependencies or remote unapproved asset hotlinks", "enforcement": "blocked_or_warned"},
    {"item": "Cross-store / unauthorized resource IDs (store_id, tenant_id, foreign product_id/asset_id)", "enforcement": "blocked"},
    {"item": "Archive path traversal (.., absolute paths, symlinks, zip bombs > 100x ratio)", "enforcement": "blocked"},
    {"item": "Embedded credentials, API keys, tokens, or sensitive customer PII", "enforcement": "blocked"},
]


def build_authoring_contract() -> dict:
    """Build the authoritative machine-readable RastiSi Template Authoring Contract."""
    css_supported = []
    # Derive directly from html_template_import registries + verified composite properties
    compiler_css_keys = (
        set(html_template_import._COLOR_PROPERTIES.keys())
        | set(html_template_import._STYLE_PROPERTIES.keys())
        | set(html_template_import._EDGE_SINGLE_PROPERTIES.keys())
        | {"padding", "margin", "border-radius", "box-shadow", "display", "grid-template-columns", "background-image", "font-family", "width", "height"}
    )
    for prop in sorted(compiler_css_keys):
        if prop in _VERIFIED_CSS_PROPERTY_NOTES:
            native_key, status, restriction = _VERIFIED_CSS_PROPERTY_NOTES[prop]
        elif prop in html_template_import._EDGE_SINGLE_PROPERTIES:
            native_key = html_template_import._EDGE_SINGLE_PROPERTIES[prop]
            if prop in {"margin-left", "margin-right"}:
                status = "supported_with_restrictions"
                restriction = "Numeric px/rem (-256px..256px) ONLY; 'auto' is UNSUPPORTED (center with parent flex)"
            else:
                status = "fully_supported"
                restriction = "0px..256px (margin: -256px..256px; numeric only)"
        else:
            native_key = html_template_import._STYLE_PROPERTIES.get(prop, prop)
            status = "supported_with_restrictions"
            restriction = "Validated against R4 composition_style schema"
        css_supported.append({
            "css_property": prop,
            "native_mapping": native_key,
            "status": status,
            "restrictions": restriction,
        })

    data_bindings = []
    for binding_id, readiness in sorted(ai_manifest_import.STABLE_DATA_BINDINGS_V02.items()):
        in_comp = binding_id in ai_manifest_import.COMPOSITION_BINDING_NODE_REQUIREMENTS
        if in_comp:
            allowed_nodes, requires_slot = ai_manifest_import.COMPOSITION_BINDING_NODE_REQUIREMENTS[binding_id]
            status = "fully_supported" if readiness == "ready" else "partially_supported"
            nodes_list = sorted(allowed_nodes)
        else:
            requires_slot = False
            status = "supported_with_restrictions" if readiness == "ready" else "partially_supported"
            nodes_list = []
        data_bindings.append({
            "binding_id": binding_id,
            "readiness": readiness,
            "status": status,
            "composition_node_types": nodes_list,
            "requires_product_slot": requires_slot,
            "master_portable": True,
        })

    principal_pages = [
        {"slug": "/", "role": "home", "canonical_file": "index.html", "mode": "custom_native", "status": "fully_supported", "required": True},
        {"slug": "/products", "role": "product_listing", "canonical_file": "products.html", "mode": "custom_native", "status": "fully_supported", "required": False},
        {"slug": "/product-detail", "role": "product_detail", "canonical_file": "product-detail.html", "mode": "custom_native", "status": "fully_supported", "required": False},
        {"slug": "/collections", "role": "category", "canonical_file": "categories.html", "mode": "custom_native", "status": "fully_supported", "required": False},
        {"slug": "/brands", "role": "brand", "canonical_file": "brands.html", "mode": "custom_native", "status": "fully_supported", "required": False},
        {"slug": "/search", "role": "search", "canonical_file": "search.html", "mode": "custom_native", "status": "fully_supported", "required": False},
        {"slug": "/journal", "role": "blog_listing", "canonical_file": "blog.html", "mode": "custom_native", "status": "fully_supported", "required": False},
        {"slug": "/journal-article", "role": "blog_article", "canonical_file": "article.html", "mode": "custom_native", "status": "fully_supported", "required": False},
        {"slug": "/about", "role": "about", "canonical_file": "about.html", "mode": "custom_native", "status": "fully_supported", "required": False},
        {"slug": "/contact", "role": "contact", "canonical_file": "contact.html", "mode": "custom_native", "status": "fully_supported", "required": False},
    ]

    standard_system_pages = [
        {"role": "cart", "route": "/cart/", "supplied_by_platform": True, "optional_custom_native": True, "status": "fully_supported"},
        {"role": "checkout", "route": "/checkout/", "supplied_by_platform": True, "optional_custom_native": True, "mandatory_components": sorted(MANDATORY_CHECKOUT_COMPONENTS), "status": "fully_supported"},
        {"role": "payment", "route": "/checkout/", "supplied_by_platform": True, "optional_custom_native": False, "status": "supported_with_restrictions", "note": "Payment gateway handoff is strictly platform-managed; imported payment JS/endpoints are prohibited."},
        {"role": "login", "route": "/account/login/", "supplied_by_platform": True, "optional_custom_native": True, "status": "fully_supported"},
        {"role": "account", "route": "/account/", "supplied_by_platform": True, "optional_custom_native": True, "status": "fully_supported"},
        {"role": "orders", "route": "/account/", "supplied_by_platform": True, "optional_custom_native": True, "status": "fully_supported"},
        {"role": "wishlist", "route": "/account/wishlist/", "supplied_by_platform": True, "optional_custom_native": True, "status": "fully_supported"},
        {"role": "legal_pages", "route": "/pages/<slug>/", "supplied_by_platform": True, "optional_custom_native": False, "status": "supported_with_restrictions", "note": "Inherits Global Design System styling; store-specific legal text (privacy, terms, returns) is managed independently by each authorized store."},
        {"role": "not_found", "route": "/404/", "supplied_by_platform": True, "optional_custom_native": True, "status": "fully_supported"},
    ]

    contract = {
        "standard_version": AUTHORING_STANDARD_VERSION,
        "engine_compatibility_id": ENGINE_COMPATIBILITY_ID,
        "ai_manifest_format": ai_manifest_import.MANIFEST_FORMAT,
        "ai_manifest_versions": sorted(ai_manifest_import.SUPPORTED_MANIFEST_VERSIONS),
        "support_tiers": list(SUPPORT_TIERS),
        "authoring_environments": {
            "master_studio": {
                "scope": "platform",
                "endpoint": "/admin-portal/storefront-builder/r4/v4/master/",
                "requires_superuser": True,
                "can_publish_to_gallery": True,
                "portability_required": True,
                "template_type_selector": False,
            },
            "customer_studio": {
                "scope": "private",
                "endpoint": "/admin-portal/storefront-builder/r4/v4/private/",
                "requires_superuser": False,
                "can_publish_to_gallery": False,
                "portability_required": False,
                "tenant_isolated": True,
                "template_type_selector": False,
            },
        },
        "package_structure": {
            "accepted_inputs": ["single .html/.htm file", ".zip package with index.html"],
            "encoding": "UTF-8",
            "entry_page_discovery": "index.html at archive root or single top-level folder",
            "allowed_raster_media": sorted(html_template_import._RASTER_SIGNATURES.keys()),
            "svg_and_icons": {
                "status": "supported_with_restrictions",
                "native_icons": "Use data-r4-icon=\"<RS-xxxx or alias>\" referencing 335 Premium V3 icons.",
                "inline_svg": "Arbitrary inline SVG is not kept as raw HTML; use raster PNG/JPEG/WebP for artwork and data-r4-icon for UI icons.",
            },
            "fonts": {
                "status": "supported_with_restrictions",
                "approved_stacks": dict(composition_design.FONT_STACKS),
            },
            "limits": {
                "max_html_bytes": html_template_import.MAX_HTML_BYTES,
                "max_archive_bytes": html_template_import.MAX_ARCHIVE_BYTES,
                "max_decompressed_bytes": html_template_import.MAX_DECOMPRESSED_BYTES,
                "max_compression_ratio": html_template_import.MAX_COMPRESSION_RATIO,
                "max_archive_files": html_template_import.MAX_ARCHIVE_FILES,
                "max_html_pages": html_template_import.MAX_HTML_PAGES,
                "max_asset_bytes": html_template_import.MAX_ASSET_BYTES,
                "max_total_assets_bytes": html_template_import.MAX_TOTAL_ASSETS,
                "max_html_nodes_per_page": html_template_import.MAX_HTML_NODES_PER_PAGE,
                "max_recommended_html_container_nesting": 6,
                "source_node_accounting_rule": "effective_source_nodes = visited_html_elements + independently_converted_text_nodes (checked per page body and per shared/override header/footer region; each nested HTML container adds 2 levels in native R4 tree)",
                "max_package_source_nodes": html_template_import.MAX_PACKAGE_SOURCE_NODES,
                "max_html_depth": html_template_import.MAX_HTML_DEPTH,
                "max_css_bytes": html_template_import.MAX_CSS_BYTES,
                "max_css_rules": html_template_import.MAX_CSS_RULES,
                "max_css_selectors_per_rule": html_template_import.MAX_CSS_SELECTORS_PER_RULE,
                "native_max_nodes": NATIVE_MAX_NODES,
                "native_max_depth": NATIVE_MAX_DEPTH,
                "native_max_bytes": NATIVE_MAX_BYTES,
                "max_layout_tracks": MAX_TRACKS,
            },
            "prohibited_files": [".js", ".mjs", ".cjs", ".php", ".py", ".sh", ".exe", ".bat", ".svg (as raw executable)", "symlinks", "absolute or .. paths"],
        },
        "contact_form_support": {"en": CONTACT_FORM_LIMIT_EN, "fa": CONTACT_FORM_LIMIT_FA},
        "page_architecture": {
            "modes": sorted(PAGE_CUSTOMIZATION_MODES),
            "shared_regions": ["header (<header> -> shared_header)", "navigation (<nav>)", "announcement (before_header)", "footer (<footer> -> shared_footer)", "global_design_system (:root tokens)"],
            "principal_pages": principal_pages,
            "standard_system_pages": standard_system_pages,
            "operational_system_roles": sorted(OPERATIONAL_SYSTEM_ROLES),
            "native_role_canonical_paths": dict(NATIVE_ROLE_CANONICAL_PATHS),
            "native_role_routes": dict(html_template_import.NATIVE_ROLE_ROUTES),
            "page_role_filename_map": dict(html_template_import.PAGE_ROLE_MAP),
        },
        "html_css_contract": {
            "native_element_types_count": len(ELEMENT_TYPES),
            "native_element_types": sorted(ELEMENT_TYPES),
            "structure_types": sorted(STRUCTURE_TYPES),
            "product_elements": sorted(PRODUCT_ELEMENTS),
            "commercial_components_count": len(COMMERCIAL_COMPONENTS),
            "commercial_components": {
                "product_detail": sorted(PRODUCT_DETAIL_COMPONENTS),
                "catalog": sorted(CATALOG_COMPONENTS),
                "cart": sorted(CART_COMPONENTS),
                "checkout": sorted(CHECKOUT_COMPONENTS),
                "role_and_content": sorted(ROLE_COMPONENTS),
            },
            "html_tags": {
                "container_tags": sorted(html_template_import._CONTAINER_TAGS),
                "text_tags": sorted(html_template_import._TEXT_TAGS),
                "heading_tags": ["h1", "h2", "h3", "h4", "h5", "h6"],
                "interactive_and_media_tags": ["a", "button", "img", "hr", "input[type=search]"],
                "stripped_tags": sorted(html_template_import._SKIP_TAGS),
            },
            "markers": {
                "product_slot_attribute": "data-product-slot=\"0\"",
                "native_element_attribute": "data-r4-element=\"<element_type>\"",
                "native_icon_attribute": "data-r4-icon=\"<RS-xxxx or icon key>\"",
                "product_class_map": dict(html_template_import._PRODUCT_CLASS_MAP),
                "commercial_class_map": dict(html_template_import._COMMERCIAL_CLASS_MAP),
                "data_r4_element_values": sorted(set(html_template_import._PRODUCT_DATA_MAP.keys()) | set(html_template_import._COMMERCIAL_DATA_MAP.keys())),
            },
            "css_supported_properties": css_supported,
            "css_unsupported_features": _UNSUPPORTED_CSS_FEATURES,
            "responsive": {
                "breakpoints": sorted(BREAKPOINTS),
                "media_query_syntax": "@media (max-width: 1024px) { ... } (tablet), @media (max-width: 640px) { ... } (mobile)",
                "sizing_modes": ["hug", "fixed", "fill"],
                "layout_flows": sorted(composition_style.CHOICES["flow"]),
            },
        },
        "data_bindings": {
            "bindings": data_bindings,
            "binding_categories": {
                "static_decorative": "Plain HTML headings, paragraphs, static promotional images without data-product-slot or data-r4-element.",
                "design_time_sample": "Fallback sample text/price inside data-r4-element nodes replaced by real store data at runtime.",
                "portable_product_slots": "data-product-slot=\"0..N\" containers; mandatory for public Master templates so each installing store maps its own catalog products.",
                "store_specific_bindings": "Allowed only in Private Customer Studio imports (bound to the authorized store's own product IDs and MediaAssets).",
                "runtime_route_context": "Dynamic PDP (/product-detail), Category (/collections), Brand (/brands), Search (/search), Blog (/journal-article) resolved automatically by RastiSi runtime.",
                "repeating_resource_context": "catalog_grid, related_products, blog_posts, cart_items, wishlist_items, account_orders rendered dynamically from live store database.",
            },
        },
        "global_design_system": {
            "semantic_colors": dict(composition_design.COLOR_LABELS),
            "css_token_prefix": "--sfb-r4-token-<name>",
            "system_css_var_propagation": {k: list(v) for k, v in composition_design._SYSTEM_COLOR_MAP.items()},
            "typography_fonts": dict(composition_design.FONT_STACKS),
            "configurable_tokens": {
                "content_width": {"narrow": "920px", "standard": "1200px", "wide": "1380px"},
                "card_radius": {"sharp": "4px", "soft": "14px", "rounded": "22px"},
                "density": {"compact": "10px", "normal": "16px", "spacious": "24px"},
            },
            "propagates_to_standard_pages": True,
            "accessibility_contrast_minimum": "4.5:1 (WCAG AA normal text)",
        },
        "security_contract": {
            "prohibitions": _PROHIBITED_SECURITY_ITEMS,
            "tenant_isolation": "Strict store scoping on all assets, product bindings, private templates, and draft/published versions.",
        },
    }
    return contract


def authoring_contract_digest(contract: dict | None = None) -> str:
    payload = contract if contract is not None else build_authoring_contract()
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def render_technical_standard_fa(contract: dict | None = None) -> str:
    c = contract or build_authoring_contract()
    lim = c["package_structure"]["limits"]
    colors = ", ".join(f"`{k}` ({v})" for k, v in c["global_design_system"]["semantic_colors"].items())
    fonts = ", ".join(f"`{k}`" for k in c["global_design_system"]["typography_fonts"].keys())
    principal_rows = "\n".join(
        f"| `{p['slug']}` | `{p['role']}` | `{p['canonical_file']}` | `{p['status']}` |"
        for p in c["page_architecture"]["principal_pages"]
    )
    sys_rows = "\n".join(
        f"| `{p['role']}` | `{p['route']}` | {'بله (تأمین خودکار پلتفرم)' if p['supplied_by_platform'] else 'خیر'} | `{p['status']}` |"
        for p in c["page_architecture"]["standard_system_pages"]
    )
    css_rows = "\n".join(
        f"| `{row['css_property']}` | `{row['native_mapping']}` | `{row['status']}` | {row['restrictions']} |"
        for row in c["html_css_contract"]["css_supported_properties"]
    )
    binding_rows = "\n".join(
        f"| `{b['binding_id']}` | `{b['status']}` | `{', '.join(b['composition_node_types']) or '—'}` | {'بله' if b['requires_product_slot'] else 'خیر'} |"
        for b in c["data_bindings"]["bindings"]
    )
    return f"""# استاندارد رسمی طراحی و تولید قالب فروشگاهی راستی‌سی (RastiSi Template Authoring Standard)

- **نسخه استاندارد:** `{c['standard_version']}`
- **شناسه سازگاری موتور:** `{c['engine_compatibility_id']}`
- **فرمت مانیفست هوشمند:** `{c['ai_manifest_format']}` (نسخه `{', '.join(c['ai_manifest_versions'])}`)
- **امضای زنده قرارداد (SHA-256):** `{authoring_contract_digest(c)[:16]}`

این سند مستقیماً از رجیستری‌های زندهٔ موتور بومی **R4** و کامپایلر **HTML/ZIP** تولید شده است و هیچ قابلیت پشتیبانی‌نشده‌ای را تبلیغ نمی‌کند.

## ۱. تفکیک محیط‌های ساخت قالب (بدون انتخابگر نوع قالب)
- **استودیوی مستر (Master Studio — مالک پلتفرم):** قالب‌های عمومی و قابل حمل برای انتشار در گالری عمومی می‌سازد. وابستگی به شناسه‌های خصوصی فروشگاه مرجع مجاز نیست.
- **استودیوی مشتری (Customer Studio — مدیر فروشگاه):** قالب‌های خصوصی اختصاصی همان فروشگاه را مستقیماً وارد، ویرایش، ذخیره و منتشر می‌کند و هرگز قالب عمومی یا رکورد گالری نمی‌سازد.
- مالکیت و مقصد قالب به‌صورت خودکار از محیط مجاز سمت سرور تعیین می‌شود.

## ۲. ساختار بسته (HTML تکی یا ZIP)
- **ورودی مجاز:** فایل تکی `.html` یا بسته `.zip` با کدگذاری `UTF-8` و فایل ورودی `index.html`.
- **رسانه‌های مجاز:** `{', '.join(c['package_structure']['allowed_raster_media'])}` با مسیر نسبی محلی (بدون `..` یا مسیر مطلق).
- **آیکون‌ها:** از `data-r4-icon="RS-xxxx"` (۳۳۵ آیکون استاندارد V3) استفاده کنید؛ SVG خام اجرایی نگهداری نمی‌شود.
- **فونت‌های مجاز:** {fonts}.
- **سقف‌های فنی واقعی کامپایلر:**
  - حداکثر حجم فایل HTML: `{lim['max_html_bytes'] // (1024 * 1024)} MB`
  - حداکثر حجم آرشیو ZIP و حجم بازشده: `{lim['max_archive_bytes'] // (1024 * 1024)} MB` (نسبت فشرده‌سازی ≤ `{lim['max_compression_ratio']}x`)
  - حداکثر تعداد فایل در آرشیو: `{lim['max_archive_files']}` | حداکثر صفحات HTML: `{lim['max_html_pages']}`
  - حداکثر گره منبع در هر صفحه: `{lim['max_html_nodes_per_page']}` | کل بسته: `{lim['max_package_source_nodes']}` | حداکثر عمق: `{lim['max_html_depth']}`
  - سقف سند بومی R4: `{lim['native_max_nodes']}` گره، عمق `{lim['native_max_depth']}`، حجم `{lim['native_max_bytes'] // 1024} KB`
  - حداکثر حجم هر تصویر: `{lim['max_asset_bytes'] // (1024 * 1024)} MB` | مجموع تصاویر: `{lim['max_total_assets_bytes'] // (1024 * 1024)} MB`
- **فایل‌های ممنوع:** `{', '.join(c['package_structure']['prohibited_files'])}`.

### نمونه ساختار استاندارد بسته ZIP
```text
storefront-template.zip
├── index.html
├── products.html
├── product-detail.html
├── categories.html
├── about.html
└── assets/
    ├── style.css
    ├── hero.png
    └── card-1.webp
```

## ۳. معماری هیبریدی صفحات
{CONTACT_FORM_LIMIT_FA}

حالت‌های پشتیبانی‌شدهٔ صفحه: `{', '.join(c['page_architecture']['modes'])}`.

### صفحات اصلی قابل طراحی سفارشی (Principal Pages)
| مسیر کانونیکال | نقش صفحه | نام فایل استاندارد | وضعیت پشتیبانی |
|---|---|---|---|
{principal_rows}

### صفحات عملیاتی و حقوقی تأمین‌شده توسط پلتفرم (Standard System Pages)
نیازی به طراحی مجدد این صفحات در هر بسته نیست؛ پلتفرم آن‌ها را با ارث‌بری از Global Design System تأمین می‌کند (محتوای حقوقی هر فروشگاه جداگانه مدیریت می‌شود):

| نقش | مسیر اجرایی | تأمین خودکار | وضعیت پشتیبانی |
|---|---|---|---|
{sys_rows}

## ۴. قرارداد HTML و CSS بومی
- **تعداد کل گره‌های بومی R4:** `{c['html_css_contract']['native_element_types_count']}` نوع گره شامل `{c['html_css_contract']['commercial_components_count']}` کامپوننت تجاری.
- **نشانگرهای معتبر HTML:**
  - جایگاه قابل حمل محصول: `data-product-slot="0"`
  - عنصر بومی: `data-r4-element="<type>"`
  - آیکون بومی: `data-r4-icon="<RS-xxxx>"`
  - کلاس‌های تجاری شناخته‌شده: `{', '.join(sorted(c['html_css_contract']['markers']['commercial_class_map'].keys()))}`
  - کلاس‌های محصول شناخته‌شده: `{', '.join(sorted(c['html_css_contract']['markers']['product_class_map'].keys()))}`
- **واکنش‌گرایی (Responsive):** `{c['html_css_contract']['responsive']['media_query_syntax']}`
- **ویژگی‌های CSS پشتیبانی‌شده:**

| ویژگی CSS | نگاشت بومی R4 | وضعیت | محدودیت / توضیح |
|---|---|---|---|
{css_rows}

### موارد پشتیبانی‌نشده در CSS
""" + "\n".join(f"- **{u['feature']}** (`{u['status']}`): {u['reason']}" for u in c["html_css_contract"]["css_unsupported_features"]) + f"""

## ۵. قرارداد اتصال داده (Data Bindings)
| شناسه اتصال | وضعیت | گره‌های بومی مجاز | نیازمند `data-product-slot` |
|---|---|---|---|
{binding_rows}

## ۶. سیستم طراحی سراسری (Global Design System)
- **توکن‌های رنگ معنایی:** {colors}
- **پیشنهاد تعریف در CSS:** تعریف متغیرها در `:root` (مانند `--primary`, `--accent`, `--background`, `--surface`, `--text`, `--muted`).
- **انتشار خودکار به صفحات استاندارد فروشگاه:** بله (شامل دکمه‌ها، ورودی‌ها، کارت‌ها، جداول و حالت‌های `:focus-visible` و `:disabled` با کنتراست حداقل `4.5:1`).

## ۷. اتصال فهرست تکرارشونده محصولات و ایمنی واکنش‌گرا
- **شبکه محصولات زنده (`catalog_grid`):** با ویژگی‌های `data-r4-element="catalog_grid"`، `data-r4-source="auto|newest|bestsellers|discounted"`، `data-r4-limit="6"` و `data-columns="3"` به کاتالوگ واقعی فروشگاه متصل می‌شود و در فروشگاه منتشرشده هرگز مقادیر نمونه طراحی نشت نمی‌دهد.
- **ایمنی واکنش‌گرای اجزای عملیاتی:** مخفی کردن اجزای عملیاتی الزامی (مستقیماً یا از طریق والد مخفی) در هر یک از نماهای دسکتاپ، تبلت یا موبایل (`display: none` / `overrides.*.hidden`) هنگام انتشار مسدود می‌شود (`hidden_mandatory_commercial_component` / `missing_mandatory_checkout_component`).
- **ناوبری موبایل (`mobile_nav`):** سلسله‌مراتب منوی واقعی هدر قالب و مقصدهای مجاز را حفظ می‌کند.

## ۸. قرارداد امنیتی (Security Contract)
""" + "\n".join(f"- **{p['item']}** (`{p['enforcement']}`)" for p in c["security_contract"]["prohibitions"]) + "\n"


def render_technical_standard_en(contract: dict | None = None) -> str:
    c = contract or build_authoring_contract()
    lim = c["package_structure"]["limits"]
    principal_rows = "\n".join(
        f"| `{p['slug']}` | `{p['role']}` | `{p['canonical_file']}` | `{p['status']}` |"
        for p in c["page_architecture"]["principal_pages"]
    )
    sys_rows = "\n".join(
        f"| `{p['role']}` | `{p['route']}` | {'Yes (Platform-supplied)' if p['supplied_by_platform'] else 'No'} | `{p['status']}` |"
        for p in c["page_architecture"]["standard_system_pages"]
    )
    css_rows = "\n".join(
        f"| `{row['css_property']}` | `{row['native_mapping']}` | `{row['status']}` | {row['restrictions']} |"
        for row in c["html_css_contract"]["css_supported_properties"]
    )
    binding_rows = "\n".join(
        f"| `{b['binding_id']}` | `{b['status']}` | `{', '.join(b['composition_node_types']) or '—'}` | {'Yes' if b['requires_product_slot'] else 'No'} |"
        for b in c["data_bindings"]["bindings"]
    )
    return f"""# RastiSi Official Template Authoring Standard (English Technical Specification)

- **Standard Version:** `{c['standard_version']}`
- **Engine Compatibility ID:** `{c['engine_compatibility_id']}`
- **AI Manifest Format:** `{c['ai_manifest_format']}` (`{', '.join(c['ai_manifest_versions'])}`)
- **Live Contract Digest (SHA-256):** `{authoring_contract_digest(c)[:16]}`

This specification is generated directly from the live RastiSi R4 composition engine and HTML/ZIP compiler registries.

## 1. Authoring Environments & Scope Separation
- **Master Studio (Platform Owner):** Authors portable public templates for the Template Gallery. Must not depend on private store IDs.
- **Customer Studio (Store Administrator):** Imports, edits, saves, and publishes private designs strictly within the authorized store. Never creates Master templates or Gallery releases.
- No template-type selector is exposed; scope is derived strictly from server-side authorization.

## 2. Package Structure & Limits
- **Inputs:** Single UTF-8 `.html` file or `.zip` archive with `index.html` at root (or single top-level folder).
- **Allowed Raster Media:** `{', '.join(c['package_structure']['allowed_raster_media'])}` via local relative paths.
- **Icons & SVG:** Use `data-r4-icon="<RS-xxxx>"` (335 Premium V3 icons). Raw inline SVG is not preserved as executable HTML.
- **Approved Font Stacks:** `{', '.join(c['global_design_system']['typography_fonts'].keys())}`.
- **Hard Compiler & Engine Limits:**
  - Max HTML file: `{lim['max_html_bytes']}` bytes | Max ZIP / decompressed: `{lim['max_archive_bytes']}` bytes (ratio ≤ `{lim['max_compression_ratio']}x`)
  - Max files: `{lim['max_archive_files']}` | Max HTML pages: `{lim['max_html_pages']}`
  - Max source nodes/page: `{lim['max_html_nodes_per_page']}` | Max package source nodes: `{lim['max_package_source_nodes']}` | Max depth: `{lim['max_html_depth']}`
  - Max native R4 nodes: `{lim['native_max_nodes']}` | Max native depth: `{lim['native_max_depth']}` | Max native JSON: `{lim['native_max_bytes']}` bytes
  - Max asset size: `{lim['max_asset_bytes']}` bytes | Max total assets: `{lim['max_total_assets_bytes']}` bytes
- **Prohibited Files:** `{', '.join(c['package_structure']['prohibited_files'])}`.

## 3. Hybrid Page Architecture
{CONTACT_FORM_LIMIT_EN}

Supported page modes: `{', '.join(c['page_architecture']['modes'])}`.

### Principal Custom-Designed Pages
| Canonical Path | Role | Canonical Filename | Support Status |
|---|---|---|---|
{principal_rows}

### Standard Platform-Supplied Operational & Legal Pages
| Role | Runtime Route | Platform Supplied | Support Status |
|---|---|---|---|
{sys_rows}

## 4. HTML & CSS Authoring Contract
- **Native R4 Node Types:** `{c['html_css_contract']['native_element_types_count']}` (including `{c['html_css_contract']['commercial_components_count']}` commercial components).
- **Valid Markers:** `data-product-slot="0"`, `data-r4-element="<type>"`, `data-r4-icon="<RS-xxxx>"`.
- **Responsive Media Queries:** `{c['html_css_contract']['responsive']['media_query_syntax']}`.

| CSS Property | Native R4 Mapping | Status | Restrictions |
|---|---|---|---|
{css_rows}

### Unsupported CSS Features
""" + "\n".join(f"- **{u['feature']}** (`{u['status']}`): {u['reason']}" for u in c["html_css_contract"]["css_unsupported_features"]) + f"""

## 5. Data Bindings Contract
| Binding ID | Status | Allowed Composition Nodes | Requires `data-product-slot` |
|---|---|---|---|
{binding_rows}

## 6. Global Design System
- **Semantic Colors:** `{', '.join(c['global_design_system']['semantic_colors'].keys())}`
- **Propagates to Standard Operational Pages:** Yes (WCAG AA contrast ≥ 4.5:1 on buttons, inputs, cards, tables, `:focus-visible`, `:disabled`).

## 7. Repeating Catalogue Bindings & Responsive Commercial Safety
- **Live Repeating Catalogue (`catalog_grid`):** Use `data-r4-element="catalog_grid"` with `data-r4-source="auto|newest|bestsellers|discounted"`, `data-r4-limit="6"`, and `data-columns="3"`. Published commercial storefronts always render authorized store records and never leak design-time sample cards.
- **Mandatory Responsive Commercial Safety:** Hiding mandatory operational components (directly or via a hidden ancestor) on Desktop, Tablet, OR Mobile is blocked before publication (`hidden_mandatory_commercial_component` / `missing_mandatory_checkout_component`).
- **Mobile Navigation (`mobile_nav`):** Preserves the authored header menu hierarchy and authorized destinations.

## 8. Security Contract
""" + "\n".join(f"- **{p['item']}** (`{p['enforcement']}`)" for p in c["security_contract"]["prohibitions"]) + "\n"


def render_frontend_developer_guide(contract: dict | None = None) -> str:
    c = contract or build_authoring_contract()
    return f"""# RastiSi Frontend Developer Guide — Building Native R4 HTML/ZIP Templates

**Standard Version:** `{c['standard_version']}` | **Engine Compatibility:** `{c['engine_compatibility_id']}`

## Quick Start Checklist
1. Create a UTF-8 folder with `index.html` (homepage) and optional principal pages (`products.html`, `product-detail.html`, `categories.html`, `about.html`, `contact.html`).
2. Place CSS in `assets/style.css` and local raster images (`.png`, `.jpg`, `.webp`) in `assets/images/`.
3. Define `:root` semantic colors (`--primary`, `--secondary`, `--accent`, `--background`, `--surface`, `--text`, `--muted`) with ≥ 4.5:1 text contrast.
4. Put shared header inside `<header>` and shared footer inside `<footer>`.
5. Mark commercial widgets with exact R4 markers:
   - Store logo: `<a class="store-logo" href="/">...</a>`
   - Search: `<input type="search" placeholder="...">` or `data-r4-element="search"`
   - Account / Cart: `class="store-account"`, `class="store-cart"`
   - Product card slot: `<article class="product-card" data-product-slot="0">` containing `data-r4-element="product_image"`, `product_title`, `product_price`, `add_to_cart`, `wishlist`.
   - Catalog / PDP widgets: `data-r4-element="catalog_filters"`, `catalog_grid`, `catalog_pagination`, `product_gallery`, `product_description`, `product_attributes`, `related_products`.
6. Do **not** include `<script>`, `.js` files, `<iframe>`, inline `on*` handlers, Django template syntax, or custom checkout/payment backends.
7. Zip the folder and run RastiSi Preflight Validator in Master Studio or Customer Studio before importing.

## Minimal Valid Product Card & Repeating Catalogue Examples
```html
<!-- Portable product slot card -->
<article class="product-card" data-product-slot="0">
  <div data-r4-element="product_image"></div>
  <h3 data-r4-element="product_title">Sample Product</h3>
  <span data-r4-element="product_price">2,500,000</span>
  <button data-r4-element="add_to_cart">افزودن به سبد خرید</button>
</article>

<!-- Live repeating catalogue grid bound to authorized store data -->
<section data-r4-element="catalog_grid" data-r4-source="newest" data-r4-limit="6" data-columns="3" data-empty-label="محصولی یافت نشد."></section>

<!-- Responsive Global Design System & Safe Breakpoints -->
<style>
  :root {{ --primary: #1a2433; --accent: #c59d5f; --background: #faf9f6; --surface: #ffffff; --text: #16181d; --muted: #64748b; }}
  .hero-grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 24px; }}
  @media (max-width: 767px) {{ .hero-grid {{ grid-template-columns: 1fr; }} }}
</style>
```
> **Mandatory Responsive Commercial Safety:** Never apply `display: none` (or hidden ancestors) to mandatory checkout or operational components at Desktop, Tablet, or Mobile breakpoints.
"""


def compile_instruction_package(
    options: dict | None = None,
    *,
    scope: str = "private",
    lang: str = "fa",
    instruction_language: str | None = None,
    provider: str = "universal",
    expected_registry_digest: str | None = None,
    expected_standard_version: str | None = None,
    expected_contract_schema_version: str | None = None,
) -> dict:
    """Compile the canonical three-layer contract, validate it, and render FA & EN instructions."""
    from . import instruction_compiler

    norm_scope = "platform" if str(scope or "").strip().lower() == "platform" else "private"
    norm_lang = instruction_language if instruction_language is not None else lang
    if norm_lang not in ("fa", "en"):
        raise ValueError("invalid_instruction_language")
    norm_provider = str(provider or "universal").strip().lower()
    if norm_provider not in instruction_compiler.SUPPORTED_PROVIDERS:
        norm_provider = "universal"

    contract = instruction_compiler.compile_instruction_contract(
        options,
        scope=norm_scope,
        expected_registry_digest=expected_registry_digest,
        expected_standard_version=expected_standard_version,
        expected_contract_schema_version=expected_contract_schema_version,
    )
    instruction_fa = instruction_compiler.render_instruction_from_contract(
        contract, lang="fa", provider=norm_provider,
    )
    instruction_en = instruction_compiler.render_instruction_from_contract(
        contract, lang="en", provider=norm_provider,
    )
    return {
        "contract": contract,
        "validation": contract["validation"],
        "review_summary": {
            **instruction_compiler.build_review_summary(contract),
            "instruction_language": norm_lang,
        },
        "instruction": instruction_en if norm_lang == "en" else instruction_fa,
        "instruction_fa": instruction_fa,
        "instruction_en": instruction_en,
        "lang": norm_lang,
        "instruction_language": norm_lang,
        "provider": norm_provider,
        "scope": norm_scope,
    }


def render_ai_master_instruction(
    options: dict | None = None,
    *,
    scope: str = "customer",
    lang: str = "fa",
    provider: str = "universal",
) -> str:
    """Generate a complete, deterministic, self-contained AI instruction from live R4 contracts."""
    pkg = compile_instruction_package(
        options,
        scope="platform" if scope == "platform" else "private",
        lang=lang,
        provider=provider,
    )
    return pkg["instruction"]


def build_minimal_compatible_example_zip(*, lang: str = "fa") -> bytes:
    """Build a verified minimal working HTML/ZIP example package directly from the contract."""
    img_buf = io.BytesIO()
    Image.new("RGB", (640, 360), (26, 46, 78)).save(img_buf, format="PNG")
    hero_png = img_buf.getvalue()

    card_buf = io.BytesIO()
    Image.new("RGB", (400, 400), (218, 226, 238)).save(card_buf, format="PNG")
    card_png = card_buf.getvalue()

    is_fa = lang != "en"
    html_lang = "fa" if is_fa else "en"
    html_dir = "rtl" if is_fa else "ltr"
    title = "قالب نمونه سازگار راستی‌سی" if is_fa else "RastiSi Compatible Starter Template"
    hero_h1 = "فروشگاه مدرن با موتور بومی R4" if is_fa else "Modern Storefront on Native R4"
    hero_p = "طراحی تمیز، واکنش‌گرا و آماده اتصال به کاتالوگ واقعی فروشگاه." if is_fa else "Clean, responsive design ready for live store catalog data."
    cta = "مشاهده محصولات" if is_fa else "Browse Products"

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "assets/style.css",
            """:root {
  --primary: #1B3A6B;
  --secondary: #335C9E;
  --accent: #0F766E;
  --background: #F8FAFC;
  --surface: #FFFFFF;
  --text: #0F172A;
  --muted: #475569;
  --border: #E2E8F0;
}
body { background-color: var(--background); color: var(--text); font-family: 'Vazirmatn', sans-serif; margin: 0; }
header { background-color: var(--surface); border-bottom-width: 1px; border-bottom-style: solid; border-bottom-color: var(--border); padding: 16px 24px; display: flex; justify-content: space-between; align-items: center; gap: 16px; }
nav { display: flex; gap: 16px; align-items: center; }
.hero { background-color: var(--surface); padding: 32px 24px; display: grid; grid-template-columns: 1fr 1fr; gap: 24px; align-items: center; }
.cta-btn { background-color: var(--primary); color: #FFFFFF; padding: 12px 24px; border-radius: 10px; text-decoration: none; }
.products-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 20px; padding: 24px; }
.product-card { background-color: var(--surface); border-width: 1px; border-style: solid; border-color: var(--border); border-radius: 14px; padding: 16px; display: flex; flex-direction: column; gap: 10px; }
.add-btn { background-color: var(--accent); color: #FFFFFF; padding: 10px 16px; border-radius: 8px; }
footer { background-color: var(--primary); color: #FFFFFF; padding: 24px; text-align: center; }
@media (max-width: 1024px) { .hero { grid-template-columns: 1fr; } .products-grid { grid-template-columns: repeat(2, 1fr); } }
@media (max-width: 640px) { .products-grid { grid-template-columns: 1fr; } }
""",
        )
        zf.writestr("assets/hero.png", hero_png)
        zf.writestr("assets/card.png", card_png)
        zf.writestr(
            "index.html",
            f"""<!doctype html>
<html lang="{html_lang}" dir="{html_dir}">
<head><meta charset="utf-8"><title>{title}</title><link rel="stylesheet" href="assets/style.css"></head>
<body>
  <header>
    <a class="store-logo" href="/">{title}</a>
    <nav>
      <a href="index.html">{'خانه' if is_fa else 'Home'}</a>
      <a href="products.html">{'محصولات' if is_fa else 'Products'}</a>
      <a href="/cart/">{'سبد خرید' if is_fa else 'Cart'}</a>
    </nav>
    <div class="store-cart">{'سبد' if is_fa else 'Cart'}</div>
  </header>
  <main>
    <section class="hero">
      <div>
        <h1>{hero_h1}</h1>
        <p>{hero_p}</p>
        <a class="cta-btn" href="products.html">{cta}</a>
      </div>
      <img src="assets/hero.png" alt="{hero_h1}">
    </section>
    <section class="products-grid">
      <article class="product-card" data-product-slot="0">
        <div data-r4-element="product_image"></div>
        <h3 data-r4-element="product_title">{'محصول منتخب اول' if is_fa else 'Featured Item 1'}</h3>
        <span data-r4-element="product_price">1,850,000</span>
        <button class="add-btn" data-r4-element="add_to_cart">{'افزودن به سبد' if is_fa else 'Add to Cart'}</button>
      </article>
      <article class="product-card" data-product-slot="1">
        <div data-r4-element="product_image"></div>
        <h3 data-r4-element="product_title">{'محصول منتخب دوم' if is_fa else 'Featured Item 2'}</h3>
        <span data-r4-element="product_price">2,400,000</span>
        <button class="add-btn" data-r4-element="add_to_cart">{'افزودن به سبد' if is_fa else 'Add to Cart'}</button>
      </article>
    </section>
  </main>
  <footer><p>{CONTACT_FORM_LIMIT_FA if is_fa else CONTACT_FORM_LIMIT_EN}</p>
    <p>{'ساخته‌شده بر اساس استاندارد رسمی قالب راستی‌سی' if is_fa else 'Built with the official RastiSi Template Authoring Standard'}</p></footer>
</body>
</html>""",
        )
        zf.writestr(
            "products.html",
            f"""<!doctype html>
<html lang="{html_lang}" dir="{html_dir}">
<head><meta charset="utf-8"><title>{'محصولات' if is_fa else 'Products'}</title><link rel="stylesheet" href="assets/style.css"></head>
<body>
  <main>
    <section>
      <h1>{'فهرست محصولات' if is_fa else 'Catalog'}</h1>
      <div data-r4-element="catalog_filters"></div>
      <div data-r4-element="catalog_grid"></div>
      <div data-r4-element="catalog_pagination"></div>
    </section>
  </main>
</body>
</html>""",
        )
    return buf.getvalue()


def build_correction_instruction(analysis: dict, *, lang: str = "fa") -> str:
    """Generate a self-contained correction instruction directly from validator output."""
    outcome = analysis.get("acceptance_outcome") or (
        "CORRECTION_REQUIRED" if analysis.get("blocking_errors") else (
            "READY_WITH_WARNINGS" if analysis.get("diagnostics") else "READY"
        )
    )
    blocking = list(analysis.get("blocking_errors") or [])
    diagnostics = list(analysis.get("diagnostics") or [])
    pages = analysis.get("pages") or []
    limits = analysis.get("limits") or {}

    def _fmt_item(idx: int, item: dict, is_fa: bool) -> str:
        code = item.get("code") or "issue"
        sev = item.get("severity") or "warning"
        src = item.get("source_file") or item.get("path") or "package"
        role = item.get("page_role") or item.get("page") or ""
        elem = item.get("source_element") or ""
        line = item.get("line")
        col = item.get("column")
        loc = f"{src}" + (f":{line}:{col}" if line else "")
        prop = item.get("unsupported_property") or item.get("detail") or ""
        actual = item.get("actual_value")
        allowed = item.get("allowed_value")
        reason = (item.get("reason_fa") or item.get("message_fa") or "") if is_fa else (item.get("reason_en") or item.get("message_en") or "")
        sugg = (item.get("suggestion_fa") or item.get("remediation_fa") or "") if is_fa else (item.get("suggestion_en") or item.get("remediation_en") or "")
        requirement = item.get("requirement_id") or "IMPORT-001"
        parts = [f"{idx}. **[{sev}] `{code}`** (`{requirement}`) — `{loc}`"]
        if route := item.get("page"):
            parts.append(f"route=`{route}`")
        if role:
            parts.append(f"({role})")
        if elem:
            parts.append(f"element `<{elem}>`")
        if prop:
            parts.append(f"property/detail: `{prop}`")
        if actual is not None or allowed is not None:
            parts.append(f"actual=`{actual}`, allowed=`{allowed}`")
        return " ".join(parts) + f"\n   - {'علت' if is_fa else 'Reason'}: {reason}\n   - {'اصلاح پیشنهادی' if is_fa else 'Fix'}: {sugg}"

    # Group aliases by the authored route. Internal probe slugs are transient.
    inventory = {}
    for page in pages:
        source = page.get("path")
        if not source:
            continue
        try:
            route, _ = normalize_canonical_route(source)
        except ValueError:
            continue
        inventory.setdefault(route, []).append(source)
    routes = "\n".join(
        "- " + json.dumps({"route": route, "source_files": sorted(set(files))}, ensure_ascii=False)
        for route, files in sorted(inventory.items())
    ) or "—"
    assets = "\n".join(
        "- " + json.dumps(path, ensure_ascii=False) for path in sorted(set(analysis.get("assets") or []))
    ) or "—"
    from .instruction_compiler import CONTRACT_SCHEMA_VERSION

    schema = analysis.get("contract_schema_version") or CONTRACT_SCHEMA_VERSION
    registry = analysis.get("registry_digest") or authoring_contract_digest()

    complete = analysis.get("analysis_complete", True)
    incomplete_reason = analysis.get("diagnostics_incomplete_reason") or ""
    n_nodes_en = f"{analysis['native_nodes']}/{limits.get('max_nodes', 1536)}" if analysis.get("native_nodes") is not None else "not calculated (blocked before native compilation)"
    n_depth_en = f"{analysis['native_depth']}/{limits.get('max_depth', 14)}" if analysis.get("native_depth") is not None else "not calculated"
    n_nodes_fa = f"{analysis['native_nodes']}/{limits.get('max_nodes', 1536)}" if analysis.get("native_nodes") is not None else "محاسبه‌نشده (متوقف پیش از کامپایل بومی)"
    n_depth_fa = f"{analysis['native_depth']}/{limits.get('max_depth', 14)}" if analysis.get("native_depth") is not None else "محاسبه‌نشده"

    if lang == "en":
        blocking_md = "\n".join(_fmt_item(i + 1, b, False) for i, b in enumerate(blocking)) or "- None."
        warn_md = "\n".join(_fmt_item(i + 1, d, False) for i, d in enumerate(diagnostics)) or (
            "- None (verified complete)." if complete else f"- Analysis incomplete ({incomplete_reason}). Fix blocking errors above and re-validate."
        )
        if analysis.get("diagnostics_truncated"):
            detected = analysis.get("total_diagnostics_detected", len(diagnostics))
            dropped = analysis.get("diagnostics_dropped_count", 0)
            warn_md += f"\n\n> **Note (Truncated Diagnostics):** Displayed list reached protective cap (`{analysis.get('diagnostics_cap', html_template_import.MAX_DIAGNOSTICS)}`). True total detected: `{detected}` (`{dropped}` additional diagnostics omitted). Do NOT treat this list as complete; fix listed issues and re-validate."
        return f"""# RastiSi Automated Template Correction Instruction
- **Standard Version:** `{AUTHORING_STANDARD_VERSION}`
- **Engine Compatibility:** `{ENGINE_COMPATIBILITY_ID}`
- **Current contract schema:** `{schema}` | **Registry digest:** `{registry}`
- **Acceptance Outcome:** `{outcome}` | **Analysis Complete:** `{complete}`
- **Source Accounting:** raw_html_elements={analysis.get('raw_html_elements', 0)}, independent_text_nodes={analysis.get('independent_text_nodes', 0)}, effective_source_nodes={analysis.get('effective_source_nodes', analysis.get('source_nodes', 0))}, max_source_depth={analysis.get('max_source_depth', 0)}
- **Native R4 Metrics:** pages={analysis.get('page_count', len(pages))}, assets={analysis.get('asset_count', 0)}, native_nodes={n_nodes_en}, native_depth={n_depth_en}
- **Accounting Rule:** Each page's effective compiler source nodes (`visited HTML elements + independently converted text nodes`) must stay `<= {html_template_import.MAX_HTML_NODES_PER_PAGE}`. Each nested HTML container (`<div>`/`<section>`) adds 2 levels (container + cell) in native R4, so keep HTML container nesting `<= 6` levels to stay within `native_depth <= {limits.get('max_depth', 14)}`!

## Blocking Errors (Must Fix Before Import)
{blocking_md}

## Warnings & Fidelity Limitations (Recommended Fixes)
{warn_md}

## Preserve one page per canonical route
{routes}

## Preserve packaged assets
{assets}

{CONTACT_FORM_LIMIT_EN}

## Preservation & Redelivery Requirements
1. Preserve the original visual identity, colors, typography, RTL/LTR layout, and all principal pages.
2. Keep all text, prices, buttons, and commercial markers (`data-r4-element`, `data-product-slot`) independently editable — never bake UI controls into images.
3. Do NOT add `<script>`, `.js` files, `<iframe>`, inline `on*` handlers, Django template tags, or custom ecommerce backend logic.
4. Keep every page within `<= {html_template_import.MAX_HTML_NODES_PER_PAGE}` source nodes and `<= {html_template_import.MAX_HTML_DEPTH}` nesting depth, and total compiled R4 nodes `<= {limits.get('max_nodes', 1536)}`.
5. Deliver a **complete, updated downloadable ZIP archive** ready for re-upload and re-validation in RastiSi.
"""

    blocking_md = "\n".join(_fmt_item(i + 1, b, True) for i, b in enumerate(blocking)) or "- مورد مسدودکننده‌ای ثبت نشده است."
    warn_md = "\n".join(_fmt_item(i + 1, d, True) for i, d in enumerate(diagnostics)) or (
        "- هشداری ثبت نشده است (تحلیل کامل انجام شد)." if complete else f"- تحلیل کامل نشده است ({incomplete_reason}). ابتدا خطاهای مسدودکننده بالا را اصلاح و مجدداً بررسی کنید."
    )
    if analysis.get("diagnostics_truncated"):
        detected = analysis.get("total_diagnostics_detected", len(diagnostics))
        dropped = analysis.get("diagnostics_dropped_count", 0)
        warn_md += f"\n\n> **توجه (فهرست تشخیص‌ها بریده شده است):** نمایش به سقف حفاظتی (`{analysis.get('diagnostics_cap', html_template_import.MAX_DIAGNOSTICS)}`) رسید. تعداد واقعی کل تشخیص‌ها: `{detected}` (`{dropped}` مورد دیگر نمایش داده نشده است). این فهرست را کامل تلقی نکنید؛ پس از اصلاح موارد بالا مجدداً اعتبارسنجی کنید."
    return f"""# دستورالعمل خودکار اصلاح قالب فروشگاهی راستی‌سی
- **نسخه استاندارد:** `{AUTHORING_STANDARD_VERSION}`
- **شناسه سازگاری موتور:** `{ENGINE_COMPATIBILITY_ID}`
- **نسخه فعلی قرارداد:** `{schema}` | **هش رجیستری:** `{registry}`
- **نتیجه ارزیابی خودکار:** `{outcome}` | **تکمیل تحلیل:** `{'بله' if complete else 'ناقص (متوقف در اثر خطای مسدودکننده)'}`
- **شمارش منبع کامپایلر:** عناصر خام HTML={analysis.get('raw_html_elements', 0)} | گره‌های متنی مستقل={analysis.get('independent_text_nodes', 0)} | گره‌های موثر کامپایلر={analysis.get('effective_source_nodes', analysis.get('source_nodes', 0))} | عمق منبع={analysis.get('max_source_depth', 0)}
- **معیارهای بومی R4:** صفحات={analysis.get('page_count', len(pages))} | رسانه‌ها={analysis.get('asset_count', 0)} | گره‌های بومی R4={n_nodes_fa} | عمق بومی={n_depth_fa}
- **قاعده شمارش:** گره‌های موثر هر صفحه (`عناصر HTML + گره‌های متنی مستقل درون کانتینرها`) باید `≤ {html_template_import.MAX_HTML_NODES_PER_PAGE}` باشد. همچنین هر کانتینر تودرتو (`<div>`/`<section>`) در درخت بومی R4 دو سطح (کانتینر + سلول) ایجاد می‌کند؛ بنابراین تودرتویی کانتینرهای HTML را حداکثر `≤ 6` سطح نگه دارید تا عمق بومی از `{limits.get('max_depth', 14)}` فراتر نرود.

## خطاهای مسدودکننده (الزامی برای اصلاح پیش از ورود به استودیو)
{blocking_md}

## هشدارها و محدودیت‌های وفاداری بصری (پیشنهادی برای بهبود کیفیت)
{warn_md}

## برای هر مسیر کانونیکال یک صفحه حفظ کنید
{routes}

## رسانه‌های بسته را حفظ کنید
{assets}

{CONTACT_FORM_LIMIT_FA}

## الزامات حفظ طراحی و تحویل مجدد
1. هویت بصری اصلی، پالت رنگ، تایپوگرافی، جهت RTL/LTR و تمام صفحات اصلی بسته را حفظ کنید.
2. تمام متن‌ها، قیمت‌ها، دکمه‌ها و نشانگرهای تجاری (`data-r4-element` و `data-product-slot`) باید مستقل و قابل ویرایش باقی بمانند؛ کنترل‌های رابط کاربری را درون تصویر ادغام نکنید.
3. از افزودن `<script>`، فایل `.js`، `<iframe>`، رویدادهای `on*`، سینتکس قالب جنگو یا بک‌اند فروشگاهی جداگانه خودداری کنید.
4. تعداد گره‌های منبع هر صفحه را در سقف `≤ {html_template_import.MAX_HTML_NODES_PER_PAGE}`، عمق تودرتویی را در سقف `≤ {html_template_import.MAX_HTML_DEPTH}` و کل گره‌های بومی R4 را در سقف `≤ {limits.get('max_nodes', 1536)}` نگه دارید.
5. خروجی اصلاح‌شده را به‌صورت **یک بسته کامل و قابل دانلود ZIP** تحویل دهید تا مستقیماً دوباره در راستی‌سی آپلود و اعتبارسنجی شود.
"""
