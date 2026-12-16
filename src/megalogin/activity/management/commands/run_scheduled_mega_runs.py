from __future__ import annotations

import json
import uuid
from datetime import datetime
from datetime import timezone as dt_timezone
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.utils import timezone

from megalogin.activity.calendar import InvalidScheduleInputError
from megalogin.activity.notice_delivery import (
    deliver_due_notices,
    require_notice_worker,
)
from megalogin.activity.services import (
    ScheduleEnablementBlockedError,
    require_monthly_automation,
)
from megalogin.activity.worker_service import process_scheduled_mega_runs
from megalogin.mega.crypto import CredentialEncryptionConfigError
from megalogin.mega.provider import (
    LiveMegaDisabledError,
    SimulatedScenario,
    get_mega_provider_adapter,
)


class Command(BaseCommand):
    help = "Reconcile overdue schedules and execute due simulated monthly MEGA runs in worker mode."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--link-id",
            type=str,
            default=None,
            help="Optional UUID of a specific linked MEGA account to process.",
        )
        parser.add_argument(
            "--scenario",
            type=str,
            choices=[scenario.value for scenario in SimulatedScenario],
            default=None,
            help="Optional simulated run scenario (simulated mode only).",
        )
        parser.add_argument(
            "--reconcile-stale-seconds",
            type=int,
            default=900,
            help="Age threshold in seconds for reconciling interrupted running executions.",
        )
        parser.add_argument(
            "--now",
            type=str,
            default=None,
            help="Optional ISO-8601 timezone-aware UTC/offset timestamp (simulated mode only).",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        del args
        if getattr(settings, "PROCESS_ROLE", "") != "worker":
            raise CommandError(
                "run_scheduled_mega_runs may only run with worker settings "
                "(PROCESS_ROLE='worker', e.g. --settings=megalogin.config.worker)."
            )

        if (
            getattr(settings, "MEGA_MODE", "") != "simulated"
            or getattr(settings, "MEGA_LIVE_ENABLED", True) is not False
            or getattr(settings, "MEGA_SCHEDULING_ENABLED", True) is not False
        ):
            raise CommandError(
                "Live MEGA access and live scheduling are disabled; MEGA_MODE must be "
                "'simulated' and MEGA_LIVE_ENABLED and MEGA_SCHEDULING_ENABLED must be false."
            )

        try:
            require_monthly_automation()
        except ScheduleEnablementBlockedError as exc:
            raise CommandError(str(exc)) from exc

        raw_link_id: str | None = options["link_id"]
        parsed_link_id: uuid.UUID | None = None
        if raw_link_id is not None:
            try:
                parsed_link_id = uuid.UUID(raw_link_id)
            except ValueError as exc:
                raise CommandError("Invalid --link-id UUID.") from exc

        reconcile_stale_seconds: int = options["reconcile_stale_seconds"]
        if reconcile_stale_seconds < 0:
            raise CommandError("--reconcile-stale-seconds must be non-negative.")

        raw_now: str | None = options["now"]
        parsed_now: datetime | None = None
        if raw_now is not None:
            try:
                candidate_now = datetime.fromisoformat(raw_now)
            except ValueError as exc:
                raise CommandError(
                    "Invalid --now timestamp; expected a timezone-aware ISO-8601 datetime."
                ) from exc
            if candidate_now.tzinfo is None or candidate_now.utcoffset() is None:
                raise CommandError(
                    "Invalid --now timestamp; expected a timezone-aware ISO-8601 datetime."
                )
            parsed_now = candidate_now.astimezone(dt_timezone.utc)

        raw_scenario: str | None = options["scenario"]
        resolved_scenario = (
            SimulatedScenario(raw_scenario) if raw_scenario is not None else None
        )

        private_key_b64 = getattr(settings, "CREDENTIAL_PRIVATE_KEY", "")
        try:
            require_notice_worker()
        except (ValueError, RuntimeError) as exc:
            raise CommandError(str(exc)) from None
        try:
            adapter = get_mega_provider_adapter(scenario=resolved_scenario)
            summary = process_scheduled_mega_runs(
                private_key_b64=private_key_b64,
                adapter=adapter,
                link_id=parsed_link_id,
                now_utc=parsed_now,
                reconcile_stale_seconds=reconcile_stale_seconds,
            )
        except (
            LiveMegaDisabledError,
            CredentialEncryptionConfigError,
            InvalidScheduleInputError,
        ) as exc:
            raise CommandError(str(exc)) from exc

        deliver_due_notices(
            now_utc=parsed_now or timezone.now(), link_id=parsed_link_id
        )
        self.stdout.write(json.dumps(summary, sort_keys=True))
