"""A hint can be lost. The committed queue is authoritative."""

import secrets

from django.conf import settings
from django.db import transaction

from . import wake


def hint_queued_work() -> None:
    if settings.PROCESS_ROLE == "web" and getattr(settings, "HOSTED_WAKES", False):
        transaction.on_commit(_send_queued)


def _send_queued() -> None:
    try:
        wake.send_wake(wake.WakeKind.QUEUED, secrets.token_hex(16))
    except Exception:
        # Never propagate transport details or turn a committed submission into a 500.
        pass
