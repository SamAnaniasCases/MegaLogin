"""Pin each change in the writing transaction. Only committed work can be exported."""

import base64
import hashlib
import json
import logging
import uuid
from datetime import datetime

from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone
from nacl.public import PublicKey, SealedBox

from .models import BackupRequest

SNAPSHOT_LOCK = 472303

# A single PostgreSQL statement gives a single read snapshot at READ COMMITTED.
# Never include credential tables, raw identities, runnable claims or provider data.
_PROJECTION = """
SELECT
 (SELECT json_agg(r ORDER BY r.ref) FROM (
   SELECT l.id AS ref, l.verification_state, l.automation_state,
          l.last_confirmed_signin_at, l.credentials_updated_at,
          s.preferred_day, s.time_zone, s.is_enabled AS enabled, s.next_due_at,
          s.last_attempted_local_period, s.last_successful_scheduled_run_at,
          s.calendar_id IS NOT NULL AS shared
   FROM mega_megalink l LEFT JOIN activity_schedule s ON s.link_id=l.id
 ) r),
 (SELECT json_agg(r ORDER BY r.finished_at, r.ref) FROM (
   SELECT link_id AS ref, kind, effective_local_period AS period, due_at, finished_at,
          signin_outcome,signout_outcome,overall_outcome,stale_credential_result
   FROM activity_execution WHERE status IN ('completed','cancelled')
   UNION ALL
   SELECT link_id, 'verification', '', NULL, finished_at, signin_outcome,
          signout_outcome,overall_outcome,stale_credential_result
   FROM mega_megaverificationattempt WHERE status IN ('completed','cancelled')
 ) r),
 (SELECT json_agg(r ORDER BY r.ref) FROM (
   SELECT i.link_id AS ref,b.period,i.disposition
   FROM activity_batchitem i JOIN activity_monthlybatch b ON b.id=i.batch_id
   WHERE b.completed_at IS NOT NULL AND (%s::text IS NULL OR b.period=%s)
 ) r)
"""


def ensure_simulated() -> None:
    if (
        settings.MEGA_MODE != "simulated"
        or settings.NOTICE_MODE != "simulated"
        or settings.MEGA_LIVE_ENABLED is not False
        or settings.MEGA_SCHEDULING_ENABLED is not False
    ):
        raise ValueError("Local simulated mode required.")


def _seal(request: BackupRequest) -> bytes:
    ensure_simulated()
    key = PublicKey(base64.b64decode(settings.BACKUP_PUBLIC_KEY, validate=True))
    period = request.source if request.category == "monthly" else None
    with connection.cursor() as cursor:
        cursor.execute(_PROJECTION, [period, period])
        links, history, items = cursor.fetchone()
    data = {"links": links or [], "history": history or [], "items": items or []}
    encoded = json.dumps(
        {
            "format": 1,
            "category": request.category,
            "created": request.requested_at.isoformat(),
            "object": str(request.object_name),
            "counts": {k: len(v) for k, v in data.items()},
            **data,
        },
        separators=(",", ":"),
    ).encode()
    if len(encoded) > 20_000_000:
        raise ValueError("Snapshot exceeds local limit.")
    return SealedBox(key).encrypt(encoded)


def _wake_exporter() -> None:
    try:
        if getattr(settings, "HOSTED_WAKES", False):
            from megalogin.runtime.wake import post_export

            if post_export(settings.PROCESS_ROLE) != 202:
                raise OSError
            return
        with connection.cursor() as cursor:
            cursor.execute("NOTIFY megalogin_backup")
    except Exception:
        # A later drain still sees the committed request. Omit driver diagnostics.
        logging.getLogger(__name__).warning("event=backup_wake_failed")


@transaction.atomic
def enqueue(
    category: str, source: str, *, now: datetime | None = None
) -> BackupRequest:
    # Different links have disjoint row locks. Serialize snapshot allocation
    # through the outer commit, then read in a fresh READ COMMITTED statement.
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [SNAPSHOT_LOCK])
    instant = now or timezone.now()
    request, created = BackupRequest.objects.get_or_create(
        category=category,
        source=source,
        defaults={"requested_at": instant, "next_attempt_at": instant},
    )
    if not created:
        return request
    try:
        with transaction.atomic():
            request.payload = _seal(request)
            request.digest = hashlib.sha256(request.payload).hexdigest()
    except Exception:
        # A failed preparation cannot be retried against a different revision.
        request.status = "failed"
        request.next_attempt_at = None
        request.payload = None
    request.save(update_fields=["status", "payload", "digest", "next_attempt_at"])
    if request.status == "pending" and not settings.HOSTED_MANUAL_STAGE:
        transaction.on_commit(_wake_exporter)
    return request


def request_manual(action: uuid.UUID, *, now: datetime | None = None) -> BackupRequest:
    ensure_simulated()
    return enqueue("manual", str(action), now=now)


def changed() -> None:
    enqueue("automatic", str(uuid.uuid4()))
