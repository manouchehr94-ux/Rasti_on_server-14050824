"""Persian RTL formatting & bidi-isolation template filters for Operations Center (UX-03, UX-12)."""

from __future__ import annotations

from datetime import datetime, timezone as dt_timezone
from zoneinfo import ZoneInfo

from django import template
from django.utils.html import format_html

register = template.Library()

TEHRAN_TZ = ZoneInfo("Asia/Tehran")


def _parse_dt(value) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=dt_timezone.utc)
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=dt_timezone.utc)
        except ValueError:
            return None
    return None


@register.filter(name="ops_dt")
def ops_dt(value) -> str:
    """Format a datetime or ISO-8601 string in readable Tehran + UTC format with bidi isolation."""
    dt = _parse_dt(value)
    if dt is None:
        return "نامشخص"
    tehran = dt.astimezone(TEHRAN_TZ)
    utc = dt.astimezone(dt_timezone.utc)
    return format_html(
        '<bdi dir="ltr" class="pa-ltr-dt" title="UTC: {}">{}</bdi> <span class="pa-tz-tag">تهران</span>',
        utc.strftime("%Y-%m-%d %H:%M:%S UTC"),
        tehran.strftime("%Y-%m-%d %H:%M"),
    )


@register.filter(name="ops_bytes")
def ops_bytes(value) -> str:
    """Format an actual byte count honestly; never invent a size when None/unknown."""
    if value is None or value == "":
        return "نامشخص"
    try:
        n = float(value)
    except (TypeError, ValueError):
        return "نامشخص"
    if n < 0:
        return "نامشخص"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024.0 or unit == "TB":
            text = f"{int(n)} {unit}" if unit == "B" else f"{n:.1f} {unit}"
            return format_html('<bdi dir="ltr" class="pa-ltr-num">{}</bdi>', text)
        n /= 1024.0
    return "نامشخص"


@register.filter(name="ops_duration")
def ops_duration(seconds) -> str:
    """Format an actual duration in seconds into readable Persian; return نامشخص if unknown."""
    if seconds is None or seconds == "":
        return "نامشخص"
    try:
        sec = int(float(seconds))
    except (TypeError, ValueError):
        return "نامشخص"
    if sec < 0:
        return "نامشخص"
    if sec < 60:
        return f"{sec} ثانیه"
    mins, rem = divmod(sec, 60)
    if mins < 60:
        return f"{mins} دقیقه و {rem} ثانیه" if rem else f"{mins} دقیقه"
    hrs, mins = divmod(mins, 60)
    return f"{hrs} ساعت و {mins} دقیقه"


@register.filter(name="ops_short_sha")
def ops_short_sha(value) -> str:
    """Render a short 12-char commit/artifact SHA inside a bidi-isolated LTR span."""
    raw = str(value or "").strip()
    if not raw:
        return "نامشخص"
    return format_html('<bdi dir="ltr" class="pa-ltr-code" title="{}">{}</bdi>', raw, raw[:12])


@register.filter(name="ops_ltr")
def ops_ltr(value) -> str:
    """Wrap any technical ID, SHA, path, or counter in <bdi dir='ltr'>."""
    raw = str(value or "").strip()
    if not raw:
        return "—"
    return format_html('<bdi dir="ltr" class="pa-ltr-code">{}</bdi>', raw)
