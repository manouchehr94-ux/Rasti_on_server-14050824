"""Fail-closed RBAC helpers for the RastiSi Operations & Release Center.

Superusers (platform owners) hold full operational authority. Non-superuser staff
require an explicit ``OpsOperatorPermission`` record with the specific capability
flag enabled; anonymous and non-staff users are always denied.
"""

from __future__ import annotations

from functools import wraps

from django.contrib import messages
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import redirect
from django.urls import reverse

from apps.ops_center.models import OpsOperatorPermission

PERMISSION_FLAGS = (
    ("can_view_ops", "مشاهده مرکز عملیات و گزارش‌ها"),
    ("can_run_backup_ops", "اجرای پشتیبان‌گیری، تست بازیابی، سنجاق و برنامه نگهداری"),
    ("can_manage_bugs", "ثبت، پیگیری و تغییر وضعیت گزارش‌های خطا"),
    ("can_manage_alerts", "تأیید و برطرف‌سازی هشدارهای عملیاتی"),
    ("can_approve_release", "تأیید و فعال‌سازی یک‌کلیکی نسخه‌های انتشار"),
    ("can_execute_rollback", "اجرای بازگشت کنترل‌شده به نسخه قبلی"),
    ("can_manage_automation", "ویرایش تنظیمات اتوماسیون و زمان‌بندی"),
    ("can_manage_permissions", "مدیریت سطح دسترسی اپراتورها"),
)


def is_ops_authenticated_staff(user) -> bool:
    return bool(user and user.is_authenticated and user.is_active and user.is_staff)


def is_platform_owner(user) -> bool:
    """Distinguish the actual platform owner from ordinary staff/operators."""
    return bool(is_ops_authenticated_staff(user) and user.is_superuser)


def user_has_ops_permission(user, flag: str = "can_view_ops") -> bool:
    if not is_ops_authenticated_staff(user):
        return False
    if user.is_superuser:
        return True
    from apps.portal.platform_access import capability_allowed, has_managed_profile
    if has_managed_profile(user):
        return capability_allowed(user, "ops.can_view_ops") and capability_allowed(user, f"ops.{flag}")
    try:
        perm = user.ops_permission
    except OpsOperatorPermission.DoesNotExist:
        return False
    if not perm.can_view_ops:
        return False
    return bool(getattr(perm, flag, False))


def get_user_ops_capabilities(user) -> dict[str, bool]:
    return {flag: user_has_ops_permission(user, flag) for flag, _ in PERMISSION_FLAGS}


def ops_permission_required(flag: str = "can_view_ops"):
    """Gate a Platform Admin Ops view on authentication + explicit operational capability."""

    def decorator(view_func):
        @wraps(view_func)
        def wrapped(request, *args, **kwargs):
            user = getattr(request, "user", None)
            if not user or not user.is_authenticated:
                login_url = reverse("portal_platform_admin:login")
                return redirect(f"{login_url}?next={request.get_full_path()}")
            if not user.is_active or not user.is_staff:
                return HttpResponseForbidden("دسترسی به مرکز عملیات فقط برای مدیران مجاز سامانه فعال است.")
            if not user_has_ops_permission(user, flag):
                if request.method == "POST":
                    messages.error(request, "شما مجوز انجام این عملیات را ندارید.")
                return HttpResponseForbidden("مجوز لازم برای انجام این عملیات برای حساب شما فعال نیست.")
            return view_func(request, *args, **kwargs)

        return wrapped

    return decorator


def ops_owner_required(*, json_response: bool = True):
    """Gate independent WebAuthn enrollment and release authorization strictly to the platform owner."""

    def decorator(view_func):
        @wraps(view_func)
        def wrapped(request, *args, **kwargs):
            user = getattr(request, "user", None)
            if not user or not user.is_authenticated:
                login_url = reverse("portal_platform_admin:login")
                return redirect(f"{login_url}?next={request.get_full_path()}")
            if not is_platform_owner(user):
                if json_response:
                    return JsonResponse(
                        {
                            "ok": False,
                            "error": "این عملیات منحصراً در اختیار مالک اصلی سامانه است؛ مدیران عادی مجاز نیستند.",
                        },
                        status=403,
                    )
                return HttpResponseForbidden("این عملیات منحصراً در اختیار مالک اصلی سامانه است.")
            return view_func(request, *args, **kwargs)

        return wrapped

    return decorator
