"""Explicit method-aware permission registry for delegated platform staff.
Never grant Django admin, support impersonation, release or security approval.
A new route is owner-only until its permission is explicitly registered.
"""
from functools import wraps
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect
from django.contrib.auth.views import redirect_to_login
from django.urls import reverse
from .models import PlatformTeamAccess

# Stable route identifiers are keys, not URL patterns or wildcards.
ROUTES = {
    "home": ("داشبورد", "مشاهده داشبورد", None),
    "stores": ("فروشگاه‌ها", "فهرست فروشگاه‌ها", None),
    "store-detail": ("فروشگاه‌ها", "جزئیات فروشگاه", None),
    "store-add-note": ("فروشگاه‌ها", None, "ثبت یادداشت"),
    "store-suspend": ("فروشگاه‌ها", None, "تعلیق فروشگاه"),
    "store-activate": ("فروشگاه‌ها", None, "فعال‌سازی فروشگاه"),
    "users": ("کاربران فروشگاه", "فهرست مالکان", None),
    "user-detail": ("کاربران فروشگاه", "جزئیات کاربر", None),
    "user-add-note": ("کاربران فروشگاه", None, "ثبت یادداشت کاربر"),
    "domains": ("دامنه‌ها", "فهرست دامنه‌ها", None),
    "domain-check": ("دامنه‌ها", None, "بررسی دامنه"),
    "industries": ("صنف‌ها", "فهرست صنف‌ها", None),
    "industry-detail": ("صنف‌ها", "جزئیات صنف", "عملیات صنف"),
    "plans": ("اشتراک", "مشاهده پلن‌ها", None),
    "features": ("اشتراک", "مشاهده قابلیت‌ها", None),
    "subscriptions": ("اشتراک", "مشاهده اشتراک‌ها", None),
    "coupons": ("کوپن‌ها", "فهرست کوپن‌ها", None),
    "coupon-detail": ("کوپن‌ها", "جزئیات کوپن", None),
    "coupon-add": ("کوپن‌ها", "فرم افزودن", "افزودن کوپن"),
    "coupon-edit": ("کوپن‌ها", "فرم ویرایش", "ویرایش کوپن"),
    "coupon-duplicate": ("کوپن‌ها", None, "تکثیر کوپن"),
    "coupon-status": ("کوپن‌ها", None, "تغییر وضعیت کوپن"),
    "public-site": ("سایت عمومی", "مشاهده محتوا", None),
    "public-site-edit": ("سایت عمومی", "فرم ویرایش محتوا", "ویرایش محتوا"),
    "public-site-reset": ("سایت عمومی", None, "بازنشانی محتوا"),
    "public-photos": ("سایت عمومی", "مشاهده تصاویر", None),
    "public-photo-edit": ("سایت عمومی", "فرم ویرایش تصویر", "ویرایش تصویر"),
    "public-photo-reset": ("سایت عمومی", None, "بازنشانی تصویر"),
    "sms-messages": ("پیامک", "مشاهده پیامک‌ها", None),
    "sms-logs": ("پیامک", "مشاهده گزارش پیامک", None),
    "sms-packages": ("پیامک", "مشاهده بسته‌ها", None),
    "payments": ("مالی", "مشاهده پرداخت‌ها", None),
    "payment-invoice-detail": ("مالی", "مشاهده فاکتور", None),
    "payment-transactions": ("مالی", "مشاهده تراکنش‌ها", None),
    "payment-reconciliation": ("مالی", "مشاهده تطبیق", None),
    "audit-log": ("حسابرسی", "مشاهده تاریخچه", None),
}
ROUTES["sms-templates"] = ("پیامک", "فهرست قالب پیامک", None)
ROUTES["team-provision"] = ("کاربران تیم", "فرم ثبت کاربر جدید", "ثبت کاربر جدید")
# Reviewed ordinary administrative actions. Credential, impersonation and release-control routes remain owner-only.
ROUTES.update({
    'store-extend-trial': ('فروشگاه\u200cها', None, 'انجام / تغییر تمدید دوره آزمایشی'),
    'store-set-trial-end': ('فروشگاه\u200cها', None, 'انجام / تغییر تعیین پایان دوره آزمایشی'),
    'store-end-trial-now': ('فروشگاه\u200cها', None, 'انجام / تغییر پایان دوره آزمایشی'),
    'store-change-plan': ('فروشگاه\u200cها', None, 'انجام / تغییر تغییر پلن فروشگاه'),
    'store-extend-subscription': ('فروشگاه\u200cها', None, 'انجام / تغییر تمدید اشتراک'),
    'store-reinstate-financial-suspension': ('فروشگاه\u200cها', None, 'انجام / تغییر رفع تعلیق مالی'),
    'user-activate': ('فروشگاه\u200cها', None, 'انجام / تغییر فعال\u200cسازی کاربر'),
    'user-suspend': ('فروشگاه\u200cها', None, 'انجام / تغییر تعلیق کاربر'),
    'trial-settings': ('اشتراک', 'مشاهده / فرم تنظیمات دوره آزمایشی', 'انجام / تغییر تنظیمات دوره آزمایشی'),
    'feature-add': ('اشتراک', 'مشاهده / فرم افزودن قابلیت', 'انجام / تغییر افزودن قابلیت'),
    'feature-edit': ('اشتراک', 'مشاهده / فرم ویرایش قابلیت', 'انجام / تغییر ویرایش قابلیت'),
    'assignment-matrix': ('اشتراک', 'مشاهده / فرم ماتریس تخصیص', 'انجام / تغییر ماتریس تخصیص'),
    'plan-migration': ('اشتراک', 'مشاهده / فرم انتقال پلن', 'انجام / تغییر انتقال پلن'),
    'plan-add': ('اشتراک', 'مشاهده / فرم افزودن پلن', 'انجام / تغییر افزودن پلن'),
    'plan-edit': ('اشتراک', 'مشاهده / فرم ویرایش پلن', 'انجام / تغییر ویرایش پلن'),
    'pricing-content': ('اشتراک', 'مشاهده / فرم محتوای تعرفه\u200cها', 'انجام / تغییر محتوای تعرفه\u200cها'),
    'plan-archive': ('اشتراک', None, 'انجام / تغییر بایگانی پلن'),
    'plan-version-publish': ('اشتراک', None, 'انجام / تغییر انتشار نسخه پلن'),
    'subscription-cancel': ('اشتراک', None, 'انجام / تغییر لغو اشتراک'),
    'subscription-suspend': ('اشتراک', None, 'انجام / تغییر تعلیق اشتراک'),
    'subscription-resume': ('اشتراک', None, 'انجام / تغییر بازگشت اشتراک'),
    'public-site-switch': ('سایت عمومی', None, 'انجام / تغییر تغییر سایت عمومی'),
    'public-templates': ('سایت عمومی', 'مشاهده / فرم قالب عمومی', None),
    'gallery-admin': ('سایت عمومی', 'مشاهده / فرم گالری قالب\u200cها', None),
    'template-versions': ('سایت عمومی', 'مشاهده / فرم نسخه\u200cهای قالب', None),
    'industry-new': ('صنف\u200cها', 'مشاهده / فرم صنف جدید', 'انجام / تغییر صنف جدید'),
    'industry-new-version': ('صنف\u200cها', 'مشاهده / فرم نسخه جدید صنف', 'انجام / تغییر نسخه جدید صنف'),
    'industry-review-suggestion': ('صنف\u200cها', None, 'انجام / تغییر بررسی پیشنهاد صنف'),
    'manual-claims': ('مالی', 'مشاهده / فرم ادعاهای پرداخت', None),
    'manual-claim-detail': ('مالی', 'مشاهده / فرم جزئیات ادعای پرداخت', None),
    'manual-claim-receipt': ('مالی', 'مشاهده / فرم رسید پرداخت', None),
    'sms-purchases': ('مالی', 'مشاهده / فرم خرید پیامک', None),
    'payment-manual-add': ('مالی', 'مشاهده / فرم ثبت پرداخت دستی', 'انجام / تغییر ثبت پرداخت دستی'),
    'payment-verify-now': ('مالی', None, 'انجام / تغییر بررسی پرداخت'),
    'payment-duplicate-action': ('مالی', None, 'انجام / تغییر پرداخت تکراری'),
    'manual-claim-action': ('مالی', None, 'انجام / تغییر اقدام ادعای پرداخت'),
    'payment-invoice-refund': ('مالی', None, 'انجام / تغییر درخواست بازپرداخت'),
    'payment-refund-approve': ('مالی', None, 'انجام / تغییر تأیید بازپرداخت'),
    'payment-refund-reject': ('مالی', None, 'انجام / تغییر رد بازپرداخت'),
    'payment-refund-complete': ('مالی', None, 'انجام / تغییر تکمیل بازپرداخت'),
    'sms-purchase-action': ('مالی', None, 'انجام / تغییر اقدام خرید پیامک'),
    'sms-credits': ('پیامک', 'مشاهده / فرم اعتبار پیامک', None),
    'sms-template-edit': ('پیامک', 'مشاهده / فرم ویرایش قالب پیامک', 'انجام / تغییر ویرایش قالب پیامک'),
    'sms-package-add': ('پیامک', 'مشاهده / فرم افزودن بسته پیامک', 'انجام / تغییر افزودن بسته پیامک'),
    'sms-package-edit': ('پیامک', 'مشاهده / فرم ویرایش بسته پیامک', 'انجام / تغییر ویرایش بسته پیامک'),
    'sms-package-archive': ('پیامک', None, 'انجام / تغییر بایگانی بسته پیامک'),
    'sms-credit-adjust': ('پیامک', None, 'انجام / تغییر اصلاح اعتبار پیامک'),
    'notification-catalog': ('اعلان\u200cها', 'مشاهده / فرم فهرست اعلان\u200cها', None),
    'notification-senders': ('اعلان\u200cها', 'مشاهده / فرم فرستنده\u200cها', None),
    'notification-delivery': ('اعلان\u200cها', 'مشاهده / فرم تحویل اعلان\u200cها', None),
    'notification-audit': ('اعلان\u200cها', 'مشاهده / فرم حسابرسی اعلان\u200cها', None),
    "notification-platform-template-preview": ("اعلان‌ها", None, "پیش‌نمایش قالب اعلان"),
    'notification-platform-template': ('اعلان\u200cها', 'مشاهده / فرم قالب اعلان', 'انجام / تغییر قالب اعلان'),
    'notification-sender-toggle': ('اعلان\u200cها', None, 'انجام / تغییر تغییر وضعیت فرستنده'),
    'notification-platform-template-test': ('اعلان\u200cها', None, 'انجام / تغییر تست اعلان'),
    'domain-center': ('دامنه\u200cها', 'مشاهده / فرم مرکز دامنه', None),
    'domain-center-detail': ('دامنه\u200cها', 'مشاهده / فرم جزئیات دامنه', 'انجام / تغییر جزئیات دامنه'),
    'domain-set-primary': ('دامنه\u200cها', None, 'انجام / تغییر تعیین دامنه اصلی'),
    'ops-overview': ('عملیات', 'مشاهده / فرم مرکز عملیات', None),
    'ops-backups': ('عملیات', 'مشاهده / فرم پشتیبان\u200cها', None),
    'ops-backup-sets': ('عملیات', 'مشاهده / فرم مجموعه پشتیبان\u200cها', None),
    'ops-ci': ('عملیات', 'مشاهده / فرم نتایج CI', None),
    'ops-releases': ('عملیات', 'مشاهده / فرم نسخه\u200cها', None),
    'ops-release-history': ('عملیات', 'مشاهده / فرم تاریخچه نسخه\u200cها', None),
    'ops-release-detail': ('عملیات', 'مشاهده / فرم جزئیات نسخه', None),
    'ops-bugs': ('عملیات', 'مشاهده خطاها', 'ثبت خطا'),
    'ops-alerts': ('عملیات', 'مشاهده / فرم هشدارها', None),
    'ops-jobs': ('عملیات', 'مشاهده / فرم کارهای عملیاتی', None),
    'ops-job-detail': ('عملیات', 'مشاهده / فرم جزئیات کار', None),
    'ops-job-status-json': ('عملیات', 'مشاهده / فرم وضعیت کار', None),
    'ops-bug-detail': ('عملیات', 'مشاهده / فرم جزئیات خطا', 'انجام / تغییر جزئیات خطا'),
    'ops-health-probe': ('عملیات', None, 'انجام / تغییر بررسی سلامت'),
    'ops-bug-sync-ci': ('عملیات', None, 'انجام / تغییر همگام\u200cسازی خطاها'),
    'ops-alert-action': ('عملیات', None, 'انجام / تغییر اقدام هشدار'),
})

PERMISSIONS = {f"{route}.{action}": (group, label)
               for route, (group, read, write) in ROUTES.items()
               for action, label in (("view", read), ("write", write)) if label}


# Secondary service gates are explicit and remain independent of route grants.
CAPABILITIES = {
    "notification.view_notification_catalog": ("اعلان‌ها", "دسترسی فهرست اعلان"),
    "notification.manage_platform_templates": ("اعلان‌ها", "مدیریت قالب‌های اعلان"),
    "notification.view_notification_delivery": ("اعلان‌ها", "گزارش تحویل اعلان"),
    "notification.manage_email_senders": ("اعلان‌ها", "مدیریت فرستنده"),
    "notification.send_notification_tests": ("اعلان‌ها", "ارسال اعلان آزمایشی"),
    "stores.domain_center_view": ("دامنه‌ها", "مشاهده مرکز دامنه"),
    "stores.domain_center_operate": ("دامنه‌ها", "عملیات دامنه"),
    "stores.domain_center_suspend": ("دامنه‌ها", "تعلیق / بازیابی دامنه"),
    "stores.domain_center_assign": ("دامنه‌ها", "تخصیص کارشناس دامنه"),
    "stores.domain_center_audit": ("دامنه‌ها", "حسابرسی دامنه"),
    "billing.review_manual_payments": ("مالی", "تأیید و بررسی پرداخت دستی"),
    "ops.can_view_ops": ("عملیات", "مشاهده عملیات"),
    "ops.can_manage_bugs": ("عملیات", "مدیریت خطاها"),
    "ops.can_manage_alerts": ("عملیات", "مدیریت هشدارها"),
}
ACTIONS = {
    "trial-settings": ("policy", "limits"),
    "feature-edit": ("save", "technical", "commercial"),  # emergency kill remains owner-only
    "assignment-matrix": ("create_draft", "save"),
    "plan-migration": ("execute", "preview"),
    "pricing-content": ("feature", "faq_save", "faq_delete", "service_save"),
    "notification-platform-template": ("save", "reset"),
    "industry-detail": ("validate", "toggle_active"),
    "ops-alert-action": ("create", "ack", "resolve"),
    "coupon-status": ("enable", "disable", "archive"),
    "payment-duplicate-action": ("refund", "resolve"),
    "sms-purchase-action": ("complete", "cancel", "refund"),
    "manual-claim-action": ("approve", "reject"),
    "domain-center-detail": ("assist_plan", "assist_execute", "assist_readback", "assist_escalate",
        "refresh_dns", "recheck_ownership", "start_provisioning", "retry", "reconcile", "renew",
        "restore_configuration", "assist_instructions", "assist_access_in_use", "escalate", "assign",
        "unassign", "cancel", "assist_assign", "assist_start", "assist_ask", "assist_complete",
        "assist_decline", "assist_cancel", "suspend", "restore", "disconnect", "reconnect"),
}
PERMISSIONS.update(CAPABILITIES)
ACTION_DEFAULTS = {"feature-edit": "save", "notification-platform-template": "save",
                   "plan-migration": "preview"}
ACTION_LABELS = {
    "policy": "سیاست دوره آزمایشی", "limits": "سقف‌های دوره آزمایشی", "save": "ذخیره",
    "technical": "وضعیت فنی قابلیت", "commercial": "وضعیت تجاری قابلیت", "create_draft": "ساخت پیش‌نویس",
    "execute": "اجرای انتقال", "preview": "پیش‌نمایش", "feature": "متن قابلیت",
    "faq_save": "ثبت پرسش", "faq_delete": "حذف پرسش", "service_save": "ثبت خدمت",
    "reset": "بازنشانی قالب", "validate": "اعتبارسنجی صنف", "toggle_active": "تغییر وضعیت صنف",
    "create": "ثبت هشدار", "ack": "تأیید مشاهده هشدار",
    "enable": "فعال‌سازی", "disable": "غیرفعال‌سازی", "archive": "بایگانی",
    "approve": "تأیید", "reject": "رد", "resolve": "رفع مشکل", "refund": "بازپرداخت",
    "complete": "تکمیل", "cancel": "لغو", "assign": "تخصیص", "unassign": "لغو تخصیص",
    "refresh_dns": "بررسی DNS", "recheck_ownership": "بررسی مالکیت", "start_provisioning": "آماده‌سازی",
    "retry": "تلاش مجدد", "reconcile": "تطبیق", "renew": "تمدید", "restore_configuration": "بازگردانی تنظیمات",
    "assist_plan": "برنامه اتصال کمکی", "assist_execute": "اجرای اتصال کمکی", "assist_readback": "بررسی نتیجه",
    "assist_escalate": "ارجاع عملیات نامشخص", "assist_instructions": "ارسال راهنما",
    "assist_access_in_use": "ثبت استفاده از دسترسی", "escalate": "ارجاع", "assist_assign": "تخصیص کارشناس",
    "assist_start": "شروع کار", "assist_ask": "پرسش از مشتری", "assist_complete": "پایان کار",
    "assist_decline": "رد درخواست", "assist_cancel": "لغو درخواست", "suspend": "تعلیق",
    "restore": "بازگشت", "disconnect": "قطع اتصال", "reconnect": "اتصال مجدد",
}
for _route, _actions in ACTIONS.items():
    for _action in _actions:
        PERMISSIONS[f"action.{_route}.{_action}"] = (ROUTES[_route][0], f"{ROUTES[_route][2]}: {ACTION_LABELS[_action]}")

def capability_allowed(user, key):
    if is_platform_owner(user):
        return True
    row = team_access(user)
    return bool(row and isinstance(row.permissions, list) and key in CAPABILITIES and key in row.permissions)


PERSONAL_ROUTES = frozenset(['account-security', 'inbox-action', 'inbox-detail', 'inbox-go', 'inbox-home', 'inbox-preferences', 'inbox-push-subscribe', 'inbox-push-unsubscribe', 'inbox-read-all', 'inbox-summary', 'inbox-sw', 'inbox-test', 'login', 'logout', 'password-setup', 'team-home'])
RESTRICTED_ROUTES = frozenset(['team-adopt', 'master-studio', 'billing-zibal-settings', 'configuration', 'master-studio-api', 'master-studio-gallery-catalogue', 'master-studio-gallery-preview', 'master-studio-instruction', 'master-studio-media-upload', 'master-studio-template-live-preview', 'master-studio-workspace', 'ops-automation', 'ops-backup-action', 'ops-backup-set-action', 'ops-build-request-create', 'ops-build-request-status-json', 'ops-build-request-verify', 'ops-ci-sync', 'ops-owner-auth-status', 'ops-owner-enroll-begin', 'ops-owner-enroll-complete', 'ops-owner-ssh-cancel', 'ops-owner-ssh-status', 'ops-owner-ssh-submit-code', 'ops-permissions', 'ops-portable-status', 'ops-portable-upload-chunk', 'ops-portable-upload-direct', 'ops-portable-upload-finalize', 'ops-portable-upload-init', 'ops-portable-upload-status', 'ops-release-activate', 'ops-release-approve', 'ops-release-authorize-activate', 'ops-release-owner-auth-begin', 'ops-release-owner-auth-complete', 'ops-release-owner-ssh-begin', 'ops-release-owner-ssh-complete', 'ops-release-prepare-backup', 'ops-release-rollback', 'ops-release-stage', 'ops-releases-discover', 'ops-rollback-owner-auth-begin', 'ops-rollback-owner-auth-complete', 'ops-rollback-owner-ssh-begin', 'ops-rollback-owner-ssh-complete', 'ops-scheduler-apply', 'payment-gateways', 'sms-providers', 'sms-settings', 'store-support-login', 'team-edit', 'team-manage', 'team-reset-password'])

def is_platform_owner(user):
    return bool(user.is_authenticated and user.is_active and user.is_staff and user.is_superuser)


def team_access(user):
    if not (user.is_authenticated and user.is_active and user.is_staff and not user.is_superuser):
        return None
    row = PlatformTeamAccess.objects.filter(user=user, enabled=True).first()
    if row is not None:
        from apps.stores.services.domain_center_service import is_platform_identity
        if not is_platform_identity(user):
            return None
    return row


def is_managed_team(user):
    return team_access(user) is not None

def has_managed_profile(user):
    return bool(user.is_authenticated and not user.is_superuser and PlatformTeamAccess.objects.filter(user=user).exists())


NOTIFICATION_CAPS = {
    "notification-catalog": "notification.view_notification_catalog",
    "notification-senders": "notification.manage_email_senders",
    "notification-sender-toggle": "notification.manage_email_senders",
    "notification-delivery": "notification.view_notification_delivery",
    "notification-audit": "notification.view_notification_delivery",
    "notification-platform-template": "notification.manage_platform_templates",
    "notification-platform-template-preview": "notification.manage_platform_templates",
    "notification-platform-template-test": "notification.send_notification_tests",
}


def grants_allow(grants, route, method="GET"):
    if not isinstance(grants, list) or any(not isinstance(key, str) for key in grants):
        return False
    if method not in {"GET", "HEAD", "POST"}:
        return False
    key = f"{route}.{'view' if method in ('GET', 'HEAD') else 'write'}"
    if key not in PERMISSIONS or key not in grants:
        return False
    required = []
    if route in NOTIFICATION_CAPS:
        required.append(NOTIFICATION_CAPS[route])
    if route in {"domain-center", "domain-center-detail"}:
        required.append("stores.domain_center_view")
    if route.startswith("ops-"):
        required.append("ops.can_view_ops")
        if method == "POST" and route in {"ops-bugs", "ops-bug-detail", "ops-bug-sync-ci"}:
            required.append("ops.can_manage_bugs")
        if route == "ops-alert-action":
            required.append("ops.can_manage_alerts")
    if route in {"payment-duplicate-action", "manual-claim-action"}:
        required.append("billing.review_manual_payments")
    return all(cap in grants for cap in required)


def allowed(user, route, method="GET"):
    if is_platform_owner(user):
        return True
    if method not in {"GET", "HEAD", "POST"}:
        return False
    access = team_access(user)
    return bool(access and grants_allow(access.permissions, route, method))


def platform_permission_required(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if is_platform_owner(request.user):
            return view(request, *args, **kwargs)
        if request.user.is_authenticated:
            if is_managed_team(request.user):
                match = request.resolver_match
                if match and match.namespace == "portal_platform_admin" and allowed(request.user, match.url_name, request.method):
                    return view(request, *args, **kwargs)
                raise PermissionDenied
        # Preserve the existing login/denial behavior for non-team identities.
        return redirect_to_login(request.get_full_path(), reverse("portal_platform_admin:login"))
    return wrapper


class ManagedTeamBoundaryMiddleware:
    """Managed accounts cannot fall through to legacy platform gates or new routes."""
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        match = request.resolver_match
        user = request.user
        if not match or not user.is_authenticated or is_platform_owner(user):
            return None
        if match.namespace == "admin" and has_managed_profile(user):
            raise PermissionDenied
        if match.namespace != "portal_platform_admin":
            return None
        row = PlatformTeamAccess.objects.filter(user=user).first()
        if not row:
            return None  # Existing specialized notification/domain teams retain their separate gates.
        if match.url_name == "logout":
            return None
        if (not row.enabled or not user.is_active or not user.is_staff
                or request.session.get("platform_team_epoch", 0) != row.session_epoch
                or not team_access(user)):
            from django.contrib.auth import logout
            logout(request)
            if match.url_name == "login":
                return None
            raise PermissionDenied
        if match.url_name in {"login", "password-setup"}:
            return None
        if match.url_name in PERSONAL_ROUTES:
            return None
        if not allowed(user, match.url_name, request.method):
            raise PermissionDenied
        if request.method == "POST" and match.url_name in ACTIONS:
            action = view_kwargs.get("action") or request.POST.get("action", ACTION_DEFAULTS.get(match.url_name, ""))
            if action not in ACTIONS[match.url_name] or f"action.{match.url_name}.{action}" not in row.permissions:
                raise PermissionDenied
        return None
