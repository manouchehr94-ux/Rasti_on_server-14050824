from django import template
from django.utils.html import escape

from apps.core import premium_icons

register = template.Library()
register.simple_tag(premium_icons.render_icon, name="premium_icon")
register.simple_tag(premium_icons.icon_url, name="premium_icon_url")


@register.filter
def field_icon(value):
    """Render known icon values, preserving unknown values as escaped text."""
    return premium_icons.render_icon(value, fallback=None) or escape(value)


@register.simple_tag
def premium_asset_icon(value, size=16):
    """Render a decorative approved asset in an isolated SVG image document."""
    from django.utils.html import format_html

    canonical = premium_icons.resolve_icon(value)
    if canonical is None:
        return ""
    return format_html(
        '<svg aria-hidden="true" focusable="false" data-premium-icon="{}" '
        'viewBox="0 0 24 24" width="{}" height="{}">'
        '<image href="{}" width="24" height="24"/></svg>',
        canonical, size, size, premium_icons.icon_url(canonical),
    )


@register.filter
def field_asset_icon(value):
    """Render stable icon markup while retaining escaped unknown text."""
    return premium_asset_icon(value, size="1em") or escape(value)
