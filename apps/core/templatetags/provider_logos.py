"""Local, presentation-only brand artwork. Unknown codes never imply a provider."""
from django import template
from django.templatetags.static import static
from django.utils.html import format_html

register = template.Library()

# Exact identifiers from the adapter registry and the shipping presets.
# Do not infer a brand from a merchant-defined display name or arbitrary URL.
BRAND_CODES = {
    "payment": frozenset({
        "zibal", "zarinpal", "pasargad", "saman", "parsian", "mellat",
        "sadad", "tejarat", "snappay", "torobpay",
    }),
    "shipping": frozenset({"post", "tipax", "chapar", "mahex", "snappbox", "alopeyk"}),
}


@register.simple_tag
def provider_logo(kind, code, inline_style=True):
    """Decorative logo next to an existing text label, or blank for generic methods.

    Use local PNG files; no remote requests, merchant-controlled paths, or
    readiness/availability changes. Preserve the source aspect ratio on a light
    tile even in dark themes. Fixed dimensions avoid layout shifts.
    """
    if not isinstance(kind, str) or not isinstance(code, str):
        return ""
    if code not in BRAND_CODES.get(kind, ()):
        return ""
    # The platform admin shell intentionally disallows inline styles; it
    # supplies the equivalent rule in its shared stylesheet.
    styling = format_html(
        ' style="{}"',
        'width:58px;height:38px;max-width:100%;object-fit:contain;'
        'box-sizing:border-box;padding:3px;background:#fff;border-radius:7px;'
        'display:inline-block;vertical-align:middle;flex:0 0 auto;',
    ) if inline_style else ""
    return format_html(
        '<img class="rs-provider-logo" data-provider-brand="{}" src="{}" '
        'alt="" aria-hidden="true" width="58" height="38" decoding="async"{}>',
        code, static(f"rastisi/provider-logos/{code}.png"), styling,
    )
