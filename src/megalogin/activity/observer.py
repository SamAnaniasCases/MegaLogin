"""Read-only local rehearsal. Invoke independently with an expected shared start."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from django.db import DatabaseError

from .calendar import SHARED_ZONE
from .models import BackupRequest, MonthlyBatch


def observe(expected: datetime, now: datetime) -> set[str]:
    if expected.tzinfo is None or now.tzinfo is None:
        raise ValueError("Use aware instants.")
    period = expected.astimezone(ZoneInfo(SHARED_ZONE)).strftime("%Y-%m")
    signals = set()
    try:
        if (
            now >= expected + timedelta(minutes=15)
            and not MonthlyBatch.objects.filter(
                period=period, completed_at__isnull=False
            ).exists()
        ):
            signals.add("batch overdue")
        if (
            now >= expected + timedelta(hours=1)
            and not BackupRequest.objects.filter(
                category="monthly", source=period, verified_at__isnull=False
            ).exists()
        ):
            signals.add("monthly backup overdue")
        if BackupRequest.objects.filter(
            category__in=["automatic", "manual"],
            requested_at__lte=now - timedelta(hours=1),
            status__in=["pending", "running", "retry", "failed"],
        ).exists():
            signals.add("backup overdue")
    except DatabaseError:
        return {"observation unavailable"}
    return signals
