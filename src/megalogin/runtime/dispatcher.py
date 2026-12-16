"""The scheduler owns retries. Each valid request makes at most one private POST."""

import os
from threading import Lock
from time import monotonic
from typing import Any

from .wake import CACHE_LIMIT, REPLAY_WINDOW, TRANSIENT, Hop, post_worker, verify_wake

_lock = Lock()
_accepted: dict[str, float] = {}
_busy: set[str] = set()
_FORBIDDEN = set(
    (
        "AWS S3 BUCKET MEGA WAKE DJANGO CREDENTIAL BACKUP NOTICE "
        "DATABASE POSTGRES POSTGRESQL DB DSN MIGRATION KEY TOKEN SECRET PASSWORD"
    ).split()
)


def _isolated() -> bool:
    if "HOSTED_STAGE" in os.environ:
        return False
    allowed = {"WAKE_SCHEDULER_KEY", "WAKE_DUE_KEY", "WAKE_WORKER_URL", "GPG_KEY"}
    modes = {
        "MEGA_MODE": "simulated",
        "MEGA_LIVE_ENABLED": "false",
        "MEGA_SCHEDULING_ENABLED": "false",
        "NOTICE_MODE": "simulated",
    }
    for name, value in os.environ.items():
        if name in allowed or modes.get(name) == value:
            continue
        if name.startswith("PG") or _FORBIDDEN.intersection(name.upper().split("_")):
            return False
    return True


def _forward(event: str) -> int:
    with _lock:
        now = monotonic()
        for key in list(_accepted):
            if _accepted[key] <= now:
                del _accepted[key]
        if event in _accepted:
            return 202
        if event in _busy or len(_accepted) + len(_busy) >= CACHE_LIMIT:
            return 503
        _busy.add(event)
    try:
        status = post_worker(Hop.DUE, event)
        if status == 202:
            with _lock:
                _accepted[event] = monotonic() + REPLAY_WINDOW
            return 202
        return 503 if status in TRANSIENT else 403
    finally:
        with _lock:
            _busy.remove(event)


def application(environ: dict[str, Any], start_response: Any) -> list[bytes]:
    try:
        event = verify_wake(environ, Hop.SCHEDULER) if _isolated() else None
        code = _forward(event) if event else 403
    except (OSError, ValueError):
        code = 503
    statuses = {
        202: "202 Accepted",
        403: "403 Forbidden",
        503: "503 Service Unavailable",
    }
    start_response(
        statuses[code], [("Content-Length", "0"), ("Cache-Control", "no-store")]
    )
    return [b""]
