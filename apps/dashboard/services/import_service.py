"""موتورِ واردات (Import) — کالا/تنوع/موجودی — checkpoint 4B. فایلِ اصلی XLSX
است (``import_xlsx``: هدرها/مقدارهایِ فارسی ← کلیدهایِ داخلیِ همین ماژول)؛ CSV
برایِ سازگاری با فایل‌هایِ قدیمی همچنان پذیرفته می‌شود.

نگاه کنید به ADR-55 (چرخه‌ی عمرِ Job)، ADR-56 (اتمیکیِ دسته‌ای)، ADR-57
(تشخیصِ هویتِ پایدار)، ADR-58 (یکپارچگیِ سرویسِ کالا)، ADR-59 (تنوع و
موتورِ تنوع)، ADR-60 (موجودی و ایمنیِ رزرو)، ADR-61 (idempotency) در
``SAAS_DOMAIN_DECISIONS.md``.

**قاعده‌ی طلایی**: پیش‌نمایش (dry-run) و اجرا از دقیقاً همان مسیرِ
اعتبارسنجی عبور می‌کنند — ``_validate_product_row``/``_validate_variant_row``/
``_validate_inventory_row`` هیچ‌گاه دو نسخه ندارند؛ فقط پارامترِ
``dry_run`` تعیین می‌کند که آیا در انتها چیزی در دیتابیس نوشته شود یا نه."""

import hashlib
import json
import logging
import re
from dataclasses import dataclass, field as dataclass_field
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from apps.catalog.models import (
    Attribute, Brand, Category, Product, ProductAttributeValue, ProductOption, ProductVariant, Specification, StockMovement, Warehouse,
)
from apps.catalog.services import attribute_service
from apps.catalog.services.inventory_service import (
    InsufficientStockError,
    InvalidRestockWarehouseError,
    adjust_stock_manually,
    adjust_warehouse_stock,
)
from apps.catalog.services.variant_engine_service import VariantEngineError, generate_variants, set_default_variant
from apps.core.models import AuditLogEntry, ImportJob, ImportRowResult
from apps.core.services.audit_service import record_audit_event
from apps.core.services import xlsx_utils
from apps.core.services.csv_utils import (
    CsvRowLimitExceededError,
    CsvUploadError,
    normalize_import_text,
    parse_import_bool,
    parse_import_decimal,
    parse_import_int,
    read_csv_rows_bounded,
)
from apps.core.utils import normalization_key, normalize_digits
from apps.dashboard.services import import_proposals
from apps.dashboard.services.catalog_admin_service import default_vendor, generate_unique_slug
from apps.orders.models import TaxClass

logger = logging.getLogger(__name__)

DEFAULT_BATCH_SIZE = 100
MAX_VARIANT_OPTION_AXES = 3
#: سقفِ تعدادِ ردیفِ خطا که برایِ یک Job در دیتابیس نگه داشته می‌شود
#: (checkpoint 4B §22) — ``ImportRowResult`` همیشه برایِ همه‌ی ردیف‌ها ساخته
#: می‌شود، اما اگر تعدادِ ردیف‌هایِ نامعتبر/ناموفق از این عدد بیشتر شود،
#: ``error_summary`` این را صریحاً اعلام می‌کند (نه این‌که بی‌صدا قطع شود).
MAX_STORED_ERROR_ROWS = 5_000

PRODUCT_STATUS_VALUES = {choice for choice, _ in Product.Status.choices}

#: تعریفِ ستون‌هایِ هر نوعِ واردات — منبعِ واحدِ حقیقت برایِ دانلودِ
#: قالبِ CSV و راهنمایِ UI (checkpoint 4B §19). ستونِ اول در هر فهرست،
#: ستونِ هدرِ فایلِ قالب است.
IMPORT_COLUMNS = {
    ImportJob.ImportType.PRODUCTS: [
        "product_id", "sku", "name", "slug", "barcode", "status", "brand_code", "category_code",
        "price", "stock", "weight_grams", "requires_shipping", "tax_class_code",
        "seo_title", "seo_description", "subtitle",
    ],
    ImportJob.ImportType.VARIANTS: [
        "product_id", "product_sku", "variant_id", "variant_sku", "barcode",
        "option_1_code", "option_1_value_code", "option_2_code", "option_2_value_code",
        "option_3_code", "option_3_value_code",
        "price", "compare_at_price", "cost", "stock", "weight_grams", "is_active", "is_default",
    ],
    ImportJob.ImportType.INVENTORY: [
        "warehouse_code", "product_id", "product_sku", "variant_id", "variant_sku",
        "mode", "quantity", "reason", "note",
    ],
}


class ImportServiceError(Exception):
    """خطای سطحِ Job (نه ردیف) — مثلاً حالتِ اجرا یا نوعِ واردات نامعتبر است."""


@dataclass
class RowOutcome:
    row_number: int
    source_identifier: str
    status: str  # valid / invalid / created / updated / skipped / failed
    errors: list = dataclass_field(default_factory=list)
    warnings: list = dataclass_field(default_factory=list)
    target_object_type: str = ""
    target_object_id: int | None = None
    normalized_data_summary: dict = dataclass_field(default_factory=dict)


# ================================================================== کالا (Product)

def _automatic_import_sku(row: dict) -> str:
    """Give an unidentified row a stable SKU without matching by product name."""
    if normalize_import_text(row.get("product_id")) or normalize_import_text(row.get("sku")):
        return ""
    # XLSX reference mapping can replace a cell with a current catalog slug.
    # Use the original cells so changing a catalog slug cannot create a duplicate.
    source_cells = row.get("__raw__") or row.items()
    fields = sorted(
        (key, text) for key, value in source_cells
        if not key.startswith("__") and (text := normalize_import_text(value))
    )
    encoded = json.dumps(fields, ensure_ascii=False).encode("utf-8")
    return "IMP-" + hashlib.sha256(encoded).hexdigest()[:32]


def _product_lookup_cache(store, rows: list[dict]) -> dict:
    """پیش‌واکشیِ یک‌جای مرجع‌هایِ Store-scoped — به‌جایِ یک کوئری به‌ازایِ
    هر سلولِ CSV (checkpoint 4B §26). فقط شناسه‌هایی که واقعاً در فایل
    ارجاع شده‌اند واکشی می‌شوند، نه کلِ کاتالوگ."""
    product_ids = set()
    skus = set()
    automatic_skus = set()
    for row in rows:
        raw_id = normalize_import_text(row.get("product_id"))
        if raw_id.isdigit():
            product_ids.add(int(raw_id))
        sku = normalize_import_text(row.get("sku"))
        if sku:
            skus.add(sku)
        elif (automatic_sku := _automatic_import_sku(row)):
            automatic_skus.add(automatic_sku)

    products_by_id = {
        p.pk: p for p in Product.objects.filter(store=store, pk__in=product_ids).select_related("brand", "category", "tax_class")
    }
    products_by_sku = {
        p.sku: p for p in Product.objects.filter(store=store, sku__in=skus | automatic_skus).select_related("brand", "category", "tax_class")
    }
    foreign_product_ids = set(
        Product.objects.filter(pk__in=product_ids).exclude(store=store).values_list("pk", flat=True)
    )
    return {
        "products_by_id": products_by_id,
        "products_by_sku": products_by_sku,
        "explicit_skus": skus,
        "seen_automatic_skus": set(),
        "foreign_product_ids": foreign_product_ids,
        "brands_by_slug": {b.slug: b for b in Brand.objects.filter(store=store)},
        "categories_by_slug": {c.slug: c for c in Category.objects.filter(store=store, parent__isnull=False)},
        "tax_classes_by_code": {t.code: t for t in TaxClass.objects.filter(store=store)},
        "default_vendor": default_vendor(store),
        # مواردِ مرجعِ پیشنهادی (برند/دسته/ویژگی): نمایه‌یِ هم‌ارزیِ Store + وضعیتِ پیشنهادهایِ Job (``_validate_all``/``_apply_all`` پرش می‌کنند)
        "ref_index": import_proposals.ReferenceIndex(store),
        "proposal_book": import_proposals.ProposalBook(None),
    }


_PAIR_SPLIT = re.compile(r"[;؛\n\r]+")
MAX_PAIRS_PER_CELL = 40


def _parse_pairs(raw, *, column: str):
    """سلولِ «عنوان: مقدار؛ عنوان: مقدار» → ``([(عنوان، مقدار)], [خطا])``. نویسه‌هایِ جداکننده: «؛» ،«;» و خطِ جدید."""
    pairs, errors, seen = [], [], set()
    for chunk in _PAIR_SPLIT.split(str(raw or "")):
        chunk = chunk.strip()
        if not chunk:
            continue
        label, sep, value = chunk.replace("：", ":").partition(":")
        label, value = import_proposals.display_name(label), import_proposals.display_name(value)
        if not sep or not label or not value:
            errors.append(f"«{chunk[:40]}» در ستونِ «{column}» به شکلِ «عنوان: مقدار» نیست.")
            continue
        if len(label) > 100 or len(value) > 300:
            errors.append(f"عنوان یا مقدارِ «{label[:30]}» در ستونِ «{column}» بیش از حدِ مجاز طولانی است.")
            continue
        key = import_proposals.entity_key(label)
        if key in seen:
            errors.append(f"عنوانِ «{label}» در ستونِ «{column}» تکرار شده است.")
            continue
        seen.add(key)
        pairs.append((label, value))
    if len(pairs) > MAX_PAIRS_PER_CELL:
        errors.append(f"در ستونِ «{column}» حداکثر {MAX_PAIRS_PER_CELL} مورد مجاز است.")
    return pairs, errors


def _need_reference(cache, kind, name, parent, *, label: str, errors: list, awaiting: list):
    """مرجعِ ناموجود: اگر ردشده باشد خطای قابل‌اصلاح، وگرنه «منتظرِ تأیید» (پیشنهاد در پیش‌نمایش ثبت می‌شود)."""
    existing = cache["proposal_book"].get(kind, name, parent)
    if existing is not None and existing.status == import_proposals.S.REJECTED:
        errors.append(f"{label} «{name}» رد شد؛ نام را اصلاح کنید (یا ستون را خالی بگذارید) و فایل را دوباره بارگذاری کنید.")
        return
    awaiting.append(import_proposals.proposal_ref(kind, name, parent))
    errors.append(f"{label} «{name}» در این فروشگاه نیست و هنوز تأیید نشده است؛ پس از تأییدِ مورد جدید این ردیف معتبر می‌شود.")


def _resolve_attribute_ops(pairs, *, cache, errors: list, awaiting: list):
    """جفت‌هایِ «ویژگی: مقدار» → عملیاتِ انتسابِ توصیفی. ویژگی/مقدارِ ناموجود ⇒ منتظرِ تأیید (هرگز ساخته نمی‌شود)."""
    index, ops = cache["ref_index"], []
    for label, raw in pairs:
        attribute = index.attribute(label)
        if attribute is None:
            _need_reference(cache, import_proposals.K.ATTRIBUTE, label, "", label="ویژگیِ", errors=errors, awaiting=awaiting)
            continue
        dt = attribute.data_type
        if dt == Attribute.DataType.TEXT:
            if len(raw) > 500:
                errors.append(f"مقدارِ ویژگیِ «{attribute.label}» بیش از ۵۰۰ نویسه است.")
            else:
                ops.append(("text", attribute, raw))
        elif dt == Attribute.DataType.NUMBER:
            try:
                ops.append(("number", attribute, Decimal(normalize_digits(raw).replace("٬", "").replace(",", "").strip())))
            except InvalidOperation:
                errors.append(f"مقدارِ «{raw}» برایِ ویژگیِ «{attribute.label}» عدد نیست.")
        elif dt == Attribute.DataType.BOOLEAN:
            try:
                ops.append(("boolean", attribute, parse_import_bool(raw)))
            except ValueError:
                errors.append(f"مقدارِ «{raw}» برایِ ویژگیِ «{attribute.label}» باید «بله» یا «خیر» باشد.")
        elif dt in Attribute.CHOICE_DATA_TYPES:
            names = [import_proposals.display_name(v) for v in re.split(r"[،,|]", raw)] if dt == Attribute.DataType.MULTISELECT else [raw]
            picked = []
            for name in filter(None, names):
                value = index.attribute_value(attribute, name)
                if value is None:
                    _need_reference(cache, import_proposals.K.ATTRIBUTE_VALUE, name, attribute.label, label=f"مقدارِ ویژگیِ «{attribute.label}»:", errors=errors, awaiting=awaiting)
                else:
                    picked.append(value)
            if picked:
                ops.append(("multi" if dt == Attribute.DataType.MULTISELECT else "choice", attribute, picked))
        else:
            errors.append(f"ویژگیِ «{attribute.label}» از نوعِ تاریخ است و در ورودِ گروهی پشتیبانی نمی‌شود؛ آن را از صفحه‌ی کالا وارد کنید.")
    return ops


def _resolve_product_identity(store, row: dict, *, cache: dict):
    """اولویتِ هویتِ پایدار (checkpoint 4B §7): شناسه‌ی Store-scoped >
    SKUِ Store-scoped > بدونِ تطبیق. یک شناسه‌ی متعلق به Store دیگر همیشه
    خطا است — هرگز بی‌صدا به SKU سقوط نمی‌کند."""
    raw_id = normalize_import_text(row.get("product_id"))
    if raw_id:
        if not raw_id.isdigit():
            return None, f"«product_id» نامعتبر است: {raw_id}"
        product_id = int(raw_id)
        if product_id in cache["foreign_product_ids"]:
            return None, "این شناسه‌ی کالا متعلق به فروشگاه دیگری است."
        product = cache["products_by_id"].get(product_id)
        if product is None:
            return None, f"کالایی با شناسه‌ی «{product_id}» در این فروشگاه یافت نشد."
        return product, None

    sku = normalize_import_text(row.get("sku"))
    if sku:
        return cache["products_by_sku"].get(sku), None

    return None, None


def _validate_product_row(row_number: int, row: dict, *, store, mode: str, cache: dict) -> tuple[RowOutcome, dict | None, "Product | None"]:
    """اعتبارسنجیِ یک ردیفِ واردات کالا — چه در پیش‌نمایش چه در اجرا صدا
    زده می‌شود. خروجی: (نتیجه، دیکشنریِ فیلدهایِ نرمال‌شده یا None اگر
    نامعتبر، Productِ هدف یا None اگر ایجادِ تازه لازم است)."""
    errors, warnings = [], []
    sku = normalize_import_text(row.get("sku"))
    source_identifier = normalize_import_text(row.get("product_id")) or sku or f"row-{row_number}"

    existing_product, identity_error = _resolve_product_identity(store, row, cache=cache)
    if identity_error:
        errors.append(identity_error)

    is_update = existing_product is not None
    if mode == ImportJob.Mode.CREATE_ONLY and is_update:
        errors.append("این ردیف با کالایِ موجود مطابقت دارد؛ حالتِ «فقط ایجاد» آن را رد می‌کند.")
    if mode == ImportJob.Mode.UPDATE_ONLY and not is_update and not identity_error:
        errors.append("این ردیف با هیچ کالایِ موجودی مطابقت ندارد؛ حالتِ «فقط به‌روزرسانی» آن را رد می‌کند.")

    name = normalize_import_text(row.get("name"))
    if not name and not is_update:
        errors.append("«name» برایِ ایجادِ کالایِ تازه الزامی است.")
    elif not name and is_update:
        name = existing_product.name

    subtitle = normalize_import_text(row.get("subtitle"))
    if len(subtitle) > Product._meta.get_field("subtitle").max_length:
        errors.append("زیرعنوان کالا حداکثر ۱۶۰ نویسه است.")

    if sku and not is_update:
        # SKU باید در همین Store یکتا باشد؛ برخوردِ آن با کالایِ دیگر (نه
        # همان کالایِ در حالِ به‌روزرسانی) خطاست.
        clashing = cache["products_by_sku"].get(sku)
        if clashing is not None and (existing_product is None or clashing.pk != existing_product.pk):
            errors.append(f"SKUِ «{sku}» قبلاً به کالایِ دیگری اختصاص دارد.")

    status = normalize_import_text(row.get("status")) or (existing_product.status if is_update else Product.Status.ACTIVE)
    if status not in PRODUCT_STATUS_VALUES:
        errors.append(f"وضعیتِ «{status}» نامعتبر است.")

    price = None
    try:
        price = parse_import_decimal(row.get("price"), field_name="قیمت")
    except ValueError as exc:
        errors.append(str(exc))
    if price is None and not is_update:
        errors.append("«price» برایِ ایجادِ کالایِ تازه الزامی است.")
    elif price is not None and price < 0:
        errors.append("قیمت نمی‌تواند منفی باشد.")

    stock = None
    try:
        stock = parse_import_int(row.get("stock"), field_name="موجودی")
    except ValueError as exc:
        errors.append(str(exc))
    if stock is not None and stock < 0:
        errors.append("موجودی نمی‌تواند منفی باشد.")

    weight_grams = None
    try:
        weight_grams = parse_import_int(row.get("weight_grams"), field_name="وزن")
    except ValueError as exc:
        errors.append(str(exc))

    requires_shipping = True
    try:
        requires_shipping = parse_import_bool(
            row.get("requires_shipping"),
            default=existing_product.requires_shipping if is_update else True,
        )
    except ValueError as exc:
        errors.append(str(exc))

    awaiting: list = []
    index = cache["ref_index"]

    brand = None
    brand_code = normalize_import_text(row.get("brand_code"))
    if brand_code:
        brand = cache["brands_by_slug"].get(brand_code) or index.brand(brand_code)
        if brand is None:
            _need_reference(cache, import_proposals.K.BRAND, brand_code, "", label="برندِ", errors=errors, awaiting=awaiting)

    category = None
    category_code = normalize_import_text(row.get("category_code"))
    if category_code:
        category = cache["categories_by_slug"].get(category_code)
        if category is None:
            resolution = index.resolve_category(category_code)
            if resolution.category is not None:
                category = resolution.category
            elif resolution.error:
                errors.append(f"دسته‌بندیِ «{category_code}»: {resolution.error}")
            else:
                for kind, name, parent in resolution.proposals:
                    label = "دسته‌بندیِ اصلیِ" if kind == import_proposals.K.CATEGORY else "زیردسته‌بندیِ"
                    _need_reference(cache, kind, name, parent, label=label, errors=errors, awaiting=awaiting)
    elif not is_update:
        errors.append("«category_code» برایِ ایجادِ کالایِ تازه الزامی است.")

    specs, spec_errors = _parse_pairs(row.get("specifications"), column="مشخصات فنی")
    errors.extend(spec_errors)
    attr_pairs, attr_errors = _parse_pairs(row.get("attributes_text"), column="ویژگی‌ها")
    errors.extend(attr_errors)
    attribute_ops = _resolve_attribute_ops(attr_pairs, cache=cache, errors=errors, awaiting=awaiting)

    tax_class = None
    tax_class_code = normalize_import_text(row.get("tax_class_code"))
    tax_class_cleared = False
    if tax_class_code:
        tax_class = cache["tax_classes_by_code"].get(tax_class_code)
        if tax_class is None:
            errors.append(f"دسته‌ی مالیاتیِ «{tax_class_code}» در این فروشگاه یافت نشد.")
        elif not tax_class.is_active:
            warnings.append(f"دسته‌ی مالیاتیِ «{tax_class_code}» غیرفعال است.")
    elif "tax_class_code" in row and is_update:
        tax_class_cleared = True  # explicit empty column value on update → clear override

    vendor = cache["default_vendor"]
    if not is_update and vendor is None:
        errors.append("این فروشگاه هنوز هیچ فروشنده‌ای ندارد؛ کالای تازه قابل‌ایجاد نیست.")

    if errors:
        outcome = RowOutcome(
            row_number=row_number, source_identifier=source_identifier, status=ImportRowResult.RowStatus.INVALID,
            errors=errors, warnings=warnings,
            # ردیفی که *فقط* به‌خاطرِ مواردِ تازه (پیشنهادی) معتبر نیست؛ اگر خطایِ دیگری هم دارد (نامِ خالی، قیمتِ نامعتبر،
            # مورد رد‌شده ...) یک ردیفِ خطادار است و پیشنهادی ثبت نمی‌شود تا فایل اصلاح شود. ``sync_from_outcomes`` از این می‌خواند.
            normalized_data_summary={
                **({"awaiting": awaiting} if awaiting and len(errors) == len(awaiting) else {}),
                **({"product_name": name[:150]} if name else {}),
            },
        )
        return outcome, None, existing_product

    normalized = {
        "specs": specs, "attribute_ops": attribute_ops,
        "name": name, "subtitle": subtitle, "sku": sku, "slug": normalize_import_text(row.get("slug")),
        "barcode": normalize_import_text(row.get("barcode")),
        "status": status, "price": price, "stock": stock, "weight_grams": weight_grams,
        "requires_shipping": requires_shipping,
        "brand": brand, "category": category, "tax_class": tax_class, "tax_class_cleared": tax_class_cleared,
        "seo_title": normalize_import_text(row.get("seo_title")),
        "seo_description": normalize_import_text(row.get("seo_description")),
    }
    outcome = RowOutcome(
        row_number=row_number, source_identifier=source_identifier, status=ImportRowResult.RowStatus.VALID,
        warnings=warnings, normalized_data_summary={"product_name": (name or "")[:150]} if name else {},
    )
    return outcome, normalized, existing_product


def _apply_product_row(*, store, normalized: dict, existing_product, vendor, actor) -> tuple[Product, bool]:
    """اعمالِ واقعیِ یک ردیفِ معتبر — فقط از مسیرِ سرویس/مدل (``full_clean``،
    ``generate_unique_slug``، ``adjust_stock_manually``) — هرگز موجودی را
    مستقیم نمی‌نویسد (checkpoint 4B §8/§10). ``vendor`` فقط برایِ ایجادِ
    کالایِ تازه لازم است (Store-scoped، از ``default_vendor`` در کش)."""
    is_create = existing_product is None
    product = existing_product or Product(store=store, vendor=vendor, category=normalized["category"])

    if not is_create and normalized["category"] is not None:
        product.category = normalized["category"]

    product.name = normalized["name"]
    if normalized["sku"]:
        product.sku = normalized["sku"]
    elif is_create:
        product.sku = ""
    product.slug = normalized["slug"] or generate_unique_slug(Product, normalized["name"], store=store, instance=product)
    if normalized["subtitle"]:
        product.subtitle = normalized["subtitle"]
    if normalized["barcode"]:
        product.barcode = normalized["barcode"]
    product.status = normalized["status"]
    if normalized["weight_grams"] is not None:
        product.weight_grams = normalized["weight_grams"]
    product.requires_shipping = normalized["requires_shipping"]
    if normalized["brand"] is not None:
        product.brand = normalized["brand"]
    if normalized["tax_class"] is not None:
        product.tax_class = normalized["tax_class"]
    elif normalized["tax_class_cleared"]:
        product.tax_class = None
    if normalized["price"] is not None:
        product.price = normalized["price"]
    if normalized["seo_title"]:
        product.seo_title = normalized["seo_title"]
    if normalized["seo_description"]:
        product.seo_description = normalized["seo_description"]

    product.full_clean(exclude=["stock"])
    product.save()

    if normalized["stock"] is not None:
        adjust_stock_manually(store=store, product=product, new_stock=normalized["stock"], actor=actor, note="Import")

    _apply_specs_and_attributes(product, normalized)
    return product, is_create


def _apply_specs_and_attributes(product, normalized: dict) -> None:
    """مشخصاتِ فنی (به‌روزرسانیِ هم‌عنوان، افزودنِ تازه؛ هیچ موردی حذف نمی‌شود) و ویژگی‌هایِ توصیفی — از سرویس‌هایِ خودِ کاتالوگ."""
    specs = normalized.get("specs") or []
    if specs:
        existing = {import_proposals.entity_key(s.label): s for s in Specification.objects.filter(product=product)}
        order = max([s.order for s in existing.values()] or [0])
        for label, value in specs:
            spec = existing.get(import_proposals.entity_key(label))
            if spec is not None:
                if spec.value != value:
                    spec.value = value
                    spec.save(update_fields=["value", "updated_at"])
            else:
                order += 1
                existing[import_proposals.entity_key(label)] = Specification.objects.create(product=product, label=label, value=value, order=order)
    for kind, attribute, payload in normalized.get("attribute_ops") or []:
        if kind == "text":
            attribute_service.set_product_attribute_value(product, attribute, text_value=payload)
        elif kind == "number":
            attribute_service.set_product_attribute_value(product, attribute, number_value=payload)
        elif kind == "boolean":
            attribute_service.set_product_attribute_value(product, attribute, boolean_value=payload)
        elif kind == "choice":
            attribute_service.set_product_attribute_value(product, attribute, value=payload[0])
        elif kind == "multi":
            ProductAttributeValue.objects.filter(product=product, attribute=attribute).exclude(value__in=payload).delete()
            for value in payload:
                attribute_service.add_product_attribute_multiselect_value(product, attribute, value)


# ================================================================== تنوع (Variant)
#
# نگاه کنید به ADR-59. این کدبیس هیچ فیلدِ «کد»ی روی ProductOption/
# ProductOptionValue ندارد (فقط ``label``/``normalized_label``) — پس
# ستون‌هایِ ``option_N_code``/``option_N_value_code`` با تطبیقِ
# normalized_label حل می‌شوند، نه یک فیلدِ کدِ جداگانه (که وجود ندارد).
#
# موتورِ تنوع (``generate_variants``) رویِ *همه‌ی* مقادیرِ فعالِ محورهایِ
# کالا حاصل‌ضربِ دکارتی می‌سازد — نه فقط ترکیب‌هایِ ذکرشده در فایل. واردات
# تنوع هرگز محور/مقدارِ تازه نمی‌سازد (آن‌ها باید از پیش، از طریقِ UIِ
# محورهایِ تنوع، فعال شده باشند) — فقط از رویِ ترکیبِ مقادیرِ *موجود و
# فعال* شناسه می‌سازد، سپس (فقط اگر لازم باشد) ``generate_variants`` را
# یک‌بار به‌ازایِ هر کالا صدا می‌زند تا آن ترکیب واقعاً یک ردیفِ
# ProductVariant داشته باشد، و در انتها ستون‌هایِ فایل (SKU/قیمت/موجودی/...)
# را رویِ همان تنوع اعمال می‌کند.


def _variant_lookup_cache(store, rows: list[dict]) -> dict:
    product_ids, product_skus, variant_ids, variant_skus = set(), set(), set(), set()
    for row in rows:
        raw_pid = normalize_import_text(row.get("product_id"))
        if raw_pid.isdigit():
            product_ids.add(int(raw_pid))
        psku = normalize_import_text(row.get("product_sku"))
        if psku:
            product_skus.add(psku)
        raw_vid = normalize_import_text(row.get("variant_id"))
        if raw_vid.isdigit():
            variant_ids.add(int(raw_vid))
        vsku = normalize_import_text(row.get("variant_sku"))
        if vsku:
            variant_skus.add(vsku)

    products_by_id = {p.pk: p for p in Product.objects.filter(store=store, pk__in=product_ids)}
    products_by_sku = {p.sku: p for p in Product.objects.filter(store=store, sku__in=product_skus)}
    foreign_product_ids = set(
        Product.objects.filter(pk__in=product_ids).exclude(store=store).values_list("pk", flat=True)
    )

    all_products = list(products_by_id.values()) + list(products_by_sku.values())
    product_pks = {p.pk for p in all_products}

    variants_by_id = {
        v.pk: v for v in ProductVariant.objects.filter(store=store, pk__in=variant_ids).select_related("product")
    }
    variants_by_sku = {
        v.sku: v for v in ProductVariant.objects.filter(store=store, sku__in=variant_skus).select_related("product")
    }
    foreign_variant_ids = set(
        ProductVariant.objects.filter(pk__in=variant_ids).exclude(store=store).values_list("pk", flat=True)
    )

    options_by_product: dict[int, dict[str, ProductOption]] = {}
    values_by_option: dict[int, dict[str, "object"]] = {}
    existing_variants_by_combination: dict[int, dict[str, ProductVariant]] = {}
    legacy_products: set[int] = set()
    for product in Product.objects.filter(pk__in=product_pks).prefetch_related("options__values", "variants"):
        legacy = product.variants.filter(combination_key="").exists()
        if legacy:
            legacy_products.add(product.pk)
        options_by_product[product.pk] = {
            normalization_key(o.label): o for o in product.options.all() if o.is_active
        }
        for option in product.options.all():
            values_by_option[option.pk] = {
                normalization_key(v.label): v for v in option.values.all() if v.is_active
            }
        existing_variants_by_combination[product.pk] = {
            v.combination_key: v for v in product.variants.all() if v.combination_key
        }

    return {
        "products_by_id": products_by_id, "products_by_sku": products_by_sku,
        "foreign_product_ids": foreign_product_ids,
        "variants_by_id": variants_by_id, "variants_by_sku": variants_by_sku,
        "foreign_variant_ids": foreign_variant_ids,
        "options_by_product": options_by_product, "values_by_option": values_by_option,
        "existing_variants_by_combination": existing_variants_by_combination,
        "legacy_products": legacy_products,
        "regenerated_product_ids": set(),
        # ترکیب‌هایی که پیش از شروعِ این اجرا وجود داشتند. ``generate_variants``
        # همه‌ی ترکیب‌هایِ یک کالا را یک‌جا می‌سازد؛ ترکیب‌هایی که فقط در اثرِ همین
        # اجرا ساخته شده‌اند برایِ ردیف‌هایِ فایل «تازه» حساب می‌شوند، نه «موجود».
        "initial_combinations": {
            pk: set(by_key) for pk, by_key in existing_variants_by_combination.items()
        },
    }


def _resolve_variant_parent_product(store, row: dict, *, cache: dict):
    raw_pid = normalize_import_text(row.get("product_id"))
    if raw_pid:
        if not raw_pid.isdigit():
            return None, f"«product_id» نامعتبر است: {raw_pid}"
        product_id = int(raw_pid)
        if product_id in cache["foreign_product_ids"]:
            return None, "این شناسه‌ی کالا متعلق به فروشگاه دیگری است."
        product = cache["products_by_id"].get(product_id)
        if product is None:
            return None, f"کالایی با شناسه‌ی «{product_id}» در این فروشگاه یافت نشد."
        return product, None

    psku = normalize_import_text(row.get("product_sku"))
    if psku:
        product = cache["products_by_sku"].get(psku)
        if product is None:
            return None, f"کالایی با SKUِ «{psku}» در این فروشگاه یافت نشد."
        return product, None

    return None, "یکی از «product_id» یا «product_sku» الزامی است."


def _resolve_variant_option_pairs(product, row: dict, *, cache: dict):
    """جفت‌هایِ (ProductOption، ProductOptionValue) را از رویِ ستون‌هایِ
    ``option_N_code``/``option_N_value_code`` حل می‌کند — فقط اگر محور/مقدار
    از پیش رویِ همین کالا فعال باشد (هرگز محور/مقدارِ تازه نمی‌سازد)."""
    pairs = []
    errors = []
    options_by_label = cache["options_by_product"].get(product.pk, {})
    for axis_index in range(1, MAX_VARIANT_OPTION_AXES + 1):
        option_code = normalize_import_text(row.get(f"option_{axis_index}_code"))
        value_code = normalize_import_text(row.get(f"option_{axis_index}_value_code"))
        if not option_code and not value_code:
            continue
        if not option_code or not value_code:
            errors.append(f"محورِ {axis_index}: هم کدِ محور و هم کدِ مقدار باید داده شوند.")
            continue
        option = options_by_label.get(normalization_key(option_code))
        if option is None:
            errors.append(f"محورِ «{option_code}» رویِ این کالا فعال نیست.")
            continue
        value = cache["values_by_option"].get(option.pk, {}).get(normalization_key(value_code))
        if value is None:
            errors.append(f"مقدارِ «{value_code}» برایِ محورِ «{option_code}» فعال نیست.")
            continue
        pairs.append((option, value))
    return pairs, errors


def _combination_key_for_pairs(pairs) -> str:
    return "-".join(str(value.pk) for _option, value in sorted(pairs, key=lambda pair: pair[1].pk))


def _validate_variant_row(row_number: int, row: dict, *, store, mode: str, cache: dict):
    errors, warnings = [], []
    source_identifier = (
        normalize_import_text(row.get("variant_id"))
        or normalize_import_text(row.get("variant_sku"))
        or f"row-{row_number}"
    )

    # ۱) ابتدا تنوع را (اگر شناسه‌ی تنوع/SKUِ تنوع داده شده) حل می‌کنیم — چون
    # یک ``variant_id`` معتبر خودش کالایِ والد را مشخص می‌کند و نیازی به
    # ذکرِ مجددِ ``product_id``/``product_sku`` نیست (checkpoint 4B §11).
    existing_variant = None
    raw_vid = normalize_import_text(row.get("variant_id"))
    variant_sku = normalize_import_text(row.get("variant_sku"))
    if raw_vid:
        if not raw_vid.isdigit():
            errors.append(f"«variant_id» نامعتبر است: {raw_vid}")
        else:
            variant_id = int(raw_vid)
            if variant_id in cache["foreign_variant_ids"]:
                errors.append("این شناسه‌ی تنوع متعلق به فروشگاه دیگری است.")
            else:
                existing_variant = cache["variants_by_id"].get(variant_id)
                if existing_variant is None:
                    errors.append(f"تنوعی با شناسه‌ی «{variant_id}» در این فروشگاه یافت نشد.")
    elif variant_sku:
        existing_variant = cache["variants_by_sku"].get(variant_sku)

    # ۲) کالایِ والد: مرجعِ صریح (product_id/product_sku) در اولویت است؛ در
    # نبودِ آن، از تنوعِ حل‌شده استخراج می‌شود. اگر هر دو داده شده باشند،
    # باید سازگار باشند.
    has_product_ref = bool(normalize_import_text(row.get("product_id")) or normalize_import_text(row.get("product_sku")))
    product = None
    if has_product_ref:
        product, product_error = _resolve_variant_parent_product(store, row, cache=cache)
        if product_error:
            errors.append(product_error)
    elif existing_variant is not None:
        product = existing_variant.product
    elif not errors:
        errors.append("یکی از «product_id»، «product_sku»، «variant_id» یا «variant_sku» الزامی است.")

    if existing_variant is not None and product is not None and existing_variant.product_id != product.pk:
        errors.append("این تنوع متعلق به کالایِ دیگری است.")

    if product is not None:
        source_identifier = source_identifier if raw_vid or variant_sku else f"{product.sku or product.pk}-row-{row_number}"
        if product.pk in cache["legacy_products"]:
            errors.append("این کالا هنوز تنوع‌هایِ تک‌محوره‌ی قدیمی دارد؛ موتورِ چندمحوره برایِ آن قابل‌اجرا نیست.")

    pairs, pair_errors = [], []
    combination_key = ""
    generated_by_run = False
    if not errors and product is not None:
        pairs, pair_errors = _resolve_variant_option_pairs(product, row, cache=cache)
        errors.extend(pair_errors)
        if pairs and not pair_errors:
            combination_key = _combination_key_for_pairs(pairs)
            if existing_variant is None:
                existing_variant = cache["existing_variants_by_combination"].get(product.pk, {}).get(combination_key)
                if existing_variant is not None and combination_key not in cache["initial_combinations"].get(product.pk, set()):
                    generated_by_run = True

    is_update = existing_variant is not None and not generated_by_run
    if mode == ImportJob.Mode.CREATE_ONLY and is_update:
        errors.append("این ردیف با تنوعِ موجود مطابقت دارد؛ حالتِ «فقط ایجاد» آن را رد می‌کند.")
    if mode == ImportJob.Mode.UPDATE_ONLY and not is_update:
        errors.append("این ردیف با هیچ تنوعِ موجودی مطابقت ندارد؛ حالتِ «فقط به‌روزرسانی» آن را رد می‌کند.")
    if not is_update and not combination_key and not errors:
        errors.append("برایِ ایجادِ تنوعِ تازه، محورها/مقادیرِ آن (option_N_code/option_N_value_code) الزامی است.")

    if variant_sku and (existing_variant is None or existing_variant.sku != variant_sku):
        clashing = cache["variants_by_sku"].get(variant_sku)
        if clashing is not None and (existing_variant is None or clashing.pk != existing_variant.pk):
            errors.append(f"SKUِ تنوعِ «{variant_sku}» قبلاً به تنوعِ دیگری اختصاص دارد.")

    extra_price = compare_at_price = cost = stock = weight_grams = None
    try:
        extra_price = parse_import_decimal(row.get("price"), field_name="تغییرِ قیمت")
    except ValueError as exc:
        errors.append(str(exc))
    try:
        compare_at_price = parse_import_decimal(row.get("compare_at_price"), field_name="قیمتِ مقایسه‌ای")
    except ValueError as exc:
        errors.append(str(exc))
    try:
        cost = parse_import_decimal(row.get("cost"), field_name="بهایِ تمام‌شده")
    except ValueError as exc:
        errors.append(str(exc))
    try:
        stock = parse_import_int(row.get("stock"), field_name="موجودی")
        if stock is not None and stock < 0:
            errors.append("موجودی نمی‌تواند منفی باشد.")
    except ValueError as exc:
        errors.append(str(exc))
    try:
        weight_grams = parse_import_int(row.get("weight_grams"), field_name="وزن")
    except ValueError as exc:
        errors.append(str(exc))

    is_active = True
    try:
        is_active = parse_import_bool(row.get("is_active"), default=existing_variant.is_active if is_update else True)
    except ValueError as exc:
        errors.append(str(exc))
    is_default = False
    try:
        is_default = parse_import_bool(row.get("is_default"), default=False)
    except ValueError as exc:
        errors.append(str(exc))

    if errors:
        outcome = RowOutcome(
            row_number=row_number, source_identifier=source_identifier,
            status=ImportRowResult.RowStatus.INVALID, errors=errors, warnings=warnings,
        )
        return outcome, None, existing_variant, product

    normalized = {
        "product": product, "pairs": pairs, "combination_key": combination_key,
        "sku": variant_sku, "barcode": normalize_import_text(row.get("barcode")),
        "extra_price": extra_price, "compare_at_price": compare_at_price, "cost": cost,
        "stock": stock, "weight_grams": weight_grams, "is_active": is_active, "is_default": is_default,
        "generated_by_run": generated_by_run,
    }
    outcome = RowOutcome(
        row_number=row_number, source_identifier=source_identifier,
        status=ImportRowResult.RowStatus.VALID, warnings=warnings,
    )
    return outcome, normalized, existing_variant, product


def _apply_variant_row(*, store, normalized: dict, existing_variant, cache: dict, actor):
    product = normalized["product"]
    variant = existing_variant

    if variant is None:
        # ترکیب هنوز رویِ کالا وجود ندارد؛ محورها/مقادیر از پیش فعال‌اند
        # (اعتبارسنجی این را تضمین کرده) — فقط یک‌بار به‌ازایِ این کالا
        # ``generate_variants`` صدا زده می‌شود تا این ترکیب هم یک
        # ProductVariant واقعی داشته باشد (idempotent، هیچ ترکیبِ دیگری را
        # حذف/دوباره نمی‌سازد).
        if product.pk not in cache["regenerated_product_ids"]:
            generate_variants(product)
            cache["regenerated_product_ids"].add(product.pk)
            cache["existing_variants_by_combination"][product.pk] = {
                v.combination_key: v for v in product.variants.filter(combination_key__gt="")
            }
        variant = cache["existing_variants_by_combination"].get(product.pk, {}).get(normalized["combination_key"])
        if variant is None:
            raise VariantEngineError("این ترکیب پس از بازتولیدِ تنوع‌ها هم ساخته نشد.")
        is_create = True
    else:
        # ترکیبی که در اثرِ ردیفِ قبلیِ همین فایل ساخته شده، برایِ این ردیف «تازه» است.
        is_create = bool(normalized.get("generated_by_run"))

    if normalized["sku"]:
        variant.sku = normalized["sku"]
    if normalized["barcode"]:
        variant.barcode = normalized["barcode"]
    if normalized["extra_price"] is not None:
        variant.extra_price = normalized["extra_price"]
    if normalized["compare_at_price"] is not None:
        variant.compare_at_price = normalized["compare_at_price"]
    if normalized["cost"] is not None:
        variant.cost = normalized["cost"]
    variant.is_active = normalized["is_active"]
    variant.full_clean(exclude=["normalized_attribute", "normalized_value"])
    variant.save()

    if normalized["stock"] is not None:
        adjust_stock_manually(store=store, product=product, variant=variant, new_stock=normalized["stock"], actor=actor, note="Import")

    if normalized["is_default"] and variant.is_active:
        set_default_variant(product, variant)

    cache["variants_by_sku"][variant.sku] = variant
    cache["variants_by_id"][variant.pk] = variant
    cache["existing_variants_by_combination"].setdefault(product.pk, {})[variant.combination_key] = variant

    return variant, is_create


@transaction.atomic
def _execute_variant_batch(store, batch, *, mode, cache, actor, dry_run: bool) -> list[RowOutcome]:
    from django.core.exceptions import ValidationError

    outcomes = []
    for row_number, row in batch:
        outcome, normalized, existing_variant, _product = _validate_variant_row(
            row_number, row, store=store, mode=mode, cache=cache,
        )
        if normalized is None:
            outcomes.append(outcome)
            continue
        if dry_run:
            outcome.normalized_data_summary = {"action": "update" if existing_variant is not None else "create"}
            outcomes.append(outcome)
            continue
        try:
            with transaction.atomic():  # savepoint به‌ازایِ هر ردیف (ADR-56)
                variant, is_create = _apply_variant_row(
                    store=store, normalized=normalized, existing_variant=existing_variant, cache=cache, actor=actor,
                )
            outcome.status = ImportRowResult.RowStatus.CREATED if is_create else ImportRowResult.RowStatus.UPDATED
            outcome.target_object_type = "ProductVariant"
            outcome.target_object_id = variant.pk
        except (ValidationError, VariantEngineError) as exc:
            outcome.status = ImportRowResult.RowStatus.FAILED
            if isinstance(exc, ValidationError):
                outcome.errors.extend(sum(exc.message_dict.values(), []) if hasattr(exc, "message_dict") else exc.messages)
            else:
                outcome.errors.append(str(exc))
        except Exception as exc:  # noqa: BLE001
            outcome.status = ImportRowResult.RowStatus.FAILED
            outcome.errors.append(str(exc))
        outcomes.append(outcome)
    return outcomes


# ================================================================== موجودی (Inventory)
#
# نگاه کنید به ADR-60. هیچ ردیفی مستقیماً ``WarehouseInventory``/
# ``Product.stock``/``ProductVariant.stock`` را نمی‌نویسد — همه از
# ``inventory_service.adjust_warehouse_stock`` عبور می‌کنند که خودش
# ``StockMovement`` می‌سازد، تجمیعِ موجودی را هم‌راستا نگه می‌دارد، و
# تغییری که موجودیِ در دسترس را زیرِ رزروِ فعال ببرد رد می‌کند.

INVENTORY_ROW_MODES = {"adjustment", "set_on_hand"}


def _inventory_lookup_cache(store, rows: list[dict]) -> dict:
    warehouse_codes, product_ids, product_skus, variant_ids, variant_skus = set(), set(), set(), set(), set()
    for row in rows:
        code = normalize_import_text(row.get("warehouse_code"))
        if code:
            warehouse_codes.add(code)
        raw_pid = normalize_import_text(row.get("product_id"))
        if raw_pid.isdigit():
            product_ids.add(int(raw_pid))
        psku = normalize_import_text(row.get("product_sku"))
        if psku:
            product_skus.add(psku)
        raw_vid = normalize_import_text(row.get("variant_id"))
        if raw_vid.isdigit():
            variant_ids.add(int(raw_vid))
        vsku = normalize_import_text(row.get("variant_sku"))
        if vsku:
            variant_skus.add(vsku)

    return {
        "warehouses_by_code": {w.code: w for w in Warehouse.objects.filter(store=store, code__in=warehouse_codes)},
        "products_by_id": {p.pk: p for p in Product.objects.filter(store=store, pk__in=product_ids)},
        "products_by_sku": {p.sku: p for p in Product.objects.filter(store=store, sku__in=product_skus)},
        "foreign_product_ids": set(
            Product.objects.filter(pk__in=product_ids).exclude(store=store).values_list("pk", flat=True)
        ),
        "variants_by_id": {
            v.pk: v for v in ProductVariant.objects.filter(store=store, pk__in=variant_ids).select_related("product")
        },
        "variants_by_sku": {
            v.sku: v for v in ProductVariant.objects.filter(store=store, sku__in=variant_skus).select_related("product")
        },
        "foreign_variant_ids": set(
            ProductVariant.objects.filter(pk__in=variant_ids).exclude(store=store).values_list("pk", flat=True)
        ),
    }


def _validate_inventory_row(row_number: int, row: dict, *, store, mode: str, cache: dict):
    errors, warnings = [], []
    source_identifier = (
        normalize_import_text(row.get("variant_sku"))
        or normalize_import_text(row.get("product_sku"))
        or normalize_import_text(row.get("product_id"))
        or f"row-{row_number}"
    )

    warehouse = None
    warehouse_code = normalize_import_text(row.get("warehouse_code"))
    if not warehouse_code:
        errors.append("«warehouse_code» الزامی است.")
    else:
        warehouse = cache["warehouses_by_code"].get(warehouse_code)
        if warehouse is None:
            errors.append(f"انباری با کدِ «{warehouse_code}» در این فروشگاه یافت نشد.")

    # کالا (الزامی)
    product = None
    raw_pid = normalize_import_text(row.get("product_id"))
    psku = normalize_import_text(row.get("product_sku"))
    if raw_pid:
        if not raw_pid.isdigit():
            errors.append(f"«product_id» نامعتبر است: {raw_pid}")
        elif int(raw_pid) in cache["foreign_product_ids"]:
            errors.append("این شناسه‌ی کالا متعلق به فروشگاه دیگری است.")
        else:
            product = cache["products_by_id"].get(int(raw_pid))
            if product is None:
                errors.append(f"کالایی با شناسه‌ی «{raw_pid}» در این فروشگاه یافت نشد.")
    elif psku:
        product = cache["products_by_sku"].get(psku)
        if product is None:
            errors.append(f"کالایی با SKUِ «{psku}» در این فروشگاه یافت نشد.")
    else:
        errors.append("یکی از «product_id» یا «product_sku» الزامی است.")

    # تنوع (اختیاری) — اگر داده شود باید به همین کالا تعلق داشته باشد
    variant = None
    raw_vid = normalize_import_text(row.get("variant_id"))
    vsku = normalize_import_text(row.get("variant_sku"))
    if raw_vid:
        if not raw_vid.isdigit():
            errors.append(f"«variant_id» نامعتبر است: {raw_vid}")
        elif int(raw_vid) in cache["foreign_variant_ids"]:
            errors.append("این شناسه‌ی تنوع متعلق به فروشگاه دیگری است.")
        else:
            variant = cache["variants_by_id"].get(int(raw_vid))
            if variant is None:
                errors.append(f"تنوعی با شناسه‌ی «{raw_vid}» در این فروشگاه یافت نشد.")
    elif vsku:
        variant = cache["variants_by_sku"].get(vsku)
        if variant is None:
            errors.append(f"تنوعی با SKUِ «{vsku}» در این فروشگاه یافت نشد.")
    if variant is not None and product is not None and variant.product_id != product.pk:
        errors.append("این تنوع متعلق به کالایِ دیگری است.")

    row_mode = normalize_import_text(row.get("mode")).lower() or "adjustment"
    if row_mode not in INVENTORY_ROW_MODES:
        errors.append(f"حالتِ ردیفِ «{row_mode}» نامعتبر است (فقط adjustment/set_on_hand).")

    quantity = None
    try:
        quantity = parse_import_int(row.get("quantity"), field_name="تعداد")
    except ValueError as exc:
        errors.append(str(exc))
    if quantity is None:
        errors.append("«quantity» الزامی است.")
    elif row_mode == "set_on_hand" and quantity < 0:
        errors.append("در حالتِ set_on_hand، تعداد نمی‌تواند منفی باشد.")

    if errors:
        outcome = RowOutcome(
            row_number=row_number, source_identifier=source_identifier,
            status=ImportRowResult.RowStatus.INVALID, errors=errors, warnings=warnings,
        )
        return outcome, None
    normalized = {
        "warehouse": warehouse, "product": product, "variant": variant, "row_mode": row_mode,
        "quantity": quantity, "reason": normalize_import_text(row.get("reason")),
        "note": normalize_import_text(row.get("note")),
    }
    outcome = RowOutcome(
        row_number=row_number, source_identifier=source_identifier,
        status=ImportRowResult.RowStatus.VALID, warnings=warnings,
    )
    return outcome, normalized


def _apply_inventory_row(*, store, normalized: dict, actor):
    """موجودی را از مسیرِ ``adjust_warehouse_stock`` تغییر می‌دهد — reasonِ
    آزادِ CSV و noteِ CSV هر دو در ``StockMovement.note`` حفظ می‌شوند، اما
    ``StockMovement.reason`` همیشه ``IMPORT_ADJUSTMENT`` است تا تاکسونومیِ
    دلیلِ دفترِ موجودی دست‌نخورده بماند."""
    note_parts = [part for part in (normalized["reason"], normalized["note"]) if part]
    combined_note = " — ".join(note_parts)[:500] if note_parts else "Import"
    movement = adjust_warehouse_stock(
        store=store, warehouse=normalized["warehouse"], product=normalized["product"],
        variant=normalized["variant"], mode=normalized["row_mode"], quantity=normalized["quantity"],
        reason=StockMovement.Reason.IMPORT_ADJUSTMENT, actor=actor, note=combined_note,
    )
    return movement


@transaction.atomic
def _execute_inventory_batch(store, batch, *, mode, cache, actor, dry_run: bool) -> list[RowOutcome]:
    outcomes = []
    for row_number, row in batch:
        outcome, normalized = _validate_inventory_row(row_number, row, store=store, mode=mode, cache=cache)
        if normalized is None:
            outcomes.append(outcome)
            continue
        if dry_run:
            outcome.normalized_data_summary = {"action": "update"}
            outcomes.append(outcome)
            continue
        try:
            movement = _apply_inventory_row(store=store, normalized=normalized, actor=actor)
            target = normalized["variant"] or normalized["product"]
            outcome.status = ImportRowResult.RowStatus.UPDATED
            outcome.target_object_type = "ProductVariant" if normalized["variant"] else "Product"
            outcome.target_object_id = target.pk
            if movement is None:
                outcome.warnings.append("دلتا صفر بود؛ هیچ تغییری اعمال نشد.")
                outcome.status = ImportRowResult.RowStatus.SKIPPED
        except (InsufficientStockError, InvalidRestockWarehouseError, ValueError) as exc:
            outcome.status = ImportRowResult.RowStatus.FAILED
            outcome.errors.append(str(exc))
        except Exception as exc:  # noqa: BLE001
            outcome.status = ImportRowResult.RowStatus.FAILED
            outcome.errors.append(str(exc))
        outcomes.append(outcome)
    return outcomes


# ================================================================== موتورِ اجرایِ عمومی


def _row_identifier(row: dict, number: int) -> str:
    for key in ("variant_sku", "product_sku", "sku", "product_id", "variant_id"):
        value = normalize_import_text(row.get(key))
        if value:
            return value
    return f"row-{number}"

def _chunked(sequence: list, size: int):
    for start in range(0, len(sequence), size):
        yield sequence[start:start + size]


@transaction.atomic
def _execute_product_batch(store, batch, *, mode, cache, actor, dry_run: bool) -> list[RowOutcome]:
    from django.core.exceptions import ValidationError

    outcomes = []
    for row_number, row in batch:
        automatic_sku = _automatic_import_sku(row) if mode != ImportJob.Mode.UPDATE_ONLY else ""
        if automatic_sku:
            existing = cache["products_by_sku"].get(automatic_sku)
            if existing is not None or automatic_sku in cache["seen_automatic_skus"]:
                outcomes.append(RowOutcome(
                    row_number=row_number, source_identifier=automatic_sku, status=ImportRowResult.RowStatus.SKIPPED,
                    warnings=["این ردیفِ بدون کد قبلاً وارد شده یا در همین فایل تکرار شده است؛ هیچ تغییری اعمال نشد."],
                    target_object_type="Product" if existing else "",
                    target_object_id=existing.pk if existing else None,
                    normalized_data_summary={"product_name": normalize_import_text(row.get("name"))[:150]},
                ))
                continue
            if automatic_sku in cache["explicit_skus"]:
                outcomes.append(RowOutcome(
                    row_number=row_number, source_identifier=automatic_sku, status=ImportRowResult.RowStatus.INVALID,
                    errors=["کدِ خودکار با «sku» صریحِ ردیفِ دیگری تداخل دارد؛ برای این ردیف یک کد یکتا وارد کنید."],
                ))
                continue

        outcome, normalized, existing_product = _validate_product_row(row_number, row, store=store, mode=mode, cache=cache)
        if automatic_sku and normalized is not None:
            cache["seen_automatic_skus"].add(automatic_sku)
            normalized["sku"] = automatic_sku
            outcome.source_identifier = automatic_sku
        if normalized is None:
            outcomes.append(outcome)
            continue
        if dry_run:
            outcome.normalized_data_summary = {
                **outcome.normalized_data_summary, "action": "update" if existing_product is not None else "create",
            }
            outcomes.append(outcome)
            continue
        # بودجه‌ی ساختِ کالا (§16): اگر این ردیف یک کالایِ تازه می‌سازد و
        # بودجه پُر شده، همین ردیف ناموفق می‌شود (نه کلِ واردات) — ردیف‌هایِ
        # به‌روزرسانی مشمول نیستند. بودجه‌ی ``None`` یعنی نامحدود.
        budget = cache.get("_product_create_budget")
        if existing_product is None and budget is not None and budget <= 0:
            outcome.status = ImportRowResult.RowStatus.FAILED
            outcome.errors.append(
                "سقفِ پلنِ فعلیِ شما برایِ تعدادِ کالاها پُر شده است؛ این کالایِ تازه وارد نشد."
            )
            outcomes.append(outcome)
            continue
        try:
            # savepoint به‌ازایِ هر ردیف: یک خطایِ سطحِ دیتابیس در اعمالِ این
            # ردیف فقط تا همین savepoint برمی‌گردد و تراکنشِ batch را برایِ
            # ردیف‌هایِ بعدی سالم نگه می‌دارد (ADR-56).
            with transaction.atomic():
                product, is_create = _apply_product_row(
                    store=store, normalized=normalized, existing_product=existing_product,
                    vendor=cache["default_vendor"], actor=actor,
                )
            if is_create and budget is not None:
                cache["_product_create_budget"] = budget - 1
            outcome.status = ImportRowResult.RowStatus.CREATED if is_create else ImportRowResult.RowStatus.UPDATED
            outcome.target_object_type = "Product"
            outcome.target_object_id = product.pk
            # کش را برایِ ردیف‌هایِ بعدیِ همین اجرا هم‌راستا نگه می‌دارد (مثلاً
            # دو ردیف که یکی کالا می‌سازد و دیگری با SKUِ همان کالا آن را
            # به‌روزرسانی می‌کند).
            cache["products_by_sku"][product.sku] = product
            cache["products_by_id"][product.pk] = product
        except ValidationError as exc:
            outcome.status = ImportRowResult.RowStatus.FAILED
            if hasattr(exc, "message_dict"):
                column_keys = {"brand": "brand_code", "category": "category_code", "tax_class": "tax_class_code"}
                outcome.errors.extend(
                    f"«{column_keys.get(field, field)}»: {message}" if field != "__all__" else message
                    for field, messages in exc.message_dict.items() for message in messages
                )
            else:
                outcome.errors.extend(exc.messages)
        except Exception as exc:  # noqa: BLE001 — یک ردیفِ ناموفق نباید کل Job را متوقف کند
            outcome.status = ImportRowResult.RowStatus.FAILED
            outcome.errors.append(str(exc))
        outcomes.append(outcome)
    return outcomes


_BATCH_EXECUTORS = {
    ImportJob.ImportType.PRODUCTS: (_product_lookup_cache, _execute_product_batch),
    ImportJob.ImportType.VARIANTS: (_variant_lookup_cache, _execute_variant_batch),
    ImportJob.ImportType.INVENTORY: (_inventory_lookup_cache, _execute_inventory_batch),
}


def _plan_rows(rows: list[dict]):
    """ردیف‌ها را به ``(شماره‌ی ردیف, ردیف)`` تبدیل می‌کند. ردیف‌هایِ XLSX شماره‌ی
    واقعیِ ردیفِ اکسل را دارند (``__row_number__``)؛ ردیف‌هایِ CSV همان شماره‌ی
    ترتیبی. ردیفی که خواندنِ فایل از پیش ردش کرده (مثلاً سلولِ فرمولی) هرگز به
    اعتبارسنج نمی‌رسد و یک ردیفِ نامعتبر می‌شود."""
    numbered_rows, pre_rejected = [], []
    for index, row in enumerate(rows, start=1):
        number = row.get("__row_number__") or index
        if row.get("__errors__"):
            pre_rejected.append(RowOutcome(
                row_number=number, source_identifier=_row_identifier(row, number),
                status=ImportRowResult.RowStatus.INVALID, errors=list(row["__errors__"]),
                warnings=list(row.get("__warnings__", [])),
            ))
        else:
            numbered_rows.append((number, row))
    return numbered_rows, pre_rejected


_PROBLEM_STATUSES = (ImportRowResult.RowStatus.INVALID, ImportRowResult.RowStatus.FAILED)


def _run_batches(job, numbered_rows, cache, *, dry_run: bool, actor, batch_size: int, stop_on_problem: bool = False):
    """ردیف‌ها را دسته‌دسته اجرا می‌کند. با ``stop_on_problem`` پس از نخستین دسته‌ای که
    ردیفِ نامعتبر/ناموفق دارد متوقف می‌شود (در اجرایِ واقعی، کلِ تراکنش در هر
    صورت برگردانده می‌شود، پس ادامه دادن بی‌فایده است)."""
    _build_cache, execute_batch = _BATCH_EXECUTORS[job.import_type]
    outcomes: list[RowOutcome] = []
    for batch in _chunked(numbered_rows, batch_size):
        batch_outcomes = execute_batch(job.store, batch, mode=job.mode, cache=cache, actor=actor, dry_run=dry_run)
        warnings_by_number = {n: r["__warnings__"] for n, r in batch if r.get("__warnings__")}
        for outcome in batch_outcomes:
            if outcome.row_number in warnings_by_number:
                outcome.warnings = list(warnings_by_number[outcome.row_number]) + list(outcome.warnings)
        outcomes.extend(batch_outcomes)
        if stop_on_problem and any(o.status in _PROBLEM_STATUSES for o in batch_outcomes):
            break
    return outcomes


def _validate_all(job: ImportJob, rows: list[dict], *, actor, batch_size: int = DEFAULT_BATCH_SIZE):
    """اعتبارسنجیِ کاملِ همه‌ی ردیف‌ها در برابرِ وضعیتِ *فعلیِ* Store، بدونِ نوشتنِ
    هیچ داده‌ی کسب‌وکاری (dry-run). برایِ پیش‌نمایش و نیز بازبینیِ لحظه‌یِ اجرا از
    همین تابع استفاده می‌شود. ``(outcomes, پیامِ سقفِ پلن)`` برمی‌گرداند — پیامِ
    سقف وقتی پُر می‌شود که تعدادِ کالایِ تازه از بودجه‌ی پلن بیشتر باشد (کلِ فایل
    مسدود می‌شود، نه فقط ردیف‌هایِ آخر)."""
    if rows and rows[0].get("__v33__"):
        from apps.dashboard.services import import_v33

        return import_v33.validate(job.store, rows, job.mode)
    if job.import_type not in _BATCH_EXECUTORS:
        raise ImportServiceError(f"نوعِ اطلاعاتِ «{job.import_type}» پشتیبانی نمی‌شود.")
    build_cache, _execute = _BATCH_EXECUTORS[job.import_type]
    cache = build_cache(job.store, rows)
    if job.import_type == ImportJob.ImportType.PRODUCTS:
        cache["proposal_book"] = import_proposals.ProposalBook(job)
    numbered_rows, pre_rejected = _plan_rows(rows)
    outcomes = list(pre_rejected) + _run_batches(
        job, numbered_rows, cache, dry_run=True, actor=actor, batch_size=batch_size,
    )
    outcomes.sort(key=lambda o: o.row_number)

    limit_message = ""
    if job.import_type == ImportJob.ImportType.PRODUCTS:
        from apps.subscriptions.services.enforcement import product_creation_budget

        budget = product_creation_budget(job.store)
        creates = sum(1 for o in outcomes if o.normalized_data_summary.get("action") == "create")
        if budget is not None and creates > budget:
            limit_message = (
                f"این فایل {creates} کالایِ تازه می‌سازد، امّا پلنِ فعلیِ شما فقط جایِ {budget} کالایِ دیگر دارد. "
                "فایل را کوچک‌تر کنید یا پلن را ارتقا دهید."
            )
    return outcomes, limit_message


def _store_outcomes(job: ImportJob, outcomes: list[RowOutcome]) -> None:
    """نتیجه‌ی ردیف‌ها و شمارنده‌هایِ Job را ذخیره می‌کند (وضعیت و پیامِ Job را
    فراخوان تعیین می‌کند)."""
    outcomes = sorted(outcomes, key=lambda o: o.row_number)
    ImportRowResult.objects.filter(import_job=job).delete()
    ImportRowResult.objects.bulk_create([
        ImportRowResult(
            import_job=job, row_number=o.row_number, source_identifier=o.source_identifier[:120],
            status=o.status, errors=o.errors, warnings=o.warnings,
            target_object_type=o.target_object_type, target_object_id=o.target_object_id,
            normalized_data_summary=o.normalized_data_summary,
        )
        for o in outcomes
    ])
    counts: dict[str, int] = {}
    for o in outcomes:
        counts[o.status] = counts.get(o.status, 0) + 1
    RS = ImportRowResult.RowStatus
    job.total_rows = len(outcomes)
    job.valid_rows = counts.get(RS.VALID, 0)
    job.invalid_rows = counts.get(RS.INVALID, 0)
    job.created_rows = counts.get(RS.CREATED, 0)
    job.updated_rows = counts.get(RS.UPDATED, 0)
    job.skipped_rows = counts.get(RS.SKIPPED, 0)
    job.failed_rows = counts.get(RS.FAILED, 0)


_JOB_COUNTER_FIELDS = [
    "total_rows", "valid_rows", "invalid_rows", "created_rows", "updated_rows",
    "skipped_rows", "failed_rows", "completed_at", "status", "error_summary", "dry_run",
]


def _audit_counts(job: ImportJob) -> dict:
    return {
        "total_rows": job.total_rows, "valid_rows": job.valid_rows, "invalid_rows": job.invalid_rows,
        "created_rows": job.created_rows, "updated_rows": job.updated_rows,
        "skipped_rows": job.skipped_rows, "failed_rows": job.failed_rows, "status": job.status,
    }


def _save_preview(job: ImportJob, outcomes: list[RowOutcome], limit_message: str) -> None:
    """نتیجه‌ی یک اعتبارسنجیِ بدونِ تغییر را به‌عنوانِ «پیش‌نمایشِ آماده» ذخیره می‌کند."""
    _store_outcomes(job, outcomes)
    job.dry_run = True
    job.status = ImportJob.Status.PREVIEW_READY
    job.error_summary = limit_message
    job.completed_at = timezone.now()
    job.save(update_fields=_JOB_COUNTER_FIELDS)


def build_preview(job: ImportJob, rows: list[dict], *, actor, batch_size: int = DEFAULT_BATCH_SIZE) -> ImportJob:
    """پیش‌نمایش (dry-run): همه‌ی ردیف‌ها بررسی می‌شوند و هیچ داده‌ی کسب‌وکاری
    نوشته نمی‌شود. وجودِ ردیفِ نامعتبر مانعِ ساختِ پیش‌نمایش نیست — امّا
    ``job_execution_blockers`` جلویِ اجرا را می‌گیرد."""
    job.dry_run = True
    job.status = ImportJob.Status.VALIDATING
    job.started_at = timezone.now()
    job.save(update_fields=["status", "started_at", "dry_run"])
    outcomes, limit_message = _validate_all(job, rows, actor=actor, batch_size=batch_size)
    _save_preview(job, outcomes, limit_message)
    if job.import_type == ImportJob.ImportType.PRODUCTS and not (rows and rows[0].get("__v33__")):
        import_proposals.sync_from_outcomes(job, outcomes)   # فقط صفِ تأیید؛ هیچ برند/دسته‌ای ساخته نمی‌شود
    record_audit_event(
        store=job.store, actor=actor, action_code="import.preview_completed",
        object_type="ImportJob", object_id=str(job.pk),
        object_label=f"{job.get_import_type_display()} — {job.total_rows} ردیف",
        after=_audit_counts(job),
    )
    return job


# ================================================================== چرخه‌ی عمرِ Job (آپلود/پیش‌نمایش/اجرا)

def create_import_job(store, *, import_type: str, uploaded_file, mode: str, requested_by, idempotency_key: str = "") -> ImportJob:
    """یک ``ImportJob`` تازه می‌سازد و فایلِ آپلودی (xlsx یا csv) را در
    ذخیره‌سازیِ خصوصی و *در قالبِ اصلیِ خودش* می‌نویسد — نگاه کنید به ADR-62.
    هرگز چیزی از فایل نمی‌خواند/پردازش نمی‌کند (آن کارِ ``run_preview``ست)؛ فقط
    ساختارِ امنِ فایل را بررسی می‌کند (پسوند/حجم/ZIP/ماکرو)."""
    if import_type not in ImportJob.ImportType.values:
        raise ImportServiceError(f"نوعِ اطلاعاتِ «{import_type}» نامعتبر است.")
    if mode not in ImportJob.Mode.values:
        raise ImportServiceError(f"حالتِ «{mode}» نامعتبر است.")
    # گیتِ قابلیتِ واردات (checkpoint 5A، §16) — اگر پلن واردات ندارد، حتی
    # آپلود هم مجاز نیست. سقفِ ردیف/بودجه‌ی ساختِ کالا هنگامِ اجرا بررسی می‌شوند.
    from apps.subscriptions.services.enforcement import enforce_import_allowed

    enforce_import_allowed(store)
    try:
        extension = xlsx_utils.validate_import_upload(uploaded_file)
    except (xlsx_utils.XlsxUploadError, CsvUploadError) as exc:
        # به یک خطایِ سطحِ Job تبدیل می‌شود تا فراخوان فقط یک نوع استثنا را
        # مدیریت کند (پیام همان است، برایِ نمایشِ مستقیم به کاربر امن).
        raise ImportServiceError(str(exc)) from exc
    if idempotency_key and ImportJob.objects.filter(store=store, idempotency_key=idempotency_key).exists():
        raise ImportServiceError("این کلیدِ یکتا قبلاً برایِ یک ورودِ اطلاعاتِ دیگر استفاده شده است.")

    job = ImportJob.objects.create(
        store=store, import_type=import_type, original_filename=(uploaded_file.name or "")[:255],
        status=ImportJob.Status.UPLOADED, requested_by=requested_by, mode=mode,
        dry_run=True, idempotency_key=idempotency_key,
    )
    job.source_file.save(f"{import_type}-{job.pk}{extension}", uploaded_file, save=True)
    record_audit_event(
        store=store, actor=requested_by, action_code="import.uploaded",
        object_type="ImportJob", object_id=str(job.pk), object_label=job.original_filename,
        metadata={"import_type": import_type, "mode": mode, "format": extension.lstrip(".")},
    )
    return job


def job_source_format(job: ImportJob) -> str:
    """قالبِ واقعیِ فایلِ منبع (``xlsx`` یا ``csv``) از روی پسوندِ ذخیره‌شده."""
    return "xlsx" if (job.source_file.name or "").lower().endswith(".xlsx") else "csv"


def read_job_rows(job: ImportJob) -> list[dict]:
    """محتوایِ فایلِ منبعِ Job را به فهرستی از دیکشنری‌هایِ نرمال‌شده (با کلیدهایِ
    داخلی) تبدیل می‌کند — آپلود/پیش‌نمایش/اجرا هر سه از همین تابع می‌خوانند
    (بدونِ منطقِ موازیِ دوم). XLSX از لایه‌ی نگاشتِ ``import_xlsx`` می‌گذرد؛ CSV
    مثلِ قبل مستقیم خوانده می‌شود."""
    job.source_file.open("rb")
    try:
        if job_source_format(job) == "xlsx":
            from apps.dashboard.services import import_xlsx

            try:
                return import_xlsx.parse_xlsx_import(job.source_file, job.import_type, job.store).rows
            except (xlsx_utils.XlsxReadError, xlsx_utils.XlsxRowLimitExceededError) as exc:
                raise ImportServiceError(str(exc)) from exc
        try:
            return list(read_csv_rows_bounded(job.source_file))
        except (CsvUploadError, CsvRowLimitExceededError) as exc:
            raise ImportServiceError(str(exc)) from exc
    finally:
        job.source_file.close()


def run_preview(job: ImportJob, *, actor) -> ImportJob:
    """پیش‌نمایشِ (dry-run) یک Job — هرگز چیزی در دیتابیسِ کاتالوگ/موجودی
    نمی‌نویسد؛ فقط ``ImportRowResult``هایِ پیش‌نمایش را می‌سازد."""
    if job.status not in (ImportJob.Status.UPLOADED, ImportJob.Status.PREVIEW_READY):
        raise ImportServiceError("این ورودِ اطلاعات دیگر قابلِ پیش‌نمایش نیست.")
    rows = read_job_rows(job)
    job = build_preview(job, rows, actor=actor)
    _generate_error_report(job)  # پیش از اجرا هم می‌شود ردیف‌هایِ مشکل‌دار را اصلاح کرد
    return job


class ImportExecutionBlocked(ImportServiceError):
    """اجرایِ واقعی پیش از هر تغییر متوقف شد (خطایِ اعتبارسنجی/سقفِ پلن). هیچ
    داده‌ی کسب‌وکاری تغییر نکرده و Job با یک پیش‌نمایشِ تازه به حالتِ
    ``preview_ready`` برگشته است."""


class _RollbackImport(Exception):
    """درونی: بدنه‌ی تراکنشِ اجرا را برایِ برگرداندنِ کامل متوقف می‌کند."""

    def __init__(self, outcomes):
        super().__init__("import rolled back")
        self.outcomes = outcomes


def job_execution_blockers(job: ImportJob) -> list[str]:
    """دلیل‌هایی (متنِ فارسی) که اجرایِ واقعیِ این Job را مسدود می‌کنند؛ فهرستِ
    خالی یعنی فایل قابلِ اجراست. هشدارها (``warnings``) هرگز مانع نیستند."""
    if job.status != ImportJob.Status.PREVIEW_READY:
        return ["این ورودِ اطلاعات در وضعیتِ قابلِ اجرا نیست."]
    reasons = []
    if job.total_rows == 0:
        reasons.append("فایل هیچ ردیفی نداشت.")
    awaiting_rows = _awaiting_row_count(job)
    problem_rows = job.invalid_rows + job.failed_rows - awaiting_rows
    if problem_rows > 0:
        reasons.append(f"{problem_rows} ردیف خطا دارد.")
    if awaiting_rows:
        reasons.append(f"{awaiting_rows} ردیف منتظرِ تأییدِ موردِ جدید (برند/دسته/ویژگی) است.")
    if job.error_summary:
        reasons.append(job.error_summary)
    return reasons


def _awaiting_row_count(job: ImportJob) -> int:
    return job.row_results.filter(status=ImportRowResult.RowStatus.INVALID, normalized_data_summary__has_key="awaiting").count()


def _reject_execution(job, outcomes, limit_message, *, previous, actor, reason: str):
    """پیش‌نمایشِ تازه را ذخیره می‌کند، Job را به ``preview_ready`` برمی‌گرداند و
    ``ImportExecutionBlocked`` می‌اندازد. هیچ داده‌ی کسب‌وکاری تغییر نکرده است."""
    _save_preview(job, outcomes, limit_message)
    _generate_error_report(job)
    problem_rows = job.invalid_rows + job.failed_rows
    previous_was_clean = previous["total"] > 0 and previous["invalid"] == 0 and not previous.get("limit")
    if limit_message:
        message = f"{limit_message} هیچ تغییری روی فروشگاه اعمال نشد."
    elif job.total_rows == 0:
        message = "فایل هیچ ردیفی نداشت. هیچ تغییری اعمال نشد."
    elif reason == "concurrent":
        message = "هم‌زمان با اجرا، اطلاعاتِ فروشگاه تغییر کرد. هیچ تغییری اعمال نشد؛ پیش‌نمایشِ تازه را بررسی و دوباره تأیید کنید."
    elif previous_was_clean:
        message = (
            f"اطلاعاتِ فروشگاه از زمانِ پیش‌نمایش تغییر کرده و اکنون {problem_rows} ردیف خطا دارد. "
            "هیچ تغییری اعمال نشد؛ پیش‌نمایشِ تازه را بررسی کنید."
        )
    else:
        message = f"این فایل قابلِ اجرا نیست؛ {problem_rows or 'برخی'} ردیف خطا دارد. هیچ تغییری اعمال نشد."
    record_audit_event(
        store=job.store, actor=actor, action_code="import.execution_rejected",
        object_type="ImportJob", object_id=str(job.pk),
        object_label=f"{job.get_import_type_display()} — اجرا رد شد",
        before={"preview": previous}, after=_audit_counts(job),
        metadata={"reason": reason, "problem_rows": problem_rows, "limit": bool(limit_message)},
        result=AuditLogEntry.ResultStatus.FAILURE,
    )
    raise ImportExecutionBlocked(message)


def _apply_all(job, rows, *, actor, batch_size):
    """بدنه‌ی تراکنشِ اجرا: همه‌ی ردیف‌ها را اعمال می‌کند؛ اگر حتی یک ردیف
    نامعتبر/ناموفق باشد ``_RollbackImport`` می‌اندازد تا تراکنشِ بیرونی کلِ
    تغییراتِ این واردات را برگرداند."""
    if rows and rows[0].get("__v33__"):
        from apps.dashboard.services import import_v33

        outcomes = import_v33.execute(job.store, rows, job.mode, actor)
        if any(o.status in _PROBLEM_STATUSES for o in outcomes):
            raise _RollbackImport(outcomes)
        return outcomes
    build_cache, _execute = _BATCH_EXECUTORS[job.import_type]
    cache = build_cache(job.store, rows)
    if job.import_type == ImportJob.ImportType.PRODUCTS:
        from apps.subscriptions.services.enforcement import product_creation_budget

        cache["proposal_book"] = import_proposals.ProposalBook(job)
        cache["_product_create_budget"] = product_creation_budget(job.store)
    numbered_rows, pre_rejected = _plan_rows(rows)
    if pre_rejected:
        raise _RollbackImport(pre_rejected)
    outcomes = _run_batches(
        job, numbered_rows, cache, dry_run=False, actor=actor, batch_size=batch_size, stop_on_problem=True,
    )
    if any(o.status in _PROBLEM_STATUSES for o in outcomes):
        raise _RollbackImport(outcomes)
    return outcomes


def _finalize_rollback(job, rows, executed, *, actor, detail: str):
    """پس از بازگردانیِ کامل: وضعیتِ ناموفقِ Job و علتِ دقیق را (بیرون از تراکنشِ
    برگشت‌خورده) ذخیره می‌کند تا کاربر دلیل را ببیند. هیچ ردیفی «ساخته/به‌روزشده»
    نشان داده نمی‌شود چون هیچ تغییری باقی نمانده است."""
    RS = ImportRowResult.RowStatus
    executed_by_number = {o.row_number: o for o in executed if o.status in _PROBLEM_STATUSES}
    numbered_rows, pre_rejected = _plan_rows(rows)
    final = []
    for outcome in pre_rejected:
        final.append(outcome)
    for number, row in numbered_rows:
        if number in executed_by_number:
            final.append(executed_by_number[number])
            continue
        summary = {}
        if row.get("__v33_list__"):
            from apps.dashboard.services import import_v33

            summary = {"sheet_row": number - import_v33.LIST_ROW_OFFSET, "product_name": import_v33.LIST_SHEET}
        final.append(RowOutcome(
            row_number=number, source_identifier=_row_identifier(row, number), status=RS.VALID,
            normalized_data_summary=summary,
            warnings=list(row.get("__warnings__", [])) + ["این ردیف اعمال نشد؛ چون کلِ ورودِ اطلاعات بازگردانده شد."],
        ))
    _store_outcomes(job, final)
    first = next((o for o in sorted(final, key=lambda o: o.row_number) if o.status in _PROBLEM_STATUSES), None)
    if first is not None and first.errors:
        sheet_row = first.normalized_data_summary.get("sheet_row")
        location = f"فهرست‌ها، ردیف {sheet_row}" if sheet_row else f"ردیف {first.row_number}"
        detail = f"{location}: {first.errors[0]}"
    job.dry_run = False
    job.status = ImportJob.Status.FAILED
    job.error_summary = f"اجرا متوقف شد و هیچ تغییری روی فروشگاه اعمال نشد. {detail}"
    job.completed_at = timezone.now()
    job.save(update_fields=_JOB_COUNTER_FIELDS)
    _generate_error_report(job)
    from apps.notifications.services import admin_events

    admin_events.import_failed(job)
    record_audit_event(
        store=job.store, actor=actor, action_code="import.execution_rolled_back",
        object_type="ImportJob", object_id=str(job.pk),
        object_label=f"{job.get_import_type_display()} — بازگردانیِ کامل",
        after=_audit_counts(job),
        metadata={"first_failed_row": first.row_number if first else None, "reason": detail[:300]},
        result=AuditLogEntry.ResultStatus.FAILURE,
    )
    return job


def run_execution(job: ImportJob, *, actor, batch_size: int = DEFAULT_BATCH_SIZE) -> ImportJob:
    """اجرایِ واقعیِ یک Job — همه یا هیچ (ADR-56 بازنگری‌شده):

    1. فقط Jobِ ``preview_ready`` (پیش‌نمایشِ واقعاً انجام‌شده) اجرا می‌شود؛ Jobِ
       ``uploaded`` هرگز مستقیم اجرا نمی‌شود و Jobِ پایان‌یافته
       هرگز دوباره اجرا نمی‌شود (ADR-61) و دو اجرایِ هم‌زمان با یک
       compare-and-set رویِ ``status`` ناممکن است.
    2. قابلیتِ واردات و سقفِ ردیفِ ماهانه دوباره بررسی می‌شود.
    3. فایلِ منبع دوباره خوانده و *همه‌ی* ردیف‌ها در برابرِ وضعیتِ فعلیِ Store
       دوباره اعتبارسنجی می‌شوند (پیش‌نمایشِ قدیمی مجوزِ تغییر نیست). اگر
       حتی یک خطا یا سقفِ پلن وجود داشته باشد، هیچ تغییری اعمال نمی‌شود،
       پیش‌نمایشِ تازه ذخیره می‌شود و ``ImportExecutionBlocked`` می‌افتد.
    4. تنها آن‌گاه، کلِ تغییراتِ کسب‌وکاری درونِ *یک* تراکنشِ بیرونی اعمال
       می‌شود؛ هر خطایِ ردیف یا استثنایِ پیش‌بینی‌نشده کلِ تغییراتِ این واردات
       (کالا، تنوع، StockMovement، موجودیِ تجمیعی، مصرفِ سهمیه) را برمی‌گرداند و
       نتیجه‌ی ناموفق + علت *بیرون* از آن تراکنش ذخیره می‌شود."""
    if job.status == ImportJob.Status.UPLOADED:
        raise ImportServiceError("این فایل هنوز بررسی نشده است. ابتدا باید پیش‌نمایشِ آن آماده شود؛ سپس می‌توانید آن را تأیید کنید.")
    if job.status != ImportJob.Status.PREVIEW_READY:
        raise ImportServiceError("این ورودِ اطلاعات قبلاً به پایان رسیده یا در حالِ اجراست — دوباره اجرا نمی‌شود.")
    from apps.subscriptions.services.enforcement import (
        check_import_row_budget,
        consume_import_rows,
        enforce_import_allowed,
    )

    enforce_import_allowed(job.store)
    rows = read_job_rows(job)
    check_import_row_budget(job.store, len(rows))

    previous_status = job.status
    previous = {**job_preview_summary(job), "limit": bool(job.error_summary)}
    claimed = ImportJob.objects.filter(
        pk=job.pk, status=ImportJob.Status.PREVIEW_READY,
    ).update(status=ImportJob.Status.PROCESSING, started_at=timezone.now(), dry_run=False)
    if not claimed:
        raise ImportServiceError("این ورودِ اطلاعات قبلاً به پایان رسیده یا در حالِ اجراست — دوباره اجرا نمی‌شود.")
    job.status = ImportJob.Status.PROCESSING
    job.dry_run = False

    record_audit_event(
        store=job.store, actor=actor, action_code="import.execution_started",
        object_type="ImportJob", object_id=str(job.pk),
        object_label=f"{job.get_import_type_display()} — حالتِ {job.get_mode_display()}",
    )
    try:
        # (۳) بازبینیِ کاملِ لحظه‌یِ اجرا — بدونِ هیچ نوشتنی.
        outcomes, limit_message = _validate_all(job, rows, actor=actor, batch_size=batch_size)
        if limit_message or not outcomes or any(o.status in _PROBLEM_STATUSES for o in outcomes):
            _reject_execution(job, outcomes, limit_message, previous=previous, actor=actor, reason="revalidation")

        # (۴) اعمالِ همه‌یا‌هیچ.
        try:
            with transaction.atomic():
                applied = _apply_all(job, rows, actor=actor, batch_size=batch_size)
                consume_import_rows(job.store, len(applied))
        except _RollbackImport as exc:
            if any(o.status == ImportRowResult.RowStatus.FAILED for o in exc.outcomes):
                return _finalize_rollback(job, rows, exc.outcomes, actor=actor, detail="یک ردیف اعمال نشد.")
            # فقط ردیفِ «نامعتبر»: وضعیتِ Store هم‌زمان با اجرا عوض شده.
            outcomes, limit_message = _validate_all(job, rows, actor=actor, batch_size=batch_size)
            _reject_execution(job, outcomes, limit_message, previous=previous, actor=actor, reason="concurrent")
        except Exception:  # noqa: BLE001 — هر خطایِ پیش‌بینی‌نشده: کلِ تراکنش برگشته است
            logger.exception("import job %s rolled back after unexpected failure", job.pk)
            return _finalize_rollback(
                job, rows, [], actor=actor,
                detail="خطایِ غیرمنتظره‌ای رخ داد؛ اگر تکرار شد با پشتیبانی تماس بگیرید.",
            )
    except BaseException:
        # هر مسیرِ خروجِ دیگر (خطایِ دیتابیس هنگامِ اعتبارسنجی، رد شدنِ اجرا و ...):
        # Job نباید در «در حالِ پردازش» گیر کند.
        if ImportJob.objects.filter(pk=job.pk, status=ImportJob.Status.PROCESSING).update(
            status=previous_status,
        ):
            job.status = previous_status
        raise

    # (۵) موفقیت: فقط حالا نتیجه‌ی نهایی ثبت می‌شود.
    _store_outcomes(job, applied)
    job.status = ImportJob.Status.COMPLETED
    job.error_summary = ""
    job.completed_at = timezone.now()
    job.save(update_fields=_JOB_COUNTER_FIELDS)
    if job.error_report_file:
        job.error_report_file.delete(save=False)
        job.save(update_fields=["error_report_file"])
    record_audit_event(
        store=job.store, actor=actor, action_code="import.execution_completed",
        object_type="ImportJob", object_id=str(job.pk),
        object_label=f"{job.get_import_type_display()} — {job.total_rows} ردیف",
        after=_audit_counts(job),
    )
    return job


# ================================================================== گزارشِ خطا و قالب‌ها

def build_template_csv(import_type: str) -> str:
    """قالبِ CSVِ قدیمی (فقط هدرِ ستون‌هایِ داخلی) — فقط برایِ سازگاریِ عقب‌رو
    نگه داشته شده؛ قالبِ اصلی ``build_template_xlsx`` است."""
    import io

    from apps.core.services.csv_utils import write_csv_rows

    columns = IMPORT_COLUMNS.get(import_type)
    if columns is None:
        raise ImportServiceError(f"نوعِ اطلاعاتِ «{import_type}» نامعتبر است.")
    buffer = io.StringIO()
    write_csv_rows(buffer, header=columns, rows=[])
    return buffer.getvalue()


def build_template_xlsx(store, import_type: str) -> bytes:
    """قالبِ راهنمادارِ XLSX در بافتِ همین Store (فهرست‌هایِ برند/دسته‌بندی/انبار/...)."""
    from apps.dashboard.services import import_xlsx

    if import_type not in IMPORT_COLUMNS:
        raise ImportServiceError(f"نوعِ اطلاعاتِ «{import_type}» نامعتبر است.")
    return import_xlsx.build_template_xlsx(import_type, store)


def _generate_error_report(job: ImportJob) -> None:
    """گزارشِ خطایِ XLSXِ خصوصی (فقط ردیف‌هایِ نامعتبر/ناموفق) با مقدارهایِ
    اصلیِ همان ردیف‌ها. همه‌ی مقدارها از ``xlsx_utils.set_text`` می‌گذرند (بدونِ
    فرمول، ADR-51). اگر هیچ ردیفِ مشکل‌داری نباشد، فایلی ساخته نمی‌شود و
    گزارشِ قدیمی پاک می‌شود."""
    from django.core.files.base import ContentFile

    from apps.dashboard.services import import_xlsx

    error_rows = list(job.row_results.filter(
        status__in=[ImportRowResult.RowStatus.INVALID, ImportRowResult.RowStatus.FAILED]
    ).order_by("row_number"))
    if not error_rows:
        return

    try:
        source = read_job_rows(job)
    except ImportServiceError:
        source = []
    source_rows = {}
    for index, row in enumerate(source, start=1):
        number = row.get("__row_number__") or index
        if "__raw__" not in row:  # CSV: سرستون‌ها همان کلیدهایِ فایل‌اند
            row = {**row, "__raw__": [(k, v or "") for k, v in row.items() if not str(k).startswith("__")]}
        source_rows[number] = row

    content = import_xlsx.build_error_report_xlsx(job, error_rows, source_rows, job.import_type)
    if job.error_report_file:
        job.error_report_file.delete(save=False)
    job.error_report_file.save(f"errors-{job.pk}.xlsx", ContentFile(content), save=True)


def row_display_names(job: ImportJob, results) -> dict:
    """نامِ قابلِ‌نمایشِ هر ردیفِ نتیجه: ``{row_number: {"name", "ident", "fallback"}}``.

    اولویت: نامِ کالا در همان ردیفِ فایل (``product_name`` در خلاصه) ← نامِ کالایِ موجودِ همین فروشگاه (از شیءِ هدف یا SKU/شناسه؛
    همیشه با ``store=job.store`` یعنی Store-scoped) ← برچسبِ صادقانه‌ی «شناسه: …». شناسه/SKU همیشه جدا و ثانویه برمی‌گردد."""
    from apps.catalog.models import Product, ProductVariant

    results = list(results)
    store = job.store
    product_ids = {r.target_object_id for r in results if r.target_object_type == "Product" and r.target_object_id}
    variant_ids = {r.target_object_id for r in results if r.target_object_type == "ProductVariant" and r.target_object_id}
    idents = {r.source_identifier for r in results if r.source_identifier and not r.source_identifier.startswith("row-")}
    id_like = {int(i) for i in idents if i.isdigit()}
    products = {p.pk: p.name for p in Product.objects.filter(store=store, pk__in=product_ids | id_like)}
    variants = {v.pk: v for v in ProductVariant.objects.filter(store=store, pk__in=variant_ids).select_related("product")}
    products_by_sku = dict(Product.objects.filter(store=store, sku__in=idents).values_list("sku", "name"))
    variants_by_sku = {
        v.sku: v for v in ProductVariant.objects.filter(store=store, sku__in=idents).exclude(sku="").select_related("product")
    }
    out = {}
    for r in results:
        ident = r.source_identifier if r.source_identifier and not r.source_identifier.startswith("row-") else ""
        name = ((r.normalized_data_summary or {}).get("product_name") or "").strip()
        extra = ""
        if not name and r.target_object_type == "Product":
            name = products.get(r.target_object_id, "")
        if not name and r.target_object_type == "ProductVariant":
            variant = variants.get(r.target_object_id)
            if variant is not None:
                name, extra = variant.product.name, variant.sku
        if not name and ident:
            variant = variants_by_sku.get(ident)
            if variant is not None:
                name, extra = variant.product.name, variant.sku
            else:
                name = products_by_sku.get(ident) or (products.get(int(ident)) if ident.isdigit() else "") or ""
        out[r.row_number] = {"name": name, "ident": ident, "extra": extra, "fallback": "" if name else (f"شناسه: {ident}" if ident else "بدون نام")}
    return out


def job_preview_summary(job: ImportJob) -> dict:
    """شمارنده‌هایِ پیش‌نمایش برایِ UI: کل، ساخته‌می‌شوند، بروزرسانی‌می‌شوند، نامعتبر، هشدار."""
    rows = job.row_results.all()
    will_create = rows.filter(normalized_data_summary__action="create").count()
    will_update = rows.filter(normalized_data_summary__action="update").count()
    with_warnings = sum(1 for warnings in rows.values_list("warnings", flat=True) if warnings)
    awaiting = _awaiting_row_count(job)
    proposals_summary = import_proposals.proposal_summary(job) if job.import_type == ImportJob.ImportType.PRODUCTS else {
        "pending": 0, "approved": 0, "rejected": 0, "total": 0,
    }
    return {
        "total": job.total_rows, "will_create": will_create, "will_update": will_update,
        "invalid": job.invalid_rows + job.failed_rows - awaiting, "awaiting": awaiting, "warnings": with_warnings,
        "proposals": proposals_summary,
        "blockers": job_execution_blockers(job) if job.status == ImportJob.Status.PREVIEW_READY else [],
    }


IMPORT_FILE_RETENTION_DAYS = 30


def cleanup_import_files(store=None, *, now=None, retention_days: int = IMPORT_FILE_RETENTION_DAYS) -> int:
    """فایلِ منبع و گزارشِ خطایِ ``ImportJob``هایِ قدیمی‌تر از
    ``retention_days`` را از دیسک حذف می‌کند — امّا رکوردِ Job و شمارنده‌ها/
    نتیجه‌ی ردیف‌ها دست‌نخورده می‌مانند (تاریخچه حفظ می‌شود). Store-safe،
    batch-safe (``iterator``)، و idempotent (حذفِ فایلِ از قبل حذف‌شده
    بی‌اثر است). تعدادِ Jobهایی که حداقل یک فایلِ آن‌ها حذف شد را برمی‌گرداند
    — نگاه کنید به ADR-62."""
    now = now or timezone.now()
    cutoff = now - timezone.timedelta(days=retention_days)
    qs = ImportJob.objects.filter(created_at__lt=cutoff)
    if store is not None:
        qs = qs.filter(store=store)

    count = 0
    for job in qs.iterator(chunk_size=200):
        touched = False
        if job.source_file:
            job.source_file.delete(save=False)
            touched = True
        if job.error_report_file:
            job.error_report_file.delete(save=False)
            touched = True
        if touched:
            job.save(update_fields=["source_file", "error_report_file"])
            count += 1
    return count


def cancel_import_job(job: ImportJob, *, actor) -> ImportJob:
    """یک Jobِ هنوز اجرانشده را لغو می‌کند (فقط از حالت‌هایِ پیش از اجرا)."""
    if job.status in ImportJob.FINAL_STATUSES:
        raise ImportServiceError("این ورودِ اطلاعات قبلاً به پایان رسیده و قابلِ لغو نیست.")
    job.status = ImportJob.Status.CANCELLED
    job.completed_at = timezone.now()
    job.save(update_fields=["status", "completed_at"])
    record_audit_event(
        store=job.store, actor=actor, action_code="import.cancelled",
        object_type="ImportJob", object_id=str(job.pk), object_label=job.original_filename,
    )
    return job
