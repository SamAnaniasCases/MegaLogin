"""The submission deadline applies only until the first owner-request claim."""

from copy import copy
from datetime import datetime, timedelta
from uuid import UUID

from django.db import transaction
from django.db.models import (
    Case,
    DateTimeField,
    F,
    OuterRef,
    Q,
    QuerySet,
    Subquery,
    When,
)
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from megalogin.mega.models import MegaLink, MegaVerificationAttempt

from .backup_requests import changed
from .models import Execution

REQUEST_EXPIRED = "request_expired"
WINDOW = timedelta(seconds=900)
UNCLAIMED = Q(status=Execution.STATUS_QUEUED, claimed_at=None, claim_token=None)
type Request = Execution | MegaVerificationAttempt


def expired_at(row: Request, now: datetime) -> datetime | None:
    if row.status != Execution.STATUS_QUEUED or row.claimed_at or row.claim_token:
        return None
    if isinstance(row, Execution):
        if row.kind != Execution.KIND_MANUAL_TEST:
            return None
        submitted = row.created_at
    else:
        submitted = row.requested_at
    deadline = submitted + WINDOW
    return deadline if now >= deadline else None


def projected_deadline(model: type[Request], now: datetime) -> Case:
    """SQL equivalent of expired_at, before sorting, cursor filtering and LIMIT."""
    if model is Execution:
        eligible = UNCLAIMED & Q(kind=Execution.KIND_MANUAL_TEST)
        field = "created_at"
    else:
        eligible = UNCLAIMED
        field = "requested_at"
    return Case(
        When(eligible, **{f"{field}__lte": now - WINDOW}, then=F(field) + WINDOW),
        output_field=DateTimeField(),
    )


def _cancel(row: Request, deadline: datetime) -> None:
    row.status = Execution.STATUS_CANCELLED
    row.overall_outcome = Execution.OUTCOME_CANCELLED
    row.failure_code = REQUEST_EXPIRED
    row.finished_at = deadline


def for_display[T: Request](row: T) -> T:
    """Use a read-only projection even if the worker has not woken yet."""
    deadline = getattr(row, "expired_deadline", None)
    if deadline is None:
        return row
    projected = copy(row)
    _cancel(projected, deadline)
    return projected


def retry_proof_for(link: MegaLink, row: Request | None) -> str:
    """Bind this retry to the expired submission without sending its ID."""
    if (
        row is None
        or row.status != Execution.STATUS_CANCELLED
        or row.failure_code != REQUEST_EXPIRED
        or not getattr(row, "is_latest_submission", True)
    ):
        return ""
    return salted_hmac(
        "megalogin.expired-retry",
        f"{link.owner_id}:{link.pk}:{link.current_credential_version}:{row._meta.label}:{row.pk}",
        algorithm="sha256",
    ).hexdigest()


def _submissions(
    model: type[Request], link_id: UUID | OuterRef
) -> QuerySet[Execution] | QuerySet[MegaVerificationAttempt]:
    if model is Execution:
        return Execution.objects.filter(
            link_id=link_id, kind=Execution.KIND_MANUAL_TEST
        ).order_by("-created_at", "-id")
    return MegaVerificationAttempt.objects.filter(link_id=link_id).order_by(
        "-requested_at", "-id"
    )


def is_latest_submission(model: type[Request]) -> Q:
    """A future simulated finish may mask a more recent owner submission."""
    latest = _submissions(model, OuterRef("link_id")).values("pk")[:1]
    return Q(pk=Subquery(latest))


def retry_matches(link: MegaLink, model: type[Request], proof: str) -> bool:
    """The parent lock serializes submissions, even after a fast completion."""
    latest = _submissions(model, link.pk).first()
    expected = retry_proof_for(link, latest)
    return bool(expected) and constant_time_compare(expected, proof)


def expire_locked_request(row: Request, now: datetime) -> bool:
    """Worker path with the candidate already locked."""
    deadline = expired_at(row, now)
    if deadline is None:
        return False
    _cancel(row, deadline)
    row.save(update_fields=["status", "overall_outcome", "failure_code", "finished_at"])
    return True


def expire_locked_requests(
    link: MegaLink, now: datetime | None = None, *, snapshot: bool = True
) -> int:
    """Caller holds the link and any needed schedule lock until commit.

    A fixed clock is for simulations. Otherwise sample after both child locks.
    Credential replacement and conversion seal the whole change once themselves.
    """
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError("Request reconciliation requires a locked transaction.")
    manual = (
        Execution.objects.select_for_update()
        .filter(UNCLAIMED, link=link, kind=Execution.KIND_MANUAL_TEST)
        .first()
    )
    verification = (
        MegaVerificationAttempt.objects.select_for_update()
        .filter(UNCLAIMED, link=link)
        .first()
    )
    instant = now or timezone.now()
    count = sum(
        expire_locked_request(row, instant)
        for row in (manual, verification)
        if row is not None
    )
    if count and snapshot:
        changed()
    return count
