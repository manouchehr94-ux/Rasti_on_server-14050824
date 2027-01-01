from django.apps import AppConfig


class PortalConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.portal"
    verbose_name = "پرتال مالکان و سایت عمومی راستیسی"


    def ready(self):
        from django.contrib.auth.signals import user_logged_in
        from .platform_session_signals import set_platform_session_epoch
        user_logged_in.connect(set_platform_session_epoch, dispatch_uid="rasti.platform_team_epoch")
