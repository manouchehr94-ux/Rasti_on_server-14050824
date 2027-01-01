from functools import wraps
from urllib.parse import urlencode

from django.conf import settings
from django.http import Http404
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect, render

from apps.stores.authorization import get_active_membership, membership_has_permission
from apps.stores.hostnames import build_cross_host_url
from apps.stores.resolution import resolve_store_for_admin_request


def _resolve_admin_store_or_404(request):
    """Resolve the Store this admin-portal request is for, or raise ``Http404``.

    Uses ``apps.stores.resolution.resolve_store_for_admin_request`` — the
    Phase 1C admin-host-aware resolver — so a request that arrives on a
    Store's *public* storefront domain (or any host that isn't a real
    ``admin_subdomain`` match or an approved local-dev/test host) never
    reaches any merchant-admin view at all, authenticated or not. A plain
    404 (not a redirect, not a 403) is used deliberately: it reveals
    nothing about whether *any* Store's admin portal exists on this host,
    matching the same fail-closed, non-existence-revealing policy the rest
    of the codebase already uses for cross-Store object lookups (see
    ``00_PROJECT_MASTER_REFERENCE.md`` §9.2).
    """
    store = resolve_store_for_admin_request(request)
    if store is None:
        raise Http404
    return store


def admin_host_required(view_func):
    """Gate for admin-portal views that don't yet have an authenticated user
    to check membership for (currently only ``admin_login``). Rejects with
    404 exactly like ``staff_required`` does, before any authentication or
    membership check — a disallowed host must 404 regardless of whether the
    visitor is logged in, staff, or a member of any Store."""

    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        _resolve_admin_store_or_404(request)
        return view_func(request, *args, **kwargs)

    return wrapper


def staff_required(view_func):
    """دسترسی به پنل مدیریت را فقط به اعضای فعال همان فروشگاه، از طریق میزبان مدیریت مجاز، می‌دهد.

    به ترتیب:

    1. میزبان درخواست باید به یک Store معتبر resolve شود — از طریق
       ``Store.admin_subdomain`` واقعی، یا (فقط برای توسعه/تست) میزبان
       تأییدشده‌ی محلی (نگاه کنید به ``apps.stores.resolution.resolve_store_for_admin_request``).
       در غیر این صورت ``404`` بدون توجه به وضعیت ورود کاربر — دامنه‌ی
       عمومی فروشگاه هرگز نباید پنل مدیریت را افشا کند.
    2. کاربر باید احراز هویت شده باشد؛ در غیر این صورت به ورودِ مرکزیِ
       راستیسی (Section 4) هدایت می‌شود — نه صفحه‌ی محلیِ قدیمیِ
       ``/admin-portal/login/`` (که فقط برایِ بازیابی/سازگاری نگه داشته
       شده، مثلِ ایمیل+رمزِ عبورِ مالک). مقصدِ بازگشت با یک توکنِ امضاشده
       (``handoff_service.build_admin_return_token``) حمل می‌شود، نه یک
       URL خام — پس نه open-redirect ممکن است، نه دستکاری/بازپخش
       (replay؛ توکن کوتاه‌عمر و متصل به همین admin_subdomain است).
    3. کاربر باید یک ``StoreMembership`` با وضعیت ``ACTIVE`` دقیقاً برای
       همان Store داشته باشد (نگاه کنید به ``apps.stores.authorization``) —
       این تنها معیارِ دسترسی است. ``user.is_staff`` (پرچمِ سراسریِ جنگو
       برایِ دسترسی به سایتِ ادمین) اینجا عمداً بررسی نمی‌شود: مالکِ یک
       فروشگاه که از مسیرِ ثبت‌نامِ موبایل+OTP ساخته شده هرگز
       ``is_staff=True`` نمی‌گیرد، پس بررسیِ آن اینجا هر مالکِ واقعی را
       رد می‌کرد — دقیقاً همان مشکلِ tenant-blind‌ای که
       ``apps.stores.authorization`` مستند می‌کند که این دکوراتور باید
       جایگزینش کرده باشد.

    Caches the resolved membership on ``request.store_membership`` so
    ``permission_required`` (and templates, via
    ``apps.dashboard.context_processors.merchant_permissions``) don't repeat
    the same query for the rest of this request.
    """

    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        store = _resolve_admin_store_or_404(request)

        if not request.user.is_authenticated:
            from apps.portal.services.handoff_service import build_admin_return_token

            token = build_admin_return_token(
                admin_subdomain=store.admin_subdomain, destination_path=request.get_full_path(),
            )
            params = urlencode({"admin_return": token})
            central_login = build_cross_host_url(
                request, hostname=settings.RASTISI_PLATFORM_PRIMARY_HOST, path="/login/",
            )
            return redirect(f"{central_login}?{params}")

        membership = getattr(request, "_access_membership", None)
        if membership is None or membership.store_id != store.pk:
            membership = get_active_membership(request.user, store)
        if membership is None:
            return redirect("catalog:home")

        from .operation_registry import operation_allowed
        match = getattr(request, "resolver_match", None)
        if match and match.namespace == "dashboard" and not operation_allowed(membership, match.url_name, request.method):
            raise PermissionDenied
        if membership.permission_snapshot is not None and not getattr(view_func, "_merchant_permissions", None):
            # Existing dynamic gates select the required permission after parsing the operation.
            if view_func.__name__ not in {
                "product_bulk_action", "customer_bulk_action", "billing_card_claim_cancel", "billing_card_claim_receipt",
                "platform_checkout", "platform_checkout_pay", "platform_checkout_status",
                "platform_checkout_coupon_apply", "platform_checkout_coupon_remove",
            }:
                raise PermissionDenied
        request.store = store
        request.store_membership = membership
        if membership.permission_snapshot is not None and request.method not in ("GET", "HEAD", "OPTIONS"):
            match = getattr(request, "resolver_match", None)
            name = match.url_name if match else ""
            # Media and variant changes to an existing product are edits too.
            # Stock operations intentionally retain their separately granted permission.
            if (name.startswith(("product-image-", "product-video-", "product-option-", "product-options-", "product-variant-", "product-variants-"))
                    and name != "product-variants-bulk-stock" and kwargs.get("pk")):
                from apps.catalog.models import Product
                from apps.stores.authorization import PRODUCT_CREATE, PRODUCT_EDIT
                product = Product.objects.filter(store=store, pk=kwargs["pk"]).first()
                if product is not None:
                    needed = PRODUCT_CREATE if product.is_draft_placeholder else PRODUCT_EDIT
                    if not membership_has_permission(membership, needed):
                        raise PermissionDenied
        return view_func(request, *args, **kwargs)

    return wrapper


def permission_required(*permissions):
    """Additional per-action gate on top of ``staff_required``.

    Accepts one or more permission keys from ``apps.stores.authorization``;
    access is granted if the membership holds *any* of them (OR semantics) —
    needed for views like ``product_form`` that serve both creation and
    editing behind one endpoint.

    Must be applied *inside* (i.e. closer to the view than)
    ``staff_required``, since it assumes ``request.store``/
    ``request.store_membership`` are already the authorized, resolved Store
    and the requesting user's membership in it. Denies with an actual HTTP
    403 response (``dashboard/403.html``) — this never leaks whether the
    underlying object/action exists to a member who simply lacks the role
    for it, but is explicit (unlike ``staff_required``'s redirect) that the
    user *is* a legitimate dashboard member, just not permitted to do this
    specific thing.
    """

    def decorator(view_func):
        @wraps(view_func)
        def wrapper(request, *args, **kwargs):
            membership = getattr(request, "store_membership", None)
            if not any(membership_has_permission(membership, p) for p in permissions):
                return render(request, "dashboard/403.html", status=403)
            return view_func(request, *args, **kwargs)

        wrapper._merchant_permissions = permissions
        return wrapper

    return decorator


# Nonstandard legacy routes already have individually reviewed authentication,
# recipient, token, or dynamic action checks. No new route is implicitly added.
EXPLICIT_NONSTANDARD_ROUTES = frozenset({
    "account-security", "password-setup", "login", "handoff", "exit-support-mode",
    "product-bulk-action", "customer-bulk-action",
    "inbox-home", "inbox-summary", "inbox-read-all", "inbox-preferences",
    "inbox-push-subscribe", "inbox-push-unsubscribe", "inbox-test", "inbox-sw",
    "inbox-detail", "inbox-go", "inbox-action", "storefront-builder-v4-draft-overlay",
    "billing-card-claim-cancel", "billing-card-claim-receipt",
    "sms-checkout", "sms-checkout-pay", "sms-checkout-status",
    "platform-checkout", "platform-checkout-pay", "platform-checkout-coupon-apply",
    "platform-checkout-coupon-remove", "platform-checkout-status",
})


class MerchantRouteBoundaryMiddleware:
    """All non-owner staff are confined to the reviewed route registry."""
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        match = request.resolver_match
        if not match or not request.path_info.startswith("/admin-portal/"):
            return None
        from .operation_registry import PERSONAL_ROUTES, ROUTES, operation_allowed, required_semantics, semantic_allowed
        if match.namespace == "dashboard" and match.url_name in PERSONAL_ROUTES:
            return None
        if match.namespace == "dashboard" and match.url_name not in ROUTES:
            raise PermissionDenied
        if not request.user.is_authenticated:
            return None
        store = resolve_store_for_admin_request(request)
        if store is None:
            return None  # original host checks remain authoritative
        membership = get_active_membership(request.user, store)
        if membership is None:
            return None  # preserve login/handoff/tenant boundary response
        request._access_membership = membership
        if match.namespace != "dashboard" or not operation_allowed(membership, match.url_name, request.method):
            from apps.stores.models import StoreMembership
            if membership.role != StoreMembership.Role.OWNER:
                raise PermissionDenied
        if any(not semantic_allowed(membership, key) for key in required_semantics(match.url_name or "", request.method)):
            raise PermissionDenied
        if request.method == "POST" and match.url_name in ROUTES:
            from .action_registry import form_action_allowed
            if not form_action_allowed(membership, ROUTES[match.url_name][0], request.POST):
                raise PermissionDenied
        return None
