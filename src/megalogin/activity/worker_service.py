from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from typing import TypedDict

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from megalogin.activity.calendar import (
    InvalidScheduleInputError,
    calculate_following_month_run,
    is_due_within_planned_local_day,
    is_scheduled_day_elapsed,
)
from megalogin.activity.models import Execution, Schedule
from megalogin.activity.services import suspend_schedule_for_locked_link
from megalogin.mega.crypto import validate_private_key_config
from megalogin.mega.models import MegaCredential, MegaLink, MegaVerificationAttempt
from megalogin.mega.provider import (
    LiveMegaDisabledError,
    MegaProviderAdapter,
    get_mega_provider_adapter,
)
from megalogin.mega.worker_service import AuthCycleResult, run_credential_auth_cycle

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
    if link_id is not None:
        candidate_qs = candidate_qs.filter(link_id=link_id)

    candidates = list(
        candidate_qs.order_by("claimed_at", "id").values_list("id", "link_id")
    )
    reconciled_records: list[tuple[int, uuid.UUID, uuid.UUID, str, int, str]] = []

    for cand_exec_id, cand_link_id in candidates:
        reconciled_info: tuple[int, uuid.UUID, uuid.UUID, str, int, str] | None = None
        with transaction.atomic():
            # Strict global lock ordering: MegaLink -> Schedule -> Execution.
            link = (
                MegaLink.objects.select_for_update(skip_locked=True)
                .filter(pk=cand_link_id)
                .first()
            )
            if link is None:
                continue

            Schedule.objects.select_for_update(skip_locked=True).filter(
                link=link
            ).first()

            execution = (
                Execution.objects.select_for_update(skip_locked=True)
                .filter(
                    pk=cand_exec_id,
                    link=link,
                    status=Execution.STATUS_RUNNING,
                    claimed_at__lte=cutoff,
                )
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

            if link.automation_state != MegaLink.AUTOMATION_PAUSED:
                link.automation_state = MegaLink.AUTOMATION_PAUSED
                link.save(update_fields=["automation_state", "updated_at"])

            suspend_schedule_for_locked_link(link, reason="worker_interrupted")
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
            logger.error(
                "event=mega_scheduled_run_reconciled owner_id=%s link_id=%s execution_id=%s "
                "kind=%s credential_version=%s effective_local_period=%s overall_outcome=%s "
                "failure_code=%s",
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
    now_utc: datetime | None = None,
    link_id: uuid.UUID | None = None,
) -> int:
    """Record missed executions for elapsed scheduled local days and advance to next month."""
    effective_now = _resolve_now_utc(now_utc)
    candidate_qs = Schedule.objects.filter(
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
        missed_events: list[tuple[int, uuid.UUID, uuid.UUID, int, str, int]] = []
        with transaction.atomic():
            # Strict global lock ordering: MegaLink -> Schedule -> Execution.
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
                    missed_events.append(
                        (
                            link.owner_id,
                            link.pk,
                            missed_exec.pk,
                            missed_exec.credential_version,
                            period,
                            revision,
                        )
                    )

                _advance_schedule_to_following_month(schedule, after_period=period)

        for (
            owner_id,
            rec_link_id,
            exec_id,
            cred_version,
            period,
            revision,
        ) in missed_events:
            logger.warning(
                "event=mega_scheduled_run_missed owner_id=%s link_id=%s execution_id=%s "
                "credential_version=%s effective_local_period=%s schedule_revision=%s "
                "failure_code=%s",
                owner_id,
                rec_link_id,
                exec_id,
                cred_version,
                period,
                revision,
                "scheduled_day_elapsed",
            )
        total_missed += len(missed_events)

    return total_missed


def _claim_next_due_schedule(
    *,
    effective_now: datetime,
    link_id: uuid.UUID | None,
) -> _ClaimedScheduledRun | None:
    skipped_schedule_ids: set[uuid.UUID] = set()

    while True:
        candidate_qs = Schedule.objects.filter(
            is_enabled=True,
            next_due_at__lte=effective_now,
            link__automation_state=MegaLink.AUTOMATION_SCHEDULED,
        )
        if link_id is not None:
            candidate_qs = candidate_qs.filter(link_id=link_id)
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
                execution.status = (
                    Execution.STATUS_CANCELLED
                    if result.cancelled
                    else Execution.STATUS_COMPLETED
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
                persisted = True

                if not is_stale:
                    _apply_scheduled_outcome_transitions(
                        link=link,
                        schedule=schedule,
                        claimed=claimed,
                        result=result,
                        persist_now=persist_now,
                    )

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
        if result.failure_code in _ERROR_FAILURE_CODES or result.signout_outcome in (
            Execution.SIGNOUT_FAILED,
            Execution.SIGNOUT_UNCONFIRMED,
        ):
            log_fn = logger.error
        elif result.overall_outcome == Execution.OUTCOME_SUCCESSFUL:
            log_fn = logger.info
        else:
            log_fn = logger.warning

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
) -> Callable[[], str | None]:
    def _check() -> str | None:
        return _revalidate_before_signin(claimed)

    return _check


def process_scheduled_mega_runs(
    *,
    private_key_b64: str,
    adapter: MegaProviderAdapter | None = None,
    link_id: uuid.UUID | None = None,
    now_utc: datetime | None = None,
    reconcile_stale_seconds: int = 900,
) -> ScheduledWorkerSummary:
    """Reconcile stale/missed schedules and execute due simulated monthly runs."""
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
    missed = reconcile_overdue_schedules(
        now_utc=effective_now,
        link_id=link_id,
    )

    outcomes: list[dict[str, str]] = []
    processed = 0
    cancelled = 0

    while True:
        claimed = _claim_next_due_schedule(
            effective_now=effective_now,
            link_id=link_id,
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
            pre_signin_check=_make_pre_signin_check(claimed),
        )
        persist_now = effective_now if now_utc is not None else timezone.now()
        outcome_record = _persist_scheduled_result(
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
        "missed": missed,
        "processed": processed,
        "cancelled": cancelled,
        "outcomes": outcomes,
    }
