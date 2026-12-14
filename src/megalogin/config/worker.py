"""Worker process settings for background MEGA credential verification."""

import os

from .runtime import validate_keys, validation_database
from .settings import *  # noqa: F403

PROCESS_ROLE = "worker"
CREDENTIAL_PRIVATE_KEY: str = os.environ.get("CREDENTIAL_PRIVATE_KEY", "")
if "LOCAL_PG_CA" in os.environ:
    validate_keys(PROCESS_ROLE)
    DATABASES = {"default": validation_database(PROCESS_ROLE)}
