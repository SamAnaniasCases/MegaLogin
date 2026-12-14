"""One-time conversion of existing individual schedules, on explicit owner confirmation."""

from dataclasses import dataclass
from datetime import datetime

from django.db import transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from megalogin.accounts.models import Owner
from megalogin.mega.models import MegaLink
from megalogin.mega.services import latest_attempts_by_link_id

from .backup_requests import changed
from .calendar import (
    SHARED_DAY,
    SHARED_ZONE,
    calculate_following_month_run,
    is_scheduled_day_elapsed,
    next_shared_slot,
)
from .deadlines import REQUEST_EXPIRED, expire_locked_requests
from .models import Execution, Schedule, SharedCalendar
from .services import (
    ScheduleRevisionConflictError,
    _ensure_simulated_scheduling_only,
    _participation_slot,
    latest_executions_by_link_id,
)
from .worker_service import (
    _MAX_MISSED_PERIODS_PER_RUN,
    _is_link_eligible_and_verified,
    reconcile_overdue_schedules,
)


@dataclass(frozen=True)
class TransitionRow:
    schedule: Schedule
    first: datetime | None
    missed: int
    blocked: bool
    more_elapsed: bool
    expired_requests: tuple[tuple[str, datetime], ...]


def preview_transition(owner: Owner, now: datetime) -> tuple[list[TransitionRow], str]:
    rows = []
    evidence = []
    schedules = list(
        Schedule.objects.filter(link__owner=owner, calendar=None)
        .select_related("link")
        .order_by("link_id")
    )
    scheduled, manual = latest_executions_by_link_id(
        [schedule.link_id for schedule in schedules], now_utc=now
    )
    verification = latest_attempts_by_link_id(
        [schedule.link for schedule in schedules], now_utc=now
    )
    for schedule in schedules:
        link = schedule.link
        due = schedule.next_due_at
        period = schedule.effective_local_period
        missed = 0
        more_elapsed = False
        blocked = link.automation_state == MegaLink.AUTOMATION_IN_PROGRESS
        expired = []
        for name, event in (
            ("Manual test", manual.get(link.pk)),
            ("Verification", verification.get(link.pk)),
            ("Scheduled run", scheduled.get(link.pk)),
        ):
            if event is None:
                continue
            if event.status in (Execution.STATUS_QUEUED, Execution.STATUS_RUNNING):
                blocked = True
            elif event.failure_code == REQUEST_EXPIRED and event.finished_at:
                expired.append((name, event.finished_at))
        first = None
        if schedule.is_enabled:
            blocked |= (
                not _is_link_eligible_and_verified(link)
                or link.automation_state != MegaLink.AUTOMATION_SCHEDULED
            )
            slot = _participation_slot(link, schedule, now)
            while due and is_scheduled_day_elapsed(
                due_at_utc=due, time_zone=schedule.time_zone, now_utc=now
            ):
                if missed >= _MAX_MISSED_PERIODS_PER_RUN:
                    more_elapsed = True
                    break
                if period == slot.effective_local_period:
                    slot = next_shared_slot(now_utc=slot.utc_datetime)
                following = calculate_following_month_run(
                    preferred_day=schedule.preferred_day,
                    time_zone=schedule.time_zone,
                    after_local_period=period,
                )
                due, period = following.utc_datetime, following.effective_local_period
                missed += 1
            if not more_elapsed:
                first = slot.local_datetime
        rows.append(
            TransitionRow(
                schedule, first, missed, blocked, more_elapsed, tuple(expired)
            )
        )
        evidence.append(
            (
                link.pk,
                link.current_credential_version,
                link.automation_state,
                link.verification_state,
                schedule.pk,
                schedule.schedule_revision,
                schedule.time_zone,
                schedule.preferred_day,
                schedule.next_due_at,
                first,
                missed,
                blocked,
                more_elapsed,
                expired,
            )
        )
    return rows, salted_hmac(
        "calendar-transition", repr((owner.pk, evidence)), algorithm="sha256"
    ).hexdigest()


@transaction.atomic
def confirm_transition(owner: Owner, confirmation: str) -> bool:
    """Return whether conversion is complete or needs another owner review."""
    _ensure_simulated_scheduling_only()
    # Serialize confirmations while allowing a concurrent link creator holding
    # the snapshot lock to check its owner foreign key at commit.
    Owner.objects.select_for_update(no_key=True).get(pk=owner.pk)
    list(MegaLink.objects.select_for_update().filter(owner=owner).order_by("pk"))
    list(
        Schedule.objects.select_for_update()
        .filter(link__owner=owner)
        .order_by("link_id")
    )
    now = timezone.now()
    rows, current = preview_transition(owner, now)
    if not rows:
        return True
    if not constant_time_compare(confirmation, current) or any(
        row.blocked for row in rows
    ):
        raise ScheduleRevisionConflictError(
            "Review the updated dates after pending work finishes."
        )
    for row in rows:
        expire_locked_requests(row.schedule.link, snapshot=False)
    for row in rows:
        if row.more_elapsed:
            # One explicit page of history only. Keep every calendar inactive
            # until the owner reviews the refreshed dates and confirms again.
            reconcile_overdue_schedules(
                now_utc=now, link_id=row.schedule.link_id, legacy=True
            )
            changed()
            return False
    calendar, _ = SharedCalendar.objects.get_or_create(
        owner=owner,
        defaults={
            "activated_at": now,
            "first_period": next_shared_slot(now_utc=now).effective_local_period,
        },
    )
    for row in rows:
        schedule = row.schedule
        if row.missed:
            reconcile_overdue_schedules(
                now_utc=now, link_id=schedule.link_id, legacy=True
            )
            schedule.refresh_from_db()
        schedule.calendar = calendar
        schedule.preferred_day = SHARED_DAY
        schedule.time_zone = SHARED_ZONE
        if row.first:
            schedule.next_due_at = row.first
            schedule.effective_local_period = row.first.strftime("%Y-%m")
        schedule.schedule_revision += 1
        schedule.save()
    changed()
    return True
