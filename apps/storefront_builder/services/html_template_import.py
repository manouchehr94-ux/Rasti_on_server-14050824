"""Convert a bounded HTML/CSS package into native, editable R4 composition.

This is a deterministic first-pass compiler, not an HTML iframe wrapper. It
keeps only understood structure and style, imports local raster assets into
the target Store, and reports unsupported source features instead of executing
or silently trusting them.
"""

import base64
import io
import mimetypes
import posixpath
import re
import stat
import zipfile
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit

from bs4 import BeautifulSoup, NavigableString, Tag

from ..composition_schema import HEX_COLOR, PRODUCT_ELEMENTS
from ..composition_design import font_key
from .v4_composition_import import convert_v4_template, embedded_image_importer, _normalize_color


MAX_HTML_BYTES = 2 * 1024 * 1024
MAX_ARCHIVE_BYTES = 24 * 1024 * 1024
MAX_ARCHIVE_FILES = 160
MAX_ASSET_BYTES = 5 * 1024 * 1024
MAX_TOTAL_ASSETS = 18 * 1024 * 1024
MAX_HTML_NODES = 160
MAX_HTML_DEPTH = 10
MAX_CSS_BYTES = 512 * 1024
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
_PRODUCT_DATA_MAP = {value: value for value in PRODUCT_ELEMENTS}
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
    "letter-spacing": "letterSpacing",
    "text-decoration": "textDecoration",
    "text-align": "textAlign",
    "border-style": "borderStyle",
    "border-bottom-style": "borderBottomStyle",
    "overflow": "overflow",
}
_LENGTH_PROPERTIES = {
    "font-size", "gap", "row-gap", "column-gap", "border-width",
    "border-bottom-width", "letter-spacing", "padding-top",
    "padding-right", "padding-bottom", "padding-left", "margin-top",
    "margin-right", "margin-bottom", "margin-left", "border-radius",
}
_MEDIA_QUERY = re.compile(
    r"@media\s*\(\s*(max|min)-width\s*:\s*(\d+(?:\.\d+)?)px\s*\)\s*\{([^{}]*(?:\{[^{}]*\}[^{}]*)*)\}",
    re.I | re.S,
)
_CSS_RULE = re.compile(r"([^{}]+)\{([^{}]*)\}", re.S)
_CSS_COMMENT = re.compile(r"/\*.*?\*/", re.S)
_CSS_VAR = re.compile(r"var\(\s*(--[A-Za-z0-9_-]+)\s*(?:,\s*([^)]+))?\)")
_SIMPLE_SELECTOR = re.compile(r"^(?P<tag>[A-Za-z][\w-]*)?(?P<rest>(?:[.#][\w-]+|\[[\w-]+(?:=[^\]]+)?\])*)$")


class HtmlImportError(ValueError):
    """A bounded HTML package cannot be converted safely."""

    def __init__(self, code, path="document"):
        self.code = code
        self.path = path
        super().__init__(f"{path}: {code}")


def _diagnostic(report, code, path, detail=""):
    if len(report) < MAX_DIAGNOSTICS:
        report.append({"code": code, "path": path, **({"detail": detail[:180]} if detail else {})})


def _normalize_package_path(value):
    value = unquote(str(value or "")).replace("\\", "/")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in {"..", ""} for part in path.parts):
        raise HtmlImportError("unsafe_archive_path", value[:120] or "archive")
    normalized = posixpath.normpath(value)
    if normalized in {"", ".", ".."} or normalized.startswith("../"):
        raise HtmlImportError("unsafe_archive_path", value[:120] or "archive")
    return normalized


def read_html_package(upload):
    """Read one HTML file or a ZIP with one HTML entry and local assets."""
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
            html_entries = []
            for entry in entries:
                if entry.is_dir():
                    continue
                path = _normalize_package_path(entry.filename)
                mode = entry.external_attr >> 16
                if stat.S_ISLNK(mode) or entry.flag_bits & 0x1:
                    raise HtmlImportError("unsafe_archive_entry", path)
                if entry.file_size > MAX_ASSET_BYTES and not path.lower().endswith((".html", ".htm", ".css")):
                    raise HtmlImportError("asset_too_large", path)
                if path.lower().endswith((".html", ".htm")):
                    html_entries.append(path)
                data = archive.read(entry)
                if len(data) != entry.file_size:
                    raise HtmlImportError("invalid_archive_entry", path)
                files[path] = data
                if not path.lower().endswith((".html", ".htm", ".css")):
                    total_assets += len(data)
            if total_assets > MAX_TOTAL_ASSETS:
                raise HtmlImportError("asset_total_too_large", "upload")
            preferred = [path for path in html_entries if PurePosixPath(path).name.lower() in {"index.html", "index.htm"}]
            if len(html_entries) != 1 and not preferred:
                raise HtmlImportError("multiple_html_entries_not_supported", "upload")
            html_path = preferred[0] if preferred else (html_entries[0] if html_entries else None)
            if not html_path:
                raise HtmlImportError("html_file_missing", "upload")
            html = files[html_path]
            if len(html) > MAX_HTML_BYTES:
                raise HtmlImportError("html_too_large", html_path)
            return html.decode("utf-8-sig"), files, html_path
    if not filename.lower().endswith((".html", ".htm")):
        raise HtmlImportError("unsupported_file_type", "upload")
    if len(raw) > MAX_HTML_BYTES:
        raise HtmlImportError("html_too_large", filename)
    try:
        return raw.decode("utf-8-sig"), {}, filename
    except UnicodeDecodeError as exc:
        raise HtmlImportError("html_encoding_unsupported", filename) from exc


def _declarations(source, variables):
    result = {}
    for item in (source or "").split(";"):
        if ":" not in item:
            continue
        key, value = item.split(":", 1)
        key = key.strip().lower()
        value = value.strip()
        if not key or not value:
            continue
        value = _CSS_VAR.sub(lambda match: variables.get(match.group(1), match.group(2) or ""), value)
        result[key] = re.sub(r"\s*!important\s*$", "", value, flags=re.I).strip()
    return result


def _simple_rules(source, scope, variables, rules, report, path):
    source = _CSS_COMMENT.sub("", source or "")
    for selector_text, body in _CSS_RULE.findall(source):
        selector_text = selector_text.strip()
        if selector_text.startswith("@"):
            _diagnostic(report, "unsupported_css_at_rule", path, selector_text)
            continue
        declarations = _declarations(body, variables)
        if not declarations:
            continue
        for selector in selector_text.split(","):
            selector = selector.strip()
            if not _SIMPLE_SELECTOR.fullmatch(selector) or any(token in selector for token in (" ", ">", "+", "~", ":", "*")):
                _diagnostic(report, "unsupported_css_selector", path, selector)
                continue
            rules.append((scope, selector, declarations))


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
                key: value for key, value in _declarations(match.group(1), {}).items()
                if key.startswith("--")
            })
        media_blocks = list(_MEDIA_QUERY.finditer(css))
        for match in media_blocks:
            edge, width = match.group(1).lower(), float(match.group(2))
            scope = "mobile" if edge == "max" and width <= 600 else "tablet"
            _simple_rules(match.group(3), scope, variables, rules, report, source_path)
        css = _MEDIA_QUERY.sub("", css)
        _simple_rules(css, "base", variables, rules, report, source_path)
    return rules, variables


def _matches(tag, selector):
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


def _px(value):
    value = str(value).strip().lower()
    if value == "0":
        return 0
    match = re.fullmatch(r"(-?\d+(?:\.\d+)?)(px|rem|em)?", value)
    if not match:
        return None
    number = float(match.group(1))
    unit = match.group(2)
    if unit in {"rem", "em"}:
        number *= 16
    if abs(number) > 4096:
        return None
    return round(number, 2)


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
                _diagnostic(report, "unsupported_css_color", path, f"{key}:{value}")
            else:
                result[_COLOR_PROPERTIES[key]] = color
        elif key in _STYLE_PROPERTIES:
            target = _STYLE_PROPERTIES[key]
            if key in _LENGTH_PROPERTIES:
                number = _px(value)
                if number is None or number < 0 and not key.startswith("margin-"):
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
            if value in {"none"}:
                layout["hidden"] = True
            elif value in {"flex", "inline-flex"}:
                layout["mode"] = "flex-row"
            elif value in {"grid", "inline-grid"}:
                layout["mode"] = "grid"
            elif value in {"block", "inline-block", "inline", "flow-root"}:
                layout["mode"] = "flex-col"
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
            family = font_key(value.split(",")[0].strip(" \"'"))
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
        elif key == "background-image" or "url(" in value.lower():
            _diagnostic(report, "css_background_image_not_imported", path, key)
        else:
            _diagnostic(report, "unsupported_css_property", path, key)
    return result, layout


def _computed(tag, rules, variables, scope, report, path):
    computed = {}
    for rule_scope, selector, declarations in rules:
        if rule_scope == scope and _matches(tag, selector):
            computed.update(declarations)
    computed.update(_declarations(tag.get("style", ""), variables))
    return _style_map(computed, report, path)


def _safe_link(href):
    if not isinstance(href, str) or not href.strip():
        return None
    href = href.strip()
    if any(ord(char) < 32 or char.isspace() for char in href) or "\\" in href:
        return None
    parsed = urlsplit(href)
    if parsed.scheme == "https" and parsed.hostname and parsed.username is None and parsed.password is None:
        return href
    if parsed.scheme or parsed.netloc:
        return None
    if href.startswith("#"):
        return "/" + href
    if href.startswith("/") and not href.startswith("//") and "\\" not in href:
        return href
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
    mime = mimetypes.guess_type(asset_path)[0]
    if extension in {".jpg", ".jpeg"}:
        mime = "image/jpeg"
    if mime not in {"image/png", "image/jpeg", "image/webp"}:
        _diagnostic(report, "unsupported_image_format", path, asset_path)
        return None
    encoded = base64.b64encode(content).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def _product_kind(tag):
    value = tag.get("data-r4-element") or tag.get("data-product-element")
    if isinstance(value, str) and value in _PRODUCT_DATA_MAP:
        return _PRODUCT_DATA_MAP[value]
    for class_name in tag.get("class", []):
        if class_name in _PRODUCT_CLASS_MAP:
            return _PRODUCT_CLASS_MAP[class_name]
    return None


def _text_node(text, counter, name="متن"):
    if not text:
        return None
    counter[0] += 1
    if counter[0] > MAX_HTML_NODES:
        raise HtmlImportError("html_node_limit", "html")
    return {
        "id": f"html-node-text-{counter[0]}",
        "name": name,
        "type": "text",
        "props": {"text": text[:2000]},
        "styles": {},
        "children": [],
    }


def _build_v4_node(tag, *, rules, variables, files, html_path, report, counter, depth=0):
    if depth > MAX_HTML_DEPTH or counter[0] >= MAX_HTML_NODES:
        raise HtmlImportError("html_structure_limit", tag.name)
    if not isinstance(tag, Tag) or tag.name in _SKIP_TAGS:
        return None
    counter[0] += 1
    path = f"html.{counter[0]}.{tag.name}"
    styles = {}
    layout = {}
    for scope in ("base", "tablet", "mobile"):
        mapped, options = _computed(tag, rules, variables, scope, report, path)
        if mapped:
            styles[scope] = mapped
        if scope == "base":
            layout = options
        elif options.get("mode") and layout.get("mode") and options["mode"] != layout["mode"]:
            if options["mode"] == "flex-col" and layout["mode"] == "flex-row":
                styles.setdefault(scope, {})["splitStack"] = True
            else:
                _diagnostic(report, "responsive_layout_requires_review", path, scope)
    classes = tag.get("class", [])
    data_kind = _product_kind(tag)
    kind = data_kind
    props = {}
    children = []
    layout_mode = layout.get("mode", "flex-col")
    hidden = layout.get("hidden", False)

    if kind is None and tag.name in {"h1", "h2", "h3", "h4"}:
        kind = "heading"
        props = {"text": tag.get_text(" ", strip=True)[:2000], "level": tag.name}
    elif kind is None and tag.name == "img":
        kind = "image"
        data_url = _image_data_url(tag.get("src"), files, html_path, report, path)
        if data_url is None:
            _diagnostic(report, "image_omitted", path)
            return None
        props = {"assetSrc": data_url, "alt": str(tag.get("alt", ""))[:240]}
        if tag.get("object-fit"):
            props["objectFit"] = tag.get("object-fit")
        elif tag.get("style"):
            object_fit = _declarations(tag.get("style"), variables).get("object-fit")
            if object_fit in {"cover", "contain", "fill", "none", "scale-down"}:
                props["objectFit"] = object_fit
    elif kind is None and tag.name == "a":
        href = _safe_link(tag.get("href"))
        label = tag.get_text(" ", strip=True)[:240]
        if href and label:
            kind, props = "link", {"text": label, "href": href, "target": tag.get("target", "_self")}
        else:
            kind, props = "text", {"text": label or str(tag.get("aria-label", "پیوند"))[:240]}
            if tag.get("href"):
                _diagnostic(report, "link_requires_manual_mapping", path, str(tag.get("href"))[:120])
    elif kind is None and tag.name == "input" and tag.get("type", "").lower() == "search":
        kind, props = "search", {"placeholder": str(tag.get("placeholder", ""))[:120]}
    elif kind is None and tag.name == "button":
        action = str(tag.get("data-r4-action", "")).lower()
        if action in {"add_to_cart", "add-to-cart", "cart"}:
            kind, props = "add_to_cart", {"label": tag.get_text(" ", strip=True)[:120]}
        else:
            kind, props = "text", {"text": tag.get_text(" ", strip=True)[:240]}
            _diagnostic(report, "button_action_requires_binding", path)
    elif kind is None and tag.name in _TEXT_TAGS:
        text = tag.get_text(" ", strip=True)[:2000]
        if not text:
            return None
        kind, props = "text", {"text": text}
    elif kind is None and tag.name == "svg":
        icon = tag.get("data-lucide") or tag.get("data-icon")
        if icon:
            kind, props = "icon", {"key": str(icon)[:64]}
        else:
            _diagnostic(report, "inline_svg_requires_asset_conversion", path)
            return None
    elif kind is None and tag.name in {"i", "span"} and (tag.get("data-lucide") or tag.get("data-icon")):
        kind, props = "icon", {"key": str(tag.get("data-lucide") or tag.get("data-icon"))[:64]}
    elif kind is None and tag.name in _CONTAINER_TAGS:
        kind = "menu" if tag.name == "nav" else "section" if tag.name == "section" else "container"
    elif kind is None:
        if tag.name in {"html", "body"}:
            kind = "container"
        else:
            text = tag.get_text(" ", strip=True)[:2000]
            if text and not tag.find(True, recursive=False):
                kind, props = "text", {"text": text}
            else:
                kind = "container"
                _diagnostic(report, "semantic_tag_mapped_to_container", path, tag.name)

    if kind in PRODUCT_ELEMENTS:
        if kind == "add_to_cart":
            props = {"label": tag.get_text(" ", strip=True)[:120]}
        elif kind == "product_image":
            object_fit = _declarations(tag.get("style", ""), variables).get("object-fit")
            props = {"objectFit": object_fit} if object_fit in {"cover", "contain", "fill", "none", "scale-down"} else {}
        else:
            props = {}
    is_container = kind in {"container", "frame", "group", "section", "menu"}
    if is_container:
        for child in tag.children:
            if isinstance(child, NavigableString):
                text = str(child).strip()
                if text:
                    text_node = _text_node(text, counter)
                    if text_node is not None:
                        children.append(text_node)
            elif isinstance(child, Tag):
                converted = _build_v4_node(
                    child, rules=rules, variables=variables, files=files,
                    html_path=html_path, report=report, counter=counter, depth=depth + 1,
                )
                if converted is not None:
                    children.append(converted)
        if len(children) > 12:
            grouped = []
            for index in range(0, len(children), 12):
                grouped.append({
                    "id": f"html-node-{counter[0]}-group-{index}",
                    "name": "گروه عناصر واردشده",
                    "type": "container",
                    "props": {},
                    "styles": {},
                    "children": children[index:index + 12],
                    "layoutMode": layout_mode,
                })
            children = grouped
            _diagnostic(report, "large_sibling_grouped", path)
    return {
        "id": f"html-node-{counter[0]}",
        "name": str(tag.get("aria-label") or tag.get("id") or tag.name)[:100],
        "type": kind,
        "props": props,
        "styles": styles,
        "children": children,
        **({"layoutMode": layout_mode} if is_container else {}),
        **({"hidden": True} if hidden else {}),
    }


def build_v4_document_from_html(html, files=None, html_path="index.html"):
    """Build the V4 interchange shape from HTML without persisting any assets."""
    files = files or {}
    report = []
    soup = BeautifulSoup(html, "html.parser")
    if soup.body is None:
        raise HtmlImportError("html_body_missing", html_path)
    rules, variables = _collect_css(soup, files, html_path, report)
    counter = [0]
    body = soup.body
    header_tag = body.find("header", recursive=False)
    footer_tag = body.find("footer", recursive=False)
    main_tag = body.find("main", recursive=False)
    body_children = []
    source_children = [main_tag] if main_tag is not None else list(body.children)
    for child in source_children:
        if child is header_tag or child is footer_tag:
            continue
        if isinstance(child, NavigableString):
            text = str(child).strip()
            if text:
                text_node = _text_node(text, counter)
                if text_node is not None:
                    body_children.append(text_node)
        elif isinstance(child, Tag):
            converted = _build_v4_node(
                child, rules=rules, variables=variables, files=files,
                html_path=html_path, report=report, counter=counter,
            )
            if converted is not None:
                body_children.append(converted)

    def region_node(tag, name):
        if tag is None:
            return {
                "id": f"html-node-{name}",
                "name": name,
                "type": "container",
                "props": {},
                "styles": {},
                "children": [],
                "layoutMode": "flex-row",
            }
        return _build_v4_node(
            tag, rules=rules, variables=variables, files=files,
            html_path=html_path, report=report, counter=counter,
        )

    root_styles, _ = _computed(body, rules, variables, "base", report, "html.body")
    if str(soup.html.get("dir", "") if soup.html else "").lower() in {"rtl", "ltr"}:
        root_styles["direction"] = soup.html.get("dir").lower()
    root = {
        "id": "html-node-root",
        "name": "محتوای صفحه",
        "type": "container",
        "props": {},
        "styles": {"base": root_styles} if root_styles else {},
        "children": body_children,
        "layoutMode": "flex-col",
    }
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    colors = {}
    for key, value in variables.items():
        token = re.sub(r"[^a-z0-9_]+", "_", key.removeprefix("--").lower()).strip("_")
        color = _css_color(value)
        if token and re.fullmatch(r"[a-z][a-z0-9_]{0,47}", token) and color:
            colors[token] = color
    document = {
        "schemaVersion": "3.0-rastisi-universal-composition",
        "activePageId": "html-home",
        "pages": [{
            "id": "html-home",
            "name": "خانه",
            "slug": "/",
            "headerMode": "shared",
            "footerMode": "shared",
            "body": root,
        }],
        "sharedRegions": {
            "header": region_node(header_tag, "هدر"),
            "footer": region_node(footer_tag, "فوتر"),
        },
        "designSystem": {"colors": colors, "typography": {}},
        "components": [],
        "savedSections": [],
    }
    metadata = {"name": title[:120] or "قالب واردشده", "industry": "", "style": ""}
    return {"draftDoc": document, **metadata}, report, counter[0]


def convert_html_package(upload, *, store, rollback, product_slots=None):
    """Compile HTML/ZIP input into a validated native R4 Master document."""
    html, files, html_path = read_html_package(upload)
    imported, diagnostics, node_count = build_v4_document_from_html(html, files, html_path)
    importer = embedded_image_importer(store, rollback)
    metadata, document = convert_v4_template(
        imported, import_image=importer, product_slots=product_slots,
    )
    return metadata, document, {
        "source": "html",
        "html_path": html_path,
        "source_nodes": node_count,
        "imported_assets": len({
            node.get("props", {}).get("asset_id")
            for region in document.get("regions", {}).values()
            for node in region.get("nodes", {}).values()
            if node.get("type") == "image"
        }),
        "warnings": diagnostics,
        "warning_count": len(diagnostics),
    }
