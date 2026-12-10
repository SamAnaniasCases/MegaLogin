from __future__ import annotations

import json
import uuid
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser

from megalogin.activity.calendar import InvalidScheduleInputError
from megalogin.activity.worker_service import process_manual_mega_tests
from megalogin.mega.crypto import CredentialEncryptionConfigError
from megalogin.mega.provider import (
    LiveMegaDisabledError,
    SimulatedScenario,
    get_mega_provider_adapter,
)


class Command(BaseCommand):
    help = "Reconcile stale executions and process queued simulated manual MEGA tests in worker mode."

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
            help="Optional simulated manual test scenario (simulated mode only).",
        )
        parser.add_argument(
            "--reconcile-stale-seconds",
            type=int,
            default=900,
            help="Age threshold in seconds for reconciling interrupted running executions.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        del args
        if getattr(settings, "PROCESS_ROLE", "") != "worker":
            raise CommandError(
                "run_manual_mega_tests may only run with worker settings "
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

        raw_scenario: str | None = options["scenario"]
        resolved_scenario = (
            SimulatedScenario(raw_scenario) if raw_scenario is not None else None
        )

        private_key_b64 = getattr(settings, "CREDENTIAL_PRIVATE_KEY", "")
        try:
            adapter = get_mega_provider_adapter(scenario=resolved_scenario)
            summary = process_manual_mega_tests(
                private_key_b64=private_key_b64,
                adapter=adapter,
                link_id=parsed_link_id,
                reconcile_stale_seconds=reconcile_stale_seconds,
            )
        except (
            LiveMegaDisabledError,
            CredentialEncryptionConfigError,
            InvalidScheduleInputError,
        ) as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write(json.dumps(summary, sort_keys=True))
