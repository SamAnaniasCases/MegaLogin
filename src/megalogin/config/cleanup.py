import os

from .backup import *  # noqa: F403
from .runtime import validation_database

PROCESS_ROLE = "cleanup"
if "LOCAL_PG_CA" in os.environ:
    DATABASES = {"default": validation_database(PROCESS_ROLE)}
