"""Worker process settings for background MEGA credential verification."""

import os

from .settings import *  # noqa: F403

PROCESS_ROLE = "worker"
CREDENTIAL_PRIVATE_KEY: str = os.environ.get("CREDENTIAL_PRIVATE_KEY", "")
