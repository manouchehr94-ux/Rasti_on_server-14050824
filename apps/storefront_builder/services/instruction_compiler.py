"""RastiSi Deterministic Three-Layer AI Instruction Contract Compiler & Pre-Export Validator.

Compiles live R4 composition engine registries, HTML/ZIP importer rules, and
store-specific customer inputs into a single canonical, versioned, machine-validated
JSON contract, and deterministically renders semantically equivalent Persian (FA)
and English (EN) AI execution instructions plus thin model-specific launch adapters.

Architecture:
  Layer 1 — Immutable Universal Platform Contract (derived from live R4 registries)
  Layer 2 — Store-Specific Design Brief (dynamic per-store, zero hardcoded business)
  Layer 3 — Final Executable AI Instruction (FA & EN rendered from the same contract)
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path
from typing import Any

from .. import composition_design, composition_style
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
    OPERATIONAL_SYSTEM_ROLES,
    PRODUCT_DETAIL_COMPONENTS,
    PRODUCT_ELEMENTS,
    ROLE_COMPONENTS,
    STRUCTURE_TYPES,
)
from . import ai_manifest_import, html_template_import
from .canonical_routes import normalize_canonical_route

CONTRACT_SCHEMA_VERSION = "3.0.0"
COMPILER_VERSION = "3.0.0"

DIAGNOSTIC_TAXONOMY = (
    "BLOCKING_ERROR",
    "WARNING",
    "FIDELITY_LIMITATION",
    "PLATFORM_CONTRACT_MISMATCH",
    "UNVERIFIED",
)

STATUS_VOCABULARY = (
    "READY",
    "READY_WITH_WARNINGS",
    "CORRECTION_REQUIRED",
    "BLOCKED",
    "UNVERIFIED",
    "PASS",
    "FAIL",
)

STORE_LOCALE_DIRECTIONS = {"fa": "rtl", "en": "ltr"}

SUPPORTED_PROVIDERS = ("universal", "gemini", "chatgpt", "claude", "developer")

# Canonical page catalog for dynamic per-store page inventory resolution.
# No store-specific content is hardcoded; each store selects its own subset or custom slugs.
_CANONICAL_PAGE_CATALOG: dict[str, dict[str, Any]] = {
    "/": {
        "page_id": "home",
        "role": "home",
        "filename": "index.html",
        "name_en": "Homepage",
        "name_fa": "صفحه اصلی",
        "purpose_en": "Primary storefront landing page with hero, categories, featured products, and brand trust.",
        "purpose_fa": "صفحه اصلی فروشگاه شامل بنر قهرمان، دسته‌بندی‌ها، محصولات منتخب و عناصر اعتماد.",
        "default_sections_en": ["Hero banner", "Trust bar", "Featured categories", "Featured products (portable slots or catalog_grid)", "Promotional banner", "Testimonials"],
        "default_sections_fa": ["بنر قهرمان (Hero)", "نوار اعتماد", "دسته‌بندی‌های منتخب", "محصولات منتخب (جایگاه قابل حمل یا catalog_grid)", "بنر تبلیغاتی میانی", "دیدگاه مشتریان (نمونه طراحی)"],
        "optional_sections_en": ["Brand story strip", "Newsletter / announcement strip"],
        "optional_sections_fa": ["نوار معرفی برند", "نوار اطلاع‌رسانی"],
        "native_elements": ["section", "heading", "text", "image", "button", "catalog_grid", "product_image", "product_title", "product_price", "add_to_cart"],
        "data_sources": ["store.identity", "store.branding", "catalog_grid (auto|bestsellers|newest)", "portable product slots"],
        "data_bindings": ["rastisi.data.store.branding", "rastisi.data.store.identity", "rastisi.data.product.card", "rastisi.data.product.price", "rastisi.data.product.media", "rastisi.data.cart"],
    },
    "/products": {
        "page_id": "products",
        "role": "product_listing",
        "filename": "products.html",
        "name_en": "Product Listing",
        "name_fa": "فهرست محصولات",
        "purpose_en": "Full catalog listing with filters, repeating live product grid, and pagination.",
        "purpose_fa": "فهرست کامل محصولات فروشگاه همراه با فیلترها، شبکه زنده محصولات و صفحه‌بندی.",
        "default_sections_en": ["Catalog header", "Catalog filters", "Live catalog grid", "Pagination"],
        "default_sections_fa": ["سربرگ کاتالوگ", "فیلترهای کاتالوگ", "شبکه زنده محصولات", "صفحه‌بندی"],
        "optional_sections_en": ["Category quick links", "Promotional strip"],
        "optional_sections_fa": ["لینک سریع دسته‌ها", "نوار تخفیف"],
        "native_elements": ["heading", "catalog_filters", "catalog_grid", "catalog_pagination"],
        "data_sources": ["repeating resource: catalog_grid (auto|newest|bestsellers|discounted)"],
        "data_bindings": ["rastisi.data.product.card", "rastisi.data.product.price", "rastisi.data.product.media", "rastisi.data.cart"],
    },
    "/product-detail": {
        "page_id": "product_detail",
        "role": "product_detail",
        "filename": "product-detail.html",
        "name_en": "Product Detail (PDP)",
        "name_fa": "جزئیات محصول",
        "purpose_en": "Single product detail view with gallery, pricing, stock, variants, quantity, add-to-cart, attributes, and related products.",
        "purpose_fa": "صفحه جزئیات محصول شامل مسیر راهنما، گالری، قیمت، موجودی، انتخاب تنوع، تعداد، افزودن به سبد، توضیحات، ویژگی‌ها و محصولات مرتبط.",
        "default_sections_en": ["Breadcrumbs", "Product gallery", "Product title, price, old price, discount & stock", "Variant selector, quantity, add-to-cart & wishlist", "Description & attributes", "Related products"],
        "default_sections_fa": ["مسیر راهنما (Breadcrumb)", "گالری تصاویر محصول", "عنوان، قیمت، قیمت قبلی، تخفیف و موجودی", "انتخاب تنوع، تعداد، افزودن به سبد و علاقه‌مندی", "توضیحات و ویژگی‌های فنی", "محصولات مرتبط"],
        "optional_sections_en": ["Trust / shipping badges"],
        "optional_sections_fa": ["نشان‌های ارسال و ضمانت"],
        "native_elements": ["product_breadcrumbs", "product_gallery", "product_title", "product_price", "product_old_price", "product_discount", "product_stock", "product_variants", "product_quantity", "add_to_cart", "wishlist", "product_description", "product_attributes", "related_products"],
        "data_sources": ["runtime route context: active product"],
        "data_bindings": ["rastisi.data.product.card", "rastisi.data.product.media", "rastisi.data.product.price", "rastisi.data.product.old-price", "rastisi.data.product.discount", "rastisi.data.product.stock", "rastisi.data.product.variants", "rastisi.data.cart", "rastisi.data.wishlist"],
    },
    "/collections": {
        "page_id": "collections",
        "role": "category",
        "filename": "categories.html",
        "name_en": "Categories & Collections",
        "name_fa": "دسته‌بندی‌ها",
        "purpose_en": "Store categories and curated collections directory linking into filtered catalog views.",
        "purpose_fa": "صفحه نمایش دسته‌بندی‌ها و کالکشن‌های فروشگاه با لینک به محصولات هر دسته.",
        "default_sections_en": ["Categories header", "Category cards grid", "Featured collection products"],
        "default_sections_fa": ["سربرگ دسته‌بندی‌ها", "شبکه کارت‌های دسته‌بندی", "محصولات منتخب کالکشن"],
        "optional_sections_en": ["Category promo banner"],
        "optional_sections_fa": ["بنر تبلیغاتی دسته‌ها"],
        "native_elements": ["heading", "text", "image", "link", "catalog_grid"],
        "data_sources": ["runtime route context: categories", "catalog_grid (category|collection)"],
        "data_bindings": ["rastisi.data.product.card"],
    },
    "/brands": {
        "page_id": "brands",
        "role": "brand",
        "filename": "brands.html",
        "name_en": "Brands",
        "name_fa": "برندها",
        "purpose_en": "Authorized store brands showcase without fabricated brand claims.",
        "purpose_fa": "معرفی برندهای مجاز فروشگاه بدون جعل سابقه یا نمایندگی ساختگی.",
        "default_sections_en": ["Brands header", "Brands showcase grid", "Brand products showcase"],
        "default_sections_fa": ["سربرگ برندها", "شبکه معرفی برندها", "محصولات منتخب برند"],
        "optional_sections_en": ["Brand authenticity note"],
        "optional_sections_fa": ["توضیح اصالت کالا"],
        "native_elements": ["heading", "text", "image", "link", "catalog_grid"],
        "data_sources": ["runtime route context: brands", "catalog_grid (brand)"],
        "data_bindings": ["rastisi.data.product.card"],
    },
    "/search": {
        "page_id": "search",
        "role": "search",
        "filename": "search.html",
        "name_en": "Search Results",
        "name_fa": "جستجو",
        "purpose_en": "Storefront catalog search box, filters, and results grid.",
        "purpose_fa": "جستجوی محصولات فروشگاه همراه با فیلتر و نمایش نتایج.",
        "default_sections_en": ["Search input header", "Catalog filters", "Search results grid", "Pagination"],
        "default_sections_fa": ["کادر جستجو", "فیلتر نتایج", "شبکه نتایج جستجو", "صفحه‌بندی"],
        "optional_sections_en": ["Popular categories"],
        "optional_sections_fa": ["دسته‌های پرطرفدار"],
        "native_elements": ["search", "catalog_filters", "catalog_grid", "catalog_pagination"],
        "data_sources": ["runtime route context: search query"],
        "data_bindings": ["rastisi.data.catalog.search", "rastisi.data.product.card"],
    },
    "/journal": {
        "page_id": "journal",
        "role": "blog_listing",
        "filename": "blog.html",
        "name_en": "Journal / Blog",
        "name_fa": "مجله / مقالات",
        "purpose_en": "Editorial articles listing powered by native blog_posts component.",
        "purpose_fa": "فهرست مقالات و مطالب آموزشی فروشگاه متصل به کامپوننت بومی blog_posts.",
        "default_sections_en": ["Journal header", "Articles list (blog_posts)"],
        "default_sections_fa": ["سربرگ مجله", "فهرست مقالات (blog_posts)"],
        "optional_sections_en": ["Editorial highlights"],
        "optional_sections_fa": ["مطالب برگزیده"],
        "native_elements": ["heading", "text", "blog_posts"],
        "data_sources": ["repeating resource: blog_posts"],
        "data_bindings": [],
    },
    "/journal-article": {
        "page_id": "journal_article",
        "role": "blog_article",
        "filename": "article.html",
        "name_en": "Journal Article",
        "name_fa": "جزئیات مقاله",
        "purpose_en": "Single editorial article view powered by native blog_article_body.",
        "purpose_fa": "صفحه نمایش متن کامل مقاله با کامپوننت بومی blog_article_body.",
        "default_sections_en": ["Article header", "Article body (blog_article_body)", "Related products or articles"],
        "default_sections_fa": ["سربرگ مقاله", "متن کامل مقاله (blog_article_body)", "محصولات یا مطالب مرتبط"],
        "optional_sections_en": ["Author/date metadata"],
        "optional_sections_fa": ["اطلاعات انتشار"],
        "native_elements": ["heading", "blog_article_body", "related_products"],
        "data_sources": ["runtime route context: blog article"],
        "data_bindings": [],
    },
    "/landing": {
        "page_id": "landing",
        "role": "content_page",
        "filename": "landing.html",
        "name_en": "Campaign Landing Page",
        "name_fa": "صفحه فرود تبلیغاتی",
        "purpose_en": "Dedicated campaign or promotional landing page editable in Customer Studio.",
        "purpose_fa": "صفحه فرود اختصاصی کمپین و پیشنهاد ویژه با قابلیت ویرایش کامل در Customer Studio.",
        "default_sections_en": ["Campaign hero", "Key benefits", "Featured campaign products", "Call-to-action banner"],
        "default_sections_fa": ["بنر قهرمان کمپین", "مزیت‌های کلیدی", "محصولات منتخب کمپین", "فراخوان اقدام (CTA)"],
        "optional_sections_en": ["FAQ / highlights"],
        "optional_sections_fa": ["سوالات متداول"],
        "native_elements": ["section", "heading", "text", "image", "button", "catalog_grid"],
        "data_sources": ["static decorative", "catalog_grid (discounted|collection)"],
        "data_bindings": ["rastisi.data.product.card"],
    },
    "/about": {
        "page_id": "about",
        "role": "about",
        "filename": "about.html",
        "name_en": "About Us",
        "name_fa": "درباره ما",
        "purpose_en": "Brand story and verified business advantages without fabricated claims.",
        "purpose_fa": "معرفی فروشگاه و مزیت‌های واقعی کسب‌وکار بدون ادعا یا مجوز ساختگی.",
        "default_sections_en": ["About hero", "Brand story", "Core advantages", "Store CTA"],
        "default_sections_fa": ["سربرگ درباره ما", "داستان برند", "مزیت‌های اصلی", "فراخوان مشاهده محصولات"],
        "optional_sections_en": ["Visual showcase"],
        "optional_sections_fa": ["گالری معرفی"],
        "native_elements": ["section", "heading", "text", "image", "button"],
        "data_sources": ["static decorative", "store.identity"],
        "data_bindings": ["rastisi.data.store.identity"],
    },
    "/contact": {
        "page_id": "contact",
        "role": "contact",
        "filename": "contact.html",
        "name_en": "Contact Us",
        "name_fa": "تماس با ما",
        "purpose_en": "Store contact details using native contact_info and clear placeholders if data is omitted (no fake JS form backend).",
        "purpose_fa": "اطلاعات تماس فروشگاه با عنصر بومی contact_info و Placeholder شفاف در نبود داده واقعی (بدون فرم جاوااسکریپتی جعلی).",
        "default_sections_en": ["Contact header", "Native contact info block (contact_info)", "Support hours & store guidance"],
        "default_sections_fa": ["سربرگ تماس با ما", "بخش بومی اطلاعات تماس (contact_info)", "ساعات پاسخ‌گویی و راهنمای مشتریان"],
        "optional_sections_en": ["Store location note"],
        "optional_sections_fa": ["توضیح نشانی و دسترسی"],
        "native_elements": ["section", "heading", "text", "contact_info", "link"],
        "data_sources": ["store.identity", "contact_info"],
        "data_bindings": ["rastisi.data.store.identity"],
    },
}

_PLATFORM_OPERATIONAL_ROUTE_SET = frozenset({
    "/cart", "/checkout", "/payment", "/account", "/account/login", "/account/wishlist", "/404",
})

# Value-level CSS capability grammar anchored directly to html_template_import.py and composition_style.py
_CSS_VALUE_GRAMMAR: dict[str, dict[str, Any]] = {
    "color": {
        "status": "supported",
        "value_types": ["hex_color", "css_var"],
        "allowed_units": [],
        "valid_keywords": [],
        "numeric_range": None,
        "unsupported_values": ["hsl()", "oklch()", "named colors not resolving to hex"],
        "alternative": "Use #RRGGBB hex or var(--primary|--text|--muted) defined in :root.",
    },
    "background-color": {
        "status": "supported",
        "value_types": ["hex_color", "css_var"],
        "allowed_units": [],
        "valid_keywords": ["transparent"],
        "numeric_range": None,
        "unsupported_values": ["hsl()", "linear-gradient() on background-color"],
        "alternative": "Use #RRGGBB hex or var(--background|--surface|--primary) defined in :root.",
    },
    "border-color": {
        "status": "supported",
        "value_types": ["hex_color", "css_var"],
        "allowed_units": [],
        "valid_keywords": [],
        "numeric_range": None,
        "unsupported_values": ["border-top-color", "border-left-color", "border-right-color"],
        "alternative": "Use border-color (all 4 sides) or border-bottom-color only.",
    },
    "border-bottom-color": {
        "status": "supported",
        "value_types": ["hex_color", "css_var"],
        "allowed_units": [],
        "valid_keywords": [],
        "numeric_range": None,
        "unsupported_values": ["border-top-color", "border-left-color", "border-right-color"],
        "alternative": "Use border-bottom-color or full border-color.",
    },
    "font-size": {
        "status": "supported",
        "value_types": ["length"],
        "allowed_units": ["px", "rem"],
        "valid_keywords": [],
        "numeric_range": "10px..72px (rem converted at 16px base)",
        "unsupported_values": ["clamp()", "vw", "em", "calc()"],
        "alternative": "Use explicit px or rem values within 10px..72px.",
    },
    "font-weight": {
        "status": "supported",
        "value_types": ["integer", "keyword"],
        "allowed_units": [],
        "valid_keywords": ["normal", "bold", "bolder", "lighter"],
        "numeric_range": "100..900",
        "unsupported_values": ["variable axis strings"],
        "alternative": "Use 400, 500, 600, 700, 800 or normal/bold.",
    },
    "font-family": {
        "status": "normalized",
        "value_types": ["font_stack"],
        "allowed_units": [],
        "valid_keywords": sorted(composition_design.FONT_STACKS.keys()),
        "numeric_range": None,
        "unsupported_values": ["Remote @font-face / @import Google Fonts URLs"],
        "alternative": "Map to approved FONT_STACKS keys (e.g., 'Vazirmatn', sans-serif).",
    },
    "display": {
        "status": "normalized",
        "value_types": ["keyword"],
        "allowed_units": [],
        "valid_keywords": ["flex", "grid", "block", "none"],
        "numeric_range": None,
        "unsupported_values": ["contents", "subgrid", "table-cell"],
        "alternative": "Use display: flex (with flex-direction row/column) or display: grid (1..12 tracks).",
    },
    "grid-template-columns": {
        "status": "normalized",
        "value_types": ["track_list"],
        "allowed_units": ["fr", "px", "%"],
        "valid_keywords": ["auto", "repeat(N, 1fr)"],
        "numeric_range": "1..12 tracks",
        "unsupported_values": ["minmax()", "auto-fit", "auto-fill", "subgrid", "grid-template-areas"],
        "alternative": "Use explicit tracks like '1fr 1fr', 'repeat(3, 1fr)', or '280px 1fr' and change track count inside @media (max-width: 1024px) and @media (max-width: 640px).",
    },
    "gap": {
        "status": "supported",
        "value_types": ["length"],
        "allowed_units": ["px", "rem"],
        "valid_keywords": [],
        "numeric_range": "0px..64px",
        "unsupported_values": ["%", "calc()", "two-value gap shorthand on non-containers"],
        "alternative": "Use single numeric px/rem gap on flex/grid containers (0..64px); avoid gap on leaf text/button elements.",
    },
    "row-gap": {
        "status": "normalized",
        "value_types": ["length"],
        "allowed_units": ["px", "rem"],
        "valid_keywords": [],
        "numeric_range": "0px..64px",
        "unsupported_values": ["%", "calc()"],
        "alternative": "Normalized to unified gap_px (0..64px).",
    },
    "column-gap": {
        "status": "normalized",
        "value_types": ["length"],
        "allowed_units": ["px", "rem"],
        "valid_keywords": [],
        "numeric_range": "0px..64px",
        "unsupported_values": ["%", "calc()"],
        "alternative": "Normalized to unified gap_px (0..64px).",
    },
    "align-items": {
        "status": "supported",
        "value_types": ["keyword"],
        "allowed_units": [],
        "valid_keywords": ["stretch", "center", "start", "end", "flex-start", "flex-end", "baseline", "normal"],
        "numeric_range": None,
        "unsupported_values": ["safe center", "applied on leaf button/text nodes (stripped)"],
        "alternative": "Apply align-items only on flex/grid containers, not on leaf text/button elements.",
    },
    "justify-content": {
        "status": "supported",
        "value_types": ["keyword"],
        "allowed_units": [],
        "valid_keywords": ["stretch", "center", "start", "end", "flex-start", "flex-end", "space-between", "space-around", "space-evenly", "normal"],
        "numeric_range": None,
        "unsupported_values": ["applied on leaf button/text nodes (stripped)"],
        "alternative": "Apply justify-content only on flex/grid containers, not on leaf text/button elements.",
    },
    "margin": {
        "status": "supported",
        "value_types": ["length"],
        "allowed_units": ["px", "rem"],
        "valid_keywords": [],
        "numeric_range": "-256px..256px per edge",
        "unsupported_values": ["auto (e.g. margin: 0 auto)", "calc()", "%"],
        "alternative": "Use numeric px/rem edges only; center blocks using parent display: flex; justify-content: center or align-items: center.",
    },
    "margin-left": {
        "status": "supported",
        "value_types": ["length"],
        "allowed_units": ["px", "rem"],
        "valid_keywords": [],
        "numeric_range": "-256px..256px",
        "unsupported_values": ["auto (margin-left: auto is UNSUPPORTED and emits unsupported_css_length)"],
        "alternative": "Use numeric px/rem only; for horizontal centering use parent flex alignment instead of margin-left: auto.",
    },
    "margin-right": {
        "status": "supported",
        "value_types": ["length"],
        "allowed_units": ["px", "rem"],
        "valid_keywords": [],
        "numeric_range": "-256px..256px",
        "unsupported_values": ["auto (margin-right: auto is UNSUPPORTED and emits unsupported_css_length)"],
        "alternative": "Use numeric px/rem only; for horizontal centering use parent flex alignment instead of margin-right: auto.",
    },
    "margin-top": {
        "status": "supported",
        "value_types": ["length"],
        "allowed_units": ["px", "rem"],
        "valid_keywords": [],
        "numeric_range": "-256px..256px",
        "unsupported_values": ["auto", "calc()", "%"],
        "alternative": "Use numeric px/rem within -256px..256px.",
    },
    "margin-bottom": {
        "status": "supported",
        "value_types": ["length"],
        "allowed_units": ["px", "rem"],
        "valid_keywords": [],
        "numeric_range": "-256px..256px",
        "unsupported_values": ["auto", "calc()", "%"],
        "alternative": "Use numeric px/rem within -256px..256px.",
    },
    "padding": {
        "status": "supported",
        "value_types": ["length"],
        "allowed_units": ["px", "rem"],
        "valid_keywords": [],
        "numeric_range": "0px..256px per edge",
        "unsupported_values": ["negative values", "calc()", "%"],
        "alternative": "Use 1 to 4 non-negative px/rem values (0..256px).",
    },
    "box-shadow": {
        "status": "supported",
        "value_types": ["shadow", "keyword"],
        "allowed_units": ["px"],
        "valid_keywords": ["none"],
        "numeric_range": "offset-x offset-y blur [spread] color (#hex or rgb/rgba)",
        "unsupported_values": ["inset", "multiple comma-separated shadows", "CSS var() inside box-shadow"],
        "alternative": "Use a single outer shadow such as '0 4px 20px rgba(28, 25, 23, 0.05)' or 'none'.",
    },
    "position": {
        "status": "partially_supported",
        "value_types": ["keyword"],
        "allowed_units": [],
        "valid_keywords": ["static", "relative", "absolute"],
        "numeric_range": None,
        "unsupported_values": ["fixed", "sticky"],
        "alternative": "Use static, relative, or absolute only (never fixed or sticky).",
    },
    "width": {
        "status": "normalized",
        "value_types": ["length", "percent", "keyword"],
        "allowed_units": ["px", "%"],
        "valid_keywords": ["auto", "100%"],
        "numeric_range": "0px..4096px (100% -> fill, auto -> hug)",
        "unsupported_values": ["vw", "calc()", "fit-content", "min-content"],
        "alternative": "Use fixed px, 100% (fill), or auto (hug).",
    },
    "height": {
        "status": "normalized",
        "value_types": ["length", "percent", "keyword"],
        "allowed_units": ["px", "%"],
        "valid_keywords": ["auto", "100%"],
        "numeric_range": "0px..4096px (100% -> fill, auto -> hug)",
        "unsupported_values": ["vh", "dvh", "calc()"],
        "alternative": "Use fixed px, 100% (fill), or auto (hug).",
    },
    "object-fit": {
        "status": "supported",
        "value_types": ["keyword"],
        "allowed_units": [],
        "valid_keywords": ["cover", "contain", "fill", "none", "scale-down"],
        "numeric_range": None,
        "unsupported_values": [],
        "alternative": "Use cover or contain on img elements.",
    },
    "aspect-ratio": {
        "status": "supported",
        "value_types": ["ratio"],
        "allowed_units": [],
        "valid_keywords": ["auto"],
        "numeric_range": "W / H positive ratio (e.g. 16 / 9, 4 / 3, 1 / 1)",
        "unsupported_values": [],
        "alternative": "Use explicit ratio like 1 / 1 or 4 / 3.",
    },
    "background-image": {
        "status": "partially_supported",
        "value_types": ["local_url"],
        "allowed_units": [],
        "valid_keywords": ["none"],
        "numeric_range": None,
        "unsupported_values": ["remote http/https URLs", "data:image/svg+xml"],
        "alternative": "Use local relative raster asset url('assets/...') included inside the ZIP.",
    },
}

_UNSUPPORTED_CSS_PATTERNS: list[tuple[str, str, str, str]] = [
    ("margin-left:auto", r"margin-(?:left|right)\s*:\s*auto", "margin-left/right: auto is unsupported by R4 length parser.", "Use parent display: flex; justify-content: center; instead of auto horizontal margins."),
    ("margin_auto_shorthand", r"margin\s*:\s*[^;]*\bauto\b", "margin shorthand with 'auto' is unsupported by R4 length parser.", "Use numeric px/rem margins and parent flex centering."),
    ("position_fixed_sticky", r"position\s*:\s*(?:fixed|sticky)", "position: fixed and position: sticky are unsupported in R4.", "Use static, relative, or absolute positioning only."),
    ("css_math_functions", r"\b(?:calc|clamp|min|max)\s*\(", "CSS calc(), clamp(), min(), and max() are unsupported.", "Use explicit px, rem, %, or fr track values."),
    ("pseudo_elements", r"::(?:before|after)", "Pseudo-elements (::before, ::after) are not preserved in native R4.", "Use real semantic HTML elements for icons, badges, or dividers."),
    ("keyframes_animation", r"@keyframes\b|\banimation\s*:", "CSS @keyframes and animations are unsupported in R4.", "Design clear static states without CSS keyframe animations."),
    ("remote_import", r"@import\s+url\(|@font-face\b", "External @import and remote @font-face are unsupported.", "Use approved built-in FONT_STACKS keys (e.g. Vazirmatn)."),
    ("single_side_border_unsupported", r"border-(?:top|left|right)-(?:width|style|color)\s*:", "border-top-*, border-left-*, and border-right-* are unsupported.", "Use all-sides border-* or border-bottom-* only."),
    ("universal_selector_reset", r"(?:^|\n)\s*\*\s*\{", "Universal selector '*' with margin/padding/color declarations triggers unsupported_css_selector (only box-sizing is ignored).", "Apply resets to body or explicit class selectors instead of '*'."),
]

_SECRET_PATTERNS: list[tuple[str, str]] = [
    ("api_key_or_token", r"\b(?:sk-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z\-_]{20,}|AKIA[0-9A-Z]{16}|Bearer\s+[A-Za-z0-9\-_.]{20,})\b"),
    ("password_literal", r"(?:password|secret_key|api_secret|private_key)\s*[:=]\s*['\"]?[^\s'\"]{6,}"),
]

_EXECUTABLE_OR_TEMPLATE_PATTERNS: list[tuple[str, str]] = [
    ("executable_javascript", r"<script\b|javascript:|vbscript:|\bon(?:click|load|error|submit|mouseover)\s*="),
    ("django_template_syntax", r"\{\{|\}\}|\{%|%\}|\{#|#\}"),
    ("embedded_frame_or_plugin", r"<(?:iframe|frame|object|embed)\b"),
]

_PRIVATE_TENANT_REF_PATTERN = re.compile(
    r"\b(?:store_id|tenant_id|shop_id|media_asset_id|product_id)\s*[:=]\s*['\"]?\d+",
    re.I,
)

_CACHED_GIT_COMMIT: str | None = None


def _resolve_source_commit() -> str:
    global _CACHED_GIT_COMMIT
    if _CACHED_GIT_COMMIT is not None:
        return _CACHED_GIT_COMMIT
    try:
        repo_root = Path(__file__).resolve().parents[3]
        out = subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=str(repo_root),
            stderr=subprocess.DEVNULL,
            timeout=2,
        )
        _CACHED_GIT_COMMIT = out.decode("utf-8", errors="ignore").strip() or "unknown"
    except Exception:
        _CACHED_GIT_COMMIT = "unknown"
    return _CACHED_GIT_COMMIT


def _filename_for_route(canonical_route: str) -> str:
    if canonical_route in _CANONICAL_PAGE_CATALOG:
        return _CANONICAL_PAGE_CATALOG[canonical_route]["filename"]
    return f'{canonical_route.lstrip("/")}.html'


def _build_requirement_registry(authoring_data: dict) -> list[dict[str, Any]]:
    """Build the canonical requirement-level specification registry with stable IDs."""
    lim = authoring_data["package_structure"]["limits"]
    return [
        {
            "id": "CORE-001",
            "rfc_level": "MUST",
            "mandatory": True,
            "scope": "universal",
            "capability_status": "fully_supported",
            "source_of_truth": "apps/storefront_builder/composition_schema.py",
            "normative_statement_en": "Output MUST be semantic HTML/CSS and local assets that compile into editable Native R4 Composition nodes; iframe wrappers, screenshot substitutes, or parallel rendering engines MUST NOT be used.",
            "normative_statement_fa": "خروجی باید HTML/CSS معنایی و فایل‌های محلی باشد که به گره‌های بومی و قابل ویرایش R4 کامپایل شود؛ استفاده از iframe، اسکرین‌شات جایگزین یا موتور رندر موازی اکیداً ممنوع است.",
            "constraints": ["Native R4 Composition v1 only", "All UI text, prices, and buttons must remain editable nodes"],
            "validation_method": "html_template_import.analyze_html_package + convert_v4_template + validate_composition",
            "acceptance_condition": "Zero blocking errors and valid Native R4 document tree.",
            "failure_condition": "Iframe/flattened-image UI substitute or compilation failure.",
            "corrective_action": "Replace non-native wrappers with semantic HTML containers, text, headings, images, and R4 markers.",
            "relevant_tests": ["test_html_template_import", "test_authoring_contract_sync"],
        },
        {
            "id": "SCOPE-001",
            "rfc_level": "MUST",
            "mandatory": True,
            "scope": "environment",
            "capability_status": "fully_supported",
            "source_of_truth": "apps/storefront_builder/master_factory.py",
            "normative_statement_en": "Master Studio templates MUST remain 100% portable with zero private store_id/tenant_id/product_id references; Customer Studio templates MUST remain strictly isolated to the authorized store and MUST NOT emit Gallery records.",
            "normative_statement_fa": "قالب‌های Master Studio باید ۱۰۰٪ قابل حمل و بدون هرگونه شناسه خصوصی فروشگاه/مستأجر/محصول باشند؛ قالب‌های Customer Studio باید صرفاً در محدوده فروشگاه مجاز باقی بمانند.",
            "constraints": ["Server-determined scope only", "No template-type selector", "No cross-tenant IDs"],
            "validation_method": "Pre-export validator security check + master_factory scope enforcement",
            "acceptance_condition": "Zero private tenant/store references in Master scope; strict store scoping in Customer scope.",
            "failure_condition": "Hardcoded store_id/tenant_id/product_id or scope override attempt.",
            "corrective_action": "Remove hardcoded IDs and use portable data-product-slot indices.",
            "relevant_tests": ["test_instruction_compiler_contract", "test_html_master_e2e"],
        },
        {
            "id": "PAGE-001",
            "rfc_level": "MUST",
            "mandatory": True,
            "scope": "store_brief",
            "capability_status": "fully_supported",
            "source_of_truth": "apps/storefront_builder/services/instruction_compiler.py",
            "normative_statement_en": "The package MUST include every required page in the store-specific page inventory (always including homepage '/' at index.html) and MUST NOT invent unrequested pages or omit mandatory pages.",
            "normative_statement_fa": "بسته باید دقیقاً شامل تمام صفحات الزامی فهرست صفحات فروشگاه (از جمله صفحه اصلی `/` در `index.html`) باشد و نباید صفحه الزامی را حذف یا صفحه ناخواسته اختراع کند.",
            "constraints": ["Homepage '/' at root index.html is mandatory", "Exact 1-to-1 match with store page inventory"],
            "validation_method": "ZIP page inventory diff against canonical Layer 2 page_inventory",
            "acceptance_condition": "Exact match between ZIP HTML files and declared canonical filenames.",
            "failure_condition": "Missing required page or invented extra HTML page.",
            "corrective_action": "Add missing required HTML files and remove unrequested pages.",
            "relevant_tests": ["test_instruction_compiler_contract"],
        },
        {
            "id": "PAGE-002",
            "rfc_level": "MUST NOT",
            "mandatory": True,
            "scope": "universal",
            "capability_status": "fully_supported",
            "source_of_truth": "apps/storefront_builder/services/html_template_import.py",
            "normative_statement_en": "Each canonical route MUST map to exactly one HTML file; duplicate route variants such as both about.html and about/index.html MUST NOT exist in the archive.",
            "normative_statement_fa": "هر مسیر کانونیکال باید دقیقاً یک فایل HTML داشته باشد؛ وجود نسخه‌های تکراری هم‌مسیر مانند `about.html` و `about/index.html` در آرشیو اکیداً ممنوع است.",
            "constraints": ["One canonical HTML file per route", "No */index.html duplicates alongside <slug>.html"],
            "validation_method": "analyze_html_package duplicate_canonical_route check + pre-export route consistency check",
            "acceptance_condition": "Zero duplicate_canonical_route diagnostics.",
            "failure_condition": "Two or more HTML files resolving to the same canonical route.",
            "corrective_action": "Remove duplicate */index.html files and keep only the canonical root HTML filename.",
            "relevant_tests": ["test_instruction_compiler_contract"],
        },
        {
            "id": "PAGE-003",
            "rfc_level": "MUST NOT",
            "mandatory": True,
            "scope": "universal",
            "capability_status": "fully_supported",
            "source_of_truth": "apps/storefront_builder/composition_schema.py",
            "normative_statement_en": "Platform-operated operational pages (/cart/, /checkout/, /account/login/, /account/, /account/wishlist/, /pages/<slug>/, /404/) MUST NOT be replaced with custom JavaScript backends, fake carts, or external payment forms.",
            "normative_statement_fa": "صفحات عملیاتی پلتفرم (`/cart/`، `/checkout/`، `/account/login/`، `/account/`، `/account/wishlist/`، `/pages/<slug>/`، `/404/`) نباید با بک‌اند جاوااسکریپتی، سبد خرید جعلی یا فرم پرداخت مستقل جایگزین شوند.",
            "constraints": ["Platform owns cart, checkout, payment gateway, auth, orders, and legal text"],
            "validation_method": "Security scan + route registry check + mandatory checkout component validation",
            "acceptance_condition": "Operational links target canonical platform routes; zero custom checkout/payment JS.",
            "failure_condition": "Custom JS cart/checkout backend or overridden payment form action.",
            "corrective_action": "Link directly to canonical platform routes and inherit Global Design System tokens.",
            "relevant_tests": ["test_authoring_contract_sync", "test_universal_template_factory_e2e"],
        },
        {
            "id": "HEADER-001",
            "rfc_level": "MUST",
            "mandatory": True,
            "scope": "universal",
            "capability_status": "fully_supported",
            "source_of_truth": "apps/storefront_builder/services/html_template_import.py",
            "normative_statement_en": "Shared site header MUST be wrapped in a single semantic <header> element (mapped to shared_header) and remain structurally consistent across principal pages.",
            "normative_statement_fa": "سربرگ مشترک فروشگاه باید درون یک تگ معنایی `<header>` (نگاشت به `shared_header`) قرار گیرد و در صفحات اصلی یکسان و هماهنگ باشد.",
            "constraints": ["Single <header> per page", "Consistent logo, navigation, search, account, and cart markers"],
            "validation_method": "html_template_import shared_header extraction",
            "acceptance_condition": "Header compiles cleanly into shared_header region without duplicate conflicting headers.",
            "failure_condition": "Missing <header> or contradictory headers across pages.",
            "corrective_action": "Use one identical <header> markup across all pages sharing the standard header mode.",
            "relevant_tests": ["test_html_template_import"],
        },
        {
            "id": "FOOTER-001",
            "rfc_level": "MUST",
            "mandatory": True,
            "scope": "universal",
            "capability_status": "fully_supported",
            "source_of_truth": "apps/storefront_builder/services/html_template_import.py",
            "normative_statement_en": "Shared site footer MUST be wrapped in a single semantic <footer> element (mapped to shared_footer) and MUST NOT fabricate real-looking phone numbers, addresses, licenses, or social accounts not provided by the store.",
            "normative_statement_fa": "پاورقی مشترک باید درون یک تگ معنایی `<footer>` (نگاشت به `shared_footer`) قرار گیرد و نباید شماره تماس، نشانی، مجوز یا شبکه اجتماعی ساختگی تولید کند.",
            "constraints": ["Single <footer> per page", "Explicit placeholders when real contact info is omitted"],
            "validation_method": "html_template_import shared_footer extraction + review checklist",
            "acceptance_condition": "Footer compiles into shared_footer with truthful store data or explicit placeholders.",
            "failure_condition": "Missing <footer>, conflicting footers, or fabricated business credentials.",
            "corrective_action": "Standardize <footer> across pages and mark omitted contact fields as explicit placeholders.",
            "relevant_tests": ["test_html_template_import"],
        },
        {
            "id": "NAV-001",
            "rfc_level": "MUST",
            "mandatory": True,
            "scope": "store_brief",
            "capability_status": "fully_supported",
            "source_of_truth": "apps/storefront_builder/services/html_template_import.py",
            "normative_statement_en": "All navigation <nav> links MUST point exclusively to included HTML pages in the package or canonical platform routes; dead links and nonexistent local targets MUST NOT appear.",
            "normative_statement_fa": "تمام لینک‌های ناوبری در `<nav>` باید صرفاً به صفحات موجود در بسته یا مسیرهای کانونیکال پلتفرم اشاره کنند؛ لینک مرده یا مسیر محلی ناموجود ممنوع است.",
            "constraints": ["Valid local .html href or canonical platform route", "No javascript: or unsafe URLs"],
            "validation_method": "HTML link target check against ZIP page inventory and platform route registry",
            "acceptance_condition": "100% of navigation links resolve to included pages or canonical platform routes.",
            "failure_condition": "Broken link, nonexistent file reference, or unsafe URL scheme.",
            "corrective_action": "Update href targets to exact included filenames or canonical platform routes.",
            "relevant_tests": ["test_instruction_compiler_contract"],
        },
        {
            "id": "ELEM-001",
            "rfc_level": "MUST",
            "mandatory": True,
            "scope": "universal",
            "capability_status": "fully_supported",
            "source_of_truth": "apps/storefront_builder/services/html_template_import.py",
            "normative_statement_en": "Every data-r4-element attribute MUST use an exact registered identifier from the live R4 element marker list; invented element names MUST NOT be used. Icons MUST use data-r4-icon (or data-icon/data-lucide) with verified Premium V3 icon keys rather than raw inline SVG UI.",
            "normative_statement_fa": "هر ویژگی `data-r4-element` باید دقیقاً یکی از شناسه‌های ثبت‌شده در رجیستری زنده R4 باشد؛ اختراع نام عنصر ممنوع است. آیکون‌ها باید با `data-r4-icon` (یا `data-icon`/`data-lucide`) و کلید معتبر آیکون V3 نوشته شوند، نه SVG خام.",
            "constraints": [f"{len(ELEMENT_TYPES)} native element types", f"{len(COMMERCIAL_COMPONENTS)} commercial components", "335 Premium V3 icons"],
            "validation_method": "html_template_import _explicit_element_kind + pre-export element registry validation",
            "acceptance_condition": "Zero unknown_element_marker or unsupported_icon_key diagnostics.",
            "failure_condition": "Unregistered data-r4-element value or raw inline SVG UI substitute.",
            "corrective_action": "Replace unknown markers with exact registered identifiers from Layer 1.",
            "relevant_tests": ["test_authoring_contract_sync", "test_instruction_compiler_contract"],
        },
        {
            "id": "BIND-001",
            "rfc_level": "MUST",
            "mandatory": True,
            "scope": "universal",
            "capability_status": "supported_with_restrictions",
            "source_of_truth": "apps/storefront_builder/services/ai_manifest_import.py",
            "normative_statement_en": "Data bindings MUST ONLY use verified binding IDs from STABLE_DATA_BINDINGS_V02 on their allowed Composition node types; the 9 registry bindings without direct Composition node mapping MUST NOT be fabricated as node bindings, and partial bindings (cart, wishlist) MUST NOT be claimed as complete custom backends.",
            "normative_statement_fa": "اتصال داده باید صرفاً از شناسه‌های معتبر `STABLE_DATA_BINDINGS_V02` روی نوع گره مجاز استفاده کند؛ برای ۹ شناسه فاقد نگاشت مستقیم به Composition Node نباید اتصال جعلی ساخت و Bindingهای `partial` (`cart`، `wishlist`) نباید کامل معرفی شوند.",
            "constraints": [
                f"{len(ai_manifest_import.STABLE_DATA_BINDINGS_V02)} total registered bindings",
                f"{len(ai_manifest_import.COMPOSITION_BINDING_NODE_REQUIREMENTS)} direct Composition-node bindings",
                "Design-time sample text is preview-only, never real store data",
            ],
            "validation_method": "ai_manifest_import COMPOSITION_BINDING_NODE_REQUIREMENTS check + pre-export validator",
            "acceptance_condition": "Every binding is registered, valid for its node type, and honestly categorized by readiness.",
            "failure_condition": "Unknown binding ID, node-type mismatch, or claiming partial/registry-only binding as full node binding.",
            "corrective_action": "Use only the 12 direct node bindings on their allowed node types, or native repeating components (catalog_grid, blog_posts).",
            "relevant_tests": ["test_instruction_compiler_contract", "test_authoring_contract_sync"],
        },
        {
            "id": "SLOT-001",
            "rfc_level": "MUST",
            "mandatory": True,
            "scope": "universal",
            "capability_status": "fully_supported",
            "source_of_truth": "apps/storefront_builder/services/html_template_import.py",
            "normative_statement_en": "Portable product cards MUST use unique sequential data-product-slot=\"0..N\" indices across the package, and every slot-requiring product element MUST reside inside a valid Product Slot container.",
            "normative_statement_fa": "کارت‌های محصول قابل حمل باید دارای `data-product-slot=\"0..N\"` یکتا و متوالی در کل بسته باشند و تمام عناصر محصول نیازمند جایگاه باید درون یک کانتینر Product Slot معتبر قرار گیرند.",
            "constraints": ["Zero-based unique integers", "Portable across stores in Master Studio"],
            "validation_method": "html_template_import slot_tracker + ai_manifest_import slot enforcement",
            "acceptance_condition": "All product slots are unique non-negative integers and properly wrap bound product elements.",
            "failure_condition": "Duplicate slot index, negative slot, or orphaned slot-requiring binding.",
            "corrective_action": "Assign unique 0..N data-product-slot indices on each product card container.",
            "relevant_tests": ["test_authoring_contract_sync", "test_instruction_compiler_contract"],
        },
        {
            "id": "LAYOUT-001",
            "rfc_level": "MUST",
            "mandatory": True,
            "scope": "universal",
            "capability_status": "fully_supported",
            "source_of_truth": "apps/storefront_builder/composition_style.py",
            "normative_statement_en": "Layouts MUST use R4-supported flows (flex row/column, grid 1..12 tracks, or free positioning) and responsive breakpoints @media (max-width: 1024px) for tablet and @media (max-width: 640px) for mobile, with zero horizontal overflow across 1440, 1200, 1024, 768, 390, and 360px.",
            "normative_statement_fa": "چیدمان‌ها باید از جریان‌های مجاز R4 (Flex Row/Column، Grid با ۱ تا ۱۲ ستون یا چیدمان آزاد) و مدیاکوئری‌های `@media (max-width: 1024px)` (تبلت) و `@media (max-width: 640px)` (موبایل) بدون سرریز افقی در عرض‌های 1440، 1200، 1024، 768، 390 و 360 پیکسل استفاده کنند.",
            "constraints": ["Max 12 grid tracks", "Breakpoints: 1024px (tablet), 640px (mobile)", "Never hide mandatory operational components on mobile/tablet"],
            "validation_method": "CSS media query parser + validate_commercial_publication_requirements + viewport render check",
            "acceptance_condition": "Clean responsive adaptation with zero horizontal overflow and visible operational controls.",
            "failure_condition": "Horizontal overflow, >12 grid tracks, or hidden mandatory commercial component.",
            "corrective_action": "Collapse multi-column grids to 2 columns at <=1024px and 1 column at <=640px.",
            "relevant_tests": ["test_universal_template_factory_e2e"],
        },
        {
            "id": "LAYOUT-002",
            "rfc_level": "MUST",
            "mandatory": True,
            "scope": "universal",
            "capability_status": "fully_supported",
            "source_of_truth": "apps/storefront_builder/services/html_template_import.py",
            "normative_statement_en": "HTML container nesting MUST stay <= 6 levels deep because each nested HTML container creates 2 native R4 levels (container + cell), so depth 7 overflows NATIVE_MAX_DEPTH (14).",
            "normative_statement_fa": "تودرتویی کانتینرهای HTML باید حداکثر ۶ سطح بماند، زیرا هر کانتینر تودرتو دو سطح بومی R4 (کانتینر + سلول) ایجاد می‌کند و عمق ۷ باعث نقض سقف قطعی عمق بومی (`14`) می‌شود.",
            "constraints": [f"max_recommended_html_container_nesting = 6", f"NATIVE_MAX_DEPTH = {lim['native_max_depth']}"],
            "validation_method": "analyze_html_package source_depth + native_depth check",
            "acceptance_condition": "Compiled native_depth <= 14 on every page.",
            "failure_condition": "Blocking v4_node_limit when native depth exceeds the live engine limit.",
            "corrective_action": "Flatten redundant wrapper <div> elements inside forms, cards, and sections so container depth <= 6.",
            "relevant_tests": ["test_instruction_compiler_contract"],
        },
        {
            "id": "CSS-001",
            "rfc_level": "MUST",
            "mandatory": True,
            "scope": "universal",
            "capability_status": "supported_with_restrictions",
            "source_of_truth": "apps/storefront_builder/services/html_template_import.py",
            "normative_statement_en": "Styles MUST reside in external assets/style.css linked via <link rel=\"stylesheet\" href=\"assets/style.css\"> and MUST strictly obey value-level R4 CSS grammar: NO margin-left/right: auto, NO universal '*' resets other than box-sizing, NO border-top/left/right-*, NO calc()/clamp()/min()/max(), NO position: fixed/sticky, NO ::before/::after, NO @keyframes, and NO container flex/grid props on leaf buttons/text.",
            "normative_statement_fa": "استایل‌ها باید در فایل مستقل `assets/style.css` قرار گیرند و دقیقاً از دستور زبان مقداری CSS موتور R4 پیروی کنند: ممنوعیت `margin-left/right: auto`، ممنوعیت انتخابگر `*` (جز `box-sizing`)، ممنوعیت `border-top/left/right-*`، ممنوعیت `calc()/clamp()`، ممنوعیت `position: fixed/sticky`، ممنوعیت `::before/::after` و `@keyframes` و عدم اعمال `align-items/justify-content/gap` روی دکمه یا متن برگی.",
            "constraints": ["External assets/style.css only (<style> tag skipped by importer)", "Numeric px/rem margins only", "Single outer box-shadow or none"],
            "validation_method": "html_template_import CSS parser + pre-export CSS compatibility check",
            "acceptance_condition": "Zero unsupported_css_selector, unsupported_css_length, unsupported_css_property, or unsupported_css_shadow warnings.",
            "failure_condition": "Use of auto horizontal margins, universal selector resets, unsupported border sides, or CSS math functions.",
            "corrective_action": "Replace auto margins with parent flex centering, move resets to body, and use supported border-*/border-bottom-* properties.",
            "relevant_tests": ["test_instruction_compiler_contract", "test_html_template_import"],
        },
        {
            "id": "ASSET-001",
            "rfc_level": "MUST",
            "mandatory": True,
            "scope": "universal",
            "capability_status": "fully_supported",
            "source_of_truth": "apps/storefront_builder/services/html_template_import.py",
            "normative_statement_en": "Every referenced image MUST exist inside the ZIP under relative local paths (e.g. assets/images/...), MUST use verified raster formats (PNG, JPEG, WebP) with valid binary magic headers, and MUST NOT use external hotlinks, absolute paths, or path traversal.",
            "normative_statement_fa": "تمام تصاویر ارجاع‌شده باید واقعاً با مسیر نسبی محلی (مانند `assets/images/...`) درون ZIP موجود باشند، فرمت معتبر (`PNG`، `JPEG`، `WebP`) با هدر باینری سالم داشته باشند و از لینک خارجی، مسیر مطلق یا `..` استفاده نکنند.",
            "constraints": [
                f"Allowed formats: {', '.join(authoring_data['package_structure']['allowed_raster_media'])}",
                f"Max per asset: {lim['max_asset_bytes']} bytes",
                f"Max total assets: {lim['max_total_assets_bytes']} bytes",
            ],
            "validation_method": "html_template_import _resolve_image_data_uri + pre-export asset manifest validator",
            "acceptance_condition": "Zero image_asset_missing, unsupported_image_format, or invalid_image_signature diagnostics.",
            "failure_condition": "Missing image file, spoofed extension/header, raw SVG artwork, or remote URL.",
            "corrective_action": "Bundle real local PNG/JPEG/WebP files matching exact relative paths in the asset manifest.",
            "relevant_tests": ["test_instruction_compiler_contract", "test_html_template_import"],
        },
        {
            "id": "ZIP-001",
            "rfc_level": "MUST",
            "mandatory": True,
            "scope": "universal",
            "capability_status": "fully_supported",
            "source_of_truth": "apps/storefront_builder/services/html_template_import.py",
            "normative_statement_en": f"The UTF-8 ZIP archive MUST place index.html at root (or a single top-level folder) and obey all hard compiler limits: HTML <= {lim['max_html_bytes']}B, ZIP/decompressed <= {lim['max_archive_bytes']}B, ratio <= {lim['max_compression_ratio']}x, files <= {lim['max_archive_files']}, pages <= {lim['max_html_pages']}, source nodes/page <= {lim['max_html_nodes_per_page']}, total source nodes <= {lim['max_package_source_nodes']}, native nodes <= {lim['native_max_nodes']}, native depth <= {lim['native_max_depth']}, native JSON <= {lim['native_max_bytes']}B.",
            "normative_statement_fa": f"آرشیو ZIP با کدگذاری UTF-8 باید `index.html` را در ریشه قرار دهد و تمام سقف‌های قطعی کامپایلر را رعایت کند: HTML ≤ `{lim['max_html_bytes']}` بایت، ZIP/بازشده ≤ `{lim['max_archive_bytes']}` بایت، نسبت فشرده‌سازی ≤ `{lim['max_compression_ratio']}x`، فایل‌ها ≤ `{lim['max_archive_files']}`، صفحات ≤ `{lim['max_html_pages']}`، گره منبع هر صفحه ≤ `{lim['max_html_nodes_per_page']}`، کل گره‌های منبع ≤ `{lim['max_package_source_nodes']}`، گره‌های بومی R4 ≤ `{lim['native_max_nodes']}`، عمق بومی ≤ `{lim['native_max_depth']}`، حجم سند بومی ≤ `{lim['native_max_bytes']}` بایت.",
            "constraints": ["UTF-8 encoding", "No symlinks", "No .. or absolute archive paths"],
            "validation_method": "html_template_import.read_html_package_pages + analyze_html_package",
            "acceptance_condition": "All 19 hard limits satisfied with zero blocking errors.",
            "failure_condition": "Any archive, node, depth, or size limit exceeded.",
            "corrective_action": "Trim redundant wrapper nodes, optimize image sizes, and remove unused files.",
            "relevant_tests": ["test_html_template_import", "test_authoring_contract_sync"],
        },
        {
            "id": "SEC-001",
            "rfc_level": "MUST NOT",
            "mandatory": True,
            "scope": "universal",
            "capability_status": "fully_supported",
            "source_of_truth": "apps/storefront_builder/services/html_template_import.py",
            "normative_statement_en": "Packages MUST NOT contain executable JavaScript (<script>, .js/.mjs/.cjs, on* handlers, javascript:/vbscript: URLs), embedded frames/plugins (<iframe>/<object>/<embed>), server template syntax ({{ }}/{% %}/{# #}), credentials/secrets, or unauthorized external scripts.",
            "normative_statement_fa": "بسته نباید شامل جاوااسکریپت اجرایی (`<script>`، `.js`، `on*`، `javascript:`)، قاب‌ها و افزونه‌ها (`<iframe>`/`<object>`/`<embed>`)، سینتکس قالب جنگو (`{{ }}`/`{% %}`/`{# #}`)، کلیدهای محرمانه یا اسکریپت خارجی باشد.",
            "constraints": ["Zero executable JS", "Zero template syntax", "Zero secrets/PII"],
            "validation_method": "html_template_import security scanner + pre-export security validator",
            "acceptance_condition": "Zero security blocking errors.",
            "failure_condition": "Presence of forbidden tags, files, template tags, or credentials.",
            "corrective_action": "Remove all scripts, inline event handlers, iframes, template expressions, and secrets.",
            "relevant_tests": ["test_html_template_import", "test_instruction_compiler_contract"],
        },
        {
            "id": "IMPORT-001",
            "rfc_level": "MUST",
            "mandatory": True,
            "scope": "universal",
            "capability_status": "fully_supported",
            "source_of_truth": "apps/storefront_builder/services/html_template_import.py",
            "normative_statement_en": "Every package MUST be verified through RastiSi Preflight Analyzer and HTML Importer; diagnostic truncation (cap 120) or blocked compilation MUST NEVER be reported as READY.",
            "normative_statement_fa": "هر بسته باید از مسیر Preflight Analyzer و HTML Importer واقعی راستی‌سی عبور کند؛ رسیدن به سقف تشخیص‌ها یا توقف کامپایل هرگز نباید `READY` گزارش شود.",
            "constraints": ["Honest diagnostic counts", "Explicit truncation indicator", "Uncompiled metrics reported as null/not-calculated"],
            "validation_method": "html_template_import.analyze_html_package",
            "acceptance_condition": "analysis_complete=True, blocking_errors=[], diagnostics_truncated=False.",
            "failure_condition": "Any blocking error, incomplete analysis, or truncated diagnostics.",
            "corrective_action": "Fix blocking errors and warnings, then re-run preflight until analysis_complete=True.",
            "relevant_tests": ["test_instruction_compiler_contract", "test_html_template_import"],
        },
        {
            "id": "STUDIO-001",
            "rfc_level": "MUST",
            "mandatory": True,
            "scope": "universal",
            "capability_status": "fully_supported",
            "source_of_truth": "apps/storefront_builder/v4_workspace.py",
            "normative_statement_en": "Compiled Native R4 documents MUST open cleanly in Customer Studio with directly editable text, headings, images, links, sections, design tokens, and commercial widgets.",
            "normative_statement_fa": "سند بومی R4 کامپایل‌شده باید بدون خطا در Customer Studio باز شود و تمام متن‌ها، تیترها، تصاویر، لینک‌ها، بخش‌ها و عناصر تجاری آن مستقیماً قابل ویرایش باشند.",
            "constraints": ["Direct R4 node editability", "Global Design System propagation"],
            "validation_method": "Live Chromium Studio acceptance test",
            "acceptance_condition": "Template opens in Customer Studio and edits persist across save/refresh.",
            "failure_condition": "Broken canvas render or non-editable flattened UI.",
            "corrective_action": "Ensure all UI controls compile to native R4 elements rather than static images.",
            "relevant_tests": ["test_universal_template_factory_complete_acceptance_browser"],
        },
        {
            "id": "TEST-001",
            "rfc_level": "MUST",
            "mandatory": True,
            "scope": "universal",
            "capability_status": "fully_supported",
            "source_of_truth": "apps/storefront_builder/services/instruction_compiler.py",
            "normative_statement_en": "The AI model MUST deliver a complete downloadable ZIP plus VALIDATION_REPORT.md with SHA-256 and honest status vocabulary (PASS, FAIL, BLOCKED, UNVERIFIED, CORRECTION_REQUIRED, READY_WITH_WARNINGS, READY); unexecuted checks MUST be marked UNVERIFIED, never PASS.",
            "normative_statement_fa": "مدل هوش مصنوعی باید بسته ZIP کامل و قابل دانلود را به همراه `VALIDATION_REPORT.md`، هش SHA-256 و وضعیت‌های صادقانه (`PASS`, `FAIL`, `BLOCKED`, `UNVERIFIED`, `CORRECTION_REQUIRED`, `READY_WITH_WARNINGS`, `READY`) تحویل دهد؛ آزمون اجرا‌نشده هرگز نباید `PASS` اعلام شود.",
            "constraints": ["Complete ZIP required (snippets alone are rejected)", "Re-open and verify ZIP members", "Report SHA-256"],
            "validation_method": "Delivery report & ZIP integrity verification",
            "acceptance_condition": "Downloadable ZIP, verified member list, SHA-256, and honest gate statuses.",
            "failure_condition": "Code snippets only, missing SHA-256, or claiming PASS on unexecuted Importer/Studio checks.",
            "corrective_action": "Package all files into a verified ZIP, compute SHA-256, and mark unexecuted runtime checks UNVERIFIED.",
            "relevant_tests": ["test_instruction_compiler_contract"],
        },
    ]


def _build_platform_contract_gaps() -> list[dict[str, str]]:
    """Honest, live-verified platform contract gaps and fidelity limitations."""
    return [
        {
            "gap_id": "GAP-CSS-AUTO-MARGIN",
            "category": "FIDELITY_LIMITATION",
            "area": "CSS Layout",
            "summary_en": "margin-left: auto and margin-right: auto are not supported by html_template_import._px() (numeric px/rem only).",
            "summary_fa": "مقادیر `margin-left: auto` و `margin-right: auto` در مبدل طول R4 پشتیبانی نمی‌شوند (فقط مقادیر عددی px/rem مجازند).",
            "supported_alternative": "Center containers using parent display: flex; justify-content: center; or align-items: center;.",
        },
        {
            "gap_id": "GAP-CSS-BORDER-SIDES",
            "category": "FIDELITY_LIMITATION",
            "area": "CSS Borders",
            "summary_en": "border-top-*, border-left-*, and border-right-* are unsupported; only all-sides border-* and border-bottom-* map to R4 style schema.",
            "summary_fa": "ویژگی‌های `border-top-*`، `border-left-*` و `border-right-*` پشتیبانی نمی‌شوند؛ فقط `border-*` چهارطرفه و `border-bottom-*` نگاشت بومی دارند.",
            "supported_alternative": "Use border-width/style/color or border-bottom-width/style/color, or a native divider element.",
        },
        {
            "gap_id": "GAP-BINDINGS-NON-NODE",
            "category": "FIDELITY_LIMITATION",
            "area": "Data Bindings",
            "summary_en": "9 of 21 bindings in STABLE_DATA_BINDINGS_V02 (settings-public, navigation, social-links, catalog.categories, catalog.brands, catalog.collections, product.attributes.category-schema, content-pages, resource-source) have no direct Composition node mapping in COMPOSITION_BINDING_NODE_REQUIREMENTS.",
            "summary_fa": "۹ شناسه از ۲۱ شناسه ثبت‌شده در `STABLE_DATA_BINDINGS_V02` نگاشت مستقیم به Composition Node ندارند و فقط در سطح Runtime/Page Role عمل می‌کنند.",
            "supported_alternative": "Use the 12 verified Composition-node bindings or native repeating components (catalog_grid, related_products, blog_posts).",
        },
        {
            "gap_id": "GAP-BINDINGS-PARTIAL",
            "category": "FIDELITY_LIMITATION",
            "area": "Commercial Bindings",
            "summary_en": "rastisi.data.cart and rastisi.data.wishlist have readiness='partial'; checkout/cart execution is owned by RastiSi runtime routes (/cart/, /checkout/, /account/wishlist/).",
            "summary_fa": "اتصال‌های `rastisi.data.cart` و `rastisi.data.wishlist` وضعیت `partial` دارند و منطق اجرایی سبد/تسویه/علاقه‌مندی متعلق به Runtime پلتفرم است.",
            "supported_alternative": "Use native add_to_cart, cart, and wishlist markers and link operational actions to /cart/, /checkout/, and /account/wishlist/.",
        },
        {
            "gap_id": "GAP-HTML-FORM-INPUTS",
            "category": "FIDELITY_LIMITATION",
            "area": "HTML Forms",
            "summary_en": "Uploaded form controls (other than native search) compile as decoration. Submission is available on a published store content page with its platform contact form enabled.",
            "summary_fa": "فیلدهای فرم بارگذاری‌شده به‌جز جستجوی بومی نمایشی هستند. ارسال پیام در صفحه محتوای منتشرشده فروشگاه با فرم تماس فعال انجام می‌شود.",
            "supported_alternative": "Use data-r4-element=\"contact_info\" for contact details, link to the actual published content page (for example /pages/support/) for submissions, and use data-r4-element=\"search\" / input[type=search] for search.",
        },
    ]


def build_layer_1_universal_contract(authoring_data: dict) -> dict[str, Any]:
    """Build Layer 1 — Immutable Universal Platform Contract from live R4 registries."""
    css_matrix = []
    for row in authoring_data["html_css_contract"]["css_supported_properties"]:
        prop = row["css_property"]
        grammar = _CSS_VALUE_GRAMMAR.get(prop)
        if grammar:
            css_matrix.append({
                "css_property": prop,
                "native_mapping": row["native_mapping"],
                "status": grammar["status"],
                "value_types": grammar["value_types"],
                "allowed_units": grammar["allowed_units"],
                "valid_keywords": grammar["valid_keywords"],
                "numeric_range": grammar["numeric_range"],
                "unsupported_values": grammar["unsupported_values"],
                "supported_alternative": grammar["alternative"],
            })
        else:
            css_matrix.append({
                "css_property": prop,
                "native_mapping": row["native_mapping"],
                "status": "supported" if row["status"] == "fully_supported" else "normalized",
                "value_types": ["schema_validated"],
                "allowed_units": ["px", "rem"] if "px" in row["restrictions"] else [],
                "valid_keywords": [],
                "numeric_range": row["restrictions"],
                "unsupported_values": ["calc()", "clamp()"],
                "supported_alternative": row["restrictions"],
            })

    direct_bindings = []
    registry_only_bindings = []
    for b in authoring_data["data_bindings"]["bindings"]:
        entry = {
            "binding_id": b["binding_id"],
            "readiness": b["readiness"],
            "status": b["status"],
            "direct_composition_node_support": bool(b["composition_node_types"]),
            "allowed_composition_nodes": b["composition_node_types"],
            "requires_product_slot": b["requires_product_slot"],
            "portable_in_master": b["master_portable"],
            "runtime_responsibility": (
                "Resolved on Composition node by R4 runtime"
                if b["composition_node_types"]
                else "Resolved via page role / store runtime context (NOT a direct node binding)"
            ),
        }
        if b["composition_node_types"]:
            direct_bindings.append(entry)
        else:
            registry_only_bindings.append(entry)

    return {
        "layer": "L1_IMMUTABLE_UNIVERSAL_PLATFORM_CONTRACT",
        "immutable": True,
        "standard_version": authoring_data["standard_version"],
        "engine_compatibility_id": authoring_data["engine_compatibility_id"],
        "ai_manifest_format": authoring_data["ai_manifest_format"],
        "ai_manifest_versions": authoring_data["ai_manifest_versions"],
        "authoring_environments": authoring_data["authoring_environments"],
        "package_limits": authoring_data["package_structure"]["limits"],
        "allowed_raster_media": authoring_data["package_structure"]["allowed_raster_media"],
        "prohibited_files": authoring_data["package_structure"]["prohibited_files"],
        "elements_and_markers": {
            "native_element_types_count": authoring_data["html_css_contract"]["native_element_types_count"],
            "native_element_types": authoring_data["html_css_contract"]["native_element_types"],
            "structure_types": authoring_data["html_css_contract"]["structure_types"],
            "product_elements": authoring_data["html_css_contract"]["product_elements"],
            "commercial_components_count": authoring_data["html_css_contract"]["commercial_components_count"],
            "commercial_components": authoring_data["html_css_contract"]["commercial_components"],
            "data_r4_element_values": authoring_data["html_css_contract"]["markers"]["data_r4_element_values"],
            "product_class_map": authoring_data["html_css_contract"]["markers"]["product_class_map"],
            "commercial_class_map": authoring_data["html_css_contract"]["markers"]["commercial_class_map"],
            "icon_attributes": ["data-r4-icon", "data-icon", "data-lucide"],
            "product_slot_attribute": "data-product-slot=\"0\"",
            "catalog_grid_sources": ["auto", "newest", "bestsellers", "discounted", "category", "brand", "collection"],
            "catalog_grid_limit_range": "1..24",
            "html_tags": authoring_data["html_css_contract"]["html_tags"],
            "stable_node_ids": sorted(ai_manifest_import.STABLE_NODE_ID_TO_V4_TYPE.keys()),
        },
        "data_bindings": {
            "total_registered": len(authoring_data["data_bindings"]["bindings"]),
            "direct_composition_node_bindings": direct_bindings,
            "registry_only_runtime_bindings": registry_only_bindings,
            "safe_formatters": list(ai_manifest_import.SAFE_FORMATTERS_V02),
            "binding_categories": authoring_data["data_bindings"]["binding_categories"],
        },
        "css_and_layout": {
            "stylesheet_requirement": "External assets/style.css linked via <link rel=\"stylesheet\" href=\"assets/style.css\"> (<style> tags are skipped by importer).",
            "supported_properties_count": len(css_matrix),
            "css_value_matrix": css_matrix,
            "unsupported_css_features": [
                *authoring_data["html_css_contract"]["css_unsupported_features"],
                {"feature": "Universal selector '*' with non-box-sizing declarations", "status": "unsupported", "reason": "Triggers unsupported_css_selector; apply resets to body or explicit classes."},
                {"feature": "margin-left: auto / margin-right: auto / margin: 0 auto", "status": "unsupported", "reason": "R4 length parser accepts numeric px/rem only; use parent flex alignment for centering."},
                {"feature": "border-top-* / border-left-* / border-right-*", "status": "unsupported", "reason": "Only all-sides border-* and border-bottom-* exist in R4 style schema."},
                {"feature": "Flex/grid container props on leaf button/text nodes", "status": "normalized", "reason": "align-items, justify-content, and gap are stripped from leaf button/text nodes."},
            ],
            "layout_flows": authoring_data["html_css_contract"]["responsive"]["layout_flows"],
            "sizing_modes": authoring_data["html_css_contract"]["responsive"]["sizing_modes"],
            "breakpoints": authoring_data["html_css_contract"]["responsive"]["breakpoints"],
            "media_query_syntax": authoring_data["html_css_contract"]["responsive"]["media_query_syntax"],
            "visual_test_viewports_px": [1440, 1200, 1024, 768, 390, 360],
            "max_layout_tracks": MAX_TRACKS,
            "max_recommended_html_container_nesting": 6,
        },
        "storefront_locale_directions": dict(STORE_LOCALE_DIRECTIONS),
        "platform_operated_pages": authoring_data["page_architecture"]["standard_system_pages"],
        "mandatory_checkout_components": sorted(MANDATORY_CHECKOUT_COMPONENTS),
        "global_design_system": authoring_data["global_design_system"],
        "security_contract": authoring_data["security_contract"],
        "requirement_registry": _build_requirement_registry(authoring_data),
        "status_vocabulary": list(STATUS_VOCABULARY),
        "diagnostic_taxonomy": list(DIAGNOSTIC_TAXONOMY),
        "platform_contract_gaps": _build_platform_contract_gaps(),
    }


def _parse_palette(opts: dict) -> tuple[dict[str, str], list[str]]:
    defaults_used: list[str] = []
    default_palette = {
        "primary": "#1b3a6b",
        "secondary": "#335c9e",
        "accent": "#0f766e",
        "background": "#f8fafc",
        "surface": "#ffffff",
        "text": "#0f172a",
    }
    raw_palette = opts.get("palette")
    palette: dict[str, str] = {}
    if isinstance(raw_palette, dict) and raw_palette:
        for key, fallback in default_palette.items():
            val = str(raw_palette.get(key) or "").strip()
            if re.fullmatch(r"#[0-9a-fA-F]{6}", val):
                palette[key] = val.lower()
            else:
                palette[key] = fallback
                defaults_used.append(f"palette.{key}")
        return palette, defaults_used

    color_pref = str(opts.get("color_preferences") or "")
    found_any = False
    for key, fallback in default_palette.items():
        m = re.search(rf"--{key}\s*:\s*(#[0-9a-fA-F]{{6}})", color_pref, re.I)
        if m:
            palette[key] = m.group(1).lower()
            found_any = True
        else:
            palette[key] = fallback
            defaults_used.append(f"palette.{key}")
    if not found_any:
        defaults_used = ["palette"]
    return palette, defaults_used


def _build_asset_manifest(pages: list[dict[str, Any]], industry: str, custom_assets: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Build an explicit, per-store local asset manifest based on its actual page inventory."""
    assets: list[dict[str, Any]] = []
    routes = {p["canonical_route"] for p in pages}

    if "/" in routes:
        assets.append({
            "asset_id": "hero-main",
            "relative_path": "assets/images/hero-main.webp",
            "format": "image/webp",
            "allowed_formats": ["image/png", "image/jpeg", "image/webp"],
            "target_page": "index.html",
            "purpose_en": f"Primary hero visual for {industry}",
            "purpose_fa": f"تصویر شاخص بنر قهرمان برای {industry}",
            "aspect_ratio": "16:9",
            "required": True,
            "existence_check": "MUST exist in ZIP at exact relative path with valid raster header",
            "licensing_note": "Must be properly licensed or original; no unattributed hotlinks.",
        })
        assets.append({
            "asset_id": "promo-banner",
            "relative_path": "assets/images/promo-banner.webp",
            "format": "image/webp",
            "allowed_formats": ["image/png", "image/jpeg", "image/webp"],
            "target_page": "index.html",
            "purpose_en": f"Mid-page promotional campaign visual for {industry}",
            "purpose_fa": f"تصویر بنر تبلیغاتی میانی برای {industry}",
            "aspect_ratio": "21:9",
            "required": False,
            "existence_check": "MUST exist in ZIP if referenced by HTML/CSS",
            "licensing_note": "Licensed local raster image only.",
        })
    if "/collections" in routes or "/" in routes:
        for idx in (1, 2, 3, 4):
            assets.append({
                "asset_id": f"category-0{idx}",
                "relative_path": f"assets/images/category-0{idx}.webp",
                "format": "image/webp",
                "allowed_formats": ["image/png", "image/jpeg", "image/webp"],
                "target_page": "categories.html" if "/collections" in routes else "index.html",
                "purpose_en": f"Featured category card #{idx} image",
                "purpose_fa": f"تصویر کارت دسته‌بندی منتخب شماره {idx}",
                "aspect_ratio": "4:3",
                "required": idx <= 2,
                "existence_check": "MUST exist in ZIP if referenced by HTML/CSS",
                "licensing_note": "Licensed local raster image only.",
            })
    if any(r in routes for r in ("/", "/products", "/product-detail")):
        for idx in (1, 2, 3, 4):
            assets.append({
                "asset_id": f"product-sample-0{idx}",
                "relative_path": f"assets/images/product-sample-0{idx}.jpg",
                "format": "image/jpeg",
                "allowed_formats": ["image/png", "image/jpeg", "image/webp"],
                "target_page": "products.html" if "/products" in routes else "index.html",
                "purpose_en": f"Design-time sample product card image for slot {idx - 1} (swapped with real store product image at runtime)",
                "purpose_fa": f"تصویر نمونه طراحی کارت محصول برای جایگاه {idx - 1} (در زمان اجرا با تصویر محصول واقعی فروشگاه جایگزین می‌شود)",
                "aspect_ratio": "1:1",
                "required": idx <= 2,
                "existence_check": "MUST exist in ZIP at exact relative path with valid raster header",
                "licensing_note": "Design-time sample only; never bake price/button text into the image.",
            })
    if "/about" in routes:
        assets.append({
            "asset_id": "about-brand",
            "relative_path": "assets/images/about-brand.jpg",
            "format": "image/jpeg",
            "allowed_formats": ["image/png", "image/jpeg", "image/webp"],
            "target_page": "about.html",
            "purpose_en": "Brand story editorial image",
            "purpose_fa": "تصویر معرفی برند در صفحه درباره ما",
            "aspect_ratio": "4:3",
            "required": False,
            "existence_check": "MUST exist in ZIP if referenced by about.html",
            "licensing_note": "Licensed local raster image only.",
        })

    if isinstance(custom_assets, list):
        for idx, item in enumerate(custom_assets):
            if isinstance(item, dict) and item.get("relative_path"):
                assets.append({
                    "asset_id": str(item.get("asset_id") or f"custom-asset-{idx + 1}"),
                    "relative_path": str(item.get("relative_path")).strip(),
                    "format": str(item.get("format") or "image/webp").strip(),
                    "allowed_formats": ["image/png", "image/jpeg", "image/webp"],
                    "target_page": str(item.get("target_page") or "index.html").strip(),
                    "purpose_en": str(item.get("purpose") or item.get("purpose_en") or "Store-specific visual asset").strip(),
                    "purpose_fa": str(item.get("purpose_fa") or item.get("purpose") or "تصویر اختصاصی فروشگاه").strip(),
                    "aspect_ratio": str(item.get("aspect_ratio") or "4:3").strip(),
                    "required": bool(item.get("required", True)),
                    "existence_check": "MUST exist in ZIP at exact relative path with valid raster header",
                    "licensing_note": str(item.get("licensing_note") or "Store-authorized local asset").strip(),
                })
    return assets


def build_layer_2_store_brief(
    options: dict | None = None,
    *,
    scope: str = "private",
    lang: str = "fa",
) -> dict[str, Any]:
    """Build the storefront brief. The legacy lang keyword is accepted for callers."""
    opts = options if isinstance(options, dict) else {}
    defaults_applied: list[str] = []

    store_locale = opts.get("store_locale")
    if store_locale is None:
        store_locale = "fa"
        defaults_applied.append("store_locale")
    if store_locale not in tuple(STORE_LOCALE_DIRECTIONS):
        raise ValueError("invalid_store_locale")
    norm_scope = "platform" if str(scope or "").strip().lower() == "platform" else "private"

    def _pick(key: str, default_fa: str, default_en: str) -> str:
        raw = str(opts.get(key) or "").strip()
        if raw:
            return raw
        defaults_applied.append(key)
        return default_fa if store_locale == "fa" else default_en

    template_name = _pick("template_name", "قالب فروشگاهی مدرن راستی‌سی", "Modern RastiSi Storefront")
    industry = _pick("industry", "فروشگاه آنلاین عمومی", "General Ecommerce")
    style = _pick("style", "مدرن، تمیز و حرفه‌ای", "Modern, clean, editorial")

    direction = opts.get("direction")
    if direction is None or direction == "":
        direction = STORE_LOCALE_DIRECTIONS[store_locale]
        defaults_applied.append("direction")
    elif direction not in ("rtl", "ltr"):
        raise ValueError("invalid_direction")

    header_req = _pick("header_requirements", "لوگو، منوی اصلی دسته‌بندی‌ها، جستجو، حساب کاربری و سبد خرید", "Logo, main navigation, search, account, and cart")
    footer_req = _pick("footer_requirements", "معرفی برند، لینک‌های سریع، اطلاعات تماس (یا Placeholder شفاف)، شبکه‌های اجتماعی و کپی‌رایت", "Brand bio, quick links, contact info (or explicit placeholder), social links, copyright")
    nav_structure = _pick("navigation_structure", "خانه (/), محصولات (/products), دسته‌بندی‌ها (/collections), درباره ما (/about), تماس (/contact)", "Home (/), Products (/products), Categories (/collections), About (/about), Contact (/contact)")
    homepage_sections = _pick("homepage_sections", "بنر قهرمان (Hero)، نوار اعتماد، دسته‌بندی‌های منتخب، شبکه محصولات پرفروش (با جایگاه قابل حمل محصول)، بنر تبلیغاتی میانی، دیدگاه مشتریان", "Hero banner, trust bar, featured categories, featured product grid (with portable product slots), promo banner, testimonials")
    card_req = _pick("product_card_requirements", "تصویر محصول، عنوان، قیمت، قیمت قبلی/تخفیف، دکمه افزودن به سبد خرید و علاقه‌مندی", "Product image, title, price, old price/discount, add-to-cart and wishlist controls")
    pdp_req = _pick("product_detail_requirements", "مسیر راهنما، گالری محصول، عنوان، قیمت، انتخاب تنوع، تعداد، افزودن به سبد خرید، توضیحات، ویژگی‌ها و محصولات مرتبط", "Breadcrumbs, gallery, title, price, variants, quantity, add-to-cart, description, attributes, related products")
    colors_pref = _pick("color_preferences", "پالت متعادل با کنتراست حداقل 4.5:1 برای متن و دکمه‌ها", "Balanced palette with >= 4.5:1 WCAG AA text/button contrast")
    typography_pref = _pick("typography_preferences", "Vazirmatn برای فارسی با سلسله‌مراتب واضح تیتر و متن", "Clean sans-serif / Vazirmatn hierarchy")
    media_req = _pick("media_requirements", "تصاویر محلی PNG/JPEG/WebP با مسیر نسبی در assets/images/ و نسبت ابعاد واقعی", "Local PNG/JPEG/WebP images in assets/images/ with real aspect ratios")
    responsive_req = _pick("responsive_requirements", "چیدمان کامل در عرض‌های 1440، 1200، 1024، 768، 390 و 360 پیکسل بدون اسکرول افقی", "Responsive at 1440, 1200, 1024, 768, 390, and 360px with zero horizontal overflow")

    palette, pal_defaults = _parse_palette(opts)
    defaults_applied.extend(pal_defaults)

    # Dynamic page inventory normalization
    raw_pages = opts.get("pages")
    if not raw_pages:
        raw_pages = ["/", "/products", "/product-detail", "/collections", "/about"]
        defaults_applied.append("pages")
    elif isinstance(raw_pages, str):
        raw_pages = [p.strip() for p in raw_pages.split(",") if p.strip()]

    page_inventory: list[dict[str, Any]] = []
    seen_routes: dict[str, list[str]] = {}
    invalid_routes: list[str] = []
    route_normalizations: list[str] = []

    for raw_entry in raw_pages:
        try:
            canon_route, note = normalize_canonical_route(str(raw_entry))
            if note:
                route_normalizations.append(note)
        except ValueError as exc:
            invalid_routes.append(str(exc))
            continue

        seen_routes.setdefault(canon_route, []).append(str(raw_entry))
        if len(seen_routes[canon_route]) > 1:
            continue

        meta = _CANONICAL_PAGE_CATALOG.get(canon_route)
        filename = _filename_for_route(canon_route)
        if meta:
            page_spec = {
                "page_id": meta["page_id"],
                "name_en": meta["name_en"],
                "name_fa": meta["name_fa"],
                "canonical_route": canon_route,
                "exact_html_filename": filename,
                "role": meta["role"],
                "purpose_en": meta["purpose_en"],
                "purpose_fa": meta["purpose_fa"],
                "required_sections_en": list(meta["default_sections_en"]),
                "required_sections_fa": list(meta["default_sections_fa"]),
                "optional_sections_en": list(meta["optional_sections_en"]),
                "optional_sections_fa": list(meta["optional_sections_fa"]),
                "header_mode": "shared_header",
                "footer_mode": "shared_footer",
                "native_elements": list(meta["native_elements"]),
                "data_sources": list(meta["data_sources"]),
                "data_bindings": list(meta["data_bindings"]),
                "responsive_behavior": "Desktop (>=1025px), Tablet (@media max-width:1024px), Mobile (@media max-width:640px); zero horizontal overflow",
                "acceptance_conditions": [
                    f"Exact file '{filename}' exists in ZIP root",
                    f"Maps uniquely to canonical route '{canon_route}'",
                    "Effective source nodes <= 220 and container nesting <= 6 (native depth <= 14)",
                ],
            }
        else:
            slug_label = canon_route.strip("/").replace("-", " ").title() or "Custom Page"
            page_spec = {
                "page_id": re.sub(r"[^a-z0-9_]", "_", canon_route.strip("/").lower()) or "custom_page",
                "name_en": slug_label,
                "name_fa": f"صفحه {slug_label}",
                "canonical_route": canon_route,
                "exact_html_filename": filename,
                "role": "content_page",
                "purpose_en": f"Store-specific custom content page for {canon_route}.",
                "purpose_fa": f"صفحه محتوایی اختصاصی فروشگاه برای مسیر {canon_route}.",
                "required_sections_en": ["Page hero header", "Main editable content sections", "Store CTA"],
                "required_sections_fa": ["سربرگ صفحه", "بخش‌های محتوایی قابل ویرایش", "فراخوان اقدام"],
                "optional_sections_en": ["Featured products strip"],
                "optional_sections_fa": ["نوار محصولات منتخب"],
                "header_mode": "shared_header",
                "footer_mode": "shared_footer",
                "native_elements": ["section", "heading", "text", "image", "button", "link"],
                "data_sources": ["static decorative"],
                "data_bindings": [],
                "responsive_behavior": "Desktop (>=1025px), Tablet (@media max-width:1024px), Mobile (@media max-width:640px); zero horizontal overflow",
                "acceptance_conditions": [
                    f"Exact file '{filename}' exists in ZIP root",
                    f"Maps uniquely to canonical route '{canon_route}'",
                    "Effective source nodes <= 220 and container nesting <= 6 (native depth <= 14)",
                ],
            }
        page_inventory.append(page_spec)

    # Ensure navigation targets list matches resolved page inventory + canonical platform routes
    nav_targets = [p["exact_html_filename"] for p in page_inventory] + ["/cart/", "/checkout/", "/account/", "/account/wishlist/"]
    for p in page_inventory:
        p["navigation_targets"] = nav_targets

    duplicate_routes = {route: originals for route, originals in seen_routes.items() if len(originals) > 1}

    requested_elements = opts.get("requested_elements") or []
    if isinstance(requested_elements, str):
        requested_elements = [e.strip() for e in requested_elements.split(",") if e.strip()]

    requested_bindings = opts.get("requested_bindings") or []
    if isinstance(requested_bindings, str):
        requested_bindings = [b.strip() for b in requested_bindings.split(",") if b.strip()]

    raw_slots = opts.get("product_slots_count")
    try:
        product_slots_count = int(raw_slots) if raw_slots is not None else 4
    except (ValueError, TypeError, OverflowError):
        product_slots_count = raw_slots
    if isinstance(raw_slots, (bool, float)):
        product_slots_count = raw_slots
    if raw_slots is None:
        defaults_applied.append("product_slots_count")

    asset_manifest = _build_asset_manifest(page_inventory, industry, custom_assets=opts.get("custom_assets"))

    return {
        "layer": "L2_STORE_SPECIFIC_DESIGN_BRIEF",
        "scope": norm_scope,
        "target_environment": "Master Studio (Platform Public Template)" if norm_scope == "platform" else "Customer Studio (Private Storefront Design)",
        "business_identity": {
            "template_name": template_name,
            "industry": industry,
            "style": style,
            "store_locale": store_locale,
            "direction": direction,
            "business_description": str(opts.get("business_description") or "").strip(),
            "target_audience": str(opts.get("target_audience") or "").strip(),
            "store_identity": str(opts.get("store_identity") or "").strip(),
            "visual_references": str(opts.get("visual_references") or "").strip(),
        },
        "design_system": {
            "palette": palette,
            "color_preferences": colors_pref,
            "typography_preferences": typography_pref,
            "contrast_minimum": "4.5:1",
        },
        "page_inventory": page_inventory,
        "page_count": len(page_inventory),
        "raw_pages_input": list(raw_pages),
        "duplicate_routes_detected": duplicate_routes,
        "invalid_routes_detected": invalid_routes,
        "route_normalizations": route_normalizations,
        "shared_regions": {
            "header_requirements": header_req,
            "footer_requirements": footer_req,
            "navigation_structure": nav_structure,
            "mobile_navigation": str(opts.get("mobile_navigation") or "").strip(),
        },
        "commercial_and_bindings": {
            "homepage_sections": homepage_sections,
            "product_card_requirements": card_req,
            "product_detail_requirements": pdp_req,
            "page_requirements": str(opts.get("page_requirements") or "").strip(),
            "category_brand_presentation": str(opts.get("category_brand_presentation") or "").strip(),
            "promotional_banners": str(opts.get("promotional_banners") or "").strip(),
            "data_binding_expectations": str(opts.get("data_binding_expectations") or "").strip(),
            "requested_elements": list(requested_elements),
            "requested_bindings": list(requested_bindings),
            "product_slots_count": product_slots_count,
        },
        "asset_manifest": asset_manifest,
        "media_requirements": media_req,
        "responsive_requirements": responsive_req,
        "special_restrictions": str(opts.get("special_restrictions") or "").strip(),
        "additional_instructions": str(opts.get("additional_instructions") or opts.get("extra_requirements") or "").strip(),
        "defaults_applied": sorted(set(defaults_applied)),
    }


def validate_instruction_contract(
    contract: dict[str, Any],
    *,
    expected_registry_digest: str | None = None,
    expected_standard_version: str | None = None,
    expected_contract_schema_version: str | None = None,
) -> dict[str, Any]:
    """Deterministic pre-export validator checking Completeness, Consistency, Compatibility, Security, and Version Integrity."""
    l1 = contract.get("layer_1_universal_contract") or {}
    l2 = contract.get("layer_2_store_brief") or {}
    diagnostics: list[dict[str, Any]] = []

    def _add(
        *,
        code: str,
        severity: str,
        requirement_id: str,
        section: str,
        location: str,
        exact_value: str,
        reason_en: str,
        reason_fa: str,
        fix_en: str,
        fix_fa: str,
    ):
        diagnostics.append({
            "code": code,
            "severity": severity,
            "requirement_id": requirement_id,
            "section": section,
            "location": location,
            "exact_value": str(exact_value)[:200],
            "reason_en": reason_en,
            "reason_fa": reason_fa,
            "suggested_correction_en": fix_en,
            "suggested_correction_fa": fix_fa,
        })

    # --- 1. COMPLETENESS ---
    required_l1_keys = ("package_limits", "elements_and_markers", "data_bindings", "css_and_layout", "platform_operated_pages", "security_contract", "requirement_registry")
    for k in required_l1_keys:
        if not l1.get(k):
            _add(
                code="missing_mandatory_contract_section",
                severity="BLOCKING_ERROR",
                requirement_id="CORE-001",
                section="layer_1_universal_contract",
                location=k,
                exact_value=k,
                reason_en=f"Mandatory universal contract section '{k}' is missing.",
                reason_fa=f"بخش الزامی قرارداد عمومی «{k}» وجود ندارد.",
                fix_en="Regenerate Layer 1 from live R4 registries.",
                fix_fa="لایه ۱ را از رجیستری زنده R4 بازتولید کنید.",
            )

    pages = l2.get("page_inventory") or []
    routes = [p.get("canonical_route") for p in pages]
    if "/" not in routes:
        _add(
            code="missing_homepage",
            severity="BLOCKING_ERROR",
            requirement_id="PAGE-001",
            section="layer_2_store_brief.page_inventory",
            location="pages",
            exact_value=",",
            reason_en="Homepage ('/' -> index.html) is mandatory and missing from page inventory.",
            reason_fa="صفحه اصلی (`/` -> `index.html`) الزامی است و در فهرست صفحات وجود ندارد.",
            fix_en="Include '/' (index.html) in the store page inventory.",
            fix_fa="صفحه اصلی `/` (`index.html`) را به فهرست صفحات اضافه کنید.",
        )

    # --- 2. CONSISTENCY ---
    dup_routes = l2.get("duplicate_routes_detected") or {}
    for route, members in sorted(dup_routes.items()):
        _add(
            code="duplicate_canonical_route",
            severity="BLOCKING_ERROR",
            requirement_id="PAGE-002",
            section="layer_2_store_brief.page_inventory",
            location=route,
            exact_value=", ".join(members),
            reason_en=f"Duplicate route inputs collapse to the same canonical route '{route}': {', '.join(members)}.",
            reason_fa=f"مسیرهای ورودی تکراری به یک مسیر کانونیکال یکسان «{route}» تبدیل می‌شوند: {', '.join(members)}.",
            fix_en=f"Keep only one canonical entry for '{route}'.",
            fix_fa=f"فقط یک ورودی کانونیکال برای «{route}» نگه دارید.",
        )

    for bad_route in l2.get("invalid_routes_detected") or []:
        _add(
            code="invalid_page_route",
            severity="BLOCKING_ERROR",
            requirement_id="PAGE-002",
            section="layer_2_store_brief.page_inventory",
            location="pages",
            exact_value=bad_route,
            reason_en=f"Invalid or unsafe page route requested: {bad_route}.",
            reason_fa=f"مسیر صفحه نامعتبر یا ناامن درخواست شده است: {bad_route}.",
            fix_en="Use clean internal canonical paths starting with '/' (e.g. /products, /about).",
            fix_fa="از مسیرهای داخلی معتبر شروع‌شونده با `/` استفاده کنید (مثلاً `/products`، `/about`).",
        )

    for p in pages:
        if p.get("canonical_route") in _PLATFORM_OPERATIONAL_ROUTE_SET:
            _add(
                code="operational_route_collision",
                severity="WARNING",
                requirement_id="PAGE-003",
                section="layer_2_store_brief.page_inventory",
                location=p.get("canonical_route", ""),
                exact_value=p.get("canonical_route", ""),
                reason_en=f"Route '{p.get('canonical_route')}' is a platform-operated operational page; custom JS backend or payment logic is forbidden.",
                reason_fa=f"مسیر «{p.get('canonical_route')}» یک صفحه عملیاتی تأمین‌شده توسط پلتفرم است؛ ساخت بک‌اند جاوااسکریپتی یا پرداخت مستقل ممنوع است.",
                fix_en="Remove it from principal pages to inherit platform default, or design strictly with native R4 operational markers.",
                fix_fa="این مسیر را از صفحات اصلی حذف کنید تا نسخه امن پلتفرم استفاده شود، یا صرفاً با نشانگرهای بومی R4 طراحی کنید.",
            )

    req_ids = [r["id"] for r in (l1.get("requirement_registry") or [])]
    if len(req_ids) != len(set(req_ids)):
        _add(
            code="duplicate_requirement_id",
            severity="BLOCKING_ERROR",
            requirement_id="CORE-001",
            section="layer_1_universal_contract.requirement_registry",
            location="requirement_registry",
            exact_value="duplicate",
            reason_en="Duplicate requirement IDs detected in canonical requirement registry.",
            reason_fa="شناسه الزام تکراری در رجیستری قرارداد شناسایی شد.",
            fix_en="Ensure every requirement ID is unique.",
            fix_fa="یکتا بودن تمام شناسه‌های الزام را برقرار کنید.",
        )

    # --- 3. TECHNICAL COMPATIBILITY ---
    allowed_elem_ids = set(ELEMENT_TYPES) | set(l1.get("elements_and_markers", {}).get("data_r4_element_values", []))
    comm = l2.get("commercial_and_bindings") or {}
    for elem_id in comm.get("requested_elements") or []:
        if elem_id not in allowed_elem_ids:
            _add(
                code="invalid_element_id",
                severity="BLOCKING_ERROR",
                requirement_id="ELEM-001",
                section="layer_2_store_brief.commercial_and_bindings",
                location="requested_elements",
                exact_value=elem_id,
                reason_en=f"Element identifier '{elem_id}' does not exist in live R4 ELEMENT_TYPES or data-r4-element registry.",
                reason_fa=f"شناسه عنصر «{elem_id}» در رجیستری زنده R4 وجود ندارد.",
                fix_en="Replace with a verified identifier from Layer 1 elements_and_markers.",
                fix_fa="با یکی از شناسه‌های تاییدشده در لایه ۱ جایگزین کنید.",
            )

    for binding_spec in comm.get("requested_bindings") or []:
        if isinstance(binding_spec, dict):
            b_id = str(binding_spec.get("binding_id") or "").strip()
            node_type = str(binding_spec.get("node_type") or "").strip()
            has_slot = binding_spec.get("product_slot") is not None
        else:
            b_id = str(binding_spec).strip()
            node_type = ""
            has_slot = True
        if b_id not in ai_manifest_import.STABLE_DATA_BINDINGS_V02:
            _add(
                code="invalid_binding_id",
                severity="BLOCKING_ERROR",
                requirement_id="BIND-001",
                section="layer_2_store_brief.commercial_and_bindings",
                location="requested_bindings",
                exact_value=b_id,
                reason_en=f"Data binding '{b_id}' does not exist in live STABLE_DATA_BINDINGS_V02.",
                reason_fa=f"شناسه اتصال داده «{b_id}» در رجیستری زنده `STABLE_DATA_BINDINGS_V02` وجود ندارد.",
                fix_en="Use only registered bindings from Layer 1 data_bindings.",
                fix_fa="فقط از شناسه‌های ثبت‌شده در بخش اتصال داده لایه ۱ استفاده کنید.",
            )
        elif b_id not in ai_manifest_import.COMPOSITION_BINDING_NODE_REQUIREMENTS:
            _add(
                code="binding_without_direct_node_mapping",
                severity="FIDELITY_LIMITATION",
                requirement_id="BIND-001",
                section="layer_2_store_brief.commercial_and_bindings",
                location="requested_bindings",
                exact_value=b_id,
                reason_en=f"Binding '{b_id}' is registered in STABLE_DATA_BINDINGS_V02 but has NO direct Composition node mapping.",
                reason_fa=f"اتصال «{b_id}» در رجیستری عمومی هست اما نگاشت مستقیم به Composition Node ندارد.",
                fix_en="Rely on page-role runtime context or repeating components rather than node-level binding.",
                fix_fa="به‌جای اتصال مستقیم گره، از نقش صفحه یا کامپوننت تکرارشونده بومی استفاده کنید.",
            )
        else:
            allowed_nodes, req_slot = ai_manifest_import.COMPOSITION_BINDING_NODE_REQUIREMENTS[b_id]
            if node_type and node_type not in allowed_nodes:
                _add(
                    code="invalid_binding_node_combination",
                    severity="BLOCKING_ERROR",
                    requirement_id="BIND-001",
                    section="layer_2_store_brief.commercial_and_bindings",
                    location=f"requested_bindings:{b_id}",
                    exact_value=f"{b_id} on {node_type}",
                    reason_en=f"Binding '{b_id}' is not allowed on node type '{node_type}' (allowed: {', '.join(sorted(allowed_nodes))}).",
                    reason_fa=f"اتصال «{b_id}» روی نوع گره «{node_type}» مجاز نیست (مجاز: {', '.join(sorted(allowed_nodes))}).",
                    fix_en=f"Apply '{b_id}' only to: {', '.join(sorted(allowed_nodes))}.",
                    fix_fa=f"اتصال «{b_id}» را فقط روی یکی از این گره‌ها بگذارید: {', '.join(sorted(allowed_nodes))}.",
                )
            if (req_slot or (b_id == "rastisi.data.cart" and node_type == "add_to_cart")) and not has_slot:
                _add(
                    code="binding_missing_product_slot",
                    severity="BLOCKING_ERROR",
                    requirement_id="SLOT-001",
                    section="layer_2_store_brief.commercial_and_bindings",
                    location=f"requested_bindings:{b_id}",
                    exact_value=b_id,
                    reason_en=f"Binding '{b_id}' requires an enclosing data-product-slot container.",
                    reason_fa=f"اتصال «{b_id}» نیازمند قرار گرفتن درون یک کانتینر `data-product-slot` معتبر است.",
                    fix_en="Wrap the bound element inside <article class=\"product-card\" data-product-slot=\"0\">.",
                    fix_fa="عنصر متصل را درون `<article class=\"product-card\" data-product-slot=\"0\">` قرار دهید.",
                )

    slots_count = comm.get("product_slots_count", 0)
    if type(slots_count) is not int or slots_count < 0 or slots_count > 64:
        _add(
            code="invalid_product_slot_count",
            severity="BLOCKING_ERROR",
            requirement_id="SLOT-001",
            section="layer_2_store_brief.commercial_and_bindings",
            location="product_slots_count",
            exact_value=str(slots_count),
            reason_en=f"Invalid product_slots_count '{slots_count}'; must be an integer between 0 and 64.",
            reason_fa=f"تعداد جایگاه محصول «{slots_count}» نامعتبر است؛ باید عدد صحیح بین 0 تا 64 باشد.",
            fix_en="Set product_slots_count between 0 and 64.",
            fix_fa="تعداد جایگاه محصول را بین 0 تا 64 تنظیم کنید.",
        )

    # Check customer free-text fields for unsupported CSS requests (preserve as explicit gaps, never silently drop!)
    free_text_fields = {
        "visual_references": l2.get("business_identity", {}).get("visual_references", ""),
        "special_restrictions": l2.get("special_restrictions", ""),
        "additional_instructions": l2.get("additional_instructions", ""),
        "color_preferences": l2.get("design_system", {}).get("color_preferences", ""),
        "responsive_requirements": l2.get("responsive_requirements", ""),
    }
    for field_name, text_val in free_text_fields.items():
        if not text_val:
            continue
        for pat_code, pattern, reason_en, alt_en in _UNSUPPORTED_CSS_PATTERNS:
            if re.search(pattern, text_val, re.I):
                _add(
                    code=f"unsupported_css_requested:{pat_code}",
                    severity="FIDELITY_LIMITATION",
                    requirement_id="CSS-001",
                    section=f"layer_2_store_brief.{field_name}",
                    location=field_name,
                    exact_value=pat_code,
                    reason_en=f"Customer note references unsupported CSS ({pat_code}): {reason_en}",
                    reason_fa=f"یادداشت مشتری به ویژگی CSS پشتیبانی‌نشده ({pat_code}) اشاره دارد: {reason_en}",
                    fix_en=alt_en,
                    fix_fa=alt_en,
                )

    # Validate asset manifest paths and formats
    allowed_exts = {".png", ".jpg", ".jpeg", ".webp"}
    for asset in l2.get("asset_manifest") or []:
        rel = str(asset.get("relative_path") or "").strip()
        low = rel.lower()
        if not rel or rel.startswith("/") or ".." in rel or "\\" in rel or low.startswith(("http://", "https://", "data:")):
            _add(
                code="invalid_asset_path",
                severity="BLOCKING_ERROR",
                requirement_id="ASSET-001",
                section="layer_2_store_brief.asset_manifest",
                location=asset.get("asset_id", "asset"),
                exact_value=rel,
                reason_en=f"Asset path '{rel}' must be a safe local relative path inside the ZIP (no absolute, .., or remote URLs).",
                reason_fa=f"مسیر فایل رسانه «{rel}» باید مسیر نسبی محلی و امن درون ZIP باشد.",
                fix_en="Use a relative path under assets/images/ (e.g. assets/images/hero-main.webp).",
                fix_fa="از مسیر نسبی زیر `assets/images/` استفاده کنید.",
            )
        else:
            ext = Path(rel).suffix.lower()
            if ext not in allowed_exts:
                _add(
                    code="unsupported_asset_format",
                    severity="BLOCKING_ERROR",
                    requirement_id="ASSET-001",
                    section="layer_2_store_brief.asset_manifest",
                    location=asset.get("asset_id", "asset"),
                    exact_value=rel,
                    reason_en=f"Asset '{rel}' uses unsupported format '{ext}'; only .png, .jpg, .jpeg, .webp are supported.",
                    reason_fa=f"فرمت فایل «{rel}» پشتیبانی نمی‌شود؛ فقط `.png`، `.jpg`، `.jpeg` و `.webp` مجازند.",
                    fix_en="Convert asset to PNG, JPEG, or WebP.",
                    fix_fa="فایل تصویر را به فرمت PNG، JPEG یا WebP تبدیل کنید.",
                )

    # --- 4. SECURITY ---
    all_customer_text = "\n".join(
        str(v)
        for v in [
            l2.get("business_identity", {}).get("template_name", ""),
            l2.get("business_identity", {}).get("industry", ""),
            l2.get("business_identity", {}).get("business_description", ""),
            l2.get("business_identity", {}).get("store_identity", ""),
            l2.get("shared_regions", {}).get("header_requirements", ""),
            l2.get("shared_regions", {}).get("footer_requirements", ""),
            l2.get("special_restrictions", ""),
            l2.get("additional_instructions", ""),
        ]
        if v
    )
    for sec_code, pattern in _SECRET_PATTERNS:
        if re.search(pattern, all_customer_text, re.I):
            _add(
                code=f"security_secret_detected:{sec_code}",
                severity="BLOCKING_ERROR",
                requirement_id="SEC-001",
                section="layer_2_store_brief",
                location="customer_inputs",
                exact_value=sec_code,
                reason_en="Potential credential, API key, or secret detected in store brief inputs.",
                reason_fa="احتمال وجود کلید API، رمز عبور یا اطلاعات محرمانه در ورودی‌های دستورالعمل شناسایی شد.",
                fix_en="Remove all credentials, tokens, and secrets before exporting.",
                fix_fa="تمام کلیدها، توکن‌ها و اطلاعات محرمانه را پیش از خروجی حذف کنید.",
            )
    for exec_code, pattern in _EXECUTABLE_OR_TEMPLATE_PATTERNS:
        if re.search(pattern, all_customer_text, re.I):
            _add(
                code=f"security_forbidden_construct:{exec_code}",
                severity="BLOCKING_ERROR",
                requirement_id="SEC-001",
                section="layer_2_store_brief",
                location="customer_inputs",
                exact_value=exec_code,
                reason_en=f"Forbidden executable or template construct ({exec_code}) detected in brief inputs.",
                reason_fa=f"ساختار ممنوعه اجرایی یا قالب سرور ({exec_code}) در ورودی‌ها شناسایی شد.",
                fix_en="Remove JavaScript, inline handlers, iframes, and Django template tags.",
                fix_fa="اسکریپت، iframe، رویدادهای on* و تگ‌های قالب جنگو را حذف کنید.",
            )
    if l2.get("scope") == "platform" and _PRIVATE_TENANT_REF_PATTERN.search(all_customer_text):
        _add(
            code="master_scope_private_identifier",
            severity="BLOCKING_ERROR",
            requirement_id="SCOPE-001",
            section="layer_2_store_brief",
            location="scope:platform",
            exact_value="private_store_identifier",
            reason_en="Master Studio (platform) instructions MUST NOT contain private store_id, tenant_id, or product_id references.",
            reason_fa="دستورالعمل Master Studio نباید شامل شناسه‌های خصوصی `store_id`، `tenant_id` یا `product_id` باشد.",
            fix_en="Remove private IDs to preserve Master template portability.",
            fix_fa="شناسه‌های خصوصی را حذف کنید تا قالب عمومی کاملاً قابل حمل بماند.",
        )

    # --- 5. VERSION INTEGRITY ---
    live_digest = contract.get("registry_digest", "")
    live_std = contract.get("standard_version", "")
    if expected_registry_digest and expected_registry_digest != live_digest and expected_registry_digest != live_digest[:16]:
        _add(
            code="stale_registry_digest",
            severity="PLATFORM_CONTRACT_MISMATCH",
            requirement_id="IMPORT-001",
            section="version_integrity",
            location="registry_digest",
            exact_value=f"expected={expected_registry_digest}, live={live_digest[:16]}",
            reason_en=f"Stale registry digest detected: expected '{expected_registry_digest}', live '{live_digest[:16]}'.",
            reason_fa=f"امضای رجیستری منقضی شده است: مورد انتظار `{expected_registry_digest}`، زنده `{live_digest[:16]}`.",
            fix_en="Regenerate the instruction package against the live R4 registry.",
            fix_fa="بسته دستورالعمل را بر اساس رجیستری زنده R4 بازتولید کنید.",
        )
    if expected_contract_schema_version and expected_contract_schema_version != contract.get("contract_schema_version"):
        _add(
            code="contract_schema_version_mismatch",
            severity="PLATFORM_CONTRACT_MISMATCH",
            requirement_id="IMPORT-001",
            section="version_integrity",
            location="contract_schema_version",
            exact_value=expected_contract_schema_version,
            reason_en="The requested canonical schema differs from the live schema.",
            reason_fa="نسخه درخواستی قرارداد با نسخه زنده مطابقت ندارد.",
            fix_en="Export with the live canonical schema version.",
            fix_fa="قرارداد را با نسخه زنده دریافت کنید.",
        )
    if expected_standard_version and expected_standard_version != live_std:
        _add(
            code="contract_version_mismatch",
            severity="PLATFORM_CONTRACT_MISMATCH",
            requirement_id="IMPORT-001",
            section="version_integrity",
            location="standard_version",
            exact_value=f"expected={expected_standard_version}, live={live_std}",
            reason_en=f"Standard version mismatch: expected '{expected_standard_version}', live '{live_std}'.",
            reason_fa=f"عدم تطابق نسخه استاندارد: مورد انتظار `{expected_standard_version}`، زنده `{live_std}`.",
            fix_en="Synchronize standard_version with the live R4 contract.",
            fix_fa="نسخه استاندارد را با قرارداد زنده R4 همگام کنید.",
        )

    counts = {sev: 0 for sev in DIAGNOSTIC_TAXONOMY}
    for d in diagnostics:
        sev = d["severity"]
        counts[sev] = counts.get(sev, 0) + 1

    if counts["BLOCKING_ERROR"] > 0 or counts["PLATFORM_CONTRACT_MISMATCH"] > 0:
        status = "CORRECTION_REQUIRED"
        valid = False
    elif counts["UNVERIFIED"] > 0:
        status = "UNVERIFIED"
        valid = False
    elif counts["WARNING"] > 0 or counts["FIDELITY_LIMITATION"] > 0:
        status = "READY_WITH_WARNINGS"
        valid = True
    else:
        status = "READY"
        valid = True

    return {
        "status": status,
        "valid": valid,
        "truncated": False,
        "total_diagnostics": len(diagnostics),
        "counts_by_severity": counts,
        "checks_summary": {
            "completeness": "PASS" if not any(d["code"] in {"missing_mandatory_contract_section", "missing_homepage"} for d in diagnostics) else "FAIL",
            "consistency": "PASS" if not any(d["code"] in {"duplicate_canonical_route", "invalid_page_route", "duplicate_requirement_id"} for d in diagnostics) else "FAIL",
            "technical_compatibility": "PASS" if not any(d["code"] in {"invalid_element_id", "invalid_binding_id", "invalid_binding_node_combination", "binding_missing_product_slot", "invalid_product_slot_count", "invalid_asset_path", "unsupported_asset_format"} for d in diagnostics) else "FAIL",
            "security": "PASS" if not any(d["requirement_id"] in {"SEC-001", "SCOPE-001"} and d["severity"] == "BLOCKING_ERROR" for d in diagnostics) else "FAIL",
            "version_integrity": "PASS" if not any(d["code"] in {"stale_registry_digest", "contract_version_mismatch", "contract_schema_version_mismatch"} for d in diagnostics) else "FAIL",
        },
        "diagnostics": diagnostics,
    }


def compile_instruction_contract(
    options: dict | None = None,
    *,
    scope: str = "private",
    lang: str = "fa",
    expected_registry_digest: str | None = None,
    expected_standard_version: str | None = None,
    expected_contract_schema_version: str | None = None,
    authoring_data: dict | None = None,
) -> dict[str, Any]:
    """Compile the validated canonical contract with presentation excluded from its digest."""
    from . import authoring_contract

    base_data = authoring_data if authoring_data is not None else authoring_contract.build_authoring_contract()
    reg_digest = authoring_contract.authoring_contract_digest(base_data)
    layer1 = build_layer_1_universal_contract(base_data)
    layer2 = build_layer_2_store_brief(options, scope=scope, lang=lang)

    canonical_body = {
        "contract_schema_version": CONTRACT_SCHEMA_VERSION,
        "compiler_version": COMPILER_VERSION,
        "standard_version": base_data["standard_version"],
        "engine_compatibility_id": base_data["engine_compatibility_id"],
        "registry_digest": reg_digest,
        "layer_1_universal_contract": layer1,
        "layer_2_store_brief": layer2,
    }
    serialized = json.dumps(canonical_body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    contract_digest_full = hashlib.sha256(serialized).hexdigest()

    contract = {
        **canonical_body,
        "canonical_contract_digest": contract_digest_full,
        "canonical_contract_digest_short": contract_digest_full[:16],
        "registry_digest_short": reg_digest[:16],
        "provenance": {
            "source_commit": _resolve_source_commit(),
            "derived_from_live_registries": True,
        },
    }
    validation = validate_instruction_contract(
        contract,
        expected_registry_digest=expected_registry_digest,
        expected_standard_version=expected_standard_version,
        expected_contract_schema_version=expected_contract_schema_version,
    )
    contract["validation"] = validation
    return contract


def _provider_adapter_header(provider: str, *, lang: str) -> str:
    """Thin model-specific launch wrapper that NEVER alters Layer 1/Layer 2 requirements."""
    p = (provider or "universal").strip().lower()
    if p not in SUPPORTED_PROVIDERS:
        p = "universal"
    if lang == "en":
        adapters = {
            "universal": "Execution Adapter (`universal`): Follow every MUST / MUST NOT requirement ID verbatim. Deliver the complete downloadable ZIP plus VALIDATION_REPORT.md and SHA-256.",
            "gemini": "Execution Adapter (`gemini`): Read the entire contract before generating files. Use tool/file execution to build, reopen, inspect, and SHA-256 verify the complete ZIP archive without skipping any required page or marking unexecuted checks PASS.",
            "chatgpt": "Execution Adapter (`chatgpt`): Use Code Interpreter / file creation to assemble the complete UTF-8 ZIP archive, validate HTML/CSS/asset existence programmatically, and output the downloadable ZIP plus VALIDATION_REPORT.md.",
            "claude": "Execution Adapter (`claude`): Treat this document as a binding engineering specification. Produce all required HTML pages, assets/style.css, and local raster assets in one complete verified ZIP archive; do not summarize or stop at a partial prototype.",
            "developer": "Execution Adapter (`developer`): Implement the storefront package in your local build tree strictly obeying all Requirement IDs, CSS value grammars, and R4 limits, then verify via RastiSi HTML Importer preflight.",
        }
        return adapters[p]
    adapters_fa = {
        "universal": "آداپتور اجرا (`universal`): تمام شناسه‌های الزام MUST / MUST NOT را عیناً اجرا کنید و بسته کامل ZIP به همراه `VALIDATION_REPORT.md` و SHA-256 تحویل دهید.",
        "gemini": "آداپتور اجرا (`gemini`): پیش از تولید هر فایل، کل قرارداد را کامل بخوانید، بسته ZIP کامل را بسازید، دوباره بازخوانی کنید، SHA-256 بگیرید و هیچ آزمون اجرا‌نشده‌ای را `PASS` اعلام نکنید.",
        "chatgpt": "آداپتور اجرا (`chatgpt`): با استفاده از ابزار ساخت فایل، آرشیو ZIP کامل با کدگذاری UTF-8 بسازید، وجود همه فایل‌ها و لینک‌ها را با کد بررسی کنید و لینک دانلود ZIP و `VALIDATION_REPORT.md` را تحویل دهید.",
        "claude": "آداپتور اجرا (`claude`): این سند را قرارداد فنی الزام‌آور تلقی کنید، تمام صفحات و `assets/style.css` و تصاویر محلی را کامل در یک ZIP تأییدشده بسازید و روی نمونه اولیه متوقف نشوید.",
        "developer": "آداپتور اجرا (`developer`): بسته قالب را دقیقاً مطابق تمام شناسه‌های الزام، دستور زبان CSS و سقف‌های R4 پیاده‌سازی کنید و با Preflight Importer راستی‌سی اعتبارسنجی نمایید.",
    }
    return adapters_fa[p]


def render_instruction_from_contract(
    contract: dict[str, Any],
    *,
    lang: str = "fa",
    provider: str = "universal",
) -> str:
    """Deterministically render Layer 3 (FA or EN) from the exact same canonical contract."""
    is_en = str(lang or "fa").strip().lower() == "en"
    norm_provider = str(provider or "universal").strip().lower()
    if norm_provider not in SUPPORTED_PROVIDERS:
        norm_provider = "universal"

    l1 = contract["layer_1_universal_contract"]
    l2 = contract["layer_2_store_brief"]
    val = contract["validation"]
    lim = l1["package_limits"]
    biz = l2["business_identity"]
    ds = l2["design_system"]
    sh = l2["shared_regions"]
    comm = l2["commercial_and_bindings"]

    palette_str = ", ".join(f"`--{k}: {v}`" for k, v in ds["palette"].items())
    pages_rows_en = "\n".join(
        f"| `{p['exact_html_filename']}` | `{p['canonical_route']}` | `{p['role']}` | {'; '.join(p['required_sections_en'])} |"
        for p in l2["page_inventory"]
    )
    pages_rows_fa = "\n".join(
        f"| `{p['exact_html_filename']}` | `{p['canonical_route']}` | `{p['role']}` | {'، '.join(p['required_sections_fa'])} |"
        for p in l2["page_inventory"]
    )
    sys_pages_list = ", ".join(f"{p['role']} ({p['route']})" for p in l1["platform_operated_pages"])
    direct_binding_rows = "\n".join(
        f"| `{b['binding_id']}` | `{b['readiness']}` | `{', '.join(b['allowed_composition_nodes'])}` | {'Yes' if b['requires_product_slot'] else 'No'} |"
        for b in l1["data_bindings"]["direct_composition_node_bindings"]
    )
    direct_binding_rows_fa = "\n".join(
        f"| `{b['binding_id']}` | `{b['readiness']}` | `{', '.join(b['allowed_composition_nodes'])}` | {'بله' if b['requires_product_slot'] else 'خیر'} |"
        for b in l1["data_bindings"]["direct_composition_node_bindings"]
    )
    reg_only_ids = ", ".join(f"`{b['binding_id']}`" for b in l1["data_bindings"]["registry_only_runtime_bindings"])
    req_rows_en = "\n".join(
        f"- **`{r['id']}` [{r['rfc_level']}]** (`{r['capability_status']}`): {r['normative_statement_en']}"
        for r in l1["requirement_registry"]
    )
    req_rows_fa = "\n".join(
        f"- **`{r['id']}` [{r['rfc_level']}]** (`{r['capability_status']}`): {r['normative_statement_fa']}"
        for r in l1["requirement_registry"]
    )
    asset_rows_en = "\n".join(
        f"| `{a['relative_path']}` | `{a['format']}` | `{a['target_page']}` | `{a['aspect_ratio']}` | {'Required' if a['required'] else 'Optional'} | {a['purpose_en']} |"
        for a in l2["asset_manifest"]
    )
    asset_rows_fa = "\n".join(
        f"| `{a['relative_path']}` | `{a['format']}` | `{a['target_page']}` | `{a['aspect_ratio']}` | {'الزامی' if a['required'] else 'اختیاری'} | {a['purpose_fa']} |"
        for a in l2["asset_manifest"]
    )
    css_list = ", ".join(row["css_property"] for row in l1["css_and_layout"]["css_value_matrix"])
    commercial_list = ", ".join(l1["elements_and_markers"]["data_r4_element_values"])
    gap_lines_en = "\n".join(
        f"- **`{g['gap_id']}`** (`{g['category']}`): {g['summary_en']} -> *Supported alternative:* {g['supported_alternative']}"
        for g in l1["platform_contract_gaps"]
    )
    gap_lines_fa = "\n".join(
        f"- **`{g['gap_id']}`** (`{g['category']}`): {g['summary_fa']} ← *جایگزین پشتیبانی‌شده:* {g['supported_alternative']}"
        for g in l1["platform_contract_gaps"]
    )
    diag_lines_en = "\n".join(
        f"- **[{d['severity']}] `{d['code']}`** (`{d['requirement_id']}` @ `{d['location']}`): {d['reason_en']} Fix: {d['suggested_correction_en']}"
        for d in val["diagnostics"]
    ) or "- None (all pre-export validation checks passed)."
    diag_lines_fa = "\n".join(
        f"- **[{d['severity']}] `{d['code']}`** (`{d['requirement_id']}` @ `{d['location']}`): {d['reason_fa']} اصلاح: {d['suggested_correction_fa']}"
        for d in val["diagnostics"]
    ) or "- موردی یافت نشد (تمام بررسی‌های پیش از خروجی موفق بودند)."

    # The structured appendix gives either renderer the identical normative
    # inventory, value-level capabilities and requirement acceptance criteria.
    technical_contract = {
        key: value for key, value in contract.items() if key != "provenance"
    }
    technical_json = json.dumps(technical_contract, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    technical_json = technical_json.replace(chr(96), chr(92) + "u0060")

    adapter_banner = _provider_adapter_header(norm_provider, lang="en" if is_en else "fa")
    is_master = l2["scope"] == "platform"

    if is_en:
        scope_note = (
            "Target environment: **Master Studio (Public Reusable Template)** — MUST remain 100% portable with zero hardcoded store-specific IDs (`SCOPE-001`)."
            if is_master
            else "Target environment: **Customer Studio (Private Storefront Design)** — imported privately into the authorized store (`SCOPE-001`)."
        )
        optional_lines = [
            line for line in [
                f"- **Business Description:** {biz['business_description']}" if biz["business_description"] else "",
                f"- **Target Audience:** {biz['target_audience']}" if biz["target_audience"] else "",
                f"- **Store Identity & Advantages:** {biz['store_identity']}" if biz["store_identity"] else "",
                f"- **Visual References:** {biz['visual_references']}" if biz["visual_references"] else "",
                f"- **Page-Specific Requirements:** {comm['page_requirements']}" if comm["page_requirements"] else "",
                f"- **Mobile Navigation:** {sh['mobile_navigation']}" if sh["mobile_navigation"] else "",
                f"- **Category & Brand Presentation:** {comm['category_brand_presentation']}" if comm["category_brand_presentation"] else "",
                f"- **Promotional Banners:** {comm['promotional_banners']}" if comm["promotional_banners"] else "",
                f"- **Data-Binding Expectations:** {comm['data_binding_expectations']}" if comm["data_binding_expectations"] else "",
                f"- **Special Restrictions:** {l2['special_restrictions']}" if l2["special_restrictions"] else "",
                f"- **Additional Instructions:** {l2['additional_instructions']}" if l2["additional_instructions"] else "",
            ] if line
        ]
        opt_block = ("\n" + "\n".join(optional_lines)) if optional_lines else ""
        return f"""# RastiSi Storefront Template Technical Design Instruction (Deterministic Contract v{contract['contract_schema_version']})
- **Standard Version:** `{contract['standard_version']}`
- **Engine Compatibility:** `{contract['engine_compatibility_id']}`
- **Registry Digest (SHA-256):** `{contract['registry_digest_short']}`
- **Canonical Contract Digest (SHA-256):** `{contract['canonical_contract_digest_short']}`
- **Pre-Export Validation Status:** `{val['status']}` (`{len(l1['requirement_registry'])}` requirements)
- **Provider Profile:** `{norm_provider}`
- {scope_note}

> {adapter_banner}

## 1. Layer 2 — Store-Specific Design Brief
- **Template Name:** {biz['template_name']}
- **Industry:** {biz['industry']}
- **Design Style:** {biz['style']}
- **Storefront document settings:** `<html lang="{biz.get('store_locale', biz.get('lang'))}" dir="{biz['direction']}">` (`{biz['direction'].upper()}`)
- **Semantic Color Palette (`:root`):** {palette_str} (min contrast `{ds['contrast_minimum']}`)
- **Color Preferences:** {ds['color_preferences']}
- **Typography Preferences:** {ds['typography_preferences']}
- **Shared Header (`<header>` -> `shared_header`):** {sh['header_requirements']}
- **Shared Footer (`<footer>` -> `shared_footer`):** {sh['footer_requirements']}
- **Navigation Structure (`<nav>`):** {sh['navigation_structure']}
- **Homepage Sections:** {comm['homepage_sections']}
- **Product Card Requirements:** {comm['product_card_requirements']}
- **Product Detail Requirements:** {comm['product_detail_requirements']}
- **Media Requirements:** {l2['media_requirements']}
- **Responsive Requirements:** {l2['responsive_requirements']}{opt_block}

### Exact Required Page Inventory (`PAGE-001`, `PAGE-002` — Total: {l2['page_count']} HTML files)
| Exact HTML Filename | Canonical Route | Page Role | Required Sections |
|---|---|---|---|
{pages_rows_en}

> **Strict Route Rule:** Every canonical route MUST have exactly one HTML file at the package-relative path in the inventory. Do **NOT** create duplicate `*/index.html` variants (such as `about/index.html` alongside `about.html`) and do **NOT** invent unrequested pages.

## 2. Platform-Supplied Operational Pages (`PAGE-003` — Do NOT Rebuild Ecommerce Backend)
RastiSi automatically supplies and secures these operational & legal routes inheriting your Global Design System:
`{sys_pages_list}`.
Mandatory checkout components if customized: `{', '.join(l1['mandatory_checkout_components'])}`.
Do **NOT** build a separate ecommerce backend, cart JS logic, checkout API, or payment gateway.

## 3. Layer 1 — Immutable Universal Platform Contract & Hard Limits (`ZIP-001`, `LAYOUT-002`)
- Deliver a UTF-8 `.zip` archive with `index.html` at root and CSS in external `assets/style.css` (`<link rel="stylesheet" href="assets/style.css">`; inline `<style>` is skipped by the importer).
- Allowed local raster media: `{', '.join(l1['allowed_raster_media'])}` with valid binary headers and relative paths.
- Hard Compiler & R4 Limits (derived from live source):
  - Max HTML file: `{lim['max_html_bytes']}` bytes (`{lim['max_html_bytes'] // (1024 * 1024)} MB`) | Max ZIP / decompressed: `{lim['max_archive_bytes']}` bytes (`{lim['max_archive_bytes'] // (1024 * 1024)} MB`, ratio <= `{lim['max_compression_ratio']}x`)
  - Max files: `{lim['max_archive_files']}` | Max HTML pages: `{lim['max_html_pages']}` | Max per asset: `{lim['max_asset_bytes']}` bytes | Max total assets: `{lim['max_total_assets_bytes']}` bytes
  - Max source nodes/page: `{lim['max_html_nodes_per_page']}` | Max package source nodes: `{lim['max_package_source_nodes']}` | Max HTML depth: `{lim['max_html_depth']}`
  - **Container Nesting Rule (`LAYOUT-002`):** Keep HTML container nesting `<= 6` levels (each nested container adds 2 native R4 levels: container + cell; depth 7 overflows `native_max_depth = {lim['native_max_depth']}`).
  - Max compiled R4 nodes: `{lim['native_max_nodes']}` | Max native depth: `{lim['native_max_depth']}` | Max native JSON: `{lim['native_max_bytes']}` bytes.

## 4. Exact Supported HTML Markers, Elements & Data Bindings (`ELEM-001`, `BIND-001`, `SLOT-001`)
- Shared regions: `<header>` -> `shared_header`, `<footer>` -> `shared_footer`.
- Portable product slot container: `<article class="product-card" data-product-slot="0">` (increment unique sequential index `0, 1, 2...`; planned slots: `{comm['product_slots_count']}`).
- Allowed `data-r4-element` values (`{len(l1['elements_and_markers']['data_r4_element_values'])}`): `{commercial_list}`.
- Allowed repeating catalog sources (`catalog_grid`, `related_products`): `data-r4-source="{'|'.join(l1['elements_and_markers']['catalog_grid_sources'])}"`, `data-r4-limit="1..24"`.
- Allowed icons: `data-r4-icon="<RS-xxxx>"` (also supports `data-icon` / `data-lucide`) referencing 335 Premium V3 icons. Never use raw inline SVG as UI controls.

### 12 Verified Composition-Node Data Bindings
| Binding ID | Readiness | Allowed Composition Nodes | Requires `data-product-slot` |
|---|---|---|---|
{direct_binding_rows}

- **Registry-only / runtime-only bindings (NOT direct node bindings):** {reg_only_ids}. Do NOT fabricate node bindings for these.
- **Safe Formatters:** `{', '.join(l1['data_bindings']['safe_formatters'])}`.

## 5. Value-Level CSS & Responsive Layout Contract (`CSS-001`, `LAYOUT-001`)
- Define `:root` semantic tokens: `--primary`, `--secondary`, `--accent`, `--background`, `--surface`, `--text`, `--muted`, `--success`, `--warning`, `--error` (WCAG AA contrast >= `4.5:1`).
- Approved font stacks: `{', '.join(l1['global_design_system']['typography_fonts'].keys())}`.
- Supported CSS properties (`{l1['css_and_layout']['supported_properties_count']}`): `{css_list}`.
- Responsive media queries: `{l1['css_and_layout']['media_query_syntax']}` | Visual test viewports: `1440, 1200, 1024, 768, 390, 360px`.
- **Critical Value-Level Prohibitions:**
  - `margin-left: auto`, `margin-right: auto`, and `margin: 0 auto` are **UNSUPPORTED** (numeric `px`/`rem` in `-256px..256px` only; center with parent `display: flex; justify-content: center;`).
  - Universal selector `*` with `margin`/`padding`/typography resets is **UNSUPPORTED** (only `* {{ box-sizing: border-box; }}` is ignored; apply resets to `body` or classes).
  - `border-top-*`, `border-left-*`, `border-right-*` are **UNSUPPORTED** (use all-sides `border-*` or `border-bottom-*` only).
  - `::before`/`::after`, `@keyframes`, `position: fixed/sticky`, `calc()/clamp()/min()/max()`, remote `@import`/`@font-face`, and `subgrid` are **UNSUPPORTED**.
  - Do NOT apply container flex/grid props (`align-items`, `justify-content`, `gap`) to leaf `button` or `text` elements.
  - `box-shadow`: single outer shadow (`0 4px 20px rgba(28, 25, 23, 0.05)`) or `none` only.

## 6. Explicit Local Asset Manifest (`ASSET-001`)
| Relative Path | Format | Target Page | Aspect Ratio | Status | Purpose |
|---|---|---|---|---|---|
{asset_rows_en}

## 7. Normative Requirement Registry (Stable IDs)
{req_rows_en}

## 8. Known Platform Contract Gaps & Fidelity Limitations
{gap_lines_en}

## 9. Pre-Export Validator Diagnostics & Acceptance Rules (`SEC-001`, `IMPORT-001`, `STUDIO-001`, `TEST-001`)
- **Validation Status:** `{val['status']}` | **Checks:** `{json.dumps(val['checks_summary'])}`
{diag_lines_en}
- **Strictly Forbidden (`SEC-001`):** `<script>`, `.js`/`.mjs`/`.cjs`, `on*` handlers, `javascript:` URLs, `<iframe>`, `<object>`, `<embed>`, Django template syntax (`{{{{ }}}}`, `{{% %}}`, `{{# #}}`), hardcoded credentials, or custom payment endpoints.
- **Permitted Status Vocabulary:** `{', '.join(l1['status_vocabulary'])}`. Never mark unexecuted Importer, Runtime, or Studio checks as `PASS`; report `UNVERIFIED` honestly.
- **Mandatory Delivery:** Deliver a complete downloadable HTML/ZIP package encoded in UTF-8, with `VALIDATION_REPORT.md` and a SHA-256 checksum, and do NOT provide only code snippets.
- **Asset Use:** Use only original or properly licensed raster media. Never embed UI controls, prices, or product text in images.

## 10. Canonical Technical Contract

```json
{technical_json}
```
"""

    scope_note_fa = (
        "مقصد این قالب **Master Studio (قالب عمومی قابل انتشار در گالری)** است؛ بنابراین قالب باید ۱۰۰٪ قابل حمل (Portable) باشد و هیچ شناسه محصول یا داده خصوصی فروشگاه مرجع را هاردکد نکند (`SCOPE-001`)."
        if is_master
        else "مقصد این قالب **Customer Studio (قالب اختصاصی فروشگاه)** است؛ قالب به‌صورت خصوصی در همان فروشگاه وارد و ذخیره می‌شود و به داده‌های مجاز همان فروشگاه متصل می‌گردد (`SCOPE-001`)."
    )
    optional_lines_fa = [
        line for line in [
            f"- **معرفی کسب‌وکار:** {biz['business_description']}" if biz["business_description"] else "",
            f"- **مخاطب هدف:** {biz['target_audience']}" if biz["target_audience"] else "",
            f"- **هویت و مزیت‌های فروشگاه:** {biz['store_identity']}" if biz["store_identity"] else "",
            f"- **مراجع بصری و نکات طراحی:** {biz['visual_references']}" if biz["visual_references"] else "",
            f"- **نیازمندی‌های اختصاصی صفحات:** {comm['page_requirements']}" if comm["page_requirements"] else "",
            f"- **ناوبری موبایل:** {sh['mobile_navigation']}" if sh["mobile_navigation"] else "",
            f"- **نمایش دسته‌بندی‌ها و برندها:** {comm['category_brand_presentation']}" if comm["category_brand_presentation"] else "",
            f"- **بنرها و پیشنهادهای تبلیغاتی:** {comm['promotional_banners']}" if comm["promotional_banners"] else "",
            f"- **انتظارات اتصال داده (Data Binding):** {comm['data_binding_expectations']}" if comm["data_binding_expectations"] else "",
            f"- **محدودیت‌های ویژه:** {l2['special_restrictions']}" if l2["special_restrictions"] else "",
            f"- **دستورالعمل‌های تکمیلی:** {l2['additional_instructions']}" if l2["additional_instructions"] else "",
        ] if line
    ]
    opt_block_fa = ("\n" + "\n".join(optional_lines_fa)) if optional_lines_fa else ""
    return f"""# دستورالعمل فنی ساخت قالب فروشگاهی راستی‌سی (کامپایلر قرارداد قطعی v{contract['contract_schema_version']})
- **نسخه استاندارد:** `{contract['standard_version']}`
- **شناسه سازگاری موتور:** `{contract['engine_compatibility_id']}`
- **امضای زنده رجیستری (SHA-256):** `{contract['registry_digest_short']}`
- **امضای قرارداد کانونیکال (SHA-256):** `{contract['canonical_contract_digest_short']}`
- **وضعیت اعتبارسنجی پیش از خروجی:** `{val['status']}` (`{len(l1['requirement_registry'])}` الزام ثبت‌شده)
- **پروفایل مدل / آداپتور:** `{norm_provider}`
- {scope_note_fa}

> {adapter_banner}

## ۱. لایه ۲ — شرح طراحی اختصاصی فروشگاه
- **نام قالب:** {biz['template_name']}
- **صنف / حوزه کسب‌وکار:** {biz['industry']}
- **سبک طراحی:** {biz['style']}
- **زبان و جهت فروشگاه:** `<html lang="{biz.get('store_locale', biz.get('lang'))}" dir="{biz['direction']}">` (`{biz['direction'].upper()}`)
- **پالت رنگ معنایی (`:root`):** {palette_str} (کنتراست حداقل `{ds['contrast_minimum']}`)
- **ترجیحات رنگ:** {ds['color_preferences']}
- **ترجیحات تایپوگرافی:** {ds['typography_preferences']}
- **سربرگ مشترک (`<header>` ← `shared_header`):** {sh['header_requirements']}
- **پاورقی مشترک (`<footer>` ← `shared_footer`):** {sh['footer_requirements']}
- **ساختار ناوبری (`<nav>`):** {sh['navigation_structure']}
- **بخش‌های صفحه اصلی:** {comm['homepage_sections']}
- **طراحی کارت محصول:** {comm['product_card_requirements']}
- **طراحی صفحه جزئیات محصول:** {comm['product_detail_requirements']}
- **الزامات رسانه و تصاویر:** {l2['media_requirements']}
- **الزامات واکنش‌گرایی:** {l2['responsive_requirements']}{opt_block_fa}

### فهرست دقیق صفحات الزامی (`PAGE-001`، `PAGE-002` — مجموعاً {l2['page_count']} فایل HTML)
| نام دقیق فایل HTML | مسیر کانونیکال | نقش صفحه | بخش‌های الزامی |
|---|---|---|---|
{pages_rows_fa}

> **قانون قطعی مسیرها:** هر مسیر کانونیکال باید دقیقاً یک فایل HTML در مسیر نسبی تعیین‌شده در فهرست داشته باشد. از ساخت نسخه‌های تکراری `*/index.html` (مانند `about/index.html` در کنار `about.html`) و اختراع صفحات ناخواسته اکیداً خودداری کنید.

## ۲. صفحات عملیاتی تأمین‌شده توسط پلتفرم (`PAGE-003` — ساخت بک‌اند فروشگاهی ممنوع است)
پلتفرم راستی‌سی صفحات عملیاتی و حقوقی زیر را به‌صورت خودکار و امن با ارث‌بری از Global Design System تأمین می‌کند:
`{sys_pages_list}`
اجزای الزامی تسویه‌حساب در صورت سفارشی‌سازی: `{', '.join(l1['mandatory_checkout_components'])}`.
**ممنوعیت صریح:** هیچ بک‌اند فروشگاهی جداگانه، سبد خرید جاوااسکریپتی، پرداخت سفارشی یا API خارجی نسازید.

## ۳. لایه ۱ — قرارداد عمومی تغییرناپذیر پلتفرم و سقف‌های قطعی (`ZIP-001`، `LAYOUT-002`)
- خروجی را به‌صورت یک بسته `.zip` با کدگذاری `UTF-8`، فایل `index.html` در ریشه و فایل CSS مستقل `assets/style.css` (`<link rel="stylesheet" href="assets/style.css">`) تحویل دهید (`<style>` داخلی توسط Importer نادیده گرفته می‌شود).
- فرمت‌های مجاز تصاویر محلی: `{', '.join(l1['allowed_raster_media'])}` با هدر باینری معتبر و مسیر نسبی.
- سقف‌های قطعی کامپایلر و موتور R4 (استخراج‌شده از سورس زنده):
  - حجم HTML ≤ `{lim['max_html_bytes']}` بایت (`{lim['max_html_bytes'] // (1024 * 1024)} MB`) | حجم ZIP و بازشده ≤ `{lim['max_archive_bytes']}` بایت (`{lim['max_archive_bytes'] // (1024 * 1024)} MB`، نسبت ≤ `{lim['max_compression_ratio']}x`)
  - تعداد فایل‌ها ≤ `{lim['max_archive_files']}` | صفحات HTML ≤ `{lim['max_html_pages']}` | هر تصویر ≤ `{lim['max_asset_bytes']}` بایت | کل تصاویر ≤ `{lim['max_total_assets_bytes']}` بایت
  - گره‌های منبع هر صفحه ≤ `{lim['max_html_nodes_per_page']}` | کل بسته ≤ `{lim['max_package_source_nodes']}` | عمق HTML ≤ `{lim['max_html_depth']}`
  - **قانون تودرتویی کانتینرها (`LAYOUT-002`):** تودرتویی کانتینرهای HTML را حداکثر `≤ 6` سطح نگه دارید (هر کانتینر تودرتو ۲ سطح بومی R4 ایجاد می‌کند؛ عمق ۷ باعث نقض سقف `native_max_depth = {lim['native_max_depth']}` می‌شود).
  - سقف سند بومی R4: حداکثر `{lim['native_max_nodes']}` گره، عمق `{lim['native_max_depth']}`، حجم `{lim['native_max_bytes']}` بایت.

## ۴. قرارداد دقیق نشانگرهای HTML، عناصر و اتصال داده (`ELEM-001`، `BIND-001`، `SLOT-001`)
- بخش‌های مشترک: `<header>` ← `shared_header` و `<footer>` ← `shared_footer`.
- کارت محصول قابل حمل: `<article class="product-card" data-product-slot="0">` (شماره‌گذاری یکتا و متوالی `0, 1, 2...`؛ تعداد جایگاه برنامه‌ریزی‌شده: `{comm['product_slots_count']}`).
- مقادیر معتبر `data-r4-element` (`{len(l1['elements_and_markers']['data_r4_element_values'])}`): `{commercial_list}`.
- منابع مجاز شبکه محصولات (`catalog_grid`، `related_products`): `data-r4-source="{'|'.join(l1['elements_and_markers']['catalog_grid_sources'])}"` و `data-r4-limit="1..24"`.
- آیکون‌های مجاز: `data-r4-icon="<RS-xxxx>"` (همچنین `data-icon` و `data-lucide`) از ۳۳۵ آیکون Premium V3. استفاده از SVG خام به‌جای کنترل‌های رابط کاربری ممنوع است.

### ۱۲ اتصال داده با نگاشت مستقیم تاییدشده به Composition Node
| شناسه اتصال | آمادگی | گره‌های بومی مجاز | نیازمند `data-product-slot` |
|---|---|---|---|
{direct_binding_rows_fa}

- **اتصال‌های صرفاً سطح رجیستری/Runtime (فاقد نگاشت مستقیم به گره):** {reg_only_ids}. برای این موارد اتصال گره‌ای جعلی نسازید.
- **فرمت‌دهنده‌های امن:** `{', '.join(l1['data_bindings']['safe_formatters'])}`.

## ۵. قرارداد دقیق مقداری CSS و چیدمان واکنش‌گرا (`CSS-001`، `LAYOUT-001`)
- متغیرهای معنایی `:root`: `--primary`, `--secondary`, `--accent`, `--background`, `--surface`, `--text`, `--muted`, `--success`, `--warning`, `--error` (کنتراست حداقل `4.5:1`).
- فونت‌های مجاز: `{', '.join(l1['global_design_system']['typography_fonts'].keys())}`.
- ویژگی‌های CSS پشتیبانی‌شده (`{l1['css_and_layout']['supported_properties_count']}`): `{css_list}`.
- مدیاکوئری‌های واکنش‌گرا: `{l1['css_and_layout']['media_query_syntax']}` | عرض‌های آزمون بصری: `1440, 1200, 1024, 768, 390, 360px`.
- **ممنوعیت‌های حیاتی در سطح مقدار CSS:**
  - مقادیر `margin-left: auto`، `margin-right: auto` و `margin: 0 auto` **پشتیبانی نمی‌شوند** (فقط مقادیر عددی `px`/`rem` در بازه `-256px..256px` مجازند؛ برای وسط‌چین کردن از `display: flex; justify-content: center;` روی والد استفاده کنید).
  - انتخابگر عمومی `*` برای `margin`/`padding`/فونت **پشتیبانی نمی‌شود** (فقط `* {{ box-sizing: border-box; }}` نادیده گرفته می‌شود؛ ریست را روی `body` یا کلاس‌ها بنویسید).
  - ویژگی‌های `border-top-*`، `border-left-*` و `border-right-*` **پشتیبانی نمی‌شوند** (فقط `border-*` چهارطرفه یا `border-bottom-*`).
  - ویژگی‌های `::before`/`::after`، `@keyframes`، `position: fixed/sticky`، `calc()/clamp()/min()/max()`، `@import`/`@font-face` خارجی و `subgrid` **پشتیبانی نمی‌شوند**.
  - ویژگی‌های کانتینری (`align-items`, `justify-content`, `gap`) را روی عناصر برگی `button` و `text` قرار ندهید.
  - سایه (`box-shadow`): فقط یک سایه بیرونی استاندارد (مانند `0 4px 20px rgba(28, 25, 23, 0.05)`) یا `none`.

## ۶. مانیفست دقیق فایل‌های رسانه محلی (`ASSET-001`)
| مسیر نسبی | فرمت | صفحه هدف | نسبت ابعاد | وضعیت | کاربرد |
|---|---|---|---|---|---|
{asset_rows_fa}

## ۷. رجیستری الزامات هنجاری (شناسه‌های پایدار)
{req_rows_fa}

## ۸. شکاف‌های شناخته‌شده قرارداد و محدودیت‌های وفاداری
{gap_lines_fa}

## ۹. گزارش اعتبارسنجی پیش از خروجی و قوانین پذیرش (`SEC-001`، `IMPORT-001`، `STUDIO-001`، `TEST-001`)
- **وضعیت اعتبارسنجی:** `{val['status']}` | **نتیجه دسته‌ها:** `{json.dumps(val['checks_summary'], ensure_ascii=False)}`
{diag_lines_fa}
- **ممنوعیت مطلق (`SEC-001`):** `<script>`، فایل‌های `.js`/`.mjs`/`.cjs`، رویدادهای `on*`، لینک‌های `javascript:`، `<iframe>`، `<object>`، `<embed>`، سینتکس قالب جنگو (`{{{{ }}}}`, `{{% %}}`, `{{# #}}`)، کلیدهای محرمانه و منطق پرداخت سفارشی.
- **وضعیت‌های مجاز گزارش:** `{', '.join(l1['status_vocabulary'])}`. هیچ آزمون اجرا‌نشده‌ای (Importer، Runtime یا Studio) را `PASS` اعلام نکنید؛ `UNVERIFIED` گزارش دهید.
- **تحویل الزامی:** بسته کامل و قابل دانلود `.zip` با کدگذاری UTF-8، فایل `VALIDATION_REPORT.md` و هش SHA-256. ارائه صرفاً تکه‌کد کافی نیست.
- **رسانه‌ها:** فقط تصاویر تولیدشده برای پروژه یا دارای لایسنس معتبر استفاده شوند. قراردادن کنترل‌های رابط، قیمت یا متن کالا درون فایل تصویر ممنوع است.

## ۱۰. قرارداد فنی کانونیکال

```json
{technical_json}
```
"""


def build_review_summary(contract: dict[str, Any]) -> dict[str, Any]:
    """Structured review summary for the Step 5 Final Review UI in Instruction Builder."""
    l1 = contract["layer_1_universal_contract"]
    l2 = contract["layer_2_store_brief"]
    val = contract["validation"]
    identity = l2["business_identity"]
    return {
        "scope": l2["scope"],
        "store_locale": identity.get("store_locale", identity.get("lang")),
        "direction": identity["direction"],
        "contract_schema_version": contract["contract_schema_version"],
        "standard_version": contract["standard_version"],
        "engine_compatibility_id": contract["engine_compatibility_id"],
        "registry_digest": contract["registry_digest_short"],
        "contract_digest": contract["canonical_contract_digest_short"],
        "source_commit": contract["provenance"]["source_commit"],
        "validation_status": val["status"],
        "validation_valid": val["valid"],
        "checks_summary": val["checks_summary"],
        "counts_by_severity": val["counts_by_severity"],
        "diagnostics": val["diagnostics"],
        "requirement_count": len(l1["requirement_registry"]),
        "requirement_ids": [r["id"] for r in l1["requirement_registry"]],
        "pages": [
            {
                "filename": p["exact_html_filename"],
                "route": p["canonical_route"],
                "role": p["role"],
                "name_fa": p["name_fa"],
                "name_en": p["name_en"],
            }
            for p in l2["page_inventory"]
        ],
        "design_system": l2["design_system"],
        "shared_regions": l2["shared_regions"],
        "commercial_summary": {
            "product_slots_count": l2["commercial_and_bindings"]["product_slots_count"],
            "direct_bindings_count": len(l1["data_bindings"]["direct_composition_node_bindings"]),
            "registry_only_bindings_count": len(l1["data_bindings"]["registry_only_runtime_bindings"]),
            "native_element_types_count": l1["elements_and_markers"]["native_element_types_count"],
            "commercial_components_count": l1["elements_and_markers"]["commercial_components_count"],
        },
        "css_summary": {
            "supported_properties_count": l1["css_and_layout"]["supported_properties_count"],
            "unsupported_features_count": len(l1["css_and_layout"]["unsupported_css_features"]),
            "breakpoints": l1["css_and_layout"]["breakpoints"],
            "max_container_nesting": l1["css_and_layout"]["max_recommended_html_container_nesting"],
        },
        "assets_count": len(l2["asset_manifest"]),
        "assets": [
            {
                "path": a["relative_path"],
                "format": a["format"],
                "target_page": a["target_page"],
                "required": a["required"],
            }
            for a in l2["asset_manifest"]
        ],
        "limits": l1["package_limits"],
        "platform_gaps_count": len(l1["platform_contract_gaps"]),
        "defaults_applied": l2["defaults_applied"],
    }
