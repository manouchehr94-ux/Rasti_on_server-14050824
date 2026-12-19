"""Validate optional discount patches for every product import format."""
import re

from django import forms
from django.core.exceptions import ValidationError
from django.utils.dateparse import parse_datetime

from apps.core.services.csv_utils import normalize_import_text, parse_import_int
from apps.core.utils import normalize_digits

DISCOUNT_FIELDS = ("discount_percent", "discount_starts_at", "discount_ends_at")


class DiscountImportError(ValueError):
    def __init__(self, field, message):
        super().__init__(message)
        self.field = field


def discount_updates(row, existing_product):
    """Blank cells preserve existing values. Zero clears the whole discount."""
    updates = {}
    try:
        percent = parse_import_int(row.get("discount_percent"), field_name="درصد تخفیف")
    except ValueError as exc:
        raise DiscountImportError("discount_percent", str(exc)) from exc
    if percent is not None:
        if not 0 <= percent <= 100:
            raise DiscountImportError("discount_percent", "درصد تخفیف باید بین ۰ تا ۱۰۰ باشد.")
        updates["discount_percent"] = percent

    date_fields = DISCOUNT_FIELDS[1:]
    for field in date_fields:
        raw = normalize_digits(normalize_import_text(row.get(field)))
        if not raw:
            continue
        if raw.lower() == "clear":
            updates[field] = None
            continue
        try:
            parsed = parse_datetime(raw)
            if parsed is None or not re.match(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}", raw):
                raise ValueError
            updates[field] = forms.DateTimeField().clean(parsed)
        except (ValueError, OverflowError, ValidationError):
            raise DiscountImportError(field, "تاریخ و ساعت میلادی معتبر وارد کنید (ISO 8601).") from None

    if percent == 0:
        if any(updates.get(field) is not None for field in date_fields):
            raise DiscountImportError("discount_percent", "هنگام حذف تخفیف (درصد صفر)، تاریخ جدید وارد نکنید.")
        return {**updates, "discount_starts_at": None, "discount_ends_at": None}

    start, end = [updates.get(field, getattr(existing_product, field, None)) for field in date_fields]
    if updates and start is not None and end is not None and end <= start:
        raise DiscountImportError("discount_ends_at", "پایان تخفیف باید بعد از شروع آن باشد.")
    return updates
