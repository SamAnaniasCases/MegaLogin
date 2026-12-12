import json
from datetime import UTC, datetime, timedelta
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import transaction
from django.utils import timezone

from megalogin.activity.backup_requests import changed
from megalogin.activity.history import (
    TERMINAL,
    history_cutoff,
    observed_attempts,
    observed_executions,
)
from megalogin.activity.models import Execution, Notice
from megalogin.activity.notice_delivery import (
    reconcile_stale_notice_claims,
    require_notice_worker,
)
from megalogin.mega.models import MegaVerificationAttempt

_BATCH = 100


@transaction.atomic
def _prune_batch(now: datetime, cutoff: datetime) -> int:
    # Preserve any period still current in a selectable zone, even at a month
    # boundary or if the owner changes zones while this batch runs.
    earliest_period = (now - timedelta(days=1)).strftime("%Y-%m")
    expired = (
        observed_executions()
        .filter(
            status__in=TERMINAL,
            observed_at__lt=cutoff,
        )
        .exclude(
            kind=Execution.KIND_SCHEDULED,
            effective_local_period__gte=earliest_period,
        )
        .exclude(notices__claimed_at__isnull=False)
    )
    executions = list(
        expired.select_for_update(skip_locked=True)
        .order_by("observed_at", "id")
        .values_list("pk", flat=True)[:_BATCH]
    )
    attempts = list(
        observed_attempts()
        .filter(status__in=TERMINAL, observed_at__lt=cutoff)
        .select_for_update(skip_locked=True)
        .order_by("observed_at", "id")
        .values_list("pk", flat=True)[: _BATCH - len(executions)]
    )
    # A delivery worker can claim a notice independently of the source lock.
    # Lock all dependent notices, then recheck before allowing the cascade.
    claimed = {
        execution_id
        for execution_id, claimed_at in Notice.objects.select_for_update()
        .filter(execution_id__in=executions)
        .order_by("id")
        .values_list("execution_id", "claimed_at")
        if claimed_at is not None
    }
    removable = set(executions) - claimed
    Execution.objects.filter(pk__in=removable).only("id").delete()
    MegaVerificationAttempt.objects.filter(pk__in=attempts).delete()
    if removable or attempts:
        changed()
    return len(removable) + len(attempts)


class Command(BaseCommand):
    help = "Remove up to 100 expired activity records and their linked notices."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--now", help="Timezone-aware ISO-8601 timestamp.")

    def handle(self, *args: Any, **options: Any) -> None:
        try:
            require_notice_worker()
        except (ValueError, RuntimeError) as exc:
            raise CommandError(str(exc)) from None
        try:
            now = (
                datetime.fromisoformat(options["now"])
                if options["now"] is not None
                else timezone.now()
            )
            cutoff = history_cutoff(now)
            now = now.astimezone(UTC)
        except (TypeError, ValueError, OverflowError):
            raise CommandError("Invalid --now timestamp.") from None
        recovered = reconcile_stale_notice_claims(now_utc=now, limit=_BATCH)
        pruned = _prune_batch(now, cutoff)
        self.stdout.write(json.dumps({"pruned": pruned, "reconciled_stale": recovered}))
