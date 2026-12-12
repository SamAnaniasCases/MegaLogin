from .runtime import validate_keys, validation_database
from .settings import *  # noqa: F403

PROCESS_ROLE = "migration"
validate_keys(PROCESS_ROLE)
DATABASES = {"default": validation_database(PROCESS_ROLE)}
