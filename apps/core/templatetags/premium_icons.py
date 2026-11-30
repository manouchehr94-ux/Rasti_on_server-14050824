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
