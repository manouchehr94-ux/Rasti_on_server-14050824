from django import template

register = template.Library()

_EDGE_LABELS = {
    "not_provisioned": "آماده‌سازی‌نشده",
    "pending": "در انتظار",
    "provisioning": "در حال آماده‌سازی",
    "in_progress": "در حال انجام",
    "active": "فعال",
    "ready": "آماده",
    "degraded": "ناپایدار",
    "down": "از دسترس خارج",
    "failed": "ناموفق",
    "suspended": "تعلیق‌شده",
    "disconnected": "قطع‌شده",
    "none": "ثبت‌نشده",
    "unknown": "نامشخص",
}

_CERT_LABELS = {
    "none": "بدون گواهی",
    "not_provisioned": "صادرنشده",
    "pending": "در انتظار صدور",
    "in_progress": "در حال صدور",
    "issuing": "در حال صدور",
    "active": "معتبر",
    "valid": "معتبر",
    "ready": "آماده",
    "expiring": "نزدیک انقضا",
    "expired": "منقضی‌شده",
    "failed": "خطای صدور",
    "revoked": "لغوشده",
    "unknown": "نامشخص",
}

_OP_STATUS_LABELS = {
    "pending": "در انتظار",
    "submitted": "ارسال‌شده به عامل",
    "in_progress": "در حال اجرا",
    "succeeded": "موفق",
    "completed": "تکمیل‌شده",
    "failed": "ناموفق",
    "cancelled": "لغوشده",
}

_OK_VALUES = {"active", "valid", "ready", "succeeded", "completed", "connected", "verified"}
_WARN_VALUES = {"pending", "provisioning", "in_progress", "issuing", "submitted", "expiring", "degraded"}
_ERR_VALUES = {"failed", "down", "expired", "revoked", "suspended", "disconnected"}


def _norm(val):
    return str(val or "").strip().lower()


@register.filter
def pdc_edge_label(value):
    key = _norm(value)
    return _EDGE_LABELS.get(key, value or "—")


@register.filter
def pdc_cert_label(value):
    key = _norm(value)
    return _CERT_LABELS.get(key, value or "—")


@register.filter
def pdc_op_status_label(value):
    key = _norm(value)
    return _OP_STATUS_LABELS.get(key, value or "—")


@register.filter
def pdc_status_badge(value):
    key = _norm(value)
    if key in _OK_VALUES:
        return "pa-badge pa-ok"
    if key in _ERR_VALUES:
        return "pa-badge pa-off"
    if key in _WARN_VALUES:
        return "pa-badge pa-warn"
    return "pa-badge pdc-badge-neutral"
