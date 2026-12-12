"""Owner-scoped activity projections and the shared UTC retention window."""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from django.core import signing
from django.db.models import (
    CharField,
    DateTimeField,
    OuterRef,
    Q,
    QuerySet,
    Subquery,
    Value,
)
from django.db.models.functions import Coalesce
from django.utils.timezone import is_naive
from django.utils.timezone import now as read_now

from megalogin.accounts.models import Owner
from megalogin.activity.models import Execution, Notice, Schedule
from megalogin.activity.outcomes import OutcomeDisplay, describe_outcome
from megalogin.mega.models import MegaLink, MegaVerificationAttempt

PAGE_SIZE = 25
MAX_CURSOR_LENGTH = 512
_CURSOR_SALT = "megalogin.activity.history"
VERIFICATION = "verification"
KINDS = (VERIFICATION, Execution.KIND_MANUAL_TEST, Execution.KIND_SCHEDULED)
TERMINAL = (Execution.STATUS_COMPLETED, Execution.STATUS_CANCELLED)
# Dashboard controls must account for active work even if an earlier simulated
# run was completed using a clock ahead of the current request.
_ACTIVE = Q(status__in=(Execution.STATUS_QUEUED, Execution.STATUS_RUNNING))
_OUTCOME_FIELDS = (
    "status",
    "signin_outcome",
    "signout_outcome",
    "overall_outcome",
    "failure_code",
    "stale_credential_result",
)
_COLUMNS = (
    "id",
    "link_id",
    "kind",
    "observed_at",
    "due_at",
    "effective_local_period",
    "notice_status",
    *_OUTCOME_FIELDS,
)


@dataclass(frozen=True)
class ActivityEntry:
    id: UUID
    link_id: UUID
    display_identifier: str
    kind: str
    observed_at: datetime
    due_at: datetime | None
    effective_local_period: str
    outcome: OutcomeDisplay
    notice_status: str | None
    stale_credential_result: bool


@dataclass(frozen=True)
class LinkSummary:
    link: MegaLink
    schedule: Schedule | None


@dataclass(frozen=True)
class ActivityPage:
    links: list[MegaLink]
    summaries: list[LinkSummary]
    entries: list[ActivityEntry]
    next_cursor: str | None


def history_cutoff(now_utc: datetime | None = None) -> datetime:
    now = read_now() if now_utc is None else now_utc
    if is_naive(now):
        raise ValueError("Expected an aware timestamp.")
    now = now.astimezone(UTC)
    day = 28 if (now.month, now.day) == (2, 29) else now.day
    return now.replace(year=now.year - 1, day=day)


def observed_executions() -> QuerySet[Execution]:
    return Execution.objects.annotate(
        observed_at=Coalesce("finished_at", "claimed_at", "created_at")
    )


def observed_attempts() -> QuerySet[MegaVerificationAttempt]:
    return MegaVerificationAttempt.objects.annotate(
        observed_at=Coalesce("finished_at", "claimed_at", "requested_at")
    )


def _retained(now_utc: datetime | None) -> Q:
    return ~Q(status__in=TERMINAL) | Q(observed_at__gte=history_cutoff(now_utc))


def retained_executions(now_utc: datetime | None = None) -> QuerySet[Execution]:
    notice = Notice.objects.filter(
        execution_id=OuterRef("pk"), channel=Notice.CHANNEL_SIMULATED
    )
    return (
        observed_executions()
        .filter(_retained(now_utc))
        .alias(active_work=_ACTIVE)
        .defer("claim_token")
        .annotate(notice_status=Subquery(notice.values("status")[:1]))
    )


def retained_attempts(
    now_utc: datetime | None = None,
) -> QuerySet[MegaVerificationAttempt]:
    return (
        observed_attempts()
        .filter(_retained(now_utc))
        .alias(active_work=_ACTIVE)
        .defer("claim_token")
    )


def owner_activity_links(
    owner: Owner, *, now_utc: datetime | None = None
) -> QuerySet[MegaLink]:
    return (
        MegaLink.objects.filter(owner=owner)
        .select_related("schedule")
        .annotate(history_may_have_expired=Q(created_at__lt=history_cutoff(now_utc)))
        .order_by("created_at", "id")
    )


def _continuation(cursor: str | None, filters: list[Any]) -> Q:
    if cursor is None:
        return Q()
    if not cursor or len(cursor) > MAX_CURSOR_LENGTH:
        raise ValueError("Invalid activity cursor.")
    try:
        scope, when, kind, row_id = signing.loads(cursor, salt=_CURSOR_SALT)
        observed_at = datetime.fromisoformat(when)
        pk = UUID(row_id)
        if kind not in KINDS or is_naive(observed_at):
            raise ValueError
    except (signing.BadSignature, ValueError, TypeError, AttributeError):
        raise ValueError("Invalid activity cursor.") from None
    if filters != scope:
        return Q()
    return (
        Q(observed_at__lt=observed_at)
        | Q(observed_at=observed_at, kind__lt=kind)
        | Q(observed_at=observed_at, kind=kind, id__lt=pk)
    )


def _entry(row: dict[str, Any], link: MegaLink) -> ActivityEntry:
    # Feed only the projected stages to the same classifier as the workers.
    stages = {name: row[name] for name in _OUTCOME_FIELDS}
    event = (
        MegaVerificationAttempt(**stages)
        if row["kind"] == VERIFICATION
        else Execution(kind=row["kind"], **stages)
    )
    return ActivityEntry(
        id=row["id"],
        link_id=link.pk,
        display_identifier=link.display_identifier,
        kind=row["kind"],
        observed_at=row["observed_at"],
        due_at=row["due_at"],
        effective_local_period=row["effective_local_period"],
        outcome=describe_outcome(event),
        notice_status=row["notice_status"],
        stale_credential_result=row["stale_credential_result"],
    )


def activity_page(
    owner: Owner,
    *,
    link_id: UUID | None,
    kind: str | None,
    attention: bool,
    cursor: str | None,
    now_utc: datetime,
) -> ActivityPage:
    if (kind is not None and kind not in KINDS) or type(attention) is not bool:
        raise ValueError("Invalid activity filters.")
    links = list(owner_activity_links(owner, now_utc=now_utc))
    selected = {
        link.pk: link for link in links if link_id is None or link.pk == link_id
    }
    if link_id is not None and not selected:
        raise MegaLink.DoesNotExist
    filters = [owner.pk, str(link_id) if link_id else None, kind, attention]
    scope = Q(link__owner=owner) & _continuation(cursor, filters)
    # A new link can be inserted between the choices and activity queries.
    scope &= Q(link_id__in=list(selected))
    if kind is not None:
        scope &= Q(kind=kind)
    if attention:
        # Include pre-notice events and captured events, even after later success.
        scope &= Q(kind=Execution.KIND_SCHEDULED, status=Execution.STATUS_COMPLETED)
        scope &= ~Q(overall_outcome=Execution.OUTCOME_SUCCESSFUL, failure_code="")
    attempts = retained_attempts(now_utc).annotate(
        kind=Value(VERIFICATION, output_field=CharField()),
        due_at=Value(None, output_field=DateTimeField()),
        effective_local_period=Value("", output_field=CharField()),
        notice_status=Value(None, output_field=CharField()),
    )
    executions = retained_executions(now_utc).filter(
        kind__in=[Execution.KIND_SCHEDULED, Execution.KIND_MANUAL_TEST]
    )
    timeline = (
        attempts.filter(scope)
        .order_by()
        .values(*_COLUMNS)
        .union(
            executions.filter(scope).order_by().values(*_COLUMNS),
            all=True,
        )
        .order_by("-observed_at", "-kind", "-id")
    )
    rows = list(timeline[: PAGE_SIZE + 1])
    entries = [_entry(row, selected[row["link_id"]]) for row in rows[:PAGE_SIZE]]
    next_cursor = None
    if len(rows) > PAGE_SIZE:
        last = entries[-1]
        next_cursor = signing.dumps(
            [filters, last.observed_at.isoformat(), last.kind, str(last.id)],
            salt=_CURSOR_SALT,
        )
    summaries = [
        LinkSummary(link, getattr(link, "schedule", None)) for link in selected.values()
    ]
    return ActivityPage(links, summaries, entries, next_cursor)
