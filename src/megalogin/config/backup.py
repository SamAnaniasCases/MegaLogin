import os

from .runtime import validate_keys, validation_database
from .settings import *  # noqa: F403

PROCESS_ROLE = "backup"
LOCAL_BACKUP_DIR = os.getenv("LOCAL_BACKUP_DIR", "")
validate_keys(PROCESS_ROLE)
if "LOCAL_PG_CA" in os.environ:
    DATABASES = {"default": validation_database(PROCESS_ROLE)}
