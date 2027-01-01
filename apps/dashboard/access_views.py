from django.contrib import messages
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods

from apps.stores.access_management import save_member_access, checked_operations
from .operation_registry import effective_operations, initial_operations, operation_catalog, SEMANTIC, SETTINGS_SECTIONS
from apps.stores.authorization import STAFF_MANAGE, assignable_permissions, effective_permissions, ROLE_PERMISSIONS
from apps.stores.models import StoreMembership
from .decorators import staff_required, permission_required

GROUPS = {"dashboard":"داشبورد","product":"کالاها","category":"دسته‌بندی","brand":"برندها",
          "attribute":"ویژگی‌ها","variant":"تنوع کالا","inventory":"موجودی","media":"رسانه",
          "warehouse":"انبار","transfer":"انتقال انبار","reservation":"رزرو","shipping":"ارسال",
          "tax":"مالیات","import_export":"ورود و خروج فایل","customer":"مشتریان","order":"سفارش‌ها",
          "reports":"گزارش‌ها","coupon":"کوپن","discount":"تخفیف","return":"مرجوعی","refund":"بازپرداخت",
          "audit":"حسابرسی","settings":"تنظیمات","content":"محتوا","storefront_layout":"طراحی فروشگاه",
          "staff":"کاربران","collection":"مجموعه‌ها","subscription":"اشتراک","usage":"مصرف","billing":"صورتحساب"}
ACTIONS = {"view":"مشاهده","create":"افزودن","edit":"ویرایش","delete":"حذف","manage":"مدیریت",
           "status_change":"تغییر وضعیت","confirm_cod_payment":"تأیید پرداخت در محل",
           "review_card_transfer":"بررسی کارت به کارت","note_manage":"یادداشت‌ها","tag_manage":"برچسب‌ها",
           "segment_view":"مشاهده گروه‌ها","segment_manage":"مدیریت گروه‌ها","export":"خروجی اطلاعات",
           "payment":"تنظیمات پرداخت","sms":"تنظیمات پیامک","account_manage":"مدیریت حساب",
           "payment_manage":"پرداخت","provision":"ثبت عضو جدید (اختیار قابل واگذاری)"}


@staff_required
@permission_required(STAFF_MANAGE)
@require_http_methods(["GET", "POST"])
def staff_permissions(request, pk):
    target = get_object_or_404(StoreMembership, pk=pk, store=request.store,
                               status=StoreMembership.MembershipStatus.ACTIVE)
    if target.role == StoreMembership.Role.OWNER or target.user_id == request.user.pk:
        from django.core.exceptions import PermissionDenied
        raise PermissionDenied
    selected = effective_permissions(target)
    selected_ops = effective_operations(target)
    error = ""
    if request.method == "POST":
        selected = request.POST.getlist("permissions")
        selected_ops = request.POST.getlist("operations") if request.POST.get("operation_mode") else None
        try:
            save_member_access(store=request.store, actor=request.user, membership_id=pk,
                               permissions=selected, operations=selected_ops, preset_name=request.POST.get("preset_name", ""))
        except ValidationError as exc:
            error = " ".join(exc.messages)
        else:
            messages.success(request, "دسترسی‌ها ذخیره شد.")
            return redirect("dashboard:staff-list")
    groups = {}
    for key in sorted(assignable_permissions()):
        group, action = key.split(".", 1)
        groups.setdefault(GROUPS.get(group, group), []).append({
            "key": key, "label": ACTIONS.get(action, action), "checked": key in selected})
    presets = list(request.store.access_presets.values("name", "permissions", "operations"))
    presets = [{"name": label, "permissions": sorted(ROLE_PERMISSIONS[role])}
               for role, label in StoreMembership.Role.choices if role != StoreMembership.Role.OWNER] + presets
    for preset in presets:
        if preset.get("operations") is None:
            preset["operations"] = sorted(initial_operations(preset["permissions"]))
    return render(request, "dashboard/staff_permissions.html", {"target": target, "groups": groups,
                  "operation_groups": operation_groups(assignable_permissions(), selected_ops or ()),
                  "presets": presets, "error": error, "active_page": "staff"})


from apps.stores.authorization import STAFF_PROVISION
from django.contrib.auth import get_user_model
from django.db import transaction
from django.core.exceptions import PermissionDenied
from apps.stores.services.membership_service import add_staff_member, clean_member_input, MembershipError
from apps.subscriptions.services.entitlement_service import EntitlementError


@staff_required
@permission_required(STAFF_PROVISION)
@require_http_methods(["GET", "POST"])
def staff_provision(request):
    # This delegated path cannot modify any existing account or assign delegation onward.
    available = effective_permissions(request.store_membership) & assignable_permissions() - {STAFF_PROVISION}
    error = ""
    chosen = request.POST.getlist("permissions")
    chosen_ops = request.POST.getlist("operations") if request.POST.get("operation_mode") else None
    if request.method == "POST":
        try:
            with transaction.atomic():
                actor = StoreMembership.objects.select_for_update().get(pk=request.store_membership.pk)
                available = effective_permissions(actor) & assignable_permissions() - {STAFF_PROVISION}
                if STAFF_PROVISION not in effective_permissions(actor) or not set(chosen) <= available:
                    raise PermissionDenied
                ops = checked_operations(chosen, chosen_ops)
                if not set(ops) <= effective_operations(actor):
                    # The owner has no restricted operation snapshot.
                    if actor.role != StoreMembership.Role.OWNER:
                        raise PermissionDenied
                data = clean_member_input(phone=request.POST.get("phone", ""), role=StoreMembership.Role.ANALYST,
                                          full_name=request.POST.get("full_name", ""))
                if get_user_model().objects.filter(username=data["phone"]).exists():
                    raise ValidationError("این حساب از قبل وجود دارد؛ برای عضویت آن با مالک تماس بگیرید.")
                member = add_staff_member(request.store, invited_by=request.user, require_new_identity=True, **data)
                member.permission_snapshot = sorted(set(chosen))
                member.operation_snapshot = ops
                member.save(update_fields=["permission_snapshot", "operation_snapshot", "updated_at"])
                from apps.core.services.audit_service import record_audit_event
                record_audit_event(store=request.store, actor=request.user, action_code="staff.permissions_changed",
                                   object_type="StoreMembership", object_id=member.pk,
                                   after={"permissions": member.permission_snapshot, "operations": ops})
        except (ValidationError, MembershipError, EntitlementError) as exc:
            error = str(exc)
        else:
            messages.success(request, "عضو جدید ثبت شد و پس از تأیید شماره موبایل باید رمز شخصی تعیین کند.")
            return redirect("dashboard:staff-provision")
    groups = {}
    for key in sorted(available):
        group, action = key.split(".", 1)
        groups.setdefault(GROUPS.get(group, group), []).append({
            "key": key, "label": ACTIONS.get(action, action), "checked": key in chosen})
    return render(request, "dashboard/staff_provision.html", {"groups": groups, "error": error, "active_page": "staff",
                  "operation_groups": operation_groups(available, chosen_ops or (), limit=effective_operations(request.store_membership) if request.store_membership.role != StoreMembership.Role.OWNER else None)})

SEMANTIC_LABELS = {
    "field.product.price": "تغییر قیمت، تخفیف و شیوه قیمت‌گذاری",
    "field.product.publish": "انتشار و تغییر وضعیت نمایش کالا",
    "field.product.stock": "تغییر موجودی کالا",
    "field.product.cost": "مشاهده و تغییر بهای خرید تنوع",
    "field.storefront.publish": "انتشار زنده طراحی و رسانه",
}
from .action_registry import BASELINE_ACTIONS, NEW_ACTIONS
SEMANTIC_LABELS.update({key: label for key, (_, label) in {**BASELINE_ACTIONS, **NEW_ACTIONS}.items()})
SEMANTIC_LABELS.update({f"section.settings.{key}": f"نمایش تنظیمات: {label}" for key, label in SETTINGS_SECTIONS.items()})
WORDS = {"add":"افزودن","edit":"ویرایش","delete":"حذف","list":"فهرست","table":"جدول",
         "create":"ایجاد","view":"مشاهده","detail":"جزئیات","archive":"بایگانی","toggle":"تغییر وضعیت",
         "publish":"انتشار","activate":"فعال‌سازی","deactivate":"غیرفعال‌سازی","upload":"بارگذاری",
         "download":"دریافت","preview":"پیش‌نمایش","settings":"تنظیمات","product":"کالا",
         "category":"دسته","brand":"برند","variant":"تنوع","price":"قیمت","stock":"موجودی",
         "image":"تصویر","media":"رسانه","order":"سفارش","customer":"مشتری","bulk":"گروهی",
         "refund":"بازپرداخت","return":"مرجوعی","warehouse":"انبار","transfer":"انتقال",
         "payment":"پرداخت","notification":"اعلان","template":"قالب","domain":"دامنه",
         "storefront":"فروشگاه","builder":"طراحی","section":"بخش","reset":"بازنشانی",
         "move":"جابجایی","reorder":"مرتب‌سازی","history":"تاریخچه","save":"ذخیره",
         "apply":"اعمال","remove":"حذف","approve":"تأیید","reject":"رد","confirm":"تأیید",
         "test":"آزمایش","cancel":"لغو","retry":"تلاش مجدد","execute":"اجرا","form":"فرم"}

def operation_groups(base, selected, limit=None):
    groups = {}
    baseline = initial_operations(base)
    for key, (required, name, kind) in sorted(operation_catalog(base).items()):
        if limit is not None and key not in limit:
            continue
        group = GROUPS.get(required[0].split(".")[0], required[0].split(".")[0])
        label = SEMANTIC_LABELS.get(key)
        if not label:
            label = " ".join(WORDS.get(part, part) for part in name.split("-"))
            label += " — " + ("نمایش/ورود" if kind == "r" else "اجرا/ثبت")
        groups.setdefault(group, []).append({"key": key, "label": label, "checked": key in selected,
                                             "base": " ".join(required), "name": name, "initial": key in baseline})
    return groups
