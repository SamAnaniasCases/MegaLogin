"""One-time conversion of existing individual schedules, on explicit owner confirmation."""

from dataclasses import dataclass
from datetime import datetime

from django.db import transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from megalogin.accounts.models import Owner
from megalogin.mega.models import MegaLink

from .backup_requests import changed
from .calendar import (
    SHARED_DAY,
    SHARED_ZONE,
    calculate_following_month_run,
    is_scheduled_day_elapsed,
    next_shared_slot,
)
from .models import Schedule, SharedCalendar
from .services import (
    ScheduleRevisionConflictError,
    _ensure_simulated_scheduling_only,
    _participation_slot,
)
from .worker_service import (
    _has_active_operations,
    _is_link_eligible_and_verified,
    reconcile_overdue_schedules,
)


@dataclass(frozen=True)
class TransitionRow:
    schedule: Schedule
    first: datetime | None
    missed: int
    blocked: bool


def preview_transition(owner: Owner, now: datetime) -> tuple[list[TransitionRow], str]:
    rows = []
    evidence = []
    for schedule in (
        Schedule.objects.filter(link__owner=owner, calendar=None)
        .select_related("link")
        .order_by("link_id")
    ):
        link = schedule.link
        due = schedule.next_due_at
        period = schedule.effective_local_period
        missed = 0
        blocked = (
            _has_active_operations(link)
            or link.automation_state == MegaLink.AUTOMATION_IN_PROGRESS
        )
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
                if missed >= 24:
                    blocked = True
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
            first = slot.local_datetime
        rows.append(TransitionRow(schedule, first, missed, blocked))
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
            )
        )
    return rows, salted_hmac(
        "calendar-transition", repr((owner.pk, evidence)), algorithm="sha256"
    ).hexdigest()


@transaction.atomic
def confirm_transition(owner: Owner, confirmation: str) -> None:
    _ensure_simulated_scheduling_only()
    Owner.objects.select_for_update().get(pk=owner.pk)
    list(MegaLink.objects.select_for_update().filter(owner=owner).order_by("pk"))
    list(
        Schedule.objects.select_for_update()
        .filter(link__owner=owner)
        .order_by("link_id")
    )
    now = timezone.now()
    rows, current = preview_transition(owner, now)
    if not rows:
        return
    if not constant_time_compare(confirmation, current) or any(
        row.blocked for row in rows
    ):
        raise ScheduleRevisionConflictError(
            "Review the updated dates after pending work finishes."
        )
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
