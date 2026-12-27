"""لایه‌ی سرویس تسویه‌حساب — مرحله‌ی ۱ (سبد و آدرس).

انتخاب روش ارسال/پرداخت، کد تخفیف و اطلاعات گیرنده برای کاربر مهمان یا واردشده
در session نگه‌داری می‌شود (سفارش واقعی در مرحله‌ی بعد از روی همین داده ساخته
می‌شود). محاسبه‌ی مبالغ همیشه از طریق apps.cart.services.pricing.cart_totals
انجام می‌گیرد؛ این ماژول فقط انتخاب‌های کاربر را حل و کانتکست صفحه را می‌سازد.
"""

import logging
import secrets
from decimal import Decimal

from django.db import transaction

from apps.cart.models import Cart, CartStoreCheckoutCycle, Coupon
from apps.cart.services.cart_service import reprice_cart_items
from apps.cart.services.pricing import cart_totals, coupon_is_applicable
from apps.catalog.services.pricing_service import resolve_regular_price
from apps.customers.models import Address
from apps.orders.models import Order, PaymentGateway
from apps.orders.services import shipping_service
from apps.stores.resolution import resolve_store_for_service

logger = logging.getLogger(__name__)

CHECKOUT_TOKEN_BYTES = 32

SESSION_KEY = "checkout"

ADDRESS_FIELDS = ["receiver_name", "phone", "province", "city", "postal_code", "full_address", "note"]

EMPTY_TOTALS = {
    "items_total": Decimal("0"),
    "product_discount": Decimal("0"),
    "coupon_discount": Decimal("0"),
    "shipping_cost": Decimal("0"),
    "shipping_zone": None,
    "shipping_rate_rule": None,
    "free_shipping": False,
    "tax": Decimal("0"),
    "shipping_tax": Decimal("0"),
    "tax_lines": [],
    "prices_include_tax": False,
    "tax_rounding_policy": "",
    "gift_wrap_total": Decimal("0"),
    "gift_wrap_discount": Decimal("0"),
    "grand_total": Decimal("0"),
    "coupon_applied": False,
    "coupon_error_code": "",
    "coupon_error_message": "",
}


def _request_customer(request):
    """مشتریِ واردشده (یا ``None`` برایِ مهمان) — برایِ بررسیِ مالکیتِ کدهایِ اختصاصی."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return None
    return getattr(user, "customer_profile", None)


#: دلیل‌هایی که پیامِ عمومیِ «نامعتبر/منقضی» نشان می‌دهند — برایِ کدِ اختصاصیِ
#: مشتریِ دیگر هم همین پیام می‌آید تا وجودِ کد لو نرود.
_GENERIC_COUPON_REASONS = frozenset({
    "inactive", "not_started", "expired", "wrong_customer",
})


def _state(request) -> dict:
    return request.session.setdefault(SESSION_KEY, {})


def get_address(request) -> dict:
    return _state(request).get("address", {})


def save_address(request, cleaned_data) -> None:
    state = _state(request)
    state["address"] = {field: cleaned_data.get(field, "") for field in ADDRESS_FIELDS}
    # تاریخ تولد (اختیاری): فقط مقدارِ معتبرِ غیرخالی ذخیره می‌شود؛ ارسالِ خالی
    # هرگز مقدارِ قبلی (نشست یا پروفایل) را پاک نمی‌کند. به‌عنوانِ ISO میلادی
    # (قابلِ سریال‌سازی در نشست) نگه داشته و پس از ثبتِ موفقِ سفارش روی
    # مشتریِ *احرازشده* اعمال می‌شود (نه پیش از تأییدِ OTP).
    birth = cleaned_data.get("birth_date")
    if birth:
        state["birth_date"] = birth.isoformat()
    # رضایتِ تبلیغاتی: همیشه با مقدارِ همین ارسالِ فرم جایگزین می‌شود (تیک‌برداشتن پیش از ثبتِ سفارش یعنی «نه»).
    state["promo_consent"] = {
        "sms": bool(cleaned_data.get("accepts_promotional_sms")),
        "email": bool(cleaned_data.get("accepts_promotional_email")),
    }
    request.session.modified = True


def address_initial(request) -> dict:
    """مقدارِ اولیه‌ی فرمِ آدرس: آدرسِ نشست + تاریخ تولد (نشست، وگرنه ذخیره‌شده در پروفایل)."""
    initial = dict(get_address(request))
    birth = _state(request).get("birth_date")
    consent = _state(request).get("promo_consent") or {}
    initial["accepts_promotional_sms"] = bool(consent.get("sms"))
    initial["accepts_promotional_email"] = bool(consent.get("email"))
    if birth:
        initial["birth_date"] = birth
    else:
        customer = _request_customer(request)
        if customer is not None and customer.birth_date:
            initial["birth_date"] = customer.birth_date
    return initial


def active_shipping_methods(*, store, address: dict | None = None):
    """روش‌های ارسالِ فعالِ این Store — اگر ``address`` داده شود (یا از قبل
    در نشست ذخیره شده باشد)، روش‌های محدود به یک منطقه (``zone``) فقط وقتی
    برگردانده می‌شوند که آدرس با همان منطقه تطبیق داشته باشد؛ روش‌های بدونِ
    منطقه (``zone=None`` — هر ردیفِ موجود پیش از checkpoint 3B) همیشه
    سراسری‌اند، مستقل از آدرس (نگاه کنید به ADR-41)."""
    address = address or {}
    return shipping_service.get_available_shipping_methods(
        store,
        province=address.get("province", ""), city=address.get("city", ""),
        postal_code=address.get("postal_code", ""),
    )


MANUAL_GATEWAY_SLUGS = ("card_to_card",)
#: روش‌هایِ legacy که بدونِ ``PaymentGatewayConfig`` هم (رفتارِ قدیمیِ فروشگاه) در تسویه‌حساب فهرست می‌شوند.
LEGACY_LISTED_WITHOUT_CONFIG = ("zibal", "cod")


def active_payment_gateways(*, store):
    """روش‌های پرداختِ قابل‌نمایش در تسویه‌حسابِ این فروشگاه.

    مبنا همان رکوردهای legacy ``PaymentGateway`` فعالِ همین ``store`` است
    (سازگاریِ عقب‌رو با جریانِ موجودِ تسویه‌حساب/ثبتِ سفارش). روی آن یک فیلترِ
    آگاه از آمادگی اعمال می‌شود: اگر برای کدِ یک درگاه، یک
    ``PaymentGatewayConfig`` در همین فروشگاه وجود داشته باشد اما برای
    پرداختِ واقعی انتخاب‌پذیر نباشد (``is_selectable_at_checkout`` نادرست —
    مثلاً غیرفعال، مسدودِ مستندات، یا ناقص)، آن روش از فهرست حذف می‌شود.
    درگاه‌هایی که هیچ پیکربندیِ متناظری ندارند (مسیرِ legacy/شبیه‌سازی) دست
    نمی‌خورند. ایزوله‌سازیِ tenant حفظ می‌شود: تنها پیکربندی‌های همین
    ``store`` دیده می‌شوند، پس پیکربندیِ فروشگاهِ دیگر هرگز یک روش را
    انتخاب‌پذیر/غیرانتخاب‌پذیر نمی‌کند.

    روشِ کارت‌به‌کارت (گردشِ کاریِ کانونیِ ``CardTransferSubmission``) علاوه بر این فقط وقتی نمایش داده می‌شود که پیکربندیِ واقعیِ آن
    فعال و کامل باشد (``card_transfer_service.active_config``)."""
    from apps.orders.models import PaymentGatewayConfig

    from apps.orders.services import card_transfer_service

    gateways = list(PaymentGateway.objects.filter(is_active=True, store=store))
    if any(g.slug in MANUAL_GATEWAY_SLUGS for g in gateways) and card_transfer_service.active_config(store) is None:
        gateways = [g for g in gateways if g.slug not in MANUAL_GATEWAY_SLUGS]
    if not gateways:
        return gateways

    from apps.orders.gateways import GATEWAY_CHOICES

    configs = {
        c.gateway_code: c
        for c in PaymentGatewayConfig.objects.filter(store=store)
    }
    registered = {code for code, _label in GATEWAY_CHOICES}

    result = []
    for gateway in gateways:
        config = configs.get(gateway.slug)
        if config is None:
            # بدونِ پیکربندی: فقط ردیف‌هایِ واقعاً legacy (زیبال/پرداخت در محل/مسیرِ شبیه‌سازی و slugهایِ نامرتبط) نمایش داده می‌شوند.
            # ردیفی که slugِ آن یکی از درگاه‌هایِ ثبت‌شده‌ی جدید است (مثلاً mellat یا snappay) بدونِ پیکربندیِ آماده هرگز عرضه نمی‌شود —
            # وگرنه مشتری روشی را انتخاب می‌کرد که پس از ثبتِ سفارش هیچ مسیرِ پرداختی ندارد.
            if gateway.slug in registered and gateway.slug not in LEGACY_LISTED_WITHOUT_CONFIG:
                continue
            result.append(gateway)
        elif config.is_selectable_at_checkout:
            result.append(gateway)
    return result


def get_selected_shipping_method(request):
    store = resolve_store_for_service(request)
    methods = active_shipping_methods(store=store, address=get_address(request))
    if not methods:
        return None
    selected_id = _state(request).get("shipping_method_id")
    for method in methods:
        if method.pk == selected_id:
            return method
    return methods[0]


def set_shipping_method(request, method_id) -> None:
    """یک POST دستکاری‌شده هرگز نمی‌تواند روش ارسال متعلق به Store دیگری یا
    خارج از منطقه‌ی آدرسِ فعلی را انتخاب کند — استخر گزینه‌های مجاز همیشه
    با ``store``/منطقه فیلتر می‌شود."""
    store = resolve_store_for_service(request)
    methods = active_shipping_methods(store=store, address=get_address(request))
    method = next((m for m in methods if m.pk == method_id), None)
    if method:
        _state(request)["shipping_method_id"] = method.pk
        request.session.modified = True


def get_selected_payment_gateway(request):
    store = resolve_store_for_service(request)
    gateways = active_payment_gateways(store=store)
    if not gateways:
        return None
    selected_id = _state(request).get("payment_gateway_id")
    for gateway in gateways:
        if gateway.pk == selected_id:
            return gateway
    return gateways[0]


def set_payment_gateway(request, gateway_id) -> None:
    """یک POST دستکاری‌شده هرگز نمی‌تواند درگاه پرداخت متعلق به Store دیگری
    یا یک درگاهِ آماده‌نشده/غیرقابلِ‌انتخاب را انتخاب کند — استخر گزینه‌های
    مجاز همیشه همان فهرستِ آگاه از آمادگیِ ``active_payment_gateways`` است
    (فیلترشده با ``store`` و ``is_selectable_at_checkout``)."""
    store = resolve_store_for_service(request)
    gateway = next((g for g in active_payment_gateways(store=store) if g.pk == gateway_id), None)
    if gateway:
        _state(request)["payment_gateway_id"] = gateway.pk
        request.session.modified = True


def get_or_create_checkout_token(cart, *, store=None) -> str:
    """کلید idempotency ثبت سفارش — سرور‌محور و مستقل برای هر جفت ``(cart, store)``.

    وقتی ``store`` داده شود، کلید در ردیفِ قفل‌شده‌ی ``CartStoreCheckoutCycle``
    نگهداری می‌شود تا چرخه‌ی خریدِ فروشگاه A و فروشگاه B در یک سبدِ مشترک هیچ
    تداخلی نداشته باشند. برای سازگاریِ عقب‌رو با تست‌ها/فراخوانی‌های تک‌فروشگاهی،
    کلیدِ legacy روی ``Cart.checkout_token`` نیز فقط زمانی با این کلید هم‌گام یا
    از آن منتقل می‌شود که متعلق به چرخه‌ی فروشگاه دیگری نباشد."""
    with transaction.atomic():
        locked = Cart.objects.select_for_update().get(pk=cart.pk)
        if store is None:
            if not locked.checkout_token:
                locked.checkout_token = secrets.token_urlsafe(CHECKOUT_TOKEN_BYTES)
                locked.save(update_fields=["checkout_token", "updated_at"])
            cart.checkout_token = locked.checkout_token
            return cart.checkout_token

        cycle, _ = CartStoreCheckoutCycle.objects.select_for_update().get_or_create(
            cart=locked, store=store, defaults={"checkout_token": ""},
        )
        if not cycle.checkout_token:
            # سازگاریِ عقب‌رو با سبدهایی که پیش از این مایگریشن یا در تست‌ها
            # مستقیماً ``Cart.checkout_token`` را مقداردهی کرده‌اند: فقط اگر
            # هیچ چرخه‌ی دیگری آن را نبرده و متعلق به سفارشِ فروشگاهِ دیگری نباشد.
            legacy = locked.checkout_token
            can_adopt_legacy = False
            if legacy:
                claimed_elsewhere = (
                    CartStoreCheckoutCycle.objects.filter(checkout_token=legacy)
                    .exclude(pk=cycle.pk)
                    .exists()
                )
                other_store_order = (
                    Order.objects.filter(idempotency_key=legacy)
                    .exclude(store=store)
                    .exists()
                )
                can_adopt_legacy = not claimed_elsewhere and not other_store_order

            cycle.checkout_token = legacy if can_adopt_legacy else secrets.token_urlsafe(CHECKOUT_TOKEN_BYTES)
            cycle.save(update_fields=["checkout_token", "updated_at"])

            # اگر سبد هیچ چرخه‌ی فعالِ فروشگاهِ دیگری ندارد، ``Cart.checkout_token``
            # را هم برای سازگاریِ عقب‌رو به‌روز نگه دار.
            other_active_cycles = (
                CartStoreCheckoutCycle.objects.filter(cart=locked)
                .exclude(pk=cycle.pk)
                .exclude(checkout_token="")
                .exists()
            )
            if not other_active_cycles and locked.checkout_token != cycle.checkout_token:
                locked.checkout_token = cycle.checkout_token
                locked.save(update_fields=["checkout_token", "updated_at"])
                cart.checkout_token = locked.checkout_token

        return cycle.checkout_token


def _rotate_checkout_token(cart, *, store=None) -> str:
    with transaction.atomic():
        locked = Cart.objects.select_for_update().get(pk=cart.pk)
        new_token = secrets.token_urlsafe(CHECKOUT_TOKEN_BYTES)
        if store is None:
            locked.checkout_token = new_token
            locked.save(update_fields=["checkout_token", "updated_at"])
            cart.checkout_token = locked.checkout_token
            return cart.checkout_token

        cycle, _ = CartStoreCheckoutCycle.objects.select_for_update().get_or_create(
            cart=locked, store=store, defaults={"checkout_token": new_token},
        )
        if cycle.checkout_token != new_token:
            cycle.checkout_token = new_token
            cycle.save(update_fields=["checkout_token", "updated_at"])
        other_active_cycles = (
            CartStoreCheckoutCycle.objects.filter(cart=locked)
            .exclude(pk=cycle.pk)
            .exclude(checkout_token="")
            .exists()
        )
        if not other_active_cycles:
            locked.checkout_token = new_token
            locked.save(update_fields=["checkout_token", "updated_at"])
            cart.checkout_token = locked.checkout_token
        return cycle.checkout_token


def get_applied_coupon(request, cart, customer=None):
    """کد تخفیف فعلی نشست را برمی‌گرداند؛ اگر دیگر معتبر نباشد از نشست پاک می‌شود.

    جست‌وجو همیشه با ``store`` فعلی فیلتر می‌شود (ADR-32) — یک کدِ ذخیره‌شده
    در نشست که به کد تخفیفِ فروشگاه دیگری اشاره کند هرگز نباید در این
    Store اعمال شود، حتی اگر رشته‌ی کد به‌طور تصادفی یکسان باشد."""
    code = _state(request).get("coupon_code")
    if not code:
        return None
    store = resolve_store_for_service(request)
    coupon = Coupon.objects.filter(code=code, store=store).first()
    if coupon is not None:
        totals = cart_totals(
            cart, store=store, coupon=coupon, customer=customer or _request_customer(request),
            payment_gateway=get_selected_payment_gateway(request),
        )
    if coupon is None or not totals["coupon_applied"]:
        _state(request).pop("coupon_code", None)
        request.session.modified = True
        return None
    return coupon


def apply_coupon(request, cart, code: str) -> tuple[bool, str]:
    code = (code or "").strip().upper()
    if not code:
        return False, "لطفاً کد تخفیف را وارد کنید"
    store = resolve_store_for_service(request)
    coupon = Coupon.objects.filter(code=code, store=store).first()
    if coupon is None:
        return False, "کد تخفیف نامعتبر است یا منقضی شده"
    totals = cart_totals(
        cart, store=store, coupon=coupon, customer=_request_customer(request),
        payment_gateway=get_selected_payment_gateway(request),
    )
    if not totals["coupon_applied"]:
        if totals["coupon_error_code"] in _GENERIC_COUPON_REASONS:
            return False, "کد تخفیف نامعتبر است یا منقضی شده"
        return False, totals["coupon_error_message"]
    _state(request)["coupon_code"] = coupon.code
    request.session.modified = True
    label = coupon.label or coupon.get_type_display()
    return True, f"کد «{coupon.code}» با موفقیت اعمال شد — {label}"


def remove_coupon(request) -> None:
    _state(request).pop("coupon_code", None)
    request.session.modified = True


class CheckoutError(Exception):
    """خطای قابل‌نمایش به کاربر هنگام نهایی‌سازی سفارش."""


# متنِ دقیقاً الزامی — یک تصمیمِ محصولیِ binding (CAT-002) است؛ این رشته را
# تغییر ندهید.
PRICE_CHANGED_MESSAGE = (
    "قیمت یک یا چند کالا از زمان افزودن به سبد تغییر کرده است. "
    "مبلغ نهایی به‌روزرسانی شد؛ لطفاً مبلغ جدید را بررسی و دوباره پرداخت را تأیید کنید."
)


class PriceChangeReviewRequired(CheckoutError):
    """قیمتِ زنده‌ی کاتالوگ با اسنپ‌شاتِ سبد فرق دارد (CAT-002) — سفارشی
    ساخته نشده، موجودی/کدِ تخفیف/سبد/نشست دست‌نخورده مانده‌اند. سبد با
    قیمتِ تازه به‌روز شده (نگاه کنید به ``reprice_cart_items``)؛ کاربر باید
    مبلغِ جدید را ببیند و صریحاً «دوباره پرداخت» را تأیید کند."""

    def __init__(self):
        super().__init__(PRICE_CHANGED_MESSAGE)


def save_expected_total(request, raw) -> None:
    """مبلغی که مشتری در همین صفحه دید و با فشردنِ «پرداخت» تأیید کرد (فقط برایِ **مقایسه**؛ هرگز مبنای
    دریافت نیست). نامعتبر/خالی ⇒ بدونِ مقایسه (مثلاً فراخوانیِ مستقیم)."""
    from decimal import Decimal, InvalidOperation

    state = _state(request)
    try:
        value = Decimal(str(raw).strip())
        if value < 0:
            raise InvalidOperation
        state["expected_total"] = str(value)
    except (InvalidOperation, ValueError, TypeError):
        state.pop("expected_total", None)
    request.session.modified = True


def _resolve_or_create_address(customer, address_data: dict) -> Address:
    is_first = not customer.addresses.exists()
    return Address.objects.create(
        customer=customer,
        receiver_name=address_data["receiver_name"],
        phone=address_data["phone"],
        province=address_data["province"],
        city=address_data["city"],
        postal_code=address_data.get("postal_code", ""),
        full_address=address_data["full_address"],
        is_default=is_first,
    )


def finalize_order(request, cart, customer):
    """سفارش را از روی سبد و آدرس ذخیره‌شده در session می‌سازد، سبد را خالی و session را پاک می‌کند.

    تمام عملیات دیتابیسی (ساخت آدرس، ساخت سفارش، کاهش موجودی، پاک‌سازی سبد)
    در یک تراکنش اتمیک انجام می‌شود. در صورت هر خطایی، همه‌ی تغییرات دیتابیسی
    رول‌بک می‌شوند و سبد و نشست کاربر حفظ می‌شود.

    idempotency: کلید تسویه‌حساب همین Cart (``get_or_create_checkout_token``)
    پیش از هر بررسیِ خالی/پر بودنِ سبد چک می‌شود — چون یک ارسال دوباره‌ی
    متوالی (کلیک دوم بعد از این‌که درخواست اول موفق شده) دقیقاً همین Cart را
    دوباره resolve می‌کند در حالی که آیتم‌هایش از قبل توسط همان درخواست اول
    پاک شده‌اند؛ اگر بررسی «سبد خالی است» زودتر از بررسی idempotency انجام
    می‌شد، این حالت به‌اشتباه خطا نشان می‌داد به‌جای بازگرداندن سفارشِ همان
    درخواست اول.
    """
    from apps.orders.services.order_service import create_order_from_cart

    if cart is None:
        raise CheckoutError("سبد خرید شما خالی است")

    store = resolve_store_for_service(request)
    token = get_or_create_checkout_token(cart, store=store)
    existing_order = Order.objects.filter(idempotency_key=token).first()
    if existing_order is not None:
        if existing_order.customer_id == customer.pk and existing_order.store_id == store.pk:
            return existing_order
        # کلیدی که به سفارشِ مشتری/فروشگاهِ دیگری تعلق دارد replay نیست (برخوردِ تقریباً ناممکن، ولی هرگز سفارشِ دیگران برنمی‌گردد).
        logger.warning("checkout token of cart %s (store %s) matched an order of another customer/store; rotating it", cart.pk, store.pk)
        token = _rotate_checkout_token(cart, store=store)

    store_items_qs = cart.items.filter(product__store=store)
    if not store_items_qs.exists():
        raise CheckoutError("سبد خرید شما خالی است")

    # CAT-002 — reprice-at-checkout: قیمتِ اسنپ‌شاتِ هر قلمِ سبد را با قیمتِ
    # زنده‌ی کاتالوگ (تنها مرجعِ کانونی — resolve_effective_price) هم‌راستا
    # می‌کند. این فراخوانی، تراکنشِ خودش را باز/commit می‌کند و *پیش از* هر
    # کارِ Address/Order اجرا می‌شود — اگر قیمتی تغییر کرده باشد، هیچ Order،
    # هیچ Address، هیچ کاهشِ موجودی، هیچ افزایشِ used_count کدِ تخفیف، و هیچ
    # حذفِ آیتمِ سبدی رخ نمی‌دهد؛ فقط سبد (که همین الان با قیمتِ تازه
    # به‌روز شد) دوباره به کاربر نمایش داده می‌شود تا صریحاً «دوباره
    # پرداخت» را تأیید کند.
    if reprice_cart_items(cart, store=store):
        raise PriceChangeReviewRequired()

    address_data = get_address(request)
    if not address_data.get("full_address"):
        raise CheckoutError("لطفاً ابتدا اطلاعات گیرنده را تکمیل کنید")

    vendor = store_items_qs.select_related("product__vendor").first().product.vendor
    shipping_method = get_selected_shipping_method(request)
    payment_gateway = get_selected_payment_gateway(request)
    if shipping_method is None:
        raise CheckoutError("هیچ روش ارسال فعالی موجود نیست")
    if payment_gateway is None:
        raise CheckoutError("هیچ درگاه پرداخت فعالی موجود نیست")

    coupon = get_applied_coupon(request, cart, customer)
    birth_date_raw = _state(request).get("birth_date", "")
    expected_total = _state(request).get("expected_total")
    promo_consent = dict(_state(request).get("promo_consent") or {})

    from apps.orders.services.order_service import (
        CartMembershipChangedError,
        LivePriceChangedError,
    )

    try:
        with transaction.atomic():
            address = _resolve_or_create_address(customer, address_data)
            order = create_order_from_cart(
                cart, customer=customer, vendor=vendor, address=address,
                shipping_method=shipping_method, payment_gateway=payment_gateway,
                coupon=coupon, note=address_data.get("note", ""), store=store,
                idempotency_key=token, require_confirmed_prices=True, expected_total=expected_total,
                scope_to_store=True,
            )
            cart.items.filter(product__store=store).delete()
    except LivePriceChangedError as exc:
        _state(request).pop("expected_total", None)  # مبلغِ جدید باید دوباره نمایش داده و تأیید شود
        # CAT-002 Blocker A — قیمتِ زنده در فاصله‌ی بینِ reprice اولیه‌ی این
        # درخواست و قفلِ نهایی دوباره تغییر کرد. کلِ تراکنشِ بالا (Address،
        # Order، OrderItem، رزرو/مصرفِ موجودی، افزایشِ used_countِ کوپن، حذفِ
        # اقلامِ سبد) به‌خاطرِ خطایِ داخلِ ``with transaction.atomic()`` رول‌بک
        # شده — هیچ اثرِ جانبی‌ای باقی نمانده. حالا (خارج از آن تراکنش) سبد را
        # با آخرین قیمت به‌روز می‌کنیم و از مشتری تأییدِ دوباره می‌خواهیم؛
        # مشتری هرگز Orderی با قیمتِ تأییدنشده نمی‌گیرد.
        reprice_cart_items(cart, store=store)
        raise PriceChangeReviewRequired() from exc
    except CartMembershipChangedError as exc:
        # CAT-002 Blocker B/بخش ۳ — اقلامِ سبد حین نهایی‌سازی تغییر کرد؛ هیچ
        # Orderِ ناقصی ساخته نشده (تراکنش رول‌بک شد). سبد را با آخرین قیمت
        # به‌روز می‌کنیم و از مشتری می‌خواهیم دوباره سبدِ به‌روز را ببیند و
        # تأیید کند.
        reprice_cart_items(cart, store=store)
        raise PriceChangeReviewRequired() from exc
    except ValueError as exc:
        raise CheckoutError(str(exc)) from exc

    if birth_date_raw:
        from apps.customers.services.profile_service import BirthDateError, update_birth_date

        try:
            update_birth_date(customer, birth_date_raw)
        except BirthDateError:  # نباید رخ دهد (پیش‌تر اعتبارسنجی شده)؛ سفارش هرگز بخاطرِ تولد شکست نمی‌خورد
            logger.warning("invalid stored birth date for customer %s", customer.pk)

    if promo_consent.get("sms") or promo_consent.get("email"):
        from apps.customers.models import Customer as _Customer
        from apps.customers.services import consent_service

        try:  # رضایت هرگز سفارش را متوقف نمی‌کند
            consent_service.grant_at_opt_in(
                customer, source=_Customer.ConsentSource.CHECKOUT,
                sms=bool(promo_consent.get("sms")), email=bool(promo_consent.get("email")), store=store,
            )
        except Exception:  # noqa: BLE001
            logger.exception("recording checkout consent failed for customer %s", customer.pk)

    # Session clearing happens AFTER successful database commit
    request.session.pop(SESSION_KEY, None)
    return order


NO_GATEWAY_MESSAGE = "پرداخت آنلاین هنوز برای این فروشگاه فعال نشده است؛ فعلاً ثبت سفارش ممکن نیست."
NO_SHIPPING_MESSAGE = "روش ارسالی برای این فروشگاه تعریف نشده است؛ فعلاً ثبت سفارش ممکن نیست."


def order_readiness(*, selected_shipping, selected_payment, is_empty: bool = False) -> dict:
    """آیا همین الان می‌توان سفارش ثبت کرد؟ همان شرط‌هایی که ``finalize_order`` سخت‌گیرانه اعمال می‌کند، پیش از هر اثرِ جانبی
    (ساختِ حساب/پیامک) به UI و ``checkout_pay`` داده می‌شود تا دکمهٔ پرداختِ بی‌اثر یا وعدهٔ «پرداخت امن» بدونِ درگاه نمایش
    داده نشود. نبودِ درگاه/روشِ ارسال یک محدودیتِ پیکربندیِ فروشگاه است، نه خطای کاربر."""
    blockers = []
    if not is_empty:
        if selected_payment is None:
            blockers.append(NO_GATEWAY_MESSAGE)
        if selected_shipping is None:
            blockers.append(NO_SHIPPING_MESSAGE)
    return {"can_place_order": not blockers and not is_empty, "blockers": blockers, "has_gateway": selected_payment is not None}


def build_context(request, cart) -> dict:
    """کانتکست کامل صفحه‌ی تسویه‌حساب مرحله‌ی ۱ را می‌سازد."""
    store = resolve_store_for_service(request)
    store_items_qs = cart.items.filter(product__store=store) if cart is not None else None
    is_empty = cart is None or not store_items_qs.exists()
    address = get_address(request)

    shipping_methods = active_shipping_methods(store=store, address=address)
    payment_gateways = active_payment_gateways(store=store)
    selected_shipping = None if is_empty else get_selected_shipping_method(request)
    selected_payment = None if is_empty else get_selected_payment_gateway(request)
    coupon = None if is_empty else get_applied_coupon(request, cart)

    if is_empty:
        totals = dict(EMPTY_TOTALS)
        item_count = 0
        cart_items = []
    else:
        totals = cart_totals(
            cart, store=resolve_store_for_service(request), coupon=coupon, shipping_method=selected_shipping,
            province=address.get("province", ""), city=address.get("city", ""), postal_code=address.get("postal_code", ""),
            customer=_request_customer(request), payment_gateway=selected_payment,
        )
        from apps.cart.services.item_media import CART_ITEM_PREFETCH, attach_item_images

        cart_items = list(store_items_qs.select_related("product", "variant").prefetch_related(*CART_ITEM_PREFETCH).all())
        attach_item_images(cart_items)
        for item in cart_items:
            item.regular_price = resolve_regular_price(item.product, item.variant)
        item_count = sum(item.quantity for item in cart_items)

    shipping_rows = [
        {
            "method": method,
            "selected": bool(selected_shipping and method.pk == selected_shipping.pk),
            "free": totals["free_shipping"],
        }
        for method in shipping_methods
    ]
    payment_rows = [
        {"gateway": gateway, "selected": bool(selected_payment and gateway.pk == selected_payment.pk)}
        for gateway in payment_gateways
    ]

    readiness = order_readiness(selected_shipping=selected_shipping, selected_payment=selected_payment, is_empty=is_empty)
    return {
        "cart": cart,
        "readiness": readiness,
        "cart_items": cart_items,
        "is_empty": is_empty,
        "item_count": item_count,
        "address": get_address(request),
        "shipping_rows": shipping_rows,
        "payment_rows": payment_rows,
        "coupon": coupon,
        "totals": totals,
        "savings": totals["product_discount"] + totals["coupon_discount"],
    }
