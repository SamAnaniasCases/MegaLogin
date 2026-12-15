"""Read-only local rehearsal. Invoke independently with an expected shared start."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from django.db import DatabaseError

from .calendar import SHARED_ZONE


@dataclass
class Collector:
    """A local monitor's independent calendar and received signals. No DB reads."""

    periods: dict[datetime, set[str]] = field(default_factory=dict)
    pending: dict[int, datetime] = field(default_factory=dict)

    def expect(self, period: datetime) -> None:
        self.periods.setdefault(period, set())

    def record(self, period: datetime, signal: str) -> None:
        self.periods[period].add(signal)

    def backup(self, sequence: int, requested: datetime) -> None:
        self.pending[sequence] = requested + timedelta(hours=1)

    def verified(self, sequence: int) -> None:
        self.pending.pop(sequence, None)

    def check(
        self, period: datetime, now: datetime, *, observing: bool = True
    ) -> set[str]:
        if not observing:
            return {"missing observation"}
        received = self.periods[period]
        alarms = set()
        if now >= period + timedelta(minutes=15):
            if "adverse" in received:
                alarms.add("completed adverse")
            elif "completed" not in received:
                if "receipt" in received:
                    alarms.add("missing commit")
                elif "database unavailable" in received:
                    alarms.add("database unavailable")
                elif "trigger" in received:
                    alarms.add("failed wake")
                else:
                    alarms.add("missing trigger")
        if now >= period + timedelta(hours=1) and "exported" not in received:
            alarms.add("missing export")
        if any(now >= due for due in self.pending.values()):
            alarms.add("backup overdue")
        return alarms


def observe(expected: datetime, now: datetime) -> set[str]:
    from .models import BackupRequest, BatchItem, MonthlyBatch

    if expected.tzinfo is None or now.tzinfo is None:
        raise ValueError("Use aware instants.")
    period = expected.astimezone(ZoneInfo(SHARED_ZONE)).strftime("%Y-%m")
    signals = set()
    try:
        if now >= expected + timedelta(minutes=15):
            completed = MonthlyBatch.objects.filter(
                period=period, completed_at__isnull=False
            )
            if not completed.exists():
                signals.add("batch overdue")
            elif BatchItem.objects.filter(
                batch__in=completed,
                disposition__in=["failed", "partial", "unconfirmed", "missed"],
            ).exists():
                signals.add("completed adverse")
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
