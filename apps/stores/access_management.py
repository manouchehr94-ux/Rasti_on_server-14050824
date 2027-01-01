"""Scoped permission editing, using the existing membership authority."""
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from apps.core.services.audit_service import record_audit_event
from .authorization import assignable_permissions, effective_permissions
from .models import StoreAccessPreset, StoreMembership
from apps.dashboard.operation_registry import effective_operations, initial_operations, operation_catalog


def checked_permissions(values):
    if not isinstance(values, (list, tuple)) or any(not isinstance(key, str) for key in values):
        raise ValidationError("دسترسی نامعتبر است.")
    keys = set(values)
    if not keys <= assignable_permissions():
        raise ValidationError("دسترسی نامعتبر یا غیرقابل واگذاری است.")
    return sorted(keys)


def checked_operations(permissions, operations):
    if operations is None:
        return sorted(initial_operations(permissions))
    if not isinstance(operations, (list, tuple)) or any(not isinstance(key, str) for key in operations):
        raise ValidationError("عملیات نامعتبر است.")
    keys = set(operations)
    if not keys <= operation_catalog(permissions).keys():
        raise ValidationError("عملیات خارج از دسترسی‌های انتخاب شده است.")
    return sorted(keys)


@transaction.atomic
def save_member_access(*, store, actor, membership_id, permissions, operations=None, preset_name=""):
    # Lock the owner and target in deterministic order, including a fresh actor check.
    rows = {m.pk: m for m in StoreMembership.objects.select_for_update().filter(
        store=store, status=StoreMembership.MembershipStatus.ACTIVE
    ).order_by("pk")}
    owner = next((m for m in rows.values() if m.user_id == actor.pk and m.role == StoreMembership.Role.OWNER), None)
    target = rows.get(membership_id)
    if not owner or not actor.is_active or not target or target.pk == owner.pk or target.role == StoreMembership.Role.OWNER:
        raise PermissionDenied
    keys = checked_permissions(permissions)
    ops = checked_operations(keys, operations)
    before = sorted(effective_permissions(target))
    before_ops = sorted(effective_operations(target))
    target.permission_snapshot = keys
    target.operation_snapshot = ops
    target.save(update_fields=["permission_snapshot", "operation_snapshot", "updated_at"])
    preset_name = preset_name.strip()
    if preset_name:
        if len(preset_name) > 80:
            raise ValidationError("نام نقش بیش از حد طولانی است.")
        StoreAccessPreset.objects.update_or_create(store=store, name=preset_name, defaults={"permissions": keys, "operations": ops})
    record_audit_event(store=store, actor=actor, action_code="staff.permissions_changed",
                       object_type="StoreMembership", object_id=target.pk,
                       before={"permissions": before, "operations": before_ops}, after={"permissions": keys, "operations": ops})
    return target
