from typing import Any

from django.conf import settings
from django.core.checks import CheckMessage, Error, register


@register()
def check_notice_mode(app_configs: Any, **kwargs: Any) -> list[CheckMessage]:
    if getattr(settings, "NOTICE_MODE", "") == "simulated":
        return []
    return [Error("NOTICE_MODE must be 'simulated'.", id="megalogin.activity.E001")]
