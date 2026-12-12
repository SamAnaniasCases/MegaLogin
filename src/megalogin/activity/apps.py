from django.apps import AppConfig


class ActivityConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "megalogin.activity"

    def ready(self) -> None:
        from . import checks  # noqa: F401
