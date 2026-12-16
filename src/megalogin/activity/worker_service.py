from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from typing import TypedDict

from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone

from megalogin.activity.calendar import (
    DEFAULT_SCHEDULE_LOCAL_TIME,
    LEGACY_LOCAL_TIME,
    SHARED_ZONE,
    InvalidScheduleInputError,
    calculate_following_month_run,
    is_due_within_planned_local_day,
    is_scheduled_day_elapsed,
)
from megalogin.activity.models import Execution, Schedule
from megalogin.activity.notices import enqueue_scheduled_notice
from megalogin.activity.services import (
    require_monthly_automation,
    suspend_schedule_for_locked_link,
)
from megalogin.mega.crypto import validate_private_key_config
from megalogin.mega.models import MegaCredential, MegaLink, MegaVerificationAttempt
from megalogin.mega.provider import (
    LiveMegaDisabledError,
    MegaProviderAdapter,
    get_mega_provider_adapter,
)
from megalogin.mega.worker_service import (
    AuthCycleResult,
    record_confirmed_signin,
    run_credential_auth_cycle,
)

from . import batches
from .backup_requests import changed
from .deadlines import UNCLAIMED, expire_locked_request, expire_locked_requests
from .locks import advisory_turn

logger = logging.getLogger("megalogin.activity.security")

_CLAIM_BATCH_SIZE = 32
_MAX_MISSED_PERIODS_PER_RUN = 24
_ERROR_FAILURE_CODES = frozenset(
    {
        "signout_failed",
        "signout_unconfirmed",
        "credential_decryption_failed",
        "credential_binding_mismatch",
    }
)
_RESET_TO_PENDING_FAILURE_CODES = frozenset(
    {
        "invalid_credentials",
        "account_mismatch",
        "credential_decryption_failed",
        "credential_binding_mismatch",
    }
)


class ScheduledWorkerSummary(TypedDict):
    reconciled_stale: int
    missed: int
    processed: int
    cancelled: int
    outcomes: list[dict[str, str]]


class ManualTestWorkerSummary(TypedDict):
    reconciled_stale: int
    processed: int
    cancelled: int
    outcomes: list[dict[str, str]]


@dataclass(frozen=True)
class _ClaimedScheduledRun:
    execution_id: uuid.UUID
    claim_token: uuid.UUID
    owner_id: int
    link_id: uuid.UUID
    normalized_identifier: str
    credential_version: int
    key_version: str
    ciphertext: bytes
    effective_local_period: str
    due_at: datetime
    schedule_revision: int


@dataclass(frozen=True)
class _ClaimedManualTest:
    execution_id: uuid.UUID
    claim_token: uuid.UUID
    owner_id: int
    link_id: uuid.UUID
    normalized_identifier: str
    credential_version: int
    key_version: str
    ciphertext: bytes


def _resolve_now_utc(now_utc: datetime | None) -> datetime:
    if now_utc is None:
        return timezone.now().astimezone(dt_timezone.utc)
    if (
        not isinstance(now_utc, datetime)
        or now_utc.tzinfo is None
        or now_utc.utcoffset() is None
    ):
        raise InvalidScheduleInputError("now_utc must be a timezone-aware datetime.")
    return now_utc.astimezone(dt_timezone.utc)


def _validate_max_age_seconds(value: int, *, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be non-negative.")


def _ensure_simulated_scheduling_worker_only() -> None:
    if (
        getattr(settings, "MEGA_MODE", "") != "simulated"
        or getattr(settings, "MEGA_LIVE_ENABLED", True) is not False
        or getattr(settings, "MEGA_SCHEDULING_ENABLED", True) is not False
    ):
        raise LiveMegaDisabledError(
            "Live MEGA access and live scheduling are disabled; only simulated mode is permitted."
        )


def _is_link_eligible_and_verified(link: MegaLink) -> bool:
    return (
        link.eligibility_confirmed_at is not None
        and link.verification_state == MegaLink.VERIFICATION_VERIFIED
        and link.verified_at is not None
        and link.verified_credential_version == link.current_credential_version
    )


def _has_active_operations(link: MegaLink) -> bool:
    if Execution.objects.filter(
        link=link,
        status__in=[Execution.STATUS_QUEUED, Execution.STATUS_RUNNING],
    ).exists():
        return True
    return MegaVerificationAttempt.objects.filter(
        link=link,
        status__in=[
            MegaVerificationAttempt.STATUS_QUEUED,
            MegaVerificationAttempt.STATUS_RUNNING,
        ],
    ).exists()


def _has_enabled_schedule(link: MegaLink, schedule: Schedule | None) -> bool:
    return link.automation_state == MegaLink.AUTOMATION_SCHEDULED or (
        schedule is not None and schedule.is_enabled
    )


def _save_execution_result_fields(
    execution: Execution,
    *,
    result: AuthCycleResult,
    is_stale: bool,
    persist_now: datetime,
) -> None:
    execution.status = (
        Execution.STATUS_CANCELLED if result.cancelled else Execution.STATUS_COMPLETED
    )
    execution.signin_outcome = result.signin_outcome
    execution.signout_outcome = result.signout_outcome
    execution.overall_outcome = result.overall_outcome
    execution.failure_code = result.failure_code
    execution.stale_credential_result = is_stale
    execution.finished_at = persist_now
    execution.save(
        update_fields=[
            "status",
            "signin_outcome",
            "signout_outcome",
            "overall_outcome",
            "failure_code",
            "stale_credential_result",
            "finished_at",
        ]
    )


def _select_completion_log_fn(result: AuthCycleResult) -> Callable[..., None]:
    if result.failure_code in _ERROR_FAILURE_CODES or result.signout_outcome in (
        Execution.SIGNOUT_FAILED,
        Execution.SIGNOUT_UNCONFIRMED,
    ):
        return logger.error
    if result.overall_outcome == Execution.OUTCOME_SUCCESSFUL:
        return logger.info
    return logger.warning


def _advance_schedule_to_following_month(
    schedule: Schedule,
    *,
    after_period: str,
    last_successful_at: datetime | None = None,
) -> None:
    next_slot = calculate_following_month_run(
        preferred_day=schedule.preferred_day,
        time_zone=schedule.time_zone,
        after_local_period=after_period,
        local_time=DEFAULT_SCHEDULE_LOCAL_TIME
        if schedule.calendar_id
        else LEGACY_LOCAL_TIME,
    )
    schedule.last_attempted_local_period = after_period
    schedule.effective_local_period = next_slot.effective_local_period
    schedule.next_due_at = next_slot.utc_datetime
    schedule.schedule_revision += 1
    update_fields = [
        "last_attempted_local_period",
        "effective_local_period",
        "next_due_at",
        "schedule_revision",
        "updated_at",
    ]
    if last_successful_at is not None:
        schedule.last_successful_scheduled_run_at = last_successful_at
        update_fields.append("last_successful_scheduled_run_at")
    schedule.save(update_fields=update_fields)


def reconcile_stale_executions(
    *,
    now_utc: datetime | None = None,
    max_age_seconds: int = 900,
    link_id: uuid.UUID | None = None,
) -> int:
    """Reconcile stale running executions past max_age_seconds without replaying sign-in."""
    _validate_max_age_seconds(max_age_seconds, name="max_age_seconds")
    effective_now = _resolve_now_utc(now_utc)
    cutoff = effective_now - timedelta(seconds=max_age_seconds)

    candidate_qs = Execution.objects.filter(
        status=Execution.STATUS_RUNNING,
        claimed_at__lte=cutoff,
    )
    # Queued owner work shares this reconciler with the monthly worker.
    if settings.HOSTED_MANUAL_STAGE:
        candidate_qs = candidate_qs.filter(kind=Execution.KIND_MANUAL_TEST)
    if link_id is not None:
        candidate_qs = candidate_qs.filter(link_id=link_id)

    candidates = list(
        candidate_qs.order_by("claimed_at", "id").values_list("id", "link_id")
    )
    reconciled_records: list[tuple[int, uuid.UUID, uuid.UUID, str, int, str]] = []

    for cand_exec_id, cand_link_id in candidates:
        reconciled_info: tuple[int, uuid.UUID, uuid.UUID, str, int, str] | None = None
        with transaction.atomic():
            # Lock MegaLink -> Schedule -> Execution before enqueueing a Notice.
            link = (
                MegaLink.objects.select_for_update(skip_locked=True)
                .filter(pk=cand_link_id)
                .first()
            )
            if link is None:
                continue

            schedule = (
                Schedule.objects.select_for_update(skip_locked=True)
                .filter(link=link)
                .first()
            )

            execution = (
                candidate_qs.select_for_update(skip_locked=True)
                .filter(pk=cand_exec_id, link=link)
                .first()
            )
            if execution is None:
                continue

            execution.status = Execution.STATUS_COMPLETED
            execution.signin_outcome = Execution.SIGNIN_UNKNOWN
            execution.signout_outcome = Execution.SIGNOUT_UNCONFIRMED
            execution.overall_outcome = Execution.OUTCOME_UNCONFIRMED
            execution.failure_code = "worker_interrupted"
            execution.stale_credential_result = (
                link.current_credential_version != execution.credential_version
            )
            execution.finished_at = effective_now
            execution.save(
                update_fields=[
                    "status",
                    "signin_outcome",
                    "signout_outcome",
                    "overall_outcome",
                    "failure_code",
                    "stale_credential_result",
                    "finished_at",
                ]
            )

            should_pause = execution.kind == Execution.KIND_SCHEDULED or (
                not execution.stale_credential_result
                and _has_enabled_schedule(link, schedule)
            )
            if should_pause:
                if link.automation_state != MegaLink.AUTOMATION_PAUSED:
                    link.automation_state = MegaLink.AUTOMATION_PAUSED
                    link.save(update_fields=["automation_state", "updated_at"])

                suspend_schedule_for_locked_link(link, reason="worker_interrupted")
            enqueue_scheduled_notice(execution)
            if execution.kind == Execution.KIND_MANUAL_TEST:
                changed()
            reconciled_info = (
                link.owner_id,
                link.pk,
                execution.pk,
                execution.kind,
                execution.credential_version,
                execution.effective_local_period,
            )

        if reconciled_info is not None:
            reconciled_records.append(reconciled_info)
            (
                owner_id,
                rec_link_id,
                exec_id,
                kind,
                cred_version,
                effective_period,
            ) = reconciled_info
            event_name = (
                "mega_manual_test_reconciled"
                if kind == Execution.KIND_MANUAL_TEST
                else "mega_scheduled_run_reconciled"
            )
            logger.error(
                "event=%s owner_id=%s link_id=%s execution_id=%s "
                "kind=%s credential_version=%s effective_local_period=%s overall_outcome=%s "
                "failure_code=%s",
                event_name,
                owner_id,
                rec_link_id,
                exec_id,
                kind,
                cred_version,
                effective_period or "none",
                Execution.OUTCOME_UNCONFIRMED,
                "worker_interrupted",
            )

    return len(reconciled_records)


def reconcile_overdue_schedules(
    *,
    legacy: bool = False,
    now_utc: datetime | None = None,
    link_id: uuid.UUID | None = None,
) -> int:
    """Record missed executions for elapsed scheduled local days and advance to next month."""
    require_monthly_automation()
    effective_now = _resolve_now_utc(now_utc)
    candidate_qs = Schedule.objects.filter(
        calendar__isnull=legacy,
        is_enabled=True,
        next_due_at__lte=effective_now,
        link__automation_state=MegaLink.AUTOMATION_SCHEDULED,
    )
    if link_id is not None:
        candidate_qs = candidate_qs.filter(link_id=link_id)

    candidates = list(
        candidate_qs.order_by("next_due_at", "id").values_list("id", "link_id")
    )
    total_missed = 0

    for cand_schedule_id, cand_link_id in candidates:
        missed_events: list[Execution] = []
        with transaction.atomic():
            # Create all executions before enqueueing their Notices.
            link = (
                MegaLink.objects.select_for_update(skip_locked=True)
                .filter(pk=cand_link_id)
                .first()
            )
            if link is None:
                continue

            schedule = (
                Schedule.objects.select_for_update(skip_locked=True)
                .filter(pk=cand_schedule_id, link=link)
                .first()
            )
            if schedule is None:
                continue

            expire_locked_requests(link, now_utc)
            effective_now = _resolve_now_utc(now_utc)
            if (
                not _is_link_eligible_and_verified(link)
                or link.automation_state != MegaLink.AUTOMATION_SCHEDULED
                or not schedule.is_enabled
                or schedule.next_due_at is None
                or not schedule.effective_local_period
                or _has_active_operations(link)
            ):
                continue

            for _ in range(_MAX_MISSED_PERIODS_PER_RUN):
                if (
                    not schedule.is_enabled
                    or schedule.next_due_at is None
                    or not schedule.effective_local_period
                    or not is_scheduled_day_elapsed(
                        due_at_utc=schedule.next_due_at,
                        time_zone=schedule.time_zone,
                        now_utc=effective_now,
                    )
                ):
                    break

                period = schedule.effective_local_period
                revision = schedule.schedule_revision
                existing_exec = Execution.objects.filter(
                    link=link,
                    kind=Execution.KIND_SCHEDULED,
                    effective_local_period=period,
                ).first()
                if existing_exec is None:
                    missed_exec = Execution.objects.create(
                        link=link,
                        kind=Execution.KIND_SCHEDULED,
                        effective_local_period=period,
                        due_at=schedule.next_due_at,
                        credential_version=link.current_credential_version,
                        schedule_revision=revision,
                        status=Execution.STATUS_COMPLETED,
                        signin_outcome=Execution.SIGNIN_NOT_ATTEMPTED,
                        signout_outcome=Execution.SIGNOUT_NOT_ATTEMPTED,
                        overall_outcome=Execution.OUTCOME_MISSED,
                        failure_code="scheduled_day_elapsed",
                        finished_at=effective_now,
                    )
                    missed_events.append(missed_exec)

                _advance_schedule_to_following_month(schedule, after_period=period)

            for event in missed_events:
                enqueue_scheduled_notice(event)

        for event in missed_events:
            logger.warning(
                "event=mega_scheduled_run_missed owner_id=%s link_id=%s execution_id=%s "
                "credential_version=%s effective_local_period=%s schedule_revision=%s "
                "failure_code=%s",
                link.owner_id,
                cand_link_id,
                event.pk,
                event.credential_version,
                event.effective_local_period,
                event.schedule_revision,
                "scheduled_day_elapsed",
            )
        total_missed += len(missed_events)

    return total_missed


def _claim_next_due_schedule(
    *,
    effective_now: datetime | None,
    link_id: uuid.UUID | None,
    batch: batches.MonthlyBatch | None = None,
    before_claim: Callable[[], None] | None = None,
) -> _ClaimedScheduledRun | None:
    require_monthly_automation()
    fixed = effective_now
    effective_now = _resolve_now_utc(fixed)
    skipped_schedule_ids: set[uuid.UUID] = set()

    while True:
        candidate_qs = Schedule.objects.filter(
            calendar__isnull=False,
            is_enabled=True,
            next_due_at__lte=effective_now,
            link__automation_state=MegaLink.AUTOMATION_SCHEDULED,
        )
        if link_id is not None:
            candidate_qs = candidate_qs.filter(link_id=link_id)
        if batch is not None:
            candidate_qs = candidate_qs.filter(
                effective_local_period=batch.period,
                link_id__in=batch.items.filter(disposition="").values("link_id"),
            )
        if skipped_schedule_ids:
            candidate_qs = candidate_qs.exclude(pk__in=skipped_schedule_ids)

        candidates = list(
            candidate_qs.order_by("next_due_at", "id").values_list("id", "link_id")[
                :_CLAIM_BATCH_SIZE
            ]
        )
        if not candidates:
            return None

        advanced_existing = False
        for cand_schedule_id, cand_link_id in candidates:
            claimed: _ClaimedScheduledRun | None = None

            with transaction.atomic():
                # Strict global lock ordering: MegaLink -> Schedule -> Execution.
                link = (
                    MegaLink.objects.select_for_update(skip_locked=True)
                    .filter(pk=cand_link_id)
                    .first()
                )
                if link is None:
                    skipped_schedule_ids.add(cand_schedule_id)
                    continue

                schedule = (
                    Schedule.objects.select_for_update(skip_locked=True)
                    .filter(pk=cand_schedule_id, link=link)
                    .first()
                )
                if schedule is None:
                    skipped_schedule_ids.add(cand_schedule_id)
                    continue

                expire_locked_requests(link, fixed)
                effective_now = _resolve_now_utc(fixed)
                if (
                    not _is_link_eligible_and_verified(link)
                    or link.automation_state != MegaLink.AUTOMATION_SCHEDULED
                    or not schedule.is_enabled
                    or schedule.next_due_at is None
                    or not schedule.effective_local_period
                    or not is_due_within_planned_local_day(
                        due_at_utc=schedule.next_due_at,
                        time_zone=schedule.time_zone,
                        now_utc=effective_now,
                    )
                    or _has_active_operations(link)
                ):
                    skipped_schedule_ids.add(cand_schedule_id)
                    continue

                if Execution.objects.filter(
                    link=link,
                    kind=Execution.KIND_SCHEDULED,
                    effective_local_period=schedule.effective_local_period,
                ).exists():
                    _advance_schedule_to_following_month(
                        schedule,
                        after_period=schedule.effective_local_period,
                    )
                    advanced_existing = True
                    continue

                cred = MegaCredential.objects.filter(link=link).first()
                if (
                    cred is None
                    or cred.credential_version != link.current_credential_version
                ):
                    skipped_schedule_ids.add(cand_schedule_id)
                    continue

                if before_claim:
                    before_claim()
                claim_token = uuid.uuid4()
                claimed_period = schedule.effective_local_period
                claimed_due_at = schedule.next_due_at
                claimed_revision = schedule.schedule_revision
                execution = Execution.objects.create(
                    link=link,
                    kind=Execution.KIND_SCHEDULED,
                    effective_local_period=claimed_period,
                    due_at=claimed_due_at,
                    credential_version=link.current_credential_version,
                    schedule_revision=claimed_revision,
                    status=Execution.STATUS_RUNNING,
                    claim_token=claim_token,
                    claimed_at=effective_now,
                )
                schedule.last_attempted_local_period = claimed_period
                schedule.save(
                    update_fields=["last_attempted_local_period", "updated_at"]
                )

                link.automation_state = MegaLink.AUTOMATION_IN_PROGRESS
                link.save(update_fields=["automation_state", "updated_at"])

                claimed = _ClaimedScheduledRun(
                    execution_id=execution.pk,
                    claim_token=claim_token,
                    owner_id=link.owner_id,
                    link_id=link.pk,
                    normalized_identifier=link.normalized_identifier,
                    credential_version=execution.credential_version,
                    key_version=cred.key_version,
                    ciphertext=bytes(cred.ciphertext),
                    effective_local_period=claimed_period,
                    due_at=claimed_due_at,
                    schedule_revision=claimed_revision,
                )

            if claimed is not None:
                return claimed

        if not advanced_existing and len(candidates) < _CLAIM_BATCH_SIZE:
            return None


def _revalidate_before_signin(claimed: _ClaimedScheduledRun) -> str | None:
    link = (
        MegaLink.objects.select_related("schedule").filter(pk=claimed.link_id).first()
    )
    if link is None:
        return "link_removed"
    if not Execution.objects.filter(
        pk=claimed.execution_id,
        link=link,
        claim_token=claimed.claim_token,
        status=Execution.STATUS_RUNNING,
    ).exists():
        return "claim_lost"
    if link.current_credential_version != claimed.credential_version:
        return "credentials_superseded"
    if link.eligibility_confirmed_at is None:
        return "eligibility_missing"
    if (
        link.verification_state != MegaLink.VERIFICATION_VERIFIED
        or link.verified_at is None
        or link.verified_credential_version != link.current_credential_version
    ):
        return "verification_required"
    schedule = getattr(link, "schedule", None)
    if (
        schedule is None
        or not schedule.is_enabled
        or link.automation_state != MegaLink.AUTOMATION_IN_PROGRESS
    ):
        return "schedule_disabled"
    if (
        schedule.schedule_revision != claimed.schedule_revision
        or not schedule.calendar_id
        or schedule.next_due_at != claimed.due_at
    ):
        return "schedule_changed"
    return None


def _apply_scheduled_outcome_transitions(
    *,
    link: MegaLink,
    schedule: Schedule | None,
    claimed: _ClaimedScheduledRun,
    result: AuthCycleResult,
    persist_now: datetime,
) -> None:
    if result.cancelled:
        if (
            link.automation_state == MegaLink.AUTOMATION_IN_PROGRESS
            and schedule is not None
            and schedule.is_enabled
            and _is_link_eligible_and_verified(link)
        ):
            link.automation_state = MegaLink.AUTOMATION_SCHEDULED
            link.save(update_fields=["automation_state", "updated_at"])
        return

    if result.overall_outcome == Execution.OUTCOME_SUCCESSFUL:
        if (
            link.automation_state == MegaLink.AUTOMATION_IN_PROGRESS
            and schedule is not None
            and schedule.is_enabled
            and _is_link_eligible_and_verified(link)
        ):
            if schedule.effective_local_period == claimed.effective_local_period:
                _advance_schedule_to_following_month(
                    schedule,
                    after_period=claimed.effective_local_period,
                    last_successful_at=persist_now,
                )
            else:
                schedule.last_successful_scheduled_run_at = persist_now
                schedule.save(
                    update_fields=[
                        "last_successful_scheduled_run_at",
                        "updated_at",
                    ]
                )
            link.automation_state = MegaLink.AUTOMATION_SCHEDULED
            link.save(update_fields=["automation_state", "updated_at"])
        return

    if result.signin_outcome == Execution.SIGNIN_AUTH_REQUIRED:
        link.verification_state = MegaLink.VERIFICATION_AUTH_REQUIRED
        link.verified_at = None
        link.verified_credential_version = None
        link.automation_state = MegaLink.AUTOMATION_PAUSED
        link.save(
            update_fields=[
                "verification_state",
                "verified_at",
                "verified_credential_version",
                "automation_state",
                "updated_at",
            ]
        )
        suspend_schedule_for_locked_link(link, reason="mfa_required")
        return

    if result.failure_code in _RESET_TO_PENDING_FAILURE_CODES:
        link.verification_state = MegaLink.VERIFICATION_PENDING
        link.verified_at = None
        link.verified_credential_version = None
        link.automation_state = MegaLink.AUTOMATION_PAUSED
        link.save(
            update_fields=[
                "verification_state",
                "verified_at",
                "verified_credential_version",
                "automation_state",
                "updated_at",
            ]
        )
        suspend_schedule_for_locked_link(link, reason=result.failure_code)
        return

    if result.signout_outcome in (
        Execution.SIGNOUT_FAILED,
        Execution.SIGNOUT_UNCONFIRMED,
    ):
        if link.automation_state != MegaLink.AUTOMATION_PAUSED:
            link.automation_state = MegaLink.AUTOMATION_PAUSED
            link.save(update_fields=["automation_state", "updated_at"])
        suspend_schedule_for_locked_link(
            link, reason=result.failure_code or "signout_unconfirmed"
        )
        return

    # Transient provider/network/unknown error with no opened session:
    # leave verification_state and last_successful_scheduled_run_at unchanged,
    # advance to next monthly slot if not already edited mid-flight.
    if (
        link.automation_state == MegaLink.AUTOMATION_IN_PROGRESS
        and schedule is not None
        and schedule.is_enabled
        and _is_link_eligible_and_verified(link)
    ):
        if schedule.effective_local_period == claimed.effective_local_period:
            _advance_schedule_to_following_month(
                schedule,
                after_period=claimed.effective_local_period,
            )
        link.automation_state = MegaLink.AUTOMATION_SCHEDULED
        link.save(update_fields=["automation_state", "updated_at"])


def _persist_scheduled_result(
    claimed: _ClaimedScheduledRun,
    result: AuthCycleResult,
    *,
    persist_now: datetime,
) -> dict[str, str] | None:
    link_removed = False
    persisted = False
    is_stale = False

    with transaction.atomic():
        # Lock MegaLink -> Schedule -> Execution before enqueueing a Notice.
        link = MegaLink.objects.select_for_update().filter(pk=claimed.link_id).first()
        if link is None:
            link_removed = True
        else:
            schedule = Schedule.objects.select_for_update().filter(link=link).first()
            execution = (
                Execution.objects.select_for_update()
                .filter(
                    pk=claimed.execution_id,
                    link=link,
                    claim_token=claimed.claim_token,
                    status=Execution.STATUS_RUNNING,
                )
                .first()
            )
            if execution is not None:
                is_stale = (
                    link.current_credential_version != execution.credential_version
                )
                _save_execution_result_fields(
                    execution,
                    result=result,
                    is_stale=is_stale,
                    persist_now=persist_now,
                )
                persisted = True

                if not is_stale:
                    record_confirmed_signin(link, result)
                    _apply_scheduled_outcome_transitions(
                        link=link,
                        schedule=schedule,
                        claimed=claimed,
                        result=result,
                        persist_now=persist_now,
                    )
                enqueue_scheduled_notice(execution)

    if link_removed:
        log_fn = (
            logger.error
            if result.signout_outcome
            in (Execution.SIGNOUT_FAILED, Execution.SIGNOUT_UNCONFIRMED)
            else logger.info
        )
        log_fn(
            "event=mega_scheduled_run_link_removed owner_id=%s link_id=%s execution_id=%s "
            "credential_version=%s effective_local_period=%s signin_outcome=%s "
            "signout_outcome=%s overall_outcome=%s failure_code=%s",
            claimed.owner_id,
            claimed.link_id,
            claimed.execution_id,
            claimed.credential_version,
            claimed.effective_local_period,
            result.signin_outcome,
            result.signout_outcome,
            result.overall_outcome,
            result.failure_code,
        )
        return {
            "execution_id": str(claimed.execution_id),
            "link_id": str(claimed.link_id),
            "effective_local_period": claimed.effective_local_period,
            "signin_outcome": result.signin_outcome,
            "signout_outcome": result.signout_outcome,
            "overall_outcome": result.overall_outcome,
            "failure_code": result.failure_code,
            "stale_credential_result": "false",
            "link_removed": "true",
        }

    if not persisted:
        logger.warning(
            "event=mega_scheduled_run_claim_lost owner_id=%s link_id=%s execution_id=%s "
            "credential_version=%s effective_local_period=%s signin_outcome=%s signout_outcome=%s",
            claimed.owner_id,
            claimed.link_id,
            claimed.execution_id,
            claimed.credential_version,
            claimed.effective_local_period,
            result.signin_outcome,
            result.signout_outcome,
        )
        return None

    if result.cancelled:
        logger.info(
            "event=mega_scheduled_run_cancelled owner_id=%s link_id=%s execution_id=%s "
            "credential_version=%s effective_local_period=%s reason=%s stale=%s",
            claimed.owner_id,
            claimed.link_id,
            claimed.execution_id,
            claimed.credential_version,
            claimed.effective_local_period,
            result.failure_code,
            str(is_stale).lower(),
        )
    else:
        log_fn = _select_completion_log_fn(result)

        log_fn(
            "event=mega_scheduled_run_completed owner_id=%s link_id=%s execution_id=%s "
            "credential_version=%s effective_local_period=%s signin_outcome=%s "
            "signout_outcome=%s overall_outcome=%s failure_code=%s stale=%s",
            claimed.owner_id,
            claimed.link_id,
            claimed.execution_id,
            claimed.credential_version,
            claimed.effective_local_period,
            result.signin_outcome,
            result.signout_outcome,
            result.overall_outcome,
            result.failure_code,
            str(is_stale).lower(),
        )

    return {
        "execution_id": str(claimed.execution_id),
        "link_id": str(claimed.link_id),
        "effective_local_period": claimed.effective_local_period,
        "signin_outcome": result.signin_outcome,
        "signout_outcome": result.signout_outcome,
        "overall_outcome": result.overall_outcome,
        "failure_code": result.failure_code,
        "stale_credential_result": str(is_stale).lower(),
    }


def _make_pre_signin_check(
    claimed: _ClaimedScheduledRun,
    fixed: datetime | None,
) -> Callable[[], str | None]:
    def _check() -> str | None:
        reason = _revalidate_before_signin(claimed)
        if reason:
            return reason
        if not is_due_within_planned_local_day(
            due_at_utc=claimed.due_at,
            time_zone=SHARED_ZONE,
            now_utc=_resolve_now_utc(fixed),
        ):
            return "scheduled_day_elapsed"
        return None

    return _check


def process_scheduled_mega_runs(
    *,
    private_key_b64: str,
    adapter: MegaProviderAdapter | None = None,
    link_id: uuid.UUID | None = None,
    now_utc: datetime | None = None,
    reconcile_stale_seconds: int = 900,
    before_claim: Callable[[], None] | None = None,
) -> ScheduledWorkerSummary:
    """Reconcile stale/missed schedules and execute due simulated monthly runs."""
    require_monthly_automation()
    _ensure_simulated_scheduling_worker_only()
    validate_private_key_config(private_key_b64)
    _validate_max_age_seconds(reconcile_stale_seconds, name="reconcile_stale_seconds")
    with advisory_turn(batches.SCHEDULED_LOCK) as acquired:
        if not acquired:
            return {
                "reconciled_stale": 0,
                "missed": 0,
                "processed": 0,
                "cancelled": 0,
                "outcomes": [],
            }
        return _run_serial_pass(
            private_key_b64,
            adapter,
            link_id,
            now_utc,
            reconcile_stale_seconds,
            before_claim,
        )


def _run_serial_pass(
    private_key_b64: str,
    adapter: MegaProviderAdapter | None,
    link_id: uuid.UUID | None,
    now_utc: datetime | None,
    reconcile_stale_seconds: int,
    before_claim: Callable[[], None] | None,
) -> ScheduledWorkerSummary:
    effective_now = _resolve_now_utc(now_utc)
    resolved_adapter = get_mega_provider_adapter() if adapter is None else adapter

    reconciled_stale = reconcile_stale_executions(
        now_utc=effective_now,
        max_age_seconds=reconcile_stale_seconds,
        link_id=link_id,
    )
    missed = reconcile_overdue_schedules(
        now_utc=now_utc,
        link_id=link_id,
    )

    outcomes: list[dict[str, str]] = []
    processed = 0
    cancelled = 0

    batch = batches.start_batch(effective_now, link_id)
    session = connection.connection
    while batch is not None and not batch.completed_at:
        if connection.connection is not session:
            raise RuntimeError("Worker lost its database session.")
        if Execution.objects.filter(
            kind=Execution.KIND_SCHEDULED, status=Execution.STATUS_RUNNING
        ).exists():
            break
        claim_time = _resolve_now_utc(now_utc)
        if is_scheduled_day_elapsed(
            due_at_utc=effective_now, time_zone=SHARED_ZONE, now_utc=claim_time
        ):
            missed += reconcile_overdue_schedules(now_utc=now_utc, link_id=link_id)
            break
        claimed = _claim_next_due_schedule(
            effective_now=now_utc,
            batch=batch,
            link_id=link_id,
            before_claim=before_claim,
        )
        if claimed is None:
            break

        result = run_credential_auth_cycle(
            ciphertext=claimed.ciphertext,
            private_key_b64=private_key_b64,
            expected_owner_id=claimed.owner_id,
            expected_link_id=claimed.link_id,
            expected_credential_version=claimed.credential_version,
            expected_key_version=claimed.key_version,
            expected_account_identifier=claimed.normalized_identifier,
            adapter=resolved_adapter,
            pre_signin_check=_make_pre_signin_check(claimed, now_utc),
            now_utc=effective_now if now_utc is not None else None,
        )
        persist_now = effective_now if now_utc is not None else timezone.now()
        if result.cancelled and result.failure_code == "scheduled_day_elapsed":
            result = AuthCycleResult(
                signin_outcome=Execution.SIGNIN_NOT_ATTEMPTED,
                signout_outcome=Execution.SIGNOUT_NOT_ATTEMPTED,
                overall_outcome=Execution.OUTCOME_MISSED,
                failure_code="scheduled_day_elapsed",
            )
        outcome_record = _persist_scheduled_result(
            claimed,
            result,
            persist_now=persist_now,
        )
        if outcome_record is not None:
            if result.overall_outcome == Execution.OUTCOME_MISSED:
                missed += 1
                continue
            outcomes.append(outcome_record)
            if result.cancelled:
                cancelled += 1
            else:
                processed += 1

    if link_id is None:
        batches.finish_batches(_resolve_now_utc(now_utc))
    return {
        "reconciled_stale": reconciled_stale,
        "missed": missed,
        "processed": processed,
        "cancelled": cancelled,
        "outcomes": outcomes,
    }


def _expire_manual_test(
    execution: Execution, now: datetime, outcomes: list[dict[str, str]]
) -> bool:
    if not expire_locked_request(execution, now):
        return False
    changed()
    outcomes.append(
        {
            "execution_id": str(execution.pk),
            "link_id": str(execution.link_id),
            "signin_outcome": execution.signin_outcome,
            "signout_outcome": execution.signout_outcome,
            "overall_outcome": execution.overall_outcome,
            "failure_code": execution.failure_code,
            "stale_credential_result": "false",
        }
    )
    return True


def _claim_next_queued_manual_test(
    *,
    now_utc: datetime | None,
    link_id: uuid.UUID | None,
    outcomes: list[dict[str, str]],
    before_claim: Callable[[], None] | None = None,
) -> tuple[_ClaimedManualTest | None, int]:
    skipped_execution_ids: set[uuid.UUID] = set()
    cancelled_count = 0

    while True:
        candidate_qs = Execution.objects.filter(
            UNCLAIMED,
            kind=Execution.KIND_MANUAL_TEST,
        )
        if link_id is not None:
            candidate_qs = candidate_qs.filter(link_id=link_id)
        if skipped_execution_ids:
            candidate_qs = candidate_qs.exclude(pk__in=skipped_execution_ids)

        candidates = list(
            candidate_qs.order_by("created_at", "id").values_list("id", "link_id")[
                :_CLAIM_BATCH_SIZE
            ]
        )
        if not candidates:
            return None, cancelled_count

        any_cancelled = False
        for cand_exec_id, cand_link_id in candidates:
            claimed: _ClaimedManualTest | None = None
            cancelled_info: tuple[int, uuid.UUID, uuid.UUID, int, str, bool] | None = (
                None
            )

            with transaction.atomic():
                # Strict global lock ordering:
                # MegaLink -> Schedule -> Execution -> MegaVerificationAttempt.
                link = (
                    MegaLink.objects.select_for_update(skip_locked=True)
                    .filter(pk=cand_link_id)
                    .first()
                )
                if link is None:
                    skipped_execution_ids.add(cand_exec_id)
                    continue

                Schedule.objects.select_for_update(skip_locked=True).filter(
                    link=link
                ).first()

                execution = (
                    Execution.objects.select_for_update(skip_locked=True)
                    .filter(
                        UNCLAIMED,
                        pk=cand_exec_id,
                        link=link,
                        kind=Execution.KIND_MANUAL_TEST,
                    )
                    .first()
                )
                if execution is None:
                    skipped_execution_ids.add(cand_exec_id)
                    continue

                effective_now = _resolve_now_utc(now_utc)
                if _expire_manual_test(execution, effective_now, outcomes):
                    cancelled_count += 1
                    continue

                has_running_execution = Execution.objects.filter(
                    link=link,
                    status=Execution.STATUS_RUNNING,
                ).exists()
                has_active_verification = (
                    MegaVerificationAttempt.objects.select_for_update(skip_locked=True)
                    .filter(
                        link=link,
                        status__in=[
                            MegaVerificationAttempt.STATUS_QUEUED,
                            MegaVerificationAttempt.STATUS_RUNNING,
                        ],
                    )
                    .first()
                    is not None
                )
                if (
                    link.automation_state == MegaLink.AUTOMATION_IN_PROGRESS
                    or has_running_execution
                    or has_active_verification
                ):
                    skipped_execution_ids.add(cand_exec_id)
                    continue

                cancel_reason: str | None = None
                if execution.credential_version != link.current_credential_version:
                    cancel_reason = "credentials_superseded"
                elif link.eligibility_confirmed_at is None:
                    cancel_reason = "eligibility_missing"
                elif not _is_link_eligible_and_verified(link):
                    cancel_reason = "verification_required"

                if cancel_reason is not None:
                    is_stale = (
                        link.current_credential_version != execution.credential_version
                    )
                    execution.status = Execution.STATUS_CANCELLED
                    execution.overall_outcome = Execution.OUTCOME_CANCELLED
                    execution.failure_code = cancel_reason
                    execution.stale_credential_result = is_stale
                    execution.finished_at = effective_now
                    execution.save(
                        update_fields=[
                            "status",
                            "overall_outcome",
                            "failure_code",
                            "stale_credential_result",
                            "finished_at",
                        ]
                    )
                    cancelled_info = (
                        link.owner_id,
                        link.pk,
                        execution.pk,
                        execution.credential_version,
                        cancel_reason,
                        is_stale,
                    )
                else:
                    cred = MegaCredential.objects.filter(link=link).first()
                    if (
                        cred is None
                        or cred.credential_version != execution.credential_version
                    ):
                        skipped_execution_ids.add(cand_exec_id)
                        continue

                    if before_claim:
                        before_claim()
                    effective_now = _resolve_now_utc(now_utc)
                    if _expire_manual_test(execution, effective_now, outcomes):
                        cancelled_count += 1
                        continue
                    claim_token = uuid.uuid4()
                    execution.status = Execution.STATUS_RUNNING
                    execution.claim_token = claim_token
                    execution.claimed_at = effective_now
                    execution.save(
                        update_fields=["status", "claim_token", "claimed_at"]
                    )
                    claimed = _ClaimedManualTest(
                        execution_id=execution.pk,
                        claim_token=claim_token,
                        owner_id=link.owner_id,
                        link_id=link.pk,
                        normalized_identifier=link.normalized_identifier,
                        credential_version=execution.credential_version,
                        key_version=cred.key_version,
                        ciphertext=bytes(cred.ciphertext),
                    )

            if cancelled_info is not None:
                any_cancelled = True
                cancelled_count += 1
                (
                    c_owner_id,
                    c_link_id,
                    c_exec_id,
                    c_cred_version,
                    c_reason,
                    c_is_stale,
                ) = cancelled_info
                logger.info(
                    "event=mega_manual_test_cancelled owner_id=%s link_id=%s execution_id=%s "
                    "credential_version=%s reason=%s stale=%s",
                    c_owner_id,
                    c_link_id,
                    c_exec_id,
                    c_cred_version,
                    c_reason,
                    str(c_is_stale).lower(),
                )
                outcomes.append(
                    {
                        "execution_id": str(c_exec_id),
                        "link_id": str(c_link_id),
                        "signin_outcome": Execution.SIGNIN_NOT_ATTEMPTED,
                        "signout_outcome": Execution.SIGNOUT_NOT_ATTEMPTED,
                        "overall_outcome": Execution.OUTCOME_CANCELLED,
                        "failure_code": c_reason,
                        "stale_credential_result": str(c_is_stale).lower(),
                    }
                )
                continue

            if claimed is not None:
                return claimed, cancelled_count

        if not any_cancelled and len(candidates) < _CLAIM_BATCH_SIZE:
            return None, cancelled_count


def _revalidate_manual_before_signin(claimed: _ClaimedManualTest) -> str | None:
    link = MegaLink.objects.filter(pk=claimed.link_id).first()
    if link is None:
        return "link_removed"
    if not Execution.objects.filter(
        pk=claimed.execution_id,
        link=link,
        claim_token=claimed.claim_token,
        status=Execution.STATUS_RUNNING,
    ).exists():
        return "claim_lost"
    if link.current_credential_version != claimed.credential_version:
        return "credentials_superseded"
    if link.eligibility_confirmed_at is None:
        return "eligibility_missing"
    if not _is_link_eligible_and_verified(link):
        return "verification_required"
    return None


def _reset_verification_and_pause_if_scheduled(
    link: MegaLink,
    schedule: Schedule | None,
    *,
    verification_state: str,
    reason: str,
) -> None:
    link.verification_state = verification_state
    link.verified_at = None
    link.verified_credential_version = None
    update_fields = [
        "verification_state",
        "verified_at",
        "verified_credential_version",
        "updated_at",
    ]
    if _has_enabled_schedule(link, schedule):
        link.automation_state = MegaLink.AUTOMATION_PAUSED
        update_fields.append("automation_state")
        link.save(update_fields=update_fields)
        suspend_schedule_for_locked_link(link, reason=reason)
    else:
        link.save(update_fields=update_fields)


def _apply_manual_test_outcome_transitions(
    *,
    link: MegaLink,
    schedule: Schedule | None,
    result: AuthCycleResult,
) -> None:
    if result.cancelled or result.overall_outcome == Execution.OUTCOME_SUCCESSFUL:
        return

    if result.signin_outcome == Execution.SIGNIN_AUTH_REQUIRED:
        _reset_verification_and_pause_if_scheduled(
            link,
            schedule,
            verification_state=MegaLink.VERIFICATION_AUTH_REQUIRED,
            reason="mfa_required",
        )
        return

    if result.failure_code in _RESET_TO_PENDING_FAILURE_CODES:
        _reset_verification_and_pause_if_scheduled(
            link,
            schedule,
            verification_state=MegaLink.VERIFICATION_PENDING,
            reason=result.failure_code,
        )
        return

    if result.signout_outcome in (
        Execution.SIGNOUT_FAILED,
        Execution.SIGNOUT_UNCONFIRMED,
    ):
        if _has_enabled_schedule(link, schedule):
            link.automation_state = MegaLink.AUTOMATION_PAUSED
            link.save(update_fields=["automation_state", "updated_at"])
            suspend_schedule_for_locked_link(
                link, reason=result.failure_code or "signout_unconfirmed"
            )
        return


def _persist_manual_test_result(
    claimed: _ClaimedManualTest,
    result: AuthCycleResult,
    *,
    persist_now: datetime,
) -> dict[str, str] | None:
    link_removed = False
    persisted = False
    is_stale = False

    with transaction.atomic():
        # Strict global lock ordering: MegaLink -> Schedule -> Execution.
        link = MegaLink.objects.select_for_update().filter(pk=claimed.link_id).first()
        if link is None:
            link_removed = True
        else:
            schedule = Schedule.objects.select_for_update().filter(link=link).first()
            execution = (
                Execution.objects.select_for_update()
                .filter(
                    pk=claimed.execution_id,
                    link=link,
                    claim_token=claimed.claim_token,
                    status=Execution.STATUS_RUNNING,
                )
                .first()
            )
            if execution is not None:
                is_stale = (
                    link.current_credential_version != execution.credential_version
                )
                _save_execution_result_fields(
                    execution,
                    result=result,
                    is_stale=is_stale,
                    persist_now=persist_now,
                )
                persisted = True

                if not is_stale:
                    record_confirmed_signin(link, result)
                    _apply_manual_test_outcome_transitions(
                        link=link,
                        schedule=schedule,
                        result=result,
                    )
                changed()

    if link_removed:
        log_fn = (
            logger.error
            if result.signout_outcome
            in (Execution.SIGNOUT_FAILED, Execution.SIGNOUT_UNCONFIRMED)
            else logger.info
        )
        log_fn(
            "event=mega_manual_test_link_removed owner_id=%s link_id=%s execution_id=%s "
            "credential_version=%s signin_outcome=%s signout_outcome=%s "
            "overall_outcome=%s failure_code=%s",
            claimed.owner_id,
            claimed.link_id,
            claimed.execution_id,
            claimed.credential_version,
            result.signin_outcome,
            result.signout_outcome,
            result.overall_outcome,
            result.failure_code,
        )
        return {
            "execution_id": str(claimed.execution_id),
            "link_id": str(claimed.link_id),
            "signin_outcome": result.signin_outcome,
            "signout_outcome": result.signout_outcome,
            "overall_outcome": result.overall_outcome,
            "failure_code": result.failure_code,
            "stale_credential_result": "false",
            "link_removed": "true",
        }

    if not persisted:
        logger.warning(
            "event=mega_manual_test_claim_lost owner_id=%s link_id=%s execution_id=%s "
            "credential_version=%s signin_outcome=%s signout_outcome=%s",
            claimed.owner_id,
            claimed.link_id,
            claimed.execution_id,
            claimed.credential_version,
            result.signin_outcome,
            result.signout_outcome,
        )
        return None

    if result.cancelled:
        logger.info(
            "event=mega_manual_test_cancelled owner_id=%s link_id=%s execution_id=%s "
            "credential_version=%s reason=%s stale=%s",
            claimed.owner_id,
            claimed.link_id,
            claimed.execution_id,
            claimed.credential_version,
            result.failure_code,
            str(is_stale).lower(),
        )
    else:
        log_fn = _select_completion_log_fn(result)
        log_fn(
            "event=mega_manual_test_completed owner_id=%s link_id=%s execution_id=%s "
            "credential_version=%s signin_outcome=%s signout_outcome=%s "
            "overall_outcome=%s failure_code=%s stale=%s",
            claimed.owner_id,
            claimed.link_id,
            claimed.execution_id,
            claimed.credential_version,
            result.signin_outcome,
            result.signout_outcome,
            result.overall_outcome,
            result.failure_code,
            str(is_stale).lower(),
        )

    return {
        "execution_id": str(claimed.execution_id),
        "link_id": str(claimed.link_id),
        "signin_outcome": result.signin_outcome,
        "signout_outcome": result.signout_outcome,
        "overall_outcome": result.overall_outcome,
        "failure_code": result.failure_code,
        "stale_credential_result": str(is_stale).lower(),
    }


def _make_manual_pre_signin_check(
    claimed: _ClaimedManualTest,
) -> Callable[[], str | None]:
    def _check() -> str | None:
        return _revalidate_manual_before_signin(claimed)

    return _check


def process_manual_mega_tests(
    *,
    private_key_b64: str,
    adapter: MegaProviderAdapter | None = None,
    link_id: uuid.UUID | None = None,
    now_utc: datetime | None = None,
    reconcile_stale_seconds: int = 900,
    before_claim: Callable[[], None] | None = None,
) -> ManualTestWorkerSummary:
    """Reconcile stale running executions and execute queued simulated manual tests."""
    _ensure_simulated_scheduling_worker_only()
    validate_private_key_config(private_key_b64)
    _validate_max_age_seconds(reconcile_stale_seconds, name="reconcile_stale_seconds")
    effective_now = _resolve_now_utc(now_utc)
    resolved_adapter = get_mega_provider_adapter() if adapter is None else adapter

    reconciled_stale = reconcile_stale_executions(
        now_utc=effective_now,
        max_age_seconds=reconcile_stale_seconds,
        link_id=link_id,
    )

    outcomes: list[dict[str, str]] = []
    processed = 0
    cancelled = 0

    while True:
        claimed, preclaim_cancelled = _claim_next_queued_manual_test(
            now_utc=now_utc,
            link_id=link_id,
            outcomes=outcomes,
            before_claim=before_claim,
        )
        cancelled += preclaim_cancelled
        if claimed is None:
            break

        result = run_credential_auth_cycle(
            ciphertext=claimed.ciphertext,
            private_key_b64=private_key_b64,
            expected_owner_id=claimed.owner_id,
            expected_link_id=claimed.link_id,
            expected_credential_version=claimed.credential_version,
            expected_key_version=claimed.key_version,
            expected_account_identifier=claimed.normalized_identifier,
            adapter=resolved_adapter,
            pre_signin_check=_make_manual_pre_signin_check(claimed),
            now_utc=effective_now if now_utc is not None else None,
        )
        persist_now = effective_now if now_utc is not None else timezone.now()
        outcome_record = _persist_manual_test_result(
            claimed,
            result,
            persist_now=persist_now,
        )
        if outcome_record is not None:
            outcomes.append(outcome_record)
            if result.cancelled:
                cancelled += 1
            else:
                processed += 1

    return {
        "reconciled_stale": reconciled_stale,
        "processed": processed,
        "cancelled": cancelled,
        "outcomes": outcomes,
    }
