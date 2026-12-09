from django.apps import AppConfig


class StoresConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.stores"
    verbose_name = "فروشگاه‌ها (پلتفرم)"

    def ready(self):
        from . import admin_permissions

        admin_permissions.install()

        from django.db.models.signals import post_delete, post_save

        from .models import Store, StoreDomain
        from .services import host_admission

        def _invalidate(**_kwargs):
            host_admission.clear_cache()

        for model in (StoreDomain, Store):
            post_save.connect(_invalidate, sender=model, weak=False, dispatch_uid=f"host_admission_save_{model.__name__}")
            post_delete.connect(_invalidate, sender=model, weak=False, dispatch_uid=f"host_admission_delete_{model.__name__}")
