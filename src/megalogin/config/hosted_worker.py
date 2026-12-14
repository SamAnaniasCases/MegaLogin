"""Simulated worker, with no migration or backup decryption authority."""

import os

from .runtime import configure_hosted_runtime, hosted_database
from .settings import *  # noqa: F403

PROCESS_ROLE = "worker"
DATABASES = {"default": hosted_database(PROCESS_ROLE)}
CREDENTIAL_PRIVATE_KEY = os.environ["CREDENTIAL_PRIVATE_KEY"]
HOSTED_WAKES = True
LOGGING = configure_hosted_runtime()
