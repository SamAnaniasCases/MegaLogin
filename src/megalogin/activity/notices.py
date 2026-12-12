from django.db import transaction

from megalogin.activity.models import Execution, Notice
from megalogin.activity.outcomes import describe_outcome

_EVENT_KIND_BY_LABEL = {label: kind for kind, label in Notice.EVENT_KIND_CHOICES}


def enqueue_scheduled_notice(execution: Execution) -> Notice | None:
    """Queue attention while the caller still holds the completed execution's lock."""
    if (
        execution.kind != Execution.KIND_SCHEDULED
        or execution.status != Execution.STATUS_COMPLETED
    ):
        return None
    event_kind = _EVENT_KIND_BY_LABEL.get(describe_outcome(execution).overall)
    if event_kind is None:
        return None
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError(
            "Enqueue the notice inside the execution result transaction."
        )

    notice, _ = Notice.objects.get_or_create(
        execution=execution,
        channel=Notice.CHANNEL_SIMULATED,
        defaults={"event_kind": event_kind, "next_attempt_at": execution.finished_at},
    )
    return notice
