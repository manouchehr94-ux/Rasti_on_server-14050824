from django.apps import AppConfig


class StoresConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.stores"
    verbose_name = "فروشگاه‌ها (پلتفرم)"

    def ready(self):
        from . import admin_permissions

        admin_permissions.install()
        from .services import domain_provider_connection

        domain_provider_connection.configure_runtime_providers_from_settings()
