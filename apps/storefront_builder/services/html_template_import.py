"""Convert a bounded HTML/CSS/ZIP package into native, editable R4 composition.

This is a deterministic compiler, not an HTML iframe wrapper. It keeps only
understood structure and style, normalizes redundant wrappers into native R4
trees, imports local raster assets into the target Store, preserves portable
commercial binding slots, and reports unsupported source features instead of
executing or silently trusting them.
"""

from collections import Counter

import base64
import hashlib
import io
import json
import mimetypes
import posixpath
import re
import stat
import zipfile
from pathlib import PurePosixPath
from tempfile import TemporaryFile
from urllib.parse import unquote, urlsplit

from bs4 import BeautifulSoup, NavigableString, Tag

from .canonical_routes import normalize_canonical_route
from ..composition_design import font_key
from ..composition_navigation import composition_icon
from ..composition_schema import (
    HEX_COLOR,
    MAX_BYTES as NATIVE_MAX_BYTES,
    MAX_DEPTH as NATIVE_MAX_DEPTH,
    MAX_NODES as NATIVE_MAX_NODES,
    MAX_TRACKS,
    COMMERCIAL_COMPONENTS,
    PRODUCT_ELEMENTS,
    CompositionError,
    validate_composition,
)
from .v4_composition_import import _normalize_color, convert_v4_template, embedded_image_importer


MAX_HTML_BYTES = 2 * 1024 * 1024
MAX_ARCHIVE_BYTES = 24 * 1024 * 1024
MAX_DECOMPRESSED_BYTES = 24 * 1024 * 1024
MAX_COMPRESSION_RATIO = 100
MAX_ARCHIVE_FILES = 240
MAX_HTML_PAGES = 32
MAX_ASSET_BYTES = 5 * 1024 * 1024
MAX_TOTAL_ASSETS = 18 * 1024 * 1024
MAX_HTML_NODES = 220
MAX_HTML_NODES_PER_PAGE = 220
MAX_PACKAGE_SOURCE_NODES = 2400
MAX_HTML_DEPTH = 14
MAX_CSS_BYTES = 512 * 1024
MAX_CSS_RULES = 2000
MAX_CSS_SELECTORS_PER_RULE = 24
MAX_DIAGNOSTICS = 120

_SKIP_TAGS = {
    "script", "style", "noscript", "iframe", "frame", "object", "embed",
    "template", "meta", "link", "title", "head", "source", "track",
}
_CONTAINER_TAGS = {
    "div", "section", "main", "article", "aside", "nav", "ul", "ol",
    "li", "header", "footer", "form", "picture", "figure", "figcaption",
}
_TEXT_TAGS = {
    "p", "span", "strong", "b", "em", "i", "small", "label", "blockquote",
    "address", "time", "code", "pre", "summary",
}
_PRODUCT_CLASS_MAP = {
    "product-image": "product_image",
    "product-title": "product_title",
    "product-price": "product_price",
    "product-old-price": "product_old_price",
    "product-discount": "product_discount",
    "product-stock": "product_stock",
    "product-variants": "product_variants",
    "add-to-cart": "add_to_cart",
    "product-add-to-cart": "add_to_cart",
    "wishlist": "wishlist",
}
_COMMERCIAL_CLASS_MAP = {
    "store-logo": "logo",
    "site-logo": "logo",
    "brand-logo": "logo",
    "store-search": "search",
    "site-search": "search",
    "store-account": "account",
    "site-account": "account",
    "store-cart": "cart",
    "site-cart": "cart",
}
_PRODUCT_DATA_MAP = {value: value for value in PRODUCT_ELEMENTS}
_COMMERCIAL_DATA_MAP = {
    **{c: c for c in COMMERCIAL_COMPONENTS},
    "logo": "logo",
    "search": "search",
    "account": "account",
    "cart": "cart",
    "menu": "menu",
    "menu_item": "menu_item",
    "social_link": "social_link",
    "button": "button",
    "divider": "divider",
    "spacer": "spacer",
    "shape": "shape",
    "frame": "frame",
    "group": "group",
    "section": "section",
}
_COLOR_PROPERTIES = {
    "color": "color",
    "background-color": "backgroundColor",
    "border-color": "borderColor",
    "border-bottom-color": "borderBottomColor",
}
_STYLE_PROPERTIES = {
    "font-size": "fontSize",
    "font-weight": "fontWeight",
    "border-width": "borderWidth",
    "border-bottom-width": "borderBottomWidth",
    "gap": "gap",
    "row-gap": "gap",
    "column-gap": "gap",
    "align-items": "alignItems",
    "justify-content": "justifyContent",
    "flex-wrap": "flexWrap",
    "direction": "direction",
    "order": "order",
    "column-span": "colSpan",
    "row-span": "rowSpan",
    "position": "position",
    "z-index": "zIndex",
    "line-height": "lineHeight",
    "opacity": "opacity",
    "letter-spacing": "letterSpacing",
    "text-decoration": "textDecoration",
    "text-align": "textAlign",
    "border-style": "borderStyle",
    "border-bottom-style": "borderBottomStyle",
    "overflow": "overflow",
    "white-space": "whiteSpace",
    "object-fit": "objectFit",
    "aspect-ratio": "aspectRatio",
    "left": "x",
    "top": "y",
}
_EDGE_SINGLE_PROPERTIES = {
    "padding-top": "paddingTop",
    "padding-right": "paddingRight",
    "padding-bottom": "paddingBottom",
    "padding-left": "paddingLeft",
    "margin-top": "marginTop",
    "margin-right": "marginRight",
    "margin-bottom": "marginBottom",
    "margin-left": "marginLeft",
    "border-top-left-radius": "borderRadiusTL",
    "border-top-right-radius": "borderRadiusTR",
    "border-bottom-right-radius": "borderRadiusBR",
    "border-bottom-left-radius": "borderRadiusBL",
}
_LENGTH_PROPERTIES = {
    "font-size", "gap", "row-gap", "column-gap", "border-width",
    "border-bottom-width", "letter-spacing", "left", "top",
    *_EDGE_SINGLE_PROPERTIES,
}
_INHERITED_PROPS = frozenset({"color", "font-family", "font-size", "direction", "text-align", "line-height"})

_MEDIA_QUERY = re.compile(
    r"@media\s*\(\s*(max|min)-width\s*:\s*(\d+(?:\.\d+)?)px\s*\)\s*\{([^{}]*(?:\{[^{}]*\}[^{}]*)*)\}",
    re.I | re.S,
)
_CSS_RULE = re.compile(r"([^{}]+)\{([^{}]*)\}", re.S)
_CSS_COMMENT = re.compile(r"/\*.*?\*/", re.S)
_CSS_VAR = re.compile(r"var\(\s*(--[A-Za-z0-9_-]+)\s*(?:,\s*([^)]+))?\)")
_SIMPLE_SELECTOR = re.compile(r"^(?P<tag>[A-Za-z][\w-]*)?(?P<rest>(?:[.#][\w-]+|\[[\w-]+(?:=[^\]]+)?\])*)$")
_DJANGO_TEMPLATE_SYNTAX = re.compile(r"(\{\{|\}\}|\{%|%\}|\{#|#\})")
_SHADOW_RE = re.compile(r"^(?:0|-?\d+(?:\.\d+)?px)\s+(?:0|-?\d+(?:\.\d+)?px)\s+(?:0|\d+(?:\.\d+)?px)(?:\s+(?:0|-?\d+(?:\.\d+)?px))?\s+(?:#[0-9a-fA-F]{3,8}|rgba?\([^)]+\))$")
_RESERVED_PAGE_SLUGS = {
    "account", "admin", "admin-portal", "api", "cart", "categories", "checkout",
    "collections", "journal", "media", "pages", "sms", "static",
}
_RASTER_SIGNATURES = {
    "image/png": b"\x89PNG\r\n\x1a\n",
    "image/jpeg": b"\xff\xd8",
    "image/webp": b"RIFF",
}
_EXTENSION_MIME_MAP = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}

NATIVE_ROLE_CANONICAL_SLUGS = {
    "product_listing": "/products",
    "product_detail": "/product-detail",
    "category": "/collections",
    "brand": "/brands",
    "search": "/search",
    "cart": "/cart",
    "checkout": "/checkout",
    "login": "/login",
    "account": "/account",
    "orders": "/orders",
    "wishlist": "/wishlist",
    "blog_listing": "/journal",
    "blog_article": "/journal-article",
    "not_found": "/404",
}

NATIVE_ROLE_ROUTES = {
    "cart": "/cart/",
    "checkout": "/checkout/",
    "login": "/account/login/",
    "account": "/account/",
    "orders": "/account/",
    "wishlist": "/account/wishlist/",
    "category": "/collections/",
    "brand": "/products/",
    "search": "/products/",
    "product_detail": "/products/",
    "blog_listing": "/journal/",
    "blog_article": "/journal/",
    "not_found": "/404/",
}

PAGE_ROLE_MAP = {
    "/": "home",
    "/index": "home",
    "/products": "product_listing",
    "/shop": "product_listing",
    "/product": "product_detail",
    "/product-detail": "product_detail",
    "/categories": "category",
    "/category": "category",
    "/collections": "category",
    "/collection": "category",
    "/brands": "brand",
    "/brand": "brand",
    "/search": "search",
    "/cart": "cart",
    "/checkout": "checkout",
    "/login": "login",
    "/register": "login",
    "/account": "account",
    "/orders": "orders",
    "/wishlist": "wishlist",
    "/blog": "blog_listing",
    "/journal": "blog_listing",
    "/blog-post": "blog_article",
    "/journal-article": "blog_article",
    "/article": "blog_article",
    "/about": "about",
    "/contact": "contact",
    "/terms": "terms",
    "/404": "not_found",
}

_ERROR_MESSAGES_FA = {
    "package_too_large": (
        "حجم بسته ارسالی از سقف مجاز (۲۴ مگابایت) بیشتر است.",
        "فایل‌های تصویری را فشرده کنید یا فایل‌های اضافی را از بسته ZIP حذف نمایید.",
    ),
    "invalid_zip": (
        "فایل ZIP معتبر نیست یا آسیب دیده است.",
        "بسته را دوباره با فرمت استاندارد ZIP بسازید و آپلود کنید.",
    ),
    "unsafe_archive_path": (
        "مسیر ناامن در فایل ZIP شناسایی شد.",
        "از مسیرهای نسبی مجاز بدون «..» یا «/» در ابتدای مسیر استفاده کنید.",
    ),
    "duplicate_archive_path": (
        "فایل تکراری در بسته ZIP وجود دارد.",
        "فایل‌های هم‌نام تکراری را از بسته حذف کنید.",
    ),
    "html_file_missing": (
        "هیچ فایل HTML معتبری در بسته یافت نشد.",
        "حداقل یک فایل index.html در ریشه بسته قرار دهید.",
    ),
    "html_structure_limit": (
        "تعداد یا عمق گره‌های HTML از سقف ایمن موتور بیشتر است.",
        "تعداد لایه‌های تودرتو یا عناصر یک صفحه را کاهش دهید.",
    ),
    "html_node_limit": (
        "تعداد گره‌های متنی/ساختاری صفحه از سقف مجاز فراتر رفت.",
        "بخش‌های صفحه را ساده‌سازی کنید.",
    ),
    "v4_node_limit": (
        "تعداد کل گره‌ها یا عمق درخت بومی R4 از سقف مجاز موتور فراتر رفت.",
        "تودرتویی لایه‌ها را کاهش دهید یا تعداد صفحات را محدودتر کنید.",
    ),
    "node_limit": (
        "تعداد گره‌های سند بومی R4 از سقف مجاز بیشتر است.",
        "تعداد بلوک‌ها یا صفحات را در محدوده مجاز تنظیم کنید.",
    ),
    "depth_limit": (
        "عمق تودرتویی ساختار بومی R4 از سقف مجاز بیشتر است.",
        "ساختارهای تو در تو را مسطح‌تر کنید.",
    ),
    "document_size_limit": (
        "حجم سند بومی تولیدشده از سقف مجاز بیشتر است.",
        "تعداد عناصر یا طول متن‌های تکراری را کاهش دهید.",
    ),
}


_ERROR_MESSAGES_EN = {
    "package_too_large": (
        "Uploaded package exceeds the maximum allowed archive size (24 MB).",
        "Compress local images or remove unnecessary files from the ZIP archive.",
    ),
    "invalid_zip": (
        "The uploaded ZIP archive is invalid or corrupted.",
        "Re-create a standard UTF-8 ZIP archive and upload again.",
    ),
    "unsafe_archive_path": (
        "An unsafe file path was detected inside the ZIP archive.",
        "Use relative paths without '..' or leading '/'.",
    ),
    "duplicate_archive_path": (
        "Duplicate file paths were detected inside the ZIP archive.",
        "Remove duplicate filenames before archiving.",
    ),
    "html_file_missing": (
        "No valid HTML entry file was found in the package.",
        "Place at least an index.html file at the package root.",
    ),
    "html_structure_limit": (
        "HTML node count or nesting depth exceeds the engine's safe budget.",
        "Flatten nested wrappers or simplify the page structure.",
    ),
    "html_node_limit": (
        "Source HTML node count exceeds the per-page limit.",
        "Reduce redundant wrapper elements on the page.",
    ),
    "v4_node_limit": (
        "Compiled native R4 node count or depth exceeds engine limits.",
        "Reduce nesting depth or split overly large pages.",
    ),
    "node_limit": (
        "Native R4 document exceeds the maximum node budget (1536).",
        "Reduce total blocks or number of pages in the package.",
    ),
    "depth_limit": (
        "Native R4 tree exceeds the maximum nesting depth (14).",
        "Flatten deeply nested containers.",
    ),
    "document_size_limit": (
        "Serialized native R4 document exceeds the 1 MB limit.",
        "Reduce repeated text content or redundant sections.",
    ),
    "hidden_mandatory_commercial_component": (
        "یک جزء عملیاتی الزامی در یکی از نماهای دسکتاپ، تبلت یا موبایل مخفی شده است.",
        "نمایش اجزای عملیاتی الزامی (و کانتینرهای والد آن‌ها) را در هر سه دستگاه دسکتاپ، تبلت و موبایل فعال نگه دارید.",
    ),
    "hidden_mandatory_commercial_component": (
        "A mandatory operational commercial component is hidden on Desktop, Tablet, or Mobile (directly or via a hidden ancestor).",
        "Keep all mandatory operational components and their parent containers visible across Desktop, Tablet, and Mobile.",
    ),
    "missing_mandatory_checkout_components": (
        "Custom checkout page is missing mandatory RastiSi checkout components.",
        "Include checkout_customer, checkout_shipping, checkout_payment, and checkout_submit, or let the platform supply standard checkout.",
    ),
    "unknown_product": (
        "One or more selected products do not belong to this authorized store.",
        "Select only active products belonging to the current store.",
    ),
    "scope_override_forbidden": (
        "Client-side override of template ownership or publication scope is forbidden.",
        "Remove restricted scope fields; ownership is determined automatically by the studio environment.",
    ),
}


def describe_import_error(code, path="document"):
    msg_fa, rem_fa = _ERROR_MESSAGES_FA.get(
        code,
        ("تبدیل بسته HTML به ساختار بومی R4 با خطا متوقف شد.", "ساختار HTML/CSS و جزئیات فنی را بررسی کنید."),
    )
    msg_en, rem_en = _ERROR_MESSAGES_EN.get(
        code,
        (f"HTML package conversion failed ({code}).", "Check the HTML/CSS structure and authoring standard."),
    )
    return {
        "code": code,
        "path": path,
        "severity": "blocking_error",
        "message_fa": msg_fa,
        "remediation_fa": rem_fa,
        "message_en": msg_en,
        "remediation_en": rem_en,
    }


def _compiler_diagnostic_category(code):
    if code == "css_rule_limit_reached":
        return "UNVERIFIED"
    if code in {"flattened_depth", "normalized_layout", "fallback_font", "approximate_style"}:
        return "FIDELITY_LIMITATION"
    return "WARNING"


def _diagnostic_requirement(code):
    if code in {"invalid_page_route", "duplicate_canonical_route", "v4_invalid_page_path"}:
        return "PAGE-002"
    if code.startswith(("unsupported_css_", "unsupported_selector", "unsupported_media_query", "css_")):
        return "CSS-001"
    if code.startswith(("invalid_image_", "unsupported_image_", "image_", "missing_local_media", "external_media")):
        return "ASSET-001"
    if code in {"unsafe_url", "stripped_tag", "inline_event_handler_stripped"}:
        return "SEC-001"
    if code in {"link_requires_manual_mapping", "broken_internal_link"}:
        return "NAV-001"
    if code in {"html_structure_limit", "html_node_limit", "depth_limit", "v4_node_limit", "node_limit", "document_size_limit"}:
        return "LAYOUT-002"
    return "IMPORT-001"


def _enrich_diagnostics(raw_diagnostics):
    enriched = []
    for entry in raw_diagnostics:
        code = entry.get("code", "warning")
        path = str(entry.get("path") or "")
        detail = str(entry.get("detail") or "")
        source_file = entry.get("source_file") or (path.split(":", 1)[0] if path else "index.html")
        if code in {"stripped_tag", "unsafe_url", "unsupported_css_property", "unsupported_selector", "unsupported_media_query"}:
            severity = "unsupported"
        elif code in {"flattened_depth", "normalized_layout", "fallback_font", "approximate_style"}:
            severity = "fidelity_limitation"
        else:
            severity = "warning"
        reason_fa = f"مورد «{detail or code}» در فایل {source_file} با محدودیت یا عدم پشتیبانی موتور R4 مواجه شد."
        reason_en = f"Feature '{detail or code}' in {source_file} is unsupported or normalized by the R4 compiler."
        suggestion_fa = "از ویژگی‌ها و نشانگرهای تاییدشده در استاندارد رسمی قالب راستی‌سی استفاده کنید."
        suggestion_en = "Replace with a supported R4 HTML marker or CSS property from the official authoring standard."
        enriched.append({
            **entry,
            "severity": severity,
            "source_file": source_file,
            "page": entry.get("page") or "/",
            "requirement_id": _diagnostic_requirement(code),
            "source_element": entry.get("element") or path,
            "actual_value": detail,
            "unsupported_property": detail,
            "native_mapping": entry.get("native_mapping") or None,
            "reason_fa": reason_fa,
            "reason_en": reason_en,
            "suggestion_fa": suggestion_fa,
            "suggestion_en": suggestion_en,
        })
    return enriched


class HtmlImportError(ValueError):
    """A bounded HTML package cannot be converted safely."""

    def __init__(
        self,
        code,
        path="document",
        *,
        source_file=None,
        budget_type=None,
        actual_value=None,
        allowed_value=None,
        line=None,
        column=None,
    ):
        self.code = code
        self.path = path
        self.source_file = source_file
        self.budget_type = budget_type
        self.actual_value = actual_value
        self.allowed_value = allowed_value
        self.line = line
        self.column = column
        super().__init__(f"{path}: {code}")


class DiagnosticList(list):
    """Keep the display bounded while counting and optionally streaming every entry."""

    def __init__(self, sink=None, *, enrich=False):
        super().__init__()
        self.counts = Counter()
        self.sink = sink
        self.enrich = enrich
        self.location = {}

    @property
    def total_detected(self):
        return sum(self.counts.values())

    @property
    def dropped_count(self):
        return self.total_detected - len(self)

    def append(self, entry):
        category = entry.get("category") or _compiler_diagnostic_category(entry["code"])
        self.counts[category] += 1
        if self.sink is not None:
            self.sink(_enrich_diagnostics([entry])[0] if self.enrich else entry)
        if len(self) < MAX_DIAGNOSTICS:
            super().append(entry)


def _diagnostic(report, code, path, detail=""):
    if isinstance(report, DiagnosticList) or len(report) < MAX_DIAGNOSTICS:
        location = report.location if isinstance(report, DiagnosticList) else {}
        report.append({
            "code": code, "path": path, **location,
            **({"detail": detail[:180]} if detail else {}),
        })


def _sanitize_text(text, report, path):
    if not text:
        return ""
    if _DJANGO_TEMPLATE_SYNTAX.search(text):
        _diagnostic(report, "template_syntax_stripped", path)
        text = _DJANGO_TEMPLATE_SYNTAX.sub("", text)
    return text.strip()


def _normalize_package_path(value):
    value = unquote(str(value or "")).replace("\\", "/")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in {"..", ""} for part in path.parts):
        raise HtmlImportError("unsafe_archive_path", value[:120] or "archive")
    normalized = posixpath.normpath(value)
    if normalized in {"", ".", ".."} or normalized.startswith("../"):
        raise HtmlImportError("unsafe_archive_path", value[:120] or "archive")
    return normalized


def _package_page_route(html_path, primary_html_path):
    if html_path == primary_html_path:
        return "/"
    root = posixpath.dirname(primary_html_path)
    relative = posixpath.relpath(html_path, root) if root else html_path
    if relative.startswith("../"):
        relative = html_path
    return normalize_canonical_route(relative)[0]


def _page_slug_from_path(html_path, primary_html_path):
    route = _package_page_route(html_path, primary_html_path)
    if route.strip("/").split("/", 1)[0] in _RESERVED_PAGE_SLUGS:
        return "/p-" + route.lstrip("/")
    return route


def _package_route_errors(pages_input, primary_path):
    routes = {}
    errors = []
    for source, _ in pages_input:
        try:
            route = _package_page_route(source, primary_path)
        except ValueError as exc:
            errors.append({
                "code": "invalid_page_route", "severity": "BLOCKING_ERROR",
                "requirement_id": "PAGE-002", "source_file": source,
                "page": "", "path": source, "actual_value": source,
                "reason_en": str(exc), "suggestion_en": "Use a safe relative page filename.",
            })
            continue
        routes.setdefault(route, []).append(source)
    for route, sources in sorted(routes.items()):
        if len(sources) < 2:
            continue
        sources = sorted(sources)
        joined = ", ".join(sources)
        errors.append({
            "code": "duplicate_canonical_route",
            "severity": "BLOCKING_ERROR",
            "requirement_id": "PAGE-002",
            "source_file": sources[0],
            "source_files": sources,
            "actual_value": joined,
            "page": route,
            "path": route,
            "reason_fa": f"چند فایل HTML به مسیر یکسان «{route}» نگاشت می‌شوند: {joined}",
            "reason_en": f"Multiple HTML files map to the same canonical route '{route}': {joined}",
            "suggestion_fa": f"فقط یک فایل HTML برای مسیر «{route}» نگه دارید.",
            "suggestion_en": f"Keep only one HTML file for '{route}'.",
        })
    return errors


def classify_page_role(slug, html_path=""):
    clean = "/" + slug.strip("/").lower() if slug != "/" else "/"
    if clean in PAGE_ROLE_MAP:
        return PAGE_ROLE_MAP[clean]
    if clean.startswith("/p-"):
        candidate = "/" + clean[3:]
        if candidate in PAGE_ROLE_MAP:
            return PAGE_ROLE_MAP[candidate]
    stem = "/" + PurePosixPath(html_path).stem.lower() if html_path else ""
    return PAGE_ROLE_MAP.get(stem, "content_page")


def compute_upload_sha256(upload) -> str:
    """Compute SHA-256 digest of an uploaded file without consuming its stream."""
    pos = upload.tell() if hasattr(upload, "tell") else 0
    if hasattr(upload, "seek"):
        upload.seek(0)
    data = upload.read()
    if hasattr(upload, "seek"):
        upload.seek(pos)
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def read_html_package_pages(upload):
    """Read one HTML file or a single/multi-page ZIP with local assets safely."""
    raw = upload.read()
    filename = getattr(upload, "name", "upload.html")
    if len(raw) > MAX_ARCHIVE_BYTES:
        raise HtmlImportError("package_too_large", "upload")
    if filename.lower().endswith(".zip") or raw[:4] == b"PK\x03\x04":
        try:
            archive = zipfile.ZipFile(io.BytesIO(raw))
        except (zipfile.BadZipFile, OSError) as exc:
            raise HtmlImportError("invalid_zip", "upload") from exc
        with archive:
            entries = archive.infolist()
            if not entries or len(entries) > MAX_ARCHIVE_FILES:
                raise HtmlImportError("archive_file_limit", "upload")
            files = {}
            total_assets = 0
            total_decompressed = 0
            html_entries = []
            for entry in entries:
                if entry.is_dir():
                    continue
                path = _normalize_package_path(entry.filename)
                if path in files:
                    raise HtmlImportError("duplicate_archive_path", path)
                mode = entry.external_attr >> 16
                is_special = mode and (
                    stat.S_ISLNK(mode) or stat.S_ISFIFO(mode)
                    or stat.S_ISCHR(mode) or stat.S_ISBLK(mode) or stat.S_ISSOCK(mode)
                )
                if is_special or entry.flag_bits & 0x1:
                    raise HtmlImportError("unsafe_archive_entry", path)
                is_text_entry = path.lower().endswith((".html", ".htm", ".css"))
                if entry.file_size > MAX_ASSET_BYTES and not is_text_entry:
                    raise HtmlImportError("asset_too_large", path)
                if entry.file_size > MAX_HTML_BYTES and is_text_entry:
                    raise HtmlImportError("html_too_large", path)
                if entry.compress_size > 0 and entry.file_size > 4096:
                    if (entry.file_size / entry.compress_size) > MAX_COMPRESSION_RATIO:
                        raise HtmlImportError("archive_compression_ratio_exceeded", path)
                with archive.open(entry, "r") as stream:
                    limit = MAX_HTML_BYTES if is_text_entry else MAX_ASSET_BYTES
                    data = stream.read(limit + 1)
                if len(data) > limit:
                    raise HtmlImportError("html_too_large" if is_text_entry else "asset_too_large", path)
                if len(data) != entry.file_size:
                    raise HtmlImportError("invalid_archive_entry", path)
                total_decompressed += len(data)
                if total_decompressed > MAX_DECOMPRESSED_BYTES:
                    raise HtmlImportError("package_decompressed_too_large", "upload")
                files[path] = data
                if path.lower().endswith((".html", ".htm")):
                    html_entries.append(path)
                elif not path.lower().endswith(".css"):
                    total_assets += len(data)
            if total_assets > MAX_TOTAL_ASSETS:
                raise HtmlImportError("asset_total_too_large", "upload")
            if not html_entries:
                raise HtmlImportError("html_file_missing", "upload")
            if len(html_entries) > MAX_HTML_PAGES:
                raise HtmlImportError("html_page_limit", "upload")
            preferred = [path for path in html_entries if PurePosixPath(path).name.lower() in {"index.html", "index.htm"}]
            if len(html_entries) > 1 and not preferred:
                raise HtmlImportError("multiple_html_entries_not_supported", "upload")
            primary_path = min(preferred, key=lambda path: (path.count("/"), path.lower(), path)) if preferred else html_entries[0]
            ordered_paths = [primary_path] + sorted(p for p in html_entries if p != primary_path)
            pages = []
            for path in ordered_paths:
                try:
                    decoded = files[path].decode("utf-8-sig")
                except UnicodeDecodeError as exc:
                    raise HtmlImportError("html_encoding_unsupported", path) from exc
                pages.append((path, decoded))
            return pages, files, primary_path
    if not filename.lower().endswith((".html", ".htm")):
        raise HtmlImportError("unsupported_file_type", "upload")
    if len(raw) > MAX_HTML_BYTES:
        raise HtmlImportError("html_too_large", filename)
    try:
        return [(filename, raw.decode("utf-8-sig"))], {}, filename
    except UnicodeDecodeError as exc:
        raise HtmlImportError("html_encoding_unsupported", filename) from exc


def read_html_package(upload):
    """Read one HTML file or a ZIP returning the primary HTML entry and local assets."""
    pages, files, primary_path = read_html_package_pages(upload)
    return pages[0][1], files, primary_path


def _resolve_css_bg_url(value, base_path):
    if not base_path:
        return value
    m = re.search(r"url\(\s*['\"]?([^'\")]+)['\"]?\s*\)", value, re.I)
    if not m:
        return value
    raw = m.group(1).strip()
    if raw.startswith(("http://", "https://", "//", "data:", "/")):
        return value
    try:
        resolved = _asset_path(base_path, raw)
    except HtmlImportError:
        return value
    return f"url('{resolved}')"


def _declarations(source, variables, base_path=""):
    """Parse CSS declarations into {prop: (value, is_important)}."""
    result = {}
    for item in (source or "").split(";"):
        if ":" not in item:
            continue
        key, value = item.split(":", 1)
        key = key.strip().lower()
        value = value.strip()
        if not key or not value:
            continue
        important = bool(re.search(r"\s*!important\s*$", value, flags=re.I))
        value = re.sub(r"\s*!important\s*$", "", value, flags=re.I).strip()
        value = _CSS_VAR.sub(lambda match: variables.get(match.group(1), match.group(2) or ""), value).strip()
        if not value:
            continue
        if key == "background-image" and base_path:
            value = _resolve_css_bg_url(value, base_path)
        prev = result.get(key)
        if prev is None or important or not prev[1]:
            result[key] = (value, important)
    return result


def _parse_complex_selector(selector: str):
    """Parse compound / descendant / child / sibling CSS selector into tokens."""
    normalized = re.sub(r"\s*([>+~])\s*", r" \1 ", selector.strip())
    tokens = normalized.split()
    if not tokens:
        return None
    if tokens[0] in {">", "+", "~"} or tokens[-1] in {">", "+", "~"}:
        return None
    for idx, tok in enumerate(tokens):
        if tok in {">", "+", "~"}:
            if idx + 1 >= len(tokens) or tokens[idx + 1] in {">", "+", "~"}:
                return None
        elif not _SIMPLE_SELECTOR.fullmatch(tok):
            return None
    return tokens


def _selector_specificity(tokens):
    id_count = class_count = tag_count = 0
    for tok in tokens:
        if tok in {">", "+", "~"}:
            continue
        match = _SIMPLE_SELECTOR.fullmatch(tok)
        if not match:
            continue
        if match.group("tag"):
            tag_count += 1
        rest = match.group("rest") or ""
        id_count += len(re.findall(r"#[\w-]+", rest))
        class_count += len(re.findall(r"\.[\w-]+", rest)) + len(re.findall(r"\[[^\]]+\]", rest))
    return (id_count, class_count, tag_count)


def _simple_rules(source, scope, variables, rules, report, path, base_path=""):
    source = _CSS_COMMENT.sub("", source or "")
    for selector_text, body in _CSS_RULE.findall(source):
        if len(rules) >= MAX_CSS_RULES:
            _diagnostic(report, "css_rule_limit_reached", path)
            break
        selector_text = selector_text.strip()
        if selector_text.startswith("@"):
            _diagnostic(report, "unsupported_css_at_rule", path, selector_text)
            continue
        declarations = _declarations(body, variables, base_path=base_path)
        if not declarations:
            continue
        for selector in selector_text.split(","):
            selector = selector.strip()
            if selector == ":root" or (selector == "*" and set(declarations.keys()) <= {"box-sizing"}):
                continue
            if not selector or any(token in selector for token in (":", "*")):
                _diagnostic(report, "unsupported_css_selector", path, selector)
                continue
            tokens = _parse_complex_selector(selector)
            if not tokens:
                _diagnostic(report, "unsupported_css_selector", path, selector)
                continue
            rules.append((scope, tokens, _selector_specificity(tokens), len(rules), declarations))


def _collect_css(soup, files, html_path, report):
    rules = []
    variables = {}
    css_sources = []
    for style in soup.find_all("style"):
        css_sources.append((style.get_text() or "", "inline-style"))
    for link in soup.find_all("link", rel=lambda value: value and "stylesheet" in value):
        href = link.get("href", "")
        try:
            source_path = _asset_path(html_path, href)
        except HtmlImportError:
            _diagnostic(report, "external_stylesheet_not_imported", "link[href]", href)
            continue
        css = files.get(source_path)
        if css is None:
            _diagnostic(report, "stylesheet_missing", source_path)
            continue
        if len(css) > MAX_CSS_BYTES:
            _diagnostic(report, "stylesheet_too_large", source_path)
            continue
        try:
            css_sources.append((css.decode("utf-8-sig"), source_path))
        except UnicodeDecodeError:
            _diagnostic(report, "stylesheet_encoding_unsupported", source_path)
    for css, source_path in css_sources:
        css = _CSS_COMMENT.sub("", css)
        for match in re.finditer(r":root\s*\{([^{}]*)\}", css, re.I | re.S):
            variables.update({
                key: val for key, (val, _) in _declarations(match.group(1), {}).items()
                if key.startswith("--")
            })
        media_blocks = list(_MEDIA_QUERY.finditer(css))
        for match in media_blocks:
            edge, width = match.group(1).lower(), float(match.group(2))
            scope = "mobile" if edge == "max" and width <= 767 else "tablet"
            _simple_rules(match.group(3), scope, variables, rules, report, source_path, base_path=(html_path if source_path == "inline-style" else source_path))
        css = _MEDIA_QUERY.sub("", css)
        _simple_rules(css, "base", variables, rules, report, source_path)
    return rules, variables


def _matches_simple(tag, selector):
    if not isinstance(tag, Tag):
        return False
    match = _SIMPLE_SELECTOR.fullmatch(selector)
    if not match:
        return False
    if match.group("tag") and tag.name.lower() != match.group("tag").lower():
        return False
    rest = match.group("rest")
    for kind, value in re.findall(r"([.#])([\w-]+)", rest):
        if kind == "#" and tag.get("id") != value:
            return False
        if kind == "." and value not in tag.get("class", []):
            return False
    for name, value in re.findall(r"\[([\w-]+)(?:=([^\]]+))?\]", rest):
        if name not in tag.attrs:
            return False
        if value and str(tag.get(name, "")).strip("\"'") != value.strip("\"'"):
            return False
    return True


def _matches(tag, tokens):
    if not _matches_simple(tag, tokens[-1]):
        return False
    idx = len(tokens) - 2
    current = tag
    while idx >= 0:
        tok = tokens[idx]
        if tok == ">":
            parent = current.parent
            if not _matches_simple(parent, tokens[idx - 1]):
                return False
            current = parent
            idx -= 2
        elif tok == "+":
            prev = current.find_previous_sibling(True)
            if not _matches_simple(prev, tokens[idx - 1]):
                return False
            current = prev
            idx -= 2
        elif tok == "~":
            prev = current.find_previous_sibling(True)
            while prev is not None and not _matches_simple(prev, tokens[idx - 1]):
                prev = prev.find_previous_sibling(True)
            if prev is None:
                return False
            current = prev
            idx -= 2
        else:
            anc = current.parent
            while anc is not None and not _matches_simple(anc, tok):
                anc = anc.parent
            if anc is None:
                return False
            current = anc
            idx -= 1
    return True


def _px(value):
    value = str(value).strip().lower()
    if value == "0":
        return 0
    # Safe clamp(min, preferred, max) -> use preferred if px-resolvable, else midpoint of min/max
    clamp_m = re.fullmatch(r"clamp\(\s*([^,]+),\s*([^,]+),\s*([^)]+)\s*\)", value)
    if clamp_m:
        preferred = _px(clamp_m.group(2))
        if preferred is not None:
            return preferred
        low, high = _px(clamp_m.group(1)), _px(clamp_m.group(3))
        if low is not None and high is not None:
            return round((low + high) / 2, 2)
        return None
    minmax_m = re.fullmatch(r"(min|max)\(\s*([^,]+),\s*([^)]+)\s*\)", value)
    if minmax_m:
        a, b = _px(minmax_m.group(2)), _px(minmax_m.group(3))
        if a is not None and b is not None:
            return min(a, b) if minmax_m.group(1) == "min" else max(a, b)
        return None
    match = re.fullmatch(r"(-?\d+(?:\.\d+)?)(px|rem|em)?", value)
    if not match:
        return None
    number = float(match.group(1))
    unit = match.group(2)
    if unit in {"rem", "em"}:
        number *= 16
    if abs(number) > 4096:
        return None
    rounded = round(number, 2)
    return int(rounded) if rounded == int(rounded) else rounded


def _edge_values(value):
    parts = value.split()
    if not 1 <= len(parts) <= 4:
        return None
    values = [_px(part) for part in parts]
    if any(item is None for item in values):
        return None
    if len(values) == 1:
        return values * 4
    if len(values) == 2:
        return [values[0], values[1], values[0], values[1]]
    if len(values) == 3:
        return [values[0], values[1], values[2], values[1]]
    return values


def _css_color(value):
    named = {
        "black": "#000000", "white": "#ffffff", "red": "#ff0000",
        "green": "#008000", "blue": "#0000ff", "yellow": "#ffff00",
        "orange": "#ffa500", "purple": "#800080", "gray": "#808080",
        "grey": "#808080", "silver": "#c0c0c0", "navy": "#000080",
        "teal": "#008080", "transparent": "#00000000",
    }
    candidate = named.get(str(value).strip().lower(), value)
    try:
        normalized = _normalize_color(candidate, "html.css.color")
    except Exception:
        return None
    return normalized if isinstance(normalized, str) and HEX_COLOR.fullmatch(normalized) else None


def _style_map(declarations, report, path):
    result = {}
    layout = {}
    for key, value in declarations.items():
        if key in _COLOR_PROPERTIES:
            color = _css_color(value)
            if color is None:
                if value.strip().lower() != "inherit":
                    _diagnostic(report, "unsupported_css_color", path, f"{key}:{value}")
            else:
                result[_COLOR_PROPERTIES[key]] = color
        elif key == "background":
            if "url(" in value.lower() or "gradient(" in value.lower():
                _diagnostic(report, "css_background_image_requires_review", path, key)
            else:
                color = _css_color(value)
                if color is not None:
                    result["backgroundColor"] = color
                else:
                    _diagnostic(report, "unsupported_css_property", path, f"{key}:{value}")
        elif key in _EDGE_SINGLE_PROPERTIES:
            number = _px(value)
            if number is None or (number < 0 and not key.startswith("margin-")):
                _diagnostic(report, "unsupported_css_length", path, f"{key}:{value}")
            else:
                result[_EDGE_SINGLE_PROPERTIES[key]] = number
        elif key in _STYLE_PROPERTIES:
            target = _STYLE_PROPERTIES[key]
            if key in _LENGTH_PROPERTIES:
                number = _px(value)
                if number is None or (number < 0 and not key.startswith("margin-")):
                    _diagnostic(report, "unsupported_css_length", path, f"{key}:{value}")
                    continue
                result[target] = number
            elif key == "font-weight":
                weight = {"normal": 400, "bold": 700, "bolder": 700, "lighter": 300}.get(value.lower())
                try:
                    result[target] = weight if weight is not None else int(value)
                except ValueError:
                    _diagnostic(report, "unsupported_css_value", path, f"{key}:{value}")
            elif key in {"order", "z-index", "column-span", "row-span"}:
                try:
                    result[target] = int(value)
                except ValueError:
                    _diagnostic(report, "unsupported_css_value", path, f"{key}:{value}")
            elif key == "line-height":
                try:
                    num = float(value)
                    if 0.5 <= num <= 4:
                        result[target] = round(num, 2)
                    else:
                        _diagnostic(report, "unsupported_css_value", path, f"{key}:{value}")
                except ValueError:
                    number = _px(value)
                    if number is None:
                        _diagnostic(report, "unsupported_css_value", path, f"{key}:{value}")
                    else:
                        result[target] = number
            elif key == "opacity":
                try:
                    opacity = float(value.rstrip("%")) / (100 if value.endswith("%") else 1)
                    if 0 <= opacity <= 1:
                        result["opacity"] = opacity
                    else:
                        _diagnostic(report, "unsupported_css_value", path, f"{key}:{value}")
                except ValueError:
                    _diagnostic(report, "unsupported_css_value", path, f"{key}:{value}")
            else:
                result[target] = value
        elif key == "box-shadow":
            if value.lower() == "none":
                result["shadow"] = "none"
            elif _SHADOW_RE.fullmatch(value.strip()):
                result["shadow"] = value.strip()
            else:
                _diagnostic(report, "unsupported_css_shadow", path, value)
        elif key in {"padding", "margin"}:
            values = _edge_values(value)
            if values is None:
                _diagnostic(report, "unsupported_css_box_spacing", path, f"{key}:{value}")
                continue
            names = ("Top", "Right", "Bottom", "Left")
            for suffix, number in zip(names, values, strict=True):
                result[key + suffix] = number
        elif key == "border-radius":
            values = _edge_values(value)
            if values is None:
                _diagnostic(report, "unsupported_css_radius", path, value)
                continue
            for suffix, number in zip(("TL", "TR", "BR", "BL"), values, strict=True):
                result["borderRadius" + suffix] = number
        elif key in {"width", "height", "min-width", "max-width", "min-height", "max-height"}:
            axis = "width" if "width" in key else "height"
            if key.startswith("min-"):
                number = _px(value)
                if number is not None:
                    result["min" + axis.title()] = number
            elif key.startswith("max-"):
                number = _px(value)
                if number is not None:
                    result["max" + axis.title()] = number
            elif value in {"auto", "fit-content", "max-content"}:
                result[axis + "Mode"] = "hug"
                result[axis] = "auto"
            elif value in {"100%", "100vw"}:
                result[axis + "Mode"] = "fill"
                result[axis] = "100%"
            else:
                number = _px(value)
                if number is not None and number >= 0:
                    result[axis + "Mode"] = "fixed"
                    result[axis] = number
                else:
                    _diagnostic(report, "unsupported_css_dimension", path, f"{key}:{value}")
        elif key == "display":
            if value == "none":
                layout["hidden"] = True
            elif value in {"flex", "inline-flex"}:
                layout["mode"] = "flex-row"
                layout["hidden"] = False
            elif value in {"grid", "inline-grid"}:
                layout["mode"] = "grid"
                layout["hidden"] = False
            elif value in {"block", "inline-block", "inline", "flow-root"}:
                layout["mode"] = "flex-col"
                layout["hidden"] = False
        elif key == "flex-direction":
            layout["mode"] = "flex-row" if value in {"row", "row-reverse"} else "flex-col"
        elif key == "grid-template-columns":
            repeat = re.fullmatch(r"repeat\(\s*(\d+)\s*,\s*[^)]+\)", value)
            count = int(repeat.group(1)) if repeat else len(value.split())
            if 1 <= count <= 12:
                result["gridColumns"] = count
            else:
                _diagnostic(report, "unsupported_grid_columns", path, value)
        elif key == "font-family":
            family = None
            for candidate in value.split(","):
                cleaned = candidate.strip(" \"'")
                family = font_key(cleaned) or font_key(cleaned.lower())
                if family is not None:
                    break
            if family is None:
                _diagnostic(report, "unsupported_font_family", path, value)
            else:
                result["fontFamily"] = family
        elif key == "border":
            width = next((part for part in value.split() if _px(part) is not None), None)
            color = next((part for part in value.split() if part.startswith("#") or part.lower() in {"black", "white", "red", "blue", "gray", "grey"}), None)
            style = next((part for part in value.split() if part.lower() in {"none", "solid", "dashed", "dotted", "double"}), None)
            if width is not None:
                result["borderWidth"] = _px(width)
            if color is not None and (normalized := _css_color(color)) is not None:
                result["borderColor"] = normalized
            if style is not None:
                result["borderStyle"] = style
        elif key == "border-bottom":
            width = next((part for part in value.split() if _px(part) is not None), None)
            color = next((part for part in value.split() if part.startswith("#") or part.lower() in {"black", "white", "red", "blue", "gray", "grey"}), None)
            style = next((part for part in value.split() if part.lower() in {"none", "solid", "dashed", "dotted", "double"}), None)
            if width is not None:
                result["borderBottomWidth"] = _px(width)
            if color is not None and (normalized := _css_color(color)) is not None:
                result["borderBottomColor"] = normalized
            if style is not None:
                result["borderBottomStyle"] = style
        elif key == "background-image":
            m_url = re.search(r"url\(\s*['\"]?([^'\")]+)['\"]?\s*\)", value, re.I)
            if m_url:
                result["_bgUrl"] = m_url.group(1).strip()
            else:
                _diagnostic(report, "css_background_image_requires_review", path, key)
        elif "url(" in value.lower():
            _diagnostic(report, "css_background_image_requires_review", path, key)
        else:
            _diagnostic(report, "unsupported_css_property", path, key)
    return result, layout


def _computed(tag, rules, variables, scope, report, path, inherited_decls=None):
    """Compute cascaded declarations with CSS specificity, !important, and inheritance."""
    winners = {}
    if scope == "base" and inherited_decls:
        for prop, val in inherited_decls.items():
            winners[prop] = ((0, 0, (0, 0, 0), -1), val)
    for rule_scope, tokens, specificity, order, decls in rules:
        if rule_scope != scope or not _matches(tag, tokens):
            continue
        for prop, (val, important) in decls.items():
            rank = (1 if important else 0, 0, specificity, order)
            prev = winners.get(prop)
            if prev is None or rank >= prev[0]:
                winners[prop] = (rank, val)
    if scope == "base":
        inline = _declarations(tag.get("style", ""), variables)
        for idx, (prop, (val, important)) in enumerate(inline.items()):
            rank = (1 if important else 0, 1, (0, 0, 0), idx)
            prev = winners.get(prop)
            if prev is None or rank >= prev[0]:
                winners[prop] = (rank, val)
    resolved = {prop: val for prop, (_, val) in winners.items()}
    next_inherited = {k: v for k, v in resolved.items() if k in _INHERITED_PROPS}
    explicit_only = {k: v for k, v in resolved.items() if k not in _INHERITED_PROPS or not inherited_decls or inherited_decls.get(k) != v}
    mapped, layout = _style_map(explicit_only, report, path)
    return mapped, layout, next_inherited


def _safe_link(href, page_link_map=None, html_path="index.html"):
    if not isinstance(href, str) or not href.strip():
        return None
    href = href.strip()
    if any(ord(char) < 32 or char.isspace() for char in href) or "\\" in href:
        return None
    try:
        parsed = urlsplit(href)
    except ValueError:
        return None
    if parsed.scheme == "https" and parsed.hostname and parsed.username is None and parsed.password is None:
        return href
    if parsed.scheme or parsed.netloc:
        return None
    if href.startswith("#"):
        return "/" + href
    if href.startswith("/") and not href.startswith("//"):
        if page_link_map:
            try:
                canonical = normalize_canonical_route(parsed.path)[0]
            except ValueError:
                return None
            target = page_link_map.get(parsed.path.lstrip("/"))
            if target is None:
                target = page_link_map.get(canonical)
            if target is not None:
                return parsed._replace(path=target).geturl()
        return href
    if page_link_map:
        try:
            target = _asset_path(html_path, parsed.path)
            if target in page_link_map:
                slug = page_link_map[target]
                return f"{slug}#{parsed.fragment}" if parsed.fragment else slug
        except HtmlImportError:
            pass
    return None


def _asset_path(html_path, source):
    if not isinstance(source, str) or not source.strip():
        raise HtmlImportError("invalid_asset_reference", html_path)
    parsed = urlsplit(source.strip())
    if parsed.scheme or parsed.netloc or source.strip().startswith("//"):
        raise HtmlImportError("remote_asset_not_imported", source[:120])
    relative = unquote(parsed.path).replace("\\", "/")
    if not relative or relative.startswith("/"):
        raise HtmlImportError("unsafe_asset_reference", source[:120])
    base = posixpath.dirname(html_path)
    candidate = posixpath.normpath(posixpath.join(base, relative))
    if candidate == ".." or candidate.startswith("../"):
        raise HtmlImportError("unsafe_asset_reference", source[:120])
    return candidate


def _image_data_url(source, files, html_path, report, path):
    if isinstance(source, str) and source.startswith("data:image/"):
        if not re.fullmatch(r"data:image/(?:png|jpeg|webp);base64,[A-Za-z0-9+/=]+", source):
            _diagnostic(report, "unsupported_data_image", path)
            return None
        return source
    try:
        asset_path = _asset_path(html_path, source)
    except HtmlImportError as exc:
        _diagnostic(report, exc.code, path, source if isinstance(source, str) else "")
        return None
    content = files.get(asset_path)
    if content is None:
        _diagnostic(report, "image_asset_missing", path, asset_path)
        return None
    if len(content) > MAX_ASSET_BYTES:
        _diagnostic(report, "image_asset_too_large", path, asset_path)
        return None
    extension = PurePosixPath(asset_path).suffix.lower()
    mime = _EXTENSION_MIME_MAP.get(extension) or mimetypes.guess_type(asset_path)[0]
    if mime not in _RASTER_SIGNATURES:
        _diagnostic(report, "unsupported_image_format", path, asset_path)
        return None
    if not content.startswith(_RASTER_SIGNATURES[mime]):
        _diagnostic(report, "invalid_image_signature", path, asset_path)
        return None
    if mime == "image/webp" and (len(content) < 12 or content[8:12] != b"WEBP"):
        _diagnostic(report, "invalid_image_signature", path, asset_path)
        return None
    encoded = base64.b64encode(content).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def _explicit_element_kind(tag, report=None, path="html"):
    value = tag.get("data-r4-element") or tag.get("data-product-element") or tag.get("data-r4-kind")
    if isinstance(value, str):
        cleaned = value.strip()
        if cleaned in _PRODUCT_DATA_MAP:
            return _PRODUCT_DATA_MAP[cleaned]
        if cleaned in _COMMERCIAL_DATA_MAP:
            return _COMMERCIAL_DATA_MAP[cleaned]
        if report is not None and cleaned:
            _diagnostic(report, "unknown_element_marker", path, cleaned)
    for class_name in tag.get("class", []):
        if class_name in _PRODUCT_CLASS_MAP:
            return _PRODUCT_CLASS_MAP[class_name]
        if class_name in _COMMERCIAL_CLASS_MAP:
            return _COMMERCIAL_CLASS_MAP[class_name]
    return None


def _parse_product_slot(tag, slot_tracker):
    raw = tag.get("data-product-slot")
    if raw is not None:
        try:
            slot = int(str(raw).strip())
            if 0 <= slot <= 1000:
                slot_tracker["explicit"].add(slot)
                return slot
        except ValueError:
            pass
    if "product-card" in tag.get("class", []):
        slot = slot_tracker["next"]
        while slot in slot_tracker["explicit"]:
            slot += 1
        slot_tracker["explicit"].add(slot)
        slot_tracker["next"] = slot + 1
        return slot
    return None


def _text_node(text, counter, report, path, name="متن"):
    cleaned = _sanitize_text(text, report, path)
    if not cleaned:
        return None
    counter[0] += 1
    counter[1] += 1
    if counter[1] > MAX_HTML_NODES_PER_PAGE:
        raise HtmlImportError(
            "html_node_limit",
            path,
            budget_type="effective_source_nodes",
            actual_value=counter[1],
            allowed_value=MAX_HTML_NODES_PER_PAGE,
        )
    if counter[0] > MAX_PACKAGE_SOURCE_NODES:
        raise HtmlImportError(
            "html_node_limit",
            path,
            budget_type="package_source_nodes",
            actual_value=counter[0],
            allowed_value=MAX_PACKAGE_SOURCE_NODES,
        )
    return {
        "id": f"html-node-text-{counter[0]}",
        "name": name,
        "type": "text",
        "props": {"text": cleaned[:2000]},
        "styles": {},
        "children": [],
    }


def _build_v4_node(
    tag, *, rules, variables, files, html_path, report, counter,
    page_link_map, slot_tracker, inherited_slot=None, inherited_decls=None, depth=0,
):
    if depth > MAX_HTML_DEPTH:
        raise HtmlImportError(
            "html_structure_limit",
            tag.name,
            source_file=html_path,
            budget_type="source_depth",
            actual_value=depth,
            allowed_value=MAX_HTML_DEPTH,
            line=getattr(tag, "sourceline", None),
            column=getattr(tag, "sourcepos", None),
        )
    if counter[1] >= MAX_HTML_NODES_PER_PAGE:
        raise HtmlImportError(
            "html_structure_limit",
            tag.name,
            source_file=html_path,
            budget_type="effective_source_nodes",
            actual_value=counter[1] + 1,
            allowed_value=MAX_HTML_NODES_PER_PAGE,
            line=getattr(tag, "sourceline", None),
            column=getattr(tag, "sourcepos", None),
        )
    if counter[0] >= MAX_PACKAGE_SOURCE_NODES:
        raise HtmlImportError(
            "html_structure_limit",
            tag.name,
            source_file=html_path,
            budget_type="package_source_nodes",
            actual_value=counter[0] + 1,
            allowed_value=MAX_PACKAGE_SOURCE_NODES,
            line=getattr(tag, "sourceline", None),
            column=getattr(tag, "sourcepos", None),
        )
    if not isinstance(tag, Tag) or tag.name in _SKIP_TAGS:
        return None
    counter[0] += 1
    counter[1] += 1
    node_num = counter[0]
    path = f"html.{node_num}.{tag.name}"
    for attr in list(tag.attrs):
        if str(attr).lower().startswith("on"):
            _diagnostic(report, "inline_event_handler_stripped", path, str(attr))

    styles = {}
    layout = {}
    next_inherited = inherited_decls
    for scope in ("base", "tablet", "mobile"):
        mapped, options, resolved_inh = _computed(
            tag, rules, variables, scope, report, path,
            inherited_decls=inherited_decls if scope == "base" else None,
        )
        if scope == "base":
            next_inherited = resolved_inh
            layout = options
        else:
            if "hidden" in options:
                styles.setdefault(scope, {})["hidden"] = bool(options["hidden"])
            if options.get("mode") and layout.get("mode") and options["mode"] != layout["mode"]:
                if options["mode"] == "flex-col" and layout["mode"] == "flex-row":
                    styles.setdefault(scope, {})["splitStack"] = True
                elif options["mode"] == "flex-row" and layout["mode"] == "flex-col":
                    styles.setdefault(scope, {})["flow"] = "row"
                elif options["mode"] == "grid":
                    styles.setdefault(scope, {})["flow"] = "grid"
                else:
                    _diagnostic(report, "responsive_layout_requires_review", path, scope)
        if mapped:
            bg_url = mapped.pop("_bgUrl", None)
            if bg_url:
                data_url = _image_data_url(bg_url, files, html_path, report, f"{path}.{scope}.backgroundImage")
                if data_url is None and "/" not in bg_url and f"assets/{bg_url}" in files:
                    data_url = _image_data_url(f"assets/{bg_url}", files, html_path, report, f"{path}.{scope}.backgroundImage")
                if data_url:
                    mapped["backgroundImage"] = data_url
            styles.setdefault(scope, {}).update(mapped)

    kind = _explicit_element_kind(tag, report=report, path=path)
    props = {}
    children = []
    layout_mode = layout.get("mode", "flex-col")
    hidden = layout.get("hidden", False)
    own_slot = _parse_product_slot(tag, slot_tracker)
    active_slot = own_slot if own_slot is not None else inherited_slot
    if (
        kind == "wishlist"
        and active_slot is None
        and tag.name == "a"
        and tag.get("href")
        and tag.find_parent(["header", "nav", "footer"]) is not None
    ):
        kind = None

    if kind is None and tag.name in {"h1", "h2", "h3", "h4"}:
        kind = "heading"
        props = {"text": _sanitize_text(tag.get_text(" ", strip=True), report, path)[:2000], "level": tag.name}
    elif kind is None and tag.name == "img":
        kind = "image"
        data_url = _image_data_url(tag.get("src"), files, html_path, report, path)
        if data_url is None:
            _diagnostic(report, "image_omitted", path)
            return None
        props = {"assetSrc": data_url, "alt": _sanitize_text(str(tag.get("alt", "")), report, path)[:240]}
        if tag.get("object-fit"):
            props["objectFit"] = tag.get("object-fit")
        elif tag.get("style"):
            object_fit = _declarations(tag.get("style"), variables).get("object-fit", (None, False))[0]
            if object_fit in {"cover", "contain", "fill", "none", "scale-down"}:
                props["objectFit"] = object_fit
    elif kind is None and tag.name == "a":
        href = _safe_link(tag.get("href"), page_link_map=page_link_map, html_path=html_path)
        label = _sanitize_text(tag.get_text(" ", strip=True), report, path)[:240]
        if tag.find("img") is not None:
            kind = "container"
            props = {}
            target = tag.get("target", "_self")
            if target == "_blank" and (not href or not href.startswith("https://")):
                target = "_self"
            for child in tag.children:
                if isinstance(child, Tag):
                    converted = _build_v4_node(
                        child, rules=rules, variables=variables, files=files,
                        html_path=html_path, report=report, counter=counter,
                        page_link_map=page_link_map, slot_tracker=slot_tracker,
                        inherited_slot=active_slot, inherited_decls=next_inherited, depth=depth + 1,
                    )
                    if converted is not None:
                        children.append(converted)
                elif isinstance(child, NavigableString):
                    txt = _sanitize_text(str(child).strip(), report, path)[:240]
                    if txt:
                        counter[0] += 1
                        counter[1] += 1
                        children.append({
                            "id": f"html-node-{counter[0]}",
                            "name": "پیوند",
                            "type": "link" if href else "text",
                            "props": ({"text": txt, "href": href, "target": target} if href else {"text": txt}),
                            "styles": {},
                            "children": [],
                        })
        elif href and label:
            target = tag.get("target", "_self")
            if target == "_blank" and not href.startswith("https://"):
                target = "_self"
            kind, props = "link", {"text": label, "href": href, "target": target}
        else:
            kind, props = "text", {"text": label or _sanitize_text(str(tag.get("aria-label", "پیوند")), report, path)[:240]}
            if tag.get("href"):
                _diagnostic(report, "link_requires_manual_mapping", path, str(tag.get("href"))[:120])
    elif kind is None and tag.name == "input" and tag.get("type", "").lower() == "search":
        kind, props = "search", {"placeholder": _sanitize_text(str(tag.get("placeholder", "")), report, path)[:120]}
    elif kind is None and tag.name == "button":
        action = str(tag.get("data-r4-action", "")).lower()
        if action in {"add_to_cart", "add-to-cart", "cart"}:
            kind, props = "add_to_cart", {"label": _sanitize_text(tag.get_text(" ", strip=True), report, path)[:120]}
        elif action in {"wishlist", "favorite"}:
            kind, props = "wishlist", {}
        else:
            kind, props = "text", {"text": _sanitize_text(tag.get_text(" ", strip=True), report, path)[:240]}
            _diagnostic(report, "button_action_requires_binding", path)
    elif kind is None and tag.name in _TEXT_TAGS:
        if tag.name in {"i", "span"} and (tag.get("data-r4-icon") or tag.get("data-lucide") or tag.get("data-icon")):
            raw_icon = str(tag.get("data-r4-icon") or tag.get("data-lucide") or tag.get("data-icon"))[:64]
            if composition_icon(raw_icon):
                kind, props = "icon", {"key": raw_icon}
            else:
                _diagnostic(report, "unsupported_icon_key", path, raw_icon)
                return None
        else:
            text = _sanitize_text(tag.get_text(" ", strip=True), report, path)[:2000]
            if not text:
                return None
            kind, props = "text", {"text": text}
    elif kind is None and tag.name == "svg":
        if tag.find("script") is not None:
            _diagnostic(report, "unsafe_svg_script_rejected", path)
            return None
        raw_icon = tag.get("data-r4-icon") or tag.get("data-lucide") or tag.get("data-icon")
        if raw_icon and composition_icon(str(raw_icon)[:64]):
            kind, props = "icon", {"key": str(raw_icon)[:64]}
        else:
            _diagnostic(report, "inline_svg_requires_asset_conversion", path)
            return None
    elif kind is None and tag.name in _CONTAINER_TAGS:
        kind = "menu" if tag.name == "nav" else "section" if tag.name == "section" else "container"
    elif kind is None:
        if tag.name in {"html", "body"}:
            kind = "container"
        else:
            text = _sanitize_text(tag.get_text(" ", strip=True), report, path)[:2000]
            if text and not tag.find(True, recursive=False):
                kind, props = "text", {"text": text}
            else:
                kind = "container"
                _diagnostic(report, "semantic_tag_mapped_to_container", path, tag.name)

    if kind == "logo":
        href = _safe_link(tag.get("href") or "/", page_link_map=page_link_map, html_path=html_path) or "/"
        if not href.startswith("/"):
            href = "/"
        props = {"text": _sanitize_text(tag.get_text(" ", strip=True), report, path)[:120] or "فروشگاه", "href": href}
    elif kind == "search":
        props = {"placeholder": _sanitize_text(str(tag.get("placeholder") or tag.get_text(" ", strip=True) or "جستجو..."), report, path)[:120]}
    elif kind in {"account", "cart"}:
        props = {"label": _sanitize_text(tag.get_text(" ", strip=True), report, path)[:120] or ("حساب کاربری" if kind == "account" else "سبد خرید")}
    elif kind in {"button", "menu_item", "social_link"}:
        href = _safe_link(tag.get("href") or "/", page_link_map=page_link_map, html_path=html_path) or "/"
        label = _sanitize_text(tag.get_text(" ", strip=True), report, path)[:240] or kind
        props = {"text": label, "href": href, "target": "_self"}
        raw_icon = tag.get("data-icon") or tag.get("data-lucide")
        if raw_icon and composition_icon(str(raw_icon)):
            props["icon"] = str(raw_icon)
    elif kind in {"divider", "spacer", "shape"}:
        props = {}
    elif kind in PRODUCT_ELEMENTS:
        if kind == "add_to_cart":
            props = {"label": _sanitize_text(tag.get_text(" ", strip=True), report, path)[:120] or "افزودن به سبد خرید"}
        elif kind == "product_image":
            object_fit = _declarations(tag.get("style", ""), variables).get("object-fit", (None, False))[0]
            props = {"objectFit": object_fit} if object_fit in {"cover", "contain", "fill", "none", "scale-down"} else {}
        else:
            props = {}
        if active_slot is not None:
            slot_tracker["used"].setdefault(active_slot, set()).add(kind)
    elif kind in COMMERCIAL_COMPONENTS:
        text = _sanitize_text(tag.get_text(" ", strip=True), report, path)
        props = {}
        if kind == "mobile_nav":
            explicit_label = _sanitize_text(str(tag.get("aria-label") or tag.get("data-label") or ""), report, path)
            props["label"] = explicit_label[:120] if explicit_label else "منو"
        elif kind in {"catalog_grid", "related_products"}:
            if tag.get("aria-label") or tag.get("data-label"):
                props["label"] = _sanitize_text(str(tag.get("aria-label") or tag.get("data-label")), report, path)[:120]
        elif text:
            props["label"] = text[:120]
        if tag.get("data-columns") and str(tag.get("data-columns")).isdigit():
            cols = int(tag.get("data-columns"))
            if 1 <= cols <= 6:
                props["columns"] = cols
        elif kind in {"catalog_grid", "related_products"}:
            css_cols = styles.get("base", {}).get("gridColumns")
            if isinstance(css_cols, int) and 1 <= css_cols <= 6:
                props["columns"] = css_cols
        if tag.get("data-empty-label"):
            props["empty_label"] = str(tag.get("data-empty-label"))[:180]
        if kind in {"catalog_grid", "related_products"}:
            raw_src = (tag.get("data-r4-source") or tag.get("data-source") or "").strip().lower()
            if raw_src in {"auto", "newest", "bestsellers", "discounted", "category", "brand", "collection"}:
                props["data_source"] = raw_src
            raw_limit = str(tag.get("data-r4-limit") or tag.get("data-limit") or "").strip()
            if raw_limit.isdigit():
                lim = int(raw_limit)
                if 1 <= lim <= 24:
                    props["limit"] = lim
            raw_slug = (tag.get("data-r4-source-slug") or tag.get("data-source-slug") or "").strip()
            if raw_slug:
                props["source_slug"] = raw_slug[:120]

    is_container = kind in {"container", "frame", "group", "section", "menu"}
    if is_container and not children:
        has_absolute_child = False
        for child in tag.children:
            if isinstance(child, NavigableString):
                text = str(child).strip()
                if text:
                    text_node = _text_node(text, counter, report, path)
                    if text_node is not None:
                        children.append(text_node)
            elif isinstance(child, Tag):
                converted = _build_v4_node(
                    child, rules=rules, variables=variables, files=files,
                    html_path=html_path, report=report, counter=counter,
                    page_link_map=page_link_map, slot_tracker=slot_tracker,
                    inherited_slot=active_slot, inherited_decls=next_inherited, depth=depth + 1,
                )
                if converted is not None:
                    if converted.get("styles", {}).get("base", {}).get("position") == "absolute":
                        has_absolute_child = True
                    children.append(converted)
        if has_absolute_child and layout_mode == "flex-col":
            layout_mode = "free"
        # Native-aware structural normalization: unwrap purely redundant unstyled single-child div wrappers
        if (
            tag.name == "div"
            and kind == "container"
            and not tag.get("id")
            and own_slot is None
            and not styles
            and not hidden
            and layout_mode == "flex-col"
            and len(children) == 1
        ):
            return children[0]
        children = _group_excess_tracks(children, f"html-node-{node_num}", layout_mode, report, path)

    if not is_container and styles:
        _leaf_forbidden_layout_keys = {"alignItems", "justifyContent", "flexWrap", "flow", "splitStack"}
        if kind not in {"catalog_grid", "related_products"}:
            _leaf_forbidden_layout_keys = _leaf_forbidden_layout_keys | {"gridColumns", "gridTracks", "gap"}
        cleaned_styles = {}
        emitted_norm = False
        for scope_k, scope_v in styles.items():
            if not isinstance(scope_v, dict):
                continue
            stripped = sorted(k for k in scope_v if k in _leaf_forbidden_layout_keys)
            if stripped:
                emitted_norm = True
                _diagnostic(
                    report,
                    "normalized_layout",
                    f"{html_path}:{path}",
                    f"{kind}: stripped container layout properties ({', '.join(stripped)})",
                )
            kept = {k: v for k, v in scope_v.items() if k not in _leaf_forbidden_layout_keys}
            if kept:
                cleaned_styles[scope_k] = kept
        if not emitted_norm and kind in {"catalog_grid", "related_products"} and layout_mode == "grid":
            _diagnostic(
                report,
                "normalized_layout",
                f"{html_path}:{path}",
                f"{kind}: normalized CSS grid display into responsive catalog grid columns",
            )
        styles = cleaned_styles

    node_dict = {
        "id": f"html-node-{node_num}",
        "name": _sanitize_text(str(tag.get("aria-label") or tag.get("id") or tag.name), report, path)[:100] or tag.name,
        "type": kind,
        "props": props,
        "styles": styles,
        "children": children,
        **({"layoutMode": layout_mode} if is_container else {}),
        **({"hidden": True} if hidden else {}),
    }
    if own_slot is not None and (is_container or kind in PRODUCT_ELEMENTS):
        node_dict["productSlot"] = own_slot
        slot_tracker["used"].setdefault(own_slot, set())
    return node_dict


def _group_excess_tracks(children, node_id, layout_mode, report, path):
    """Keep authored siblings in order within the native per-container budget."""
    if len(children) <= MAX_TRACKS:
        return children
    _diagnostic(report, "large_sibling_grouped", path)
    level = 0
    while len(children) > MAX_TRACKS:
        children = [
            {
                "id": f"{node_id}-group-{level}-{index}",
                "name": "گروه عناصر واردشده",
                "type": "container",
                "props": {},
                "styles": {},
                "children": children[index:index + MAX_TRACKS],
                "layoutMode": layout_mode,
            }
            for index in range(0, len(children), MAX_TRACKS)
        ]
        level += 1
    return children


def _build_page_tree(html, files, html_path, *, page_link_map, report, counter, slot_tracker):
    counter[1] = 0
    soup = BeautifulSoup(html, "html.parser")
    rules, variables = _collect_css(soup, files, html_path, report)
    body = soup.body or soup
    header_tag = body.find("header", recursive=False)
    footer_tag = body.find("footer", recursive=False)
    main_tag = body.find("main", recursive=False)
    body_styles, body_layout, body_inh = _computed(body, rules, variables, "base", report, "html.body")

    # Merge sole <main> wrapper directly into root container to avoid +2 redundant R4 depth
    other_body_tags = [
        c for c in body.children
        if isinstance(c, Tag) and c not in (header_tag, footer_tag, main_tag) and c.name not in _SKIP_TAGS
    ]
    if main_tag is not None and not other_body_tags:
        main_styles, main_layout, main_inh = _computed(
            main_tag, rules, variables, "base", report, "html.main", inherited_decls=body_inh,
        )
        root_styles = {**body_styles, **main_styles}
        root_layout = main_layout or body_layout
        root_inh = {**body_inh, **main_inh}
        source_children = list(main_tag.children)
    else:
        root_styles = body_styles
        root_layout = body_layout
        root_inh = body_inh
        source_children = [main_tag] if main_tag is not None else list(body.children)

    body_children = []
    for child in source_children:
        if child is header_tag or child is footer_tag:
            continue
        if isinstance(child, NavigableString):
            text = str(child).strip()
            if text:
                text_node = _text_node(text, counter, report, "html.body")
                if text_node is not None:
                    body_children.append(text_node)
        elif isinstance(child, Tag):
            converted = _build_v4_node(
                child, rules=rules, variables=variables, files=files,
                html_path=html_path, report=report, counter=counter,
                page_link_map=page_link_map, slot_tracker=slot_tracker,
                inherited_decls=root_inh,
            )
            if converted is not None:
                body_children.append(converted)

    def region_node(tag, name, suffix):
        if tag is None:
            return {
                "id": f"html-node-{suffix}-{counter[0]}",
                "name": name,
                "type": "container",
                "props": {},
                "styles": {},
                "children": [],
                "layoutMode": "flex-row",
            }
        counter[1] = 0
        node = _build_v4_node(
            tag, rules=rules, variables=variables, files=files,
            html_path=html_path, report=report, counter=counter,
            page_link_map=page_link_map, slot_tracker=slot_tracker,
            inherited_decls=body_inh,
        )

        if node is not None and direction in {"rtl", "ltr"}:
            node.setdefault("styles", {}).setdefault("base", {}).setdefault("direction", direction)
        return node

    locale = str(soup.html.get("lang", "") if soup.html else "").lower()
    direction = str(soup.html.get("dir", "") if soup.html else "").lower()
    if direction in {"rtl", "ltr"}:
        root_styles["direction"] = direction
    counter[0] += 1
    root_id = f"html-node-root-{counter[0]}"
    root_mode = root_layout.get("mode", "flex-col")
    root = {
        "id": root_id,
        "name": "محتوای صفحه",
        "type": "container",
        "props": {},
        "styles": {"base": root_styles} if root_styles else {},
        "children": _group_excess_tracks(body_children, root_id, root_mode, report, "html.main"),
        "layoutMode": root_mode,
    }
    title = _sanitize_text(soup.title.get_text(" ", strip=True) if soup.title else "", report, "html.title")
    typography = {}
    if root_styles.get("fontFamily"):
        typography["bodyFont"] = root_styles["fontFamily"]
    heading_tag = soup.find(["h1", "h2"])
    if heading_tag is not None:
        h_styles, _, _ = _computed(heading_tag, rules, variables, "base", [], "html.heading", inherited_decls=root_inh)
        if h_styles.get("fontFamily"):
            typography["headingFont"] = h_styles["fontFamily"]

    header_html = str(header_tag) if header_tag is not None else ""
    footer_html = str(footer_tag) if footer_tag is not None else ""
    return {
        "title": title,
        "root": root,
        "header_tag": header_tag,
        "footer_tag": footer_tag,
        "header_html": header_html,
        "footer_html": footer_html,
        "region_node": region_node,
        "variables": variables,
        "typography": typography,
        "locale": locale if locale in {"fa", "en"} else "fa",
        "direction": direction if direction in {"rtl", "ltr"} else "rtl",
    }



def _tree_has_commercial_components(node):
    if not isinstance(node, dict):
        return False
    if node.get("type") in COMMERCIAL_COMPONENTS:
        return True
    return any(_tree_has_commercial_components(child) for child in node.get("children") or ())


def build_v4_document_from_pages(pages_input, files=None, primary_html_path="index.html", *, report=None):
    """Build a single- or multi-page V4 interchange document from HTML pages."""
    files = files or {}
    if report is None:
        report = DiagnosticList()
    counter = [0, 0]
    slot_tracker = {"explicit": set(), "next": 0, "used": {}}
    page_link_map = {}
    page_role_meta = {}
    used_slugs = set()
    for path, _ in pages_input:
        try:
            raw_slug = _page_slug_from_path(path, primary_html_path)
        except ValueError as exc:
            raise HtmlImportError("invalid_page_route", path, source_file=path) from exc
        role = classify_page_role(raw_slug, path)
        native_slug = NATIVE_ROLE_CANONICAL_SLUGS.get(role) if path != primary_html_path else None
        slug = native_slug or raw_slug
        native_role = role if native_slug else None
        if slug in used_slugs:
            # Preflight continues probing blocked packages for independent compiler
            # errors. Conversion rejects these packages before reaching this code.
            native_role = None
            slug = f"/r4-preflight-page-{len(page_role_meta)}"
            while slug in used_slugs:
                slug += "-alias"
        used_slugs.add(slug)
        target_route = NATIVE_ROLE_ROUTES.get(role, slug) if native_role else slug
        page_link_map[path] = target_route
        page_link_map.setdefault(_package_page_route(path, primary_html_path), target_route)
        page_role_meta[path] = {
            "role": role,
            "handling": "r4_native_listing" if native_role and slug == "/products" else (
                "r4_native_role" if native_role else "r4_composition"
            ),
            "slug": slug,
            "native_role": native_role,
            "target_route": target_route,
        }

    built_pages = []
    all_variables = {}
    merged_typography = {}
    for path, html in pages_input:
        meta = page_role_meta[path]
        report.location = {"source_file": path, "page": meta["slug"]}
        built = _build_page_tree(
            html, files, path,
            page_link_map=page_link_map, report=report, counter=counter, slot_tracker=slot_tracker,
        )
        built["path"] = path
        built["slug"] = meta["slug"]
        built["role"] = meta["role"]
        built["handling"] = meta["handling"]
        built["native_role"] = meta["native_role"]
        built_pages.append(built)
        all_variables.update(built["variables"])
        for role_k, fam in built["typography"].items():
            merged_typography.setdefault(role_k, fam)

    primary = built_pages[0]
    report.location = {"source_file": primary["path"], "page": primary["slug"]}
    shared_header = primary["region_node"](primary["header_tag"], "هدر", "shared-header")
    shared_footer = primary["region_node"](primary["footer_tag"], "فوتر", "shared-footer")

    v4_pages = []
    for idx, page in enumerate(built_pages):
        report.location = {"source_file": page["path"], "page": page["slug"]}
        entry = {
            "id": "html-home" if idx == 0 else f"html-page-{idx}",
            "name": (page["title"] or ("خانه" if idx == 0 else page["slug"].strip("/")))[:80],
            "slug": page["slug"],
            "headerMode": "shared",
            "footerMode": "shared",
            "body": page["root"],
            **({"nativeRole": page["native_role"]} if page.get("native_role") else {}),
            **({"pageMode": "standard"} if page.get("native_role") in {"cart", "checkout", "login", "account", "orders", "wishlist", "not_found"} else {}),
        }
        if idx > 0 and page["header_tag"] is not None and page["header_html"] != primary["header_html"]:
            entry["headerMode"] = "override"
            entry["customHeader"] = page["region_node"](page["header_tag"], "هدر اختصاصی", f"hdr-{idx}")
        if idx > 0 and page["footer_tag"] is not None and page["footer_html"] != primary["footer_html"]:
            entry["footerMode"] = "override"
            entry["customFooter"] = page["region_node"](page["footer_tag"], "فوتر اختصاصی", f"ftr-{idx}")
        v4_pages.append(entry)

    colors = {}
    for key, value in all_variables.items():
        token = re.sub(r"[^a-z0-9_]+", "_", key.removeprefix("--").lower()).strip("_")
        color = _css_color(value)
        if token and re.fullmatch(r"[a-z][a-z0-9_]{0,47}", token) and color:
            colors[token] = color

    document = {
        "schemaVersion": "3.0-rastisi-universal-composition",
        "activePageId": "html-home",
        "pages": v4_pages,
        "sharedRegions": {
            "header": shared_header,
            "footer": shared_footer,
        },
        "designSystem": {"colors": colors, "typography": merged_typography},
        "components": [],
        "savedSections": [],
    }
    metadata = {"name": primary["title"][:120] or "قالب واردشده", "industry": "", "style": ""}
    product_slots = [
        {"slot": slot, "elements": sorted(elems)}
        for slot, elems in sorted(slot_tracker["used"].items())
    ]
    page_settings = {
        page["slug"]: {"locale": page["locale"], "direction": page["direction"]} for page in built_pages
    }
    return {"draftDoc": document, "page_document_settings": page_settings, **metadata}, report, counter[0], product_slots


def build_v4_document_from_html(html, files=None, html_path="index.html"):
    """Build the V4 interchange shape from HTML without persisting any assets."""
    imported, report, node_count, _ = build_v4_document_from_pages([(html_path, html)], files, html_path)
    return imported, report, node_count


def _native_metrics(document):
    native_nodes = 0
    max_depth = 0
    for region in document.get("regions", {}).values():
        nodes = region.get("nodes", {})
        native_nodes += len(nodes)
        def walk(nid, d):
            nonlocal max_depth
            if d > max_depth:
                max_depth = d
            for cid in nodes[nid].get("children", ()):
                walk(cid, d + 1)
        walk(region["root"], 1)
    serialized_bytes = len(json.dumps(document, ensure_ascii=False, allow_nan=False).encode("utf-8"))
    return native_nodes, max_depth, serialized_bytes


def measure_page_source_budget(html: str) -> dict:
    """Authoritative source-budget accounting matching _build_page_tree / _build_v4_node / _text_node.

    Distinguishes:
      - raw_html_elements: total non-skipped HTML tags inside <body>
      - independent_text_nodes: non-empty direct NavigableStrings inside containers converted by _text_node()
      - effective_source_nodes: exact max per-region/body compiler source nodes counted against MAX_HTML_NODES_PER_PAGE
      - total_page_source_nodes: combined body + header + footer compiler source nodes
      - source_depth: exact compiler recursion depth
    """
    soup = BeautifulSoup(html, "html.parser")
    body = soup.body or soup
    raw_html_elements = len([t for t in body.find_all(True) if t.name not in _SKIP_TAGS])
    header_tag = body.find("header", recursive=False)
    footer_tag = body.find("footer", recursive=False)
    main_tag = body.find("main", recursive=False)
    other_body_tags = [
        c for c in body.children
        if isinstance(c, Tag) and c not in (header_tag, footer_tag, main_tag) and c.name not in _SKIP_TAGS
    ]
    if main_tag is not None and not other_body_tags:
        body_children = list(main_tag.children)
    else:
        body_children = [main_tag] if main_tag is not None else list(body.children)

    def _measure_subtree(children_iter, *, exclude_tags=()):
        visited_els = 0
        indep_texts = 0
        max_d = 0
        overflow = None
        deepest = None

        def _is_leaf_element(tag):
            explicit = _explicit_element_kind(tag)
            if explicit is not None:
                return explicit not in {"container", "frame", "group", "section", "menu"}
            if tag.name in {"h1", "h2", "h3", "h4", "img", "hr", "input", "button", "a"}:
                return True
            if tag.name in _TEXT_TAGS and not any(isinstance(c, Tag) and c.name not in _SKIP_TAGS for c in tag.children):
                return True
            return False

        def walk(node, depth):
            nonlocal visited_els, indep_texts, max_d, overflow, deepest
            if isinstance(node, NavigableString):
                if str(node).strip():
                    indep_texts += 1
                    total_now = visited_els + indep_texts
                    if total_now > MAX_HTML_NODES_PER_PAGE and overflow is None:
                        parent = getattr(node, "parent", None)
                        overflow = (
                            getattr(parent, "name", "text"),
                            getattr(parent, "sourceline", None),
                            getattr(parent, "sourcepos", None),
                            "effective_source_nodes",
                        )
                return
            if not isinstance(node, Tag) or node.name in _SKIP_TAGS or node in exclude_tags:
                return
            visited_els += 1
            if depth > max_d:
                max_d = depth
                deepest = (node.name, getattr(node, "sourceline", None), getattr(node, "sourcepos", None))
            total_now = visited_els + indep_texts
            if total_now > MAX_HTML_NODES_PER_PAGE and overflow is None:
                overflow = (node.name, getattr(node, "sourceline", None), getattr(node, "sourcepos", None), "effective_source_nodes")
            if depth > MAX_HTML_DEPTH and overflow is None:
                overflow = (node.name, getattr(node, "sourceline", None), getattr(node, "sourcepos", None), "source_depth")
            if _is_leaf_element(node):
                return
            for ch in node.children:
                walk(ch, depth + 1)

        for ch in children_iter:
            walk(ch, 1)
        return {
            "visited_elements": visited_els,
            "independent_text_nodes": indep_texts,
            "effective_source_nodes": visited_els + indep_texts,
            "source_depth": max_d,
            "overflow": overflow,
            "deepest": deepest,
        }

    body_m = _measure_subtree(body_children, exclude_tags=(header_tag, footer_tag))
    header_m = _measure_subtree([header_tag]) if header_tag is not None else {"visited_elements": 0, "independent_text_nodes": 0, "effective_source_nodes": 0, "source_depth": 0, "overflow": None, "deepest": None}
    footer_m = _measure_subtree([footer_tag]) if footer_tag is not None else {"visited_elements": 0, "independent_text_nodes": 0, "effective_source_nodes": 0, "source_depth": 0, "overflow": None, "deepest": None}

    max_region = max((body_m, header_m, footer_m), key=lambda m: m["effective_source_nodes"])
    max_depth_region = max((body_m, header_m, footer_m), key=lambda m: m["source_depth"])
    overflow = body_m["overflow"] or header_m["overflow"] or footer_m["overflow"]
    return {
        "raw_html_elements": raw_html_elements,
        "independent_text_nodes": body_m["independent_text_nodes"] + header_m["independent_text_nodes"] + footer_m["independent_text_nodes"],
        "effective_source_nodes": max_region["effective_source_nodes"],
        "body_source_nodes": body_m["effective_source_nodes"],
        "header_source_nodes": header_m["effective_source_nodes"],
        "footer_source_nodes": footer_m["effective_source_nodes"],
        "total_page_source_nodes": body_m["effective_source_nodes"] + header_m["effective_source_nodes"] + footer_m["effective_source_nodes"],
        "source_depth": max_depth_region["source_depth"],
        "overflow_element": overflow[0] if overflow else None,
        "overflow_line": overflow[1] if overflow else None,
        "overflow_column": overflow[2] if overflow else None,
        "overflow_budget_type": overflow[3] if overflow else None,
        "deepest_element": max_depth_region["deepest"][0] if max_depth_region["deepest"] else None,
        "deepest_line": max_depth_region["deepest"][1] if max_depth_region["deepest"] else None,
        "deepest_column": max_depth_region["deepest"][2] if max_depth_region["deepest"] else None,
    }


def _scan_package_autonomous_diagnostics(pages_input, files, primary_path, *, diagnostic_sink=None):
    """Inspect every HTML page independently using authoritative compiler source accounting."""
    blocking = []
    warnings = DiagnosticList(sink=diagnostic_sink)
    page_budgets = {}
    file_keys = set(files.keys())
    routes_by_source = {}
    for filename, _ in pages_input:
        try:
            routes_by_source[filename] = _package_page_route(filename, primary_path)
        except ValueError:
            continue  # Reported by _package_route_errors.
    page_routes = set(routes_by_source.values())
    total_package_effective = 0

    for p_path, html in pages_input:
        soup = BeautifulSoup(html, "html.parser")
        body = soup.body or soup
        route = routes_by_source.get(p_path, "/" + PurePosixPath(p_path).stem)
        role = classify_page_role(route, p_path)
        page_slug = NATIVE_ROLE_CANONICAL_SLUGS.get(role, route)
        base_dir = posixpath.dirname(p_path)

        budget = measure_page_source_budget(html)
        page_budgets[p_path] = budget
        total_package_effective += budget["total_page_source_nodes"]

        # 1. Authoritative per-page effective source node budget check
        if budget["effective_source_nodes"] > MAX_HTML_NODES_PER_PAGE:
            blocking.append({
                **describe_import_error("html_structure_limit", p_path),
                "budget_type": "effective_source_nodes",
                "source_file": p_path,
                "page": page_slug,
                "page_role": role,
                "source_element": budget["overflow_element"] or "body",
                "line": budget["overflow_line"],
                "column": budget["overflow_column"],
                "unsupported_property": "effective_source_nodes",
                "actual_value": budget["effective_source_nodes"],
                "allowed_value": MAX_HTML_NODES_PER_PAGE,
                "raw_html_elements": budget["raw_html_elements"],
                "independent_text_nodes": budget["independent_text_nodes"],
                "native_mapping": None,
                "reason_fa": (
                    f"تعداد گره‌های موثر کامپایلر در فایل {p_path} برابر {budget['effective_source_nodes']} "
                    f"(عناصر HTML خام: {budget['raw_html_elements']}، گره‌های متنی مستقل: {budget['independent_text_nodes']}) است "
                    f"که از سقف مجاز هر صفحه ({MAX_HTML_NODES_PER_PAGE}) بیشتر است."
                ),
                "reason_en": (
                    f"Effective compiler source nodes in {p_path} is {budget['effective_source_nodes']} "
                    f"(raw HTML elements: {budget['raw_html_elements']}, independent text nodes: {budget['independent_text_nodes']}), "
                    f"exceeding the per-page limit ({MAX_HTML_NODES_PER_PAGE})."
                ),
                "suggestion_fa": (
                    f"لایه‌های wrapper اضافی یا کارت‌های تکراری در {p_path} را ساده کنید و متن‌های آزاد درون کانتینرها را درون تگ <p> یا <span> قرار دهید تا گره‌های موثر صفحه به {MAX_HTML_NODES_PER_PAGE} یا کمتر برسد."
                ),
                "suggestion_en": (
                    f"Simplify redundant wrapper containers or repeated static cards in {p_path} and wrap bare text inside <p>/<span> so effective compiler source nodes are <= {MAX_HTML_NODES_PER_PAGE}."
                ),
            })

        # 1b. Authoritative per-page source depth check
        if budget["source_depth"] > MAX_HTML_DEPTH:
            blocking.append({
                **describe_import_error("html_structure_limit", p_path),
                "budget_type": "source_depth",
                "source_file": p_path,
                "page": page_slug,
                "page_role": role,
                "source_element": budget["deepest_element"] or "div",
                "line": budget["deepest_line"],
                "column": budget["deepest_column"],
                "unsupported_property": "source_depth",
                "actual_value": budget["source_depth"],
                "allowed_value": MAX_HTML_DEPTH,
                "native_mapping": None,
                "reason_fa": f"عمق تودرتویی ساختار HTML در فایل {p_path} ({budget['source_depth']} لایه) از سقف مجاز ({MAX_HTML_DEPTH} لایه) بیشتر است.",
                "reason_en": f"HTML nesting depth in {p_path} ({budget['source_depth']} levels) exceeds the allowed depth ({MAX_HTML_DEPTH}).",
                "suggestion_fa": f"تودرتویی تگ‌های <div>/<section> در {p_path} را مسطح‌تر کنید تا عمق به {MAX_HTML_DEPTH} یا کمتر برسد.",
                "suggestion_en": f"Flatten nested wrapper elements in {p_path} so nesting depth is <= {MAX_HTML_DEPTH}.",
            })

        # 2. Check prohibited tags (<script>, <iframe>, <object>, <embed>) with line/col
        for bad_tag in soup.find_all(["script", "iframe", "frame", "object", "embed"]):
            warnings.append({
                "code": "stripped_tag",
                "path": f"{p_path}:{bad_tag.name}",
                "detail": bad_tag.name,
                "severity": "unsupported",
                "source_file": p_path,
                "page": page_slug,
                "page_role": role,
                "source_element": bad_tag.name,
                "line": getattr(bad_tag, "sourceline", None),
                "column": getattr(bad_tag, "sourcepos", None),
                "unsupported_property": f"<{bad_tag.name}>",
                "actual_value": f"<{bad_tag.name}>",
                "allowed_value": "semantic static HTML without scripts or iframes",
                "native_mapping": None,
                "reason_fa": f"تگ غیرمجاز <{bad_tag.name}> در فایل {p_path} به دلایل امنیتی حذف می‌شود.",
                "reason_en": f"Prohibited <{bad_tag.name}> tag in {p_path} is stripped for security.",
                "suggestion_fa": f"تگ <{bad_tag.name}> را حذف کرده و از نشانگرهای بومی R4 استفاده کنید.",
                "suggestion_en": f"Remove <{bad_tag.name}> and rely on native R4 commercial markers.",
            })

        for form in body.find_all("form"):
            if (
                form.select_one('input[type="search" i]') is not None
                and form.select_one('input:not([type="search" i]), textarea, select') is None
            ):
                continue
            warnings.append({
                "code": "unsupported_form_submission",
                "path": f"{p_path}:form",
                "severity": "unsupported",
                "source_file": p_path,
                "page": page_slug,
                "page_role": role,
                "source_element": "form",
                "line": form.sourceline,
                "column": form.sourcepos,
                "requirement_id": "IMPORT-001",
                "unsupported_property": "form submission",
                "native_mapping": None,
                "reason_fa": "عملیات ارسال فرم HTML در تبدیل به R4 منتقل نمی‌شود.",
                "reason_en": "The uploaded HTML form's submission behavior is not imported.",
                "suggestion_fa": "به صفحه محتوای منتشرشده همان فروشگاه با فرم تماس فعال پیوند دهید.",
                "suggestion_en": "Link to the current store's published /pages/<slug>/ page with its contact form enabled.",
            })

        # 3. Check local <img> media existence
        for img in body.find_all("img"):
            src = (img.get("src") or "").strip()
            if not src or src.startswith("data:image/"):
                continue
            if src.startswith(("http://", "https://", "//")):
                warnings.append({
                    "code": "external_media_url",
                    "path": f"{p_path}:img",
                    "detail": src,
                    "severity": "warning",
                    "source_file": p_path,
                    "page": page_slug,
                    "page_role": role,
                    "source_element": "img",
                    "line": getattr(img, "sourceline", None),
                    "column": getattr(img, "sourcepos", None),
                    "unsupported_property": "src",
                    "actual_value": src,
                    "allowed_value": "local relative image in assets/ (PNG, JPEG, WebP)",
                    "native_mapping": "image.props.asset_id",
                    "reason_fa": f"تصویر خارجی «{src}» در {p_path} به‌صورت محلی در بسته وجود ندارد.",
                    "reason_en": f"External image URL '{src}' in {p_path} is not bundled locally in the archive.",
                    "suggestion_fa": "تصویر را در پوشه محلی assets/ قرار دهید و با مسیر نسبی ارجاع دهید.",
                    "suggestion_en": "Bundle the raster image locally inside assets/ and reference it via a relative path.",
                })
                continue
            resolved = posixpath.normpath(posixpath.join(base_dir, unquote(src).split("?", 1)[0].split("#", 1)[0]))
            if resolved not in file_keys and src.lstrip("./") not in file_keys:
                warnings.append({
                    "code": "missing_local_media",
                    "path": f"{p_path}:img",
                    "detail": src,
                    "severity": "warning",
                    "source_file": p_path,
                    "page": page_slug,
                    "page_role": role,
                    "source_element": "img",
                    "line": getattr(img, "sourceline", None),
                    "column": getattr(img, "sourcepos", None),
                    "unsupported_property": "src",
                    "actual_value": src,
                    "allowed_value": "existing local PNG/JPEG/WebP file in archive",
                    "native_mapping": "image.props.asset_id",
                    "reason_fa": f"فایل تصویر «{src}» که در {p_path} ارجاع شده در بسته ZIP یافت نشد.",
                    "reason_en": f"Local image '{src}' referenced in {p_path} was not found in the archive.",
                    "suggestion_fa": f"فایل «{src}» را به بسته اضافه کنید یا مسیر آن را اصلاح نمایید.",
                    "suggestion_en": f"Add '{src}' to the archive or correct the relative src path.",
                })

        # 4. Check navigation <a href> destinations
        for anchor in body.find_all("a"):
            href = (anchor.get("href") or "").strip()
            if not href or href.startswith(("#", "https://", "mailto:", "tel:")):
                continue
            if href.lower().startswith(("javascript:", "vbscript:", "data:")):
                warnings.append({
                    "code": "unsafe_url",
                    "path": f"{p_path}:a",
                    "detail": href,
                    "severity": "unsupported",
                    "source_file": p_path,
                    "page": page_slug,
                    "page_role": role,
                    "source_element": "a",
                    "line": getattr(anchor, "sourceline", None),
                    "column": getattr(anchor, "sourcepos", None),
                    "unsupported_property": "href",
                    "actual_value": href,
                    "allowed_value": "relative .html, canonical RastiSi route, or https:// URL",
                    "native_mapping": "link.props.link",
                    "reason_fa": f"لینک ناامن «{href}» در {p_path} مجاز نیست.",
                    "reason_en": f"Unsafe href '{href}' in {p_path} is not permitted.",
                    "suggestion_fa": "از مسیر نسبی صفحه یا مسیر کانونیکال راستی‌سی استفاده کنید.",
                    "suggestion_en": "Use a valid relative .html path, canonical RastiSi route, or https:// URL.",
                })
            else:
                try:
                    href_path = urlsplit(href).path
                except ValueError:
                    continue  # The HTML compiler rejects malformed URLs.
                if not href_path.lower().endswith((".html", ".htm")):
                    continue
                resolved = posixpath.normpath(posixpath.join(base_dir, href_path))
                try:
                    canonical_target = normalize_canonical_route(href_path)[0]
                except ValueError:
                    canonical_target = None
                if (
                    resolved not in file_keys and href_path.lstrip("/") not in file_keys
                    and (not href_path.startswith("/") or canonical_target not in page_routes)
                ):
                    warnings.append({
                        "code": "broken_internal_link",
                        "path": f"{p_path}:a",
                        "detail": href,
                        "severity": "warning",
                        "source_file": p_path,
                        "page": page_slug,
                        "page_role": role,
                        "source_element": "a",
                        "line": getattr(anchor, "sourceline", None),
                        "column": getattr(anchor, "sourcepos", None),
                        "unsupported_property": "href",
                        "actual_value": href,
                        "allowed_value": "existing .html page in package or canonical RastiSi route",
                        "native_mapping": "link.props.link",
                        "reason_fa": f"لینک داخلی «{href}» در {p_path} به فایلی اشاره می‌کند که در بسته وجود ندارد.",
                        "reason_en": f"Internal link '{href}' in {p_path} points to a file not present in the archive.",
                        "suggestion_fa": f"فایل «{href}» را به بسته اضافه کنید یا لینک را به مسیر کانونیکال راستی‌سی تغییر دهید.",
                        "suggestion_en": f"Add '{href}' to the package or point the link to a canonical RastiSi route.",
                    })

    if total_package_effective > MAX_PACKAGE_SOURCE_NODES:
        blocking.append({
            **describe_import_error("html_structure_limit", "package"),
            "budget_type": "package_source_nodes",
            "source_file": "package",
            "page": "package",
            "page_role": "package",
            "source_element": "package",
            "line": None,
            "column": None,
            "unsupported_property": "package_source_nodes",
            "actual_value": total_package_effective,
            "allowed_value": MAX_PACKAGE_SOURCE_NODES,
            "native_mapping": None,
            "reason_fa": f"مجموع گره‌های موثر کامپایلر کل بسته ({total_package_effective}) از سقف مجاز ({MAX_PACKAGE_SOURCE_NODES}) بیشتر است.",
            "reason_en": f"Total package effective compiler source nodes ({total_package_effective}) exceeds the allowed limit ({MAX_PACKAGE_SOURCE_NODES}).",
            "suggestion_fa": f"تعداد صفحات یا گره‌های تکرارشونده را کاهش دهید تا مجموع کل بسته ≤ {MAX_PACKAGE_SOURCE_NODES} شود.",
            "suggestion_en": f"Reduce repeated sections or page count so total package effective source nodes are <= {MAX_PACKAGE_SOURCE_NODES}.",
        })

    return blocking, warnings, page_budgets


def _measure_v4_tree_stats(node, depth=1):
    """Measure V4 tree node count and estimated native R4 depth (each container adds 1 cell level)."""
    if not isinstance(node, dict):
        return 0, depth
    children = node.get("children") or []
    is_container = node.get("type") in {"container", "frame", "group", "section", "menu"}
    step = 2 if is_container and children else 1
    total = 1 + (len(children) if is_container and children else 0)
    max_d = depth + (1 if is_container and children else 0)
    for ch in children:
        c_nodes, c_depth = _measure_v4_tree_stats(ch, depth + step)
        total += c_nodes
        if c_depth > max_d:
            max_d = c_depth
    return total, max_d



def _sanitize_css_for_safe_preview(css_text: str, *, base_dir: str, files: dict[str, bytes]) -> str:
    """Strip unsafe CSS constructs and inline local raster images as data URIs."""
    import base64 as _b64

    cleaned = re.sub(r"@import\b[^;\n]*;?", "", css_text, flags=re.IGNORECASE)
    cleaned = re.sub(r"expression\s*\([^)]*\)", "none", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"(?:javascript|vbscript)\s*:", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"(?:behavior|-moz-binding)\s*:[^;\n]*;?", "", cleaned, flags=re.IGNORECASE)

    def _replace_url(match):
        raw = match.group(1).strip().strip("'\"")
        if not raw or raw.startswith(("data:image/", "#")):
            return match.group(0)
        if re.match(r"^(?:https?:|//|javascript:|vbscript:|data:)", raw, flags=re.IGNORECASE):
            return "url('')"
        resolved = _resolve_package_path(base_dir, raw)
        blob = files.get(resolved)
        if not blob:
            return "url('')"
        mime = _sniff_safe_raster_mime(blob)
        if not mime:
            return "url('')"
        return f"url('data:{mime};base64,{_b64.b64encode(blob).decode('ascii')}')"

    return re.sub(r"url\(([^)]+)\)", _replace_url, cleaned, flags=re.IGNORECASE)


def _sniff_safe_raster_mime(blob: bytes) -> str | None:
    if blob.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if blob.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(blob) >= 12 and blob[:4] == b"RIFF" and blob[8:12] == b"WEBP":
        return "image/webp"
    return None


def _resolve_package_path(base_dir: str, ref: str) -> str:
    clean_ref = ref.split("#", 1)[0].split("?", 1)[0].strip()
    if clean_ref.startswith("/"):
        joined = clean_ref.lstrip("/")
    elif base_dir and base_dir != ".":
        joined = f"{base_dir}/{clean_ref}"
    else:
        joined = clean_ref
    parts = []
    for part in joined.replace("\\", "/").split("/"):
        if not part or part == ".":
            continue
        if part == "..":
            if parts:
                parts.pop()
        else:
            parts.append(part)
    return "/".join(parts)


def _sanitize_original_html_for_comparison(page_path: str, html_text: str, files: dict[str, bytes]) -> str:
    """Produce a strictly script-free, self-contained HTML snapshot for safe side-by-side comparison."""
    import base64 as _b64
    from html import escape as _escape
    from html.parser import HTMLParser

    base_dir = str(PurePosixPath(page_path).parent)
    if base_dir == ".":
        base_dir = ""

    DROP_WITH_CONTENT = {"script", "iframe", "object", "embed", "applet", "noscript"}
    VOID_TAGS = {
        "area", "base", "br", "col", "embed", "hr", "img", "input",
        "link", "meta", "param", "source", "track", "wbr",
    }

    class _SafePreviewSanitizer(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=False)
            self.out = []
            self.skip_depth = 0
            self.in_style = False
            self.style_buf = []

        def handle_decl(self, decl):
            if decl.lower().startswith("doctype"):
                self.out.append(f"<!{decl}>")

        def handle_starttag(self, tag, attrs):
            t = tag.lower()
            if self.skip_depth > 0:
                if t in DROP_WITH_CONTENT:
                    self.skip_depth += 1
                return
            if t in DROP_WITH_CONTENT:
                if t not in VOID_TAGS:
                    self.skip_depth = 1
                return
            if t == "base":
                return
            attr_map = {k.lower(): (v or "") for k, v in attrs}
            if t == "meta" and attr_map.get("http-equiv", "").strip().lower() == "refresh":
                return
            if t == "link":
                rel = attr_map.get("rel", "").lower()
                href = attr_map.get("href", "").strip()
                if "stylesheet" in rel and href and not re.match(r"^(?:https?:|//|data:|javascript:)", href, flags=re.IGNORECASE):
                    resolved = _resolve_package_path(base_dir, href)
                    css_bytes = files.get(resolved)
                    if css_bytes:
                        css_str = css_bytes.decode("utf-8", errors="replace")
                        css_base = str(PurePosixPath(resolved).parent)
                        safe_css = _sanitize_css_for_safe_preview(
                            css_str, base_dir="" if css_base == "." else css_base, files=files,
                        )
                        self.out.append(f"<style>{safe_css}</style>")
                return
            if t == "style":
                self.in_style = True
                self.style_buf = []
                return

            safe_attrs = []
            for k, v in attrs:
                kl = k.lower()
                if kl.startswith("on") or kl in {"srcdoc", "formaction"}:
                    continue
                val = v or ""
                if kl in {"href", "src", "action", "xlink:href"}:
                    stripped = val.strip()
                    if re.match(r"^(?:javascript:|vbscript:|data:text/html)", stripped, flags=re.IGNORECASE):
                        continue
                    if t == "img" and kl == "src" and stripped and not stripped.startswith("data:image/"):
                        if re.match(r"^(?:https?:|//)", stripped, flags=re.IGNORECASE):
                            continue
                        resolved = _resolve_package_path(base_dir, stripped)
                        blob = files.get(resolved)
                        mime = _sniff_safe_raster_mime(blob) if blob else None
                        if mime:
                            val = f"data:{mime};base64,{_b64.b64encode(blob).decode('ascii')}"
                        else:
                            continue
                if kl == "style":
                    val = _sanitize_css_for_safe_preview(val, base_dir=base_dir, files=files)
                safe_attrs.append(f' {kl}="{_escape(val, quote=True)}"')
            self.out.append(f"<{t}{''.join(safe_attrs)}>")

        def handle_endtag(self, tag):
            t = tag.lower()
            if self.skip_depth > 0:
                if t in DROP_WITH_CONTENT:
                    self.skip_depth -= 1
                return
            if t == "style" and self.in_style:
                safe_css = _sanitize_css_for_safe_preview("".join(self.style_buf), base_dir=base_dir, files=files)
                self.out.append(f"<style>{safe_css}</style>")
                self.in_style = False
                self.style_buf = []
                return
            if t in VOID_TAGS or t in DROP_WITH_CONTENT or t == "base":
                return
            self.out.append(f"</{t}>")

        def handle_data(self, data):
            if self.skip_depth > 0:
                return
            if self.in_style:
                self.style_buf.append(data)
            else:
                self.out.append(data)

        def handle_entityref(self, name):
            if self.skip_depth > 0:
                return
            if self.in_style:
                self.style_buf.append(f"&{name};")
            else:
                self.out.append(f"&{name};")

        def handle_charref(self, name):
            if self.skip_depth > 0:
                return
            if self.in_style:
                self.style_buf.append(f"&#{name};")
            else:
                self.out.append(f"&#{name};")

    parser = _SafePreviewSanitizer()
    parser.feed(html_text)
    parser.close()
    return "".join(parser.out)


def _analyze_html_package_internal(upload, *, include_preview_bundle=False, diagnostic_sink=None):
    """Core autonomous preflight validator shared by Master Studio and Customer Studio."""
    from ..composition_schema import validate_commercial_publication_requirements
    from . import authoring_contract

    package_sha256 = compute_upload_sha256(upload)
    pages_input, files, primary_path = read_html_package_pages(upload)
    asset_paths = sorted(
        path for path in files
        if not path.lower().endswith((".html", ".htm", ".css"))
    )

    scan_blocking, scan_warnings, page_budgets = _scan_package_autonomous_diagnostics(
        pages_input, files, primary_path, diagnostic_sink=diagnostic_sink,
    )
    route_errors = _package_route_errors(pages_input, primary_path)
    blocking_errors = [*scan_blocking, *route_errors]
    diagnostics = DiagnosticList(sink=diagnostic_sink, enrich=True)
    node_count = sum(b["total_page_source_nodes"] for b in page_budgets.values())
    product_slots = []
    imported = None
    native_doc = None
    native_nodes = None
    native_depth = None
    serialized_bytes = None
    analysis_complete = False
    diagnostics_incomplete_reason = None
    symbolic_assets = {}
    symbolic_data_uris = {}

    try:
        imported, diagnostics, node_count, product_slots = build_v4_document_from_pages(
            pages_input, files, primary_path, report=diagnostics,
        )
    except HtmlImportError as exc:
        src_file = exc.source_file or primary_path
        src_slug = "/" if src_file == primary_path else "/" + PurePosixPath(src_file).stem
        src_role = classify_page_role(src_slug, src_file)
        b_type = exc.budget_type or ("effective_source_nodes" if exc.code in {"html_structure_limit", "html_node_limit"} else exc.code)
        actual_val = exc.actual_value
        if actual_val is None and src_file in page_budgets:
            actual_val = page_budgets[src_file]["source_depth"] if b_type == "source_depth" else page_budgets[src_file]["effective_source_nodes"]
        allowed_val = exc.allowed_value or (
            MAX_HTML_DEPTH if b_type == "source_depth" else (
                MAX_PACKAGE_SOURCE_NODES if b_type == "package_source_nodes" else MAX_HTML_NODES_PER_PAGE
            )
        )
        already = any(b.get("source_file") == src_file and b.get("budget_type") == b_type for b in blocking_errors)
        if not already:
            blocking_errors.append({
                **describe_import_error(exc.code, exc.path),
                "budget_type": b_type,
                "source_file": src_file,
                "page": src_slug,
                "page_role": src_role,
                "source_element": exc.path,
                "line": exc.line,
                "column": exc.column,
                "actual_value": actual_val,
                "allowed_value": allowed_val,
            })
        diagnostics_incomplete_reason = f"HTML compilation stopped on {src_file} due to {b_type} limit; native R4 compilation did not complete."

    if imported is not None:
        def symbolic_importer(source, path):
            if source not in symbolic_assets:
                asset_id = len(symbolic_assets) + 1
                symbolic_assets[source] = asset_id
                if include_preview_bundle and isinstance(source, str) and source.startswith("data:image/"):
                    symbolic_data_uris[asset_id] = source
            return symbolic_assets[source]

        try:
            _, native_doc = convert_v4_template(
                imported, import_image=symbolic_importer, product_slots={},
            )
            validate_composition(native_doc, asset_ids=set(symbolic_assets.values()))
            validate_commercial_publication_requirements(native_doc)
            native_nodes, native_depth, serialized_bytes = _native_metrics(native_doc)
            analysis_complete = True
        except CompositionError as exc:
            err = describe_import_error(exc.code, exc.path)
            src_file = primary_path
            page_role = "home"
            page_slug = "/"
            est_nodes, est_depth = None, None
            m_page = re.match(r"^pages\.(\d+)\.", str(exc.path or ""))
            if m_page:
                p_idx = int(m_page.group(1))
                if 0 <= p_idx < len(pages_input):
                    src_file = pages_input[p_idx][0]
                    page_slug = imported["draftDoc"]["pages"][p_idx]["slug"]
                    page_role = classify_page_role(page_slug, src_file)
                    est_nodes, est_depth = _measure_v4_tree_stats(imported["draftDoc"]["pages"][p_idx].get("body"))
            path_depth = str(exc.path or "").count(".children.")
            budget_type = "native_nodes"
            actual_val = est_nodes
            allowed_val = NATIVE_MAX_NODES
            if exc.code == "depth_limit" or (exc.code == "v4_node_limit" and (est_depth or 0) > NATIVE_MAX_DEPTH):
                budget_type = "native_depth"
                actual_val = max(est_depth or 0, path_depth * 2)
                allowed_val = NATIVE_MAX_DEPTH
            elif exc.code == "document_size_limit":
                budget_type = "serialized_bytes"
                actual_val = len(json.dumps(imported, ensure_ascii=False).encode("utf-8"))
                allowed_val = NATIVE_MAX_BYTES
            elif exc.code in {"v4_node_limit", "node_limit"}:
                total_est = sum(_measure_v4_tree_stats(pg.get("body"))[0] for pg in imported["draftDoc"]["pages"])
                actual_val = max(total_est, est_nodes or 0)
                allowed_val = NATIVE_MAX_NODES
            else:
                budget_type = exc.code
                actual_val = exc.path
                allowed_val = None
            err.update({
                "budget_type": budget_type,
                "source_file": src_file,
                "page": page_slug,
                "page_role": page_role,
                "source_element": exc.path,
                "actual_value": actual_val,
                "allowed_value": allowed_val,
                "reason_fa": (
                    f"محدودیت ساختار بومی R4 ({budget_type}) در فایل {src_file} نقض شد: مقدار اندازه‌گیری‌شده {actual_val}، سقف مجاز {allowed_val}."
                    if allowed_val is not None else err["message_fa"]
                ),
                "reason_en": (
                    f"Native R4 budget ({budget_type}) exceeded in {src_file}: measured {actual_val}, allowed {allowed_val}."
                    if allowed_val is not None else err["message_en"]
                ),
            })
            blocking_errors.append(err)
            diagnostics_incomplete_reason = f"Native R4 compilation stopped on {src_file} ({budget_type}: {actual_val} > {allowed_val})."

    room = MAX_DIAGNOSTICS - len(scan_warnings)
    enriched_diagnostics = [
        {"requirement_id": _diagnostic_requirement(entry["code"]), **entry} for entry in scan_warnings
    ] + _enrich_diagnostics(diagnostics[:room])
    blocking_errors = [
        {"requirement_id": _diagnostic_requirement(entry["code"]), **entry} for entry in blocking_errors
    ]

    if imported is not None:
        pages_summary = [
            {
                "path": p_path,
                "slug": page["slug"],
                "name": page["name"],
                "role": classify_page_role(page["slug"], p_path),
                "handling": "r4_native_listing" if page["slug"] == "/products" else ("r4_native_role" if page.get("nativeRole") else "r4_composition"),
                "target_route": NATIVE_ROLE_ROUTES.get(classify_page_role(page["slug"], p_path), page["slug"]),
                "raw_html_elements": page_budgets[p_path]["raw_html_elements"],
                "independent_text_nodes": page_budgets[p_path]["independent_text_nodes"],
                "effective_source_nodes": page_budgets[p_path]["effective_source_nodes"],
                "source_depth": page_budgets[p_path]["source_depth"],
            }
            for (p_path, _), page in zip(pages_input, imported["draftDoc"]["pages"], strict=True)
        ]
        meta_out = {
            "name": imported["name"],
            "industry": imported.get("industry", ""),
            "style": imported.get("style", ""),
        }
        design_system = imported["draftDoc"].get("designSystem", {})
    else:
        pages_summary = [
            {
                "path": p_path,
                "slug": "/" if p_path.endswith("index.html") else "/" + PurePosixPath(p_path).stem,
                "name": PurePosixPath(p_path).stem,
                "role": classify_page_role("/" if p_path.endswith("index.html") else "/" + PurePosixPath(p_path).stem, p_path),
                "handling": "uncompiled",
                "target_route": NATIVE_ROLE_ROUTES.get(classify_page_role("/" if p_path.endswith("index.html") else "/" + PurePosixPath(p_path).stem, p_path), "/" + PurePosixPath(p_path).stem),
                "raw_html_elements": page_budgets[p_path]["raw_html_elements"],
                "independent_text_nodes": page_budgets[p_path]["independent_text_nodes"],
                "effective_source_nodes": page_budgets[p_path]["effective_source_nodes"],
                "source_depth": page_budgets[p_path]["source_depth"],
            }
            for p_path, _ in pages_input
        ]
        meta_out = {"name": PurePosixPath(primary_path).stem or "قالب واردشده", "industry": "", "style": ""}
        design_system = {}

    if blocking_errors:
        status = "not_convertible"
        acceptance_outcome = "CORRECTION_REQUIRED"
    elif enriched_diagnostics:
        status = "requires_configuration" if product_slots else "convertible_with_warnings"
        acceptance_outcome = "READY_WITH_WARNINGS"
    elif product_slots:
        status = "requires_configuration"
        acceptance_outcome = "READY"
    else:
        status = "valid"
        acceptance_outcome = "READY"

    imported_roles = {p["role"] for p in pages_summary}
    all_operational_roles = ("cart", "checkout", "login", "account", "orders", "wishlist", "terms", "not_found")
    hybrid_system_pages = sorted(role for role in all_operational_roles if role not in imported_roles)
    optional_operational_designs = sorted(role for role in all_operational_roles if role in imported_roles)
    discovered_bindings = sorted({
        elem for slot in product_slots for elem in slot.get("elements", [])
    })

    total_warnings = scan_warnings.total_detected + diagnostics.total_detected
    dropped_count = total_warnings - len(enriched_diagnostics)
    diagnostics_truncated = dropped_count > 0
    taxonomy_counts = dict.fromkeys(
        ("BLOCKING_ERROR", "WARNING", "FIDELITY_LIMITATION", "PLATFORM_CONTRACT_MISMATCH", "UNVERIFIED"), 0,
    )
    taxonomy_counts["BLOCKING_ERROR"] = len(blocking_errors)
    for observed in (scan_warnings, diagnostics):
        for category, count in observed.counts.items():
            taxonomy_counts[category] += count
    if taxonomy_counts["UNVERIFIED"]:
        analysis_complete = False
        if diagnostics_incomplete_reason is None:
            diagnostics_incomplete_reason = "CSS rule analysis reached the source rule limit."
    if not blocking_errors and (diagnostics_truncated or not analysis_complete):
        acceptance_outcome = "UNVERIFIED"
    total_diagnostics_detected = total_warnings + len(blocking_errors)
    result = {
        "acceptance_outcome": acceptance_outcome,
        "status": status,
        "convertible": acceptance_outcome in {"READY", "READY_WITH_WARNINGS"},
        "analysis_complete": analysis_complete,
        "diagnostics_incomplete_reason": diagnostics_incomplete_reason,
        "package_sha256": package_sha256,
        "standard_version": authoring_contract.AUTHORING_STANDARD_VERSION,
        "engine_compatibility_id": authoring_contract.ENGINE_COMPATIBILITY_ID,
        "metadata": meta_out,
        "html_path": primary_path,
        "pages": pages_summary,
        "page_count": len(pages_summary),
        "hybrid_system_pages": hybrid_system_pages,
        "automatically_supplied_standard_pages": hybrid_system_pages,
        "optional_imported_operational_designs": optional_operational_designs,
        "assets": asset_paths,
        "asset_count": len(asset_paths),
        "product_slots": product_slots,
        "data_bindings": discovered_bindings,
        "design_system": design_system,
        "raw_html_elements": sum(b["raw_html_elements"] for b in page_budgets.values()),
        "independent_text_nodes": sum(b["independent_text_nodes"] for b in page_budgets.values()),
        "effective_source_nodes": sum(b["total_page_source_nodes"] for b in page_budgets.values()),
        "max_source_depth": max((b["source_depth"] for b in page_budgets.values()), default=0),
        "source_nodes": node_count,
        "native_nodes": native_nodes,
        "native_depth": native_depth,
        "serialized_bytes": serialized_bytes,
        "limits": {
            "max_nodes": NATIVE_MAX_NODES,
            "max_depth": NATIVE_MAX_DEPTH,
            "max_bytes": NATIVE_MAX_BYTES,
            "max_html_nodes_per_page": MAX_HTML_NODES_PER_PAGE,
            "max_package_source_nodes": MAX_PACKAGE_SOURCE_NODES,
            "max_html_depth": MAX_HTML_DEPTH,
        },
        "blocking_errors": blocking_errors,
        "diagnostics": enriched_diagnostics,
        "diagnostics_truncated": diagnostics_truncated,
        "diagnostics_cap": MAX_DIAGNOSTICS,
        "total_diagnostics_returned": len(enriched_diagnostics) + len(blocking_errors),
        "blocking_error_count": len(blocking_errors),
        "total_diagnostics_detected": total_diagnostics_detected,
        "diagnostics_dropped_count": dropped_count,
        "diagnostic_taxonomy_counts": taxonomy_counts,
    }
    if diagnostic_sink is not None:
        for entry in blocking_errors:
            diagnostic_sink(entry)
    result["correction_instruction_fa"] = authoring_contract.build_correction_instruction(result, lang="fa")
    result["correction_instruction_en"] = authoring_contract.build_correction_instruction(result, lang="en")
    preview_bundle = None
    if include_preview_bundle and acceptance_outcome in {"READY", "READY_WITH_WARNINGS"} and native_doc is not None:
        original_pages = {
            page_meta["slug"]: _sanitize_original_html_for_comparison(p_path, html_text, files)
            for (p_path, html_text), page_meta in zip(pages_input, pages_summary)
        }
        preview_bundle = {
            "document": native_doc,
            "title": meta_out["name"],
            "pages": [(p["slug"], p["name"]) for p in pages_summary],
            "data_uri_assets": symbolic_data_uris,
            "original_pages": original_pages,
            "page_document_settings": imported["page_document_settings"],
        }
    return result, preview_bundle


def analyze_html_package(upload):
    """Non-persisting native preflight analysis shared by Master Studio and Customer Studio."""
    result, _ = _analyze_html_package_internal(upload, include_preview_bundle=False)
    return result


def write_diagnostic_report(upload, stream):
    """Write detected diagnostics as NDJSON without lifting the display cap."""
    with TemporaryFile() as entries:
        def write_entry(entry):
            entries.write((json.dumps(entry, ensure_ascii=False) + "\n").encode())

        result, _ = _analyze_html_package_internal(upload, diagnostic_sink=write_entry)
        pages = {item["path"]: item["slug"] for item in result["pages"]}
        entries.seek(0)
        for line in entries:
            entry = json.loads(line)
            code = entry["code"]
            source = entry.get("source_file") or entry.get("path") or "package"
            record = {
                "record_type": "diagnostic",
                "requirement_id": _diagnostic_requirement(code),
                "source_file": source,
                "page": pages.get(source, ""),
                "source_element": entry.get("path") or "",
                "actual_value": entry.get("unsupported_property") or entry.get("detail") or "",
                "reason_en": entry.get("message_en") or entry.get("detail") or code,
                "suggestion_en": entry.get("remediation_en") or "Follow the R4 authoring standard.",
                **entry,
                "compilation_completed": result["analysis_complete"],
                "analysis_truncated": not result["analysis_complete"],
                "display_truncated": result["diagnostics_truncated"],
            }
            stream.write((json.dumps(record, ensure_ascii=False) + "\n").encode())

    summary = {
        key: result[key]
        for key in (
            "package_sha256", "acceptance_outcome", "analysis_complete",
            "diagnostics_incomplete_reason", "diagnostics_truncated",
            "total_diagnostics_detected", "diagnostic_taxonomy_counts", "blocking_error_count",
        )
    }
    stream.write((json.dumps({"record_type": "summary", **summary}, ensure_ascii=False) + "\n").encode())
    return summary


def analyze_html_package_with_preview(upload):
    """Run shared preflight analysis and also return an in-memory preview bundle when compatible."""
    return _analyze_html_package_internal(upload, include_preview_bundle=True)


def convert_html_package(upload, *, store, rollback, product_slots=None, metadata_override=None):
    """Compile HTML/ZIP input into a validated native R4 document."""
    package_sha256 = compute_upload_sha256(upload)
    pages_input, files, primary_path = read_html_package_pages(upload)
    route_errors = _package_route_errors(pages_input, primary_path)
    if route_errors:
        error = route_errors[0]
        raise HtmlImportError(error["code"], error["path"], source_file=error["source_file"])
    imported, diagnostics, node_count, discovered_slots = build_v4_document_from_pages(
        pages_input, files, primary_path,
    )
    importer = embedded_image_importer(store, rollback)
    metadata, document = convert_v4_template(
        imported, import_image=importer, product_slots=product_slots,
    )
    if isinstance(metadata_override, dict):
        for field in ("name", "industry", "style"):
            value = str(metadata_override.get(field, "") or "").strip()
            if value:
                metadata[field] = value
    native_nodes, native_depth, serialized_bytes = _native_metrics(document)
    unresolved_slots = [
        s["slot"] for s in discovered_slots
        if not (isinstance(product_slots, dict) and product_slots.get(str(s["slot"])) not in (None, ""))
    ]
    enriched_diagnostics = _enrich_diagnostics(diagnostics)
    page_slugs = [page["slug"] for page in imported["draftDoc"]["pages"]]
    imported_roles = {
        classify_page_role(page["slug"], p_path)
        for (p_path, _), page in zip(pages_input, imported["draftDoc"]["pages"], strict=True)
    }
    all_operational_roles = ("cart", "checkout", "login", "account", "orders", "wishlist", "terms", "not_found")
    imported_asset_count = len({
        node.get("props", {}).get("asset_id")
        for region in document.get("regions", {}).values()
        for node in region.get("nodes", {}).values()
        if node.get("type") == "image"
    })
    return metadata, document, {
        "source": "html",
        "html_path": primary_path,
        "pages": page_slugs,
        "page_count": len(page_slugs),
        "source_nodes": node_count,
        "native_nodes": native_nodes,
        "native_depth": native_depth,
        "serialized_bytes": serialized_bytes,
        "discovered_product_slots": discovered_slots,
        "unresolved_product_slots": unresolved_slots,
        "data_bindings": sorted({elem for slot in discovered_slots for elem in slot.get("elements", [])}),
        "automatically_supplied_standard_pages": sorted(r for r in all_operational_roles if r not in imported_roles),
        "optional_imported_operational_designs": sorted(r for r in all_operational_roles if r in imported_roles),
        "imported_assets": imported_asset_count,
        "package_sha256": package_sha256,
        "asset_count": imported_asset_count,
        "diagnostics": enriched_diagnostics,
        "diagnostics_truncated": diagnostics.dropped_count > 0,
        "diagnostics_cap": MAX_DIAGNOSTICS,
    }
