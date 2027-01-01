"""Self-service administrative session and password management."""
import hashlib
import uuid
from datetime import timedelta

from django.contrib.auth import logout, update_session_auth_hash
from django.contrib.auth.forms import PasswordChangeForm
from django.core.exceptions import PermissionDenied
from django.db.models import Exists
from django.shortcuts import render, redirect, get_object_or_404
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from .models import FirstPasswordChange, ManagedAccessSession


def session_digest(request):
    key = request.session.session_key
    return hashlib.sha256(key.encode()).hexdigest() if key else None


class AccessSessionMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        old_user = request.user if request.user.is_authenticated else None
        digest = session_digest(request) if old_user else None
        if old_user and digest:
            row = ManagedAccessSession.objects.filter(digest=digest).annotate(
                password_required=Exists(FirstPasswordChange.objects.filter(user_id=old_user.pk))
            ).first()
            if row is not None:
                if row.user_id != old_user.pk or row.revoked_at:
                    logout(request)
                else:
                    # One request-local read supplies both revocation and
                    # first-password checks. Never cache across requests.
                    request._managed_access_session = row
                    request._access_password_required = row.password_required
        response = self.get_response(request)
        if old_user and digest and not request.user.is_authenticated:
            ManagedAccessSession.objects.filter(digest=digest, user_id=old_user.pk, revoked_at__isnull=True).update(revoked_at=timezone.now())
        return response

    def process_view(self, request, view_func, view_args, view_kwargs):
        match = request.resolver_match
        if not match or not request.user.is_authenticated or match.namespace not in {"dashboard", "portal_platform_admin"}:
            return None
        digest = session_digest(request)
        if not digest:
            return None
        now = timezone.now()
        row = getattr(request, "_managed_access_session", None)
        created = False
        if row is None or row.digest != digest:
            row, created = ManagedAccessSession.objects.get_or_create(
                digest=digest, defaults={"user": request.user, "expires_at": request.session.get_expiry_date()})
        if row.user_id != request.user.pk or row.revoked_at:
            logout(request)
            raise PermissionDenied
        if not created and row.last_seen < now - timedelta(minutes=5):
            ManagedAccessSession.objects.filter(pk=row.pk, revoked_at__isnull=True).update(
                last_seen=now, expires_at=request.session.get_expiry_date())
        return None


@never_cache
@require_http_methods(["GET", "POST"])
def account_security(request):
    if not request.user.is_authenticated:
        raise PermissionDenied
    scope = request.resolver_match.namespace
    if scope == "dashboard":
        from apps.stores.resolution import resolve_store_for_admin_request
        from apps.stores.authorization import get_active_membership
        store = resolve_store_for_admin_request(request)
        if store is None or get_active_membership(request.user, store) is None:
            raise PermissionDenied
    else:
        from apps.portal.platform_access import is_platform_owner, is_managed_team
        from apps.portal.platform_admin_views import _is_notification_team, _is_domain_center_team
        if not any(f(request.user) for f in (is_platform_owner, is_managed_team, _is_notification_team, _is_domain_center_team)):
            raise PermissionDenied
    form = PasswordChangeForm(request.user)
    current = session_digest(request)
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "change_password":
            form = PasswordChangeForm(request.user, request.POST)
            if form.is_valid() and request.user.check_password(form.cleaned_data["new_password1"]):
                form.add_error("new_password1", "رمز جدید باید متفاوت باشد.")
            if form.is_valid():
                user = form.save()
                ManagedAccessSession.objects.filter(user=user, revoked_at__isnull=True).update(revoked_at=timezone.now())
                update_session_auth_hash(request, user)
                return redirect(f"{scope}:account-security")
        elif action == "revoke":
            try:
                public_id = uuid.UUID(request.POST.get("session_id", ""))
            except (ValueError, TypeError):
                raise PermissionDenied
            row = get_object_or_404(ManagedAccessSession, user=request.user, public_id=public_id,
                                     revoked_at__isnull=True)
            if row.digest == current:
                raise PermissionDenied
            ManagedAccessSession.objects.filter(pk=row.pk).update(revoked_at=timezone.now())
            return redirect(f"{scope}:account-security")
        else:
            raise PermissionDenied
    rows = ManagedAccessSession.objects.filter(user=request.user, revoked_at__isnull=True,
                                                 expires_at__gt=timezone.now()).order_by("-last_seen")
    if scope == "dashboard":
        back = "dashboard:dashboard"
    elif is_platform_owner(request.user):
        back = "portal_platform_admin:home"
    elif is_managed_team(request.user):
        back = "portal_platform_admin:team-home"
    elif _is_notification_team(request.user):
        back = "portal_platform_admin:notification-catalog"
    else:
        back = "portal_platform_admin:domain-center"
    return render(request, "access/account_security.html", {"form": form, "rows": rows, "current_digest": current, "back": back})
