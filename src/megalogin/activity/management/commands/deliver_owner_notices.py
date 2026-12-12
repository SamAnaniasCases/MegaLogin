import json
from datetime import datetime
from typing import Any
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.utils import timezone

from megalogin.activity.notice_delivery import (
    MAX_BATCH,
    CaptureResult,
    deliver_due_notices,
)


class Command(BaseCommand):
    help = "Capture due simulated owner notices without repeating authentication."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--limit", type=int, default=MAX_BATCH)
        parser.add_argument("--link-id")
        parser.add_argument("--now", help="Timezone-aware ISO-8601 timestamp.")
        parser.add_argument(
            "--scenario", choices=list(CaptureResult), default="captured"
        )

    def handle(self, *args: Any, **options: Any) -> None:
        try:
            link_id = (
                UUID(options["link_id"]) if options["link_id"] is not None else None
            )
            now = (
                datetime.fromisoformat(options["now"])
                if options["now"] is not None
                else timezone.now()
            )
        except (ValueError, TypeError, AttributeError):
            raise CommandError("Invalid --link-id UUID or --now timestamp.") from None
        try:
            summary = deliver_due_notices(
                now_utc=now,
                link_id=link_id,
                limit=options["limit"],
                scenario=options["scenario"],
            )
        except (ValueError, RuntimeError, OverflowError) as exc:
            raise CommandError(str(exc)) from None
        self.stdout.write(json.dumps(summary, sort_keys=True))
