import secrets
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import UsernameField
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.validators import validate_email
from django.db import transaction, IntegrityError
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from apps.stores.models import FirstPasswordChange
from .models import PlatformTeamAccess, PlatformAccessPreset
from .platform_access import PERMISSIONS, is_platform_owner, is_managed_team, allowed, team_access
from .services.platform_config_service import record_platform_audit_event


def _owner(request):
    if not is_platform_owner(request.user):
        raise PermissionDenied


def _groups(selected=(), available=None):
    groups = {}
    for key, (group, label) in PERMISSIONS.items():
        if available is not None and key not in available:
            continue
        groups.setdefault(group, []).append({"key": key, "label": label, "checked": key in selected})
    return groups


def _legacy_team_candidates():
    from apps.stores.models import StoreMembership
    from .models import OwnerProfile
    return get_user_model().objects.filter(is_staff=True, is_superuser=False).exclude(
        pk__in=PlatformTeamAccess.objects.values("user_id")).exclude(
        pk__in=OwnerProfile.objects.values("user_id")).exclude(
        pk__in=StoreMembership.objects.filter(status=StoreMembership.MembershipStatus.ACTIVE).values("user_id")
    ).order_by("username")


def _presets(available=None):
    return [{"name": row.name, "permissions": row.permissions}
            for row in PlatformAccessPreset.objects.order_by("name")
            if isinstance(row.permissions, list) and (available is None or set(row.permissions) <= set(available))]


def _save_preset(request, keys):
    name = request.POST.get("preset_name", "").strip()
    if not name:
        return
    _owner(request)
    if len(name) > 80:
        raise ValidationError("نام الگو حداکثر ۸۰ نویسه است.")
    preset, _ = PlatformAccessPreset.objects.update_or_create(name=name, defaults={"permissions": keys})
    record_platform_audit_event(actor=request.user, action_code="platform_team.preset_saved",
        object_type="PlatformAccessPreset", object_id=preset.pk, after={"name": name, "permissions": keys})


def team_home(request):
    if not is_managed_team(request.user):
        raise PermissionDenied
    return render(request, "portal/platform_admin/team_home.html")


@never_cache
@require_http_methods(["GET", "POST"])
def team_manage(request):
    owner = is_platform_owner(request.user)
    delegated = request.resolver_match.url_name == "team-provision"
    if not owner and not (delegated and allowed(request.user, "team-provision", request.method)):
        raise PermissionDenied
    available = set(PERMISSIONS) if owner else set(team_access(request.user).permissions) & set(PERMISSIONS) - {"team-provision.view", "team-provision.write"}
    error = ""
    temporary = None
    if request.method == "POST":
        try:
            username = UsernameField(max_length=150).clean(request.POST.get("username", ""))
            email = request.POST.get("email", "").strip().lower()
            if email:
                validate_email(email)
            keys = sorted(set(request.POST.getlist("permissions")))
            if not set(keys) <= available:
                raise ValidationError("دسترسی نامعتبر است.")
            User = get_user_model()
            with transaction.atomic():
                if not owner:
                    actor_access = PlatformTeamAccess.objects.select_for_update().get(user=request.user, enabled=True)
                    if "team-provision.write" not in actor_access.permissions or not set(keys) <= set(actor_access.permissions):
                        raise PermissionDenied
                if User.objects.filter(username__iexact=username).exists() or (email and User.objects.filter(email__iexact=email).exists()):
                    raise ValidationError("این شناسه یا ایمیل قبلاً ثبت شده است.")
                temporary = secrets.token_urlsafe(24)
                username = User._meta.get_field("username").clean(username, None)
                user = User.objects.create_user(username=username, email=email, password=temporary,
                                                is_staff=True, is_superuser=False,
                                                first_name=request.POST.get("full_name", "").strip()[:150])
                PlatformTeamAccess.objects.create(user=user, permissions=keys)
                _save_preset(request, keys)
                FirstPasswordChange.objects.create(user=user)
                record_platform_audit_event(actor=request.user, action_code="platform_team.created",
                    object_type="User", object_id=user.pk, after={"permissions": keys})
        except (ValidationError, IntegrityError):
            temporary = None
            error = "شناسه یا اطلاعات نامعتبر، تکراری یا دارای دسترسی غیرمجاز است."
        else:
            messages.success(request, "حساب ساخته شد. رمز موقت فقط همین بار نمایش داده می‌شود.")
    return render(request, "portal/platform_admin/team_manage.html", {"rows": PlatformTeamAccess.objects.select_related("user") if owner else [], "owner": owner,
                  "owners": get_user_model().objects.filter(is_superuser=True, is_staff=True).order_by("username") if owner else [],
                  "legacy_team": _legacy_team_candidates() if owner else [],
                  "groups": _groups(available=available), "presets": _presets(available), "error": error, "temporary": temporary})


@never_cache
@require_http_methods(["GET", "POST"])
def team_edit(request, pk):
    _owner(request)
    row = get_object_or_404(PlatformTeamAccess.objects.select_related("user"), pk=pk, user__is_superuser=False)
    error = ""
    if request.method == "POST":
        keys = sorted(set(request.POST.getlist("permissions")))
        if not set(keys) <= PERMISSIONS.keys() or len(request.POST.get("preset_name", "").strip()) > 80:
            error = "دسترسی یا نام الگو نامعتبر است."
        else:
            with transaction.atomic():
                row = PlatformTeamAccess.objects.select_for_update().get(pk=pk, user__is_superuser=False)
                before = {"permissions": row.permissions, "enabled": row.enabled}
                row.permissions = keys
                row.enabled = request.POST.get("enabled") == "on"
                if before["enabled"] and not row.enabled:
                    from django.utils import timezone
                    from apps.stores.models import ManagedAccessSession
                    row.session_epoch += 1
                    ManagedAccessSession.objects.filter(user_id=row.user_id, revoked_at__isnull=True).update(revoked_at=timezone.now())
                row.save(update_fields=["permissions", "enabled", "session_epoch"])
                _save_preset(request, keys)
                record_platform_audit_event(actor=request.user, action_code="platform_team.changed", object_type="User",
                    object_id=row.user_id, before=before, after={"permissions": keys, "enabled": row.enabled})
            messages.success(request, "دسترسی‌ها ذخیره شد.")
            return redirect("portal_platform_admin:team-manage")
    return render(request, "portal/platform_admin/team_edit.html", {"row": row, "groups": _groups(row.permissions), "presets": _presets(), "error": error})


@never_cache
@require_http_methods(["POST"])
def team_reset_password(request, pk):
    """Owner alone may reset a dedicated platform account, not a merchant identity."""
    _owner(request)
    from apps.stores.models import ManagedAccessSession, StoreMembership
    from apps.portal.models import OwnerProfile
    from django.utils import timezone
    with transaction.atomic():
        row = get_object_or_404(PlatformTeamAccess.objects.select_for_update(), pk=pk, user__is_superuser=False)
        user = get_user_model().objects.select_for_update().get(pk=row.user_id)
        if not user.is_staff or OwnerProfile.objects.filter(user=user).exists() or StoreMembership.objects.filter(user=user).exists():
            raise PermissionDenied
        temporary = secrets.token_urlsafe(24)
        user.set_password(temporary)
        user.save(update_fields=["password"])
        row.session_epoch += 1
        row.save(update_fields=["session_epoch"])
        FirstPasswordChange.objects.update_or_create(user=user)
        ManagedAccessSession.objects.filter(user=user, revoked_at__isnull=True).update(revoked_at=timezone.now())
        record_platform_audit_event(actor=request.user, action_code="platform_team.password_reset",
                                    object_type="User", object_id=user.pk)
    return render(request, "portal/platform_admin/team_manage.html", {
        "rows": PlatformTeamAccess.objects.select_related("user"), "owner": True,
        "owners": get_user_model().objects.filter(is_superuser=True, is_staff=True).order_by("username"),
        "legacy_team": _legacy_team_candidates(),
        "groups": _groups(), "presets": _presets(), "temporary": temporary, "error": ""})


@never_cache
@require_http_methods(["GET", "POST"])
def team_adopt(request, user_id):
    """Explicitly convert an existing dedicated staff identity to managed access.

    Never silently broaden or import legacy Django permissions. The owner
    reviews the precise new grants and confirms; old credentials are unchanged
    but old sessions must sign in again under the new profile.
    """
    _owner(request)
    user = get_object_or_404(_legacy_team_candidates(), pk=user_id)
    error = ""
    keys = []
    if request.method == "POST":
        keys = sorted(set(request.POST.getlist("permissions")))
        if not set(keys) <= PERMISSIONS.keys():
            error = "دسترسی نامعتبر است."
        elif request.POST.get("confirm") != "yes":
            error = "تغییر شیوه دسترسی باید تأیید شود."
        else:
            from apps.stores.models import ManagedAccessSession
            from django.utils import timezone
            try:
                with transaction.atomic():
                    user = get_object_or_404(_legacy_team_candidates().select_for_update(), pk=user_id)
                    PlatformTeamAccess.objects.create(user=user, permissions=keys, session_epoch=1)
                    ManagedAccessSession.objects.filter(user=user, revoked_at__isnull=True).update(revoked_at=timezone.now())
                    record_platform_audit_event(actor=request.user, action_code="platform_team.adopted",
                        object_type="User", object_id=user.pk, after={"permissions": keys})
            except IntegrityError:
                error = "این حساب قبلاً به تیم اضافه شده است."
            else:
                messages.success(request, "حساب به مدیریت دسترسی جدید منتقل شد. ورود مجدد لازم است.")
                return redirect("portal_platform_admin:team-manage")
    return render(request, "portal/platform_admin/team_adopt.html",
                  {"target": user, "groups": _groups(keys), "presets": _presets(), "error": error})
