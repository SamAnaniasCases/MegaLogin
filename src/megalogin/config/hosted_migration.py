"""One-shot hosted migrations only."""

from .runtime import configure_hosted_runtime, hosted_database
from .settings import *  # noqa: F403

PROCESS_ROLE = "migration"
DATABASES = {"default": hosted_database(PROCESS_ROLE)}
LOGGING = configure_hosted_runtime()
