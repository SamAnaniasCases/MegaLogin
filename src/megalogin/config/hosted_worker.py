"""Simulated worker, with no migration or backup decryption authority."""

import os

from .runtime import configure_hosted_runtime, hosted_configuration
from .settings import *  # noqa: F403

PROCESS_ROLE = "worker"
HOSTED_MANUAL_STAGE, _database = hosted_configuration(PROCESS_ROLE)
DATABASES = {"default": _database}
CREDENTIAL_PRIVATE_KEY = os.environ["CREDENTIAL_PRIVATE_KEY"]
HOSTED_WAKES = True
LOGGING = configure_hosted_runtime()
