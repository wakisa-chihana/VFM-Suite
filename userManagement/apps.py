from django.apps import AppConfig
from django.db.models.signals import post_migrate


class UsermanagementConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "userManagement"

    def ready(self):
        from .app_registry import ensure_registered_apps

        post_migrate.connect(
            ensure_registered_apps,
            sender=self,
            dispatch_uid="userManagement.ensure_registered_apps",
        )
