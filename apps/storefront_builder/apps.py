from django.apps import AppConfig


class StorefrontBuilderConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.storefront_builder"
    verbose_name = "سازنده بصری صفحه فروشگاه"

    def ready(self):
        from django.db.models.signals import pre_delete
        from apps.stores.models import Store
        from .master_factory import protect_platform_master_templates_on_store_delete

        pre_delete.connect(
            protect_platform_master_templates_on_store_delete,
            sender=Store,
            dispatch_uid="sfb_protect_platform_master_templates_on_store_delete",
        )
