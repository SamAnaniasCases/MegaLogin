from __future__ import annotations

import logging
from collections.abc import Callable

from django.conf import settings
from django.contrib.auth import logout
from django.http import HttpRequest, HttpResponseBase
from django.utils import timezone

from megalogin.accounts.models import Owner

logger = logging.getLogger("megalogin.accounts.security")

SESSION_CREATED_AT_KEY = "owner_session_created_at"
SESSION_LAST_ACTIVITY_KEY = "owner_session_last_activity_at"

DEFAULT_IDLE_TIMEOUT_SECONDS = 30 * 60
DEFAULT_ABSOLUTE_TIMEOUT_SECONDS = 12 * 60 * 60


def now_epoch() -> int:
    return int(timezone.now().timestamp())


def stamp_owner_session(request: HttpRequest, *, now: int | None = None) -> None:
    timestamp = now if now is not None else now_epoch()
    request.session[SESSION_CREATED_AT_KEY] = timestamp
    request.session[SESSION_LAST_ACTIVITY_KEY] = timestamp


def _valid_epoch(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


class OwnerSessionDeadlineMiddleware:
    def __init__(
        self,
        get_response: Callable[[HttpRequest], HttpResponseBase],
    ) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        if Owner.is_owner_user(request.user):
            now = now_epoch()
            created_at = _valid_epoch(request.session.get(SESSION_CREATED_AT_KEY))
            last_activity_at = _valid_epoch(
                request.session.get(SESSION_LAST_ACTIVITY_KEY)
            )
            idle_timeout = int(
                getattr(
                    settings,
                    "OWNER_SESSION_IDLE_TIMEOUT_SECONDS",
                    DEFAULT_IDLE_TIMEOUT_SECONDS,
                )
            )
            absolute_timeout = int(
                getattr(
                    settings,
                    "OWNER_SESSION_ABSOLUTE_TIMEOUT_SECONDS",
                    DEFAULT_ABSOLUTE_TIMEOUT_SECONDS,
                )
            )

            expired_reason: str | None = None
            if created_at is None or last_activity_at is None:
                expired_reason = "missing_timestamps"
            elif (now - created_at) >= absolute_timeout:
                expired_reason = "absolute"
            elif (now - last_activity_at) >= idle_timeout:
                expired_reason = "idle"

            if expired_reason is not None:
                logout(request)
                logger.info("owner_session_expired reason=%s", expired_reason)
            else:
                request.session[SESSION_LAST_ACTIVITY_KEY] = now

        return self.get_response(request)
