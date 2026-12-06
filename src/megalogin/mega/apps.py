from django.apps import AppConfig


class MegaConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "megalogin.mega"

    def ready(self) -> None:
        from . import checks  # noqa: F401
