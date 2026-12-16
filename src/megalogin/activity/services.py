from __future__ import annotations

import logging
import uuid
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from typing import cast
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from megalogin.accounts.models import Owner
from megalogin.activity.calendar import (
    SHARED_DAY,
    SHARED_ZONE,
    InvalidScheduleInputError,
    ScheduledSlot,
    _validate_now_utc,
    next_shared_slot,
    shared_slot,
    validate_iana_timezone,
    validate_preferred_day,
)
from megalogin.activity.deadlines import (
    expire_locked_requests,
    for_display,
    is_latest_submission,
    retry_matches,
)
from megalogin.activity.history import retained_executions
from megalogin.activity.models import Execution, Schedule, SharedCalendar
from megalogin.mega.models import MegaLink, MegaVerificationAttempt
from megalogin.mega.provider import LiveMegaDisabledError
from megalogin.mega.services import MegaLinkError, MegaLinkNotFoundError
from megalogin.runtime.hints import hint_queued_work

from .backup_requests import changed

logger = logging.getLogger("megalogin.activity.security")

_LIVE_DISABLED_MESSAGE = (
    "Live MEGA access and live scheduling are disabled pending MEGA policy "
    "confirmation (V-03)."
)
_UNCONFIGURED_SCHEDULE_MESSAGE = (
    "Configure a monthly schedule (F-06) before enabling simulated scheduling."
)
_REVISION_CONFLICT_MESSAGE = (
    "This schedule changed elsewhere. Review the updated preview and try again."
)
_ACTIVE_EXECUTION_CONSTRAINT = "activity_exec_one_active_per_link"
_MANUAL_STAGE_MESSAGE = "Monthly automation is paused in the manual stage."


class ScheduleError(MegaLinkError):
    """Base error for monthly schedule operations."""


class ScheduleNotConfiguredError(ScheduleError):
    """Raised when an operation requires a saved schedule that does not exist yet."""


class ScheduleEnablementBlockedError(ScheduleError):
    """Raised when a schedule cannot be enabled under current link or mode gates."""


class ScheduleRevisionConflictError(ScheduleError):
    """Raised when expected_revision does not match the current schedule revision."""


class ManualTestError(MegaLinkError):
    """Base error for manual MEGA sign-in/sign-out test operations."""


class ManualTestBlockedError(ManualTestError):
    """Raised when a manual test cannot be queued under current link gates."""


class ManualTestAlreadyInProgressError(ManualTestError):
    """Raised when a link already has an active authentication operation."""


@dataclass(frozen=True)
class SchedulePreview:
    link_id: uuid.UUID
    preferred_day: int
    time_zone: str
    slot: ScheduledSlot
    can_enable: bool
    enable_blocked_reason: str
    current_revision: int | None
    is_simulated_mode: bool


def _is_simulated_scheduling_mode() -> bool:
    return (
        getattr(settings, "MEGA_MODE", "") == "simulated"
        and getattr(settings, "MEGA_LIVE_ENABLED", True) is False
        and getattr(settings, "MEGA_SCHEDULING_ENABLED", True) is False
    )


def _ensure_simulated_only() -> None:
    if not _is_simulated_scheduling_mode():
        raise LiveMegaDisabledError(_LIVE_DISABLED_MESSAGE)


def require_monthly_automation() -> None:
    if settings.HOSTED_MANUAL_STAGE:
        raise ScheduleEnablementBlockedError(_MANUAL_STAGE_MESSAGE)


def _ensure_simulated_scheduling_only() -> None:
    _ensure_simulated_only()
    require_monthly_automation()


def _resolve_now_utc(now_utc: datetime | None) -> datetime:
    if now_utc is None:
        return timezone.now()
    if (
        not isinstance(now_utc, datetime)
        or now_utc.tzinfo is None
        or now_utc.utcoffset() is None
    ):
        raise InvalidScheduleInputError("now_utc must be a timezone-aware datetime.")
    return now_utc


def _validate_expected_revision(
    expected_revision: int | None,
    schedule: Schedule | None,
) -> None:
    if expected_revision is None:
        return
    if (
        isinstance(expected_revision, bool)
        or not isinstance(expected_revision, int)
        or expected_revision < 0
    ):
        raise ScheduleRevisionConflictError(_REVISION_CONFLICT_MESSAGE)
    current_revision = 0 if schedule is None else schedule.schedule_revision
    if expected_revision != current_revision:
        raise ScheduleRevisionConflictError(_REVISION_CONFLICT_MESSAGE)


def _evaluate_link_enablement(
    link: MegaLink,
    *,
    allow_in_progress: bool = False,
) -> tuple[bool, str, str]:
    if not _is_simulated_scheduling_mode():
        return False, "live_mega_disabled", _LIVE_DISABLED_MESSAGE
    if settings.HOSTED_MANUAL_STAGE:
        return False, "manual_stage", _MANUAL_STAGE_MESSAGE
    if link.eligibility_confirmed_at is None:
        return (
            False,
            "eligibility_missing",
            "Confirm personal account eligibility before enabling simulated scheduling.",
        )
    if (
        link.verification_state != MegaLink.VERIFICATION_VERIFIED
        or link.verified_credential_version != link.current_credential_version
    ):
        if link.verification_state == MegaLink.VERIFICATION_AUTH_REQUIRED:
            return (
                False,
                "authentication_required",
                "Account verification requires additional authentication (F-03) "
                "before scheduling can be enabled.",
            )
        return (
            False,
            "verification_required",
            "Verify the current MEGA credentials (F-03) before enabling simulated scheduling.",
        )
    if (
        not allow_in_progress
        and link.automation_state == MegaLink.AUTOMATION_IN_PROGRESS
    ):
        return (
            False,
            "run_in_progress",
            "A run is currently in progress for this link; wait for it to finish "
            "before changing enablement.",
        )
    return True, "", ""


def _require_link_enablement(
    *,
    owner_id: int,
    link: MegaLink,
    schedule: Schedule | None,
    allow_in_progress: bool = False,
) -> None:
    can_enable, reason_code, blocked_message = _evaluate_link_enablement(
        link,
        allow_in_progress=allow_in_progress,
    )
    if not can_enable:
        _log_schedule_event(
            level=logging.WARNING,
            event="schedule_enable_blocked",
            owner_id=owner_id,
            link_id=link.pk,
            schedule_id=None if schedule is None else schedule.pk,
            schedule_revision=None if schedule is None else schedule.schedule_revision,
            effective_local_period=(
                "" if schedule is None else schedule.effective_local_period
            ),
            reason=reason_code,
        )
        raise ScheduleEnablementBlockedError(blocked_message)


def _attempted_periods_for_link(
    link: MegaLink,
    schedule: Schedule | None,
    now_utc: datetime,
    *,
    time_zone: str | None = None,
) -> tuple[str, ...]:
    """Collect attempted YYYY-MM local periods from Schedule and scheduled Executions."""
    normalized_now = _validate_now_utc(now_utc)
    periods: list[str] = []
    if schedule is not None and schedule.last_attempted_local_period:
        periods.append(schedule.last_attempted_local_period)

    target_tz = time_zone
    if target_tz is None and schedule is not None and schedule.time_zone:
        target_tz = schedule.time_zone

    if target_tz is not None:
        validated_tz = validate_iana_timezone(target_tz)
        now_local = normalized_now.astimezone(ZoneInfo(validated_tz))
        current_period = f"{now_local.year:04d}-{now_local.month:02d}"
        if Execution.objects.filter(
            link=link,
            kind=Execution.KIND_SCHEDULED,
            effective_local_period=current_period,
        ).exists():
            periods.append(current_period)
    else:
        candidate_periods = sorted(
            {
                (normalized_now + timedelta(days=offset))
                .astimezone(dt_timezone.utc)
                .strftime("%Y-%m")
                for offset in (-1, 0, 1)
            }
        )
        existing_periods = (
            Execution.objects.filter(
                link=link,
                kind=Execution.KIND_SCHEDULED,
                effective_local_period__in=candidate_periods,
            )
            .order_by("effective_local_period")
            .values_list("effective_local_period", flat=True)
        )
        periods.extend(existing_periods)

    return tuple(dict.fromkeys(periods))


def latest_scheduled_executions_by_link_id(
    link_ids: Collection[uuid.UUID],
) -> dict[uuid.UUID, Execution]:
    """Return the latest scheduled Execution per link_id in a single DISTINCT ON query."""
    if not link_ids:
        return {}
    executions = (
        retained_executions()
        .filter(
            link_id__in=list(link_ids),
            kind=Execution.KIND_SCHEDULED,
        )
        .order_by("link_id", "-active_work", "-observed_at", "-id")
        .distinct("link_id")
    )
    return {execution.link_id: execution for execution in executions}


def latest_executions_by_link_id(
    link_ids: Collection[uuid.UUID],
    *,
    now_utc: datetime | None = None,
) -> tuple[dict[uuid.UUID, Execution], dict[uuid.UUID, Execution]]:
    """Return (latest_scheduled, latest_manual_test) Executions per link_id in one DISTINCT ON query."""
    if not link_ids:
        return {}, {}
    executions = (
        retained_executions(now_utc)
        .filter(link_id__in=list(link_ids))
        .annotate(is_latest_submission=is_latest_submission(Execution))
        .order_by(
            "link_id", "kind", "-active_work", "-observed_at", "-created_at", "-id"
        )
        .distinct("link_id", "kind")
    )
    scheduled_by_link_id: dict[uuid.UUID, Execution] = {}
    manual_by_link_id: dict[uuid.UUID, Execution] = {}
    for execution in executions:
        if execution.kind == Execution.KIND_SCHEDULED:
            scheduled_by_link_id[execution.link_id] = execution
        elif execution.kind == Execution.KIND_MANUAL_TEST:
            manual_by_link_id[execution.link_id] = for_display(execution)
    return scheduled_by_link_id, manual_by_link_id


def _is_active_execution_integrity_error(exc: IntegrityError) -> bool:
    cause = exc.__cause__
    diag = getattr(cause, "diag", None)
    diag_constraint_name = getattr(diag, "constraint_name", None)
    if diag_constraint_name == _ACTIVE_EXECUTION_CONSTRAINT:
        return True
    return _ACTIVE_EXECUTION_CONSTRAINT in str(exc)


def cancel_queued_executions_for_locked_link(
    link: MegaLink,
    *,
    reason: str,
    now_utc: datetime | None = None,
) -> list[tuple[uuid.UUID, int]]:
    """Cancel queued Execution rows for a locked link inside an atomic transaction."""
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError(
            "cancel_queued_executions_for_locked_link must be called inside a locked transaction."
        )

    effective_now = _resolve_now_utc(now_utc)
    queued = list(
        Execution.objects.select_for_update()
        .filter(link=link, status=Execution.STATUS_QUEUED)
        .order_by("created_at", "id")
    )
    cancelled: list[tuple[uuid.UUID, int]] = []
    for execution in queued:
        execution.status = Execution.STATUS_CANCELLED
        execution.overall_outcome = Execution.OUTCOME_CANCELLED
        execution.failure_code = reason
        execution.finished_at = effective_now
        execution.save(
            update_fields=[
                "status",
                "overall_outcome",
                "failure_code",
                "finished_at",
            ]
        )
        cancelled.append((execution.pk, execution.credential_version))
        logger.info(
            "event=mega_execution_cancelled owner_id=%s link_id=%s execution_id=%s "
            "kind=%s credential_version=%s effective_local_period=%s reason=%s",
            link.owner_id,
            link.pk,
            execution.pk,
            execution.kind,
            execution.credential_version,
            execution.effective_local_period or "none",
            reason,
        )
    return cancelled


def _get_prefetched_schedule(link: MegaLink) -> Schedule | None:
    return cast(Schedule | None, getattr(link, "schedule", None))


def _log_schedule_event(
    *,
    level: int,
    event: str,
    owner_id: int,
    link_id: uuid.UUID,
    schedule_id: uuid.UUID | None,
    schedule_revision: int | None,
    effective_local_period: str,
    reason: str,
) -> None:
    logger.log(
        level,
        "event=%s owner_id=%s link_id=%s schedule_id=%s schedule_revision=%s "
        "effective_local_period=%s reason=%s",
        event,
        owner_id,
        link_id,
        schedule_id if schedule_id is not None else "none",
        schedule_revision if schedule_revision is not None else 0,
        effective_local_period or "none",
        reason,
    )


def get_owner_link_schedule(
    owner: Owner,
    *,
    link_id: uuid.UUID,
) -> Schedule | None:
    link = (
        MegaLink.objects.select_related("schedule")
        .filter(owner=owner, pk=link_id)
        .first()
    )
    if link is None:
        raise MegaLinkNotFoundError("Linked MEGA account was not found.")
    return _get_prefetched_schedule(link)


def _participation_slot(
    link: MegaLink, schedule: Schedule | None, now: datetime
) -> ScheduledSlot:
    if (
        schedule
        and schedule.calendar_id
        and schedule.is_enabled
        and schedule.next_due_at
        and schedule.next_due_at <= now
        and link.automation_state == MegaLink.AUTOMATION_SCHEDULED
    ):
        # A repeated save must not erase a due or elapsed opportunity.
        return shared_slot(*map(int, schedule.effective_local_period.split("-")))
    periods = set(
        _attempted_periods_for_link(link, schedule, now, time_zone=SHARED_ZONE)
    )
    local = now.astimezone(ZoneInfo(SHARED_ZONE))
    if link.automation_state == MegaLink.AUTOMATION_IN_PROGRESS:
        periods.add(local.strftime("%Y-%m"))
    for period, claimed in Execution.objects.filter(
        link=link, kind=Execution.KIND_SCHEDULED
    ).values_list("effective_local_period", "claimed_at"):
        periods.add(period)
        if claimed:
            periods.add(claimed.astimezone(ZoneInfo(SHARED_ZONE)).strftime("%Y-%m"))
    return next_shared_slot(now_utc=now, excluded_periods=periods)


def preview_mega_link_schedule(
    owner: Owner,
    *,
    link_id: uuid.UUID,
    preferred_day: int,
    time_zone: str,
    now_utc: datetime | None = None,
) -> SchedulePreview:
    link = (
        MegaLink.objects.select_related("schedule")
        .filter(owner=owner, pk=link_id)
        .first()
    )
    if link is None:
        raise MegaLinkNotFoundError("Linked MEGA account was not found.")

    validate_preferred_day(preferred_day)
    validate_iana_timezone(time_zone)
    validated_day, tz_name = SHARED_DAY, SHARED_ZONE
    effective_now = _resolve_now_utc(now_utc)
    schedule = _get_prefetched_schedule(link)

    slot = _participation_slot(link, schedule, effective_now)
    is_simulated = _is_simulated_scheduling_mode()
    can_enable, _, blocked_reason = _evaluate_link_enablement(
        link,
        allow_in_progress=(schedule is not None and schedule.is_enabled),
    )

    return SchedulePreview(
        link_id=link.pk,
        preferred_day=validated_day,
        time_zone=tz_name,
        slot=slot,
        can_enable=can_enable,
        enable_blocked_reason=blocked_reason,
        current_revision=None if schedule is None else schedule.schedule_revision,
        is_simulated_mode=is_simulated,
    )


def save_mega_link_schedule(
    owner: Owner,
    *,
    link_id: uuid.UUID,
    preferred_day: int,
    time_zone: str,
    enable: bool = False,
    desired_enabled: bool | None = None,
    expected_revision: int | None = None,
    now_utc: datetime | None = None,
) -> tuple[MegaLink, Schedule]:
    validate_preferred_day(preferred_day)
    validate_iana_timezone(time_zone)
    validated_day, tz_name = SHARED_DAY, SHARED_ZONE
    effective_now = _resolve_now_utc(now_utc)
    if desired_enabled is True or (desired_enabled is None and enable):
        _ensure_simulated_scheduling_only()

    enabled_reason = ""
    newly_enabled = False
    paused_from_enabled = False
    with transaction.atomic():
        link = (
            MegaLink.objects.select_for_update().filter(owner=owner, pk=link_id).first()
        )
        if link is None:
            raise MegaLinkNotFoundError("Linked MEGA account was not found.")

        schedule = Schedule.objects.select_for_update().filter(link=link).first()
        _validate_expected_revision(expected_revision, schedule)

        if schedule is not None and schedule.calendar_id is None:
            raise ScheduleEnablementBlockedError(
                "Review the shared calendar transition first."
            )
        already_enabled = schedule is not None and schedule.is_enabled
        should_be_enabled = (
            desired_enabled
            if desired_enabled is not None
            else (enable or already_enabled)
        )
        newly_enabled = should_be_enabled and not already_enabled
        paused_from_enabled = not should_be_enabled and already_enabled

        if should_be_enabled:
            _ensure_simulated_scheduling_only()
            _require_link_enablement(
                owner_id=owner.pk,
                link=link,
                schedule=schedule,
                allow_in_progress=already_enabled,
            )
            # An unchanged save must leave the worker's claimed revision intact.
            if (
                schedule is not None
                and already_enabled
                and link.automation_state == MegaLink.AUTOMATION_IN_PROGRESS
                and Execution.objects.filter(
                    link=link,
                    kind=Execution.KIND_SCHEDULED,
                    status=Execution.STATUS_RUNNING,
                ).exists()
            ):
                return link, schedule
            slot = _participation_slot(link, schedule, effective_now)
            next_due_at: datetime | None = slot.utc_datetime
            effective_local_period = slot.effective_local_period
            save_reason: str = slot.reason
            enabled_reason = slot.reason
        else:
            next_due_at = None
            effective_local_period = ""
            save_reason = "saved_disabled"

        has_changes = (
            schedule is None
            or schedule.is_enabled != should_be_enabled
            or schedule.next_due_at != next_due_at
        )
        if schedule is None:
            calendar, _ = SharedCalendar.objects.get_or_create(
                owner=owner,
                defaults={
                    "activated_at": effective_now,
                    "first_period": next_shared_slot(
                        now_utc=effective_now
                    ).effective_local_period,
                },
            )
            schedule = Schedule.objects.create(
                calendar=calendar,
                link=link,
                preferred_day=validated_day,
                time_zone=tz_name,
                is_enabled=should_be_enabled,
                effective_local_period=effective_local_period,
                next_due_at=next_due_at,
                schedule_revision=1,
            )
        else:
            schedule.preferred_day = validated_day
            schedule.time_zone = tz_name
            schedule.is_enabled = should_be_enabled
            schedule.effective_local_period = effective_local_period
            schedule.next_due_at = next_due_at
            schedule.schedule_revision += 1
            schedule.save(
                update_fields=[
                    "preferred_day",
                    "time_zone",
                    "is_enabled",
                    "effective_local_period",
                    "next_due_at",
                    "schedule_revision",
                    "updated_at",
                ]
            )

        if (
            should_be_enabled
            and link.automation_state != MegaLink.AUTOMATION_IN_PROGRESS
            and link.automation_state != MegaLink.AUTOMATION_SCHEDULED
        ):
            link.automation_state = MegaLink.AUTOMATION_SCHEDULED
            link.save(update_fields=["automation_state", "updated_at"])
        elif (
            paused_from_enabled
            and link.automation_state != MegaLink.AUTOMATION_DISABLED
        ):
            link.automation_state = MegaLink.AUTOMATION_DISABLED
            link.save(update_fields=["automation_state", "updated_at"])
        if has_changes:
            changed()

    _log_schedule_event(
        level=logging.INFO,
        event="schedule_saved",
        owner_id=owner.pk,
        link_id=link.pk,
        schedule_id=schedule.pk,
        schedule_revision=schedule.schedule_revision,
        effective_local_period=schedule.effective_local_period,
        reason=save_reason,
    )
    if newly_enabled:
        _log_schedule_event(
            level=logging.INFO,
            event="schedule_enabled",
            owner_id=owner.pk,
            link_id=link.pk,
            schedule_id=schedule.pk,
            schedule_revision=schedule.schedule_revision,
            effective_local_period=schedule.effective_local_period,
            reason=enabled_reason,
        )
    elif paused_from_enabled:
        _log_schedule_event(
            level=logging.INFO,
            event="schedule_disabled",
            owner_id=owner.pk,
            link_id=link.pk,
            schedule_id=schedule.pk,
            schedule_revision=schedule.schedule_revision,
            effective_local_period=schedule.effective_local_period,
            reason="owner_disabled",
        )
    return link, schedule


def enable_mega_link_schedule(
    owner: Owner,
    *,
    link_id: uuid.UUID,
    expected_revision: int | None = None,
    now_utc: datetime | None = None,
) -> tuple[MegaLink, Schedule]:
    effective_now = _resolve_now_utc(now_utc)
    _ensure_simulated_scheduling_only()

    with transaction.atomic():
        link = (
            MegaLink.objects.select_for_update().filter(owner=owner, pk=link_id).first()
        )
        if link is None:
            raise MegaLinkNotFoundError("Linked MEGA account was not found.")

        schedule = Schedule.objects.select_for_update().filter(link=link).first()
        if schedule is None:
            raise ScheduleNotConfiguredError(_UNCONFIGURED_SCHEDULE_MESSAGE)

        _validate_expected_revision(expected_revision, schedule)
        if schedule.calendar_id is None:
            raise ScheduleEnablementBlockedError(
                "Review the shared calendar transition first."
            )

        _require_link_enablement(
            owner_id=owner.pk,
            link=link,
            schedule=schedule,
        )

        if (
            schedule.is_enabled
            and link.automation_state == MegaLink.AUTOMATION_SCHEDULED
        ):
            return link, schedule
        slot = _participation_slot(link, schedule, effective_now)
        schedule.is_enabled = True
        schedule.effective_local_period = slot.effective_local_period
        schedule.next_due_at = slot.utc_datetime
        schedule.schedule_revision += 1
        schedule.save(
            update_fields=[
                "is_enabled",
                "effective_local_period",
                "next_due_at",
                "schedule_revision",
                "updated_at",
            ]
        )

        if link.automation_state != MegaLink.AUTOMATION_SCHEDULED:
            link.automation_state = MegaLink.AUTOMATION_SCHEDULED
            link.save(update_fields=["automation_state", "updated_at"])
        changed()

    _log_schedule_event(
        level=logging.INFO,
        event="schedule_enabled",
        owner_id=owner.pk,
        link_id=link.pk,
        schedule_id=schedule.pk,
        schedule_revision=schedule.schedule_revision,
        effective_local_period=schedule.effective_local_period,
        reason=slot.reason,
    )
    return link, schedule


def disable_mega_link_schedule(
    owner: Owner,
    *,
    link_id: uuid.UUID,
) -> tuple[MegaLink, Schedule | None]:
    schedule_changed = False
    with transaction.atomic():
        link = (
            MegaLink.objects.select_for_update().filter(owner=owner, pk=link_id).first()
        )
        if link is None:
            raise MegaLinkNotFoundError("Linked MEGA account was not found.")

        schedule = Schedule.objects.select_for_update().filter(link=link).first()
        if schedule is not None and (
            schedule.is_enabled
            or schedule.next_due_at is not None
            or schedule.effective_local_period != ""
        ):
            schedule.is_enabled = False
            schedule.next_due_at = None
            schedule.effective_local_period = ""
            schedule.schedule_revision += 1
            schedule.save(
                update_fields=[
                    "is_enabled",
                    "next_due_at",
                    "effective_local_period",
                    "schedule_revision",
                    "updated_at",
                ]
            )
            schedule_changed = True

        if link.automation_state != MegaLink.AUTOMATION_DISABLED:
            link.automation_state = MegaLink.AUTOMATION_DISABLED
            link.save(update_fields=["automation_state", "updated_at"])

        if schedule_changed:
            changed()

    if schedule is not None and schedule_changed:
        _log_schedule_event(
            level=logging.INFO,
            event="schedule_disabled",
            owner_id=owner.pk,
            link_id=link.pk,
            schedule_id=schedule.pk,
            schedule_revision=schedule.schedule_revision,
            effective_local_period=schedule.effective_local_period,
            reason="owner_disabled",
        )
    return link, schedule


def suspend_schedule_for_locked_link(
    link: MegaLink,
    *,
    reason: str,
) -> Schedule | None:
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError(
            "suspend_schedule_for_locked_link must be called inside a locked transaction."
        )

    schedule = Schedule.objects.select_for_update().filter(link=link).first()
    if schedule is None:
        return None

    if (
        not schedule.is_enabled
        and schedule.next_due_at is None
        and schedule.effective_local_period == ""
    ):
        return schedule

    schedule.is_enabled = False
    schedule.next_due_at = None
    schedule.effective_local_period = ""
    schedule.schedule_revision += 1
    schedule.save(
        update_fields=[
            "is_enabled",
            "next_due_at",
            "effective_local_period",
            "schedule_revision",
            "updated_at",
        ]
    )
    _log_schedule_event(
        level=logging.INFO,
        event="schedule_suspended",
        owner_id=link.owner_id,
        link_id=link.pk,
        schedule_id=schedule.pk,
        schedule_revision=schedule.schedule_revision,
        effective_local_period=schedule.effective_local_period,
        reason=reason,
    )
    return schedule


def _validate_manual_test_link_eligibility(link: MegaLink) -> None:
    if link.eligibility_confirmed_at is None:
        raise ManualTestBlockedError(
            "Confirm personal account eligibility before running a manual test."
        )

    if (
        link.verification_state != MegaLink.VERIFICATION_VERIFIED
        or link.verified_at is None
        or link.verified_credential_version != link.current_credential_version
    ):
        if link.verification_state == MegaLink.VERIFICATION_AUTH_REQUIRED:
            raise ManualTestBlockedError(
                "Account verification requires additional authentication (F-03) "
                "before running a manual test."
            )
        raise ManualTestBlockedError(
            "Verify the current MEGA credentials (F-03) before running a manual test."
        )


def request_manual_mega_test(
    owner: Owner,
    *,
    link_id: uuid.UUID,
    retry_proof: str | None = None,
) -> Execution:
    """Queue a simulated manual sign-in/sign-out test for a verified, eligible link."""
    _ensure_simulated_only()

    with transaction.atomic():
        # Strict global lock ordering: MegaLink -> Schedule -> Execution -> MegaVerificationAttempt
        link = (
            MegaLink.objects.select_for_update().filter(owner=owner, pk=link_id).first()
        )
        if link is None:
            raise MegaLinkNotFoundError("Linked MEGA account was not found.")

        _validate_manual_test_link_eligibility(link)
        expire_locked_requests(link)
        if retry_proof is not None and not retry_matches(link, Execution, retry_proof):
            raise ManualTestAlreadyInProgressError(
                "The manual test changed. Review the latest result before trying again."
            )

        active_execution_kinds = set(
            Execution.objects.filter(
                link=link,
                status__in=[Execution.STATUS_QUEUED, Execution.STATUS_RUNNING],
            ).values_list("kind", flat=True)
        )
        if (
            Execution.KIND_SCHEDULED in active_execution_kinds
            or link.automation_state == MegaLink.AUTOMATION_IN_PROGRESS
        ):
            if settings.HOSTED_MANUAL_STAGE:
                raise ManualTestAlreadyInProgressError(
                    "A scheduled run is unresolved. Review it before starting a manual test."
                )
            raise ManualTestAlreadyInProgressError(
                "A scheduled MEGA run is currently in progress for this account. "
                "Wait for it to finish before starting a manual test."
            )
        if Execution.KIND_MANUAL_TEST in active_execution_kinds:
            raise ManualTestAlreadyInProgressError(
                "A manual test is already in progress for this account. "
                "Wait for it to finish before trying again."
            )

        if MegaVerificationAttempt.objects.filter(
            link=link,
            status__in=[
                MegaVerificationAttempt.STATUS_QUEUED,
                MegaVerificationAttempt.STATUS_RUNNING,
            ],
        ).exists():
            raise ManualTestAlreadyInProgressError(
                "A verification attempt is currently in progress for this account. "
                "Wait for it to finish before starting a manual test."
            )

        try:
            with transaction.atomic():
                execution = Execution.objects.create(
                    link=link,
                    kind=Execution.KIND_MANUAL_TEST,
                    effective_local_period="",
                    due_at=None,
                    credential_version=link.current_credential_version,
                    schedule_revision=None,
                    status=Execution.STATUS_QUEUED,
                )
        except IntegrityError as exc:
            if _is_active_execution_integrity_error(exc):
                raise ManualTestAlreadyInProgressError(
                    "A manual test is already in progress for this account. "
                    "Wait for it to finish before trying again."
                ) from exc
            raise

        hint_queued_work()

    logger.info(
        "event=mega_manual_test_requested owner_id=%s link_id=%s execution_id=%s credential_version=%s",
        owner.pk,
        link.pk,
        execution.pk,
        execution.credential_version,
    )
    return execution
