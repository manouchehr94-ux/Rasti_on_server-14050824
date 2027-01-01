"""First-login password setup; enforced before privileged request dispatch."""
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.forms import SetPasswordForm
from django.db import transaction
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from .models import FirstPasswordChange

SCOPES = {"dashboard": "dashboard:password-setup", "portal": "portal:password-setup",
          "portal_platform_admin": "portal_platform_admin:password-setup"}


class FirstPasswordMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        match = request.resolver_match
        if not request.user.is_authenticated or not match:
            return None
        scope = match.namespace.split(":")[0]
        # Merchant builder shares the admin prefix but has its own namespace.
        if scope not in SCOPES and request.path_info.startswith("/admin-portal/"):
            scope = "dashboard"
        if scope not in SCOPES:
            return None
        if scope == "dashboard":
            from apps.stores.resolution import resolve_store_for_admin_request
            if resolve_store_for_admin_request(request) is None:
                return None
        if match.view_name == SCOPES[scope] or match.url_name == "logout":
            return None
        required = getattr(request, "_access_password_required", None)
        if required is None:
            required = FirstPasswordChange.objects.filter(user_id=request.user.pk).exists()
        if required:
            return redirect(SCOPES[scope])
        return None


@never_cache
@require_http_methods(["GET", "POST"])
def password_setup(request):
    scope = request.resolver_match.namespace
    destinations = {"dashboard": "dashboard:dashboard", "portal": "portal:app-home",
                    "portal_platform_admin": "portal_platform_admin:home"}
    if scope == "dashboard":
        from apps.stores.resolution import resolve_store_for_admin_request
        from django.http import Http404
        if resolve_store_for_admin_request(request) is None:
            raise Http404
    if not request.user.is_authenticated:
        return redirect("portal_platform_admin:login" if scope == "portal_platform_admin" else
                        "dashboard:login" if scope == "dashboard" else "portal:login")
    if scope == "portal_platform_admin":
        from apps.portal.platform_access import is_managed_team
        if is_managed_team(request.user):
            destinations[scope] = "portal_platform_admin:team-home"
    if not FirstPasswordChange.objects.filter(user_id=request.user.pk).exists():
        return redirect(destinations[scope])
    form = SetPasswordForm(request.user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        if request.user.check_password(form.cleaned_data["new_password1"]):
            form.add_error("new_password1", "رمز جدید نباید با رمز موقت یکسان باشد.")
            return render(request, "access/password_setup.html", {"form": form})
        with transaction.atomic():
            marker = FirstPasswordChange.objects.select_for_update().filter(user_id=request.user.pk).first()
            if marker:
                user = form.save()
                marker.delete()
                update_session_auth_hash(request, user)
        return redirect(destinations[scope])
    return render(request, "access/password_setup.html", {"form": form})
