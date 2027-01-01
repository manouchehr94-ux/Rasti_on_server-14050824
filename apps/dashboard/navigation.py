"""Merchant-admin information architecture — the single source of truth.

Two-level model:

* **Level 1** — the main sidebar: nine major work areas (``SECTIONS``).
* **Level 2** — section tabs: the related screens of the *current* section,
  rendered as a horizontal tab bar next to the page header.

Everything the shell renders (sidebar, tab bar, the ``Ctrl + K`` command
palette's destinations and path labels) is derived from this module, so the
three can never drift apart. Nothing here owns a URL, a view or a permission:

* every destination is an existing ``dashboard:*`` route (``Tab.url_name``);
* visibility reuses the ``can_*`` flags that
  ``apps.dashboard.context_processors.merchant_permissions`` already computes
  from the request's ``StoreMembership`` — a tab (and a whole section whose
  tabs are all hidden) is never rendered for a user who cannot open it.
  The views keep enforcing permissions themselves; this module only decides
  what to *show*;
* which tab/section is "active" is decided from the resolved URL name (plus a
  few query-string refinements), so detail/edit/POST-redisplay pages light up
  the tab of the list they belong to without the views knowing anything.

Pure Python — no database access — so it is cheap and trivially testable.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping, Optional

from django.urls import reverse

# Score weights for the URL-name matcher (higher wins).
_EXACT = 1000
_GET_BONUS = 500


@dataclass(frozen=True)
class Match:
    """One way a tab claims a resolved URL name.

    ``names``    exact ``url_name`` values.
    ``prefixes`` ``url_name`` prefixes (longest prefix wins across tabs).
    ``get``      required query-string values, ``{param: (allowed, ...)}``.
    ``get_not``  query-string values that disqualify the match.
    """

    names: tuple = ()
    prefixes: tuple = ()
    get: Optional[Mapping[str, tuple]] = None
    get_not: Optional[Mapping[str, tuple]] = None


@dataclass(frozen=True)
class SubTab:
    """Level-3 screen inside a Level-2 tab (e.g. «مالی و پرداخت» → «مالیات»). Same rules as ``Tab``: a real ``dashboard:*`` route,
    optional permission flags, optional match rules; it never owns a view or a permission."""

    key: str
    label: str
    url_name: str
    perms: tuple = ()
    query: str = ""
    matches: tuple = ()
    keywords: str = ""


@dataclass(frozen=True)
class Tab:
    key: str
    label: str
    url_name: str
    perms: tuple = ()  # any-of context flags; empty = always visible
    query: str = ""  # e.g. "?kind=campaigns"
    matches: tuple = ()
    pages: tuple = ()  # legacy ``active_page`` values — last-resort fallback
    pages_first: tuple = ()  # ``active_page`` values that outrank URL names
    keywords: str = ""  # extra command-palette search terms
    badge: str = ""  # context variable holding a count to show (hidden if 0)
    children: tuple = ()  # SubTab entries shown as the Level-3 bar while this tab is active


@dataclass(frozen=True)
class Section:
    key: str
    label: str
    tabs: tuple
    icon: str = ""  # key of the sidebar glyph (see ``_admin_sidebar.html``)
    badge: str = ""  # context variable holding a count to show on the sidebar
    default_tab: str = ""  # optional preferred landing tab key when clicking the sidebar section


@dataclass(frozen=True)
class PaletteExtra:
    """Command-palette-only destinations (deep links that are not tabs)."""

    title: str
    path: str
    url_name: str
    query: str = ""
    perms: tuple = ()
    keywords: str = ""
    icon: str = "↗"


def _m(*names, prefix=(), get=None, get_not=None):
    if isinstance(prefix, str):
        prefix = (prefix,)
    return Match(names=tuple(names), prefixes=tuple(prefix), get=get, get_not=get_not)


#: ``?section=`` values of the settings route that are NOT «اطلاعات فروشگاه».
_INTEGRATION_VIEWS = ("seo", "analytics", "torob", "enamad", "future")
_OTHER_SETTINGS_SECTIONS = ("domain", "finance", "payment-config", "unpaid-orders", "delivery-payment", "sms", "integrations")

SECTIONS: tuple = (
    Section(
        key="dashboard", label="داشبورد", icon="grid",
        tabs=(
            Tab("dashboard", "نمای کلی", "dashboard",
                matches=(_m("dashboard", "sales-chart"),), pages=("dashboard",),
                keywords="خانه داشبورد فروش امروز سفارش امروز"),
        ),
    ),
    # RastiSi Vision Studio — its own one-click entry. The route name is ``vision-studio`` (no ``storefront-builder-`` prefix), so it never
    # shares an active state with the older «ظاهر و طراحی» / «ساختار صفحه‌ها» tabs of «فروشگاه», which stay exactly as they were.
    Section(
        key="studio", label="استودیو طراحی", icon="studio",
        tabs=(
            Tab("storefront-design", "استودیو طراحی", "storefront-builder-r4-v4",
                perms=("can_use_r4_v4_studio",),
                matches=(_m("storefront-builder-r4-v4", get_not={"panel": ("appearance", "structure")}),),
                pages=("storefront_design_v4",),
                keywords="استودیو طراحی فروشگاه گالری قالب کتابخانه خصوصی ساخت قالب اختصاصی storefront design studio"),
            Tab("vision-studio", "استودیو ویژن", "vision-studio",
                perms=("can_use_legacy_vision_studio",),
                matches=(_m("vision-studio", prefix="vision-studio-"),), pages=("vision_studio",),
                keywords="استودیو طراحی ویژن فروشگاه vision studio ویرایشگر"),
        ),
    ),
    Section(
        key="orders", label="سفارش‌ها", icon="bag", badge="nav_pending_order_count",
        tabs=(
            Tab("orders", "همه سفارش‌ها", "order-list", perms=("can_view_orders",),
                matches=(_m(prefix="order-"),), pages=("orders",),
                keywords="سفارش سفارشات سفارش جدید پردازش order"),
            Tab("card-transfers", "بررسی کارت‌به‌کارت", "card-transfer-list", perms=("can_review_card_transfer",),
                matches=(_m(prefix="card-transfer-"),), pages=("card-transfers",),
                keywords="کارت به کارت کارت‌به‌کارت واریز رسید تأیید پرداخت card transfer"),
            Tab("returns", "مرجوعی‌ها", "return-list", perms=("can_view_returns",),
                matches=(_m(prefix="return-"),), pages=("returns",),
                keywords="مرجوعی بازگشت کالا مرجوع return"),
        ),
    ),
    Section(
        key="products", label="کالاها", icon="box",
        tabs=(
            Tab("products", "همه کالاها", "product-list", perms=("can_view_products",),
                matches=(_m(prefix="product-"),), pages=("products",), badge="nav_product_count",
                keywords="کالا محصول محصولات ویرایش محصول product"),
            Tab("categories", "دسته‌بندی‌ها", "category-list", perms=("can_manage_categories",),
                matches=(_m(prefix="category-"),), pages=("categories",),
                keywords="دسته دسته بندی گروه بندی کالاها category"),
            Tab("brands", "برندها", "brand-list", perms=("can_manage_brands",),
                matches=(_m(prefix="brand-"),), pages=("brands",), keywords="برند مارک brand"),
            Tab("attributes", "ویژگی‌ها", "attribute-list", perms=("can_manage_attributes",),
                matches=(_m(prefix="attribute-"),), pages=("attributes",),
                keywords="ویژگی مشخصات attribute"),
            Tab("inventory", "موجودی", "inventory-list", perms=("can_manage_inventory",),
                matches=(_m(prefix="inventory-"),), pages=("inventory",),
                keywords="انبار موجودی دفتر موجودی stock inventory"),
            Tab("warehouses", "انبارها", "warehouse-list", perms=("can_view_warehouses",),
                matches=(_m(prefix="warehouse-"),), pages=("warehouses",),
                keywords="انبار انبارها warehouse"),
            Tab("reservations", "رزرو موجودی", "reservation-list", perms=("can_view_reservations",),
                matches=(_m(prefix="reservation-"),), pages=("reservations",),
                keywords="رزرو موجودی رزرو سفارش reservation"),
            Tab("transfers", "انتقال انبار", "transfer-list", perms=("can_view_transfers",),
                matches=(_m(prefix="transfer-"),), pages=("transfers",),
                keywords="انتقال انبار حواله transfer"),
        ),
    ),
    Section(
        key="finance", label="فاکتورها و مالی", icon="receipt",
        tabs=(
            Tab("invoices", "فاکتورها", "invoice-list", perms=("can_view_orders",),
                matches=(_m(prefix="invoice-"),), pages=("invoices",),
                keywords="فاکتور صورتحساب invoice"),
            Tab("payments", "پرداخت‌ها", "payment-list", perms=("can_view_orders",),
                matches=(_m("payment-list", "payment-table"),), pages=("payments",),
                keywords="پرداخت تراکنش درگاه payment"),
            Tab("payment-reconciliations", "تطبیق پرداخت‌ها", "payment-reconciliations",
                perms=("can_view_orders",),
                matches=(_m(prefix="payment-reconciliation"),), pages=("payment-reconciliations",),
                keywords="تطبیق پرداخت مغایرت reconciliation"),
        ),
    ),
    Section(
        key="customers", label="مشتریان", icon="users",
        tabs=(
            Tab("customers", "مشتریان", "customer-list", perms=("can_view_customers",),
                matches=(_m(prefix="customer-"),), pages=("customers",),
                keywords="مشتری مشتریان برچسب مشتری customer"),
            Tab("segments", "سگمنت‌ها", "segment-list", perms=("can_view_segments",),
                matches=(_m(prefix="segment-"),), pages=("segments",),
                keywords="سگمنت بخش بندی مشتریان segment"),
        ),
    ),
    Section(
        key="marketing", label="بازاریابی", icon="target",
        tabs=(
            Tab("campaigns", "کمپین‌ها", "campaign-list", perms=("can_view_coupons",),
                query="?kind=campaigns",
                matches=(_m("campaign-list", get={"kind": ("campaigns",)}), _m(prefix="campaign-")),
                pages=("campaigns",), pages_first=("campaigns",),
                keywords="کمپین کمپین تخفیف تخفیف هوشمند campaign"),
            Tab("occasions", "مناسبت‌ها و هدیه‌ها", "campaign-list", perms=("can_view_coupons",),
                query="?kind=occasions",
                matches=(_m("campaign-list", get={"kind": ("occasions",)}),),
                pages=("occasions",), pages_first=("occasions",),
                keywords="تولد مناسبت هدیه سالگرد birthday occasion"),
            Tab("coupons", "کدهای تخفیف", "coupon-list", perms=("can_view_coupons",),
                matches=(_m(prefix="coupon-"),), pages=("coupons",),
                keywords="تخفیف کوپن کد تخفیف جشنواره coupon"),
            # NOTE: messaging/notifications management now lives in ONE canonical place — Settings → «پیام‌رسانی»
            # (the ``messaging`` tab below). To avoid a second competing admin structure in the sidebar, the Marketing
            # shortcut is a command-palette deep link (see PALETTE_EXTRAS: «پیام‌رسانی (اعلان‌ها و پیام‌ها)») rather than a
            # duplicate sidebar tab. Merchants still reach it from campaigns via that shortcut and from Settings directly.
        ),
    ),
    Section(
        key="store", label="فروشگاه", icon="palette", default_tab="collections",
        tabs=(
            # V4 is the single normal authoring UI; clicking «فروشگاه» opens the management hub with all 10 tabs visible.
            Tab("appearance", "ظاهر و طراحی", "storefront-builder-r4-v4",
                perms=("can_manage_storefront_layout",), query="?panel=appearance",
                matches=(
                    _m("storefront-builder-r4-v4", get={"panel": ("appearance",)}),
                    _m("storefront-builder-r4-editor", get={"panel": ("appearance",)}),
                    _m("storefront-builder-apply-preset"),
                ),
                keywords="ظاهر رنگ پالت فونت استایل appearance palette"),
            Tab("builder", "ساختار صفحه‌ها", "storefront-builder-r4-v4",
                perms=("can_manage_storefront_layout",), query="?panel=structure",
                matches=(
                    _m("storefront-builder-r4-v4", get={"panel": ("structure",)}),
                    _m(prefix="storefront-builder-", get_not={"panel": ("appearance",)}),
                ), pages=("storefront_builder",),
                keywords="سازنده فروشگاه سازنده storefront builder ساختار صفحه طراحی صفحه سکشن section هیرو ادیتور استودیو"),
            Tab("templates", "قالب‌های آماده", "storefront-builder-templates",
                perms=("can_manage_storefront_layout",),
                matches=(_m("storefront-builder-templates", "storefront-builder-template-live-preview",
                            "storefront-builder-r4-switch-template"),),
                keywords="قالب تم template ready آماده"),
            Tab("sliders", "مدیریت اسلایدرها", "storefront-builder-sliders",
                perms=("can_manage_storefront_layout",),
                matches=(_m(
                    "storefront-builder-sliders",
                    "storefront-builder-section-media-list",
                    "storefront-builder-section-media-list-stable",
                    "storefront-builder-section-media-add",
                    "storefront-builder-section-media-add-stable",
                    "storefront-builder-section-media-edit",
                    "storefront-builder-section-media-edit-stable",
                ),),
                pages=("storefront_sliders",),
                keywords="اسلایدر اسلایدرها مدیریت اسلایدرها اسلاید هیرو hero slider slides"),
            Tab("section-media", "رسانه‌های بخش‌ها", "storefront-builder-media-hub",
                perms=("can_manage_storefront_layout",),
                matches=(_m("storefront-builder-media-hub"),),
                pages=("storefront_media_hub",),
                keywords="رسانه‌های بخش‌ها مرکز رسانه بنر استوری اسلایدر اختصاصی section media hub"),
            Tab("design-history", "تاریخچه نسخه‌های طراحی", "storefront-builder-history",
                perms=("can_manage_storefront_layout",),
                matches=(_m("storefront-builder-history", "storefront-builder-r4-restore"),),
                pages=("storefront_history",),
                keywords="تاریخچه نسخه نسخه‌های طراحی بازگردانی restore history versions"),
            Tab("collections", "کالکشن‌ها", "collection-list", perms=("can_manage_collections",),
                matches=(_m(prefix="collection-"),), pages=("collections",),
                keywords="کالکشن مجموعه محصولات collection"),
            Tab("content", "محتوا", "page-list", perms=("can_manage_content",),
                matches=(_m(prefix="page-"),), pages=("pages",),
                keywords="محتوا صفحه صفحات بلاگ content"),
            Tab("journal", "مجله", "journal-list", perms=("can_manage_content",),
                matches=(_m(prefix="journal-"),), pages=("journal",),
                keywords="مجله مقاله مقالات بلاگ وبلاگ کاور journal blog"),
            Tab("homepage", "رسانه‌های مشترک فروشگاه", "hero-list", perms=("can_manage_content",),
                matches=(_m(prefix=("hero-", "banner-")),),
                pages=("homepage",),
                keywords="رسانه مشترک پیش‌فرض اسلاید بنر هیرو تصاویر فروشگاه مدیریت مستقیم homepage banner slider media hub"),
            Tab("popups", "اطلاعیه‌های پاپ‌آپ", "popup-list", perms=("can_manage_content",),
                matches=(_m(prefix="popup-"),), pages=("popup_campaigns",),
                keywords="پاپ آپ اطلاعیه تخفیف یلدا پیام popup campaign"),
            Tab("menus", "منوها", "menu-list", perms=("can_manage_content",),
                matches=(_m(prefix="menu-"),), pages=("menus",),
                keywords="منو مگامنو منوها navigation menu"),
            Tab("footer", "فوتر", "footer-settings", perms=("can_manage_content",),
                matches=(_m(prefix="footer-"),), pages=("footer",),
                keywords="فوتر پایین صفحه نماد اعتماد footer"),
            Tab("social", "شبکه‌های اجتماعی", "social-link-list", perms=("can_manage_content",),
                matches=(_m(prefix="social-link-"),), pages=("social_links",),
                keywords="شبکه اجتماعی اینستاگرام تلگرام social"),
        ),
    ),
    Section(
        key="reports", label="گزارش‌ها", icon="chart",
        tabs=(
            Tab("reports", "گزارش‌های حرفه‌ای", "report-list", perms=("can_view_reports",),
                matches=(_m(prefix="report-"),), pages=("reports",),
                keywords="گزارش آمار فروش تحلیل report"),
            Tab("audit-log", "گزارش رخدادها", "audit-log-list", perms=("can_view_audit_log",),
                matches=(_m(prefix="audit-log-"),), pages=("audit-log",),
                keywords="رخداد لاگ تاریخچه تغییرات audit log"),
        ),
    ),
    # Settings — ONE category bar (no duplicated labels). Tax and shipping stay single-editor screens; every other page only summarises
    # them and links to the editor. Legacy ``?section=…`` links keep resolving through the same ``settings`` route.
    Section(
        key="settings", label="تنظیمات", icon="gear",
        tabs=(
            Tab("settings-general", "اطلاعات فروشگاه", "settings", perms=("can_manage_settings",), query="?section=general",
                matches=(
                    _m("settings", get_not={"section": _OTHER_SETTINGS_SECTIONS}),
                    _m(prefix="settings-"),
                ),
                pages=("settings",),
                keywords="تنظیمات اطلاعات فروشگاه نام شعار لوگو تماس صنف settings",
                children=(
                    SubTab("general", "اطلاعات عمومی", "settings", perms=("can_manage_settings",), query="?section=general",
                           matches=(_m("settings", get_not={"section": ("industry",) + _OTHER_SETTINGS_SECTIONS}), _m(prefix="settings-")),
                           keywords="نام فروشگاه شعار لوگو فاوآیکون تماس آدرس"),
                    SubTab("industry", "صنف فروشگاه", "settings", perms=("can_manage_settings",), query="?section=industry",
                           matches=(_m("settings", get={"section": ("industry",)}),),
                           keywords="صنف الگوی کاتالوگ نصب قالب صنف industry"),
                )),
            Tab("settings-domain", "دامنه و آدرس", "settings", perms=("can_manage_settings",), query="?section=domain",
                matches=(_m("settings", get={"section": ("domain",)}),),
                keywords="دامنه اختصاصی آدرس فروشگاه dns ssl اتصال دامنه domain"),
            Tab("settings-finance", "مالی و پرداخت", "settings", perms=("can_manage_settings", "can_view_tax_settings"),
                query="?section=finance",
                matches=(
                    _m("settings", get={"section": ("finance", "payment-config", "unpaid-orders")}),
                    _m("settings-finance", "settings-gift-wrap", "settings-order-expiry", "gift-wrap-products", "gift-wrap-product-update",
                       prefix=("settings-gateway", "tax-")),
                ),
                pages=("tax",),
                keywords="مالی پرداخت درگاه مالیات کادوپیچی finance payment tax",
                children=(
                    SubTab("finance-overview", "نمای کلی مالی", "settings", perms=("can_manage_settings",), query="?section=finance",
                           matches=(_m("settings", get={"section": ("finance",)}), _m("settings-finance", "settings-gift-wrap",
                                    "gift-wrap-products", "gift-wrap-product-update")),
                           keywords="آستانه ارسال رایگان کادوپیچی خلاصه مالیات"),
                    SubTab("payment-config", "درگاه‌های پرداخت", "settings", perms=("can_manage_settings",), query="?section=payment-config",
                           matches=(_m("settings", get={"section": ("payment-config",)}), _m(prefix="settings-gateway")),
                           keywords="درگاه پرداخت زیبال کارت به کارت پرداخت در محل gateway"),
                    SubTab("tax", "مالیات", "tax-settings", perms=("can_view_tax_settings",),
                           matches=(_m(prefix="tax-"),),
                           keywords="مالیات ارزش افزوده نرخ دسته مالیاتی tax"),
                    SubTab("unpaid-orders", "سفارش‌های پرداخت‌نشده", "settings", perms=("can_manage_settings",), query="?section=unpaid-orders",
                           matches=(_m("settings", get={"section": ("unpaid-orders",)}), _m("settings-order-expiry")),
                           keywords="لغو خودکار سفارش پرداخت نشده انقضا مهلت پرداخت"),
                )),
            Tab("shipping", "ارسال و تحویل", "shipping-setup", perms=("can_view_shipping_settings",),
                matches=(_m(prefix="shipping-"), _m("settings", get={"section": ("delivery-payment",)})), pages=("shipping",),
                keywords="ارسال تحویل پست روش ارسال هزینه ارسال پس کرایه shipping",
                children=(
                    SubTab("shipping-methods", "روش‌های ارسال", "shipping-setup", perms=("can_view_shipping_settings",),
                           matches=(_m(prefix="shipping-"),), keywords="روش ارسال هزینه آستانه ارسال رایگان پس کرایه دریافت حضوری"),
                    SubTab("delivery-summary", "خلاصه ارسال و درگاه", "settings", perms=("can_manage_settings",), query="?section=delivery-payment",
                           matches=(_m("settings", get={"section": ("delivery-payment",)}),),
                           keywords="خلاصه ارسال درگاه پرداخت"),
                )),
            # Canonical «پیام‌رسانی» — the single Messaging management center under Settings. Its landing is the real
            # ``settings-messaging`` route; the five subsections are its Level-3 children (each an existing working view).
            # The Marketing «اعلان‌ها و پیام‌ها» tab is only a shortcut into the same experience, not a second system.
            Tab("messaging", "پیام‌رسانی", "settings-messaging", perms=("can_manage_settings",),
                matches=(
                    _m("settings-messaging"),
                    _m(prefix="notification-"),
                    _m("settings", get={"section": ("sms",)}),
                    _m(prefix=("settings-sms", "settings-smsrasti", "sms-")),
                ),
                keywords="پیام‌رسانی اعلان پیام قالب پیامک ایمیل sms اس ام اس اعتبار فرستنده دامنه تاریخچه صف ارسال messaging notification",
                children=(
                    SubTab("messaging-home", "مرکزِ پیام‌رسانی", "settings-messaging", perms=("can_manage_settings",),
                           matches=(_m("settings-messaging"),),
                           keywords="مرکز پیام‌رسانی نمای کلی خلاصه"),
                    SubTab("messaging-templates", "رویدادها و قالب‌ها", "notification-templates", perms=("can_manage_settings",),
                           matches=(_m("notification-templates", "notification-template-edit", "notification-template-preview",
                                       "notification-template-test"),),
                           keywords="رویداد قالب پیامک ایمیل متن ویرایش رویدادها"),
                    SubTab("messaging-channels", "کانال‌های ارسال", "notification-channels", perms=("can_manage_settings",),
                           matches=(_m("notification-channels"),),
                           keywords="کانال روشن خاموش فعال غیرفعال پیامک ایمیل مستقل"),
                    SubTab("messaging-sender", "فرستنده‌ی ایمیل و دامنه", "notification-sender", perms=("can_manage_settings",),
                           matches=(_m("notification-sender", "notification-sender-retry"),),
                           keywords="فرستنده ایمیل دامنه dkim تأیید فرستنده sender"),
                    SubTab("messaging-sms", "سرویس پیامک و اعتبار", "settings", perms=("can_manage_settings",), query="?section=sms",
                           matches=(_m("settings", get={"section": ("sms",)}), _m(prefix=("settings-sms", "settings-smsrasti", "sms-"))),
                           keywords="پیامک sms اعتبار درگاه گیت‌وی اندروید روش ارسال اعتبار پیامکی"),
                    SubTab("messaging-history", "تاریخچه و صف ارسال", "notification-history", perms=("can_manage_settings",),
                           matches=(_m(prefix="notification-history"),),
                           keywords="تاریخچه صف ارسال وضعیت تحویل برگشت خطا delivery history"),
                )),
            Tab("integrations", "یکپارچه‌سازی‌ها", "settings", perms=("can_manage_settings",), query="?section=integrations",
                matches=(_m("settings", get={"section": ("integrations",)}), _m(prefix="settings-integration")),
                keywords="اینماد ترب گوگل آنالیتیکس تگ منیجر پیکسل یکپارچه‌سازی integrations",
                children=(
                    SubTab("integrations-overview", "نمای کلی", "settings", perms=("can_manage_settings",), query="?section=integrations",
                           matches=(_m("settings", get={"section": ("integrations",)}, get_not={"view": _INTEGRATION_VIEWS}),
                                    _m(prefix="settings-integration")),
                           keywords="نمای کلی یکپارچه‌سازی‌ها خلاصه وضعیت اقدام لازم"),
                    SubTab("integrations-seo", "جست‌وجو و سئو", "settings", perms=("can_manage_settings",), query="?section=integrations&view=seo",
                           matches=(_m("settings", get={"section": ("integrations",), "view": ("seo",)}),),
                           keywords="سئو جست‌وجو گوگل بینگ سایت‌مپ سرچ کنسول ایندکس ایندکس‌ناو seo"),
                    SubTab("integrations-analytics", "آمار و تبلیغات", "settings", perms=("can_manage_settings",), query="?section=integrations&view=analytics",
                           matches=(_m("settings", get={"section": ("integrations",), "view": ("analytics",)}),),
                           keywords="آمار تبلیغات گوگل آنالیتیکس ga4 تگ منیجر gtm پیکسل متا اینستاگرام رضایت کوکی"),
                    SubTab("integrations-torob", "ترب", "settings", perms=("can_manage_settings",), query="?section=integrations&view=torob",
                           matches=(_m("settings", get={"section": ("integrations",), "view": ("torob",)}),),
                           keywords="ترب torob مقایسه قیمت آمادگی کالاها"),
                    SubTab("integrations-enamad", "اینماد", "settings", perms=("can_manage_settings",), query="?section=integrations&view=enamad",
                           matches=(_m("settings", get={"section": ("integrations",), "view": ("enamad",)}),),
                           keywords="اینماد enamad نماد اعتماد متاتگ"),
                    SubTab("integrations-future", "امکانات آینده", "settings", perms=("can_manage_settings",), query="?section=integrations&view=future",
                           matches=(_m("settings", get={"section": ("integrations",), "view": ("future",)}),),
                           keywords="امکانات آینده مرچنت سنتر بینگ وبمستر فید"),
                )),
            Tab("data-transfer", "ورود و خروج اطلاعات", "import-list", perms=("can_view_imports", "can_view_exports"),
                matches=(_m(prefix=("import-", "export-")),), pages=("imports", "exports"),
                keywords="ورود اطلاعات اکسل آپلود بارگذاری فایل ورود کالا موجودی خروج خروجی دانلود import export",
                children=(
                    SubTab("imports", "ورود اطلاعات", "import-list", perms=("can_view_imports",), matches=(_m(prefix="import-"),),
                           keywords="ورود گروهی کالا اکسل قالب نمونه import"),
                    SubTab("exports", "خروج اطلاعات", "export-list", perms=("can_view_exports",), matches=(_m(prefix="export-"),),
                           keywords="خروجی اکسل دانلود export"),
                )),
            Tab("staff-provision", "ثبت کاربر جدید", "staff-provision", perms=("can_provision_staff",),
                matches=(_m("staff-provision"),), keywords="ثبت کاربر عضو جدید"),
            Tab("team", "تیم و اعضا", "staff-list", perms=("can_manage_staff",),
                matches=(_m(prefix="staff-"),), pages=("staff",),
                keywords="اعضا تیم کارمند دعوت‌نامه نقش دسترسی staff team roles invitations",
                children=(
                    SubTab("team-members", "اعضای تیم", "staff-list", perms=("can_manage_staff",),
                           matches=(_m(prefix="staff-", get_not={"status": ("invited",), "view": ("roles",)}),),
                           keywords="اعضا تیم کارمند staff"),
                    SubTab("team-invitations", "دعوت‌نامه‌ها", "staff-list", perms=("can_manage_staff",), query="?status=invited",
                           matches=(_m("staff-list", get={"status": ("invited",)}),),
                           keywords="دعوت دعوت‌نامه عضو جدید invitation invited"),
                    SubTab("team-roles", "نقش‌ها و دسترسی‌ها", "staff-list", perms=("can_manage_staff",), query="?view=roles",
                           matches=(_m("staff-list", get={"view": ("roles",)}),),
                           keywords="نقش دسترسی مجوز roles permissions"),
                )),
            Tab("subscription", "اشتراک و صورتحساب", "subscription-overview",
                perms=("can_view_subscription", "can_view_billing", "can_view_usage"),
                matches=(_m(prefix=("subscription-", "billing-", "usage-", "platform-checkout")),),
                pages=("subscription", "billing", "usage"),
                keywords="اشتراک پلن خرید تمدید ارتقا صورتحساب فاکتور پرداخت مصرف سقف تاریخچه subscription billing usage plan",
                children=(
                    SubTab("subscription-current", "اشتراک فعلی", "subscription-overview", perms=("can_view_subscription",),
                           matches=(_m("subscription-overview"),), keywords="اشتراک فعلی وضعیت دوره آزمایشی trial subscription"),
                    SubTab("subscription-plans", "خرید، تغییر یا تمدید پلن", "subscription-plans", perms=("can_change_subscription",),
                           matches=(_m("subscription-plans", "subscription-plan-preview", "subscription-plan-execute"),),
                           keywords="خرید اشتراک تغییر پلن ارتقا تمدید plan upgrade buy"),
                    SubTab("billing", "صورتحساب‌ها و پرداخت‌ها", "billing-overview", perms=("can_view_billing",),
                           matches=(_m(prefix=("billing-", "platform-checkout")),),
                           keywords="صورتحساب فاکتور پرداخت اشتراک billing invoice"),
                    SubTab("usage", "مصرف و سقف‌ها", "usage-overview", perms=("can_view_usage",),
                           matches=(_m(prefix="usage-"),), keywords="مصرف سقف محدودیت usage limits"),
                    SubTab("subscription-history", "تاریخچه اشتراک", "subscription-history", perms=("can_view_subscription",),
                           matches=(_m(prefix="subscription-"),), keywords="تاریخچه اشتراک رویداد history"),
                )),
        ),
    ),
)

# Deep links for the command palette that are not tabs themselves.
PALETTE_EXTRAS: tuple = (
    PaletteExtra("لوگو", "فروشگاه ← ظاهر و طراحی ← هدر ← لوگو", "storefront-builder-r4-v4",
                 "?panel=header&focus=logo", ("can_manage_storefront_layout",),
                 "لوگو آرم نشان فروشگاه logo header", "R"),
    PaletteExtra("لوگو و فاوآیکون", "تنظیمات ← اطلاعات فروشگاه ← لوگو", "settings",
                 "?section=general", ("can_manage_settings",),
                 "لوگو آرم نشان فاوآیکون فروشگاه logo favicon", "R"),
    PaletteExtra("هدر فروشگاه", "فروشگاه ← ظاهر و طراحی ← هدر", "storefront-builder-r4-v4",
                 "?panel=header", ("can_manage_storefront_layout",),
                 "هدر سربرگ جستجو سبد حساب کاربری header", "⌃"),
    PaletteExtra("فوتر فروشگاه", "فروشگاه ← ظاهر و طراحی ← فوتر", "storefront-builder-r4-v4",
                 "?panel=footer", ("can_manage_storefront_layout",),
                 "فوتر پایین صفحه شبکه اجتماعی footer", "⌄"),
    PaletteExtra("گزارش پیامک‌ها", "پیام‌رسانی ← تاریخچه و صف ارسال ← گزارش پیامک", "sms-log-list", "",
                 ("can_manage_settings",),
                 "پیامک sms گزارش لاگ پیامک ارسال شده ناموفق retry", "≡"),
    PaletteExtra("صندوق خروجی پیامک", "پیام‌رسانی ← تاریخچه و صف ارسال ← صندوق خروجی", "sms-outbox-list", "",
                 ("can_manage_settings",),
                 "پیامک sms صندوق خروجی صف ارسال outbox", "⇢"),
    # Marketing shortcut into the canonical Messaging center (kept as a shortcut, not a second sidebar tab).
    PaletteExtra("پیام‌رسانی (اعلان‌ها و پیام‌ها)", "بازاریابی ← پیام‌رسانی", "settings-messaging", "",
                 ("can_manage_settings",), "پیام‌رسانی اعلان پیام قالب پیامک ایمیل مرکز پیام messaging notification", "✉"),
    PaletteExtra("تاریخچه اعلان‌ها", "پیام‌رسانی ← تاریخچه و صف ارسال", "notification-history", "",
                 ("can_manage_settings",), "اعلان تاریخچه پیام ارسال شده صف", "≡"),
    PaletteExtra("کادوپیچی کالاها", "تنظیمات ← مالی و پرداخت ← کادوپیچی", "gift-wrap-products", "",
                 ("can_manage_settings",), "کادوپیچی کادو بسته بندی هدیه gift wrap", "🎁"),
    PaletteExtra("برچسب‌های مشتری", "مشتریان ← مشتریان ← برچسب‌ها", "customer-tag-list", "",
                 ("can_view_customers",), "برچسب تگ مشتری tag", "#"),
)

# Dashboard URL names that are not navigable pages (auth/handoff plumbing).
NON_NAVIGATIONAL_URL_NAMES = frozenset({
    "login", "handoff", "exit-support-mode",
    # صندوق اعلانِ مدیر: مقصدِ زنگِ Header (نه یک تبِ بخش‌ها) — apps.notifications.inbox_views
    "inbox-home", "inbox-summary", "inbox-detail", "inbox-action", "inbox-read-all", "inbox-go", "inbox-preferences",
    "inbox-push-subscribe", "inbox-push-unsubscribe", "inbox-test", "inbox-sw",
})


# --------------------------------------------------------------------------- #
# Resolution
# --------------------------------------------------------------------------- #

def _get_value(get, param):
    if get is None:
        return None
    if hasattr(get, "get"):
        value = get.get(param)
        if isinstance(value, (list, tuple)):
            return value[0] if value else None
        return value
    return None


def _get_ok(match: Match, get) -> bool:
    if match.get:
        for param, allowed in match.get.items():
            if _get_value(get, param) not in allowed:
                return False
    if match.get_not:
        for param, banned in match.get_not.items():
            if _get_value(get, param) in banned:
                return False
    return True


def _score(match: Match, url_name: str, get) -> int:
    if not url_name or not _get_ok(match, get):
        return 0
    best = 0
    if url_name in match.names:
        best = _EXACT + len(url_name)
    for prefix in match.prefixes:
        if url_name.startswith(prefix):
            best = max(best, len(prefix))
    if best and match.get:
        best += _GET_BONUS
    return best


def resolve_active(url_name: str, get=None, active_page: str = "") -> tuple:
    """Return ``(section_key, tab_key)`` for a resolved dashboard page, or
    ``(None, None)`` if it belongs to no navigable section.

    Order: (1) ``pages_first`` — a view that explicitly declared its
    ``active_page`` for a tab whose URL it shares with a sibling (campaigns vs
    occasions); (2) best URL-name match; (3) legacy ``active_page`` fallback.
    """
    if active_page:
        for section in SECTIONS:
            for tab in section.tabs:
                if active_page in tab.pages_first:
                    return section.key, tab.key
    best = (0, None, None)
    for section in SECTIONS:
        for tab in section.tabs:
            for match in tab.matches:
                score = _score(match, url_name, get)
                if score > best[0]:
                    best = (score, section.key, tab.key)
    if best[1]:
        return best[1], best[2]
    if active_page:
        for section in SECTIONS:
            for tab in section.tabs:
                if active_page in tab.pages:
                    return section.key, tab.key
    return None, None


def tab_href(tab, flags: Optional[Mapping[str, object]] = None) -> str:
    url_name = tab.url_name
    query = tab.query
    if (
        url_name == "storefront-builder-r4-v4"
        and flags is not None
        and not flags.get("can_use_r4_v4_studio")
        and flags.get("can_use_legacy_vision_studio")
    ):
        url_name = "storefront-builder-r4-editor"
        if query == "?panel=structure":
            query = ""
    return reverse(f"dashboard:{url_name}") + query


def resolve_child(tab: Tab, url_name: str, get=None) -> Optional[str]:
    """Key of the best-matching Level-3 screen of ``tab`` for this request, or ``None``."""
    best, best_key = 0, None
    for child in tab.children:
        for match in child.matches:
            score = _score(match, url_name, get)
            if score > best:
                best, best_key = score, child.key
    return best_key


def _tab_visible(tab: Tab, flags: Mapping[str, object]) -> bool:
    if tab.perms and not any(bool(flags.get(flag)) for flag in tab.perms):
        return False
    allowed = flags.get("can_operation_routes")
    if allowed is None or getattr(tab, "children", ()):
        return True
    name = tab.url_name
    if name == "storefront-builder-r4-v4" and not flags.get("can_use_r4_v4_studio") and flags.get("can_use_legacy_vision_studio"):
        name = "storefront-builder-r4-editor"
    if name == "settings" and flags.get("can_settings_sections") is not None:
        from urllib.parse import parse_qs
        section = parse_qs(tab.query.lstrip("?")).get("section", ["general"])[0]
        if section not in flags["can_settings_sections"]:
            return False
    return name in allowed


def _count(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


@dataclass
class NavTab:
    key: str
    label: str
    href: str
    active: bool = False
    badge: int = 0
    children: list = field(default_factory=list)


@dataclass
class NavChild:
    key: str
    label: str
    href: str
    active: bool = False


@dataclass
class NavSection:
    key: str
    label: str
    href: str
    icon: str
    active: bool = False
    badge: int = 0
    tabs: list = field(default_factory=list)


@dataclass
class Navigation:
    sections: list
    active_section: Optional[NavSection]
    active_tab: Optional[NavTab]

    @property
    def subtabs(self) -> list:
        """Level-3 bar: the screens of the ACTIVE tab (only when there is more than one — a single destination would be noise)."""
        children = self.active_tab.children if self.active_tab else []
        return children if len(children) > 1 else []

    @property
    def show_tabs(self) -> bool:
        """A tab bar for a single destination would be noise."""
        return bool(self.active_section and len(self.active_section.tabs) > 1)


def build_navigation(
    flags: Mapping[str, object],
    url_name: str = "",
    get=None,
    active_page: str = "",
    counts: Optional[Mapping[str, object]] = None,
    media_kind: str = "",
) -> Navigation:
    """Build the permission-filtered navigation model for one request.

    ``flags`` is the ``can_*`` mapping from the ``merchant_permissions``
    context processor; ``counts`` supplies badge numbers by variable name.
    """
    counts = counts or {}
    active_section_key, active_tab_key = resolve_active(url_name, get, active_page)
    if media_kind and url_name.startswith("storefront-builder-section-media-"):
        active_section_key, active_tab_key = "store", ("sliders" if media_kind == "hero-slides" else "section-media")
    sections, active_section, active_tab = [], None, None
    for section in SECTIONS:
        tabs = []
        for tab in section.tabs:
            if not _tab_visible(tab, flags):
                continue
            is_active = section.key == active_section_key and tab.key == active_tab_key
            children, href = [], tab_href(tab, flags)
            if tab.children:
                visible = [c for c in tab.children if _tab_visible(c, flags)]
                if not visible:
                    continue                      # a category none of whose screens the user may open is not shown
                href = tab_href(visible[0], flags)       # the category opens its first permitted screen (never a page the user cannot open)
                active_child = resolve_child(tab, url_name, get) if is_active else None
                children = [NavChild(key=c.key, label=c.label, href=tab_href(c, flags), active=(c.key == active_child)) for c in visible]
            nav_tab = NavTab(
                key=tab.key, label=tab.label, href=href, active=is_active,
                badge=_count(counts.get(tab.badge)) if tab.badge else 0, children=children,
            )
            tabs.append(nav_tab)
        if not tabs:
            continue
        default_href = tabs[0].href
        if section.default_tab:
            preferred = next((t for t in tabs if t.key == section.default_tab), None)
            if preferred is not None:
                default_href = preferred.href
        nav_section = NavSection(
            key=section.key, label=section.label, href=default_href, icon=section.icon,
            active=(section.key == active_section_key),
            badge=_count(counts.get(section.badge)) if section.badge else 0,
            tabs=tabs,
        )
        sections.append(nav_section)
        if nav_section.active:
            active_section = nav_section
            active_tab = next((t for t in tabs if t.active), None)
    return Navigation(sections=sections, active_section=active_section, active_tab=active_tab)


@dataclass
class PaletteItem:
    title: str
    path: str
    href: str
    keywords: str
    icon: str


def build_palette(flags: Mapping[str, object]) -> list:
    """Permission-filtered command-palette destinations, with ``Section ←
    Tab`` path labels generated from the same IA as the sidebar."""
    items = []
    for section in SECTIONS:
        for tab in section.tabs:
            if not _tab_visible(tab, flags):
                continue
            if section.key == "dashboard":
                path = section.label
            elif tab.label == section.label:
                path = section.label
            else:
                path = f"{section.label} ← {tab.label}"
            items.append(PaletteItem(tab.label, path, tab_href(tab, flags), tab.keywords, "◦"))
            for child in tab.children:
                if not _tab_visible(child, flags) or (child.url_name, child.query) == (tab.url_name, tab.query):
                    continue
                items.append(PaletteItem(child.label, f"{section.label} ← {tab.label} ← {child.label}", tab_href(child, flags),
                                         f"{tab.keywords} {child.keywords}", "◦"))
    for extra in PALETTE_EXTRAS:
        if not _tab_visible(extra, flags):
            continue
        items.append(PaletteItem(
            extra.title, extra.path, tab_href(extra, flags),
            extra.keywords, extra.icon,
        ))
    return items


def build_settings_index(flags: Mapping[str, object]) -> list:
    """Permission-filtered, searchable list of every settings destination (tabs, their screens and settings deep links) — the data
    behind «جست‌وجو در تنظیمات». Derived from the same IA, so a result is always a real route the user may open."""
    seen, out = set(), []
    for item in build_palette(flags):
        if not item.path.startswith("تنظیمات"):
            continue
        if item.href in seen:
            continue
        seen.add(item.href)
        out.append(item)
    return out
