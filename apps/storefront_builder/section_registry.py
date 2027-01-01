"""Section Registry — allowlist سرور-محورِ انواع بخش قابل استفاده در سازنده بصری.

طبق بخش ۱۲ گزارش ممیزی (``docs/reports/STOREFRONT_VISUAL_BUILDER_AUDIT.md``):
این یک دیکشنری **ثابت پایتونی** است، نه دیتابیس — بارگذاری template همیشه از
همین نگاشت ثابت انجام می‌شود، هرگز از رشته‌ای که کاربر کنترل می‌کند. این
دقیقاً همان چیزی است که از موارد زیر جلوگیری می‌کند:

- بارگذاری template دلخواه (``template_name`` همیشه هارد‌کد همین‌جاست)
- import پویا/``eval`` بر اساس داده کاربر (هیچ‌کدام استفاده نمی‌شود)
- ثبت نوع section نامعتبر (``StorefrontSection.section_key`` همیشه در
  سرویس در برابر ``SECTION_REGISTRY`` چک می‌شود، نه صرفاً در دیتابیس)

هر ``SectionDefinition`` یک نوع settings schema (تابع اعتبارسنجی) دارد که
شکل JSON را چک می‌کند؛ اعتبارسنجی مالکیت Store برای ارجاعات (محصول/دسته/
برند/بنر) در ``services/section_data_service.py`` انجام می‌شود، نه اینجا.
"""

from __future__ import annotations

import dataclasses
import re
from typing import Callable

from . import design_block, hero_stage, icon_registry, pdp_settings
from .services.category_selection import CATEGORY_SOURCE_MODES
from . import resource_source as resource_source_module
from .settings_schema import (
    CARD_STYLE_EXPLICIT_OVERRIDE_KEY,
    VARIANT_EXPLICIT_OVERRIDE_KEY,
    SettingsField,
    SettingsSchema,
    validate_appearance_overrides,
)
from .variant_contract import VariantDefinition, validate_variant_selection, validate_variants

#: Task 6 (final-review fix, C1/I1) — every internal, server-owned
#: explicit-local-override marker ``_with_appearance_overrides`` must carry
#: through an UNRELATED settings save, never just the first one it happens
#: to be paired with. A tuple, not a single hardcoded key, so a future
#: marker (mirroring this same "presence is not intent" pattern) only needs
#: to be added here, not to a second bespoke carry-forward implementation.
_TRUSTED_APPEARANCE_OVERRIDE_MARKER_KEYS = (
    VARIANT_EXPLICIT_OVERRIDE_KEY,
    CARD_STYLE_EXPLICIT_OVERRIDE_KEY,
)

#: شش نوعِ صفحه — دقیقاً همان رشته‌های ``StorefrontPage.PageType.values``
#: (``apps/storefront_builder/models.py``)، اینجا به‌شکلِ ثابتِ رشته‌ای
#: تکرار شده‌اند تا این ماژول (طبقِ فلسفه‌یِ صریحِ خودش در docstring بالا:
#: «دیکشنری ثابت پایتونی»، بدونِ وابستگی به مدل/دیتابیس) به ``models.py``
#: وابسته نشود — هماهنگی با enum واقعی توسطِ
#: ``test_section_registry.py::PageTypeConstantsMatchModelTests`` تضمین
#: می‌شود، نه import مستقیم.
PAGE_TYPE_HOME = "home"
PAGE_TYPE_PRODUCT_DETAIL = "product_detail"
PAGE_TYPE_LISTING = "listing"
PAGE_TYPE_COLLECTION = "collection"
PAGE_TYPE_SEARCH = "search"
PAGE_TYPE_CART = "cart"
ALL_PAGE_TYPES: frozenset[str] = frozenset({
    PAGE_TYPE_HOME, PAGE_TYPE_PRODUCT_DETAIL, PAGE_TYPE_LISTING,
    PAGE_TYPE_COLLECTION, PAGE_TYPE_SEARCH, PAGE_TYPE_CART,
})


@dataclasses.dataclass(frozen=True)
class SectionDefinition:
    key: str
    label_fa: str
    icon: str
    template_name: str
    validate_settings: Callable[[dict], dict]
    default_settings: Callable[[], dict]
    min_instances: int = 0
    max_instances: int | None = None
    duplicable: bool = True
    removable: bool = True
    #: Phase 5: این نوع section روی کدام نوع(های) صفحه قابلِ افزودن است.
    #: پیش‌فرض یعنی «همه‌جا» — ۱۷ نوعِ محتواییِ عمومیِ موجود از پیش
    #: (hero/banner/rich_text/faq/...) بدونِ تغییرِ رفتار همین پیش‌فرض
    #: را نگه می‌دارند (طبقِ الزامِ صریحِ کار: «Home-only sections may be
    #: reusable where appropriate»). فقط انواعِ جدیدِ context-aware
    #: (``product_main``، ``cart_items``، ...) این را صریحاً به یک/دو
    #: نوعِ صفحه محدود می‌کنند.
    page_types: frozenset[str] = ALL_PAGE_TYPES
    #: آیا این نوع بخش تنظیمات قابل‌ویرایش (فرم) دارد؟ تا فازِ C فقط
    #: انواعی که واقعاً محتوای قابل‌تنظیم داشتند (rich_text، image_text،
    #: product_section) این پرچم را True داشتند. از فازِ D به بعد **همه‌ی**
    #: انواع True هستند — چون همه اکنون حداقل بلوکِ «تنظیماتِ نمایش در
    #: دستگاه‌ها» (``responsive``) را دارند؛ این پرچم دیگر توسطِ کدِ
    #: دستی در registry تنظیم نمی‌شود، بلکه توسطِ ``_finalize_registry``
    #: پایینِ همین فایل، یکنواخت روی True قرار می‌گیرد.
    has_settings_form: bool = False
    #: اگر True، این نوع در کتابخانه‌ی «افزودن بخش جدید» نمایش داده
    #: نمی‌شود (نمونه‌های موجود دست‌نخورده می‌مانند — رندر/تنظیمات/حذف
    #: کاملاً کار می‌کنند، فقط امکانِ ساختنِ نمونه‌ی *جدید* پنهان است).
    #: مورد استفاده: وقتی یک نوعِ دیگر (اینجا: تنظیماتِ نوارِ اعلانِ هدر)
    #: دقیقاً همان قابلیت را به‌شکلِ واقعاً قابل‌تنظیم پوشش می‌دهد — طبقِ
    #: الزامِ صریحِ کار «هرگز کنترلی که اثری ندارد نشان داده نشود».
    hidden_from_library: bool = False
    #: دسته‌بندیِ کسب‌وکاریِ کتابخانه‌ی «افزودن بخش جدید» (چکپوینتِ ۱۰) —
    #: پنج گروهِ ثابت (نگاه کنید به ``SECTION_LIBRARY_CATEGORIES``)، نه
    #: اصطلاحِ فنی/مدل. هر ورودی در ``_BASE_SECTION_REGISTRY`` صراحتاً
    #: مقدار می‌دهد — پیش‌فرض اینجا صرفاً محدودیتِ dataclass را دور می‌زند.
    category_fa: str = "محتوا"
    #: توضیح کوتاه و merchant-facing برای کارت Library.  اختیاری است تا
    #: Registry همچنان تنها منبع حقیقت نام/توضیح Block باقی بماند و Template
    #: مجبور به شرط‌های section-specific نشود.
    description_fa: str = ""

    # --------------------------------------------------- U1A metadata contract
    # همه‌ی فیلدهای زیر اضافیِ صرف‌اند — هیچ‌کدام هیچ رفتارِ رندر/اعتبارسنجیِ
    # موجود را عوض نمی‌کنند و هیچ‌کدام برایِ ۳۱ نوعِ باقی‌مانده (از ۳۴ نوعِ
    # SECTION_REGISTRY) نیاز به مقداردهی ندارند — پیش‌فرضِ خالی/None دقیقاً
    # هم‌ارزِ «این قابلیت هنوز برای این نوع اعلام نشده» است، نه یک تغییرِ
    # رفتار. نگاه کنید به ``variant_contract.py`` برای شکلِ کاملِ ``VariantDefinition``
    # و کمک‌تابع‌هایِ resolve.
    #: مجموعه‌یِ صریحِ capabilityهای این نوع section — **تنها مرجعِ حقیقتِ**
    #: قابلیت‌ها: اعتبارسنجِ تنظیمات، پروژکشنِ فیلدِ Inspector، Design Block و
    #: رندر همه از همین‌جا می‌خوانند (نگاه کنید به ``KNOWN_CAPABILITIES``؛ نامِ
    #: ناشناخته در زمانِ import رد می‌شود). ``responsive`` برایِ همه خودکار اضافه می‌شود.
    capabilities: frozenset[str] = frozenset()
    #: دادهٔ لازمِ رندرِ این section (مثلاً «کوئری محصول»، «دسترسی به کالکشن») —
    #: طبقِ الزامِ کار، فعلاً برای هیچ‌کدام از ۳۴ نوعِ موجود مقداردهی نمی‌شود؛
    #: قرارداد فقط resolve/تست می‌شود.
    required_data: frozenset[str] = frozenset()
    #: اگر ``None``، یعنی «همه‌ی کلیدهایِ تنظیماتِ موجود پشتیبانی می‌شوند»
    #: (رفتارِ فعلیِ همه‌یِ ۳۴ نوع، بدونِ تغییر).
    supported_settings: frozenset[str] | None = None
    #: Variantهایِ ثبت‌شده‌یِ این section — تاپلِ خالی (پیش‌فرض) یعنی «این
    #: section هنوز هیچ Variantِ رسمی‌ای ندارد» (فallback امن، نگاه کنید به
    #: ``variant_contract.resolve_active_variant``). فقط سه نوعِ اثبات‌شده
    #: (``category_grid``/``brand_carousel``/``product_section``) در U1A این
    #: تاپل را پر می‌کنند — بدونِ تغییرِ ``validate_settings``/``default_settings``
    #: خودشان.
    variants: tuple[VariantDefinition, ...] = ()
    #: کلیدِ Variantِ پیش‌فرض — باید (اگر ``None`` نیست) به یکی از
    #: ``variants`` اشاره کند؛ ``_finalize_registry`` این را در زمانِ import
    #: چک می‌کند.
    default_variant: str | None = None
    #: کدام کلیدِ *موجودِ* ``settings`` انتخاب‌کننده‌یِ Variant است — طبقِ
    #: الزامِ صریحِ کارِ U1A: کلیدهایِ persisted شده‌یِ فعلی (مثلاً
    #: ``display_mode``) نباید به ``"variant"`` تغییرِ نام بدهند. ``None``
    #: یعنی (اگر روزی این section Variant پیدا کند) پیش‌فرض ``"variant"``
    #: خوانده می‌شود — نگاه کنید به ``variant_contract.resolve_active_variant``.
    variant_setting_key: str | None = None
    #: R4 Task 3 — اختیاریِ صرف: ``SettingsSchema`` اعلامیِ این section برایِ
    #: لایه‌ی Inspector جدید (``settings_schema.py``). ``None`` (پیش‌فرض،
    #: رفتارِ فعلیِ هر ۳۴ نوعِ موجود) یعنی «این section هنوز schema اعلام
    #: نکرده» — ``validate_settings``/``default_settings`` دستیِ موجود
    #: همچنان تنها مرجعِ معتبرسازی می‌مانند؛ Task 3 فقط زیرساخت را اضافه
    #: می‌کند، هیچ سکشنی را اینجا schema-enabled نمی‌کند.
    settings_schema: SettingsSchema | None = None
    #: Optional ``(raw_patch, current_settings) -> raw_patch`` applied by the R4 schema bridge BEFORE cleaning — used to
    #: pin a legacy "follow another setting" default the first time the merchant edits the setting it follows.
    normalize_patch: "Callable[[dict, dict], dict] | None" = None
    #: Optional ``(current_settings) -> {key: value}`` — display values the Inspector shows for keys that are absent from
    #: the stored settings but have a legacy effective value (so the control shows what the renderer actually uses).
    inspector_projection: "Callable[[dict], dict] | None" = None

    def __post_init__(self) -> None:
        """External-review correction (U1A pre-commit pass, item 1) — same
        rationale as ``VariantDefinition.__post_init__``
        (``variant_contract.py``): ``frozen=True`` alone does not stop a
        caller passing a mutable ``set``/``list`` into a field this
        contract treats as immutable. Normalize at construction time via
        ``object.__setattr__`` — ``supported_settings=None`` is preserved
        exactly (never coerced away; see
        ``variant_contract.resolve_supported_settings``), every other
        collection field becomes a genuine ``frozenset``/``tuple``."""
        object.__setattr__(self, "capabilities", frozenset(self.capabilities or ()))
        object.__setattr__(self, "required_data", frozenset(self.required_data or ()))
        if self.supported_settings is not None:
            object.__setattr__(self, "supported_settings", frozenset(self.supported_settings))
        object.__setattr__(self, "variants", tuple(self.variants or ()))

    def supports_capability(self, name: str, *, variant: "VariantDefinition | None" = None) -> bool:
        """The single query editor/server-side/renderer gating code uses to ask
        "does this section type support X" — backed by ``self.capabilities``,
        the declaration on the registry definition (there is no second list).

        ``variant`` is optional: pass the section's currently active
        ``VariantDefinition`` (e.g. from ``variant_contract.resolve_active_variant``)
        to check the *effective* capability set (section capabilities
        unioned with that variant's own) — matches
        ``variant_contract.resolve_capabilities``'s semantics exactly. Every
        current production variant declares no capabilities of its own, so
        passing a real variant today never changes the answer versus
        omitting it; the parameter exists so future variant-specific
        capability differences do not require a second query method.

        Current production editor gating (``views.py``) and server-side
        settings validation (this module's ``_with_*`` wrappers) both call
        this method without ``variant``, i.e. they gate on base
        ``SectionDefinition`` capabilities only — variant-specific
        capabilities are supported by this metadata API but must not be
        introduced into production ``VariantDefinition``s until
        variant-aware editor and validation gating is implemented (see
        ``tests.test_u1b2_capability_metadata_wiring.NoProductionVariantDeclaresCapabilitiesTests``)."""
        if variant is not None:
            return name in (self.capabilities | variant.capabilities)
        return name in self.capabilities


def _passthrough_dict(raw: dict) -> dict:
    """اعتبارسنجی placeholder — با اعتبارسنجی دقیق در چکپوینت‌های بعدی جایگزین می‌شود."""
    if not isinstance(raw, dict):
        raise ValueError("تنظیمات باید یک شیء JSON باشد")
    return raw


def _empty_defaults() -> dict:
    return {}


_MAX_RICH_TEXT_LENGTH = 20_000
_MAX_IMAGE_TEXT_TITLE_LENGTH = 200


def _validate_rich_text_settings(raw: dict) -> dict:
    """``body_html`` — خودِ رشته در سرویس ذخیره می‌شود؛ پاک‌سازیِ HTML واقعی
    در زمان رندر توسط ``sanitize_rich_text`` (همان ساینیتایزر allowlist
    توضیحات کالا) انجام می‌شود، نه اینجا — اینجا فقط شکل/طول ورودی چک
    می‌شود."""
    if not isinstance(raw, dict):
        raise ValueError("تنظیمات باید یک شیء JSON باشد")
    body_html = str(raw.get("body_html", ""))
    if len(body_html) > _MAX_RICH_TEXT_LENGTH:
        raise ValueError(f"متن نباید بیشتر از {_MAX_RICH_TEXT_LENGTH} نویسه باشد")
    return {"body_html": body_html}


#: R4 Task 4 — the declarative counterpart of ``_validate_rich_text_settings``
#: above, for the new Inspector layer only. ``_validate_rich_text_settings``
#: remains the authoritative post-validation step (see
#: ``settings_schema.clean_section_schema_patch``); this schema exists only
#: to describe the same single field declaratively.
RICH_TEXT_SCHEMA = SettingsSchema(fields=(
    SettingsField(
        key="body_html",
        label="متن",
        field_type="rich_text",
        group="basic",
        default="",
        max_length=_MAX_RICH_TEXT_LENGTH,
        widget_hint="merchant_rich_text",
    ),
))


#: منابع مجازِ داده‌یِ بخشِ محصول (فاز C) — enum بسته؛ هر مقدارِ دیگر رد
#: می‌شود. این تنها لیستِ مجاز در کل کدبیس است — مصرف‌کننده‌ها (فرم
#: ادیتور، ``section_data_service``) باید همین ثابت را import کنند، نه
#: رشته را جای دیگری تکرار کنند.
PRODUCT_SECTION_DATA_SOURCES = (
    "collection", "category", "brand", "manual",
    "newest", "discounted", "best_sellers", "most_viewed",
)
#: منابعی که به یک شیءِ واحدِ دیگر (کالکشن/دسته/برند) ارجاع می‌دهند —
#: این‌ها به ``source_id`` نیاز دارند.
_SINGLE_REFERENCE_SOURCES = {"collection", "category", "brand"}

PRODUCT_SECTION_DISPLAY_MODES = ("carousel", "grid", "campaign_band", "catalog_grid")

_PRODUCT_SECTION_MIN_LIMIT = 2
_PRODUCT_SECTION_MAX_LIMIT = 24
_PRODUCT_SECTION_DEFAULT_LIMIT = 8
_MAX_PRODUCT_SECTION_TITLE_LENGTH = 60
_MAX_PRODUCT_SECTION_SUBTITLE_LENGTH = 150
#: سقفِ تعدادِ کالای دستی — به‌قدرِ کافی بزرگ‌تر از بیشینه‌یِ item_limit
#: تا مرچنت بتواند بیش از حدِ نمایش، کالا انتخاب کند (مثلاً برایِ چرخشِ
#: بعدی)، اما نه نامحدود.
_MAX_MANUAL_PRODUCT_IDS = 60


class ProductSectionSettingsError(ValueError):
    """شکلِ خامِ تنظیماتِ بخشِ محصول نامعتبر است (فقط اعتبارسنجیِ شکل/enum/
    بازه — مالکیتِ Store برایِ ``source_id``/``product_ids`` در
    ``services/section_data_service.py`` چک می‌شود، نه اینجا)."""


def _clean_positive_int_list(raw_list, *, max_len: int, error_cls=None, error_message: str | None = None) -> list[int]:
    """دِدوپ + پاک‌سازیِ یک فهرستِ شناسه (کالای دستی/دسته‌بندی/برند) —
    ترتیبِ ورودی حفظ می‌شود (ترتیبِ انتخابِ مرچنت، نه ترتیبِ دیتابیس)."""
    error_cls = error_cls or ProductSectionSettingsError
    if not isinstance(raw_list, list):
        raise error_cls(error_message or "فهرستِ شناسه‌ها باید یک آرایه باشد")
    cleaned: list[int] = []
    seen = set()
    for value in raw_list:
        try:
            int_value = int(value)
        except (TypeError, ValueError):
            raise error_cls(error_message or "شناسه نامعتبر است") from None
        if int_value <= 0 or int_value in seen:
            continue
        seen.add(int_value)
        cleaned.append(int_value)
    return cleaned[:max_len]


#: ``default`` keeps each context's own heading look; ``plain_outline`` = plain title + outlined "view all" pill;
#: ``underlined`` = plain title + pill with an accent rule under the heading block.
PRODUCT_SECTION_HEADING_STYLES = ("default", "plain_outline", "underlined", "plain_link", "icon_chip", "decorative")

#: Generic presentation contract of a product section's item row. Every key is optional and written only
#: when it differs from the default, so existing sections keep their stored shape and look.
#:  * ``desktop_layout``  — "grid" (non-scrolling N-column grid) / "carousel" from the tablet breakpoint up;
#:                          absent = follow ``display_mode``.
#:  * ``overflow_mode``   — carousel row: "scroll" (default, user scroll) / "clip" (no user scroll; arrows and dots
#:                          still move it) / "visible" (no scrolling at all: items wrap onto further rows).
#:  * ``show_scrollbar``  — False hides the native scrollbar rail of a scrolling row.
#:  * ``carousel_navigation`` — "none" (default) / "arrows" / "dots".
#:  * ``desktop_columns`` / ``tablet_columns`` / ``mobile_columns`` / ``gap`` — columns and item gap (px).
PRODUCT_SECTION_DESKTOP_LAYOUTS = ("inherit", "grid", "carousel")
PRODUCT_SECTION_OVERFLOW_MODES = ("scroll", "clip", "visible")
PRODUCT_SECTION_CAROUSEL_NAVIGATION = ("none", "arrows", "dots")
_PRODUCT_SECTION_COLUMN_LIMITS = {"desktop_columns": (1, 8), "tablet_columns": (1, 6), "mobile_columns": (1, 4)}

#: Campaign panel contract (``display_mode == "campaign_band"``): the promotional side panel is ENGINE configuration, never
#: hard-coded markup or copy. Every key is optional and written only when it differs from the default; the copy keys are
#: written whenever the merchant (or a recipe) sets them, because "absent" means "legacy: follow the section title/subtitle".
#:  * ``campaign_panel_enabled``  — False removes the whole panel (the product region takes the freed width).
#:  * ``campaign_panel_title`` / ``campaign_panel_subtitle`` — the panel's OWN copy, independent of the section heading.
#:  * ``campaign_visual_mode``    — "icon" (default, a key of ``icon_registry``) / "media" (Store-scoped MediaAsset) / "none".
#:  * ``campaign_icon_key`` / ``campaign_media_asset_id`` / ``campaign_visual_size`` (px).
#:  * ``campaign_panel_width`` (% of the band), ``campaign_panel_align``, ``campaign_panel_radius`` / ``_border_width`` /
#:    ``_padding`` (px) and the semantic colours ``campaign_panel_bg`` / ``_fg`` / ``_accent`` / ``_border_color``.
CAMPAIGN_VISUAL_MODES = ("icon", "media", "none")
CAMPAIGN_PANEL_ALIGNS = ("center", "start", "end")
_CAMPAIGN_INT_LIMITS = {
    "campaign_visual_size": (24, 160), "campaign_panel_width": (10, 40), "campaign_panel_radius": (0, 40),
    "campaign_panel_border_width": (0, 8), "campaign_panel_padding": (0, 60),
}
_CAMPAIGN_COLOR_KEYS = ("campaign_panel_bg", "campaign_panel_fg", "campaign_panel_accent", "campaign_panel_border_color")
_MAX_CAMPAIGN_TITLE = 80
_MAX_CAMPAIGN_SUBTITLE = 200


def _clean_campaign_panel_settings(raw: dict) -> dict:
    out: dict = {}
    if raw.get("campaign_panel_enabled") is not None and not _truthy_setting(raw.get("campaign_panel_enabled")):
        out["campaign_panel_enabled"] = False
    if raw.get("campaign_panel_title") is not None:
        out["campaign_panel_title"] = str(raw["campaign_panel_title"]).strip()[:_MAX_CAMPAIGN_TITLE]
    if raw.get("campaign_panel_subtitle") is not None:
        out["campaign_panel_subtitle"] = str(raw["campaign_panel_subtitle"]).strip()[:_MAX_CAMPAIGN_SUBTITLE]
    if raw.get("campaign_visual_mode") in CAMPAIGN_VISUAL_MODES[1:]:
        out["campaign_visual_mode"] = raw["campaign_visual_mode"]
    from . import icon_registry

    if icon_registry.is_valid_icon_key(raw.get("campaign_icon_key")) and raw["campaign_icon_key"] != icon_registry.DEFAULT_ICON_KEY:
        out["campaign_icon_key"] = raw["campaign_icon_key"]
    media_id = raw.get("campaign_media_asset_id")
    if media_id not in (None, "", 0, "0"):
        try:
            media_id = int(str(media_id).translate(_ASCII_DIGITS))
        except (TypeError, ValueError):
            raise ProductSectionSettingsError("رسانه‌ی انتخاب‌شده نامعتبر است") from None
        if media_id <= 0:
            raise ProductSectionSettingsError("رسانه‌ی انتخاب‌شده نامعتبر است")
        out["campaign_media_asset_id"] = media_id
    for key, (low, high) in _CAMPAIGN_INT_LIMITS.items():
        if raw.get(key) in (None, ""):
            continue
        try:
            out[key] = max(low, min(high, int(str(raw[key]).translate(_ASCII_DIGITS))))
        except (TypeError, ValueError):
            raise ProductSectionSettingsError("مقدار عددیِ پنل کمپین نامعتبر است") from None
    if raw.get("campaign_panel_align") in CAMPAIGN_PANEL_ALIGNS[1:]:
        out["campaign_panel_align"] = raw["campaign_panel_align"]
    from .semantic_colors import SemanticColorError, clean_semantic_color

    for key in _CAMPAIGN_COLOR_KEYS:
        try:
            value = clean_semantic_color(raw.get(key))
        except SemanticColorError as exc:
            raise ProductSectionSettingsError(str(exc)) from exc
        if value:
            out[key] = value
    return out


def effective_campaign_copy(settings: dict) -> tuple[str, str]:
    """(title, subtitle) the campaign panel shows. A section saved before the panel had its own copy keys follows the
    section title/subtitle (the historical behaviour); once a key exists it is the panel's own value, even when empty."""
    title = settings["campaign_panel_title"] if "campaign_panel_title" in settings else settings.get("title", "")
    subtitle = settings["campaign_panel_subtitle"] if "campaign_panel_subtitle" in settings else settings.get("subtitle", "")
    return title or "", subtitle or ""


def pin_campaign_copy(raw_patch: dict, current_settings: dict) -> dict:
    """Make the section heading and the panel title independent from the FIRST edit on: when a patch changes the
    heading/subtitle of a campaign section that still follows them, the panel's current copy is pinned first, so editing
    one text never silently rewrites the other."""
    if not {"title", "subtitle"} & set(raw_patch):
        return raw_patch
    pinned = dict(raw_patch)
    for own, followed in (("campaign_panel_title", "title"), ("campaign_panel_subtitle", "subtitle")):
        if own not in current_settings and own not in raw_patch and followed in raw_patch:
            pinned[own] = current_settings.get(followed, "")
    return pinned
_PRODUCT_SECTION_MAX_GAP = 60
#: ``""`` = no tabs (historical). ``categories`` = the Store's own top-level categories; ``sorts`` = newest / best sellers / discounted.
PRODUCT_SECTION_TABS_SOURCES = ("", "categories", "subcategories", "sorts")


def _validate_product_section_settings(raw: dict) -> dict:
    """قراردادِ تنظیماتِ «بخشِ محصول» (فازِ C) — تنها اعتبارسنجیِ شکل/
    enum/بازه‌یِ ایمن؛ هیچ کوئریِ دیتابیس/چکِ مالکیتِ Store اینجا انجام
    نمی‌شود (طبقِ همان تفکیکِ مسئولیتی که مستندسازیِ بالایِ فایل توصیف
    می‌کند). خروجی همیشه دقیقاً همین ۸ کلید را دارد — کلیدِ ناشناخته‌یِ
    ورودی بی‌صدا حذف می‌شود."""
    if not isinstance(raw, dict):
        raise ProductSectionSettingsError("تنظیمات باید یک شیء JSON باشد")

    data_source = raw.get("data_source")
    if data_source not in PRODUCT_SECTION_DATA_SOURCES:
        raise ProductSectionSettingsError("منبعِ داده‌یِ انتخاب‌شده نامعتبر است")

    display_mode = raw.get("display_mode")
    if display_mode not in PRODUCT_SECTION_DISPLAY_MODES:
        display_mode = "carousel"

    try:
        item_limit = int(raw.get("item_limit", _PRODUCT_SECTION_DEFAULT_LIMIT))
    except (TypeError, ValueError):
        raise ProductSectionSettingsError("تعدادِ کالا باید عدد باشد") from None
    item_limit = max(_PRODUCT_SECTION_MIN_LIMIT, min(_PRODUCT_SECTION_MAX_LIMIT, item_limit))

    show_view_all = raw.get("show_view_all", True)
    if not isinstance(show_view_all, bool):
        show_view_all = bool(show_view_all)

    title = str(raw.get("title", "")).strip()[:_MAX_PRODUCT_SECTION_TITLE_LENGTH]
    subtitle = str(raw.get("subtitle", "")).strip()[:_MAX_PRODUCT_SECTION_SUBTITLE_LENGTH]

    # رفتارِ کاروسل کاملاً عمومی و data-driven است.  پیش‌فرض خاموش می‌ماند
    # تا sectionهای قدیمی دقیقاً همان اسکرول افقی قبلی را حفظ کنند؛ preset
    # یا merchant می‌تواند برای هر product_section مستقل آن را روشن کند.
    carousel_autoplay = raw.get("carousel_autoplay", False)
    if not isinstance(carousel_autoplay, bool):
        carousel_autoplay = bool(carousel_autoplay)
    carousel_show_arrows = raw.get("carousel_show_arrows", True)
    if not isinstance(carousel_show_arrows, bool):
        carousel_show_arrows = bool(carousel_show_arrows)
    try:
        carousel_interval_ms = int(raw.get("carousel_interval_ms", 3500))
    except (TypeError, ValueError):
        raise ProductSectionSettingsError("فاصله‌ی پخش خودکار باید عدد باشد") from None
    carousel_interval_ms = max(2000, min(10000, carousel_interval_ms))

    header_position = raw.get("header_position", "above")
    if header_position not in ("above", "inside"):
        header_position = "above"
    heading_style = raw.get("heading_style")

    # source_id/product_ids فقط برایِ منبعِ متناظرشان معنا دارند — برایِ
    # بقیه همیشه به مقدارِ خنثی (None/[]) بازنشانی می‌شوند تا تنظیماتِ
    # ذخیره‌شده هرگز حاویِ ارجاعِ یتیمِ بی‌ربط به data_source فعلی نباشد.
    source_id = None
    if data_source in _SINGLE_REFERENCE_SOURCES:
        raw_source_id = raw.get("source_id")
        try:
            source_id = int(raw_source_id)
        except (TypeError, ValueError):
            raise ProductSectionSettingsError("مقصدِ انتخاب‌شده نامعتبر است") from None
        if source_id <= 0:
            raise ProductSectionSettingsError("مقصدِ انتخاب‌شده نامعتبر است")

    product_ids: list[int] = []
    if data_source == "manual":
        product_ids = _clean_positive_int_list(raw.get("product_ids", []), max_len=_MAX_MANUAL_PRODUCT_IDS)
        if not product_ids:
            raise ProductSectionSettingsError("برایِ «کالاهایِ دستی» باید حداقل یک کالا انتخاب شود")

    cleaned = {
        "data_source": data_source,
        "source_id": source_id,
        "product_ids": product_ids,
        "item_limit": item_limit,
        "display_mode": display_mode,
        "show_view_all": show_view_all,
        "title": title,
        "subtitle": subtitle,
        "carousel_autoplay": carousel_autoplay,
        "carousel_interval_ms": carousel_interval_ms,
        "carousel_show_arrows": carousel_show_arrows,
        "header_position": header_position,
    }
    # Optional presentation (written only when non-default): how the section heading is drawn.
    if heading_style in PRODUCT_SECTION_HEADING_STYLES[1:]:
        cleaned["heading_style"] = heading_style
    # Icon beside the heading (``icon_chip`` heading style): a registered engine icon key.
    if icon_registry.is_valid_icon_key(raw.get("heading_icon")):
        cleaned["heading_icon"] = raw["heading_icon"]
    # V5 six-site kit: where the «مشاهده همه» action sits — in the heading (historical) or as a centred link below the items.
    if raw.get("view_all_placement") == "bottom":
        cleaned["view_all_placement"] = "bottom"
    # V5 six-site kit: a soft accent glow behind the row of cards (written only when on).
    if raw.get("row_backdrop") == "glow":
        cleaned["row_backdrop"] = "glow"
    # V5 six-site kit: tabs beside the heading that switch between real category / sort rows (written only when on). The two tab
    # companions are stored whenever they are valid and non-default (dormant, like the other row controls, until tabs are on).
    if raw.get("tabs_source") in PRODUCT_SECTION_TABS_SOURCES[1:]:
        cleaned["tabs_source"] = raw["tabs_source"]
    try:
        tabs_count = int(raw.get("tabs_count", 4))
    except (TypeError, ValueError):
        tabs_count = 4
    tabs_count = max(2, min(6, tabs_count))
    if tabs_count != 4:
        cleaned["tabs_count"] = tabs_count
    if raw.get("tabs_style") == "pills":
        cleaned["tabs_style"] = "pills"
    if raw.get("grid_tablet_breakpoint") == "1024":
        cleaned["grid_tablet_breakpoint"] = "1024"
    # Item-row presentation contract (all optional; written only when non-default).
    if raw.get("desktop_layout") in PRODUCT_SECTION_DESKTOP_LAYOUTS[1:]:
        cleaned["desktop_layout"] = raw["desktop_layout"]
    if raw.get("overflow_mode") in PRODUCT_SECTION_OVERFLOW_MODES[1:]:
        cleaned["overflow_mode"] = raw["overflow_mode"]
    if raw.get("show_scrollbar") is not None and not _truthy_setting(raw.get("show_scrollbar")):
        cleaned["show_scrollbar"] = False
    if raw.get("carousel_navigation") in PRODUCT_SECTION_CAROUSEL_NAVIGATION[1:]:
        cleaned["carousel_navigation"] = raw["carousel_navigation"]
    for key, (low, high) in _PRODUCT_SECTION_COLUMN_LIMITS.items():
        value = raw.get(key)
        if value in (None, ""):
            continue
        try:
            cleaned[key] = max(low, min(high, int(str(value).translate(_ASCII_DIGITS))))
        except (TypeError, ValueError):
            raise ProductSectionSettingsError("تعدادِ ستون باید عدد باشد") from None
    if raw.get("gap") not in (None, ""):
        try:
            cleaned["gap"] = max(0, min(_PRODUCT_SECTION_MAX_GAP, int(str(raw["gap"]).translate(_ASCII_DIGITS))))
        except (TypeError, ValueError):
            raise ProductSectionSettingsError("فاصله‌ی بین کارت‌ها باید عدد باشد") from None
    cleaned.update(_clean_campaign_panel_settings(raw))
    return cleaned


_ASCII_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def _truthy_setting(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() not in ("", "0", "false", "off", "no")
    return bool(value)


def _product_section_defaults() -> dict:
    return {
        "data_source": "newest",
        "source_id": None,
        "product_ids": [],
        "item_limit": _PRODUCT_SECTION_DEFAULT_LIMIT,
        "display_mode": "carousel",
        "show_view_all": True,
        "title": "",
        "subtitle": "",
        "carousel_autoplay": False,
        "carousel_interval_ms": 3500,
        "carousel_show_arrows": True,
        "header_position": "above",
    }


#: R4 Task 9 — the declarative Inspector-facing schema for "بخش محصولات".
#: ``source`` is the ONE typed ``resource_source`` field; ``product_ids``/
#: ``source_id``/``data_source`` are deliberately NOT schema-registered —
#: they are compatibility persistence details hidden behind ``source`` (see
#: ``_with_resource_source`` below). Labels reuse the section's own
#: registered variant labels for ``display_mode`` for consistency.
PRODUCT_SECTION_SCHEMA = SettingsSchema(fields=(
    SettingsField(
        "title", "عنوان بخش", "text", "basic",
        default="", max_length=_MAX_PRODUCT_SECTION_TITLE_LENGTH,
    ),
    SettingsField(
        "source", "منبع محصولات", "resource_source", "basic",
        default=resource_source_module.serialize_resource_source(
            resource_source_module.ResourceSource(kind="product", mode="auto", auto_rule="newest"),
        ),
    ),
    SettingsField(
        "item_limit", "تعداد کالا", "integer", "basic",
        default=_PRODUCT_SECTION_DEFAULT_LIMIT,
        min_value=_PRODUCT_SECTION_MIN_LIMIT, max_value=_PRODUCT_SECTION_MAX_LIMIT,
    ),
    SettingsField(
        "display_mode", "نوع نمایش", "choice", "basic", default="carousel",
        choices=(
            ("carousel", "کاروسل"),
            ("grid", "گرید"),
            ("campaign_band", "نوار کمپینی کنار محصولات"),
            ("catalog_grid", "گرید کاتالوگی با نوار پایین"),
        ),
    ),
    SettingsField("show_view_all", "نمایش دکمه «مشاهده همه»", "boolean", "basic", default=True),
    SettingsField(
        "subtitle", "زیرعنوان", "text", "advanced",
        default="", max_length=_MAX_PRODUCT_SECTION_SUBTITLE_LENGTH,
    ),
    SettingsField("carousel_autoplay", "پخش خودکار کاروسل", "boolean", "advanced", default=False),
    SettingsField(
        "carousel_interval_ms", "فاصله پخش خودکار (میلی‌ثانیه)", "integer", "advanced",
        default=3500, min_value=2000, max_value=10000,
    ),
    SettingsField("carousel_show_arrows", "نمایش فلش‌های کاروسل", "boolean", "advanced", default=True),
    SettingsField(
        "header_position", "جایگاه عنوان", "choice", "advanced", default="above",
        choices=(("above", "بالای بخش"), ("inside", "داخل بخش")),
    ),
    SettingsField(
        "view_all_placement", "جای دکمه «مشاهده همه»", "choice", "advanced", default="heading",
        choices=(("heading", "کنار عنوان"), ("bottom", "لینک وسط‌چین زیر کالاها")),
    ),
    SettingsField(
        "heading_style", "سبک عنوان", "choice", "advanced", default="default",
        choices=(("default", "پیش‌فرض"), ("plain_outline", "عنوان ساده + دکمه خط‌دار"), ("underlined", "عنوان ساده + خط تأکید"),
                 ("plain_link", "عنوان، زیرعنوان و پیوند «مشاهده همه»"), ("icon_chip", "نشان آیکنی کنار عنوان"),
                 ("decorative", "تزئینی با زیرعنوان")),
    ),
    SettingsField(
        "heading_icon", "آیکن کنار عنوان", "choice", "advanced", default="",
        choices=(("", "بدون آیکن"),) + icon_registry.icon_choices(),
        visible_when=(("heading_style", ("icon_chip",)),),
    ),
    SettingsField(
        "row_backdrop", "پس‌زمینهٔ ردیف کارت‌ها", "choice", "advanced", default="",
        choices=(("", "ساده"), ("glow", "درخشش ملایم رنگ تأکید")),
    ),
    SettingsField(
        "tabs_source", "زبانه‌های کنار عنوان", "choice", "advanced", default="",
        choices=(("", "بدون زبانه"), ("categories", "دسته‌بندی‌های فروشگاه"), ("subcategories", "زیردسته‌های اولین دسته"), ("sorts", "مرتب‌سازی: پرفروش، تخفیف‌دار، تازه‌ها")),
    ),
    SettingsField("tabs_count", "حداکثر تعداد زبانه‌ها", "integer", "advanced", default=4, min_value=2, max_value=6),
    SettingsField(
        "tabs_style", "ظاهر زبانه‌ها", "choice", "advanced", default="",
        choices=(("", "عنوان راست و خط زیر زبانه"), ("pills", "عنوان وسط‌چین و زبانهٔ قرصی")),
    ),
    SettingsField(
        "desktop_layout", "چیدمان از تبلت به بالا", "choice", "advanced", default="inherit",
        choices=(("inherit", "مطابق نوع نمایش"), ("grid", "گرید ثابت بدون اسکرول"), ("carousel", "کاروسل")),
    ),
    SettingsField(
        "overflow_mode", "رفتار ردیف کارت‌ها", "choice", "advanced", default="scroll",
        choices=(("scroll", "اسکرول افقی"), ("clip", "بدون اسکرول کاربر (برش)"), ("visible", "همه نمایان (شکستن به ردیف بعد)")),
    ),
    SettingsField("show_scrollbar", "نمایش نوار اسکرول", "boolean", "advanced", default=True),
    SettingsField(
        "carousel_navigation", "ناوبری کاروسل", "choice", "advanced", default="none",
        choices=(("none", "بدون ناوبری"), ("arrows", "فلش‌ها"), ("dots", "نقطه‌ها")),
    ),
    SettingsField("desktop_columns", "ستون‌ها در دسکتاپ", "integer", "advanced", default=4, min_value=1, max_value=8),
    SettingsField("tablet_columns", "ستون‌ها در تبلت", "integer", "advanced", default=3, min_value=1, max_value=6),
    SettingsField("mobile_columns", "ستون‌ها در موبایل", "integer", "advanced", default=2, min_value=1, max_value=4),
    SettingsField(
        "grid_tablet_breakpoint", "حداکثر عرض چیدمان تبلت", "choice", "advanced", default="1000",
        choices=(("1000", "۱۰۰۰ پیکسل"), ("1024", "۱۰۲۴ پیکسل")),
        visible_when=(("display_mode", ("grid", "catalog_grid")),),
    ),
    SettingsField("gap", "فاصله بین کارت‌ها (px)", "integer", "advanced", default=16, min_value=0, max_value=_PRODUCT_SECTION_MAX_GAP),
    # -- campaign panel (display_mode == campaign_band): engine configuration, see CAMPAIGN_* above --
    SettingsField("campaign_panel_enabled", "نمایش پنل تبلیغاتی کنار محصولات", "boolean", "basic", default=True),
    SettingsField("campaign_panel_title", "عنوان پنل تبلیغاتی", "text", "basic", default="", max_length=_MAX_CAMPAIGN_TITLE),
    SettingsField("campaign_panel_subtitle", "توضیح پنل تبلیغاتی", "text", "basic", default="", max_length=_MAX_CAMPAIGN_SUBTITLE),
    SettingsField(
        "campaign_visual_mode", "نماد پنل", "choice", "basic", default="icon",
        choices=(("icon", "آیکون آماده"), ("media", "تصویر از کتابخانه رسانه"), ("none", "بدون نماد")),
    ),
    SettingsField(
        "campaign_icon_key", "آیکون", "choice", "basic", default="gift",
        choices=icon_registry.icon_choices(),
    ),
    SettingsField("campaign_media_asset_id", "تصویر پنل", "media", "basic", default=None),
    SettingsField("campaign_visual_size", "اندازه نماد (px)", "integer", "advanced", default=64, min_value=24, max_value=160),
    SettingsField("campaign_panel_width", "عرض پنل (٪ از نوار)", "integer", "advanced", default=17, min_value=10, max_value=40),
    SettingsField(
        "campaign_panel_align", "چینش محتوای پنل", "choice", "advanced", default="center",
        choices=(("center", "وسط"), ("start", "ابتدا"), ("end", "انتها")),
    ),
    SettingsField("campaign_panel_bg", "رنگ زمینه پنل", "color", "advanced", default=""),
    SettingsField("campaign_panel_fg", "رنگ متن و نماد پنل", "color", "advanced", default=""),
    SettingsField("campaign_panel_accent", "رنگ تأکید (دکمه) پنل", "color", "advanced", default=""),
    SettingsField("campaign_panel_border_color", "رنگ حاشیه پنل", "color", "advanced", default=""),
    SettingsField("campaign_panel_border_width", "ضخامت حاشیه پنل (px)", "integer", "advanced", default=0, min_value=0, max_value=8),
    SettingsField("campaign_panel_radius", "گردی گوشه‌های پنل (px)", "integer", "advanced", default=12, min_value=0, max_value=40),
    SettingsField("campaign_panel_padding", "فاصله داخلی پنل (px)", "integer", "advanced", default=18, min_value=0, max_value=60),
))

# Context-sensitive Inspector: the display type (variant) is the PRIMARY structural choice; the lower-level row
# controls are offered only for the compositions that actually consume them (a hidden controlling field is dormant,
# i.e. it contributes no value, so ``carousel_autoplay`` left on in a stale grid never hides the column controls).
_PS_CAROUSEL = (("display_mode", ("carousel",)),)
_PS_ROW = _PS_CAROUSEL + (("carousel_autoplay", ("false",)),)
_PS_GRIDDED = (
    ("display_mode", ("carousel", "grid", "campaign_band", "catalog_grid")),
    ("carousel_autoplay", ("false", "")),
)
_CB = (("display_mode", ("campaign_band",)),)
# ``campaign_panel_enabled`` is itself dormant (None -> "") outside a campaign band, so "true" or "" means "a panel can exist".
_CB_PANEL = _CB + (("campaign_panel_enabled", ("true",)),)
_CB_VISUAL = _CB_PANEL + (("campaign_visual_mode", ("icon", "media")),)
PRODUCT_SECTION_VISIBLE_WHEN = {
    "subtitle": (("display_mode", ("carousel", "grid", "catalog_grid")),),
    "show_view_all": (("campaign_panel_enabled", ("true", "")),),
    "campaign_panel_enabled": _CB,
    "campaign_panel_title": _CB_PANEL,
    "campaign_panel_subtitle": _CB_PANEL,
    "campaign_visual_mode": _CB_PANEL,
    "campaign_icon_key": _CB_PANEL + (("campaign_visual_mode", ("icon",)),),
    "campaign_media_asset_id": _CB_PANEL + (("campaign_visual_mode", ("media",)),),
    "campaign_visual_size": _CB_VISUAL,
    "campaign_panel_width": _CB_PANEL,
    "campaign_panel_align": _CB_PANEL,
    "campaign_panel_bg": _CB_PANEL,
    "campaign_panel_fg": _CB_PANEL,
    "campaign_panel_accent": _CB_PANEL,
    "campaign_panel_border_color": _CB_PANEL,
    "campaign_panel_border_width": _CB_PANEL,
    "campaign_panel_radius": _CB_PANEL,
    "campaign_panel_padding": _CB_PANEL,
    "carousel_autoplay": _PS_CAROUSEL,
    "carousel_interval_ms": _PS_CAROUSEL + (("carousel_autoplay", ("true",)),),
    "carousel_show_arrows": _PS_CAROUSEL + (("carousel_autoplay", ("true",)),),
    "desktop_layout": _PS_ROW,
    "overflow_mode": _PS_ROW,
    "carousel_navigation": _PS_ROW,
    "show_scrollbar": _PS_ROW + (("overflow_mode", ("scroll",)),),
    "header_position": (("display_mode", ("carousel", "grid")),),
    "heading_style": (("display_mode", ("carousel", "grid")),),
    "view_all_placement": (("show_view_all", ("true",)), ("display_mode", ("carousel", "grid"))),
    "row_backdrop": (("display_mode", ("carousel", "grid")),),
    "tabs_source": (("display_mode", ("carousel", "grid")),),
    "tabs_count": (("display_mode", ("carousel", "grid")), ("tabs_source", ("categories", "subcategories", "sorts"))),
    "tabs_style": (("display_mode", ("carousel", "grid")), ("tabs_source", ("categories", "subcategories", "sorts"))),
    "desktop_columns": _PS_GRIDDED,
    "tablet_columns": _PS_GRIDDED,
    "mobile_columns": _PS_GRIDDED,
    "gap": _PS_GRIDDED,
}
PRODUCT_SECTION_SCHEMA = dataclasses.replace(PRODUCT_SECTION_SCHEMA, fields=tuple(
    dataclasses.replace(f, visible_when=PRODUCT_SECTION_VISIBLE_WHEN[f.key]) if f.key in PRODUCT_SECTION_VISIBLE_WHEN else f
    for f in PRODUCT_SECTION_SCHEMA.fields
))


def effective_product_section_settings(settings: dict) -> dict:
    """The settings the renderer actually consumes for a ``product_section``.

    The variant (``display_mode``) is the primary structural choice: a row-level setting that belongs to another
    composition is DORMANT, never silently reinterpreted — a stale ``desktop_layout="grid"`` or an old autoplay flag
    can neither turn a campaign band into the ordinary grid nor make a grid scroll. The stored value is left untouched
    (switching back restores it); only this render-time projection ignores it."""
    mode = settings.get("display_mode") or "carousel"  # a legacy row without the key renders as a carousel
    if mode == "carousel" and not settings.get("carousel_autoplay"):
        return settings
    effective = dict(settings)
    if mode != "carousel":
        for key in ("carousel_autoplay", "carousel_interval_ms", "carousel_show_arrows", "desktop_layout",
                    "overflow_mode", "show_scrollbar", "carousel_navigation"):
            effective.pop(key, None)
    else:  # autoplay spotlight: a single-slide stage, no scrolling row
        for key in ("desktop_layout", "overflow_mode", "show_scrollbar", "carousel_navigation"):
            effective.pop(key, None)
    return effective


class CatalogProductWallSettingsError(ValueError):
    """شکلِ خامِ تنظیماتِ ``catalog_product_wall`` نامعتبر است — پیامِ
    فارسیِ قابل‌نمایشِ مستقیم به تاجر."""


#: Site-target-overhaul Part 2D — generic, ID-free multi-row merchandising
#: wall. Part 2C's own product rows were capped at the 4 ID-free
#: ``product_section`` data sources (newest/discounted/best_sellers/
#: most_viewed) because "category"/"collection" data sources require a
#: real per-Store numeric ``source_id`` (see ``_SINGLE_REFERENCE_SOURCES``
#: above) that a generic, reusable Ready Template preset cannot safely
#: hardcode without leaking one Store's IDs into every other merchant's
#: copy of that Template. This section closes that gap the correct way:
#: it never stores an ID at all — at RENDER time (``render_service.
#: _catalog_product_wall_context``) it resolves whichever categories/
#: collections the CURRENT Store actually has (the exact same
#: ``Category.objects.filter(store=store, parent__isnull=True,
#: is_active=True)`` auto-pick ``category_grid`` already uses when its own
#: ``category_ids`` is empty), and renders one compact product row per
#: real group it finds — genuinely Store-agnostic, safe for ANY merchant
#: who applies a Ready Template that selects this section.
CATALOG_PRODUCT_WALL_SOURCE_MODES = ("visible_categories", "visible_collections", "categories_then_collections")
# Generic structural presentations for the Store-resolved product wall.
# ``rows`` preserves the Part 2D renderer byte-for-byte; ``group_columns``
# and ``featured_row`` are reusable retail compositions introduced by the
# laleRokh family, selected by settings rather than by Ready Template key.
CATALOG_PRODUCT_WALL_LAYOUT_MODES = ("rows", "group_columns", "featured_row")

_CATALOG_PRODUCT_WALL_MIN_GROUPS = 1
_CATALOG_PRODUCT_WALL_MAX_GROUPS = 12
_CATALOG_PRODUCT_WALL_DEFAULT_GROUPS = 6

_CATALOG_PRODUCT_WALL_MIN_PER_GROUP = 2
_CATALOG_PRODUCT_WALL_MAX_PER_GROUP = 24
_CATALOG_PRODUCT_WALL_DEFAULT_PER_GROUP = 10

_CATALOG_PRODUCT_WALL_MIN_MINIMUM_PRODUCTS = 1
_CATALOG_PRODUCT_WALL_MAX_MINIMUM_PRODUCTS = 12
_CATALOG_PRODUCT_WALL_DEFAULT_MINIMUM_PRODUCTS = 3


def _validate_catalog_product_wall_settings(raw: dict) -> dict:
    """چکپوینتِ Part 2D — بلوکِ خودِ این section (منابعِ ``card``/
    ``responsive`` را لایه‌یِ عمومیِ ``_with_card``/``_with_responsive``
    در ``_finalize_registry`` جدا اضافه می‌کند، دقیقاً همان الگویِ
    ``product_section``). هیچ ``source_id``ای اینجا وجود ندارد — این
    خودِ نکته‌یِ اصلیِ معماری است؛ منابع همیشه در زمانِ رندر، از رویِ
    Storeِ واقعیِ جاری resolve می‌شوند."""
    if not isinstance(raw, dict):
        raise CatalogProductWallSettingsError("تنظیمات باید یک شیء JSON باشد")

    source_mode = raw.get("source_mode")
    if source_mode not in CATALOG_PRODUCT_WALL_SOURCE_MODES:
        source_mode = "categories_then_collections"

    layout_mode = raw.get("layout_mode")
    if layout_mode not in CATALOG_PRODUCT_WALL_LAYOUT_MODES:
        layout_mode = "rows"
    title = str(raw.get("title", "")).strip()[:_MAX_SECTION_TITLE_LENGTH]

    def _clamped_int(key, default, lo, hi, error_message):
        try:
            value = int(raw.get(key, default))
        except (TypeError, ValueError):
            raise CatalogProductWallSettingsError(error_message) from None
        return max(lo, min(hi, value))

    max_groups = _clamped_int(
        "max_groups", _CATALOG_PRODUCT_WALL_DEFAULT_GROUPS,
        _CATALOG_PRODUCT_WALL_MIN_GROUPS, _CATALOG_PRODUCT_WALL_MAX_GROUPS,
        "تعدادِ گروه باید عدد باشد",
    )
    products_per_group = _clamped_int(
        "products_per_group", _CATALOG_PRODUCT_WALL_DEFAULT_PER_GROUP,
        _CATALOG_PRODUCT_WALL_MIN_PER_GROUP, _CATALOG_PRODUCT_WALL_MAX_PER_GROUP,
        "تعدادِ کالا در هر گروه باید عدد باشد",
    )
    minimum_products = _clamped_int(
        "minimum_products", _CATALOG_PRODUCT_WALL_DEFAULT_MINIMUM_PRODUCTS,
        _CATALOG_PRODUCT_WALL_MIN_MINIMUM_PRODUCTS, _CATALOG_PRODUCT_WALL_MAX_MINIMUM_PRODUCTS,
        "حداقلِ کالای هر گروه باید عدد باشد",
    )

    skip_empty_groups = raw.get("skip_empty_groups", True)
    if not isinstance(skip_empty_groups, bool):
        skip_empty_groups = bool(skip_empty_groups)
    show_view_all = raw.get("show_view_all", True)
    if not isinstance(show_view_all, bool):
        show_view_all = bool(show_view_all)

    return {
        "source_mode": source_mode,
        "layout_mode": layout_mode,
        "title": title,
        "max_groups": max_groups,
        "products_per_group": products_per_group,
        "skip_empty_groups": skip_empty_groups,
        "minimum_products": minimum_products,
        "show_view_all": show_view_all,
    }


def default_catalog_product_wall_settings() -> dict:
    return _validate_catalog_product_wall_settings({})


#: انواعی که «ستون» به‌عنوان مفهوم قراردادی/دیتایی معنا دارد — تعدادِ
#: ستون برایِ این‌ها اعتبارسنجی و ذخیره می‌شود (قراردادِ عمداً
#: آینده‌نگر و عمومی، طبقِ بخشِ ۵ مشخصاتِ فیکسِ فازِ D: «Keep the
#: responsive contract generic internally for future expansion»).
#: **این ثابت هرگز مستقیماً برایِ تصمیمِ نمایش/عدم‌نمایشِ کنترلِ UI
#: استفاده نشود** — سه نوعِ باقی‌مانده‌یِ ``category_grid``/
#: ``promo_cards``/``brand_carousel`` مقدار را ذخیره می‌کنند اما
#: چیدمانِ ثابتِ فعلی‌شان (tiles/auto-fill) اصلاً آن را در رندر
#: نمی‌خواند — نمایشِ کنترل به تاجر برایِ این سه نوع صرفاً گمراه‌کننده
#: است (تغییرِ عدد هیچ اثرِ بصری‌ای ندارد). برایِ آن تصمیم از
#: the ``columns_visual`` capability پایین استفاده کنید.

#: زیرمجموعه‌یِ the ``columns`` capability که تغییرِ تعدادِ ستون
#: واقعاً چیدمانِ رندرشده را عوض می‌کند (فیکسِ فازِ D، پس از گزارشِ
#: تستِ دستیِ کاربر روی Brand Carousel: تغییرِ ستونِ موبایل هیچ اثرِ
#: بصری‌ای نداشت). فقط همین مجموعه باید کنترلِ «تعدادِ ستون‌ها» را در
#: فرمِ تنظیماتِ ادیتور نشان دهد — نه the ``columns`` capabilityی
#: بالا. ``product_section`` از قبل یک grid/carousel پارامتری دارد
#: (``.rsec-cols`` در ``product_card.css``)؛ ``multi_banner`` در Phase 3
#: (کتابخانه‌ی بلوک‌هایِ صفحه‌ی اصلی — بستنِ شکافِ «Two-Banner Row»/
#: «Multi-Banner Grid») به همین مجموعه اضافه شد و از همان کلاسِ
#: ``.grid.rsec-cols``یِ موجود استفاده می‌کند (کدِ CSSِ تازه‌ای نساخته
#: شد). وقتی چیدمانِ ``category_grid``/``promo_cards``/``brand_carousel``
#: هم در آینده بازطراحی شد، همان کلید را از the ``columns`` capability
#: به اینجا هم منتقل کنید.
#: Phase 8 P0-2 — این ۶ نوعِ دیگر هم اکنون از همان کلاسِ ``.grid.rsec-cols``
#: استفاده می‌کنند (templateهایِ مربوطه به‌روزرسانی شدند)، پس دیگر
#: «گمراه‌کننده» نیستند — تعدادِ ستونِ انتخابیِ تاجر واقعاً چیدمانِ
#: رندرشده را تغییر می‌دهد.

#: مقادیرِ مجازِ enum بستهٔ تعدادِ ستون به‌ازای هر دستگاه — طبقِ بخشِ ۴
#: مشخصات؛ هیچ عددِ دلخواهی پذیرفته نمی‌شود.
MOBILE_COLUMN_CHOICES = (1, 2)
TABLET_COLUMN_CHOICES = (1, 2, 3)
DESKTOP_COLUMN_CHOICES = (1, 2, 3, 4, 5, 6)

_DEFAULT_MOBILE_COLUMNS = 2
_DEFAULT_TABLET_COLUMNS = 3
_DEFAULT_DESKTOP_COLUMNS = 4


class ResponsiveSettingsError(ValueError):
    """شکلِ خامِ بلوکِ ``responsive`` نامعتبر است — پیامِ فارسیِ
    قابل‌نمایشِ مستقیم به تاجر."""


def _closed_column_choice(raw_value, choices: tuple[int, ...], *, default: int, field_label: str) -> int:
    if raw_value is None:
        return default
    try:
        value = int(raw_value)
    except (TypeError, ValueError):
        raise ResponsiveSettingsError(f"تعدادِ ستونِ «{field_label}» نامعتبر است") from None
    if value not in choices:
        raise ResponsiveSettingsError(f"تعدادِ ستونِ «{field_label}» باید یکی از مقادیرِ مجاز باشد")
    return value


def validate_responsive_settings(raw, *, supports_columns: bool) -> dict:
    """قراردادِ مشترکِ «تنظیماتِ نمایش در دستگاه‌ها» — یک بار نوشته شده و
    توسطِ همه‌یِ ۱۷ نوعِ section (نه فقط ``product_section``) استفاده
    می‌شود (بخشِ ۶ مشخصات: «Use one shared helper where possible»).

    غایب بودنِ کلیدِ ``responsive`` (سکشن‌هایِ از‌قبل‌موجود که هرگز از
    این فرم عبور نکرده‌اند) دقیقاً هم‌ارزِ خروجیِ پیش‌فرضِ این تابع
    است — یعنی «نمایان در همه‌یِ دستگاه‌ها»، رفتارِ فعلیِ بدونِ تغییر.
    کلیدِ ناشناخته بی‌صدا حذف می‌شود (همان قراردادِ
    ``layout_service.validate_header_config``/``validate_footer_config``)."""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ResponsiveSettingsError("تنظیماتِ نمایش در دستگاه‌ها باید یک شیء باشد")

    cleaned = {
        "hide_on_desktop": bool(raw.get("hide_on_desktop", False)),
        "hide_on_tablet": bool(raw.get("hide_on_tablet", False)),
        "hide_on_mobile": bool(raw.get("hide_on_mobile", False)),
    }
    if supports_columns:
        cleaned["desktop_columns"] = _closed_column_choice(
            raw.get("desktop_columns"), DESKTOP_COLUMN_CHOICES, default=_DEFAULT_DESKTOP_COLUMNS, field_label="دسکتاپ",
        )
        cleaned["tablet_columns"] = _closed_column_choice(
            raw.get("tablet_columns"), TABLET_COLUMN_CHOICES, default=_DEFAULT_TABLET_COLUMNS, field_label="تبلت",
        )
        cleaned["mobile_columns"] = _closed_column_choice(
            raw.get("mobile_columns"), MOBILE_COLUMN_CHOICES, default=_DEFAULT_MOBILE_COLUMNS, field_label="موبایل",
        )
    return cleaned


def default_responsive_settings(*, supports_columns: bool) -> dict:
    """پیش‌فرضِ بلوکِ ``responsive`` — دقیقاً معادلِ عبور از
    ``validate_responsive_settings(None, ...)`` (نمایان همه‌جا، ستونِ
    پیش‌فرض)، جدا نوشته شده فقط تا ``default_settings`` نیازی به
    اعتبارسنجیِ یک دیکشنریِ خالی نداشته باشد."""
    return validate_responsive_settings(None, supports_columns=supports_columns)


def _with_responsive(capabilities: frozenset, validate_fn, default_fn):
    """هر جفتِ (validate_settings, default_settings) موجود را با پشتیبانیِ
    بلوکِ ``responsive`` می‌پوشاند — منطقِ خودِ نوع (rich_text/image_text/
    product_section/passthrough) کاملاً دست‌نخورده و بی‌خبر از این پوشش
    باقی می‌ماند؛ کلیدِ ``responsive`` قبل از رسیدن به تابعِ اصلی جدا
    می‌شود و بعد از آن دوباره به نتیجه اضافه می‌شود."""
    supports_columns = "columns" in capabilities

    def wrapped_validate(raw: dict) -> dict:
        if not isinstance(raw, dict):
            # اجازه بده تابعِ اصلیِ همان نوع خطایِ تایپ‌شده‌یِ خودش را
            # برایِ ورودیِ غیر-dict پرتاب کند (مثلاً ProductSectionSettingsError)
            # — این wrapper یک نوعِ خطایِ عمومی‌تر را جایگزینِ آن نمی‌کند.
            return validate_fn(raw)
        responsive_raw = raw.get("responsive")
        base_raw = {k: v for k, v in raw.items() if k != "responsive"}
        cleaned = validate_fn(base_raw)
        cleaned["responsive"] = validate_responsive_settings(responsive_raw, supports_columns=supports_columns)
        return cleaned

    def wrapped_default() -> dict:
        base = default_fn()
        return {**base, "responsive": default_responsive_settings(supports_columns=supports_columns)}

    return wrapped_validate, wrapped_default


#: انواعی که یک بلوکِ «لینک/مقصد» استاندارد (چکپوینتِ استانداردسازیِ لینک)
#: در تنظیماتشان دارند — معادلِ JSON-شکلِ ``apps.content.models.DestinationMixin``
#: برایِ محتوایِ ذخیره‌شده در ``StorefrontSection.settings`` (نه یک ردیفِ
#: مدلِ جدا). عمداً مثلِ the ``columns`` capability یک allowlist صریح
#: است، نه پیش‌فرضِ همه‌ی انواع — چون بعضی انواع (rich_text، trust_features)
#: اصلاً معنایِ «لینکِ سطحِ section» ندارند، و بعضیِ دیگر (hero_banner،
#: single_banner/multi_banner) لینکشان per-slide/per-banner است، نه
#: per-section (نگاه کنید به مدلِ ``HeroSlide``/``PromotionalBanner`` که
#: خودشان از قبل ``DestinationMixin`` واقعی دارند). برایِ ``product_section``
#: این بلوک معنایِ «override دستیِ لینکِ "مشاهده همه"» را دارد؛ برایِ
#: ``image_text`` معنایِ «لینکِ تصویر/دکمه» را دارد.

_DEFAULT_DESTINATION_SETTINGS = {
    "destination_type": "none",
    "destination_id": None,
    "destination_external_url": "",
    "open_in_new_tab": False,
}


class DestinationSettingsError(ValueError):
    """شکلِ خامِ بلوکِ ``destination`` نامعتبر است — پیامِ فارسیِ
    قابل‌نمایشِ مستقیم به تاجر."""


def validate_destination_settings(raw) -> dict:
    """قراردادِ مشترکِ «لینک/مقصد» — معادلِ JSON بلوکِ ``DestinationMixin``
    برایِ تنظیماتِ یک section (نه یک ردیفِ مدلِ جدا). فقط شکل/enum را چک
    می‌کند — مالکیتِ Store برایِ ``destination_id`` (دسته/محصول/برند/کالکشن)
    عمداً اینجا چک نمی‌شود، دقیقاً همان تفکیکِ مسئولیتی که
    ``_validate_product_section_settings`` برایِ ``source_id`` دارد؛ چکِ
    واقعی در ``apps.content.services.resolve_destination_setting`` انجام
    می‌شود.

    غایب بودنِ کلیدِ ``destination`` (سکشن‌هایِ از‌قبل‌موجود که هرگز از این
    فرم عبور نکرده‌اند) دقیقاً هم‌ارزِ «بدون مقصد» است."""
    from apps.content.models import DestinationType, validate_external_url
    from django.core.exceptions import ValidationError as DjangoValidationError

    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise DestinationSettingsError("تنظیماتِ لینک باید یک شیء باشد")

    valid_types = {choice.value for choice in DestinationType}
    dtype = raw.get("destination_type") or "none"
    if dtype not in valid_types:
        raise DestinationSettingsError("نوع مقصدِ انتخاب‌شده نامعتبر است")

    cleaned = dict(_DEFAULT_DESTINATION_SETTINGS)
    cleaned["destination_type"] = dtype
    cleaned["open_in_new_tab"] = bool(raw.get("open_in_new_tab", False))

    if dtype in ("category", "product", "brand", "collection"):
        try:
            destination_id = int(raw.get("destination_id"))
        except (TypeError, ValueError):
            raise DestinationSettingsError("مقصدِ انتخاب‌شده نامعتبر است") from None
        if destination_id <= 0:
            raise DestinationSettingsError("مقصدِ انتخاب‌شده نامعتبر است")
        cleaned["destination_id"] = destination_id
    elif dtype == "external":
        external_url = str(raw.get("destination_external_url", "")).strip()
        try:
            validate_external_url(external_url)
        except DjangoValidationError as exc:
            raise DestinationSettingsError("; ".join(exc.messages)) from exc
        cleaned["destination_external_url"] = external_url

    return cleaned


def default_destination_settings() -> dict:
    return dict(_DEFAULT_DESTINATION_SETTINGS)


#: R4 Task 9 — sections whose Basic schema exposes a typed ``source``
#: (resource_source) field. ``settings_schema.clean_section_schema_patch``
#: already schema-cleans ``source`` into the generic typed shape (see
#: settings_schema.py's ``_clean_field_value``), but that cleaned key would
#: otherwise be silently DROPPED by the legacy validator — no existing
#: wrapper here knows about it. This wrapper is deliberately the
#: INNERMOST one (applied directly to the raw validator, before
#: destination/responsive/motion/card/layout/background/spacing/...) so
#: every outer wrapper's own key-stripping still runs on a dict that
#: already carries only legacy-shaped keys.


def _with_resource_source(section_key: str, capabilities: frozenset, validate_fn, default_fn):
    if "resource_source" not in capabilities:
        return validate_fn, default_fn

    # The existing section-specific error class each wrapped section already
    # raises for an invalid raw settings shape — reused here so an invalid
    # typed ``source`` surfaces through the exact same error contract as
    # every other invalid field on that section (never a new/different
    # exception type the caller has to additionally handle). Looked up
    # lazily (inside the function body, not at module scope) because
    # ``BrandCarouselSettingsError`` is declared further down this file,
    # after this function — this call only ever happens from
    # ``_finalize_registry`` at the bottom of the module, by which point
    # every class below is already defined.
    error_cls = {
        "product_section": ProductSectionSettingsError,
        "brand_carousel": BrandCarouselSettingsError,
        "collection_tiles": CollectionTilesSettingsError,
        "category_grid": CategoryGridSettingsError,
    }[section_key]

    def wrapped_validate(raw: dict) -> dict:
        if not isinstance(raw, dict) or "source" not in raw:
            # No "source" key present — preserve current legacy behaviour
            # exactly (including whatever data_source/source_id/product_ids
            # or brand_ids the raw payload already carries).
            return validate_fn(raw)

        source_raw = raw["source"]
        base_raw = {key: value for key, value in raw.items() if key != "source"}
        try:
            typed_source = resource_source_module.deserialize_resource_source(source_raw)
            legacy_patch = resource_source_module.resource_source_to_legacy_patch(section_key, typed_source)
        except resource_source_module.ResourceSourceError as exc:
            raise error_cls(str(exc)) from exc

        # The typed source is the merchant's INTENT for this patch — it must
        # win over any stale legacy keys still sitting in ``base_raw`` from
        # the section's previous persisted settings.
        merged_raw = {**base_raw, **legacy_patch}
        return validate_fn(merged_raw)

    # default_fn is intentionally NOT wrapped: the default settings shape
    # must remain exactly legacy-shaped (data_source/source_id/product_ids
    # or brand_ids) — it must never begin persisting a "source" key.
    return wrapped_validate, default_fn


def _with_destination(capabilities: frozenset, validate_fn, default_fn):
    """هر جفتِ (validate_settings, default_settings) موجود را با پشتیبانیِ
    بلوکِ ``destination`` می‌پوشاند — فقط برایِ کلیدهایِ
    the ``destination`` capability. دقیقاً همان الگویِ ``_with_responsive``
    بالا: منطقِ خودِ نوع کاملاً دست‌نخورده می‌ماند."""
    if "destination" not in capabilities:
        return validate_fn, default_fn

    def wrapped_validate(raw: dict) -> dict:
        if not isinstance(raw, dict):
            return validate_fn(raw)
        destination_raw = raw.get("destination")
        base_raw = {k: v for k, v in raw.items() if k != "destination"}
        cleaned = validate_fn(base_raw)
        cleaned["destination"] = validate_destination_settings(destination_raw)
        return cleaned

    def wrapped_default() -> dict:
        base = default_fn()
        return {**base, "destination": default_destination_settings()}

    return wrapped_validate, wrapped_default


#: Phase 8 P0-2 — انواعی که واقعاً کارتِ محصول رندر می‌کنند (مستقیم یا از
#: طریقِ ``product_grid.html``) — تنها اینجا بلوکِ ``card`` معنا دارد.
#: عمداً یک allowlist صریح، دقیقاً همان الگویِ بالا (بقیه‌یِ انواع مثلِ
#: rich_text/hero_banner اصلاً کارتِ محصول ندارند).

#: enum بستهٔ نسبتِ تصویرِ کارتِ محصول — طبقِ اصلِ «۴-۵ انتخابِ معنادار
#: به‌جایِ عددِ دلخواهِ CSS» (نه aspect-ratio خام).
IMAGE_RATIO_CHOICES = ("square", "portrait", "landscape")

#: Phase 8 P1 — نحوه‌ی نمایانِ دکمه‌ی «افزودنِ سریع». ``hover_slide``
#: دقیقاً رفتارِ فعلیِ از‌پیش‌موجود است (پیش‌فرض، بدونِ تغییرِ بصری برایِ
#: کارت‌هایِ موجود)؛ ``hover_fade``/``always`` گزینه‌هایِ تازه‌اند.
QUICK_ADD_REVEAL_CHOICES = ("hover_slide", "hover_fade", "always")

#: Generic visual treatment for a product card.  This is intentionally a
#: closed, reusable presentation choice -- never a preset/store-specific
#: renderer selector.  ``standard`` preserves the historical card, while
#: ``compact`` is the denser marketplace treatment used by product-heavy
#: storefronts. ``fashion_sale`` is a reusable apparel/campaign treatment
#: (taller portrait image, prominent discount ribbon, two-line title,
#: compare-price hierarchy) -- any future fashion-leaning Ready Template
#: may adopt it, not just the one that introduces it. ``beauty_retail`` is
#: the equivalent commerce-forward cosmetics/perfume treatment: contained
#: product media plus an always-visible, business-rule-aware bottom action.
CARD_STYLE_CHOICES = (
    "standard", "compact", "minimal", "fashion_sale", "beauty_retail",
    "chocolate_retail", "retail_list", "luxury_dark",
    # A8 presentation-only vocabulary.  Every value is consumed by the one
    # shared product-card partial; none is a renderer or template selector.
    "marketplace_price", "editorial_minimal", "retail_row", "soft_capsule", "beauty_glass",
    "paper_frame", "price_first", "portrait_round", "catalog_index",
    "shipping_label", "shelf_editorial", "technical_spec", "tech_neon",
    "bold_outline",
    # Reference-fidelity vocabulary (templates 51/53): a centred card with a
    # quantity stepper + cart action, and a flat card over a pastel tile.
    "center_stepper", "pastel_flat",
    # V5 six-site vocabulary (templates 54-59): quiet photo-first card with the cart action below, and a bordered plain card.
    "lifestyle_cart", "outline_plain",
    "gallery_pink", "campaign_round", "cocoa_gift",
)

BADGE_TREATMENT_CHOICES = ("none", "sale")

_CARD_TOGGLE_FIELDS = (
    "show_brand", "show_price", "show_badge", "show_wishlist",
    "show_quick_add", "show_rating", "card_border",
)


CARD_PRESENTATION_FIELDS = (
    SettingsField("show_card_subtitle", "نمایش زیرعنوان در کارت کالا", "boolean", "advanced", default=False),
    SettingsField(
        "card_image_frame", "قاب تصویر کالا", "choice", "advanced", default="default",
        choices=(("default", "پیش‌فرض"), ("organic", "نامتقارن")),
    ),
    SettingsField(
        "card_price_placement", "جای قیمت کالا", "choice", "advanced", default="default",
        choices=(("default", "پیش‌فرض"), ("hanging", "برچسب پایین کارت")),
    ),
)


class CardSettingsError(ValueError):
    """شکلِ خامِ بلوکِ ``card`` نامعتبر است — پیامِ فارسیِ قابل‌نمایشِ مستقیم به تاجر."""


def validate_card_settings(raw) -> dict:
    """قراردادِ مشترکِ «نمایشِ کارتِ محصول» — غیابِ کلیدِ ``card`` (سکشن‌هایِ
    از‌قبل‌موجود) دقیقاً هم‌ارزِ همه‌چیز-نمایان/نسبتِ مربعی است — رفتارِ
    فعلیِ بدونِ تغییر، بدونِ Migration."""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise CardSettingsError("تنظیماتِ کارتِ محصول باید یک شیء باشد")

    cleaned = {field: bool(raw.get(field, True)) for field in _CARD_TOGGLE_FIELDS}
    ratio = raw.get("image_ratio")
    cleaned["image_ratio"] = ratio if ratio in IMAGE_RATIO_CHOICES else "square"
    reveal = raw.get("quick_add_reveal")
    cleaned["quick_add_reveal"] = reveal if reveal in QUICK_ADD_REVEAL_CHOICES else "hover_slide"
    style = raw.get("card_style")
    cleaned["card_style"] = style if style in CARD_STYLE_CHOICES else "standard"
    # Optional: hide the quick-view trigger. Written only when explicitly False so the default shape
    # (and every stored section) is unchanged.
    if raw.get("show_quick_view") is False:
        cleaned["show_quick_view"] = False
    return cleaned


def default_card_settings() -> dict:
    return validate_card_settings(None)


def _with_card(capabilities: frozenset, validate_fn, default_fn):
    """هر جفتِ (validate_settings, default_settings) موجود را با پشتیبانیِ
    بلوکِ ``card`` می‌پوشاند — فقط برایِ the ``card`` capability. دقیقاً
    همان الگویِ ``_with_responsive``/``_with_destination``/``_with_motion``."""
    if "card" not in capabilities:
        return validate_fn, default_fn

    def wrapped_validate(raw: dict) -> dict:
        if not isinstance(raw, dict):
            return validate_fn(raw)
        card_raw = raw.get("card")
        base_raw = {k: v for k, v in raw.items() if k != "card"}
        cleaned = validate_fn(base_raw)
        cleaned["card"] = validate_card_settings(card_raw)
        for field in CARD_PRESENTATION_FIELDS:
            value = raw.get(field.key, field.default)
            if field.field_type == "boolean":
                valid = type(value) is bool
            else:
                valid = any(value == key for key, _label in field.choices)
            if not valid:
                raise CardSettingsError(f"مقدار «{field.label}» نامعتبر است.")
            if value == field.default:
                cleaned.pop(field.key, None)
            else:
                cleaned[field.key] = value
        return cleaned

    def wrapped_default() -> dict:
        base = default_fn()
        return {**base, "card": default_card_settings()}

    return wrapped_validate, wrapped_default


#: Phase 1 (معماریِ Universal Block/Data، بخشِ ۹ مشخصات: «Background
#: System» + بخشِ ۱۰.۲: «Custom Color Overrides») — انواعی که یک پس‌زمینه‌یِ
#: مستقل از پالتِ سراسری برایشان معنا دارد. یک allowlist صریح (همان الگویِ
#: بالا)، نه پیش‌فرضِ همه‌ی انواع — عمداً پنج نوعِ context-aware با
#: ``removable=False`` (``product_main``/``product_listing``/``cart_items``/
#: ``cart_summary``/``collection_products`` — محافظت‌شده طبقِ بخشِ ۵۹ مشخصات:
#: «Mandatory Components») و ``announcement_bar`` (نوارِ باریکِ سراسریِ هدر،
#: پس‌زمینه‌یِ مستقل برایش بی‌معناست) کنار گذاشته شده‌اند.

#: همان allowlist برایِ «فاصله‌گذاری» (بخشِ ۸ مشخصات) — دقیقاً همان مجموعه،
#: چون هر دو معنایِ «این section چطور در صفحه جا می‌گیرد» دارند، نه محتوایِ
#: خودِ section.

BACKGROUND_MODE_CHOICES = ("theme", "palette", "palette_pattern", "color", "image", "pattern", "surface")
#: Modes whose fill can optionally extend edge-to-edge behind a section that keeps its content inside the container.
BACKGROUND_BLEED_MODES = ("palette", "palette_pattern", "color", "pattern", "image")
#: Presentation of an ``image`` background (all optional, written only when not the default).
BACKGROUND_IMAGE_FITS = ("cover", "contain")
BACKGROUND_IMAGE_POSITION_X = ("left", "center", "right")
BACKGROUND_IMAGE_POSITION_Y = ("top", "center", "bottom")
BACKGROUND_PALETTE_ROLE_CHOICES = ("tone-1", "tone-2", "tone-3", "tone-4", "tone-5")

#: G2.3 (Defect C) — وقتی مرچنت «رنگ از پالت» را انتخاب می‌کند اما نقشِ
#: پالت (فیلدِ همراه) خالی/ارسال‌نشده است، به‌جایِ «سقوطِ بی‌صدا به theme»
#: (باگِ «هیچ تغییری دیده نمی‌شد») از نقشِ پیش‌فرضِ ``tone-1`` استفاده
#: می‌شود — همان گزینه‌یِ اولِ selectِ UI، و چون به پالتِ سایت گره خورده
#: هرگز خارج از هویتِ رنگیِ فروشگاه دیده نمی‌شود.
#:
#: برایِ «رنگ دلخواه» عمداً هیچ پیش‌فرضِ رنگِ ثابتی گذاشته نمی‌شود: mode
#: حفظ می‌شود ولی رنگ خالی می‌ماند تا مرچنت خودش انتخاب کند (wrapper بدونِ
#: رنگ چیزی رنگ نمی‌زند) — پیش‌فرض‌کردنِ یک هگزِ ثابت می‌توانست یک
#: پس‌زمینه‌ی ناخواسته/خارج از پالت رنگ بزند. ورودیِ **صریحاً نامعتبر**
#: (نقشِ ناشناخته مثل tone-99 یا هگزِ بدشکل) همچنان امن رد/بازگردانده می‌شود.
BACKGROUND_DEFAULT_PALETTE_ROLE = "tone-1"

#: بخشِ ۹ مشخصات: Patternها دارایی‌هایِ قابل‌استفادهٔ مجددِ سیستم‌اند، نه
#: CSS سفارشیِ یک preset.  V3 اولین مجموعهٔ واقعی را اضافه می‌کند؛ رندر از
#: همان data-pattern عمومیِ wrapper استفاده می‌کند و هیچ renderer/preset
#: خاصی از این اسلاگ‌ها خبر ندارد.
PATTERN_REGISTRY: dict[str, str] = {
    # Pattern identity describes geometry only.  Colour remains an independent
    # section setting so the same reusable system pattern works with any
    # palette or per-block colour override.
    "commerce-doodle": "الگوی تجاری خطی",
}

class BackgroundSettingsError(ValueError):
    """شکلِ خامِ بلوکِ ``background`` نامعتبر است — پیامِ فارسیِ قابل‌نمایشِ
    مستقیم به تاجر."""


def validate_background_settings(raw) -> dict:
    """قراردادِ مشترکِ «پس‌زمینه» — بخشِ ۹ مشخصات (رنگ/تصویر/الگو) + بخشِ
    ۱۰.۲ («○ Use Theme Color / ● Custom Color»، اینجا ``mode="theme"`` در
    برابرِ ``mode="color"``). غیابِ کلیدِ ``background`` (sectionهایِ
    از‌قبل‌موجود) دقیقاً هم‌ارزِ ``mode="theme"`` است — رفتارِ فعلی، بدونِ
    تغییر، بدونِ نیاز به Migration دادهٔ JSON.

    Phase 1 correction — تصمیمِ ایمنیِ مستأجر (tenant safety): برایِ
    ``mode="image"`` این تابع یک URL دلخواهِ ذخیره‌شده توسطِ مرچنت را
    قبول/اعتبارسنجی **نمی‌کند**. ذخیره‌ی مستقیمِ یک رشته‌ی URL در تنظیماتِ
    section، مستقل از هرگونه بررسیِ مالکیتِ Store، دقیقاً همان الگویِ
    ناامنی است که این کدبیس همه‌جایِ دیگر آگاهانه رد کرده (نگاه کنید به
    ``source_id``/``destination_id``/``category_ids``/... که همه فقط یک
    شناسه‌ی عدد صحیح ذخیره می‌کنند، نه یک URL خام). به‌جایِ آن، فقط
    ``media_asset_id`` (اشاره‌گر به یک ``apps.content.models.MediaAsset``
    موجود) ذخیره می‌شود — دقیقاً همان قراردادِ «فقط شکل/enum اینجا، مالکیتِ
    Store در لایه‌ی سرویس» که این فایل برایِ بقیه‌ی ارجاعات دارد؛ حلِ
    واقعیِ آن (آیا این ID واقعاً متعلق به همین Store است؟ URLِ نهاییِ
    قابلِ‌رندر چیست؟) در ``apps.content.services.resolve_background_media_url``
    انجام می‌شود — همان محلی که ``resolve_destination_setting`` قبلاً
    همین نقش را برایِ بلوکِ ``destination`` بازی می‌کند. هنوز هیچ
    Media Picker UIای برایِ انتخابِ یک asset موجود ساخته نشده (طبقِ
    محدودیتِ صریحِ کار: بدونِ overbuild) — یعنی این mode امروز از طریقِ
    Builder UI قابلِ‌تنظیم نیست، دقیقاً مثلِ ``mode="pattern"`` (رجیستریِ
    خالی)، اما قرارداد از هم‌اکنون ایمن/آماده است."""
    from django.core.exceptions import ValidationError as DjangoValidationError

    from apps.core.models import validate_hex_color

    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise BackgroundSettingsError("تنظیماتِ پس‌زمینه باید یک شیء باشد")

    mode = raw.get("mode")
    if mode not in BACKGROUND_MODE_CHOICES:
        mode = "theme"

    palette_role = ""
    if mode in ("palette", "palette_pattern"):
        palette_role = str(raw.get("palette_role", "")).strip()
        # G2.3 (Defect C): یک انتخابِ معتبرِ «رنگ از پالت» نباید فقط به این
        # دلیل که فیلدِ همراه (نقشِ پالت) خالی/ارسال‌نشده است بی‌صدا به
        # theme سقوط کند — پیش‌فرضِ tone-1 (همان گزینه‌یِ اولِ selectِ UI)
        # استفاده می‌شود تا انتخابِ مرچنت محترم بماند. اما یک نقشِ
        # **صریحاً نامعتبر** (مثلِ tone-99) همچنان امن رد و به theme
        # بازگردانده می‌شود (ایمنیِ ورودیِ نامعتبر).
        if not palette_role:
            palette_role = BACKGROUND_DEFAULT_PALETTE_ROLE
        elif palette_role not in BACKGROUND_PALETTE_ROLE_CHOICES:
            mode = "theme"
            palette_role = ""

    color = ""
    if mode in ("color", "pattern"):
        color = str(raw.get("color", "")).strip()
        if color:
            try:
                validate_hex_color(color)
            except DjangoValidationError as exc:
                raise BackgroundSettingsError("; ".join(exc.messages)) from exc
        # G2.3 (Defect C): «رنگ دلخواه»یِ معتبر با فیلدِ رنگِ خالی، mode را
        # حفظ می‌کند (نه سقوطِ بی‌صدا به theme — همان باگِ «هیچ تغییری دیده
        # نمی‌شد») ولی رنگ را خالی نگه می‌دارد. wrapper فقط وقتی
        # ``background-color`` می‌نویسد که ``mode == "color" and color`` باشد،
        # پس رنگِ خالی هیچ پس‌زمینه‌ی ناخواسته‌ای (مثلاً یک قرمزِ ثابت) رنگ
        # نمی‌زند — انتخابِ mode به‌خاطر سپرده می‌شود تا مرچنت رنگ را انتخاب
        # کند. رنگِ **بدشکل** همچنان بالاتر ``BackgroundSettingsError`` می‌دهد.

    media_asset_id = None
    if mode == "image":
        raw_id = raw.get("media_asset_id")
        if raw_id is None:
            mode = "theme"  # هیچ asset‌ای انتخاب نشده — چیزی برای نمایش نیست
        else:
            try:
                media_asset_id = int(raw_id)
            except (TypeError, ValueError):
                raise BackgroundSettingsError("رسانه‌ی انتخاب‌شده نامعتبر است") from None
            if media_asset_id <= 0:
                raise BackgroundSettingsError("رسانه‌ی انتخاب‌شده نامعتبر است")

    pattern_slug = ""
    if mode in ("pattern", "palette_pattern"):
        candidate = str(raw.get("pattern_slug", "")).strip()
        # فقط اسلاگ‌هایِ ثبت‌شدهٔ سیستم پذیرفته می‌شوند؛ مقدار ناشناخته مثل
        # سایر enumهای بصری بی‌صدا به theme برمی‌گردد.
        if candidate in PATTERN_REGISTRY:
            pattern_slug = candidate
        elif not candidate:
            # R4-08 — «رنگ + الگو» / «پالت + الگو» بدونِ الگوی انتخاب‌شده: رنگ/پالتی که مرچنت همین الان انتخاب کرده
            # نباید با بازگشتِ بی‌صدا به theme ناپدید شود (همان باگِ «هیچ تغییری دیده نمی‌شد»)؛ بخشی از انتخاب که
            # معنا دارد (رنگ یا پالت) اعمال می‌شود و الگو بعداً با انتخابِ الگو اضافه می‌شود.
            mode = "color" if mode == "pattern" else "palette"
        else:
            mode = "theme"

    cleaned = {
        "mode": mode, "color": color, "media_asset_id": media_asset_id,
        "pattern_slug": pattern_slug, "palette_role": palette_role,
    }
    # Optional presentation (written only when set): the fill spans the whole viewport width while the
    # section's content stays inside the container.
    if raw.get("bleed") is True and mode in BACKGROUND_BLEED_MODES:
        cleaned["bleed"] = True
    if mode == "image":
        # Image presentation lives in the SAME block as the asset (one persistence authority): fit, focal position
        # and an optional colour overlay. Anything left at its default is not stored.
        if raw.get("image_fit") == "contain":
            cleaned["image_fit"] = "contain"
        if raw.get("image_position_x") in ("left", "right"):
            cleaned["image_position_x"] = raw["image_position_x"]
        if raw.get("image_position_y") in ("top", "bottom"):
            cleaned["image_position_y"] = raw["image_position_y"]
        try:
            overlay_opacity = int(raw.get("overlay_opacity") or 0)
        except (TypeError, ValueError):
            raise BackgroundSettingsError("شفافیت پوشش تصویر باید عدد باشد") from None
        overlay_opacity = max(0, min(100, overlay_opacity))
        from .semantic_colors import SemanticColorError, clean_semantic_color

        try:
            overlay_color = clean_semantic_color(raw.get("overlay_color"))
        except SemanticColorError as exc:
            raise BackgroundSettingsError(str(exc)) from exc
        if overlay_color:
            cleaned["overlay_color"] = overlay_color
        if overlay_opacity:
            cleaned["overlay_opacity"] = overlay_opacity
    return cleaned


def default_background_settings() -> dict:
    return {
        "mode": "theme", "color": "", "media_asset_id": None,
        "pattern_slug": "", "palette_role": "",
    }


def _with_background(capabilities: frozenset, validate_fn, default_fn):
    """هر جفتِ (validate_settings, default_settings) موجود را با پشتیبانیِ
    بلوکِ ``background`` می‌پوشاند — فقط برایِ the ``background`` capability.
    دقیقاً همان الگویِ ``_with_card``/``_with_layout`` بالا."""
    if "background" not in capabilities:
        return validate_fn, default_fn

    def wrapped_validate(raw: dict) -> dict:
        if not isinstance(raw, dict):
            return validate_fn(raw)
        background_raw = raw.get("background")
        base_raw = {k: v for k, v in raw.items() if k != "background"}
        cleaned = validate_fn(base_raw)
        cleaned["background"] = validate_background_settings(background_raw)
        return cleaned

    def wrapped_default() -> dict:
        base = default_fn()
        return {**base, "background": default_background_settings()}

    return wrapped_validate, wrapped_default


def _with_design(capabilities: frozenset, validate_fn, default_fn):
    """Wrap a section's validator with the sparse ``design`` block (see ``design_block``).

    Only for sections that declare applicable design properties. The block is never
    materialised by default: it is written only when it holds at least one non-neutral value,
    so sections without it stay byte-identical."""
    applicable = design_block.all_properties_for_capabilities(capabilities)
    if not applicable:
        return validate_fn, default_fn

    def wrapped_validate(raw: dict) -> dict:
        if not isinstance(raw, dict):
            return validate_fn(raw)
        design_raw = raw.get("design")
        base_raw = {k: v for k, v in raw.items() if k != "design"}
        cleaned = validate_fn(base_raw)
        design = design_block.validate_design_settings(design_raw, applicable)
        if design:
            cleaned["design"] = design
        return cleaned

    return wrapped_validate, default_fn


def _with_design_schema_field(capabilities: frozenset, schema):
    """Project the generic ``design`` Inspector field onto an applicable section's schema (idempotent)."""
    applicable = design_block.properties_for_capabilities(capabilities)
    if schema is None or not applicable or schema.get_field("design") is not None:
        return schema
    field = SettingsField(
        "design", "ظاهر و استایل", "design", "advanced", default={}, widget_hint=",".join(applicable),
    )
    return dataclasses.replace(schema, fields=(*schema.fields, field))




def _with_background_schema_field(capabilities: frozenset, schema):
    """Phase 5 Task 4 (remediation R1b) — the R4-Inspector counterpart of
    ``_with_background`` above.

    ``_with_background`` already wraps every the ``background`` capability
    section's ``validate_settings``/``default_settings`` to carry a
    ``background`` block. This projects the matching MERCHANT-FACING control
    onto the section's ``SettingsSchema`` — a single generic ``background``
    ``SettingsField`` (rendered by the one shared ``settings_field.html``
    renderer, saved through the existing ``section.update_settings`` mutation)
    — for EVERY schema-enabled background-aware section, uniformly. This is the
    single canonical source of the field: it is never hand-added to individual
    schema constants, so there is no per-section duplication.

    No-op (returns the schema unchanged) when the section is not
    background-aware or has no schema (``None``) — the 8 context/media-only
    background-aware families have no schema to attach to, a documented,
    out-of-Task-4-scope exception. Idempotent: never appends a second
    ``background`` field if one is somehow already declared."""
    if schema is None or "background" not in capabilities:
        return schema
    if schema.get_field("background") is not None:
        return schema
    background_field = SettingsField(
        "background", "پس‌زمینه این بخش", "background",
        # The fill is the primary design decision of a product band, so it sits in the Basic tab there; every other
        # background-aware section keeps it under Advanced.
        "basic" if "background_primary" in capabilities else "advanced",
        default=default_background_settings(),
        widget_hint="background_picker",
    )
    return dataclasses.replace(schema, fields=(*schema.fields, background_field))


#: بخشِ ۸ مشخصات: «Basic Mode: Small/Normal/Large» + «Advanced Mode: Padding
#: Top/Bottom, Margin Top/Bottom». enum بستهٔ حالتِ ساده — Advanced اختیاری
#: و فقط اگر تاجر صریحاً واردش شود مقدار می‌گیرد (``None`` یعنی «از حالتِ
#: ساده مشتق کن»، تفسیرِ عددیِ دقیق در Phase 2/CSS انجام می‌شود، نه اینجا).
SPACING_SIZE_CHOICES = ("small", "normal", "large")
_SPACING_ADVANCED_FIELDS = ("padding_top", "padding_bottom", "margin_top", "margin_bottom")
_MAX_SPACING_PX = 200


class SpacingSettingsError(ValueError):
    """شکلِ خامِ بلوکِ ``spacing`` نامعتبر است — پیامِ فارسیِ قابل‌نمایشِ
    مستقیم به تاجر."""


def validate_spacing_settings(raw) -> dict:
    """قراردادِ مشترکِ «فاصله‌گذاریِ عمودی» — غیابِ کلیدِ ``spacing``
    (sectionهایِ از‌قبل‌موجود) دقیقاً هم‌ارزِ ``vertical_spacing="normal"``
    و بدونِ override پیشرفته است — رفتارِ فعلی، بدونِ تغییر."""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise SpacingSettingsError("تنظیماتِ فاصله‌گذاری باید یک شیء باشد")

    size = raw.get("vertical_spacing")
    if size not in SPACING_SIZE_CHOICES:
        size = "normal"

    raw_advanced = raw.get("advanced")
    if raw_advanced is not None and not isinstance(raw_advanced, dict):
        raise SpacingSettingsError("تنظیماتِ پیشرفته‌یِ فاصله‌گذاری باید یک شیء باشد")
    raw_advanced = raw_advanced or {}

    advanced = {}
    for field in _SPACING_ADVANCED_FIELDS:
        value = raw_advanced.get(field)
        if value is None:
            advanced[field] = None
            continue
        try:
            int_value = int(value)
        except (TypeError, ValueError):
            raise SpacingSettingsError(f"مقدارِ «{field}» باید عدد باشد") from None
        advanced[field] = max(0, min(_MAX_SPACING_PX, int_value))

    return {"vertical_spacing": size, "advanced": advanced}


def default_spacing_settings() -> dict:
    return {"vertical_spacing": "normal", "advanced": {field: None for field in _SPACING_ADVANCED_FIELDS}}


def _with_spacing(capabilities: frozenset, validate_fn, default_fn):
    """هر جفتِ (validate_settings, default_settings) موجود را با پشتیبانیِ
    بلوکِ ``spacing`` می‌پوشاند — فقط برایِ the ``spacing`` capability.
    دقیقاً همان الگویِ ``_with_background`` بالا."""
    if "spacing" not in capabilities:
        return validate_fn, default_fn

    def wrapped_validate(raw: dict) -> dict:
        if not isinstance(raw, dict):
            return validate_fn(raw)
        spacing_raw = raw.get("spacing")
        base_raw = {k: v for k, v in raw.items() if k != "spacing"}
        cleaned = validate_fn(base_raw)
        cleaned["spacing"] = validate_spacing_settings(spacing_raw)
        return cleaned

    def wrapped_default() -> dict:
        base = default_fn()
        return {**base, "spacing": default_spacing_settings()}

    return wrapped_validate, wrapped_default


#: R4 Task 7 — Phase 1 slice: only ``hero_banner`` gets a local typography
#: override. An explicit allowlist, not a default-for-all-types — the same
#: pattern as the ``destination`` capability/the ``motion`` capability.
#:
#: Task 6 (final-review fix, C1/I1) — every ``product_view``/``card``
#: TEMPORARY-ADAPTER family carrier needs the SAME allowlist membership as
#: hero_banner/brand_carousel/collection_tiles (unioned in via
#: the ``card`` capability, which already includes ``product_section``
#: — listing it again here would be redundant), or its own explicit-local
#: marker (``variant_explicit`` for ``product_section``,
#: ``card_style_explicit`` for every the ``card`` capability member) is
#: silently dropped by ``validate_settings`` on the very next unrelated
#: save — reproduced empirically by the independent Task-6 reviewer for
#: both.
#:
#: Membership here is only half the contract: every member must ALSO have
#: ``preserve_unmanaged=True`` on its ``SettingsSchema`` (all current
#: members do) — that is what lets ``clean_schema_patch`` carry the
#: undeclared ``appearance_overrides`` key into the merged patch the R4
#: mutation path validates; a future member with ``preserve_unmanaged=False``
#: would silently lose its marker on the R4 path before
#: ``_with_appearance_overrides`` below ever ran.


def _with_appearance_overrides(capabilities: frozenset, validate_fn, default_fn):
    """Wraps (validate_settings, default_settings) with support for the
    ``appearance_overrides`` block — ONLY for
    the ``appearance_override`` capability. Required because
    ``settings_schema.clean_section_schema_patch`` already schema-cleans
    ``appearance_overrides`` (see ``_clean_field_value``), but that cleaned
    key would otherwise be silently dropped by
    ``definition.validate_settings`` — no existing wrapper here knows about
    it.

    Deliberately DIFFERENT from every wrapper above: this one never
    materializes a default block. A Hero settings dict with no
    ``appearance_overrides`` key must stay byte-identical to the
    pre-Task-7 shape — sparse inheritance from Global Design is the whole
    point, not "every Hero secretly carries an empty override forever."
    """
    if "appearance_override" not in capabilities:
        return validate_fn, default_fn

    def wrapped_validate(raw: dict) -> dict:
        if not isinstance(raw, dict):
            return validate_fn(raw)
        appearance_overrides_raw = raw.get("appearance_overrides")
        base_raw = {k: v for k, v in raw.items() if k != "appearance_overrides"}
        cleaned = validate_fn(base_raw)
        # Phase 3 (V01) / Task 6 (final-review fix, C1/I1) — carry through
        # every already-present, TRUSTED explicit-local-override marker
        # (``_TRUSTED_APPEARANCE_OVERRIDE_MARKER_KEYS`` — currently
        # ``variant_explicit`` and ``card_style_explicit``). Neither is part
        # of the client-writable ``appearance_overrides`` typography contract
        # (``validate_appearance_overrides`` still rejects them as unknown),
        # so each is extracted here BEFORE that validator runs and
        # re-attached only when the INPUT settings already carried a
        # ``True`` boolean for it. This preserves a marker across an
        # ordinary UNRELATED edit (a merged dict already holding the trusted
        # persisted marker) on BOTH the R4 schema-patch bridge and the
        # legacy validate_settings path, while never letting a client
        # manufacture a marker: a non-boolean or ``False``/absent value is
        # simply not carried, and a historically unmarked section stays
        # unmarked.
        preserved_markers = {}
        if isinstance(appearance_overrides_raw, dict):
            for marker_key in _TRUSTED_APPEARANCE_OVERRIDE_MARKER_KEYS:
                if appearance_overrides_raw.get(marker_key) is True:
                    preserved_markers[marker_key] = True
        if appearance_overrides_raw is not None:
            cleaned_overrides = validate_appearance_overrides(
                {k: v for k, v in appearance_overrides_raw.items()
                 if k not in _TRUSTED_APPEARANCE_OVERRIDE_MARKER_KEYS}
                if isinstance(appearance_overrides_raw, dict)
                else appearance_overrides_raw
            )
            if cleaned_overrides:
                cleaned["appearance_overrides"] = cleaned_overrides
        if preserved_markers:
            overrides = dict(cleaned.get("appearance_overrides") or {})
            overrides.update(preserved_markers)
            cleaned["appearance_overrides"] = overrides
        return cleaned

    # default_fn is intentionally NOT wrapped: the default Hero settings
    # shape must remain exactly what it was before Task 7.
    return wrapped_validate, default_fn


#: Phase 8 P0-5 — انواعی که «عرضِ محتوا» برایشان معنایِ بصریِ روشنی
#: دارد (بلوک‌هایِ تصویری/بنری کاملاً عرض‌گیر) — یک allowlist صریح،
#: دقیقاً همان الگویِ بالا.
#: زیرمجموعه‌ای از بالا که «ارتفاع» هم برایشان معنا دارد — فقط
#: اسلایدرها (ارتفاعِ ثابتِ ``.hero-inner``)؛ برایِ بقیه (image_text/
#: بنرها) ارتفاع یک مفهومِ محتوامحورِ متغیر است، نه یک بلوکِ با
#: ارتفاعِ ثابتِ قابلِ‌تنظیم — نمایشِ این کنترل برایِ آن‌ها گمراه‌کننده
#: بود (دقیقاً همان درسِ the ``columns_visual`` capability در بالا).

CONTENT_WIDTH_CHOICES = ("narrow", "standard", "full")
HEIGHT_CHOICES = ("compact", "standard", "tall")


class LayoutSettingsError(ValueError):
    """شکلِ خامِ بلوکِ ``layout`` نامعتبر است."""


def validate_layout_settings(raw, *, supports_height: bool) -> dict:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise LayoutSettingsError("تنظیماتِ چیدمان باید یک شیء باشد")
    width = raw.get("content_width")
    cleaned = {"content_width": width if width in CONTENT_WIDTH_CHOICES else "standard"}
    if supports_height:
        height = raw.get("height")
        cleaned["height"] = height if height in HEIGHT_CHOICES else "standard"
    return cleaned


def default_layout_settings(*, supports_height: bool) -> dict:
    return validate_layout_settings(None, supports_height=supports_height)


def _with_layout(capabilities: frozenset, validate_fn, default_fn):
    """هر جفتِ (validate_settings, default_settings) موجود را با پشتیبانیِ
    بلوکِ ``layout`` می‌پوشاند — فقط برایِ the ``layout_width`` capability.
    دقیقاً همان الگویِ ``_with_card``/``_with_responsive`` بالا."""
    if "layout_width" not in capabilities:
        return validate_fn, default_fn
    supports_height = "layout_height" in capabilities

    def wrapped_validate(raw: dict) -> dict:
        if not isinstance(raw, dict):
            return validate_fn(raw)
        layout_raw = raw.get("layout")
        base_raw = {k: v for k, v in raw.items() if k != "layout"}
        cleaned = validate_fn(base_raw)
        cleaned["layout"] = validate_layout_settings(layout_raw, supports_height=supports_height)
        return cleaned

    def wrapped_default() -> dict:
        base = default_fn()
        return {**base, "layout": default_layout_settings(supports_height=supports_height)}

    return wrapped_validate, wrapped_default


#: انواعی که یک بلوکِ «حرکت» (Phase 3: کتابخانه‌ی بلوک‌هایِ صفحه‌ی
#: اصلی) دارند — جلوه‌ی ورود/hover که کاملاً config-محور است (CSS در
#: storefront_builder.css)، نه کدِ Renderer/family. عمداً یک allowlist
#: صریح است (مثلِ the ``columns`` capability/the ``destination`` capability
#: بالا)، نه پیش‌فرضِ همه‌ی انواع — بعضی انواع (rich_text/faq/testimonials/
#: quick_links/video_section/trust_features/...) معنایِ بصریِ روشنی برایِ
#: hover/ورودِ متحرک ندارند.

#: enum بستهٔ سبکِ حرکت — ``none`` پیش‌فرض (رفتارِ فعلی، بدونِ تغییر).
MOTION_CHOICES = ("none", "fade", "slide", "subtle_zoom", "hover_lift")


class MotionSettingsError(ValueError):
    """شکلِ خامِ بلوکِ ``motion`` نامعتبر است."""


def validate_motion_settings(raw) -> dict:
    """قراردادِ مشترکِ «حرکت» — سبکِ نامعتبر/غایب بی‌صدا به ``none``
    بازمی‌گردد (نه خطا)، دقیقاً همان تسامحی که ``validate_responsive_settings``
    برایِ کلیدهایِ ناشناخته/غایب دارد."""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise MotionSettingsError("تنظیماتِ حرکت باید یک شیء باشد")
    style = raw.get("style")
    if style not in MOTION_CHOICES:
        style = "none"
    return {"style": style}


def default_motion_settings() -> dict:
    return {"style": "none"}


def _with_motion(capabilities: frozenset, validate_fn, default_fn):
    """هر جفتِ (validate_settings, default_settings) موجود را با پشتیبانیِ
    بلوکِ ``motion`` می‌پوشاند — فقط برایِ کلیدهایِ the ``motion`` capability.
    دقیقاً همان الگویِ ``_with_responsive``/``_with_destination`` بالا."""
    if "motion" not in capabilities:
        return validate_fn, default_fn

    def wrapped_validate(raw: dict) -> dict:
        if not isinstance(raw, dict):
            return validate_fn(raw)
        motion_raw = raw.get("motion")
        base_raw = {k: v for k, v in raw.items() if k != "motion"}
        cleaned = validate_fn(base_raw)
        cleaned["motion"] = validate_motion_settings(motion_raw)
        return cleaned

    def wrapped_default() -> dict:
        base = default_fn()
        return {**base, "motion": default_motion_settings()}

    return wrapped_validate, wrapped_default


#: بازه‌یِ مجازِ فاصله‌یِ خودکارِ اسلایدر (میلی‌ثانیه) — enum بسته نیست
#: (چون یک بازه‌یِ عددیِ معقول است، نه چند گزینه‌یِ مجزا)، اما clamp
#: می‌شود تا هرگز مقدارِ نامعقول (خیلی سریع/خیلی کند) ذخیره نشود.
_SLIDER_MIN_INTERVAL_MS = 2000
_SLIDER_MAX_INTERVAL_MS = 10000
_SLIDER_DEFAULT_INTERVAL_MS = 4500


#: U4 — the closed set of structural variants ``hero_banner`` registers
#: (see ``_BASE_SECTION_REGISTRY["hero_banner"]`` below). Shared here with
#: ``_validate_slider_settings`` because that validator is the ONE place
#: both ``hero_banner`` and ``image_slider`` clean their settings —
#: ``image_slider`` has no ``variants`` registered, so this key is simply
#: inert/unused there, exactly like ``text_position`` already is for any
#: section that doesn't read it. Keeping the key in one shared validator
#: (rather than forking a second near-identical function) is the same
#: reuse choice already made for every other slider-level field.
HERO_STYLE_CHOICES = ("overlay", "split", "beauty_editorial", "chocolate_carousel", "atelier_triptych", "luxury_showcase", "poster_wide", "clean_slider", "duo_carousel", "split_open")

#: Phase 5 Task 5 (STRANS) — the CLOSED enum of between-slide transition styles
#: for the shared hero/image slider. ``cut`` is the historical, byte-identical
#: hard-cut behavior (an existing store with no explicit ``transition`` keeps
#: rendering exactly as before). ``fade``/``slide`` are the only added motion
#: styles — never a free-text animation value, never arbitrary CSS/JS. A
#: transition style is orthogonal to ``hero_style`` (which is structural layout,
#: not motion). ``prefers-reduced-motion: reduce`` collapses fade/slide to an
#: effectively instant cut at the CSS layer without changing slide state.
SLIDER_TRANSITION_CHOICES = ("cut", "fade", "slide")


#: Desktop width:height of the ``clean_slider`` canvas ("" = the historical 2.18:1).
HERO_SLIDER_RATIOS = ("", "1.33", "1.78", "2.18", "2.5", "2.76", "3.2", "4")
#: Phone width:height of the same canvas ("" = the historical 0.64:1 portrait). Independent of the desktop ratio.
HERO_SLIDER_RATIOS_MOBILE = ("", "0.64", "1.0", "1.15", "1.33", "1.78", "2.18")


def _validate_slider_settings(raw: dict) -> dict:
    """قراردادِ تنظیماتِ سطحِ اسلایدر (نه تک‌تکِ اسلایدها — آن‌ها روی خودِ
    ``HeroSlide`` ذخیره می‌شوند) — برایِ ``hero_banner``/``image_slider``.
    اسلایدهایِ خودِ section از طریقِ ``HeroSlide.section`` (نه اینجا)
    مدیریت می‌شوند؛ این فقط رفتارِ نمایشِ اسلایدر را کنترل می‌کند."""
    if not isinstance(raw, dict):
        raise ValueError("تنظیمات باید یک شیء JSON باشد")

    autoplay = raw.get("autoplay", True)
    if not isinstance(autoplay, bool):
        autoplay = bool(autoplay)

    try:
        interval_ms = int(raw.get("interval_ms", _SLIDER_DEFAULT_INTERVAL_MS))
    except (TypeError, ValueError):
        interval_ms = _SLIDER_DEFAULT_INTERVAL_MS
    interval_ms = max(_SLIDER_MIN_INTERVAL_MS, min(_SLIDER_MAX_INTERVAL_MS, interval_ms))

    show_arrows = raw.get("show_arrows", True)
    if not isinstance(show_arrows, bool):
        show_arrows = bool(show_arrows)

    show_dots = raw.get("show_dots", True)
    if not isinstance(show_dots, bool):
        show_dots = bool(show_dots)

    loop = raw.get("loop", True)
    if not isinstance(loop, bool):
        loop = bool(loop)

    text_position = raw.get("text_position", "end")
    if text_position not in {"start", "center", "end"}:
        text_position = "end"

    # U4 — ``hero_style`` selects the registered structural variant
    # (``overlay``/``split``/``beauty_editorial``, see ``HERO_STYLE_CHOICES``). Coerced here
    # (not left to the generic ``variant_contract`` safety net alone) so an
    # unrecognized/legacy value never round-trips back into storage —
    # exactly the same discipline ``display_mode`` already gets in
    # ``_validate_category_grid_settings``.
    hero_style = raw.get("hero_style", "overlay")
    if hero_style not in HERO_STYLE_CHOICES:
        hero_style = "overlay"

    # Phase 5 Task 5 (STRANS) — between-slide transition style. Same closed-enum
    # coercion discipline as ``hero_style``/``text_position``: an unknown/legacy/
    # non-string value never round-trips into storage and falls back to the
    # historical ``cut`` (hard cut), so existing stores are byte-identical.
    transition = raw.get("transition", "cut")
    if transition not in SLIDER_TRANSITION_CHOICES:
        transition = "cut"

    cleaned = {
        "autoplay": autoplay, "interval_ms": interval_ms,
        "show_arrows": show_arrows, "show_dots": show_dots, "loop": loop,
        "text_position": text_position, "hero_style": hero_style,
        "transition": transition,
    }
    # V5 six-site kit: desktop picture proportion of the clean slider. Sparse — written only when it differs from the default.
    if str(raw.get("slider_ratio", "")) in HERO_SLIDER_RATIOS[1:]:
        cleaned["slider_ratio"] = str(raw["slider_ratio"])
    if str(raw.get("slider_ratio_mobile", "")) in HERO_SLIDER_RATIOS_MOBILE[1:]:
        cleaned["slider_ratio_mobile"] = str(raw["slider_ratio_mobile"])
    # Edge-to-edge slider: spans the whole canvas (small side gutter) and sits flush against the block above it.
    if raw.get("slider_height_mode") == "tall":
        cleaned["slider_height_mode"] = "tall"
    if raw.get("slider_width") == "full":
        cleaned["slider_width"] = "full"
    # Two-column hero variants (split / split_open): which side the picture sits on and how the two columns share the width.
    # Sparse — written only when different from the historical default (picture at the end, equal columns).
    if raw.get("image_side") == "start":
        cleaned["image_side"] = "start"
    if raw.get("split_ratio") in ("text_wide", "image_wide"):
        cleaned["split_ratio"] = raw["split_ratio"]
    return cleaned


def default_slider_settings() -> dict:
    return {
        "autoplay": True, "interval_ms": _SLIDER_DEFAULT_INTERVAL_MS,
        "show_arrows": True, "show_dots": True, "loop": True,
        # ``end`` preserves the historical overlay side for existing stores.
        "text_position": "end",
        # ``overlay`` is the historical, only-ever-rendered hero treatment —
        # an existing store with no ``hero_style`` written keeps rendering
        # byte-identically via this default.
        "hero_style": "overlay",
        # ``cut`` = the historical hard-cut behavior (Task 5 STRANS).
        "transition": "cut",
    }


#: R4 Task 4 — declarative counterpart of ``_validate_slider_settings``
#: for ``hero_banner`` only (Phase 0 scope; NOT attached to
#: ``image_slider``, which shares the same legacy validator but has no
#: registered ``variants``). Only the existing high-level slider keys —
#: no wrapper block (responsive/motion/layout/background/spacing) is
#: schema-declared here; those keep surviving via
#: ``SettingsSchema.preserve_unmanaged=True`` and the legacy validator's
#: own post-validation, exactly as the architecture spec requires.
HERO_BANNER_SCHEMA = SettingsSchema(fields=(
    SettingsField(
        "hero_style", "مدل نمایش", "choice", "basic",
        default="overlay",
        choices=tuple((x, x) for x in HERO_STYLE_CHOICES),
    ),
    SettingsField(
        "autoplay", "پخش خودکار", "boolean", "basic",
        default=True,
    ),
    SettingsField(
        "interval_ms", "فاصله اسلاید", "integer", "advanced",
        default=_SLIDER_DEFAULT_INTERVAL_MS,
        min_value=_SLIDER_MIN_INTERVAL_MS,
        max_value=_SLIDER_MAX_INTERVAL_MS,
    ),
    SettingsField(
        "show_arrows", "نمایش فلش‌ها", "boolean", "advanced",
        default=True,
    ),
    SettingsField(
        "show_dots", "نمایش نقاط", "boolean", "advanced",
        default=True,
    ),
    SettingsField(
        "loop", "تکرار", "boolean", "advanced",
        default=True,
    ),
    SettingsField(
        "text_position", "جای متن", "choice", "advanced",
        default="end",
        choices=(("start", "ابتدا"), ("center", "وسط"), ("end", "انتها")),
    ),
    # Phase 5 Task 5 (STRANS) — between-slide transition style (closed enum).
    SettingsField(
        "transition", "جلوه‌ی جابه‌جایی اسلاید", "choice", "advanced",
        default="cut",
        choices=(("cut", "بدون جلوه (برش)"), ("fade", "محو تدریجی"), ("slide", "لغزش")),
    ),
    SettingsField(
        "slider_ratio", "نسبت تصویر اسلایدر (دسکتاپ)", "choice", "advanced", default="",
        choices=(("", "پیش‌فرض (۲٫۱۸ به ۱)"), ("1.33", "۴ به ۳"), ("1.78", "۱۶ به ۹"), ("2.18", "۲٫۱۸ به ۱"),
                 ("2.5", "۲٫۵ به ۱"), ("2.76", "۲٫۷۶ به ۱"), ("3.2", "۳٫۲ به ۱"), ("4", "۴ به ۱")),
        visible_when=(("hero_style", ("clean_slider",)),),
    ),
    SettingsField(
        "slider_ratio_mobile", "نسبت تصویر اسلایدر (موبایل)", "choice", "advanced", default="",
        choices=(("", "پیش‌فرض (عمودی ۰٫۶۴ به ۱)"), ("0.64", "عمودی ۰٫۶۴ به ۱"), ("1.0", "مربع"), ("1.15", "۱٫۱۵ به ۱"), ("1.33", "۴ به ۳"),
                 ("1.78", "۱۶ به ۹"), ("2.18", "۲٫۱۸ به ۱")),
        visible_when=(("hero_style", ("clean_slider",)),),
    ),
    SettingsField(
        "slider_height_mode", "ارتفاع اسلایدر", "choice", "advanced", default="",
        choices=(("", "بر پایهٔ نسبت تصویر"), ("tall", "بوم بلند در دسکتاپ و تبلت")),
        visible_when=(("hero_style", ("clean_slider",)),),
    ),
    SettingsField(
        "slider_width", "عرض اسلایدر", "choice", "advanced", default="",
        choices=(("", "هم‌عرض محتوای صفحه"), ("full", "تمام‌عرض و چسبیده به بخش بالا")),
        visible_when=(("hero_style", ("clean_slider",)),),
    ),
    SettingsField(
        "image_side", "جای تصویر", "choice", "advanced", default="",
        choices=(("", "انتهای ردیف (پیش‌فرض)"), ("start", "ابتدای ردیف")),
        visible_when=(("hero_style", ("split", "split_open")),),
    ),
    SettingsField(
        "split_ratio", "سهم متن و تصویر از عرض", "choice", "advanced", default="",
        choices=(("", "مساوی"), ("text_wide", "متن پهن‌تر"), ("image_wide", "تصویر پهن‌تر")),
        visible_when=(("hero_style", ("split", "split_open")),),
    ),
    SettingsField(
        "appearance_overrides", "تایپوگرافی این بخش", "appearance_override", "advanced",
        default={},
        widget_hint="typography_override",
    ),
    # Phase 5 Task 4B/4-remediation: the generic ``background`` picker field is
    # NOT hand-added here. It is projected CANONICALLY onto every schema-enabled
    # BACKGROUND_AWARE section by ``_with_background_schema_field`` in
    # ``_finalize_registry`` (mirroring the ``_with_background`` validator
    # wrapper), so there is exactly one source of the field, applied uniformly —
    # no per-section duplication.
))


#: R4 Task 6 — same declarative counterpart for ``image_slider``, which
#: shares ``_validate_slider_settings``/``default_slider_settings`` with
#: ``hero_banner`` but has no registered variants, so ``hero_style`` is
#: deliberately omitted here (that field only has a rendered control on
#: ``hero_banner``'s settings form). The validator still always returns a
#: ``hero_style`` key for ``image_slider`` too — that key simply survives
#: as an unmanaged, unused value, exactly as it already does today.
#: ``appearance_overrides`` is ALSO deliberately omitted — Task 7 exposed
#: that Inspector field on ``hero_banner`` only (see
#: ``HeroSchemaFieldTests`` in ``test_r4_appearance_overrides.py``, which
#: explicitly asserts ``image_slider`` does not get it); the underlying
#: ``_with_appearance_overrides`` wrapper still applies to every section's
#: legacy validator regardless, so this omission only affects Inspector
#: field exposure, not the actual override capability.
IMAGE_SLIDER_SCHEMA = SettingsSchema(fields=(
    SettingsField(
        "autoplay", "پخش خودکار", "boolean", "basic",
        default=True,
    ),
    SettingsField(
        "interval_ms", "فاصله اسلاید", "integer", "advanced",
        default=_SLIDER_DEFAULT_INTERVAL_MS,
        min_value=_SLIDER_MIN_INTERVAL_MS,
        max_value=_SLIDER_MAX_INTERVAL_MS,
    ),
    SettingsField(
        "show_arrows", "نمایش فلش‌ها", "boolean", "advanced",
        default=True,
    ),
    SettingsField(
        "show_dots", "نمایش نقاط", "boolean", "advanced",
        default=True,
    ),
    SettingsField(
        "loop", "تکرار", "boolean", "advanced",
        default=True,
    ),
    SettingsField(
        "text_position", "جای متن", "choice", "advanced",
        default="end",
        choices=(("start", "ابتدا"), ("center", "وسط"), ("end", "انتها")),
    ),
    # Phase 5 Task 5 (STRANS) — same closed-enum transition field as hero_banner.
    SettingsField(
        "transition", "جلوه‌ی جابه‌جایی اسلاید", "choice", "advanced",
        default="cut",
        choices=(("cut", "بدون جلوه (برش)"), ("fade", "محو تدریجی"), ("slide", "لغزش")),
    ),
))


class CategoryGridSettingsError(ValueError):
    """شکلِ خامِ تنظیماتِ «گرید دسته‌بندی» نامعتبر است (فقط شکل/enum —
    مالکیتِ Storeِ ``category_ids`` در خودِ ``render_service`` چک می‌شود،
    چون یک کوئریِ QuerySet ساده است، نه سرویسِ جداگانه)."""


_MAX_CATEGORY_GRID_IDS = 12
_MAX_SECTION_TITLE_LENGTH = 60
#: ``fashion_flat`` (site-target-overhaul Part 2B, ibolak reference) — a
#: compact flat rail (small image, short label, no card chrome) distinct
#: from ``image_strip``'s own CSS (which ``dense_marketplace`` already
#: uses) so that template's rendering stays completely untouched.
CATEGORY_GRID_DISPLAY_MODES = ("grid", "carousel", "circular", "image_strip", "fashion_flat", "fashion_mosaic", "beauty_icons", "chocolate_story", "chocolate_badges", "atelier_mosaic", "luxury_shortcuts", "pastel_tiles", "grey_circles", "icon_tiles", "gradient_tiles", "label_tiles", "icon_rail", "ring_circles", "photo_cards")


DECORATIVE_HEADING_FIELDS = (
    SettingsField(
        "heading_style", "سبک عنوان", "choice", "advanced", default="default",
        choices=(("default", "پیش‌فرض"), ("decorative", "تزئینی با زیرعنوان")),
    ),
    SettingsField(
        "heading_caption", "زیرعنوان دوم", "text", "advanced", default="", max_length=120,
        visible_when=(("heading_style", ("decorative",)),),
    ),
)


def _clean_decorative_heading(raw: dict) -> dict:
    settings = {"heading_style": "decorative"} if raw.get("heading_style") == "decorative" else {}
    caption = raw.get("heading_caption")
    if isinstance(caption, str) and caption.strip():
        settings["heading_caption"] = caption.strip()[:120]
    return settings


def _validate_category_grid_settings(raw: dict) -> dict:
    """چکپوینتِ ۱۱: ``category_grid`` از یک بلوکِ سراسریِ ثابت (۳+۱ دسته‌ی
    اولِ فروشگاه) به یک section واقعاً per-instance ارتقا یافت —
    ``category_ids`` خالی یعنی «هنوز مرچنت انتخاب نکرده»، که در
    ``render_service`` دقیقاً همان رفتارِ قبل از این چکپوینت (auto-pick
    از دسته‌های فعالِ سطحِ اول) را بازتولید می‌کند — سازگاریِ کامل با
    گذشته."""
    if not isinstance(raw, dict):
        raise CategoryGridSettingsError("تنظیمات باید یک شیء JSON باشد")

    title = str(raw.get("title", "")).strip()[:_MAX_SECTION_TITLE_LENGTH]
    display_mode = raw.get("display_mode")
    if display_mode not in CATEGORY_GRID_DISPLAY_MODES:
        display_mode = "grid"
    category_ids = _clean_positive_int_list(
        raw.get("category_ids", []), max_len=_MAX_CATEGORY_GRID_IDS,
        error_cls=CategoryGridSettingsError, error_message="شناسه‌ی دسته‌بندی نامعتبر است",
    )
    try:
        item_limit = int(raw.get("item_limit", 12))
    except (TypeError, ValueError):
        raise CategoryGridSettingsError("تعداد دسته‌بندی باید عدد باشد") from None
    item_limit = max(2, min(12, item_limit))
    cleaned = {"title": title, "display_mode": display_mode, "category_ids": category_ids, "item_limit": item_limit}
    # Optional presentation (written only when set): reserve this many visible positions; positions without a
    # category render as neutral empty slots (never an invented category).
    try:
        min_slots = int(raw.get("min_slots", 0))
    except (TypeError, ValueError):
        min_slots = 0
    if min_slots > 0:
        cleaned["min_slots"] = max(2, min(12, min_slots))
    # Optional auto-pick order (written only when not the historical default): which eligible categories fill
    # the grid when the merchant has not picked any by hand — see services.category_selection.
    if raw.get("category_source") in CATEGORY_SOURCE_MODES[1:]:
        cleaned["category_source"] = raw["category_source"]
    if raw.get("photo_label_placement") == "overlap":
        cleaned["photo_label_placement"] = "overlap"
    if raw.get("photo_frame") == "organic":
        cleaned["photo_frame"] = "organic"
    tile_visual_mode = raw.get("tile_visual_mode")
    if tile_visual_mode in ("image", "icon"):
        cleaned["tile_visual_mode"] = tile_visual_mode
    cleaned.update(_clean_decorative_heading(raw))
    return cleaned


def default_category_grid_settings() -> dict:
    return {"title": "", "display_mode": "grid", "category_ids": [], "item_limit": 12}


#: Task 6 — the declarative Inspector-facing schema for "گرید دسته‌بندی".
#: Exactly analogous to COLLECTION_TILES_SCHEMA: ``category_ids`` is NOT
#: schema-registered directly — it is a compatibility persistence detail
#: hidden behind the typed ``source`` field (see ``_with_resource_source``
#: below, now covering ``category_grid`` too). ``display_mode`` is the
#: variant marker (all 11 CATEGORY_GRID_DISPLAY_MODES, matching the
#: registered ``variants=`` tuple below verbatim — no narrowing).
CATEGORY_GRID_SCHEMA = SettingsSchema(fields=(
    SettingsField("title", "عنوان بخش", "text", "basic", default="", max_length=_MAX_SECTION_TITLE_LENGTH),
    *DECORATIVE_HEADING_FIELDS,
    SettingsField(
        "source", "منبع دسته‌بندی‌ها", "resource_source", "basic",
        default=resource_source_module.serialize_resource_source(
            resource_source_module.ResourceSource(kind="category", mode="auto", auto_rule="all_active"),
        ),
    ),
    SettingsField(
        "display_mode", "نوع نمایش", "choice", "basic", default="grid",
        choices=tuple((x, x) for x in CATEGORY_GRID_DISPLAY_MODES),
    ),
    SettingsField(
        "tile_visual_mode", "ظاهر کارت دسته‌بندی", "choice", "basic", default="image",
        choices=(
            ("image", "نمایش تصویر دسته‌بندی (با جایگزین آیکون)"),
            ("icon", "فقط آیکون و پس‌زمینه رنگی"),
        ),
        visible_when=(("display_mode", ("grid", "carousel")),),
    ),
    SettingsField(
        "photo_label_placement", "جای نام دسته در کارت تصویری", "choice", "advanced", default="below",
        choices=(("below", "زیر تصویر"), ("overlap", "روی لبهٔ پایین تصویر")),
        visible_when=(("display_mode", ("photo_cards",)),),
    ),
    SettingsField(
        "photo_frame", "قاب تصویر دسته", "choice", "advanced", default="default",
        choices=(("default", "پیش‌فرض"), ("organic", "نامتقارن")),
        visible_when=(("display_mode", ("photo_cards",)),),
    ),
    SettingsField(
        "item_limit", "حداکثر تعداد", "integer", "advanced",
        default=12, min_value=2, max_value=12,
    ),
    SettingsField(
        "min_slots", "حداقل جایگاه‌های نمایشی", "integer", "advanced",
        default=0, min_value=0, max_value=12,
    ),
    SettingsField(
        "category_source", "ترتیب انتخاب خودکار دسته‌ها", "choice", "advanced", default="top_level",
        choices=(
            ("top_level", "فقط دسته‌های سطح اول"),
            ("top_then_descendants", "ابتدا سطح اول، سپس زیردسته‌ها"),
            ("all", "همه دسته‌ها به ترتیب درختی"),
            ("leaf", "فقط دسته‌های نهایی (بدون زیردسته)"),
            ("subcategories", "زیردسته‌های اولین دسته"),
        ),
    ),
))


#: Phase 3 (Universal Storefront — V5 Golden Homepage) — ``trust_features``
#: تا پیش از این چکپوینت یک بلوکِ کاملاً ثابتِ ۴ آیتمی بود (هیچ کلیدی از
#: ``settings`` خوانده نمی‌شد)، پس واقعاً «تنظیم‌پذیر» نبود — یک شکافِ
#: واقعی نسبت به الزامِ «تعدادِ متغیرِ آیتم، متنِ دلخواه» که V5 نیاز دارد.
#: ``items`` خالی (پیش‌فرض) دقیقاً همان ۴ آیتمِ ثابتِ قبلی را در تمپلیت
#: بدونِ تغییر بازتولید می‌کند — سازگاریِ کامل با گذشته برایِ فروشگاه‌هایی
#: که هنوز شخصی‌سازی نکرده‌اند.
_MAX_TRUST_FEATURE_ITEMS = 6
_MAX_TRUST_FEATURE_ICON_LENGTH = 8
_MAX_TRUST_FEATURE_TEXT_LENGTH = 40


class TrustFeaturesSettingsError(ValueError):
    """شکلِ خامِ تنظیماتِ ردیفِ اعتماد نامعتبر است — پیامِ فارسیِ قابل‌نمایشِ مستقیم به تاجر."""


def _validate_trust_feature_item(raw) -> dict:
    if not isinstance(raw, dict):
        raise TrustFeaturesSettingsError("هر آیتمِ ردیفِ اعتماد باید یک شیء باشد")
    title = str(raw.get("title", "")).strip()[:_MAX_TRUST_FEATURE_TEXT_LENGTH]
    if not title:
        raise TrustFeaturesSettingsError("عنوانِ آیتمِ ردیفِ اعتماد نمی‌تواند خالی باشد")
    claim = str(raw.get("claim", "") or "").strip()
    if claim not in {"", "payment", "shipping", "pickup"}:
        claim = ""
    verified = raw.get("verified") is True or str(raw.get("verified", "")).lower() in ("true", "1", "on")
    cleaned = {
        "icon": str(raw.get("icon", "")).strip()[:_MAX_TRUST_FEATURE_ICON_LENGTH],
        "title": title,
        "subtitle": str(raw.get("subtitle", "")).strip()[:_MAX_TRUST_FEATURE_TEXT_LENGTH],
    }
    # FOLLOWUP-10: only persisted when set, so legacy items keep their exact stored shape.
    if claim:
        cleaned["claim"] = claim
    if verified:
        cleaned["verified"] = True
    return cleaned


def validate_trust_features_settings(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise TrustFeaturesSettingsError("تنظیمات باید یک شیء JSON باشد")
    raw_items = raw.get("items", [])
    if not isinstance(raw_items, list):
        raise TrustFeaturesSettingsError("فهرستِ آیتم‌ها نامعتبر است")
    items = [_validate_trust_feature_item(item) for item in raw_items[:_MAX_TRUST_FEATURE_ITEMS]]
    return {"items": items}


def default_trust_features_settings() -> dict:
    return {"items": []}


#: R4 Task 6 (Group D) — the first real user of the new ``repeater`` field
#: type. Only shape/length cleaning happens at this layer (icon/title/
#: subtitle max lengths, item-count cap) — the legacy validator above
#: stays the sole authority for the "title required" business rule (an
#: item with a blank title is accepted by the schema but still rejected
#: by ``validate_trust_features_settings`` afterward, exactly as today).
TRUST_FEATURES_SCHEMA = SettingsSchema(fields=(
    SettingsField(
        "items", "ردیف‌های اعتماد", "repeater", "basic",
        default=[],
        min_value=0, max_value=_MAX_TRUST_FEATURE_ITEMS,
        repeater_item_fields=(
            SettingsField("icon", "آیکون", "text", "basic", default="", max_length=_MAX_TRUST_FEATURE_ICON_LENGTH),
            SettingsField("title", "عنوان", "text", "basic", default="", max_length=_MAX_TRUST_FEATURE_TEXT_LENGTH),
            SettingsField("subtitle", "زیرعنوان", "text", "basic", default="", max_length=_MAX_TRUST_FEATURE_TEXT_LENGTH),
            # FOLLOWUP-10: ادعای عملیاتی به وضعیتِ واقعیِ فروشگاه گره می‌خورد؛ ادعای دیگر فقط با «تأیید فروشنده» عمومی می‌شود.
            SettingsField(
                "claim", "نوع ادعا (برای نمایش فقط وقتی فعال است)", "choice", "basic", default="",
                choices=(
                    ("", "خودکار از روی عنوان / متن آزاد"),
                    ("payment", "پرداخت (درگاه فعال لازم است)"),
                    ("shipping", "ارسال (روش ارسال فعال لازم است)"),
                    ("pickup", "تحویل حضوری (روش تحویل حضوری فعال لازم است)"),
                ),
            ),
            SettingsField("verified", "تأیید می‌کنم این ادعا درست است (برای ادعاهای غیرعملیاتی)", "boolean", "basic", default=False),
        ),
    ),
))


#: Phase 3 (Universal Storefront — V5 Golden Homepage) — ``amazing_offers``
#: تا پیش از این چکپوینت همیشه دقیقاً یک محصول نمایش می‌داد (تنظیمات اصلاً
#: خوانده نمی‌شد) — «Product Spotlight» یِ V5 چند پیشنهادِ هم‌زمان لازم دارد.
#: ``item_limit`` پیش‌فرضش ۱ است تا رفتارِ فروشگاه‌هایی که پیش از این
#: چکپوینت این بخش را بدونِ تنظیمِ خاصی افزوده‌اند، دقیقاً بدونِ تغییر
#: بماند — فقط با تنظیمِ صریح (مثلِ Preset ی V5) عدد بزرگ‌تر می‌شود.
_MIN_AMAZING_OFFER_ITEMS = 1
_MAX_AMAZING_OFFER_ITEMS = 4
_DEFAULT_AMAZING_OFFER_ITEMS = 1
_MIN_AMAZING_OFFER_HOURS = 1
_MAX_AMAZING_OFFER_HOURS = 168
_DEFAULT_AMAZING_OFFER_HOURS = 8


class AmazingOffersSettingsError(ValueError):
    """شکلِ خامِ تنظیماتِ «پیشنهادهای شگفت‌انگیز» نامعتبر است — پیامِ فارسیِ قابل‌نمایشِ مستقیم به تاجر."""


def validate_amazing_offers_settings(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise AmazingOffersSettingsError("تنظیمات باید یک شیء JSON باشد")
    try:
        item_limit = int(raw.get("item_limit", _DEFAULT_AMAZING_OFFER_ITEMS))
    except (TypeError, ValueError):
        raise AmazingOffersSettingsError("تعدادِ پیشنهادها باید عدد باشد") from None
    item_limit = max(_MIN_AMAZING_OFFER_ITEMS, min(_MAX_AMAZING_OFFER_ITEMS, item_limit))
    try:
        deadline_hours = int(raw.get("deadline_hours", _DEFAULT_AMAZING_OFFER_HOURS))
    except (TypeError, ValueError):
        raise AmazingOffersSettingsError("مدتِ زمان‌شمار باید عدد باشد") from None
    deadline_hours = max(_MIN_AMAZING_OFFER_HOURS, min(_MAX_AMAZING_OFFER_HOURS, deadline_hours))
    title = str(raw.get("title", "")).strip()[:_MAX_SECTION_TITLE_LENGTH]
    return {"item_limit": item_limit, "deadline_hours": deadline_hours, "title": title}


def default_amazing_offers_settings() -> dict:
    return {"item_limit": _DEFAULT_AMAZING_OFFER_ITEMS, "deadline_hours": _DEFAULT_AMAZING_OFFER_HOURS, "title": ""}


#: R4 Task 6 (Group D) — declarative counterpart of
#: ``validate_amazing_offers_settings``.
AMAZING_OFFERS_SCHEMA = SettingsSchema(fields=(
    SettingsField("title", "عنوان بخش", "text", "basic", default="", max_length=_MAX_SECTION_TITLE_LENGTH),
    SettingsField(
        "item_limit", "حداکثر تعداد پیشنهاد", "integer", "basic",
        default=_DEFAULT_AMAZING_OFFER_ITEMS,
        min_value=_MIN_AMAZING_OFFER_ITEMS, max_value=_MAX_AMAZING_OFFER_ITEMS,
    ),
    SettingsField(
        "deadline_hours", "مدت پیش‌فرض کمپین (ساعت)", "integer", "advanced",
        default=_DEFAULT_AMAZING_OFFER_HOURS,
        min_value=_MIN_AMAZING_OFFER_HOURS, max_value=_MAX_AMAZING_OFFER_HOURS,
    ),
))


#: Phase 3 (Universal Storefront — V5 Golden Homepage) — بلوکِ کاملاً
#: جدید «مطالب وبلاگ» (طبقِ نقشه‌ی V5→Universal Block، ردیفِ «Blog»: نه
#: هیچ بلوکِ موجودی این نقش را پوشش می‌دهد، نه توجیهی برایِ بیش‌سازی
#: هست — طبقِ الزامِ صریحِ کار «keep simple, do not overbuild»).
#: مطلب جدید مالک یک Store است؛ مطالب قدیمیِ عمداً سراسری (store=NULL)
#: برای سازگاری محفوظ می‌مانند. کوئری مشترک با صفحهٔ مجله از
#: ``apps.blog.services.published_posts_for_store`` می‌آید؛ لینک واقعی از ``apps.blog``
#: و پوسته‌ی یکپارچه‌ی عمومی می‌آید.
_MIN_BLOG_POST_ITEMS = 3
_MAX_BLOG_POST_ITEMS = 6
_DEFAULT_BLOG_POST_ITEMS = 5


class BlogPostsSettingsError(ValueError):
    """شکلِ خامِ تنظیماتِ «مطالبِ وبلاگ» نامعتبر است — پیامِ فارسیِ قابل‌نمایشِ مستقیم به تاجر."""


def validate_blog_posts_settings(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise BlogPostsSettingsError("تنظیمات باید یک شیء JSON باشد")
    try:
        item_limit = int(raw.get("item_limit", _DEFAULT_BLOG_POST_ITEMS))
    except (TypeError, ValueError):
        raise BlogPostsSettingsError("تعدادِ مطالب باید عدد باشد") from None
    item_limit = max(_MIN_BLOG_POST_ITEMS, min(_MAX_BLOG_POST_ITEMS, item_limit))
    title = str(raw.get("title", "")).strip()[:_MAX_SECTION_TITLE_LENGTH]
    cleaned = {"item_limit": item_limit, "title": title}
    # Optional: reserve this many visible card positions in the panel presentation (empty positions stay neutral).
    try:
        min_slots = int(raw.get("min_slots", 0))
    except (TypeError, ValueError):
        min_slots = 0
    if min_slots > 0:
        cleaned["min_slots"] = max(_MIN_BLOG_POST_ITEMS, min(_MAX_BLOG_POST_ITEMS, min_slots))
    # Optional presentation (written only when non-default): ``panel_carousel`` = one surface panel holding a
    # single row of square-image cards with a category badge and an action pill.
    if raw.get("style") in ("panel_carousel", "editorial_cards"):
        cleaned["style"] = raw["style"]
    return cleaned


def default_blog_posts_settings() -> dict:
    return {"item_limit": _DEFAULT_BLOG_POST_ITEMS, "title": ""}


#: R4 Task 6 (Group C) — minimal declarative counterpart of
#: ``validate_blog_posts_settings``, following the same one-field-plus-
#: bounded-integer pattern already used by ``RICH_TEXT_SCHEMA``/
#: ``CATEGORY_GRID_SCHEMA``.
BLOG_POSTS_SCHEMA = SettingsSchema(fields=(
    SettingsField("title", "عنوان بخش", "text", "basic", default="", max_length=_MAX_SECTION_TITLE_LENGTH),
    SettingsField(
        "item_limit", "تعداد مطالب", "integer", "advanced",
        default=_DEFAULT_BLOG_POST_ITEMS,
        min_value=_MIN_BLOG_POST_ITEMS, max_value=_MAX_BLOG_POST_ITEMS,
    ),
    SettingsField(
        "style", "نوع نمایش", "choice", "basic", default="grid",
        choices=(("grid", "گرید"), ("panel_carousel", "پنل با ردیف کارت"), ("editorial_cards", "کارت‌های تحریریه با نشان تاریخ")),
    ),
    SettingsField(
        "min_slots", "حداقل جایگاه‌های نمایشی", "integer", "advanced",
        default=0, min_value=0, max_value=_MAX_BLOG_POST_ITEMS,
    ),
))


class BrandCarouselSettingsError(ValueError):
    """شکلِ خامِ تنظیماتِ «کاروسل برندها» نامعتبر است."""


_MAX_BRAND_CAROUSEL_IDS = 24
BRAND_CAROUSEL_DISPLAY_MODES = ("grid", "carousel", "beauty_tabs")


def _validate_brand_carousel_settings(raw: dict) -> dict:
    """چکپوینتِ ۱۱: همان ارتقایِ ``category_grid`` برایِ ``brand_carousel``
    — ``brand_ids`` خالی یعنی رفتارِ قبل از این چکپوینت (همه‌ی برندهایِ
    فعالِ فروشگاه) دست‌نخورده می‌ماند. ``destination`` (لینکِ اختیاریِ
    «مشاهده همه») از طریقِ the ``destination`` capability عمومی
    اضافه می‌شود، نه اینجا — دقیقاً همان زیرساختِ لینکِ استانداردِ کارِ
    ۱."""
    if not isinstance(raw, dict):
        raise BrandCarouselSettingsError("تنظیمات باید یک شیء JSON باشد")

    title = str(raw.get("title", "")).strip()[:_MAX_SECTION_TITLE_LENGTH]
    display_mode = raw.get("display_mode")
    if display_mode not in BRAND_CAROUSEL_DISPLAY_MODES:
        display_mode = "grid"
    show_view_all = raw.get("show_view_all", False)
    if not isinstance(show_view_all, bool):
        show_view_all = bool(show_view_all)
    brand_ids = _clean_positive_int_list(
        raw.get("brand_ids", []), max_len=_MAX_BRAND_CAROUSEL_IDS,
        error_cls=BrandCarouselSettingsError, error_message="شناسه‌ی برند نامعتبر است",
    )
    return {"title": title, "display_mode": display_mode, "show_view_all": show_view_all, "brand_ids": brand_ids}


def default_brand_carousel_settings() -> dict:
    return {"title": "", "display_mode": "grid", "show_view_all": False, "brand_ids": []}


#: R4 Task 9 — the declarative Inspector-facing schema for "کاروسل برندها".
#: ``brand_ids`` is deliberately NOT schema-registered directly — it is a
#: compatibility persistence detail hidden behind the typed ``source`` field
#: (see ``_with_resource_source`` below). No new Brand auto rules.
BRAND_CAROUSEL_SCHEMA = SettingsSchema(fields=(
    SettingsField("title", "عنوان بخش", "text", "basic", default="", max_length=_MAX_SECTION_TITLE_LENGTH),
    SettingsField(
        "source", "منبع برندها", "resource_source", "basic",
        default=resource_source_module.serialize_resource_source(
            resource_source_module.ResourceSource(kind="brand", mode="auto", auto_rule="all_active"),
        ),
    ),
    SettingsField(
        "display_mode", "نوع نمایش", "choice", "basic", default="grid",
        choices=(
            ("grid", "گرید"),
            ("carousel", "کاروسل"),
            ("beauty_tabs", "ردیف برندهای فروشگاهی"),
        ),
    ),
    SettingsField("show_view_all", "نمایش دکمه «مشاهده همه»", "boolean", "basic", default=False),
))


class CollectionTilesSettingsError(ValueError):
    """شکلِ خامِ تنظیماتِ «کارت‌های کالکشن» نامعتبر است."""


_MAX_COLLECTION_TILES_IDS = 12


#: U4 — the closed set of structural variants ``collection_tiles`` registers
#: (see ``_BASE_SECTION_REGISTRY["collection_tiles"]`` below).
COLLECTION_TILES_STYLE_CHOICES = ("grid", "carousel")


def _validate_collection_tiles_settings(raw: dict) -> dict:
    """چکپوینتِ ۱۲: بخشِ جدیدِ «کارت‌های کالکشن» — خودِ کالکشن‌ها را نشان
    می‌دهد (تصویر/نام/تعدادِ کالا/لینک به صفحه‌ی کالکشن)، نه کالاهایِ
    *داخلِ* یک کالکشن (که همان ``product_section`` با ``data_source=collection``
    است). ``collection_ids`` خالی = نمایشِ خودکارِ همه‌ی کالکشن‌های فعال.

    U4 اضافه کرد: ``tile_style`` (``grid`` پیش‌فرض / ``carousel``) — همان
    الگویِ Pattern A که ``category_grid``/``brand_carousel`` قبلاً برایِ
    ``display_mode`` دارند؛ همان template، فقط کلاسِ CSSِ کانتینر عوض
    می‌شود."""
    if not isinstance(raw, dict):
        raise CollectionTilesSettingsError("تنظیمات باید یک شیء JSON باشد")
    title = str(raw.get("title", "")).strip()[:_MAX_SECTION_TITLE_LENGTH]
    collection_ids = _clean_positive_int_list(
        raw.get("collection_ids", []), max_len=_MAX_COLLECTION_TILES_IDS,
        error_cls=CollectionTilesSettingsError, error_message="شناسه‌ی کالکشن نامعتبر است",
    )
    tile_style = raw.get("tile_style", "grid")
    if tile_style not in COLLECTION_TILES_STYLE_CHOICES:
        tile_style = "grid"
    return {"title": title, "collection_ids": collection_ids, "tile_style": tile_style}


def default_collection_tiles_settings() -> dict:
    return {"title": "", "collection_ids": [], "tile_style": "grid"}


#: R4 Task 4 (V03) — the declarative Inspector-facing schema for "کارت‌های
#: کالکشن". Exactly analogous to BRAND_CAROUSEL_SCHEMA: ``collection_ids`` is
#: NOT schema-registered directly — it is a compatibility persistence detail
#: hidden behind the typed ``source`` field (see ``_with_resource_source``
#: below). No new Collection auto rules. ``tile_style`` is the variant marker.
COLLECTION_TILES_SCHEMA = SettingsSchema(fields=(
    SettingsField("title", "عنوان بخش", "text", "basic", default="", max_length=_MAX_SECTION_TITLE_LENGTH),
    SettingsField(
        "source", "منبع کالکشن‌ها", "resource_source", "basic",
        default=resource_source_module.serialize_resource_source(
            resource_source_module.ResourceSource(kind="collection", mode="auto", auto_rule="all_active"),
        ),
    ),
    SettingsField(
        "tile_style", "نوع نمایش", "choice", "basic", default="grid",
        choices=(
            ("grid", "گرید"),
            ("carousel", "کاروسل"),
        ),
    ),
))


class QuickLinksSettingsError(ValueError):
    """شکلِ خامِ تنظیماتِ «دسترسی سریع» نامعتبر است."""


def _validate_quick_links_settings(raw: dict) -> dict:
    """چکپوینتِ ۱۲: «دسترسی سریع» — به‌جایِ اختراعِ یک مدلِ لینکِ جدید،
    مستقیماً یک ``Menu`` موجود (همان زیرساختِ Menu/MenuItem/Destination
    که برایِ ناوبریِ هدر/فوتر استفاده می‌شود) را به‌شکلِ ردیفی از
    کارت‌های بصری نمایش می‌دهد — مالکیتِ Storeِ ``menu_id`` در
    ``render_service`` چک می‌شود."""
    if not isinstance(raw, dict):
        raise QuickLinksSettingsError("تنظیمات باید یک شیء JSON باشد")
    title = str(raw.get("title", "")).strip()[:_MAX_SECTION_TITLE_LENGTH]
    menu_id = raw.get("menu_id")
    if menu_id is not None:
        try:
            menu_id = int(menu_id)
        except (TypeError, ValueError):
            raise QuickLinksSettingsError("منویِ انتخاب‌شده نامعتبر است") from None
        if menu_id <= 0:
            menu_id = None
    return {"title": title, "menu_id": menu_id}


def default_quick_links_settings() -> dict:
    return {"title": "", "menu_id": None}


#: Pre-Task-10 corrective closure — ``menu_id`` IS now declared: R4 Task 6
#: (Group D) originally left it legacy-form-managed because none of the
#: then-existing Inspector field types fit an FK-into-Menu picker. The
#: independent-review corrective pass classified that as a genuine R4
#: field-parity gap (not an acceptable certification shortcut) rather than
#: a QA-harness concern, so a new ``menu_picker`` field type was added to
#: ``settings_schema``'s closed field-type vocabulary (never a second Menu
#: model/authority — it is an FK into the exact same Store-scoped Menu the
#: legacy settings form's own dropdown already uses; see
#: ``r4_views.py``'s ``storefront_r4_section_inspector``, which projects
#: the Store's own Menus into the Inspector context the same way it already
#: projects a resource_source's dynamic summary).
QUICK_LINKS_SCHEMA = SettingsSchema(fields=(
    SettingsField("title", "عنوان بخش", "text", "basic", default="", max_length=_MAX_SECTION_TITLE_LENGTH),
    SettingsField("menu_id", "منو", "menu_picker", "basic", default=None),
))


class FaqSettingsError(ValueError):
    """شکلِ خامِ تنظیماتِ «سوالات متداول» نامعتبر است."""


_MAX_FAQ_ITEMS = 20
_MAX_FAQ_QUESTION_LENGTH = 200
_MAX_FAQ_ANSWER_LENGTH = 1000


def _validate_faq_settings(raw: dict) -> dict:
    """چکپوینتِ ۱۲: هر آیتم فقط دو فیلدِ متنیِ ساده (سوال/پاسخ) — نه HTML
    غنی (سوءاستفاده/XSS از یک بخشِ به‌ظاهر ساده بی‌معناست؛ اگر مرچنت به
    فرمت‌بندیِ غنی نیاز داشت، ``rich_text`` همین حالا برایش هست)."""
    if not isinstance(raw, dict):
        raise FaqSettingsError("تنظیمات باید یک شیء JSON باشد")
    title = str(raw.get("title", "")).strip()[:_MAX_SECTION_TITLE_LENGTH] or "سوالات متداول"

    raw_items = raw.get("items", [])
    if not isinstance(raw_items, list):
        raise FaqSettingsError("فهرستِ سوالات باید یک آرایه باشد")
    items = []
    for raw_item in raw_items[:_MAX_FAQ_ITEMS]:
        if not isinstance(raw_item, dict):
            continue
        question = str(raw_item.get("question", "")).strip()[:_MAX_FAQ_QUESTION_LENGTH]
        answer = str(raw_item.get("answer", "")).strip()[:_MAX_FAQ_ANSWER_LENGTH]
        if not question or not answer:
            continue
        items.append({"question": question, "answer": answer})
    cleaned = {"title": title, "items": items}
    # Optional presentation (written only when non-default): ``cards`` = two-column cards with every answer open.
    if raw.get("style") == "cards":
        cleaned["style"] = "cards"
    cleaned.update(_clean_decorative_heading(raw))
    return cleaned


def default_faq_settings() -> dict:
    return {"title": "سوالات متداول", "items": []}


#: R4 Task 6 (Group D) — legacy validator above stays the authority for
#: "an item missing question or answer is silently dropped" — the schema
#: layer only cleans shape/length.
FAQ_SCHEMA = SettingsSchema(fields=(
    SettingsField("title", "عنوان بخش", "text", "basic", default="سوالات متداول", max_length=_MAX_SECTION_TITLE_LENGTH),
    *DECORATIVE_HEADING_FIELDS,
    SettingsField(
        "items", "سوالات", "repeater", "basic",
        default=[],
        min_value=0, max_value=_MAX_FAQ_ITEMS,
        repeater_item_fields=(
            SettingsField("question", "سوال", "text", "basic", default="", max_length=_MAX_FAQ_QUESTION_LENGTH),
            SettingsField("answer", "پاسخ", "text", "basic", default="", max_length=_MAX_FAQ_ANSWER_LENGTH),
        ),
    ),
    SettingsField("style", "نمایش پرسش‌ها", "choice", "advanced", default="", choices=(
        ("", "فهرست آکاردئونی"), ("cards", "کارت‌های دوستونه با پاسخ باز"),
    )),
))


class TestimonialsSettingsError(ValueError):
    """شکلِ خامِ تنظیماتِ «نظرات مشتریان» نامعتبر است."""


_MAX_TESTIMONIAL_ITEMS = 20
_MAX_TESTIMONIAL_NAME_LENGTH = 80
_MAX_TESTIMONIAL_ROLE_LENGTH = 80
_MAX_TESTIMONIAL_QUOTE_LENGTH = 400


TESTIMONIAL_STYLES = ("avatar_grid", "card_row", "image_carousel")


def _validate_testimonials_settings(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise TestimonialsSettingsError("تنظیمات باید یک شیء JSON باشد")
    title = str(raw.get("title", "")).strip()[:_MAX_SECTION_TITLE_LENGTH] or "نظرات مشتریان"

    raw_items = raw.get("items", [])
    if not isinstance(raw_items, list):
        raise TestimonialsSettingsError("فهرستِ نظرات باید یک آرایه باشد")
    items = []
    for raw_item in raw_items[:_MAX_TESTIMONIAL_ITEMS]:
        if not isinstance(raw_item, dict):
            continue
        name = str(raw_item.get("name", "")).strip()[:_MAX_TESTIMONIAL_NAME_LENGTH]
        quote = str(raw_item.get("quote", "")).strip()[:_MAX_TESTIMONIAL_QUOTE_LENGTH]
        role = str(raw_item.get("role", "")).strip()[:_MAX_TESTIMONIAL_ROLE_LENGTH]
        if not name or not quote:
            continue
        item = {"name": name, "quote": quote, "role": role}
        # optional merchant-entered star rating (1-5); absent / 0 / invalid = no stars are drawn
        try:
            rating = int(raw_item.get("rating") or 0)
        except (TypeError, ValueError):
            rating = 0
        if 1 <= rating <= 5:
            item["rating"] = rating
        image_id = raw_item.get("image_media_asset_id")
        if type(image_id) is int or (isinstance(image_id, str) and image_id.isascii() and image_id.isdecimal() and len(image_id) <= 19):
            image_id = int(image_id)
            if 0 < image_id <= 2**63 - 1:
                item["image_media_asset_id"] = image_id
        image_alt = raw_item.get("image_alt")
        if isinstance(image_alt, str) and image_alt.strip():
            item["image_alt"] = image_alt.strip()[:160]
        items.append(item)
    cleaned = {"title": title, "items": items}
    # Optional presentation (written only when non-default): ``avatar_grid`` = two-column review cards
    # with a round avatar chip beside the quote; ``card_row`` = a row of cards with an initial chip, name, role, stars and quote.
    if raw.get("style") in TESTIMONIAL_STYLES:
        cleaned["style"] = raw["style"]
    cleaned.update(_clean_decorative_heading(raw))
    return cleaned


def default_testimonials_settings() -> dict:
    return {"title": "نظرات مشتریان", "items": []}


#: R4 Task 6 (Group D) — same shape/length-only cleaning; the legacy
#: validator above stays the authority for dropping an item missing a
#: name or quote.
TESTIMONIALS_SCHEMA = SettingsSchema(fields=(
    SettingsField("title", "عنوان بخش", "text", "basic", default="نظرات مشتریان", max_length=_MAX_SECTION_TITLE_LENGTH),
    *DECORATIVE_HEADING_FIELDS,
    SettingsField(
        "items", "نظرات", "repeater", "basic",
        default=[],
        min_value=0, max_value=_MAX_TESTIMONIAL_ITEMS,
        repeater_item_fields=(
            SettingsField("name", "نام", "text", "basic", default="", max_length=_MAX_TESTIMONIAL_NAME_LENGTH),
            SettingsField("quote", "متن نظر", "text", "basic", default="", max_length=_MAX_TESTIMONIAL_QUOTE_LENGTH),
            SettingsField("role", "نقش/شهر", "text", "advanced", default="", max_length=_MAX_TESTIMONIAL_ROLE_LENGTH),
            SettingsField("rating", "امتیاز (۱ تا ۵، خالی = بدون ستاره)", "integer", "advanced", default=0, min_value=0, max_value=5),
            SettingsField("image_media_asset_id", "تصویر نظر", "media", "advanced", default=None),
            SettingsField("image_alt", "متن جایگزین تصویر", "text", "advanced", default="", max_length=160),
        ),
    ),
    SettingsField("style", "نمایش کارت‌ها", "choice", "advanced", default="", choices=(
        ("", "سه‌ستونه (پیش‌فرض)"), ("avatar_grid", "دو ستون با نشان گرد"), ("card_row", "ردیف کارت با نشان نام، نقش و ستاره"),
        ("image_carousel", "اسلایدر تصویری"),
    )),
))


class VideoSectionSettingsError(ValueError):
    """شکلِ خامِ تنظیماتِ «بخشِ ویدیو» نامعتبر است."""


_MAX_VIDEO_CAPTION_LENGTH = 200


def _validate_video_section_settings(raw: dict) -> dict:
    """چکپوینتِ ۱۲: دقیقاً همان تشخیصِ ارائه‌دهنده/اعتبارسنجیِ URL که
    برایِ ویدیویِ کالا استفاده می‌شود (``product_video_service``) — بدونِ
    بازنویسیِ دوباره‌ی regex/قوانین. آدرسِ نامعتبر رد می‌شود، نه ذخیره‌ی
    بی‌صدا و شکستِ بعدیِ رندر."""
    if not isinstance(raw, dict):
        raise VideoSectionSettingsError("تنظیمات باید یک شیء JSON باشد")
    title = str(raw.get("title", "")).strip()[:_MAX_SECTION_TITLE_LENGTH]
    caption = str(raw.get("caption", "")).strip()[:_MAX_VIDEO_CAPTION_LENGTH]

    video_url = str(raw.get("video_url", "")).strip()
    if video_url:
        from apps.catalog.services.product_video_service import ProductVideoError, detect_provider_and_id

        try:
            detect_provider_and_id(video_url)
        except ProductVideoError as exc:
            raise VideoSectionSettingsError(str(exc)) from exc

    cleaned = {"title": title, "video_url": video_url, "caption": caption}
    # Optional: several videos in one row (each validated by the same provider detector). Written only when non-empty.
    extra = raw.get("videos")
    if isinstance(extra, (list, tuple)) and extra:
        from apps.catalog.services.product_video_service import ProductVideoError, detect_provider_and_id

        rows = []
        for item in extra[:4]:
            if not isinstance(item, dict):
                continue
            url = str(item.get("url", "")).strip()
            if not url:
                continue
            try:
                detect_provider_and_id(url)
            except ProductVideoError as exc:
                raise VideoSectionSettingsError(str(exc)) from exc
            rows.append({"url": url, "title": str(item.get("title", "")).strip()[:_MAX_VIDEO_CAPTION_LENGTH]})
        if rows:
            cleaned["videos"] = rows
    return cleaned


def default_video_section_settings() -> dict:
    return {"title": "", "video_url": "", "caption": ""}


#: R4 Task 6 (Group D) — ``video_url`` has no dedicated Inspector field
#: type (there is no ``url`` entry in ``ALLOWED_FIELD_TYPES``), so it is
#: declared as ``text`` here — the schema layer only cleans shape/length,
#: exactly as it does for every other field; the real provider/URL
#: validation in ``_validate_video_section_settings`` above still runs
#: afterward and still rejects an unrecognized URL, unchanged.
VIDEO_SECTION_SCHEMA = SettingsSchema(fields=(
    SettingsField("title", "عنوان بخش", "text", "basic", default="", max_length=_MAX_SECTION_TITLE_LENGTH),
    SettingsField("video_url", "آدرس ویدیو", "text", "basic", default=""),
    SettingsField("caption", "زیرنویس", "text", "advanced", default="", max_length=_MAX_VIDEO_CAPTION_LENGTH),
    SettingsField(
        "videos", "ویدیوهای بیشتر در یک ردیف (حداکثر ۴)", "repeater", "advanced", default=[], min_value=0, max_value=4,
        repeater_item_fields=(
            SettingsField("url", "آدرس ویدیو", "text", "basic", default=""),
            SettingsField("title", "عنوان", "text", "basic", default="", max_length=_MAX_VIDEO_CAPTION_LENGTH),
        ),
    ),
))


class NewsletterSettingsError(ValueError):
    """شکلِ خامِ تنظیماتِ «خبرنامه» نامعتبر است."""


_MAX_NEWSLETTER_TITLE_LENGTH = 60
_MAX_NEWSLETTER_SUBTITLE_LENGTH = 150
_MAX_NEWSLETTER_BUTTON_LABEL_LENGTH = 30


def _validate_newsletter_settings(raw: dict) -> dict:
    """Phase 3 (کتابخانه‌ی بلوک‌هایِ صفحه‌ی اصلی) — فقط متنِ نمایشی؛ خودِ
    منطقِ ثبتِ ایمیل (اعتبارسنجی/دی‌دوپ/تنظیمِ ذخیره‌سازی) در
    ``apps.content.services.subscribe_to_newsletter`` است، نه اینجا —
    دقیقاً همان تفکیکِ مسئولیتی که ``_validate_product_section_settings``
    برایِ ``source_id`` دارد."""
    if not isinstance(raw, dict):
        raise NewsletterSettingsError("تنظیمات باید یک شیء JSON باشد")
    title = str(raw.get("title", "")).strip()[:_MAX_NEWSLETTER_TITLE_LENGTH]
    subtitle = str(raw.get("subtitle", "")).strip()[:_MAX_NEWSLETTER_SUBTITLE_LENGTH]
    button_label = str(raw.get("button_label", "")).strip()[:_MAX_NEWSLETTER_BUTTON_LABEL_LENGTH] or "عضویت"
    return {"title": title, "subtitle": subtitle, "button_label": button_label}


def default_newsletter_settings() -> dict:
    return {"title": "عضویت در خبرنامه", "subtitle": "", "button_label": "عضویت"}


def _validate_related_products_settings(raw: dict) -> dict:
    """V5 — ``related_products`` keeps its historical passthrough shape and gains three OPTIONAL presentation keys (written only when
    non-default): a heading, ``carousel`` instead of the grid, and the carousel navigation. The related items themselves still come from
    the product page context (same category), never from settings."""
    cleaned = dict(raw) if isinstance(raw, dict) else {}
    title = str(cleaned.get("title", "") or "").strip()[:_MAX_PRODUCT_SECTION_TITLE_LENGTH]
    if title:
        cleaned["title"] = title
    else:
        cleaned.pop("title", None)
    if cleaned.get("display_mode") != "carousel":
        cleaned.pop("display_mode", None)
    if cleaned.get("carousel_navigation") not in PRODUCT_SECTION_CAROUSEL_NAVIGATION[1:]:
        cleaned.pop("carousel_navigation", None)
    return cleaned


RELATED_PRODUCTS_SCHEMA = SettingsSchema(fields=(
    SettingsField("title", "عنوان بخش", "text", "basic", default="", max_length=_MAX_PRODUCT_SECTION_TITLE_LENGTH),
    SettingsField(
        "display_mode", "نوع نمایش", "choice", "basic", default="grid",
        choices=(("grid", "گرید"), ("carousel", "کاروسل")),
    ),
    SettingsField(
        "carousel_navigation", "ناوبری کاروسل", "choice", "advanced", default="none",
        choices=(("none", "بدون ناوبری"), ("arrows", "فلش‌ها"), ("dots", "نقطه‌ها")),
        visible_when=(("display_mode", ("carousel",)),),
    ),
))


class SurfacePanelSettingsError(ValueError):
    """شکلِ خامِ تنظیماتِ «پنل سطح» نامعتبر است."""


_SURFACE_PANEL_MIN_HEIGHT = 40
_SURFACE_PANEL_MAX_HEIGHT = 600
_SURFACE_PANEL_DEFAULT_HEIGHT = 160


def _validate_surface_panel_settings(raw: dict) -> dict:
    """A structural, content-free surface (rounded white panel with a controlled minimum height).

    It reserves a visible area in the page composition — for example one half of a pair row or one box of a slot
    row that the merchant fills later — and never renders text, products or actions of its own."""
    if not isinstance(raw, dict):
        raise SurfacePanelSettingsError("تنظیمات باید یک شیء JSON باشد")
    try:
        min_height = int(raw.get("min_height", _SURFACE_PANEL_DEFAULT_HEIGHT))
    except (TypeError, ValueError):
        raise SurfacePanelSettingsError("حداقل ارتفاع باید عدد باشد") from None
    return {"min_height": max(_SURFACE_PANEL_MIN_HEIGHT, min(_SURFACE_PANEL_MAX_HEIGHT, min_height))}


def default_surface_panel_settings() -> dict:
    return {"min_height": _SURFACE_PANEL_DEFAULT_HEIGHT}


SURFACE_PANEL_SCHEMA = SettingsSchema(fields=(
    SettingsField(
        "min_height", "حداقل ارتفاع (پیکسل)", "integer", "basic",
        default=_SURFACE_PANEL_DEFAULT_HEIGHT,
        min_value=_SURFACE_PANEL_MIN_HEIGHT, max_value=_SURFACE_PANEL_MAX_HEIGHT,
    ),
))


class DecorativeStripSettingsError(ValueError):
    """شکلِ خامِ تنظیماتِ «نوار تزئینی» نامعتبر است."""


DECORATIVE_STRIP_BACKGROUND_MODES = ("solid", "palette", "image", "pattern")
DECORATIVE_STRIP_IMAGE_FITS = ("cover", "contain", "stretch", "auto")
DECORATIVE_STRIP_IMAGE_REPEATS = ("no-repeat", "repeat", "repeat-x", "repeat-y")
DECORATIVE_STRIP_ALIGNMENTS = ("start", "center", "end")
_DECORATIVE_STRIP_HEIGHT_LIMITS = (8, 400)
_DECORATIVE_STRIP_DEFAULTS = {
    "enabled": True, "desktop_height": 52, "tablet_height": 44, "mobile_height": 36,
    "background_mode": "palette", "background_color": "token:tone-1", "foreground_color": "",
    "image_media_asset_id": None, "image_fit": "cover", "image_position_x": 50, "image_position_y": 50,
    "image_repeat": "no-repeat", "pattern_slug": "", "overlay_color": "", "overlay_opacity": 0,
    "radius": 8, "border_width": 0, "border_color": "", "shadow_enabled": False, "shadow_color": "",
    "shadow_blur": 12, "bleed": False, "alignment": "center", "optional_text": "",
    "visible_desktop": True, "visible_tablet": True, "visible_mobile": True,
    # V5 six-site kit: the strip may be ONE link (a call-to-action bar) with an optional leading icon and a text size.
    "link_url": "", "icon": "", "text_size": 18,
    # Call-to-action composition: a button label turns the link into a real button next to the text, and ``gradient_to``
    # fades the fill into a second colour (fill sits on the end side, ``gradient_to`` on the start side).
    "button_label": "", "gradient_to": "",
}
DECORATIVE_STRIP_ICONS = ("", "instagram", "whatsapp", "telegram", "youtube", "x", "facebook", "linkedin", "aparat")
_DECORATIVE_STRIP_URL_RE = re.compile(r"^(#[\w-]*|/(?!/)[^\s]*|https?://[^\s]+)$")
_DECORATIVE_STRIP_COLOR_KEYS = ("background_color", "foreground_color", "overlay_color", "border_color", "shadow_color", "gradient_to")
_DECORATIVE_STRIP_BOOL_KEYS = ("enabled", "shadow_enabled", "bleed", "visible_desktop", "visible_tablet", "visible_mobile")
_DECORATIVE_STRIP_INT_LIMITS = {
    "desktop_height": _DECORATIVE_STRIP_HEIGHT_LIMITS, "tablet_height": _DECORATIVE_STRIP_HEIGHT_LIMITS,
    "mobile_height": _DECORATIVE_STRIP_HEIGHT_LIMITS, "image_position_x": (0, 100), "image_position_y": (0, 100),
    "overlay_opacity": (0, 100), "radius": (0, 40), "border_width": (0, 8), "shadow_blur": (0, 60),
    "text_size": (11, 48),
}
_MAX_DECORATIVE_STRIP_TEXT_LENGTH = 120


def _validate_decorative_strip_settings(raw: dict) -> dict:
    """A purely decorative, content-light strip (generic engine primitive).

    Persisted flat and sparse: only keys that differ from the primitive's own defaults are stored, so a
    strip is exactly its defaults until a merchant (or a Ready Template recipe) overrides something. Colours
    are semantic (palette role | custom hex | automatic); the image is a Store media asset id whose ownership
    is enforced at render time."""
    from .semantic_colors import SemanticColorError, clean_semantic_color

    if not isinstance(raw, dict):
        raise DecorativeStripSettingsError("تنظیمات باید یک شیء JSON باشد")
    defaults = _DECORATIVE_STRIP_DEFAULTS
    cleaned: dict = {}
    for key, default in defaults.items():
        value = raw.get(key, default)
        if key in _DECORATIVE_STRIP_BOOL_KEYS:
            value = _truthy_setting(value) if value is not None else default
        elif key in _DECORATIVE_STRIP_INT_LIMITS:
            low, high = _DECORATIVE_STRIP_INT_LIMITS[key]
            try:
                value = max(low, min(high, int(str(value).translate(_ASCII_DIGITS)))) if value not in (None, "") else default
            except (TypeError, ValueError):
                raise DecorativeStripSettingsError("مقادیر عددی نوار تزئینی باید عدد باشند") from None
        elif key in _DECORATIVE_STRIP_COLOR_KEYS:
            try:
                value = clean_semantic_color(value)
            except SemanticColorError as exc:
                raise DecorativeStripSettingsError(str(exc)) from exc
        elif key == "background_mode":
            value = value if value in DECORATIVE_STRIP_BACKGROUND_MODES else default
        elif key == "image_fit":
            value = value if value in DECORATIVE_STRIP_IMAGE_FITS else default
        elif key == "image_repeat":
            value = value if value in DECORATIVE_STRIP_IMAGE_REPEATS else default
        elif key == "alignment":
            value = value if value in DECORATIVE_STRIP_ALIGNMENTS else default
        elif key == "pattern_slug":
            value = str(value or "").strip()
            value = value if value in PATTERN_REGISTRY else ""
        elif key == "image_media_asset_id":
            if value in (None, "", "null"):
                value = None
            else:
                try:
                    value = int(str(value))
                except (TypeError, ValueError):
                    raise DecorativeStripSettingsError("رسانه‌ی انتخاب‌شده نامعتبر است") from None
                if value <= 0:
                    raise DecorativeStripSettingsError("رسانه‌ی انتخاب‌شده نامعتبر است")
        elif key in ("optional_text", "button_label"):
            value = str(value or "").strip()[:_MAX_DECORATIVE_STRIP_TEXT_LENGTH if key == "optional_text" else 40]
        elif key == "icon":
            value = value if value in DECORATIVE_STRIP_ICONS else default
        elif key == "link_url":
            value = str(value or "").strip()[:500]
            if value and not _DECORATIVE_STRIP_URL_RE.match(value):
                raise DecorativeStripSettingsError("نشانی لینک نوار باید با # ، / ، http:// یا https:// شروع شود")
        if value != default:
            cleaned[key] = value
    # A tablet/mobile height that equals its own default is not stored, but an explicit desktop height always is.
    return cleaned


def default_decorative_strip_settings() -> dict:
    return {}


def _decorative_strip_schema_fields() -> tuple:
    d = _DECORATIVE_STRIP_DEFAULTS
    fields = [
        SettingsField("enabled", "نمایش نوار", "boolean", "basic", default=d["enabled"]),
        SettingsField("desktop_height", "ارتفاع در دسکتاپ (px)", "integer", "basic", default=d["desktop_height"], min_value=8, max_value=400),
        SettingsField("tablet_height", "ارتفاع در تبلت (px)", "integer", "basic", default=d["tablet_height"], min_value=8, max_value=400),
        SettingsField("mobile_height", "ارتفاع در موبایل (px)", "integer", "basic", default=d["mobile_height"], min_value=8, max_value=400),
        SettingsField(
            "background_mode", "نوع پس‌زمینه", "choice", "basic", default=d["background_mode"],
            choices=(("solid", "رنگ ساده"), ("palette", "رنگ از پالت"), ("image", "تصویر"), ("pattern", "الگو")),
        ),
        SettingsField("background_color", "رنگ پس‌زمینه", "color", "basic", default=d["background_color"]),
        SettingsField("foreground_color", "رنگ متن", "color", "basic", default=d["foreground_color"]),
        SettingsField("image_media_asset_id", "تصویر نوار", "media", "basic", default=None),
        SettingsField(
            "image_fit", "نحوه جاگیری تصویر", "choice", "advanced", default=d["image_fit"],
            choices=(("cover", "پوشش کامل"), ("contain", "کامل دیده شود"), ("stretch", "کشیده"), ("auto", "اندازه اصلی")),
        ),
        SettingsField("image_position_x", "موقعیت افقی تصویر (٪)", "integer", "advanced", default=d["image_position_x"], min_value=0, max_value=100),
        SettingsField("image_position_y", "موقعیت عمودی تصویر (٪)", "integer", "advanced", default=d["image_position_y"], min_value=0, max_value=100),
        SettingsField(
            "image_repeat", "تکرار تصویر", "choice", "advanced", default=d["image_repeat"],
            choices=(("no-repeat", "بدون تکرار"), ("repeat", "تکرار"), ("repeat-x", "تکرار افقی"), ("repeat-y", "تکرار عمودی")),
        ),
        SettingsField(
            "pattern_slug", "الگو", "choice", "advanced", default="",
            choices=(("", "— بدون الگو —"), *tuple(PATTERN_REGISTRY.items())),
        ),
        SettingsField("overlay_color", "رنگ لایه روی تصویر", "color", "advanced", default=d["overlay_color"]),
        SettingsField("overlay_opacity", "شفافیت لایه (٪)", "integer", "advanced", default=d["overlay_opacity"], min_value=0, max_value=100),
        SettingsField("radius", "گردیِ گوشه‌ها (px)", "integer", "advanced", default=d["radius"], min_value=0, max_value=40),
        SettingsField("border_width", "ضخامت حاشیه (px)", "integer", "advanced", default=d["border_width"], min_value=0, max_value=8),
        SettingsField("border_color", "رنگ حاشیه", "color", "advanced", default=d["border_color"]),
        SettingsField("shadow_enabled", "سایه", "boolean", "advanced", default=d["shadow_enabled"]),
        SettingsField("shadow_color", "رنگ سایه", "color", "advanced", default=d["shadow_color"]),
        SettingsField("shadow_blur", "شدت پخش سایه (px)", "integer", "advanced", default=d["shadow_blur"], min_value=0, max_value=60),
        SettingsField("bleed", "تا لبه‌ی صفحه ادامه یابد", "boolean", "advanced", default=d["bleed"]),
        SettingsField(
            "alignment", "تراز متن", "choice", "advanced", default=d["alignment"],
            choices=(("start", "ابتدا"), ("center", "وسط"), ("end", "انتها")),
        ),
        SettingsField("optional_text", "متن اختیاری", "text", "advanced", default="", max_length=_MAX_DECORATIVE_STRIP_TEXT_LENGTH),
        SettingsField("link_url", "لینک نوار (اختیاری)", "text", "advanced", default="", max_length=500),
        SettingsField(
            "icon", "آیکن کنار متن", "choice", "advanced", default="",
            choices=(("", "بدون آیکن"), ("instagram", "اینستاگرام"), ("whatsapp", "واتساپ"), ("telegram", "تلگرام"),
                     ("youtube", "یوتیوب"), ("x", "ایکس"), ("facebook", "فیس‌بوک"), ("linkedin", "لینکدین"), ("aparat", "آپارات")),
        ),
        SettingsField("text_size", "اندازهٔ متن (px)", "integer", "advanced", default=_DECORATIVE_STRIP_DEFAULTS["text_size"], min_value=11, max_value=48),
        SettingsField("visible_desktop", "نمایش در دسکتاپ", "boolean", "advanced", default=True),
        SettingsField("visible_tablet", "نمایش در تبلت", "boolean", "advanced", default=True),
        SettingsField("visible_mobile", "نمایش در موبایل", "boolean", "advanced", default=True),
    ]
    return tuple(fields)


DECORATIVE_STRIP_SCHEMA = SettingsSchema(fields=_decorative_strip_schema_fields())


#: R4 Task 6 (Group D) — declarative counterpart of
#: ``_validate_newsletter_settings``.
NEWSLETTER_SCHEMA = SettingsSchema(fields=(
    SettingsField("title", "عنوان بخش", "text", "basic", default="عضویت در خبرنامه", max_length=_MAX_NEWSLETTER_TITLE_LENGTH),
    SettingsField("subtitle", "زیرعنوان", "text", "basic", default="", max_length=_MAX_NEWSLETTER_SUBTITLE_LENGTH),
    SettingsField("button_label", "متن دکمه", "text", "advanced", default="عضویت", max_length=_MAX_NEWSLETTER_BUTTON_LABEL_LENGTH),
))


#: R4 Task 6 (Group C) — declarative counterpart of
#: ``_validate_image_text_settings``. ``image_url`` is deliberately NOT
#: declared here: the Inspector has no "media" field-type widget yet
#: (``_INSPECTOR_SUPPORTED_FIELD_TYPES`` in ``r4_views.py`` covers text/
#: rich_text/integer/boolean/choice/appearance_override/resource_source
#: only), so it stays managed exclusively through the legacy form's
#: existing image-URL input, preserved as an unmanaged key.
IMAGE_TEXT_SCHEMA = SettingsSchema(fields=(
    SettingsField("title", "عنوان", "text", "basic", default="", max_length=_MAX_IMAGE_TEXT_TITLE_LENGTH),
    SettingsField(
        "body_html", "متن", "rich_text", "basic",
        default="", max_length=_MAX_RICH_TEXT_LENGTH,
        widget_hint="merchant_rich_text",
    ),
    SettingsField(
        "block_style", "ظاهر بخش", "choice", "advanced", default="",
        choices=(("", "کارت پیش‌فرض"), ("plain", "ساده"), ("story", "پنل داستان")),
    ),
    SettingsField("image_media_asset_id", "تصویر از کتابخانهٔ رسانه", "media", "basic", default=None),
    SettingsField(
        "image_position", "جای تصویر", "choice", "advanced",
        default="right", choices=(("right", "سمت راست"), ("left", "سمت چپ")),
    ),
    SettingsField(
        "feature_items", "فهرست ویژگی‌ها (آیکن، عنوان، توضیح)", "repeater", "advanced",
        default=[], min_value=0, max_value=4,
        repeater_item_fields=(
            SettingsField("icon", "آیکن", "choice", "basic", default="", choices=(("", "بدون آیکن"),) + icon_registry.icon_choices()),
            SettingsField("title", "عنوان", "text", "basic", default="", max_length=60),
            SettingsField("text", "توضیح", "text", "basic", default="", max_length=200),
        ),
    ),
))


def _validate_image_text_settings(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("تنظیمات باید یک شیء JSON باشد")
    from django.core.exceptions import ValidationError

    from apps.content.models import validate_external_url

    title = str(raw.get("title", ""))[:_MAX_IMAGE_TEXT_TITLE_LENGTH]
    body_html = str(raw.get("body_html", ""))[:_MAX_RICH_TEXT_LENGTH]
    image_url = str(raw.get("image_url", "")).strip()
    if image_url:
        try:
            validate_external_url(image_url)
        except ValidationError as exc:
            raise ValueError("; ".join(exc.messages)) from exc
    position = raw.get("image_position") if raw.get("image_position") in ("left", "right") else "right"
    cleaned = {"title": title, "body_html": body_html, "image_url": image_url, "image_position": position}
    # Optional presentation: ``plain`` = flat white split block (image panel + text + action) instead
    # of the cream card. Written only when non-default so existing sections stay byte-identical.
    if raw.get("block_style") in ("plain", "story"):
        cleaned["block_style"] = raw["block_style"]
    # Optional Store media-library picture (Store-scoped, resolved at render time; written only when chosen).
    media_id = raw.get("image_media_asset_id")
    if media_id not in (None, "", "null"):
        try:
            media_id = int(str(media_id))
        except (TypeError, ValueError):
            raise ValueError("رسانهٔ انتخاب‌شده نامعتبر است") from None
        if media_id <= 0:
            raise ValueError("رسانهٔ انتخاب‌شده نامعتبر است")
        cleaned["image_media_asset_id"] = media_id
    # Optional icon + title + text rows shown under the body (written only when at least one row has a title).
    rows = []
    for item in (raw.get("feature_items") or [])[:4] if isinstance(raw.get("feature_items"), (list, tuple)) else []:
        if not isinstance(item, dict):
            continue
        item_title = str(item.get("title", "")).strip()[:60]
        if not item_title:
            continue
        icon = item.get("icon") if icon_registry.is_valid_icon_key(item.get("icon")) else ""
        rows.append({"icon": icon, "title": item_title, "text": str(item.get("text", "")).strip()[:200]})
    if rows:
        cleaned["feature_items"] = rows
    return cleaned


#: Task 6 (Group B) — "simple auto-source catalog families, no
#: independent selector needed beyond the existing implicit query"
#: (``newest_products``/``best_sellers``/``discounted_products``). Their
#: render-time context builders (``_newest_products_context`` etc. in
#: ``render_service.py``) hardcode a slice limit and never read
#: ``section.settings`` at all today; the only merchant-facing knob Group
#: B's disposition calls for is that count, so each gets a minimal
#: single-field validator/schema — bounds match ``product_section``'s own
#: ``item_limit`` (2-24), and each default equals its own current
#: hardcoded slice so an untouched section renders byte-identically.
_MIN_AUTO_SOURCE_PRODUCT_ITEMS = _PRODUCT_SECTION_MIN_LIMIT
_MAX_AUTO_SOURCE_PRODUCT_ITEMS = _PRODUCT_SECTION_MAX_LIMIT
_DEFAULT_NEWEST_PRODUCTS_ITEMS = 8
_DEFAULT_BEST_SELLERS_ITEMS = 8
#: ``featured_products`` renders through ``_newest_products_context`` (no is_featured field exists), whose own default slice is 8
_DEFAULT_FEATURED_PRODUCTS_ITEMS = 8
_DEFAULT_DISCOUNTED_PRODUCTS_ITEMS = 6


class AutoSourceProductSettingsError(ValueError):
    """شکلِ خامِ تنظیماتِ خانواده‌یِ محصولاتِ auto-source (جدیدترین/پرفروش/تخفیف‌دار) نامعتبر است."""


def _validate_auto_source_product_settings(raw: dict, default_item_limit: int) -> dict:
    if not isinstance(raw, dict):
        raise AutoSourceProductSettingsError("تنظیمات باید یک شیء JSON باشد")
    try:
        item_limit = int(raw.get("item_limit", default_item_limit))
    except (TypeError, ValueError):
        raise AutoSourceProductSettingsError("تعدادِ محصولات باید عدد باشد") from None
    item_limit = max(_MIN_AUTO_SOURCE_PRODUCT_ITEMS, min(_MAX_AUTO_SOURCE_PRODUCT_ITEMS, item_limit))
    return {"item_limit": item_limit}


def _validate_newest_products_settings(raw: dict) -> dict:
    return _validate_auto_source_product_settings(raw, _DEFAULT_NEWEST_PRODUCTS_ITEMS)


def default_newest_products_settings() -> dict:
    return {"item_limit": _DEFAULT_NEWEST_PRODUCTS_ITEMS}


def _validate_featured_products_settings(raw: dict) -> dict:
    """The only managed field is ``item_limit`` (clamped 2-24, default 8). Every other key a stored section already carries (title, recipe
    keys, card / design / background markers …) is kept exactly as before: this section used the pass-through validator until now, so an
    Inspector save must never drop what a Ready Template or an earlier edit put there."""
    cleaned = dict(raw) if isinstance(raw, dict) else raw
    cleaned_limit = _validate_auto_source_product_settings(raw, _DEFAULT_FEATURED_PRODUCTS_ITEMS)
    cleaned.update(cleaned_limit)
    return cleaned


def default_featured_products_settings() -> dict:
    return {"item_limit": _DEFAULT_FEATURED_PRODUCTS_ITEMS}


def _validate_best_sellers_settings(raw: dict) -> dict:
    return _validate_auto_source_product_settings(raw, _DEFAULT_BEST_SELLERS_ITEMS)


def default_best_sellers_settings() -> dict:
    return {"item_limit": _DEFAULT_BEST_SELLERS_ITEMS}


def _validate_discounted_products_settings(raw: dict) -> dict:
    return _validate_auto_source_product_settings(raw, _DEFAULT_DISCOUNTED_PRODUCTS_ITEMS)


def default_discounted_products_settings() -> dict:
    return {"item_limit": _DEFAULT_DISCOUNTED_PRODUCTS_ITEMS}


def _auto_source_product_schema(label_fa: str, default_item_limit: int) -> "SettingsSchema":
    return SettingsSchema(fields=(
        SettingsField(
            "item_limit", label_fa, "integer", "basic",
            default=default_item_limit,
            min_value=_MIN_AUTO_SOURCE_PRODUCT_ITEMS, max_value=_MAX_AUTO_SOURCE_PRODUCT_ITEMS,
        ),
    ))


NEWEST_PRODUCTS_SCHEMA = _auto_source_product_schema("تعداد محصولات", _DEFAULT_NEWEST_PRODUCTS_ITEMS)
FEATURED_PRODUCTS_SCHEMA = _auto_source_product_schema("تعداد محصولات", _DEFAULT_FEATURED_PRODUCTS_ITEMS)
BEST_SELLERS_SCHEMA = _auto_source_product_schema("تعداد محصولات", _DEFAULT_BEST_SELLERS_ITEMS)
DISCOUNTED_PRODUCTS_SCHEMA = _auto_source_product_schema("تعداد محصولات", _DEFAULT_DISCOUNTED_PRODUCTS_ITEMS)


#: Task 6 (Group B) — ``promo_cards`` shares the same disposition
#: (auto-source, no independent selector) but its render context
#: (``_category_context_for_promo_cards``) sources active Store
#: categories, not products, and renders them through the exact same
#: ``.tiles``/``.tile`` markup as ``category_grid``'s ``grid``/
#: ``carousel`` modes (see the Task 5 review note above) — so its bounds
#: mirror ``CATEGORY_GRID_SCHEMA``'s own ``item_limit`` (2-12), not the
#: product families' wider 2-24.
_MIN_PROMO_CARDS_ITEMS = 2
_MAX_PROMO_CARDS_ITEMS = 12
_DEFAULT_PROMO_CARDS_ITEMS = 4


class PromoCardsSettingsError(ValueError):
    """شکلِ خامِ تنظیماتِ «کارت‌های تبلیغاتی» نامعتبر است."""


def _validate_promo_cards_settings(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise PromoCardsSettingsError("تنظیمات باید یک شیء JSON باشد")
    try:
        item_limit = int(raw.get("item_limit", _DEFAULT_PROMO_CARDS_ITEMS))
    except (TypeError, ValueError):
        raise PromoCardsSettingsError("تعدادِ کارت‌ها باید عدد باشد") from None
    item_limit = max(_MIN_PROMO_CARDS_ITEMS, min(_MAX_PROMO_CARDS_ITEMS, item_limit))
    return {"item_limit": item_limit}


def default_promo_cards_settings() -> dict:
    return {"item_limit": _DEFAULT_PROMO_CARDS_ITEMS}


PROMO_CARDS_SCHEMA = SettingsSchema(fields=(
    SettingsField(
        "item_limit", "تعداد کارت‌ها", "integer", "basic",
        default=_DEFAULT_PROMO_CARDS_ITEMS,
        min_value=_MIN_PROMO_CARDS_ITEMS, max_value=_MAX_PROMO_CARDS_ITEMS,
    ),
))


# ---------------------------------------------------------------- V5 — کنترل‌های طراحی صفحهٔ محصول (بستهٔ ۱)
# هر دو بخش یک Sectionِ یکپارچه می‌مانند؛ فقط «چینش و ظاهر» داده‌های واقعی را تنظیم می‌کنند. جدولِ گزینه‌ها، مقدارِ پیش‌فرض
# (= رفتارِ پیش از این کنترل‌ها) و پاک‌سازی در ``pdp_settings`` است؛ اینجا فقط به schema/Inspector تبدیل می‌شود.
HERO_STAGE_SCHEMA = SettingsSchema(fields=(
    *(
        SettingsField(key, label, "choice", group, default=default, choices=choices, visible_when=visible_when)
        for key, label, choices, default, group, visible_when in hero_stage.CHOICES
    ),
    *(
        SettingsField(key, label, "integer", group, default=default, min_value=low, max_value=high)
        for key, label, low, high, default, group in hero_stage.INTEGERS
    ),
    *(
        SettingsField(key, label, "text", "basic", default="", max_length=limit)
        for key, label, limit in hero_stage.TEXTS
    ),
    SettingsField("bg_a_media_asset_id", "تصویر اول (از کتابخانهٔ رسانه)", "media", "basic", default=None),
    SettingsField(
        "bg_b_media_asset_id", "تصویر دوم (از کتابخانهٔ رسانه)", "media", "basic", default=None,
        visible_when=(("bg_layout", ("dual",)),),
    ),
    *(SettingsField(key, label, "color", "advanced", default="") for key, label in hero_stage.COLORS),
    SettingsField(
        "slots", "ترتیب و نمایش اجزای هیرو (از بالا به پایین)", "repeater", "basic",
        default=[], min_value=0, max_value=hero_stage.MAX_SLOTS,
        repeater_item_fields=(
            SettingsField("key", "جزء", "choice", "basic", default="title", choices=hero_stage.SLOT_LABELS),
            SettingsField("hide_tablet", "پنهان در تبلت", "boolean", "basic", default=False),
            SettingsField("hide_mobile", "پنهان در موبایل", "boolean", "basic", default=False),
        ),
    ),
))

PRODUCT_MAIN_SCHEMA = SettingsSchema(fields=(
    *(
        SettingsField(key, label, "choice", "basic", default=default, choices=choices)
        for key, label, choices, default in pdp_settings.PRODUCT_MAIN_CHOICES
    ),
    *(
        SettingsField(key, label, "boolean", "basic", default=default)
        for key, label, default in pdp_settings.PRODUCT_MAIN_SWITCHES
    ),
    SettingsField(
        "info_order", "ترتیب بخش‌های ستون اطلاعات خرید", "repeater", "advanced",
        default=[], min_value=0, max_value=pdp_settings.PRODUCT_INFO_MAX_ITEMS,
        repeater_item_fields=(
            SettingsField("key", "بخش", "choice", "basic", default="options", choices=pdp_settings.PRODUCT_INFO_BLOCK_LABELS),
        ),
    ),
))

PRODUCT_DESCRIPTION_SCHEMA = SettingsSchema(fields=(
    *(
        SettingsField(key, label, "choice", "basic", default=default, choices=choices)
        for key, label, choices, default in pdp_settings.PRODUCT_DESCRIPTION_CHOICES
    ),
    SettingsField(
        "sections", "ترتیب، عنوان و نمایش بخش‌ها", "repeater", "basic",
        default=[],
        min_value=0, max_value=pdp_settings.PRODUCT_DESCRIPTION_MAX_ITEMS,
        repeater_item_fields=(
            SettingsField(
                "key", "بخش", "choice", "basic", default="desc",
                choices=pdp_settings.PRODUCT_DESCRIPTION_SECTION_CHOICE_LABELS,
            ),
            SettingsField(
                "label", "عنوان دلخواه (خالی = عنوان پیش‌فرض)", "text", "basic", default="",
                max_length=pdp_settings.PRODUCT_DESCRIPTION_MAX_LABEL,
            ),
            SettingsField("visible", "نمایش داده شود", "boolean", "basic", default=True),
        ),
    ),
))


# ---------------------------------------------------------------- ثبت انواع بخش

#: Task 6 (Group C) — the U1A finding above (R1 §9) is now RESOLVED into
#: a real closed enum: a fresh full-codebase re-enumeration (every
#: ``layout_preset_registry.py`` preset, every fixture/migration/test —
#: there is still no merchant-facing form control for this key at all)
#: found exactly these six values ever persisted for
#: ``multi_banner.settings.layout_variant``, matching exactly the six
#: ``.promo-grid--*``/``.banner-section--*`` CSS classes that actually
#: exist in ``storefront_builder.css`` (the stale "only four" count
#: predates the ``atelier-duo``/``atelier-wide`` additions). An absent or
#: unrecognized value coerces to ``""`` (the historical "no override"
#: state — Django's ``|default:'default'`` template filter treats an
#: empty string exactly like an absent key, so this is byte-identical to
#: today's un-set behaviour, never a new "promo-4" default).
MULTI_BANNER_KNOWN_LAYOUT_VARIANTS = ("promo-4", "wide-single", "mini-4", "strip", "atelier-duo", "atelier-wide", "tile-4", "duo-round", "trio-round", "people-4", "mosaic-5", "panel-4")
#: Merchant-facing names for the closed enum above (display only; the stored
#: value stays the enum key).
MULTI_BANNER_LAYOUT_VARIANT_LABELS_FA = {
    "promo-4": "چهار بنر تبلیغاتی",
    "wide-single": "یک بنر عریض",
    "mini-4": "چهار بنر کوچک",
    "strip": "نوار باریک",
    "atelier-duo": "دو قاب آتلیه",
    "atelier-wide": "قاب عریض آتلیه",
    "tile-4": "چهار کاشی تبلیغاتی (تقریباً مربع)",
    "duo-round": "دو بنر گرد کنار هم",
    "trio-round": "سه بنر گرد کنار هم",
    "people-4": "چهار کارت پرتره با نام، نقش و دکمه (مشاوران/تیم)",
    "mosaic-5": "موزاییک پنج‌تایی (یک بنر بلند و چهار بنر)",
    "panel-4": "چهار پنل رنگی متن‌محور (عنوان، توضیح و تصویر کوچک)",
}


class MultiBannerSettingsError(ValueError):
    """شکلِ خامِ تنظیماتِ «ردیف چند بنری» نامعتبر است."""


_MIN_MULTI_BANNER_OFFSET = 0
_MAX_MULTI_BANNER_OFFSET = 50
_MIN_MULTI_BANNER_ITEMS = 1
_MAX_MULTI_BANNER_ITEMS = 24


def _validate_multi_banner_settings(raw: dict) -> dict:
    """دقیقاً همان clampهایی که ``_multi_banner_context`` (render_service)
    از قبل به‌شکلِ دفاعی در زمانِ رندر اعمال می‌کند — اینجا فقط همان
    قرارداد در زمانِ نوشتن هم رسمی می‌شود. ``item_limit`` غایب/خالی یعنی
    «همه‌ی بنرها» (رفتارِ تاریخیِ سکشن‌هایی که هرگز این کلید را لمس
    نکرده‌اند) — این معنا حفظ می‌شود، نه به یک عددِ پیش‌فرض تبدیل می‌شود."""
    if not isinstance(raw, dict):
        raise MultiBannerSettingsError("تنظیمات باید یک شیء JSON باشد")

    try:
        offset = max(_MIN_MULTI_BANNER_OFFSET, min(_MAX_MULTI_BANNER_OFFSET, int(raw.get("offset", 0))))
    except (TypeError, ValueError):
        offset = 0

    raw_limit = raw.get("item_limit")
    if raw_limit in (None, ""):
        item_limit = None
    else:
        try:
            item_limit = max(_MIN_MULTI_BANNER_ITEMS, min(_MAX_MULTI_BANNER_ITEMS, int(raw_limit)))
        except (TypeError, ValueError):
            item_limit = _MAX_MULTI_BANNER_ITEMS

    layout_variant = raw.get("layout_variant", "")
    if layout_variant not in MULTI_BANNER_KNOWN_LAYOUT_VARIANTS:
        layout_variant = ""

    cleaned = {"item_limit": item_limit, "offset": offset, "layout_variant": layout_variant}
    # Optional heading above the row (+ a registered icon in a round chip). Written only when set.
    title = str(raw.get("title", "")).strip()[:_MAX_SECTION_TITLE_LENGTH]
    if title:
        cleaned["title"] = title
    if icon_registry.is_valid_icon_key(raw.get("heading_icon")):
        cleaned["heading_icon"] = raw["heading_icon"]
    return cleaned


def default_multi_banner_settings() -> dict:
    return {"item_limit": None, "offset": 0, "layout_variant": ""}


#: R4 Task 6 (Group C) — declarative counterpart of
#: ``_validate_multi_banner_settings``. ``item_limit``'s schema-metadata
#: ``default`` (24) is a display placeholder for the Inspector widget
#: only — it is independent of ``default_multi_banner_settings()`` above,
#: which keeps returning ``None`` (unlimited) for a genuinely new
#: section, exactly as documented there.
MULTI_BANNER_SCHEMA = SettingsSchema(fields=(
    SettingsField(
        "layout_variant", "قالبِ نمایش", "choice", "basic",
        default="",
        choices=(("", "پیش‌فرض (بدون قالبِ خاص)"),) + tuple(
            (x, MULTI_BANNER_LAYOUT_VARIANT_LABELS_FA[x]) for x in MULTI_BANNER_KNOWN_LAYOUT_VARIANTS
        ),
    ),
    SettingsField("title", "عنوان بالای ردیف (اختیاری)", "text", "basic", default="", max_length=_MAX_SECTION_TITLE_LENGTH),
    SettingsField(
        "heading_icon", "آیکن کنار عنوان", "choice", "advanced", default="",
        choices=(("", "بدون آیکن"),) + icon_registry.icon_choices(),
    ),
    SettingsField(
        "item_limit", "حداکثر تعداد بنر", "integer", "advanced",
        default=_MAX_MULTI_BANNER_ITEMS,
        min_value=_MIN_MULTI_BANNER_ITEMS, max_value=_MAX_MULTI_BANNER_ITEMS,
    ),
    SettingsField(
        "offset", "شروع از بنرِ چندم", "integer", "advanced",
        default=0,
        min_value=_MIN_MULTI_BANNER_OFFSET, max_value=_MAX_MULTI_BANNER_OFFSET,
    ),
))

#: ترتیبِ نمایشِ گروه‌هایِ کتابخانه‌ی «افزودن بخش جدید» (چکپوینتِ ۱۰) —
#: پنج گروهِ کسب‌وکاریِ ثابت، نه اصطلاحِ فنی؛ ``category_fa`` هر
#: ``SectionDefinition`` باید دقیقاً یکی از این‌ها باشد (تست می‌شود).
SECTION_LIBRARY_CATEGORIES = ["محصولات", "تصاویر و تبلیغات", "کشف و خرید", "محتوا", "ساختار"]

# تعاریف کامل settings-schema هر کلید در چکپوینت‌های ۱۱ تا ۱۴ (بنر/دسته/
# محصول/متن غنی) اضافه می‌شود؛ اینجا فقط استخوان‌بندی allowlist با
# اعتبارسنج‌های placeholder ایمن (رد هر چیز غیر-dict) ثبت می‌شود تا خودِ
# Registry از روز اول قابل‌اعتماد و قابل‌تست باشد.

def _validate_product_listing_settings(raw: dict) -> dict:
    settings = _passthrough_dict(raw)
    if "show_availability_selector" in settings and type(settings["show_availability_selector"]) is not bool:
        raise ValueError("تنظیم نمایش انتخاب وضعیت موجودی باید درست یا نادرست باشد.")
    return settings


PRODUCT_LISTING_LAYOUT_CHOICES = (
    ("default", "پیش‌فرض"),
    ("sidebar_dense", "ستون فیلتر فشرده"),
    ("compact_toolbar", "نوار فیلتر افقی"),
)


PRODUCT_LISTING_SCHEMA = SettingsSchema(fields=(
    SettingsField(
        "layout_variant", "چیدمان فیلترها", "choice", "basic", default="default",
        choices=PRODUCT_LISTING_LAYOUT_CHOICES,
    ),
    SettingsField("show_availability_selector", "نمایش انتخاب وضعیت موجودی", "boolean", "basic", default=False),
), preserve_unmanaged=True)

_BASE_SECTION_REGISTRY: dict[str, SectionDefinition] = {
    "announcement_bar": SectionDefinition(
        key="announcement_bar", label_fa="نوار اعلان", icon="megaphone",
        capabilities=frozenset(),
        template_name="storefront_builder/sections/announcement_bar.html",
        validate_settings=_passthrough_dict, default_settings=_empty_defaults,
        max_instances=1, duplicable=False, removable=True, category_fa="ساختار",
        # پنهان از کتابخانه: تنظیماتِ «نوار اعلان» هدر (متن/فعال‌بودن،
        # همیشه بالای صفحه) همین قابلیت را به‌شکلِ واقعاً قابل‌تنظیم
        # پوشش می‌دهد (نگاه کنید به ``storefront_header_editor``) — این
        # نوعِ section هرگز settings واقعی نداشته (فقط متنِ سخت‌کدشده)،
        # پس امکانِ ساختِ نمونه‌ی جدید از آن گمراه‌کننده است. نمونه‌های
        # قدیمیِ موجود کاملاً دست‌نخورده و کارکردی می‌مانند.
        hidden_from_library=True,
    ),
    "hero_banner": SectionDefinition(
        key="hero_banner", label_fa="اسلایدر اصلی", icon="image",
        capabilities=frozenset({
            "appearance_override", "background", "layout_height", "layout_width", "motion", "spacing", "design_image_fit", "design_image_position"}),
        template_name="storefront_builder/sections/hero_banner.html",
        validate_settings=_validate_slider_settings, default_settings=default_slider_settings,
        duplicable=True, removable=True, has_settings_form=True, category_fa="تصاویر و تبلیغات",
        # U4 — Pattern B: ``split`` is a genuinely different renderer partial
        # (text beside the image, not overlaid on it), registered only on
        # ``hero_banner`` (not ``image_slider`` — U4 scopes this to the
        # "hero" primitive). Same real Store-scoped ``HeroSlide`` data either
        # way; ``renderer=None`` (``overlay``) keeps every existing store's
        # exact current template/DOM, unchanged.
        variants=(
            VariantDefinition(key="overlay", label_fa="روی تصویر (پیش‌فرض)"),
            VariantDefinition(key="split", label_fa="متن و تصویر جدا", renderer="storefront_builder/sections/hero_banner_split.html"),
            # Full-width, image-first retail hero with dark editorial copy on
            # light campaign photography. Reuses the same Store HeroSlide data
            # and slider body; only a registered visual class is different.
            VariantDefinition(
                key="beauty_editorial", label_fa="کمپین روشن فروشگاهی",
                renderer="storefront_builder/sections/hero_banner_beauty.html",
            ),
            VariantDefinition(
                key="chocolate_carousel", label_fa="کاروسل فروشگاهی شکلاتی",
                renderer="storefront_builder/sections/hero_banner_chocolate.html",
            ),
            # Editorial atelier hero: up to three real Store HeroSlide images
            # are visible together in tall arch frames, with copy sourced from
            # the first slide. It never embeds reference-site imagery or IDs.
            VariantDefinition(
                key="atelier_triptych", label_fa="سه‌قاب قوسی آتلیه",
                renderer="storefront_builder/sections/hero_banner_atelier.html",
            ),
            VariantDefinition(
                key="luxury_showcase", label_fa="ویترین لوکس تیره",
                renderer="storefront_builder/sections/hero_banner_luxury.html",
            ),
            # Wide poster slide: a contained, softly-rounded ~1.9:1 canvas with edge arrows;
            # the slide artwork carries the message (same HeroSlide data as every hero).
            VariantDefinition(
                key="poster_wide", label_fa="پوستر عریض",
                renderer="storefront_builder/sections/hero_banner_poster.html",
            ),
            # Clean image slider: contained image-only canvas, edge chevrons, round dots (no text over the picture).
            VariantDefinition(
                key="clean_slider", label_fa="اسلایدر تمیز (فلش و نقطه)",
                renderer="storefront_builder/sections/hero_banner_clean.html",
            ),
            VariantDefinition(
                key="duo_carousel", label_fa="اسلایدر دوتایی با نمایش اسلاید همسایه",
                renderer="storefront_builder/sections/hero_banner_duo.html",
            ),
            # Open split: large heading + prominent button on one side, the picture free-standing (contained, no frame, no clip) on the other.
            VariantDefinition(
                key="split_open", label_fa="دو ستون با تصویر آزاد (بدون قاب)",
                renderer="storefront_builder/sections/hero_banner_split_open.html",
            ),
        ),
        default_variant="overlay", variant_setting_key="hero_style",
        settings_schema=HERO_BANNER_SCHEMA,
    ),
    # Site-target-overhaul Part 2B (ibolak reference) — a self-contained
    # campaign hero, deliberately independent of the shared Store-wide
    # ``HeroSlide`` model ``hero_banner``/``image_slider`` read from: that
    # model's content is real merchant data shared across every Ready
    # Template, so restructuring it here would have silently changed the
    # other 7 templates' Home too. This section instead reads its
    # background image from a fixed, versioned static asset (a
    # deterministic Pillow composite of real Rasti Mode Demo product
    # photography — see ``fashion_promo_catalog/campaign_hero.webp`` and
    # the script that produced it) plus editable headline/subtitle/CTA
    # text in its own settings — a genuinely different, reusable
    # registered structural variant any future campaign-style Ready
    # Template may also adopt, never a template-key branch.
    "fashion_lifestyle_hero": SectionDefinition(
        key="fashion_lifestyle_hero", label_fa="هیرو کمپینی (سبک زندگی)", icon="image",
        capabilities=frozenset(),
        template_name="storefront_builder/sections/fashion_lifestyle_hero.html",
        validate_settings=_passthrough_dict, default_settings=_empty_defaults,
        max_instances=1, duplicable=False, removable=True, has_settings_form=True,
        category_fa="تصاویر و تبلیغات", page_types=frozenset({PAGE_TYPE_HOME}),
    ),
    # Header + hero in ONE composition (``hero_stage.py``): the Store's global header can be rendered inside this section over a shared
    # (single or dual-panel) background; every control is a bounded, schema-validated setting. Generic — no template key is named.
    "hero_stage": SectionDefinition(
        key="hero_stage", label_fa="بوم هدر و هیرو", icon="image",
        capabilities=frozenset({"destination"}),
        template_name="storefront_builder/sections/hero_stage.html",
        validate_settings=hero_stage.clean_hero_stage_settings, default_settings=hero_stage.default_settings,
        settings_schema=HERO_STAGE_SCHEMA,
        max_instances=1, duplicable=False, removable=True, has_settings_form=True,
        category_fa="تصاویر و تبلیغات", page_types=frozenset({PAGE_TYPE_HOME}),
        description_fa="هدر و تصویر اصلی در یک بوم مشترک؛ تک‌تصویر یا دوپنلی، تیتر، دکمه، نوار دسته‌بندی و کارت محصول داینامیک.",
    ),
    "image_slider": SectionDefinition(
        key="image_slider", label_fa="اسلایدر تصویر", icon="images",
        capabilities=frozenset({
            "background", "layout_height", "layout_width", "motion", "spacing", "design_image_fit", "design_image_position"}),
        template_name="storefront_builder/sections/image_slider.html",
        validate_settings=_validate_slider_settings, default_settings=default_slider_settings,
        duplicable=True, removable=True, has_settings_form=True, category_fa="تصاویر و تبلیغات",
        settings_schema=IMAGE_SLIDER_SCHEMA,
    ),
    "single_banner": SectionDefinition(
        key="single_banner", label_fa="بنر تکی", icon="image",
        capabilities=frozenset({
            "background", "layout_width", "motion", "spacing", "design_image_fit", "design_image_position",
        }),
        template_name="storefront_builder/sections/single_banner.html",
        # Task 6 (Group C) disposition: FIXED/STATIC, deliberately. Its
        # render context (``_single_banner_context``) reads only the
        # section-scoped ``PromotionalBanner`` pool (via the existing
        # media CRUD — see "بنرهای همین بخش" in the settings-drawer
        # shortcuts) and ignores ``section.settings`` entirely — it always
        # shows exactly the first active banner. There is no field for a
        # schema to declare; ``_passthrough_dict``/``_empty_defaults``
        # stay exactly as they are, now as an explicit, verified
        # disposition rather than an unclassified placeholder.
        validate_settings=_passthrough_dict, default_settings=_empty_defaults,
        duplicable=True, removable=True, category_fa="تصاویر و تبلیغات",
    ),
    "linked_image": SectionDefinition(
        key="linked_image", label_fa="عکس لینک‌دار", icon="image",
        # V5 — ONE independent picture with an optional link: no title, no copy, no button, no promo frame. Its picture is the ONE
        # section-scoped PromotionalBanner row of THIS Section (the canonical media CRUD / MediaAsset authority — so Draft copy, duplicate,
        # history and ownership already apply) and the link is that same row's DestinationMixin. It NEVER falls back to the store-wide banner
        # pool (``_linked_image_context``): an empty section shows nothing in Published and a clear placeholder in the Studio.
        # Presentation = the shared Design Block («نحوه جاگیری تصویر», «کانون تصویر», radius / frame / spacing) + the V5 Visual Resize contract.
        capabilities=frozenset({
            "layout_width", "motion", "design_frame", "design_image_fit", "design_image_position", "design_image_ratio", "design_valign",}),
        template_name="storefront_builder/sections/linked_image.html",
        validate_settings=_passthrough_dict, default_settings=_empty_defaults,
        duplicable=True, removable=True, has_settings_form=True, category_fa="تصاویر و تبلیغات",
        description_fa="فقط یک تصویر، با لینک اختیاری؛ بدون عنوان، متن و دکمه. مناسب خانه‌های کوچک و بزرگ چیدمان.",
        settings_schema=SettingsSchema(fields=()),
    ),
    "multi_banner": SectionDefinition(
        key="multi_banner", label_fa="ردیف چند بنری", icon="layout-grid",
        capabilities=frozenset({
            "background", "columns", "columns_visual", "layout_width", "motion", "spacing", "design_image_fit", "design_image_position", "design_image_ratio", "design_gap", "design_frame", "design_mobile_layout", "design_text",}),
        template_name="storefront_builder/sections/multi_banner.html",
        # Task 6 (Group C) — the U1A finding above is now resolved: see
        # ``_validate_multi_banner_settings``/``MULTI_BANNER_SCHEMA``.
        # ``has_settings_form`` is deliberately left unset (the legacy
        # drawer stays unreachable, exactly as before) — adding it would
        # also need a real POST-parsing branch in
        # ``storefront_section_settings``, since the legacy view's
        # destructive ``else: raw = {}`` fallback would otherwise wipe
        # these fields on Save (the same class of bug Task 6 Group D fixed
        # for trust_features/amazing_offers/blog_posts); the new R4
        # Inspector path does not depend on ``has_settings_form`` at all,
        # so it is unlocked here with zero legacy-path risk.
        validate_settings=_validate_multi_banner_settings, default_settings=default_multi_banner_settings,
        duplicable=True, removable=True, category_fa="تصاویر و تبلیغات",
        settings_schema=MULTI_BANNER_SCHEMA,
    ),
    "category_grid": SectionDefinition(
        key="category_grid", label_fa="گرید دسته‌بندی", icon="grid",
        capabilities=frozenset({
            "background", "columns", "design_align", "design_columns", "design_frame", "design_gap",
            "design_image_fit", "design_image_position", "design_item_width", "design_min_height",
            "design_text", "design_visibility", "motion", "resource_source", "spacing", "design_image_ratio"}),
        template_name="storefront_builder/sections/category_grid.html",
        validate_settings=_validate_category_grid_settings, default_settings=default_category_grid_settings,
        duplicable=True, removable=True, has_settings_form=True, category_fa="کشف و خرید",
        settings_schema=CATEGORY_GRID_SCHEMA,
        # U1A — نگاشتِ الگویِ A (همان template، شاخه‌زنیِ CSS رویِ همان
        # کلیدِ enum بستهٔ از‌قبل‌موجود ``display_mode``؛ نگاه کنید به
        # CATEGORY_GRID_DISPLAY_MODES بالا و category_grid.html) روی
        # قراردادِ Variant — بدونِ تغییرِ کلیدِ ذخیره‌شده یا ظاهرِ رندرشده.
        variants=(
            VariantDefinition(key="grid", label_fa="گرید"),
            VariantDefinition(key="carousel", label_fa="کاروسل"),
            VariantDefinition(key="circular", label_fa="دایره‌ای"),
            VariantDefinition(key="image_strip", label_fa="نوار تصویری"),
            # Site-target-overhaul Part 2B (ibolak reference) — compact
            # flat rail, own CSS (``.category-fashion-rail``), completely
            # independent of ``image_strip``'s CSS so dense_marketplace
            # (which already uses ``image_strip``) stays unaffected.
            VariantDefinition(key="fashion_flat", label_fa="نوار مسطح کمپینی"),
            # Site-target-overhaul Part 2C (ibolak precision pass) — the
            # reference's SECOND, distinct category moment: a larger
            # post-hero mosaic (own CSS, ``.category-fashion-mosaic``),
            # completely independent of ``fashion_flat``'s rail CSS.
            VariantDefinition(key="fashion_mosaic", label_fa="موزاییک دسته‌بندی"),
            # Beauty retail shortcut rail — square brand-colour media tiles
            # with labels below, matching cosmetics/perfume discovery flows
            # while remaining Store-scoped and reusable.
            VariantDefinition(key="beauty_icons", label_fa="آیکن‌های فروشگاه زیبایی"),
            VariantDefinition(key="chocolate_story", label_fa="هایلایت‌های دایره‌ای شکلاتی"),
            VariantDefinition(key="chocolate_badges", label_fa="میانبرهای تصویری شکلاتی"),
            # Editorial image mosaic — real Store category representative
            # media, bold labels over imagery, no card chrome.
            VariantDefinition(key="atelier_mosaic", label_fa="موزاییک تصویری آتلیه"),
            VariantDefinition(key="luxury_shortcuts", label_fa="میانبرهای لوکس تصویری"),
            # Flat rounded pastel tiles with the label beneath each one.
            VariantDefinition(key="pastel_tiles", label_fa="کاشی‌های پاستلی"),
            # Round grey-backed media with bold labels (stationery/art discovery rail).
            VariantDefinition(key="grey_circles", label_fa="دایره‌های خاکستری"),
            # Brand-colour rounded squares carrying the category glyph (monochrome),
            # label below — the icon-shortcut rail of beauty/retail storefronts.
            VariantDefinition(key="icon_tiles", label_fa="کاشی‌های آیکنی"),
            # Photo-first tiles: a solid brand-colour label bar over a landscape picture (quiet decor / lifestyle discovery).
            VariantDefinition(key="label_tiles", label_fa="کاشی‌های تصویری با نوار عنوان"),
            VariantDefinition(key="icon_rail", label_fa="ردیف آیکن بدون قاب"),
            VariantDefinition(key="ring_circles", label_fa="دایره‌های حلقه‌دار"),
            VariantDefinition(key="photo_cards", label_fa="کارت‌های عکس بزرگ با برچسب"),
            # Large gradient editorial tiles: bold category name + representative
            # media anchored to the bottom edge.
            VariantDefinition(key="gradient_tiles", label_fa="کاشی‌های گرادیانی بزرگ"),
        ),
        default_variant="grid", variant_setting_key="display_mode",
    ),
    "featured_products": SectionDefinition(
        key="featured_products", label_fa="محصولات ویژه", icon="star",
        capabilities=frozenset({
            "appearance_override", "background", "card", "columns", "columns_visual", "spacing",
        }),
        template_name="storefront_builder/sections/featured_products.html",
        validate_settings=_validate_featured_products_settings, default_settings=default_featured_products_settings,
        duplicable=True, removable=True, category_fa="محصولات",
        settings_schema=FEATURED_PRODUCTS_SCHEMA,
    ),
    "newest_products": SectionDefinition(
        key="newest_products", label_fa="جدیدترین محصولات", icon="sparkles",
        capabilities=frozenset({
            "appearance_override", "background", "card", "columns", "columns_visual", "spacing", "design_image_fit", "design_image_position", "design_image_ratio", "design_image_zoom"}),
        template_name="storefront_builder/sections/newest_products.html",
        validate_settings=_validate_newest_products_settings, default_settings=default_newest_products_settings,
        duplicable=True, removable=True, category_fa="محصولات",
        settings_schema=NEWEST_PRODUCTS_SCHEMA,
    ),
    "best_sellers": SectionDefinition(
        key="best_sellers", label_fa="پرفروش‌ترین‌ها", icon="trending-up",
        capabilities=frozenset({
            "appearance_override", "background", "card", "columns", "columns_visual", "spacing", "design_image_fit", "design_image_position", "design_image_ratio", "design_image_zoom"}),
        template_name="storefront_builder/sections/best_sellers.html",
        validate_settings=_validate_best_sellers_settings, default_settings=default_best_sellers_settings,
        duplicable=True, removable=True, category_fa="محصولات",
        settings_schema=BEST_SELLERS_SCHEMA,
    ),
    "discounted_products": SectionDefinition(
        key="discounted_products", label_fa="محصولات تخفیف‌دار", icon="percent",
        capabilities=frozenset({
            "appearance_override", "background", "card", "columns", "columns_visual", "spacing", "design_image_fit", "design_image_position", "design_image_ratio", "design_image_zoom"}),
        template_name="storefront_builder/sections/discounted_products.html",
        validate_settings=_validate_discounted_products_settings, default_settings=default_discounted_products_settings,
        duplicable=True, removable=True, category_fa="محصولات",
        settings_schema=DISCOUNTED_PRODUCTS_SCHEMA,
    ),
    "amazing_offers": SectionDefinition(
        key="amazing_offers", label_fa="پیشنهادهای شگفت‌انگیز", icon="zap",
        capabilities=frozenset({
            "appearance_override", "background", "card", "design_buttons", "design_frame", "design_min_height",
            "design_text", "design_visibility", "internal_surface", "spacing", "design_image_fit", "design_image_position",
            "design_image_zoom"}),
        template_name="storefront_builder/sections/amazing_offers.html",
        validate_settings=validate_amazing_offers_settings, default_settings=default_amazing_offers_settings,
        duplicable=True, removable=True, has_settings_form=True, category_fa="محصولات",
        settings_schema=AMAZING_OFFERS_SCHEMA,
    ),
    "brand_carousel": SectionDefinition(
        key="brand_carousel", label_fa="کاروسل برندها", icon="award",
        capabilities=frozenset({
            "appearance_override", "background", "columns", "design_align", "design_frame", "design_gap",
            "design_item_width", "design_min_height", "design_text", "design_visibility", "destination",
            "internal_surface", "motion", "resource_source", "spacing", "design_image_fit", "design_image_position"}),
        template_name="storefront_builder/sections/brand_carousel.html",
        validate_settings=_validate_brand_carousel_settings, default_settings=default_brand_carousel_settings,
        duplicable=True, removable=True, has_settings_form=True, category_fa="کشف و خرید",
        # U1A — همان الگویِ A؛ نگاه کنید به BRAND_CAROUSEL_DISPLAY_MODES بالا.
        variants=(
            VariantDefinition(key="grid", label_fa="گرید"),
            VariantDefinition(key="carousel", label_fa="کاروسل"),
            # Flat bordered name/logo cells for beauty and specialty retail.
            # Same Brand records and links; presentation only.
            VariantDefinition(key="beauty_tabs", label_fa="ردیف برندهای فروشگاهی"),
        ),
        default_variant="grid", variant_setting_key="display_mode",
        settings_schema=BRAND_CAROUSEL_SCHEMA,
    ),
    "promo_cards": SectionDefinition(
        key="promo_cards", label_fa="کارت‌های تبلیغاتی", icon="layout",
        capabilities=frozenset({
            "background", "columns", "spacing",
        }),
        template_name="storefront_builder/sections/promo_cards.html",
        validate_settings=_validate_promo_cards_settings, default_settings=default_promo_cards_settings,
        duplicable=True, removable=True, category_fa="تصاویر و تبلیغات",
        settings_schema=PROMO_CARDS_SCHEMA,
    ),
    "rich_text": SectionDefinition(
        key="rich_text", label_fa="متن", icon="text",
        capabilities=frozenset({
            "background", "spacing", "design_align", "design_valign", "design_frame", "design_text",}),
        template_name="storefront_builder/sections/rich_text.html",
        validate_settings=_validate_rich_text_settings, default_settings=lambda: {"body_html": ""},
        duplicable=True, removable=True, has_settings_form=True, category_fa="محتوا",
        description_fa="عنوان، پاراگراف، فهرست و لینک؛ بدون نیاز به دیدن کد HTML.",
        settings_schema=RICH_TEXT_SCHEMA,
    ),
    "image_text": SectionDefinition(
        key="image_text", label_fa="متن و تصویر", icon="image-plus",
        capabilities=frozenset({
            "background", "destination", "layout_width", "motion", "spacing", "design_image_fit", "design_image_position"}),
        template_name="storefront_builder/sections/image_text.html",
        validate_settings=_validate_image_text_settings,
        default_settings=lambda: {"title": "", "body_html": "", "image_url": "", "image_position": "right"},
        duplicable=True, removable=True, has_settings_form=True, category_fa="محتوا",
        description_fa="یک تصویر در کنار عنوان و متن؛ مناسب معرفی، داستان برند و بنر محتوایی.",
        # U4 — formalizes the closed enum ``_validate_image_text_settings``
        # already coerces (Pattern A). No template/behavior change: the
        # renderer already branches on ``image_position`` exactly this way.
        variants=(
            VariantDefinition(key="right", label_fa="تصویر سمت راست"),
            VariantDefinition(key="left", label_fa="تصویر سمت چپ"),
        ),
        default_variant="right", variant_setting_key="image_position",
        settings_schema=IMAGE_TEXT_SCHEMA,
    ),
    "blog_posts": SectionDefinition(
        key="blog_posts", label_fa="مطالب وبلاگ", icon="newspaper",
        capabilities=frozenset({
            "design_align", "design_buttons", "design_columns", "design_frame", "design_gap", "design_image_fit",
            "design_image_ratio", "design_min_height", "design_text", "design_visibility",
            "internal_surface", "background", "spacing", "design_mobile_layout",}),
        template_name="storefront_builder/sections/blog_posts.html",
        validate_settings=validate_blog_posts_settings, default_settings=default_blog_posts_settings,
        max_instances=1, duplicable=False, removable=True, has_settings_form=True, category_fa="محتوا",
        settings_schema=BLOG_POSTS_SCHEMA,
    ),
    "product_section": SectionDefinition(
        key="product_section", label_fa="بخش محصولات", icon="shopping-bag",
        capabilities=frozenset({
            "appearance_override", "background", "background_primary", "card", "columns", "columns_visual",
            "design_align", "design_buttons", "design_frame", "design_image_fit",
            "design_image_position", "design_image_ratio", "design_image_zoom", "design_item_width_carousel",
            "design_min_height", "design_price", "design_text", "design_visibility", "destination",
            "internal_surface", "motion", "resource_source", "spacing",
        }),
        template_name="storefront_builder/sections/product_section.html",
        validate_settings=_validate_product_section_settings, default_settings=_product_section_defaults,
        duplicable=True, removable=True, has_settings_form=True, category_fa="محصولات",
        # U1A — همان الگویِ A؛ نگاه کنید به PRODUCT_SECTION_DISPLAY_MODES بالا.
        variants=(
            VariantDefinition(key="carousel", label_fa="کاروسل"),
            VariantDefinition(key="grid", label_fa="گرید"),
            # Reusable retail campaign composition: a compact promotional
            # rail beside a real product grid.  Copy, products and destination
            # remain section data; the renderer contains no Ready Template key.
            VariantDefinition(key="campaign_band", label_fa="نوار کمپینی کنار محصولات"),
            # Catalogue page rhythm: centred heading with a short accent bar,
            # a flat product grid and a closing bar carrying the view-all action.
            VariantDefinition(key="catalog_grid", label_fa="گرید کاتالوگی با نوار پایین"),
        ),
        default_variant="carousel", variant_setting_key="display_mode",
        settings_schema=PRODUCT_SECTION_SCHEMA,
        normalize_patch=pin_campaign_copy,
        inspector_projection=lambda settings: {
            key: value for key, value in zip(
                ("campaign_panel_title", "campaign_panel_subtitle"), effective_campaign_copy(settings),
            ) if key not in settings
        },
    ),
    # Site-target-overhaul Part 2D — the generic, ID-free, multi-row
    # merchandising wall (see CATALOG_PRODUCT_WALL_SOURCE_MODES's own
    # docstring above for the full architecture rationale). One instance
    # of this section expands into several real category/collection
    # product rows at render time — never a fixed count of registered
    # section entries, never a Store-specific source_id. Restricted to
    # PAGE_TYPE_HOME: it exists specifically to densify a Ready Template's
    # Home merchandising wall, not a general-purpose block for every page.
    "catalog_product_wall": SectionDefinition(
        key="catalog_product_wall", label_fa="دیوار محصولاتِ فروشگاه", icon="grid",
        capabilities=frozenset({
            "appearance_override", "background", "card", "columns", "columns_visual", "spacing",
        }),
        template_name="storefront_builder/sections/catalog_product_wall.html",
        validate_settings=_validate_catalog_product_wall_settings,
        default_settings=default_catalog_product_wall_settings,
        duplicable=True, removable=True, has_settings_form=True, category_fa="محصولات",
        page_types=frozenset({PAGE_TYPE_HOME}),
        variants=(
            VariantDefinition(key="rows", label_fa="ردیف‌های پی‌درپی"),
            VariantDefinition(
                key="group_columns", label_fa="ستون‌های گروهی فشرده",
                renderer="storefront_builder/sections/catalog_product_wall_group_columns.html",
            ),
            VariantDefinition(
                key="featured_row", label_fa="ردیف پیشنهادی قاب‌دار",
                renderer="storefront_builder/sections/catalog_product_wall_featured_row.html",
            ),
        ),
        default_variant="rows", variant_setting_key="layout_mode",
    ),
    "trust_features": SectionDefinition(
        key="trust_features", label_fa="ردیف اعتماد و ویژگی‌ها", icon="shield-check",
        capabilities=frozenset({
            "background", "spacing", "internal_surface", "design_mobile_layout", "design_gap",}),
        template_name="storefront_builder/sections/trust_features.html",
        validate_settings=validate_trust_features_settings, default_settings=default_trust_features_settings,
        max_instances=1, duplicable=False, removable=True, has_settings_form=True, category_fa="ساختار",
        settings_schema=TRUST_FEATURES_SCHEMA,
    ),
    # -------------------------------------------------- چکپوینتِ ۱۲: بخش‌های جدید
    "collection_tiles": SectionDefinition(
        key="collection_tiles", label_fa="کارت‌های کالکشن", icon="layers",
        capabilities=frozenset({
            "appearance_override", "background", "motion", "resource_source", "spacing", "design_image_fit", "design_image_position", "design_image_ratio", "design_mobile_layout", "design_gap",}),
        template_name="storefront_builder/sections/collection_tiles.html",
        validate_settings=_validate_collection_tiles_settings, default_settings=default_collection_tiles_settings,
        duplicable=True, removable=True, has_settings_form=True, category_fa="کشف و خرید",
        # U4 — Pattern A, same convention as category_grid/brand_carousel:
        # same template, CSS branches on ``tile_style``.
        variants=(
            VariantDefinition(key="grid", label_fa="گرید"),
            VariantDefinition(key="carousel", label_fa="کاروسل"),
        ),
        default_variant="grid", variant_setting_key="tile_style",
        settings_schema=COLLECTION_TILES_SCHEMA,
    ),
    "quick_links": SectionDefinition(
        key="quick_links", label_fa="دسترسی سریع", icon="compass",
        capabilities=frozenset({
            "background", "spacing", "design_mobile_layout", "design_gap",}),
        template_name="storefront_builder/sections/quick_links.html",
        validate_settings=_validate_quick_links_settings, default_settings=default_quick_links_settings,
        duplicable=True, removable=True, has_settings_form=True, category_fa="کشف و خرید",
        settings_schema=QUICK_LINKS_SCHEMA,
    ),
    "faq": SectionDefinition(
        key="faq", label_fa="سوالات متداول", icon="help-circle",
        capabilities=frozenset({
            "background", "spacing",
        }),
        template_name="storefront_builder/sections/faq.html",
        validate_settings=_validate_faq_settings, default_settings=default_faq_settings,
        duplicable=True, removable=True, has_settings_form=True, category_fa="محتوا",
        settings_schema=FAQ_SCHEMA,
    ),
    "testimonials": SectionDefinition(
        key="testimonials", label_fa="نظرات مشتریان", icon="message-circle",
        capabilities=frozenset({
            "background", "spacing", "design_mobile_layout", "design_gap",}),
        template_name="storefront_builder/sections/testimonials.html",
        validate_settings=_validate_testimonials_settings, default_settings=default_testimonials_settings,
        duplicable=True, removable=True, has_settings_form=True, category_fa="محتوا",
        settings_schema=TESTIMONIALS_SCHEMA,
    ),
    "video_section": SectionDefinition(
        key="video_section", label_fa="بخش ویدیو", icon="play-circle",
        capabilities=frozenset({
            "background", "spacing", "design_mobile_layout", "design_gap",}),
        template_name="storefront_builder/sections/video_section.html",
        validate_settings=_validate_video_section_settings, default_settings=default_video_section_settings,
        duplicable=True, removable=True, has_settings_form=True, category_fa="محتوا",
        settings_schema=VIDEO_SECTION_SCHEMA,
    ),
    # -------------------------------------------------- Story Rail (بخشِ مشترکِ اختیاری)
    "story_rail": SectionDefinition(
        key="story_rail", label_fa="ریلِ استوری", icon="circle",
        capabilities=frozenset({
            "background", "spacing",
        }),
        template_name="storefront_builder/sections/story_rail.html",
        validate_settings=_passthrough_dict, default_settings=_empty_defaults,
        max_instances=1, duplicable=False, removable=True, category_fa="کشف و خرید",
    ),
    # -------------------------------------------------- Phase 3: کتابخانه‌ی بلوک‌های صفحه اصلی
    "newsletter": SectionDefinition(
        key="newsletter", label_fa="خبرنامه", icon="mail",
        capabilities=frozenset({
            "background", "spacing",
        }),
        template_name="storefront_builder/sections/newsletter.html",
        validate_settings=_validate_newsletter_settings, default_settings=default_newsletter_settings,
        # یک بلوکِ ثبتِ ایمیلِ سراسری کافی‌ست — مثلِ trust_features/
        # story_rail، تکرارِ آن (دو فرمِ مستقل روی یک صفحه) گیج‌کننده است.
        max_instances=1, duplicable=False, removable=True, has_settings_form=True, category_fa="محتوا",
        settings_schema=NEWSLETTER_SCHEMA,
    ),
    "decorative_strip": SectionDefinition(
        key="decorative_strip", label_fa="نوار تزئینی", icon="minus",
        capabilities=frozenset({
            "design_spacing", "spacing",
        }),
        template_name="storefront_builder/sections/decorative_strip.html",
        validate_settings=_validate_decorative_strip_settings, default_settings=default_decorative_strip_settings,
        duplicable=True, removable=True, has_settings_form=True, category_fa="محتوا",
        settings_schema=DECORATIVE_STRIP_SCHEMA,
    ),
    "surface_panel": SectionDefinition(
        key="surface_panel", label_fa="پنل سطح خالی", icon="square",
        capabilities=frozenset({
            "design_frame", "design_visibility", "internal_surface", "spacing",
        }),
        template_name="storefront_builder/sections/surface_panel.html",
        validate_settings=_validate_surface_panel_settings, default_settings=default_surface_panel_settings,
        duplicable=True, removable=True, has_settings_form=True, category_fa="محتوا",
        settings_schema=SURFACE_PANEL_SCHEMA,
    ),
    # -------------------------------------------------- Phase 5: بخش‌های context-aware صفحه محصول
    # هر چهار نوعِ زیر فقط رویِ product_detail قابل‌افزودن‌اند (page_types)
    # و بدونِ تنظیماتِ واقعی هستند (passthrough) — داده‌شان همیشه از
    # ``page_context``ی که ویوِ مسیر پاس می‌دهد resolve می‌شود، هرگز از
    # یک ID ذخیره‌شده در settings؛ نگاه کنید به
    # ``render_service._CONTEXT_AWARE_BUILDERS``.
    "product_main": SectionDefinition(
        key="product_main", label_fa="گالری و خرید محصول", icon="shopping-bag",
        # V5 (PDP بستهٔ ۱) — کنترل‌های طراحیِ عمومی: چینشِ گالری/اطلاعات، ظاهرِ تنوع/تعداد/دکمه در ``PRODUCT_MAIN_SCHEMA`` و
        # قاب، رنگ، «رنگ سطح» (پنل اطلاعات/کادر قیمت/قابِ گالری، با رنگِ نوشتهٔ خوانا)، فاصله، نسبت و جاگیریِ تصویر از همان Design
        # Block / Spacingِ مشترک. قیمت، موجودی، تنوع و فرمِ خرید هیچ‌کدام از settings خوانده نمی‌شوند (همچنان از page_context).
        # عمداً ``background`` ندارد: product_main از sectionهای حیاتیِ محافظت‌شده است (spec §59، ``test_protected_context_sections_excluded``)
        # — پس‌زمینهٔ دلخواهِ کلِ بخش می‌تواند نوشته‌های خریدِ ثابت را ناخوانا کند؛ رنگ سطحِ داخلی (``internal_surface``) هم عمداً نیست: مارکاپِ این بخش نشانگرِ ``data-sfb-card-surface`` ندارد و ظرفیت باید با مارکاپ یکی باشد.
        # «فاصله‌ها» (padding/margin) را همان ``design_frame`` می‌دهد؛ ظرفیت ``spacing`` عمداً نیست چون با ``background`` یک allowlist است
        # (``test_background_and_spacing_share_exactly_the_same_allowlist``).
        capabilities=frozenset({
            "design_frame", "design_text", "design_buttons", "design_price",
            "design_gap", "design_image_ratio", "design_image_fit", "design_image_position"}),
        template_name="storefront_builder/sections/product_main.html",
        validate_settings=pdp_settings.clean_product_main_settings, default_settings=_empty_defaults,
        settings_schema=PRODUCT_MAIN_SCHEMA,
        inspector_projection=pdp_settings.project_main_info_order_for_inspector,
        # گالری/قیمت/انتخابِ تنوع/افزودن‌به‌سبد یک کامپوننتِ Alpine واحد
        # است (``x-data="variantSelector(...)"``) — تجزیه‌ی آن به
        # section‌های کوچک‌تر اسکوپِ آن کامپوننت را می‌شکست؛ حذفِ کاملِ آن
        # هم یعنی صفحه‌ی محصول هیچ راهی برایِ خرید ندارد، پس removable=False
        # (دقیقاً همان استدلالِ ``show_cart`` در هدر).
        max_instances=1, duplicable=False, removable=False, category_fa="محصولات",
        page_types=frozenset({PAGE_TYPE_PRODUCT_DETAIL}),
    ),
    "product_description": SectionDefinition(
        key="product_description", label_fa="توضیحات، مشخصات و نظرات", icon="text",
        # V5 (PDP بستهٔ ۱) — حالتِ تب/آکاردئون/پشت‌سرهم، ترتیب/عنوان/نمایشِ بخش‌های واقعی و ظاهر در ``PRODUCT_DESCRIPTION_SCHEMA``؛
        # قاب، رنگ متن/تأکید و سطح از Design Blockِ مشترک. منابعِ داده (توضیح، مشخصات، نظرات، برند) همچنان از page_context.
        capabilities=frozenset({
            "background", "spacing", "design_frame", "design_text",
        }),
        template_name="storefront_builder/sections/product_description.html",
        validate_settings=pdp_settings.clean_product_description_settings, default_settings=_empty_defaults,
        settings_schema=PRODUCT_DESCRIPTION_SCHEMA,
        inspector_projection=pdp_settings.project_description_sections_for_inspector,
        # سه‌تب (توضیحات/مشخصات/نظرات) یک کامپوننتِ Alpine مشترک
        # (``x-data="{ tab: 'desc' }"``) هستند — طبقِ الزامِ صریحِ کار
        # («prefer sensible compositional primitives... may remain one
        # structured block»)، یک بلوکِ واحد می‌مانند، نه سه section جدا.
        max_instances=1, duplicable=False, removable=True, category_fa="محصولات",
        page_types=frozenset({PAGE_TYPE_PRODUCT_DETAIL}),
    ),
    "product_video": SectionDefinition(
        key="product_video", label_fa="ویدئوهای محصول", icon="play-circle",
        capabilities=frozenset({
            "background", "spacing",
        }),
        template_name="storefront_builder/sections/product_video.html",
        validate_settings=_passthrough_dict, default_settings=_empty_defaults,
        max_instances=1, duplicable=False, removable=True, category_fa="محصولات",
        page_types=frozenset({PAGE_TYPE_PRODUCT_DETAIL}),
    ),
    "related_products": SectionDefinition(
        key="related_products", label_fa="محصولات مرتبط", icon="grid",
        capabilities=frozenset({
            "appearance_override", "background", "card", "columns", "columns_visual", "spacing",
        }),
        template_name="storefront_builder/sections/related_products.html",
        validate_settings=_validate_related_products_settings, default_settings=_empty_defaults,
        settings_schema=RELATED_PRODUCTS_SCHEMA,
        max_instances=1, duplicable=False, removable=True, category_fa="محصولات",
        page_types=frozenset({PAGE_TYPE_PRODUCT_DETAIL}),
    ),
    # -------------------------------------------------- Phase 5: بخشِ context-aware صفحه لیست/جستجو
    "product_listing": SectionDefinition(
        key="product_listing", label_fa="فیلتر و گرید محصولات", icon="shopping-bag",
        capabilities=frozenset({
            "appearance_override", "card", "columns", "columns_visual",
        }),
        template_name="storefront_builder/sections/product_listing.html",
        settings_schema=PRODUCT_LISTING_SCHEMA,
        has_settings_form=True,
        validate_settings=_validate_product_listing_settings, default_settings=_empty_defaults,
        # همان دلیلِ product_main: بدونِ این بلوک صفحه‌یِ لیست/جستجو هیچ
        # راهی برایِ دیدنِ کالاها ندارد.
        max_instances=1, duplicable=False, removable=False, category_fa="محصولات",
        page_types=frozenset({PAGE_TYPE_LISTING, PAGE_TYPE_SEARCH}),
    ),
    # -------------------------------------------------- Phase 5: بخش‌های context-aware صفحه کالکشن
    "collection_header": SectionDefinition(
        key="collection_header", label_fa="عنوان و توضیح کالکشن", icon="layers",
        capabilities=frozenset({
            "background", "spacing",
        }),
        template_name="storefront_builder/sections/collection_header.html",
        validate_settings=_passthrough_dict, default_settings=_empty_defaults,
        max_instances=1, duplicable=False, removable=True, category_fa="محصولات",
        page_types=frozenset({PAGE_TYPE_COLLECTION}),
    ),
    "collection_products": SectionDefinition(
        key="collection_products", label_fa="محصولات کالکشن", icon="grid",
        capabilities=frozenset({
            "appearance_override", "card", "columns", "columns_visual",
        }),
        template_name="storefront_builder/sections/collection_products.html",
        validate_settings=_passthrough_dict, default_settings=_empty_defaults,
        max_instances=1, duplicable=False, removable=False, category_fa="محصولات",
        page_types=frozenset({PAGE_TYPE_COLLECTION}),
    ),
    # -------------------------------------------------- Phase 5: بخش‌های context-aware صفحه سبد خرید
    "cart_items": SectionDefinition(
        key="cart_items", label_fa="قلم‌های سبد خرید", icon="shopping-cart",
        capabilities=frozenset(),
        template_name="storefront_builder/sections/cart_items.html",
        validate_settings=_passthrough_dict, default_settings=_empty_defaults,
        # همان استدلالِ product_main: بدونِ این بلوک سبدِ خرید هیچ راهی
        # برایِ دیدن/ویرایشِ قلم‌ها ندارد.
        max_instances=1, duplicable=False, removable=False, category_fa="محصولات",
        page_types=frozenset({PAGE_TYPE_CART}),
    ),
    "cart_summary": SectionDefinition(
        key="cart_summary", label_fa="خلاصه سفارش و تسویه‌حساب", icon="receipt",
        capabilities=frozenset(),
        template_name="storefront_builder/sections/cart_summary.html",
        validate_settings=_passthrough_dict, default_settings=_empty_defaults,
        # حذفِ این بلوک یعنی مشتری راهی برایِ رفتن به تسویه‌حساب ندارد —
        # دقیقاً همان استدلالِ show_cart در هدر.
        max_instances=1, duplicable=False, removable=False, category_fa="محصولات",
        page_types=frozenset({PAGE_TYPE_CART}),
    ),
}


#: Every structural capability a ``SectionDefinition`` may declare. The registry
#: is the ONE place capabilities live: ``SectionDefinition.capabilities`` →
#: ``supports_capability()`` → settings validation wrappers → Inspector schema
#: projection → renderer/Design-Block gating. Design-property capabilities
#: (``design_*``) are owned by ``design_block.DESIGN_CAPABILITIES``.
#:
#: ``responsive`` is the universal baseline: it is added to every definition by
#: ``_finalize_registry`` (the visibility block applies to every section type).
STRUCTURAL_CAPABILITIES = frozenset({
    "responsive",
    "appearance_override",  # trusted ``appearance_overrides`` marker block survives validation
    "background",           # Background Contract block (``settings.background``)
    "background_primary",   # the fill is a primary decision: Inspector shows it in the Basic tab
    "card",                 # product-card block (``settings.card``)
    "columns",              # per-device column counts are stored/validated
    "columns_visual",       # …and actually change the rendered layout (so the control is shown)
    "destination",          # standard link/destination block
    "internal_surface",     # the section owns an inner surface the Design Block can paint
    "layout_height",        # content-height choice (implies layout_width)
    "layout_width",         # content-width choice
    "motion",               # entrance/hover motion block
    "resource_source",      # typed ``source`` (resource picker) field
    "spacing",              # vertical spacing block
})

KNOWN_CAPABILITIES = STRUCTURAL_CAPABILITIES | design_block.design_capability_names()


def sections_with_capability(name: str) -> frozenset[str]:
    """Registry keys whose definition declares ``name`` — the only supported way
    to ask "which section types have X" (never hand-maintain a key list)."""
    return frozenset(key for key, definition in SECTION_REGISTRY.items() if definition.supports_capability(name))


def _with_variant_validation(definition: SectionDefinition, validate_fn):
    """U1B1 §5 — the smallest central write-time validation entry point for
    the generic Variant contract. A pure no-op (returns ``validate_fn``
    completely unwrapped) for the 31 section types with no registered
    ``variants`` — zero added closure/overhead for the common case.

    For a definition WITH variants, wraps ``validate_fn`` so
    ``variant_contract.validate_variant_selection`` runs *after* the
    section's own ``validate_settings`` has already produced its fully
    cleaned dict — never before, and never in place of it. This ordering is
    what makes the wrapper provably backwards-compatible with the three
    proven precedents: their own validators (``_validate_category_grid_settings``
    and siblings) already coerce an invalid ``display_mode`` to a valid one
    *before* this wrapper ever sees the value, so the check below can never
    fire differently for them than it did before U1B1 — it is a redundant,
    inert safety net for those three, and the actual enforcement mechanism
    for any future section that declares ``variants``/``variant_setting_key``
    without its own closed-enum validator. This is intentionally the ONE
    place this rule is enforced — not duplicated into any view/form."""
    if not definition.variants:
        return validate_fn

    def wrapped_validate(raw):
        cleaned = validate_fn(raw)
        if isinstance(cleaned, dict):
            validate_variant_selection(definition, cleaned)
        return cleaned

    return wrapped_validate


def _finalize_registry(base: dict[str, SectionDefinition]) -> dict[str, SectionDefinition]:
    """هر ۱۷ تعریفِ بالا را با پشتیبانیِ ``responsive`` می‌پوشاند و
    ``has_settings_form`` را یکنواخت True می‌کند (فازِ D) — منطقِ
    اختصاصیِ هر نوع (rich_text/image_text/product_section/passthrough)
    در ``_BASE_SECTION_REGISTRY`` بالا کاملاً دست‌نخورده می‌ماند؛ این تابع
    فقط یک لایه‌یِ یکسان روی همه می‌کشد، نه بازنویسیِ تک‌تکِ ۱۷ ورودی.

    ``capabilities``یِ صریحِ هر تعریف تنها مرجعِ قابلیت‌هاست (نامِ ناشناخته
    در import رد می‌شود) و ``variants``/``default_variant`` (اگر تعریف شده)
    اعتبارسنجی می‌شود —
    هیچ‌کدام رفتارِ ``validate_settings``/``default_settings``/رندر را
    تغییر نمی‌دهد.

    U1B1: ``_with_variant_validation`` به‌عنوانِ بیرونی‌ترین لایه اضافه
    می‌شود — یعنی پس از تمامِ لایه‌هایِ بالا (که کلیدهایِ خودشان را
    strip/دوباره اضافه می‌کنند) اجرا می‌شود و رویِ dictِ کاملاً پاک‌شده
    کار می‌کند، نه رویِ ورودیِ خام."""
    finalized = {}
    for key, definition in base.items():
        validate_variants(definition.variants, default_variant=definition.default_variant)
        capabilities = definition.capabilities | {"responsive", "canvas_size"}
        unknown = capabilities - KNOWN_CAPABILITIES
        if unknown:
            raise ValueError(f"{key}: unknown capability {sorted(unknown)!r}")
        if "layout_height" in capabilities and "layout_width" not in capabilities:
            raise ValueError(f"{key}: layout_height requires layout_width")
        validate_fn, default_fn = _with_resource_source(key, capabilities, definition.validate_settings, definition.default_settings)
        validate_fn, default_fn = _with_destination(capabilities, validate_fn, default_fn)
        validate_fn, default_fn = _with_responsive(capabilities, validate_fn, default_fn)
        validate_fn, default_fn = _with_motion(capabilities, validate_fn, default_fn)
        validate_fn, default_fn = _with_card(capabilities, validate_fn, default_fn)
        validate_fn, default_fn = _with_layout(capabilities, validate_fn, default_fn)
        validate_fn, default_fn = _with_background(capabilities, validate_fn, default_fn)
        validate_fn, default_fn = _with_spacing(capabilities, validate_fn, default_fn)
        validate_fn, default_fn = _with_design(capabilities, validate_fn, default_fn)
        validate_fn, default_fn = _with_appearance_overrides(capabilities, validate_fn, default_fn)
        validate_fn = _with_variant_validation(definition, validate_fn)
        # Phase 5 Task 4 (remediation R1b) — project the generic background
        # picker field onto the schema for every schema-enabled background-aware
        # section, the single canonical source (mirrors the _with_background
        # validator wrapper applied above).
        projected_schema = definition.settings_schema
        if "card" in capabilities:
            schema = projected_schema or SettingsSchema(fields=())
            projected_schema = dataclasses.replace(schema, fields=(*schema.fields, *CARD_PRESENTATION_FIELDS))
        projected_schema = _with_design_schema_field(capabilities, projected_schema)
        projected_schema = _with_background_schema_field(capabilities, projected_schema)
        finalized[key] = dataclasses.replace(
            definition, validate_settings=validate_fn, default_settings=default_fn, has_settings_form=True,
            capabilities=capabilities,
            settings_schema=projected_schema,
        )
    return finalized


SECTION_REGISTRY: dict[str, SectionDefinition] = _finalize_registry(_BASE_SECTION_REGISTRY)


class UnknownSectionTypeError(ValueError):
    def __init__(self, section_key: str):
        super().__init__(f"نوع بخش «{section_key}» در Section Registry ثبت نشده است")
        self.section_key = section_key


def get_definition(section_key: str) -> SectionDefinition:
    """تعریف یک section را برمی‌گرداند؛ اگر کلید نامعتبر باشد رد می‌کند.

    این تنها نقطه‌ورودی مجاز برای resolve کردن یک section_key به template
    است — هرگز مستقیماً از ``SECTION_REGISTRY`` در سرویس‌ها/ویوها resolve
    نکنید، همیشه از این تابع عبور کنید تا کلید ناشناخته همیشه fail-closed رد شود.
    """
    try:
        return SECTION_REGISTRY[section_key]
    except KeyError:
        raise UnknownSectionTypeError(section_key) from None


def list_definitions() -> list[SectionDefinition]:
    return list(SECTION_REGISTRY.values())


def list_library_groups(page_type: str | None = None) -> list[tuple[str, list[SectionDefinition]]]:
    """کتابخانه‌ی «افزودن بخش جدید» (چکپوینتِ ۱۰)، گروه‌بندی‌شده در پنج
    دسته‌ی کسب‌وکاریِ ثابت (``SECTION_LIBRARY_CATEGORIES``) — نوع‌هایِ
    ``hidden_from_library`` هرگز اینجا ظاهر نمی‌شوند (نمونه‌های موجودشان
    هم‌چنان از ``list_definitions()`` کامل resolve می‌شوند). گروه‌هایِ
    خالی حذف می‌شوند تا هرگز یک آکاردئونِ بی‌محتوا نشان داده نشود.

    Phase 5: اگر ``page_type`` داده شود، فقط انواعی که ``page_types``شان
    شاملِ آن صفحه است نمایش داده می‌شوند (مثلاً ``product_main`` هرگز در
    کتابخانه‌ی صفحه‌یِ Cart دیده نمی‌شود) — این فقط لایه‌ی UI است؛ رد
    واقعیِ ترکیبِ نامعتبر همیشه سمتِ سرور در ``is_section_allowed_on_page``
    انجام می‌شود، نه اینجا."""
    groups: list[tuple[str, list[SectionDefinition]]] = []
    for category in SECTION_LIBRARY_CATEGORIES:
        members = [
            d for d in SECTION_REGISTRY.values()
            if d.category_fa == category and not d.hidden_from_library
            and (page_type is None or page_type in d.page_types)
        ]
        if members:
            groups.append((category, members))
    return groups


def is_valid_section_key(section_key: str) -> bool:
    return section_key in SECTION_REGISTRY


def is_section_allowed_on_page(section_key: str, page_type: str) -> bool:
    """تکِ نقطه‌ی ورودیِ اجباریِ سمتِ سرور برایِ اعتبارسنجیِ ترکیبِ
    section/page — Phase 5. کلیدِ ناشناخته همیشه ``False`` برمی‌گرداند
    (fail-closed)، نه پرتاب کردنِ خطا؛ فراخوان (``storefront_section_add``)
    خودش پیش از این تابع کلیدِ نامعتبر را جدا رد می‌کند."""
    definition = SECTION_REGISTRY.get(section_key)
    if definition is None:
        return False
    return page_type in definition.page_types
