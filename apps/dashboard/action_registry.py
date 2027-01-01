"""Stable granular sub-actions for multi-operation merchant endpoints.

Do not infer grants from incoming action strings or from a newly added
service command. Add future actions to NEW_ACTIONS and test them explicitly.
"""
# canonical route: (POST field, default value, action: (business key, Persian label))
FORM_ACTIONS = {
    "product-bulk-action": ("bulk_action", "", {
        "activate": ("product.edit", "فعال‌سازی گروهی کالا"), "deactivate": ("product.edit", "غیرفعال‌سازی گروهی کالا"),
        "draft": ("product.edit", "پیش‌نویس گروهی کالا"), "delete": ("product.delete", "حذف گروهی کالا"),
        "assign-category": ("product.edit", "تخصیص دسته‌بندی گروهی"), "assign-tax-class": ("product.edit", "تخصیص مالیات گروهی"),
        "clear-tax-class": ("product.edit", "حذف مالیات گروهی"),
    }),
    "brand-bulk-action": ("action", "", {
        "activate": ("brand.manage", "فعال‌سازی گروهی برند"), "deactivate": ("brand.manage", "غیرفعال‌سازی گروهی برند"),
        "delete": ("brand.manage", "حذف گروهی برند"),
    }),
    "customer-bulk-action": ("bulk_action", "", {
        "add-tag": ("customer.tag_manage", "افزودن برچسب گروهی مشتریان"),
        "remove-tag": ("customer.tag_manage", "حذف برچسب گروهی مشتریان"),
        "set-status": ("customer.note_manage", "تغییر وضعیت گروهی مشتریان"),
        "export-selected": ("customer.export", "خروجی مشتریان انتخاب شده"),
    }),
    "customer-tag-toggle": ("action", "", {
        "add": ("customer.tag_manage", "افزودن برچسب مشتری"), "remove": ("customer.tag_manage", "حذف برچسب مشتری"),
    }),
    "collection-campaign": ("action", "preview", {
        "preview": ("collection.manage", "پیش‌نمایش کمپین تخفیف"),
        "confirm": ("collection.manage", "ثبت کمپین تخفیف"),
        "end_preview": ("collection.manage", "پیش‌نمایش پایان کمپین"),
        "end_confirm": ("collection.manage", "پایان کمپین تخفیف"),
    }),
    "notification-template-edit": ("action", "save", {
        "save": ("settings.manage", "ذخیره قالب اعلان"), "reset": ("settings.manage", "بازنشانی قالب اعلان"),
    }),
    "settings-appearance": ("action", "save", {
        "save": ("settings.manage", "ذخیره ظاهر قدیمی"), "reset": ("settings.manage", "بازنشانی ظاهر قدیمی"),
    }),
    "storefront-builder-section-media-legacy-draft-action": ("action", "", {
        "discard": ("storefront_layout.manage", "حذف پیش‌نویس قدیمی رسانه"),
        "recover_append": ("storefront_layout.manage", "بازیابی و افزودن رسانه قدیمی"),
        "recover_replace": ("storefront_layout.manage", "بازیابی و جایگزینی رسانه قدیمی"),
    }),
    "journal-create": ("action", "save", {
        "save": ("content.manage", "ذخیره پیش‌نویس مقاله"), "publish": ("content.manage", "ذخیره و انتشار مقاله"),
    }),
    "journal-edit": ("action", "save", {
        "save": ("content.manage", "ذخیره ویرایش مقاله"), "publish": ("content.manage", "ویرایش و انتشار مقاله"),
    }),
}

R4_MUTATIONS = {
    'section.update_settings': 'ویرایش تنظیمات بخش',
    'page.composition.customize': 'طراحی مستقل صفحه',
    'page.composition.reset': 'بازگشت به چیدمان ارثی',
    'section.add': 'افزودن بخش',
    'section.remove': 'حذف بخش',
    'section.duplicate': 'تکرار بخش',
    'section.move': 'جابه\u200cجایی بخش',
    'section.toggle_active': 'نمایش/مخفی کردن بخش',
    'section.toggle_locked': 'قفل/بازکردن بخش',
    'container.change_layout': 'تغییر چیدمان',
    'container.add': 'افزودن چیدمان',
    'container.remove': 'حذف چیدمان',
    'section.resize': 'تغییر اندازه بخش',
    'container.resize': 'تغییر اندازه ستون\u200cها',
    'cell.add_section': 'افزودن بخش به خانه',
    'section.move_to_cell': 'انتقال بخش به خانه دیگر',
    'container.update_settings': 'ویرایش تنظیمات چیدمان',
    'row.add': 'افزودن ردیف ساده',
    'cell.split': 'تقسیم خانه',
    'container.set_layout': 'تغییر چیدمان گروه',
    'container.add_cell': 'افزودن خانه به گروه',
    'cell.remove': 'حذف خانه',
    'container.remove_group': 'حذف گروه',
    'cell.duplicate': 'کپی خانه',
    'container.duplicate': 'کپی ردیف',
    'cell.move': 'جابه\u200cجایی خانه',
    'container.move': 'جابه\u200cجایی ردیف',
    'section.reset_to_baseline': 'بازنشانی بخش به قالب',
    'section.reset_setting_to_baseline': 'بازنشانی فیلد بخش به قالب',
    'appearance.reset_setting_to_baseline': 'بازنشانی تنظیم ظاهر به قالب',
    'header.reset_to_baseline': 'بازنشانی هدر به قالب',
    'footer.reset_to_baseline': 'بازنشانی فوتر به قالب',
    'appearance.update': 'ویرایش طراحی کلی',
    'header.update': 'ویرایش هدر',
    'header.apply_template': 'اعمال هدرِ یک قالب',
    'header.set_placement': 'جایگاه هدر',
    'header.apply_recipe': 'اعمال هدرِ حرفه\u200cای',
    'hero.apply_template': 'اعمال چیدمانِ هیروی یک قالب',
    'footer.update': 'ویرایش فوتر',
    'appearance.component.update': 'تغییر جزء طراحی فروشگاه',
    'appearance.manifest.apply': 'اعمال طراحی فروشگاه',
    'appearance.template.apply': 'اعمال قالب آماده',
    'theme.apply': 'اعمال تم مناسبتی',
    'theme.clear': 'حذف تم مناسبتی',
    'design_lab.apply_candidate': 'اعمال ترکیب آزمایشگاه طراحی',
    'composition.split': 'تقسیم خانه طراحی',
    'composition.add_cell': 'افزودن خانه طراحی',
    'composition.remove_cell': 'حذف خانه طراحی',
    'composition.equalize_tracks': 'هم\u200cاندازه\u200cکردن ستون\u200cها',
    'composition.layout': 'تغییر چیدمان طراحی',
    'composition.duplicate': 'تکرار جزء طراحی',
    'composition.resize': 'تغییر اندازه جزء طراحی',
    'composition.insert': 'افزودن جزء طراحی',
    'composition.move': 'جابه\u200cجایی جزء طراحی',
    'composition.update': 'ویرایش جزء طراحی',
    'composition.metadata': 'نام، قفل و نمایش جزء طراحی',
    'composition.group': 'گروه\u200cبندی طراحی',
    'composition.ungroup': 'جداکردن گروه طراحی',
    'composition.place': 'جای\u200cگذاری بخش طراحی',
    'composition.remove': 'حذف جزء طراحی',
    'composition.design_system': 'سیستم طراحی',
    'composition.create': 'ایجاد ناحیه طراحی',
    'composition.clear_shared_region': 'پاک\u200cکردن ناحیه مشترک',
    'composition.page_create': 'ایجاد صفحه طراحی',
    'composition.page_update': 'ویرایش صفحه طراحی',
    'composition.page_remove': 'حذف صفحه طراحی',
    'composition.page_region': 'ناحیه صفحه طراحی',
    'composition.remove_region': 'حذف ناحیه طراحی',
    'composition.library_save': 'ذخیره در کتابخانه طراحی',
    'composition.library_insert': 'درج از کتابخانه طراحی',
    'composition.batch': 'عملیات گروهی طراحی (نیازمند مجوز همه اجزا)',
}
HISTORY_ACTIONS = {"undo": "بازگشت تغییرات پیش‌نویس", "redo": "تکرار تغییرات پیش‌نویس"}

BASELINE_ACTIONS = {
    f"action.{route}.{action}": (base, label)
    for route, (_, _, actions) in FORM_ACTIONS.items()
    for action, (base, label) in actions.items()
}
BASELINE_ACTIONS.update({f"action.storefront-builder-r4-mutation.{name}": ("storefront_layout.manage", label)
                         for name, label in R4_MUTATIONS.items()})
BASELINE_ACTIONS.update({f"action.storefront-builder-r4-history.{name}": ("storefront_layout.manage", label)
                         for name, label in HISTORY_ACTIONS.items()})
NEW_ACTIONS = {}


def action_allowed(membership, route, action):
    from apps.stores.models import StoreMembership
    from .operation_registry import effective_operations
    if membership is None:
        return False
    if membership.role == StoreMembership.Role.OWNER:
        return True
    if not isinstance(action, str):
        return False
    key = f"action.{route}.{action}"
    if membership.operation_snapshot is None:
        return key in BASELINE_ACTIONS
    return key in effective_operations(membership)


def form_action_allowed(membership, canonical, data):
    spec = FORM_ACTIONS.get(canonical)
    if not spec:
        return True
    field, default, _ = spec
    return action_allowed(membership, canonical, data.get(field, default))


def mutation_allowed(membership, mutation):
    from apps.stores.models import StoreMembership
    if membership is not None and membership.role == StoreMembership.Role.OWNER:
        return True  # The service remains responsible for payload validation.
    route = "storefront-builder-r4-mutation"
    if not action_allowed(membership, route, mutation.get("type")):
        return False
    if mutation.get("type") != "composition.batch":
        return True
    operations = mutation.get("operations")
    return isinstance(operations, list) and 1 <= len(operations) <= 32 and all(
        isinstance(operation, dict) and operation.get("type") != "composition.batch" and
        action_allowed(membership, route, operation.get("type")) for operation in operations)
