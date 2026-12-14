"""Short, durable claims for simulated owner notices. No external transport."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Protocol, TypedDict
from uuid import UUID, uuid4

from django.conf import settings
from django.db import transaction
from django.db.models import QuerySet
from django.utils import timezone

from megalogin.activity.checks import check_notice_mode
from megalogin.activity.history import history_cutoff
from megalogin.activity.models import MAX_NOTICE_ATTEMPTS, Execution, Notice
from megalogin.activity.outcomes import describe_outcome
from megalogin.mega.checks import check_credential_encryption_config

MAX_BATCH = 25
CLAIM_TIMEOUT = timedelta(minutes=15)
_RETRY_DELAYS = {1: timedelta(minutes=5), 2: timedelta(minutes=30)}
_EVENT_LABELS = dict(Notice.EVENT_KIND_CHOICES)


class DeliverySummary(TypedDict):
    processed: int
    captured: int
    failed: int
    unconfirmed: int
    reconciled_stale: int


class CaptureResult(StrEnum):
    CAPTURED = "captured"
    REJECTED = "rejected"
    UNCERTAIN = "uncertain"


@dataclass(frozen=True)
class NoticeMessage:
    body: str


class NoticeAdapter(Protocol):
    def capture(self, message: NoticeMessage) -> CaptureResult: ...


def require_notice_worker() -> None:
    if getattr(settings, "PROCESS_ROLE", "") != "worker":
        raise ValueError("Notice capture requires worker settings.")
    errors = check_notice_mode(None) or check_credential_encryption_config(None)
    if errors:
        raise ValueError(errors[0].msg)
    if not transaction.get_autocommit():
        raise RuntimeError("Notice capture requires autocommit outside a transaction.")


class SimulatedNoticeAdapter:
    def __init__(self, *, scenario: str = "captured") -> None:
        require_notice_worker()
        try:
            self.result = CaptureResult(scenario)
        except ValueError:
            raise ValueError("Invalid simulated notice scenario.") from None
        self.captured: list[NoticeMessage] = []

    def capture(self, message: NoticeMessage) -> CaptureResult:
        if self.result == CaptureResult.CAPTURED:
            self.captured.append(message)
        return self.result


def _render(notice: Notice) -> NoticeMessage:
    event = notice.execution
    outcome = describe_outcome(event)
    assert event.finished_at is not None
    observed = event.finished_at.astimezone(UTC).isoformat()
    if notice.event_kind == Execution.OUTCOME_MISSED:
        summary = "The scheduled day passed without a sign-in. Sign in directly through MEGA now."
    else:
        summary = f"{outcome.reason} Sign in directly through MEGA now."
        if outcome.closure_warning:
            summary = (
                f"Sign-in {outcome.signin.lower()}. Sign-out {outcome.signout.lower()}. "
                f"{outcome.reason} {outcome.closure_warning} "
                "Review your active sessions directly in MEGA before resuming."
            )
    return NoticeMessage(
        f"Scheduled run · {_EVENT_LABELS[notice.event_kind]} · {event.effective_local_period}\n"
        f"Observed {observed} (UTC)\n"
        "Simulation only. Live MEGA is disabled. Inactivity credit is unverified.\n"
        f"{summary}\nhttps://mega.nz/login"
    )


def _eligible_notices(link_id: UUID | None, now_utc: datetime) -> QuerySet[Notice]:
    notices = Notice.objects.filter(
        channel=Notice.CHANNEL_SIMULATED,
        execution__kind=Execution.KIND_SCHEDULED,
        execution__status=Execution.STATUS_COMPLETED,
        execution__finished_at__gte=history_cutoff(now_utc),
    )
    if link_id is not None:
        notices = notices.filter(execution__link_id=link_id)
    return notices


def reconcile_stale_notice_claims(
    *, now_utc: datetime, limit: int, link_id: UUID | None = None
) -> int:
    # Even expired history needs a terminal state before pruning.
    stale = Notice.objects.filter(
        status=Notice.STATUS_PENDING,
        claimed_at__lte=now_utc - CLAIM_TIMEOUT,
    )
    if link_id is not None:
        stale = stale.filter(execution__link_id=link_id)
    with transaction.atomic():
        ids = list(
            stale.select_for_update(skip_locked=True, of=("self",))
            .order_by("claimed_at", "id")
            .values_list("id", flat=True)[:limit]
        )
        return Notice.objects.filter(pk__in=ids).update(
            status=Notice.STATUS_UNCONFIRMED,
            claim_token=None,
            claimed_at=None,
            updated_at=now_utc,
        )


def _claim_next(*, now_utc: datetime, link_id: UUID | None) -> Notice | None:
    with transaction.atomic():
        notice = (
            _eligible_notices(link_id, now_utc)
            .select_for_update(skip_locked=True, of=("self",))
            .filter(next_attempt_at__lte=now_utc)
            .order_by("next_attempt_at", "id")
            .first()
        )
        if notice is None:
            return None
        notice.status = Notice.STATUS_PENDING
        notice.claim_token = uuid4()
        notice.attempt_count += 1
        notice.claimed_at = notice.last_attempt_at = now_utc
        notice.next_attempt_at = None
        notice.save(
            update_fields=[
                "status",
                "claim_token",
                "attempt_count",
                "claimed_at",
                "last_attempt_at",
                "next_attempt_at",
                "updated_at",
            ]
        )
        return notice


def _current_claim(notice: Notice) -> QuerySet[Notice]:
    return Notice.objects.filter(
        pk=notice.pk,
        execution_id=notice.execution_id,
        status=Notice.STATUS_PENDING,
        claim_token=notice.claim_token,
        claim_token__isnull=False,
    )


def _finalize(notice: Notice, result: CaptureResult, now: datetime) -> bool:
    status = Notice.STATUS_UNCONFIRMED
    retry = None
    sent = None
    if result is CaptureResult.CAPTURED:
        status = Notice.STATUS_SENT
        sent = now
    elif result is CaptureResult.REJECTED:
        status = Notice.STATUS_FAILED
        if notice.attempt_count < MAX_NOTICE_ATTEMPTS:
            retry = now + _RETRY_DELAYS[notice.attempt_count]
    return bool(
        _current_claim(notice).update(
            status=status,
            sent_at=sent,
            next_attempt_at=retry,
            claim_token=None,
            claimed_at=None,
            updated_at=now,
        )
    )


def deliver_due_notices(
    *,
    now_utc: datetime,
    limit: int = MAX_BATCH,
    link_id: UUID | None = None,
    scenario: str = "captured",
    before_claim: Callable[[], None] | None = None,
) -> DeliverySummary:
    """Never resend an ambiguous attempt, including abandoned committed claims."""
    if not isinstance(now_utc, datetime) or timezone.is_naive(now_utc):
        raise ValueError("Expected an aware timestamp.")
    if type(limit) is not int or not 1 <= limit <= MAX_BATCH:
        raise ValueError(f"Expected a limit between 1 and {MAX_BATCH}.")
    if link_id is not None and not isinstance(link_id, UUID):
        raise ValueError("Expected a link UUID.")
    require_notice_worker()
    now = now_utc.astimezone(UTC)
    adapter: NoticeAdapter = SimulatedNoticeAdapter(scenario=scenario)
    recovered = reconcile_stale_notice_claims(now_utc=now, link_id=link_id, limit=limit)
    summary = DeliverySummary(
        processed=0, captured=0, failed=0, unconfirmed=0, reconciled_stale=recovered
    )
    for _ in range(limit - recovered):
        if before_claim:
            before_claim()
        notice = _claim_next(now_utc=now, link_id=link_id)
        if notice is None:
            break
        current = (
            _current_claim(notice)
            .filter(execution__link__owner_id__isnull=False)
            .select_related("execution")
            .first()
        )
        if current is None:
            continue
        message = _render(current)
        summary["processed"] += 1
        try:
            result = adapter.capture(message)
        except Exception:
            # The adapter may have accepted the message. Never expose exception data.
            result = CaptureResult.UNCERTAIN
        if _finalize(notice, result, now):
            if result is CaptureResult.CAPTURED:
                summary["captured"] += 1
            elif result is CaptureResult.REJECTED:
                summary["failed"] += 1
            else:
                summary["unconfirmed"] += 1
    return summary
