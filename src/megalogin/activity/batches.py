"""PostgreSQL coordinates all scheduled commands, including scoped simulations."""

from datetime import datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from django.db import transaction

from megalogin.mega.models import MegaCredential, MegaLink

from .backup_requests import enqueue
from .calendar import SHARED_ZONE, is_due_within_planned_local_day, shared_slot
from .models import BatchItem, Execution, MonthlyBatch, Schedule, SharedCalendar
from .services import require_monthly_automation

# One direct worker connection per invocation. Session lock spans short commits.
SCHEDULED_LOCK = 472301


def has_unfinished_work(now: datetime) -> bool:
    # The first wake may be after midnight, with no batch ever started.
    # A locked link can leave an elapsed opportunity waiting for reconciliation.
    midnight = now.astimezone(ZoneInfo(SHARED_ZONE)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return (
        MonthlyBatch.objects.filter(completed_at=None).exists()
        or Schedule.objects.filter(
            calendar__isnull=False,
            is_enabled=True,
            next_due_at__lt=midnight,
            link__automation_state=MegaLink.AUTOMATION_SCHEDULED,
        ).exists()
    )


@transaction.atomic
def start_batch(now: datetime, link_id: UUID | None) -> MonthlyBatch | None:
    require_monthly_automation()
    local = now.astimezone(ZoneInfo(SHARED_ZONE))
    slot = shared_slot(local.year, local.month)
    if not is_due_within_planned_local_day(
        due_at_utc=slot.utc_datetime, time_zone=SHARED_ZONE, now_utc=now
    ):
        return None
    calendar = SharedCalendar.objects.first()
    if not calendar:
        return None
    if (
        calendar.first_period > slot.effective_local_period
        and not Schedule.objects.filter(
            calendar=calendar, next_due_at__lte=now
        ).exists()
    ):
        return None
    batch, _ = MonthlyBatch.objects.get_or_create(
        calendar=calendar,
        period=slot.effective_local_period,
        defaults={"started_at": now},
    )
    if not batch.roster_complete:
        collect_members(batch, link_id)
    return batch


def collect_members(batch: MonthlyBatch, link_id: UUID | None) -> None:
    require_monthly_automation()
    links = MegaLink.objects.filter(owner_id=batch.calendar_id)
    if link_id is not None:
        links = links.filter(pk=link_id)
    BatchItem.objects.bulk_create(
        [
            BatchItem(batch=batch, link_id=pk)
            for pk in links.order_by("pk").values_list("pk", flat=True)
        ],
        ignore_conflicts=True,
    )
    if link_id is None:
        batch.roster_complete = True
        batch.save(update_fields=["roster_complete"])


def disposition(item: BatchItem, period: str) -> str:
    if item.link is None:
        return "removed"
    result = Execution.objects.filter(
        link=item.link, kind=Execution.KIND_SCHEDULED, effective_local_period=period
    ).first()
    if result:
        if result.status in (Execution.STATUS_RUNNING, Execution.STATUS_QUEUED):
            return ""
        return result.overall_outcome
    schedule = getattr(item.link, "schedule", None)
    if schedule is None or not schedule.calendar_id or not schedule.is_enabled:
        return "skipped"
    if (
        item.link.automation_state != MegaLink.AUTOMATION_SCHEDULED
        or not item.link.eligibility_confirmed_at
        or not item.link.verified_at
        or item.link.verified_credential_version != item.link.current_credential_version
    ):
        return "ineligible"
    if (
        item.link.verification_state != MegaLink.VERIFICATION_VERIFIED
        or not MegaCredential.objects.filter(
            link=item.link, credential_version=item.link.current_credential_version
        ).exists()
    ):
        return "ineligible"
    if schedule.effective_local_period > period:
        return "not_due"
    # Busy or locked is not terminal. Leave the request pending for reconciliation.
    return ""


@transaction.atomic
def finish_batches(now: datetime) -> None:
    require_monthly_automation()
    for batch in (
        MonthlyBatch.objects.select_for_update()
        .filter(completed_at=None)
        .order_by("period")
    ):
        if not batch.roster_complete:
            collect_members(batch, None)
        for item in batch.items.filter(disposition="").select_related("link__schedule"):
            outcome = disposition(item, batch.period)
            if outcome:
                item.disposition = outcome
                item.save(update_fields=["disposition"])
        if not batch.items.filter(disposition="").exists():
            batch.completed_at = now
            batch.save(update_fields=["completed_at"])
            enqueue("monthly", batch.period, now=now)
