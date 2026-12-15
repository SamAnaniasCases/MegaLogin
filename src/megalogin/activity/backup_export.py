"""Bounded local backup passes. No account worker dependencies."""

import hashlib
import uuid
from datetime import datetime, timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .backup_requests import ensure_simulated
from .backup_storage import Storage
from .locks import advisory_turn
from .models import BackupRequest

LIFETIME = timedelta(days=60)
EXPORT_LOCK = 472302
MAX_ATTEMPTS = 3
PENDING_CLEANUP = Q(status="deleting") | Q(status="failed", cleanup_pending=True)


def expired(now: datetime) -> Q:
    return Q(category__in=["automatic", "manual"], requested_at__lte=now - LIFETIME)


def _retire(store: Storage, now: datetime) -> None:
    rows = BackupRequest.objects
    rows.filter(expired(now)).exclude(status="expired").update(
        status="deleting", payload=None, next_attempt_at=None, claim=None
    )
    for kind in BackupRequest.CATEGORIES:
        older = (
            rows.filter(category=kind, status="verified")
            .order_by("-requested_at", "-pk")
            .values("pk")[3:]
        )
        rows.filter(pk__in=older).update(status="deleting")
    for row in (
        rows.filter(PENDING_CLEANUP)
        .only("pk", "object_name", "status")
        .order_by("pk")[:100]
    ):
        try:
            store.delete(row.object_name)
        except (OSError, ValueError):
            continue
        if row.status == "deleting":
            row.status = "expired"
        row.cleanup_pending = False
        row.save(update_fields=["status", "cleanup_pending"])


def prune(store: Storage, *, now: datetime | None = None) -> None:
    ensure_simulated()
    with advisory_turn(EXPORT_LOCK) as acquired:
        if acquired:
            _retire(store, now or timezone.now())


@transaction.atomic
def _claim(now: datetime) -> tuple[BackupRequest, bool] | None:
    row = (
        BackupRequest.objects.select_for_update(skip_locked=True)
        .defer("source")
        .filter(status__in=["pending", "retry", "running"], next_attempt_at__lte=now)
        .order_by("requested_at", "pk")
        .first()
    )
    if not row:
        return None
    stale = row.status == "running"
    if not stale:
        row.attempts += 1
    row.claim = uuid.uuid4()
    row.status = "running"
    row.next_attempt_at = now + timedelta(minutes=15)
    row.save(update_fields=["attempts", "status", "claim", "next_attempt_at"])
    return row, stale


def _verify_object(store: Storage, row: BackupRequest) -> bool:
    try:
        if hashlib.sha256(store.read(row.object_name)).hexdigest() == row.digest:
            return True
        store.delete(row.object_name)
    except Exception:
        # A missing or unreadable object cannot count as verified.
        return False
    return False


def _write(store: Storage, row: BackupRequest) -> bool:
    try:
        if not row.payload:
            return False
        payload = bytes(row.payload)
        if hashlib.sha256(payload).hexdigest() != row.digest:
            return False
        try:
            store.create(row.object_name, payload)
        except FileExistsError:
            pass
        return _verify_object(store, row)
    except Exception:
        # Never forward provider diagnostics to the owner or logs.
        return False


def drain(store: Storage, *, now: datetime | None = None) -> int:
    ensure_simulated()
    successful = 0
    with advisory_turn(EXPORT_LOCK) as acquired:
        if not acquired:
            return 0
        _retire(store, now or timezone.now())
        for _ in range(25):
            claimed = _claim(now or timezone.now())
            if claimed is None:
                break
            row, stale = claimed
            current = BackupRequest.objects.filter(
                pk=row.pk, claim=row.claim, status="running"
            )
            # Recover a lost acknowledgement even on the last attempt. Persist
            # the cost of each additional write before leaving for storage.
            ok = stale and _verify_object(store, row)
            if not ok and stale and row.attempts < MAX_ATTEMPTS:
                row.attempts += 1
                if not current.update(attempts=row.attempts):
                    continue
                stale = False
            if not stale:
                ok = _write(store, row)
            finished = now or timezone.now()
            if ok:
                successful += current.update(
                    status="verified",
                    verified_at=finished,
                    payload=None,
                    next_attempt_at=None,
                    claim=None,
                )
            elif row.attempts < MAX_ATTEMPTS:
                delay = timedelta(minutes=5 if row.attempts == 1 else 30)
                current.update(
                    status="retry", next_attempt_at=finished + delay, claim=None
                )
            else:
                current.update(
                    status="failed",
                    cleanup_pending=True,
                    payload=None,
                    next_attempt_at=None,
                    claim=None,
                )
            _retire(store, finished)
    return successful
