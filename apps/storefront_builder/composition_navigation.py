"""Navigation icon names accepted by the V4 composition editor."""

from apps.core.premium_icons import resolve_icon

SOCIAL_ICONS = frozenset({"instagram", "telegram", "whatsapp"})
V4_ICONS = {
    "instagram": "instagram",
    "telegram": "telegram",
    "whatsapp": "whatsapp",
    "globe": "RS-0003",
    "mail": "RS-0120",
    "phone": "RS-0115",
    "search": "RS-0131",
    "user": "RS-0077",
    "cart": "RS-0185",
    "heart": "RS-0091",
    "star": "RS-0256",
    "link": "RS-0138",
}


def composition_icon(value):
    """Resolve a fixed social glyph or an approved premium asset identifier."""
    if not isinstance(value, str):
        return None
    if value in SOCIAL_ICONS:
        return value
    return resolve_icon(V4_ICONS.get(value, value))
