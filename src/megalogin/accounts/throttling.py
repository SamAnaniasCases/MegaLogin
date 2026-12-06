from __future__ import annotations

import hashlib
import hmac
from datetime import datetime, timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import HttpRequest
from django.utils import timezone

from megalogin.accounts.models import LoginThrottle

DEFAULT_MAX_ATTEMPTS = 5
DEFAULT_WINDOW_SECONDS = 10 * 60
DEFAULT_COOLDOWN_SECONDS = 10 * 60
DEFAULT_MAX_BUCKETS = 1024


def now_utc() -> datetime:
    return timezone.now()


def get_source_identifier(request: HttpRequest) -> str:
    return str(request.META.get("REMOTE_ADDR", "")).strip()


def normalize_username(username: str) -> str:
    return username.strip().lower()


def compute_digest(scope: str, identifier: str) -> str:
    key = settings.SECRET_KEY.encode("utf-8")
    message = f"{scope}:{identifier}".encode("utf-8")
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def _bucket_keys(request: HttpRequest, username: str) -> list[tuple[str, str]]:
    keys: list[tuple[str, str]] = []
    source = get_source_identifier(request)
    if source:
        keys.append(
            (
                LoginThrottle.SCOPE_SOURCE,
                compute_digest(LoginThrottle.SCOPE_SOURCE, source),
            )
        )
    normalized_user = normalize_username(username)
    if normalized_user:
        keys.append(
            (
                LoginThrottle.SCOPE_ACCOUNT,
                compute_digest(LoginThrottle.SCOPE_ACCOUNT, normalized_user),
            )
        )
    keys.sort()
    return keys


def _limits() -> tuple[int, int, int, int]:
    max_attempts = int(
        getattr(settings, "LOGIN_THROTTLE_MAX_ATTEMPTS", DEFAULT_MAX_ATTEMPTS)
    )
    window_seconds = int(
        getattr(settings, "LOGIN_THROTTLE_WINDOW_SECONDS", DEFAULT_WINDOW_SECONDS)
    )
    cooldown_seconds = int(
        getattr(settings, "LOGIN_THROTTLE_COOLDOWN_SECONDS", DEFAULT_COOLDOWN_SECONDS)
    )
    max_buckets = int(
        getattr(settings, "LOGIN_THROTTLE_MAX_BUCKETS", DEFAULT_MAX_BUCKETS)
    )
    return max_attempts, window_seconds, cooldown_seconds, max_buckets


def is_login_throttled(
    request: HttpRequest,
    username: str,
    *,
    now: datetime | None = None,
) -> bool:
    keys = _bucket_keys(request, username)
    if not keys:
        return False

    current_time = now if now is not None else now_utc()
    query = Q()
    for scope, digest in keys:
        query |= Q(scope=scope, key_digest=digest)

    return LoginThrottle.objects.filter(query, locked_until__gt=current_time).exists()


def _prune_buckets(
    current_time: datetime,
    window_seconds: int,
    cooldown_seconds: int,
    max_buckets: int,
) -> None:
    stale_cutoff = current_time - timedelta(
        seconds=max(window_seconds, cooldown_seconds)
    )
    LoginThrottle.objects.filter(
        updated_at__lt=stale_cutoff,
    ).filter(
        Q(locked_until__isnull=True) | Q(locked_until__lte=current_time),
    ).delete()

    total = LoginThrottle.objects.count()
    if total > max_buckets:
        overflow = total - max_buckets
        oldest_ids = list(
            LoginThrottle.objects.order_by("updated_at", "pk").values_list(
                "pk", flat=True
            )[:overflow]
        )
        if oldest_ids:
            LoginThrottle.objects.filter(pk__in=oldest_ids).delete()


def record_login_failure(
    request: HttpRequest,
    username: str,
    *,
    now: datetime | None = None,
) -> bool:
    keys = _bucket_keys(request, username)
    if not keys:
        return False

    current_time = now if now is not None else now_utc()
    max_attempts, window_seconds, cooldown_seconds, max_buckets = _limits()
    window_delta = timedelta(seconds=window_seconds)
    cooldown_delta = timedelta(seconds=cooldown_seconds)
    any_locked = False

    with transaction.atomic():
        for scope, digest in keys:
            bucket = (
                LoginThrottle.objects.select_for_update()
                .filter(scope=scope, key_digest=digest)
                .first()
            )
            if bucket is None:
                try:
                    with transaction.atomic():
                        bucket = LoginThrottle.objects.create(
                            scope=scope,
                            key_digest=digest,
                            window_started_at=current_time,
                            failure_count=1,
                            locked_until=(
                                current_time + cooldown_delta
                                if max_attempts <= 1
                                else None
                            ),
                            updated_at=current_time,
                        )
                        if bucket.locked_until is not None:
                            any_locked = True
                        continue
                except IntegrityError:
                    bucket = (
                        LoginThrottle.objects.select_for_update()
                        .filter(scope=scope, key_digest=digest)
                        .first()
                    )
                    if bucket is None:
                        continue

            if bucket.locked_until is not None and current_time < bucket.locked_until:
                any_locked = True
                continue

            if (
                bucket.locked_until is not None and current_time >= bucket.locked_until
            ) or (current_time - bucket.window_started_at) >= window_delta:
                bucket.window_started_at = current_time
                bucket.failure_count = 1
                bucket.locked_until = (
                    current_time + cooldown_delta if max_attempts <= 1 else None
                )
            else:
                bucket.failure_count += 1
                if bucket.failure_count >= max_attempts:
                    bucket.locked_until = current_time + cooldown_delta

            bucket.updated_at = current_time
            bucket.save(
                update_fields=[
                    "window_started_at",
                    "failure_count",
                    "locked_until",
                    "updated_at",
                ]
            )
            if bucket.locked_until is not None and current_time < bucket.locked_until:
                any_locked = True

        _prune_buckets(current_time, window_seconds, cooldown_seconds, max_buckets)

    return any_locked


def clear_login_throttle(request: HttpRequest, username: str) -> None:
    keys = _bucket_keys(request, username)
    if not keys:
        return

    query = Q()
    for scope, digest in keys:
        query |= Q(scope=scope, key_digest=digest)
    LoginThrottle.objects.filter(query).delete()
