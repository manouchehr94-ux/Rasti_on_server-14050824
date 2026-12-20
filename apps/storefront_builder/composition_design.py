"""Typed design tokens shared by the R4 editor, V4 import, and storefront."""
import re

TOKEN_NAME = re.compile(r"[a-z][a-z0-9_-]{0,31}")
HEX_COLOR = re.compile(r"#[a-fA-F0-9]{6}(?:[a-fA-F0-9]{2})?")
V4_COLOR_FALLBACK = "#5B5CE6"
COLOR_LABELS = {
    "primary": "رنگ اصلی",
    "secondary": "رنگ ثانویه",
    "accent": "رنگ تاکیدی",
    "background": "پس‌زمینه",
    "surface": "سطح کارت‌ها",
    "text": "رنگ متن",
    "muted": "متن فرعی",
    "success": "موفقیت",
    "warning": "هشدار",
    "error": "خطا",
}

FONT_STACKS = {
    "vazirmatn": "'Vazirmatn', sans-serif",
    "vazirmatn_ui": "'Vazirmatn', 'Segoe UI', Tahoma, sans-serif",
    "system": "system-ui, sans-serif",
    "tahoma": "Tahoma, sans-serif",
    "arial": "Arial, sans-serif",
    "georgia": "Georgia, serif",
    "serif": "serif",
    "sans_serif": "sans-serif",
    "monospace": "monospace",
}


def font_key(value):
    """Match supported CSS stacks with canonical keys, allowing quote/space differences."""
    if not isinstance(value, str):
        return None
    if value in FONT_STACKS:
        return value

    def normalize(stack):
        return tuple(part.strip().strip("'\"").casefold() for part in stack.split(","))

    candidate = normalize(value)
    return next((key for key, stack in FONT_STACKS.items() if normalize(stack) == candidate), None)


def is_style_color(value):
    return isinstance(value, str) and (
        HEX_COLOR.fullmatch(value) is not None
        or (value.startswith("token:") and TOKEN_NAME.fullmatch(value[6:]) is not None)
    )


def style_color(value):
    if is_style_color(value) and value.startswith("token:"):
        return f"var(--sfb-r4-token-{value[6:]}, {V4_COLOR_FALLBACK})"
    return value


def design_declarations(document):
    """Build CSS only after the parent document has passed validation."""
    system = document.get("design_system", {})
    declarations = [f"--sfb-r4-token-{key}:{value}" for key, value in system.get("colors", {}).items()]
    typography = system.get("typography", {})
    if typography.get("body"):
        declarations.append(f"font-family:{FONT_STACKS[typography['body']]}")
    if typography.get("heading"):
        declarations.append(f"--sfbc-system-heading-font:{FONT_STACKS[typography['heading']]}")
    return ";".join(declarations)


def merge_design_system(current_document, incoming_document):
    """Import compatible tokens without changing styles in the current design."""
    current = current_document.get("design_system", {})
    incoming = incoming_document.get("design_system", {})
    if not incoming:
        return current

    current_colors = current.get("colors", {})
    incoming_colors = incoming.get("colors", {})
    current_fonts = current.get("typography", {})
    incoming_fonts = incoming.get("typography", {})
    existing = (*current_document.get("regions", {}).values(), *current_document.get("library", {}).values())

    for key, value in incoming_colors.items():
        if key in current_colors and current_colors[key].casefold() != value.casefold():
            raise ValueError("design_conflict")
    for key, value in incoming_fonts.items():
        if (key in current_fonts or existing) and current_fonts.get(key) != value:
            raise ValueError("design_conflict")

    new_refs = {
        f"token:{key}" for key, value in incoming_colors.items()
        if key not in current_colors and value.casefold() != V4_COLOR_FALLBACK.casefold()
    }
    if new_refs:
        for entry in existing:
            for node in entry["nodes"].values():
                for patch in (node, *node.get("overrides", {}).values(), *node.get("states", {}).values()):
                    if any(isinstance(value, str) and value in new_refs for value in patch.get("style", {}).values()):
                        raise ValueError("design_conflict")

    return {"colors": {**incoming_colors, **current_colors}, "typography": {**incoming_fonts, **current_fonts}}


_SYSTEM_COLOR_MAP = {
    "primary": ("--brand-primary", "--brand-primary-text"),
    "accent": ("--brand-accent", "--brand-accent-text", "--theme-price", "--theme-price-text"),
    "secondary": ("--brand-secondary", "--brand-secondary-text"),
    "background": ("--brand-background",),
    "paper": ("--brand-background",),
    "surface": ("--brand-surface", "--theme-card-bg"),
    "white": ("--brand-surface", "--theme-card-bg"),
    "text": ("--brand-text", "--theme-header-text", "--theme-nav-text"),
    "ink": ("--brand-text", "--theme-header-text", "--theme-nav-text"),
    "muted": ("--brand-muted", "--theme-header-muted-text"),
    "border": ("--brand-border",),
    "success": ("--theme-success-text",),
    "warning": ("--theme-warning-text",),
    "error": ("--theme-danger-text",),
}


def _relative_luminance(hex_color):
    r = int(hex_color[1:3], 16) / 255.0
    g = int(hex_color[3:5], 16) / 255.0
    b = int(hex_color[5:7], 16) / 255.0

    def lin(c):
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def _contrast_ratio(l1, l2):
    lighter, darker = (l1, l2) if l1 >= l2 else (l2, l1)
    return (lighter + 0.05) / (darker + 0.05)


def _accessible_contrast_fg(hex_color):
    """Return a WCAG AA (>=4.5:1) foreground (#FFFFFF, #111827, or #000000) for any #RRGGBB."""
    bg_l = _relative_luminance(hex_color)
    white_ratio = _contrast_ratio(1.0, bg_l)
    if white_ratio >= 4.5:
        return "#FFFFFF"
    slate_ratio = _contrast_ratio(_relative_luminance("#111827"), bg_l)
    if slate_ratio >= 4.5:
        return "#111827"
    black_ratio = _contrast_ratio(0.0, bg_l)
    return "#000000" if black_ratio >= white_ratio else "#FFFFFF"


def global_system_theme_css(document, *, configurable=None):
    """Emit validated :root tokens and standard operational component styling."""
    if not isinstance(document, dict):
        return ""
    system = document.get("design_system")
    has_system = isinstance(system, dict) and bool(system.get("colors") or system.get("typography"))
    has_cfg = isinstance(configurable, dict) and bool(configurable)
    if not has_system and not has_cfg:
        return ""

    decls = []
    colors = (system.get("colors") if isinstance(system, dict) else None) or {}
    primary_bg = None
    accent_bg = None
    if isinstance(colors, dict):
        for key, value in colors.items():
            if not (isinstance(key, str) and TOKEN_NAME.fullmatch(key) and isinstance(value, str) and HEX_COLOR.fullmatch(value)):
                continue
            decls.append(f"--sfb-r4-token-{key}:{value}")
            for css_var in _SYSTEM_COLOR_MAP.get(key, ()):
                decls.append(f"{css_var}:{value}")
            if key == "primary":
                primary_bg = value
            elif key == "accent":
                accent_bg = value
    if primary_bg:
        decls.append(f"--brand-primary-fg:{_accessible_contrast_fg(primary_bg)}")
    if accent_bg:
        decls.append(f"--brand-accent-fg:{_accessible_contrast_fg(accent_bg)}")
        if not primary_bg:
            decls.append(f"--brand-primary:{accent_bg}")
            decls.append(f"--brand-primary-fg:{_accessible_contrast_fg(accent_bg)}")

    typography = (system.get("typography") if isinstance(system, dict) else None) or {}
    if isinstance(typography, dict):
        body_font = typography.get("body")
        if body_font in FONT_STACKS:
            decls.append(f"--sfb-font:{FONT_STACKS[body_font]}")
        heading_font = typography.get("heading")
        if heading_font in FONT_STACKS:
            decls.append(f"--sfbc-system-heading-font:{FONT_STACKS[heading_font]}")

    if isinstance(configurable, dict):
        width_map = {"narrow": "920px", "standard": "1200px", "wide": "1380px"}
        radius_map = {"sharp": "4px", "soft": "14px", "rounded": "22px"}
        gap_map = {"compact": "10px", "normal": "16px", "spacious": "24px"}
        if configurable.get("content_width") in width_map:
            decls.append(f"--sfb-content-width:{width_map[configurable['content_width']]}")
        if configurable.get("card_radius") in radius_map:
            decls.append(f"--sfb-radius:{radius_map[configurable['card_radius']]}")
            decls.append(f"--sfb-button-radius:{radius_map[configurable['card_radius']]}")
        if configurable.get("density") in gap_map:
            decls.append(f"--sfb-system-gap:{gap_map[configurable['density']]}")

    if not decls:
        return ""
    rules = [
        ":root,body{" + ";".join(decls) + "}",
        "body{background-color:var(--brand-background);color:var(--brand-text);font-family:var(--sfb-font,'Vazirmatn',sans-serif)}",
        ".sfb-storefront-canvas .wrap{max-width:var(--sfb-content-width,1200px)}",
        ".sfb-storefront-canvas .card,.sfb-storefront-canvas .citem,.sfb-storefront-canvas .addr-card{background-color:var(--brand-surface);border-color:var(--brand-border);border-radius:var(--sfb-radius,14px);box-shadow:0 2px 10px rgba(0,0,0,.04)}",
        ".sfb-storefront-canvas .btn-primary{background-color:var(--brand-primary);color:var(--brand-primary-fg,#FFFFFF);border-radius:var(--sfb-button-radius,10px);border-color:var(--brand-primary)}",
        ".sfb-storefront-canvas .btn-secondary{background-color:var(--brand-surface);color:var(--brand-text);border:1px solid var(--brand-border);border-radius:var(--sfb-button-radius,10px)}",
        ".sfb-storefront-canvas .inp,.sfb-storefront-canvas input,.sfb-storefront-canvas select,.sfb-storefront-canvas textarea{background-color:var(--brand-surface);color:var(--brand-text);border-color:var(--brand-border);border-radius:var(--sfb-button-radius,10px)}",
        ".sfb-storefront-canvas :is(a,button,input,select,textarea):focus-visible{outline:2px solid var(--brand-primary);outline-offset:2px}",
        ".sfb-storefront-canvas :is(button,input,select,textarea):disabled{opacity:.55;cursor:not-allowed}",
        ".sfb-storefront-canvas .coup-err{color:var(--theme-danger-text,#C93939)}",
        ".sfb-storefront-canvas .save-note{color:var(--theme-success-text,#117F3A)}",
        ".sfb-storefront-canvas table{border-color:var(--brand-border);background-color:var(--brand-surface)}",
    ]
    return "\n".join(rules)
