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
