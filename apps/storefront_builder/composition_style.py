"""Typed V4 visual properties shared by composition import and rendering."""
import re
from math import isfinite

from .composition_design import FONT_STACKS, is_style_color, style_color

CHOICES = {
    "cell_inline_align": {"left", "center", "right", "stretch"},
    "cell_block_align": {"start", "center", "end", "stretch"},
    "self_inline_align": {"left", "center", "right", "stretch"},
    "self_block_align": {"start", "center", "end", "stretch"},
    "align_items": {"stretch", "center", "start", "end", "flex-start", "flex-end", "baseline", "normal"},
    "justify_content": {"stretch", "center", "start", "end", "flex-start", "flex-end", "space-between", "space-around", "space-evenly", "normal"},
    "flex_wrap": {"wrap", "nowrap", "wrap-reverse"},
    "direction": {"ltr", "rtl"},
    "position": {"static", "relative", "absolute"},
    "text_decoration": {"none", "underline", "overline", "line-through"},
    "border_style": {"none", "solid", "dashed", "dotted", "double"},
    "border_bottom_style": {"none", "solid", "dashed", "dotted", "double"},
    "overflow": {"visible", "hidden", "clip", "auto", "scroll"},
    "white_space": {"normal", "nowrap", "pre-wrap", "break-spaces"},
    "object_fit": {"cover", "contain", "fill", "none", "scale-down"},
    "font_family": FONT_STACKS,
    "flow": {"row", "column", "grid", "free"},
}

METRICS = {
    "order": (-100, 100, ""), "z_index": (-100, 100, ""),
    "line_height": (0.25, 10, ""), "letter_spacing_px": (-20, 64, "px"),
    "border_bottom_width_px": (0, 32, "px"),
    "grid_columns": (1, 12, ""), "column_span": (1, 12, ""), "row_span": (1, 12, ""),
}
BOX = {
    "padding_edges": (0, 256, "padding"),
    "margin_edges": (-256, 256, "margin"),
    "radius_corners": (0, 256, "border-radius"),
}
CSS_NAMES = {
    "cell_inline_align": "cell-inline-align",
    "cell_block_align": "cell-block-align",
    "self_inline_align": "self-inline-align",
    "self_block_align": "self-block-align",
    "align_items": "align-items", "justify_content": "justify-content", "flex_wrap": "flex-wrap",
    "direction": "direction", "position": "position", "text_decoration": "text-decoration",
    "border_style": "border-style", "border_bottom_style": "border-bottom-style", "overflow": "overflow",
    "white_space": "white-space", "object_fit": "object-fit", "aspect_ratio": "aspect-ratio",
    "font_family": "font-family", "order": "order", "z_index": "z-index", "line_height": "line-height",
    "letter_spacing_px": "letter-spacing", "border_bottom_width_px": "border-bottom-width",
    "border_bottom_color": "border-bottom-color", "custom_shadow": "box-shadow",
    "column_span": "grid-column", "row_span": "grid-row",
}
EXTENDED_STYLE_FIELDS = frozenset((*CHOICES, *METRICS, *BOX, "border_bottom_color", "grid_tracks", "custom_shadow", "aspect_ratio"))

_TRACK = re.compile(r"(?:[0-9]{1,4}(?:\.[0-9]{1,4})?(?:fr|px|%)|auto)")
_ASPECT_RATIO = re.compile(r"^(?:auto|[1-9]\d{0,2}\s*/\s*[1-9]\d{0,2})$")
_SHADOW_SIZE = r"(?:0|-?[0-9]{1,3}(?:\.[0-9]{1,3})?px)"
_SHADOW_COLOR = r"(?:#[\da-fA-F]{3,8}|rgba?\(\s*[\d.]{1,5}\s*,\s*[\d.]{1,5}\s*,\s*[\d.]{1,5}(?:\s*,\s*[\d.]{1,5})?\s*\))"
_SHADOW = re.compile(rf"(?:inset\s+)?{_SHADOW_SIZE}(?:\s+{_SHADOW_SIZE}){{1,3}}(?:\s+{_SHADOW_COLOR})?(?:\s+inset)?")


def is_number(value, low, high):
    return type(value) in (float, int) and low <= value <= high and isfinite(value)


def validate_extended_style(style, path, require):
    for key in sorted(style.keys() & EXTENDED_STYLE_FIELDS):
        value = style[key]
        if key in CHOICES:
            valid = isinstance(value, str) and value in CHOICES[key]
        elif key in METRICS:
            low, high, _ = METRICS[key]
            valid = is_number(value, low, high)
            if key in {"grid_columns", "column_span", "row_span", "order", "z_index"}:
                valid = valid and type(value) is int
        elif key in BOX:
            low, high, _ = BOX[key]
            valid = isinstance(value, list) and len(value) == 4 and all(is_number(item, low, high) for item in value)
        elif key == "border_bottom_color":
            valid = is_style_color(value)
        elif key == "grid_tracks":
            valid = isinstance(value, list) and 1 <= len(value) <= 12 and all(
                isinstance(track, str) and _TRACK.fullmatch(track) for track in value
            )
        elif key == "aspect_ratio":
            valid = isinstance(value, str) and bool(_ASPECT_RATIO.fullmatch(value.strip()))
        else:
            valid = isinstance(value, str) and (value == "none" or bool(_SHADOW.fullmatch(value)))
        require(valid, f"{path}.{key}", "invalid_style_value")


def extended_style_declarations(style, mode):
    result = []
    for key in sorted(style.keys() & EXTENDED_STYLE_FIELDS):
        value = style[key]
        if key == "flow":
            result.append(f"--sfbc-v4-display-{mode}:{'flex' if value in {'row', 'column'} else 'grid'}")
            if value in {"row", "column"}:
                result.append(f"--sfbc-v4-flex-direction-{mode}:{value}")
            continue
        if key in {"grid_tracks", "grid_columns"}:
            if key == "grid_tracks":
                result.append(f"--sfbc-v4-cols-{mode}:{' '.join(value)}")
            elif "grid_tracks" not in style:
                result.append(f"--sfbc-v4-cols-{mode}:repeat({value},minmax(0,1fr))")
            continue
        if key in BOX:
            _, _, css_name = BOX[key]
            css_value = " ".join(f"{part}px" for part in value)
        else:
            css_name = CSS_NAMES[key]
            css_value = value
            if key == "border_bottom_color":
                css_value = style_color(value)
            elif key == "font_family":
                css_value = FONT_STACKS[value]
            elif key in {"column_span", "row_span"}:
                css_value = f"span {value}"
            elif key in METRICS:
                css_value = f"{value}{METRICS[key][2]}"
        result.append(f"--sfbc-v4-{css_name}-{mode}:{css_value}")
    return result
