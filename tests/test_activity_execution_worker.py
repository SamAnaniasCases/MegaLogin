import base64
import json
import logging
import os
import subprocess
import sys
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import close_old_connections, connection
from django.test import override_settings
from nacl.public import PrivateKey
from psycopg.pq import TransactionStatus

from megalogin.accounts.models import Owner
from megalogin.activity.calendar import InvalidScheduleInputError
from megalogin.activity.models import Execution, Schedule
from megalogin.activity.services import (
    disable_mega_link_schedule,
    enable_mega_link_schedule,
    save_mega_link_schedule,
)
from megalogin.activity.worker_service import (
    _is_link_eligible_and_verified,
    process_scheduled_mega_runs,
    reconcile_overdue_schedules,
    reconcile_stale_executions,
)
from megalogin.mega import worker_service as mega_worker_service
from megalogin.mega.crypto import CredentialEncryptionConfigError
from megalogin.mega.models import MegaCredential, MegaLink
from megalogin.mega.provider import (
    LiveMegaDisabledError,
    SignInOutcome,
    SignInResult,
    SignOutOutcome,
    SignOutResult,
    SimulatedMegaAdapter,
    SimulatedScenario,
)
from megalogin.mega.services import (
    create_mega_link,
    remove_mega_link,
    request_mega_link_verification,
    update_mega_link_credentials,
)
from megalogin.mega.worker_service import (
    AuthCycleResult,
    process_queued_verifications,
    run_credential_auth_cycle,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _generate_keypair_b64() -> tuple[str, str]:
    private_key = PrivateKey.generate()
    private_b64 = base64.b64encode(bytes(private_key)).decode("ascii")
    public_b64 = base64.b64encode(bytes(private_key.public_key)).decode("ascii")
    return public_b64, private_b64


def _create_owner(username: str = "owner-sched-worker") -> Owner:
    user_model = get_user_model()
    user = user_model.objects.create_user(
        username=username,
        email=f"{username}@example.test",
        password="SyntheticOwnerPassword!2026",
    )
    return Owner.objects.create(user=user)


def _create_link(
    owner: Owner,
    public_b64: str,
    *,
    email: str = "sched.alpha@example.test",
    password: str = "SyntheticMegaPass!2026",
    key_version: str = "kv-f04-1",
) -> MegaLink:
    with override_settings(
        CREDENTIAL_PUBLIC_KEY=public_b64,
        CREDENTIAL_KEY_VERSION=key_version,
    ):
        return create_mega_link(
            owner,
            account_identifier=email,
            password=password,
            eligibility_confirmed=True,
        )


def _verify_link(
    owner: Owner,
    link: MegaLink,
    *,
    private_b64: str,
    scenario: SimulatedScenario = SimulatedScenario.CONFIRMED,
) -> MegaLink:
    request_mega_link_verification(owner, link_id=link.pk)
    process_queued_verifications(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(default_scenario=scenario),
        link_id=link.pk,
    )
    link.refresh_from_db()
    return link


def _setup_scheduled_link(
    owner: Owner,
    public_b64: str,
    private_b64: str,
    *,
    email: str,
    password: str = "SyntheticMegaPass!2026",
    preferred_day: int = 23,
    time_zone: str = "Asia/Manila",
    save_now_utc: datetime = datetime(2026, 4, 1, 8, 0, tzinfo=dt_timezone.utc),
) -> tuple[MegaLink, Schedule]:
    link = _create_link(owner, public_b64, email=email, password=password)
    _verify_link(owner, link, private_b64=private_b64)
    return save_mega_link_schedule(
        owner,
        link_id=link.pk,
        preferred_day=preferred_day,
        time_zone=time_zone,
        enable=True,
        now_utc=save_now_utc,
    )


class _ForbidAdapter:
    def sign_in(self, *, account_identifier: str, secret: str) -> SignInResult:
        raise AssertionError(
            f"Adapter sign_in must not be called ({account_identifier})"
        )

    def sign_out(self, *, session_handle: str) -> SignOutResult:
        raise AssertionError("Adapter sign_out must not be called")


@pytest.mark.django_db
def test_scheduled_worker_startup_fail_closed_checks_make_zero_changes():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    link, schedule = _setup_scheduled_link(
        owner,
        public_b64,
        private_b64,
        email="failclosed-sched@example.test",
    )
    due_now = schedule.next_due_at
    assert due_now is not None

    bad_key = "not-a-valid-private-key-canary"
    with pytest.raises(CredentialEncryptionConfigError) as exc_info:
        process_scheduled_mega_runs(
            private_key_b64=bad_key,
            adapter=_ForbidAdapter(),
            now_utc=due_now,
        )
    assert bad_key not in str(exc_info.value)

    with pytest.raises(CredentialEncryptionConfigError):
        process_scheduled_mega_runs(
            private_key_b64="",
            adapter=_ForbidAdapter(),
            now_utc=due_now,
        )

    with override_settings(
        MEGA_MODE="live",
        MEGA_LIVE_ENABLED=False,
        MEGA_SCHEDULING_ENABLED=False,
    ):
        with pytest.raises(LiveMegaDisabledError):
            process_scheduled_mega_runs(
                private_key_b64=private_b64,
                adapter=_ForbidAdapter(),
                now_utc=due_now,
            )

    with override_settings(
        MEGA_MODE="simulated",
        MEGA_LIVE_ENABLED=True,
        MEGA_SCHEDULING_ENABLED=False,
    ):
        with pytest.raises(LiveMegaDisabledError):
            process_scheduled_mega_runs(
                private_key_b64=private_b64,
                adapter=_ForbidAdapter(),
                now_utc=due_now,
            )

    with override_settings(
        MEGA_MODE="simulated",
        MEGA_LIVE_ENABLED=False,
        MEGA_SCHEDULING_ENABLED=True,
    ):
        with pytest.raises(LiveMegaDisabledError):
            process_scheduled_mega_runs(
                private_key_b64=private_b64,
                adapter=_ForbidAdapter(),
                now_utc=due_now,
            )

    with pytest.raises(ValueError):
        process_scheduled_mega_runs(
            private_key_b64=private_b64,
            adapter=_ForbidAdapter(),
            now_utc=due_now,
            reconcile_stale_seconds=-1,
        )

    with pytest.raises(InvalidScheduleInputError):
        process_scheduled_mega_runs(
            private_key_b64=private_b64,
            adapter=_ForbidAdapter(),
            now_utc=datetime(2026, 4, 22, 17, 0),
        )

    link.refresh_from_db()
    schedule.refresh_from_db()
    assert Execution.objects.count() == 0
    assert link.automation_state == MegaLink.AUTOMATION_SCHEDULED
    assert schedule.last_attempted_local_period == ""
    assert schedule.last_successful_scheduled_run_at is None


@pytest.mark.django_db
def test_due_same_day_run_including_utc_next_day_and_feb_to_mar_clamping(caplog):
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()

    # 1. At 23:30 Manila the shared start is past but the local day is still open.
    # The start was 17:00 UTC on the previous date.
    link_ny, sched_ny = _setup_scheduled_link(
        owner,
        public_b64,
        private_b64,
        email="same-day-ny@example.test",
        preferred_day=15,
        time_zone="Asia/Manila",
        save_now_utc=datetime(2026, 4, 1, 12, 0, tzinfo=dt_timezone.utc),
    )
    ny_late_same_day = datetime(
        2026, 4, 23, 23, 30, tzinfo=ZoneInfo("Asia/Manila")
    ).astimezone(dt_timezone.utc)
    assert ny_late_same_day.date().isoformat() == "2026-04-23"

    adapter = SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED)
    with caplog.at_level(logging.INFO, logger="megalogin.activity.security"):
        summary_ny = process_scheduled_mega_runs(
            private_key_b64=private_b64,
            adapter=adapter,
            link_id=link_ny.pk,
            now_utc=ny_late_same_day,
        )

    assert summary_ny == {
        "reconciled_stale": 0,
        "missed": 0,
        "processed": 1,
        "cancelled": 0,
        "outcomes": [
            {
                "execution_id": summary_ny["outcomes"][0]["execution_id"],
                "link_id": str(link_ny.pk),
                "effective_local_period": "2026-04",
                "signin_outcome": Execution.SIGNIN_CONFIRMED,
                "signout_outcome": Execution.SIGNOUT_CONFIRMED,
                "overall_outcome": Execution.OUTCOME_SUCCESSFUL,
                "failure_code": "",
                "stale_credential_result": "false",
            }
        ],
    }
    assert adapter.open_sessions == frozenset()

    link_ny.refresh_from_db()
    sched_ny.refresh_from_db()
    exec_ny = Execution.objects.get(link=link_ny)
    assert exec_ny.kind == Execution.KIND_SCHEDULED
    assert exec_ny.effective_local_period == "2026-04"
    assert exec_ny.status == Execution.STATUS_COMPLETED
    assert exec_ny.signin_outcome == Execution.SIGNIN_CONFIRMED
    assert exec_ny.signout_outcome == Execution.SIGNOUT_CONFIRMED
    assert exec_ny.overall_outcome == Execution.OUTCOME_SUCCESSFUL
    assert exec_ny.failure_code == ""
    assert exec_ny.claimed_at == ny_late_same_day
    assert exec_ny.finished_at == ny_late_same_day

    assert link_ny.verification_state == MegaLink.VERIFICATION_VERIFIED
    assert link_ny.automation_state == MegaLink.AUTOMATION_SCHEDULED
    assert sched_ny.is_enabled is True
    assert sched_ny.last_attempted_local_period == "2026-04"
    assert sched_ny.last_successful_scheduled_run_at == ny_late_same_day
    assert sched_ny.effective_local_period == "2026-05"
    assert sched_ny.next_due_at == datetime(2026, 5, 22, 17, 0, tzinfo=dt_timezone.utc)
    assert sched_ny.schedule_revision == 2

    # 2. The February opportunity advances to the same day in March.
    link_clamp, sched_clamp = _setup_scheduled_link(
        owner,
        public_b64,
        private_b64,
        email="clamp-31@example.test",
        preferred_day=31,
        time_zone="UTC",
        save_now_utc=datetime(2026, 2, 1, 8, 0, tzinfo=dt_timezone.utc),
    )
    assert sched_clamp.next_due_at == datetime(
        2026, 2, 22, 17, 0, tzinfo=dt_timezone.utc
    )
    feb_due = datetime(2026, 2, 22, 17, 0, tzinfo=dt_timezone.utc)
    summary_clamp = process_scheduled_mega_runs(
        private_key_b64=private_b64,
        adapter=adapter,
        link_id=link_clamp.pk,
        now_utc=feb_due,
    )
    assert summary_clamp["processed"] == 1
    sched_clamp.refresh_from_db()
    assert sched_clamp.last_attempted_local_period == "2026-02"
    assert sched_clamp.last_successful_scheduled_run_at == feb_due
    assert sched_clamp.effective_local_period == "2026-03"
    assert sched_clamp.next_due_at == datetime(
        2026, 3, 22, 17, 0, tzinfo=dt_timezone.utc
    )


@pytest.mark.django_db
def test_never_runs_disabled_unverified_mfa_paused_ineligible_future_or_verifying():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    save_now = datetime(2026, 4, 1, 8, 0, tzinfo=dt_timezone.utc)
    due_now = datetime(2026, 4, 22, 17, 0, tzinfo=dt_timezone.utc)

    # 1. Disabled schedule
    link_disabled = _create_link(owner, public_b64, email="disabled@example.test")
    _verify_link(owner, link_disabled, private_b64=private_b64)
    save_mega_link_schedule(
        owner,
        link_id=link_disabled.pk,
        preferred_day=15,
        time_zone="UTC",
        enable=False,
        now_utc=save_now,
    )

    # 2. Unverified link
    _create_link(owner, public_b64, email="pending@example.test")

    # 3. Authentication required link
    link_mfa = _create_link(owner, public_b64, email="mfa-init@example.test")
    _verify_link(
        owner,
        link_mfa,
        private_b64=private_b64,
        scenario=SimulatedScenario.MFA_REQUIRED,
    )

    # 4. Paused link (even if schedule row exists)
    link_paused, sched_paused = _setup_scheduled_link(
        owner,
        public_b64,
        private_b64,
        email="paused@example.test",
        save_now_utc=save_now,
    )
    MegaLink.objects.filter(pk=link_paused.pk).update(
        automation_state=MegaLink.AUTOMATION_PAUSED
    )
    Schedule.objects.filter(pk=sched_paused.pk).update(
        is_enabled=False,
        next_due_at=None,
        effective_local_period="",
    )

    # 5. Future next_due_at
    _setup_scheduled_link(
        owner,
        public_b64,
        private_b64,
        email="future@example.test",
        preferred_day=20,
        save_now_utc=due_now,
    )

    # 6. Link with active MegaVerificationAttempt (queued or running)
    link_verifying, _ = _setup_scheduled_link(
        owner,
        public_b64,
        private_b64,
        email="verifying@example.test",
        preferred_day=15,
        save_now_utc=save_now,
    )
    request_mega_link_verification(owner, link_id=link_verifying.pk)

    summary = process_scheduled_mega_runs(
        private_key_b64=private_b64,
        adapter=_ForbidAdapter(),
        now_utc=due_now,
    )
    assert summary == {
        "reconciled_stale": 0,
        "missed": 0,
        "processed": 0,
        "cancelled": 0,
        "outcomes": [],
    }
    assert Execution.objects.count() == 0

    # Ineligible in-memory link guard
    ineligible_link = MegaLink(
        owner=owner,
        display_identifier="ineligible@example.test",
        normalized_identifier="ineligible@example.test",
        eligibility_confirmed_at=None,
        verification_state=MegaLink.VERIFICATION_VERIFIED,
        verified_at=save_now,
        verified_credential_version=1,
        current_credential_version=1,
        automation_state=MegaLink.AUTOMATION_SCHEDULED,
        credentials_updated_at=save_now,
    )
    assert _is_link_eligible_and_verified(ineligible_link) is False


@pytest.mark.django_db
def test_overdue_missed_day_and_multi_month_outage_reconciliation(caplog):
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()

    # 1. Single missed day at exact local midnight (2026-04-16 00:00 America/New_York)
    link_single, sched_single = _setup_scheduled_link(
        owner,
        public_b64,
        private_b64,
        email="missed-single@example.test",
        preferred_day=15,
        time_zone="America/New_York",
        save_now_utc=datetime(2026, 4, 1, 12, 0, tzinfo=dt_timezone.utc),
    )
    midnight_next_day = datetime(
        2026, 4, 24, 0, 0, tzinfo=ZoneInfo("Asia/Manila")
    ).astimezone(dt_timezone.utc)

    with caplog.at_level(logging.WARNING, logger="megalogin.activity.security"):
        summary_single = process_scheduled_mega_runs(
            private_key_b64=private_b64,
            adapter=_ForbidAdapter(),
            link_id=link_single.pk,
            now_utc=midnight_next_day,
        )

    assert summary_single == {
        "reconciled_stale": 0,
        "missed": 1,
        "processed": 0,
        "cancelled": 0,
        "outcomes": [],
    }
    exec_single = Execution.objects.get(link=link_single)
    assert exec_single.kind == Execution.KIND_SCHEDULED
    assert exec_single.effective_local_period == "2026-04"
    assert exec_single.status == Execution.STATUS_COMPLETED
    assert exec_single.signin_outcome == Execution.SIGNIN_NOT_ATTEMPTED
    assert exec_single.signout_outcome == Execution.SIGNOUT_NOT_ATTEMPTED
    assert exec_single.overall_outcome == Execution.OUTCOME_MISSED
    assert exec_single.failure_code == "scheduled_day_elapsed"
    assert exec_single.finished_at == midnight_next_day

    sched_single.refresh_from_db()
    link_single.refresh_from_db()
    assert link_single.automation_state == MegaLink.AUTOMATION_SCHEDULED
    assert sched_single.last_successful_scheduled_run_at is None
    assert sched_single.last_attempted_local_period == "2026-04"
    assert sched_single.effective_local_period == "2026-05"
    assert sched_single.next_due_at == datetime(
        2026, 5, 22, 17, 0, tzinfo=dt_timezone.utc
    )

    assert any(
        r.name == "megalogin.activity.security"
        and r.levelname == "WARNING"
        and "event=mega_scheduled_run_missed" in r.getMessage()
        and str(link_single.pk) in r.getMessage()
        for r in caplog.records
    )

    # 2. Two-month outage where today IS due: reconciles Feb & Mar as missed, then runs April today
    link_outage, sched_outage = _setup_scheduled_link(
        owner,
        public_b64,
        private_b64,
        email="outage-today@example.test",
        preferred_day=15,
        time_zone="UTC",
        save_now_utc=datetime(2026, 2, 1, 8, 0, tzinfo=dt_timezone.utc),
    )
    assert sched_outage.effective_local_period == "2026-02"

    april_due = datetime(2026, 4, 22, 17, 0, tzinfo=dt_timezone.utc)
    adapter = SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED)
    summary_outage = process_scheduled_mega_runs(
        private_key_b64=private_b64,
        adapter=adapter,
        link_id=link_outage.pk,
        now_utc=april_due,
    )

    assert summary_outage["reconciled_stale"] == 0
    assert summary_outage["missed"] == 2
    assert summary_outage["processed"] == 1
    assert summary_outage["cancelled"] == 0
    assert adapter.open_sessions == frozenset()

    execs = {
        e.effective_local_period: e for e in Execution.objects.filter(link=link_outage)
    }
    assert set(execs.keys()) == {"2026-02", "2026-03", "2026-04"}
    assert execs["2026-02"].overall_outcome == Execution.OUTCOME_MISSED
    assert execs["2026-03"].overall_outcome == Execution.OUTCOME_MISSED
    assert execs["2026-04"].overall_outcome == Execution.OUTCOME_SUCCESSFUL

    sched_outage.refresh_from_db()
    assert sched_outage.last_successful_scheduled_run_at == april_due
    assert sched_outage.last_attempted_local_period == "2026-04"
    assert sched_outage.effective_local_period == "2026-05"
    assert sched_outage.next_due_at == datetime(
        2026, 5, 22, 17, 0, tzinfo=dt_timezone.utc
    )

    # 3. Missed-only reconciliation leaves active verification link untouched
    link_verif, _ = _setup_scheduled_link(
        owner,
        public_b64,
        private_b64,
        email="missed-verif@example.test",
        preferred_day=10,
        time_zone="UTC",
        save_now_utc=datetime(2026, 4, 1, 8, 0, tzinfo=dt_timezone.utc),
    )
    request_mega_link_verification(owner, link_id=link_verif.pk)
    assert (
        reconcile_overdue_schedules(
            now_utc=datetime(2026, 4, 24, 8, 0, tzinfo=dt_timezone.utc),
            link_id=link_verif.pk,
        )
        == 0
    )
    assert Execution.objects.filter(link=link_verif).count() == 0


@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "scenario",
        "expected_signin",
        "expected_signout",
        "expected_overall",
        "expected_failure_code",
        "expected_verification",
        "expected_automation",
        "expected_sched_enabled",
        "expected_log_level",
    ),
    [
        (
            SimulatedScenario.INVALID_CREDENTIALS,
            Execution.SIGNIN_REJECTED,
            Execution.SIGNOUT_NOT_ATTEMPTED,
            Execution.OUTCOME_FAILED,
            "invalid_credentials",
            MegaLink.VERIFICATION_PENDING,
            MegaLink.AUTOMATION_PAUSED,
            False,
            "WARNING",
        ),
        (
            SimulatedScenario.MFA_REQUIRED,
            Execution.SIGNIN_AUTH_REQUIRED,
            Execution.SIGNOUT_NOT_ATTEMPTED,
            Execution.OUTCOME_FAILED,
            "mfa_required",
            MegaLink.VERIFICATION_AUTH_REQUIRED,
            MegaLink.AUTOMATION_PAUSED,
            False,
            "WARNING",
        ),
        (
            SimulatedScenario.SIGNOUT_FAILED,
            Execution.SIGNIN_CONFIRMED,
            Execution.SIGNOUT_FAILED,
            Execution.OUTCOME_PARTIAL,
            "signout_failed",
            MegaLink.VERIFICATION_VERIFIED,
            MegaLink.AUTOMATION_PAUSED,
            False,
            "ERROR",
        ),
        (
            SimulatedScenario.SIGNOUT_UNCONFIRMED,
            Execution.SIGNIN_CONFIRMED,
            Execution.SIGNOUT_UNCONFIRMED,
            Execution.OUTCOME_UNCONFIRMED,
            "signout_unconfirmed",
            MegaLink.VERIFICATION_VERIFIED,
            MegaLink.AUTOMATION_PAUSED,
            False,
            "ERROR",
        ),
        (
            SimulatedScenario.ACCOUNT_MISMATCH,
            Execution.SIGNIN_CONFIRMED,
            Execution.SIGNOUT_CONFIRMED,
            Execution.OUTCOME_FAILED,
            "account_mismatch",
            MegaLink.VERIFICATION_PENDING,
            MegaLink.AUTOMATION_PAUSED,
            False,
            "WARNING",
        ),
        (
            SimulatedScenario.PROVIDER_ERROR,
            Execution.SIGNIN_ERROR,
            Execution.SIGNOUT_NOT_ATTEMPTED,
            Execution.OUTCOME_FAILED,
            "provider_error",
            MegaLink.VERIFICATION_VERIFIED,
            MegaLink.AUTOMATION_SCHEDULED,
            True,
            "WARNING",
        ),
        (
            SimulatedScenario.NETWORK_ERROR,
            Execution.SIGNIN_ERROR,
            Execution.SIGNOUT_NOT_ATTEMPTED,
            Execution.OUTCOME_FAILED,
            "network_error",
            MegaLink.VERIFICATION_VERIFIED,
            MegaLink.AUTOMATION_SCHEDULED,
            True,
            "WARNING",
        ),
        (
            SimulatedScenario.UNKNOWN_ERROR,
            Execution.SIGNIN_UNKNOWN,
            Execution.SIGNOUT_NOT_ATTEMPTED,
            Execution.OUTCOME_UNCONFIRMED,
            "unknown_error",
            MegaLink.VERIFICATION_VERIFIED,
            MegaLink.AUTOMATION_SCHEDULED,
            True,
            "WARNING",
        ),
    ],
)
def test_scheduled_worker_adverse_simulated_scenarios_and_sanitized_logs(
    scenario,
    expected_signin,
    expected_signout,
    expected_overall,
    expected_failure_code,
    expected_verification,
    expected_automation,
    expected_sched_enabled,
    expected_log_level,
    caplog,
):
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    canary_email = f"adverse-{scenario.value}@example.test"
    canary_secret = f"AdverseSecret-{scenario.value}!2026"
    link, schedule = _setup_scheduled_link(
        owner,
        public_b64,
        private_b64,
        email=canary_email,
        password=canary_secret,
        preferred_day=15,
        time_zone="UTC",
        save_now_utc=datetime(2026, 4, 1, 8, 0, tzinfo=dt_timezone.utc),
    )
    prior_success_at = datetime(2026, 3, 15, 9, 0, tzinfo=dt_timezone.utc)
    Schedule.objects.filter(pk=schedule.pk).update(
        last_successful_scheduled_run_at=prior_success_at
    )
    due_now = datetime(2026, 4, 22, 17, 0, tzinfo=dt_timezone.utc)

    adapter = SimulatedMegaAdapter(default_scenario=scenario)
    with caplog.at_level(logging.INFO, logger="megalogin.activity.security"):
        summary = process_scheduled_mega_runs(
            private_key_b64=private_b64,
            adapter=adapter,
            link_id=link.pk,
            now_utc=due_now,
        )

    assert summary["processed"] == 1
    assert summary["cancelled"] == 0
    assert summary["outcomes"][0]["overall_outcome"] == expected_overall

    execution = Execution.objects.get(link=link)
    link.refresh_from_db()
    schedule.refresh_from_db()

    assert execution.status == Execution.STATUS_COMPLETED
    assert execution.signin_outcome == expected_signin
    assert execution.signout_outcome == expected_signout
    assert execution.overall_outcome == expected_overall
    assert execution.failure_code == expected_failure_code
    assert execution.stale_credential_result is False
    assert execution.finished_at == due_now

    assert link.verification_state == expected_verification
    assert link.automation_state == expected_automation
    if expected_verification == MegaLink.VERIFICATION_VERIFIED:
        assert link.verified_at is not None
        assert link.verified_credential_version == 1
    else:
        assert link.verified_at is None
        assert link.verified_credential_version is None

    assert schedule.is_enabled is expected_sched_enabled
    assert schedule.last_successful_scheduled_run_at == prior_success_at
    assert schedule.last_attempted_local_period == "2026-04"
    if expected_sched_enabled:
        assert schedule.effective_local_period == "2026-05"
        assert schedule.next_due_at == datetime(
            2026, 5, 22, 17, 0, tzinfo=dt_timezone.utc
        )
    else:
        assert schedule.effective_local_period == ""
        assert schedule.next_due_at is None

    if scenario is SimulatedScenario.ACCOUNT_MISMATCH:
        assert adapter.open_sessions == frozenset()

    completed_logs = [
        r
        for r in caplog.records
        if r.name == "megalogin.activity.security"
        and "event=mega_scheduled_run_completed" in r.getMessage()
    ]
    assert len(completed_logs) == 1
    assert completed_logs[0].levelname == expected_log_level

    for record in caplog.records:
        msg = record.getMessage()
        assert canary_email not in msg
        assert canary_secret not in msg
        assert private_b64 not in msg
        assert "sim-sess-" not in msg


@pytest.mark.django_db
def test_scheduled_worker_crypto_errors_and_unexpected_adapter_exceptions(caplog):
    public_b64, private_b64 = _generate_keypair_b64()
    _, wrong_private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    save_now = datetime(2026, 4, 1, 8, 0, tzinfo=dt_timezone.utc)
    due_now = datetime(2026, 4, 22, 17, 0, tzinfo=dt_timezone.utc)

    # 1. CryptoError (wrong key)
    link_crypto, sched_crypto = _setup_scheduled_link(
        owner,
        public_b64,
        private_b64,
        email="sched-crypto@example.test",
        save_now_utc=save_now,
    )
    with caplog.at_level(logging.INFO, logger="megalogin.activity.security"):
        process_scheduled_mega_runs(
            private_key_b64=wrong_private_b64,
            adapter=_ForbidAdapter(),
            link_id=link_crypto.pk,
            now_utc=due_now,
        )
    exec_crypto = Execution.objects.get(link=link_crypto)
    link_crypto.refresh_from_db()
    sched_crypto.refresh_from_db()
    assert exec_crypto.signin_outcome == Execution.SIGNIN_NOT_ATTEMPTED
    assert exec_crypto.signout_outcome == Execution.SIGNOUT_NOT_ATTEMPTED
    assert exec_crypto.overall_outcome == Execution.OUTCOME_FAILED
    assert exec_crypto.failure_code == "credential_decryption_failed"
    assert link_crypto.verification_state == MegaLink.VERIFICATION_PENDING
    assert link_crypto.automation_state == MegaLink.AUTOMATION_PAUSED
    assert sched_crypto.is_enabled is False

    # 2. CredentialEnvelopeBindingError (swapped ciphertext)
    link_bind, sched_bind = _setup_scheduled_link(
        owner,
        public_b64,
        private_b64,
        email="sched-bind@example.test",
        save_now_utc=save_now,
    )
    cred_other = MegaCredential.objects.get(link=link_crypto)
    MegaCredential.objects.filter(link=link_bind).update(
        ciphertext=bytes(cred_other.ciphertext)
    )
    process_scheduled_mega_runs(
        private_key_b64=private_b64,
        adapter=_ForbidAdapter(),
        link_id=link_bind.pk,
        now_utc=due_now,
    )
    exec_bind = Execution.objects.get(link=link_bind)
    link_bind.refresh_from_db()
    sched_bind.refresh_from_db()
    assert exec_bind.failure_code == "credential_binding_mismatch"
    assert exec_bind.overall_outcome == Execution.OUTCOME_FAILED
    assert link_bind.verification_state == MegaLink.VERIFICATION_PENDING
    assert link_bind.automation_state == MegaLink.AUTOMATION_PAUSED
    assert sched_bind.is_enabled is False

    # 3. Unexpected exception on sign_in -> unknown / not_attempted / unconfirmed, stays scheduled & advances
    class _ExplodingSignInAdapter:
        def sign_in(self, *, account_identifier: str, secret: str) -> SignInResult:
            raise RuntimeError(f"boom {account_identifier} {secret}")

        def sign_out(self, *, session_handle: str) -> SignOutResult:
            raise AssertionError("sign_out must not be called")

    link_ex_in, sched_ex_in = _setup_scheduled_link(
        owner,
        public_b64,
        private_b64,
        email="sched-ex-in@example.test",
        save_now_utc=save_now,
    )
    process_scheduled_mega_runs(
        private_key_b64=private_b64,
        adapter=_ExplodingSignInAdapter(),
        link_id=link_ex_in.pk,
        now_utc=due_now,
    )
    exec_ex_in = Execution.objects.get(link=link_ex_in)
    link_ex_in.refresh_from_db()
    sched_ex_in.refresh_from_db()
    assert exec_ex_in.signin_outcome == Execution.SIGNIN_UNKNOWN
    assert exec_ex_in.signout_outcome == Execution.SIGNOUT_NOT_ATTEMPTED
    assert exec_ex_in.overall_outcome == Execution.OUTCOME_UNCONFIRMED
    assert exec_ex_in.failure_code == "unknown_error"
    assert link_ex_in.verification_state == MegaLink.VERIFICATION_VERIFIED
    assert link_ex_in.automation_state == MegaLink.AUTOMATION_SCHEDULED
    assert sched_ex_in.is_enabled is True
    assert sched_ex_in.effective_local_period == "2026-05"

    # 4. Unexpected exception on sign_out -> confirmed / unconfirmed / unconfirmed, stays verified & pauses
    class _ExplodingSignOutAdapter:
        def sign_in(self, *, account_identifier: str, secret: str) -> SignInResult:
            del secret
            return SignInResult(
                outcome=SignInOutcome.CONFIRMED,
                session_handle="sim-sess-sched-explode-out",
                account_identifier=account_identifier,
            )

        def sign_out(self, *, session_handle: str) -> SignOutResult:
            raise RuntimeError(f"signout boom {session_handle}")

    link_ex_out, sched_ex_out = _setup_scheduled_link(
        owner,
        public_b64,
        private_b64,
        email="sched-ex-out@example.test",
        save_now_utc=save_now,
    )
    process_scheduled_mega_runs(
        private_key_b64=private_b64,
        adapter=_ExplodingSignOutAdapter(),
        link_id=link_ex_out.pk,
        now_utc=due_now,
    )
    exec_ex_out = Execution.objects.get(link=link_ex_out)
    link_ex_out.refresh_from_db()
    sched_ex_out.refresh_from_db()
    assert exec_ex_out.signin_outcome == Execution.SIGNIN_CONFIRMED
    assert exec_ex_out.signout_outcome == Execution.SIGNOUT_UNCONFIRMED
    assert exec_ex_out.overall_outcome == Execution.OUTCOME_UNCONFIRMED
    assert exec_ex_out.failure_code == "signout_unconfirmed"
    assert link_ex_out.verification_state == MegaLink.VERIFICATION_VERIFIED
    assert link_ex_out.automation_state == MegaLink.AUTOMATION_PAUSED
    assert sched_ex_out.is_enabled is False

    for record in caplog.records:
        msg = record.getMessage()
        assert "sim-sess-" not in msg
        assert "sched-ex-in@example.test" not in msg
        assert "sched-ex-out@example.test" not in msg


@pytest.mark.django_db(transaction=True)
def test_scheduled_worker_holds_zero_open_db_transactions_during_adapter_calls():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    link, sched = _setup_scheduled_link(
        owner,
        public_b64,
        private_b64,
        email="no-tx-sched@example.test",
        save_now_utc=datetime(2026, 4, 1, 8, 0, tzinfo=dt_timezone.utc),
    )
    due_now = sched.next_due_at
    assert due_now is not None

    observed_states: list[tuple[str, bool, TransactionStatus]] = []
    inner = SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED)

    class _TxCheckingAdapter:
        def sign_in(self, *, account_identifier: str, secret: str) -> SignInResult:
            raw_conn = connection.connection
            assert raw_conn is not None
            observed_states.append(
                (
                    "sign_in",
                    connection.in_atomic_block,
                    raw_conn.info.transaction_status,
                )
            )
            return inner.sign_in(account_identifier=account_identifier, secret=secret)

        def sign_out(self, *, session_handle: str) -> SignOutResult:
            raw_conn = connection.connection
            assert raw_conn is not None
            observed_states.append(
                (
                    "sign_out",
                    connection.in_atomic_block,
                    raw_conn.info.transaction_status,
                )
            )
            return inner.sign_out(session_handle=session_handle)

    summary = process_scheduled_mega_runs(
        private_key_b64=private_b64,
        adapter=_TxCheckingAdapter(),
        link_id=link.pk,
        now_utc=due_now,
    )
    assert summary["processed"] == 1
    assert observed_states == [
        ("sign_in", False, TransactionStatus.IDLE),
        ("sign_out", False, TransactionStatus.IDLE),
    ]
    assert inner.open_sessions == frozenset()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("mutation", "expected_failure_code"),
    [
        ("disable", "schedule_disabled"),
        ("rotate", "credentials_superseded"),
        ("remove", "link_removed"),
    ],
)
def test_pre_call_revalidation_cancels_before_sign_in_when_mutated_after_claim(
    mutation, expected_failure_code, monkeypatch
):
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    link, sched = _setup_scheduled_link(
        owner,
        public_b64,
        private_b64,
        email=f"precheck-{mutation}@example.test",
        save_now_utc=datetime(2026, 4, 1, 8, 0, tzinfo=dt_timezone.utc),
    )
    due_now = sched.next_due_at
    assert due_now is not None

    real_decrypt = mega_worker_service.decrypt_credential_envelope

    def _mutating_decrypt(*args, **kwargs):
        res = real_decrypt(*args, **kwargs)

        def _mutate_in_other_thread() -> None:
            close_old_connections()
            try:
                if mutation == "disable":
                    disable_mega_link_schedule(owner, link_id=link.pk)
                elif mutation == "rotate":
                    with override_settings(
                        CREDENTIAL_PUBLIC_KEY=public_b64,
                        CREDENTIAL_KEY_VERSION="kv-f04-2",
                    ):
                        update_mega_link_credentials(
                            owner,
                            link_id=link.pk,
                            new_password="SyntheticPrecheckRotate!2",
                        )
                elif mutation == "remove":
                    remove_mega_link(owner, link_id=link.pk)
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(_mutate_in_other_thread).result()
        return res

    monkeypatch.setattr(
        mega_worker_service, "decrypt_credential_envelope", _mutating_decrypt
    )

    summary = process_scheduled_mega_runs(
        private_key_b64=private_b64,
        adapter=_ForbidAdapter(),
        link_id=link.pk,
        now_utc=due_now,
    )
    assert summary["processed"] == 0
    assert summary["cancelled"] == 1
    assert len(summary["outcomes"]) == 1
    assert summary["outcomes"][0]["overall_outcome"] == Execution.OUTCOME_CANCELLED
    assert summary["outcomes"][0]["failure_code"] == expected_failure_code

    if mutation == "remove":
        assert not MegaLink.objects.filter(pk=link.pk).exists()
        assert not Execution.objects.filter(link_id=link.pk).exists()
        assert summary["outcomes"][0]["link_removed"] == "true"
    else:
        exec_row = Execution.objects.get(link=link)
        link.refresh_from_db()
        sched.refresh_from_db()
        assert exec_row.status == Execution.STATUS_CANCELLED
        assert exec_row.signin_outcome == Execution.SIGNIN_NOT_ATTEMPTED
        assert exec_row.signout_outcome == Execution.SIGNOUT_NOT_ATTEMPTED
        assert exec_row.overall_outcome == Execution.OUTCOME_CANCELLED
        assert exec_row.failure_code == expected_failure_code
        assert sched.is_enabled is False
        assert sched.last_successful_scheduled_run_at is None
        assert link.automation_state == MegaLink.AUTOMATION_DISABLED
        if mutation == "rotate":
            assert exec_row.stale_credential_result is True
            assert link.verification_state == MegaLink.VERIFICATION_PENDING


@pytest.mark.django_db(transaction=True)
def test_mid_flight_credential_update_closes_session_and_marks_stale():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    link, sched = _setup_scheduled_link(
        owner,
        public_b64,
        private_b64,
        email="mid-rotate@example.test",
        save_now_utc=datetime(2026, 4, 1, 8, 0, tzinfo=dt_timezone.utc),
    )
    due_now = sched.next_due_at
    assert due_now is not None

    inner = SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED)
    sign_out_called = False

    class _RotateMidFlightAdapter:
        def sign_in(self, *, account_identifier: str, secret: str) -> SignInResult:
            res = inner.sign_in(account_identifier=account_identifier, secret=secret)

            def _rotate() -> None:
                close_old_connections()
                try:
                    with override_settings(
                        CREDENTIAL_PUBLIC_KEY=public_b64,
                        CREDENTIAL_KEY_VERSION="kv-f04-2",
                    ):
                        update_mega_link_credentials(
                            owner,
                            link_id=link.pk,
                            new_password="SyntheticRotatedMid!2",
                        )
                finally:
                    close_old_connections()

            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(_rotate).result()
            return res

        def sign_out(self, *, session_handle: str) -> SignOutResult:
            nonlocal sign_out_called
            sign_out_called = True
            return inner.sign_out(session_handle=session_handle)

    summary = process_scheduled_mega_runs(
        private_key_b64=private_b64,
        adapter=_RotateMidFlightAdapter(),
        link_id=link.pk,
        now_utc=due_now,
    )
    assert summary["processed"] == 1
    assert sign_out_called is True
    assert inner.open_sessions == frozenset()

    exec_row = Execution.objects.get(link=link)
    link.refresh_from_db()
    sched.refresh_from_db()
    assert exec_row.status == Execution.STATUS_COMPLETED
    assert exec_row.overall_outcome == Execution.OUTCOME_SUCCESSFUL
    assert exec_row.stale_credential_result is True
    assert link.current_credential_version == 2
    assert link.verification_state == MegaLink.VERIFICATION_PENDING
    assert link.automation_state == MegaLink.AUTOMATION_DISABLED
    assert sched.is_enabled is False
    assert sched.last_successful_scheduled_run_at is None


@pytest.mark.django_db(transaction=True)
def test_mid_flight_owner_disable_closes_session_and_keeps_disabled():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    link, sched = _setup_scheduled_link(
        owner,
        public_b64,
        private_b64,
        email="mid-disable@example.test",
        save_now_utc=datetime(2026, 4, 1, 8, 0, tzinfo=dt_timezone.utc),
    )
    due_now = sched.next_due_at
    assert due_now is not None

    inner = SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED)

    class _DisableMidFlightAdapter:
        def sign_in(self, *, account_identifier: str, secret: str) -> SignInResult:
            res = inner.sign_in(account_identifier=account_identifier, secret=secret)

            def _disable() -> None:
                close_old_connections()
                try:
                    disable_mega_link_schedule(owner, link_id=link.pk)
                finally:
                    close_old_connections()

            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(_disable).result()
            return res

        def sign_out(self, *, session_handle: str) -> SignOutResult:
            return inner.sign_out(session_handle=session_handle)

    summary = process_scheduled_mega_runs(
        private_key_b64=private_b64,
        adapter=_DisableMidFlightAdapter(),
        link_id=link.pk,
        now_utc=due_now,
    )
    assert summary["processed"] == 1
    assert inner.open_sessions == frozenset()

    exec_row = Execution.objects.get(link=link)
    link.refresh_from_db()
    sched.refresh_from_db()
    assert exec_row.status == Execution.STATUS_COMPLETED
    assert exec_row.overall_outcome == Execution.OUTCOME_SUCCESSFUL
    assert exec_row.stale_credential_result is False
    assert link.automation_state == MegaLink.AUTOMATION_DISABLED
    assert sched.is_enabled is False
    assert sched.next_due_at is None
    assert sched.last_successful_scheduled_run_at is None


@pytest.mark.django_db(transaction=True)
def test_mid_flight_schedule_edit_preserves_owners_next_month_plan():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    link, sched = _setup_scheduled_link(
        owner,
        public_b64,
        private_b64,
        email="mid-edit@example.test",
        preferred_day=15,
        time_zone="UTC",
        save_now_utc=datetime(2026, 4, 1, 8, 0, tzinfo=dt_timezone.utc),
    )
    due_now = sched.next_due_at
    assert due_now is not None

    inner = SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED)

    class _EditMidFlightAdapter:
        def sign_in(self, *, account_identifier: str, secret: str) -> SignInResult:
            res = inner.sign_in(account_identifier=account_identifier, secret=secret)

            def _edit_schedule() -> None:
                close_old_connections()
                try:
                    save_mega_link_schedule(
                        owner,
                        link_id=link.pk,
                        preferred_day=22,
                        time_zone="America/New_York",
                        enable=True,
                        now_utc=due_now,
                    )
                finally:
                    close_old_connections()

            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(_edit_schedule).result()
            return res

        def sign_out(self, *, session_handle: str) -> SignOutResult:
            return inner.sign_out(session_handle=session_handle)

    summary = process_scheduled_mega_runs(
        private_key_b64=private_b64,
        adapter=_EditMidFlightAdapter(),
        link_id=link.pk,
        now_utc=due_now,
    )
    assert summary["processed"] == 1
    assert inner.open_sessions == frozenset()

    exec_row = Execution.objects.get(link=link)
    link.refresh_from_db()
    sched.refresh_from_db()
    assert exec_row.overall_outcome == Execution.OUTCOME_SUCCESSFUL
    assert link.automation_state == MegaLink.AUTOMATION_SCHEDULED
    assert sched.is_enabled is True
    assert sched.preferred_day == 23
    assert sched.time_zone == "Asia/Manila"
    assert sched.effective_local_period == "2026-05"
    assert sched.next_due_at == datetime(2026, 5, 22, 17, 0, tzinfo=dt_timezone.utc)
    assert sched.last_successful_scheduled_run_at == due_now


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("scenario", "expected_log_level"),
    [
        (SimulatedScenario.CONFIRMED, "INFO"),
        (SimulatedScenario.SIGNOUT_FAILED, "ERROR"),
    ],
)
def test_mid_flight_unlink_closes_session_without_recreating_rows(
    scenario, expected_log_level, caplog
):
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    canary_email = f"mid-unlink-{scenario.value}@example.test"
    canary_secret = "MidUnlinkSecret!2026"
    link, sched = _setup_scheduled_link(
        owner,
        public_b64,
        private_b64,
        email=canary_email,
        password=canary_secret,
        save_now_utc=datetime(2026, 4, 1, 8, 0, tzinfo=dt_timezone.utc),
    )
    due_now = sched.next_due_at
    assert due_now is not None

    inner = SimulatedMegaAdapter(default_scenario=scenario)
    sign_out_called = False

    class _UnlinkMidFlightAdapter:
        def sign_in(self, *, account_identifier: str, secret: str) -> SignInResult:
            res = inner.sign_in(account_identifier=account_identifier, secret=secret)

            def _remove() -> None:
                close_old_connections()
                try:
                    remove_mega_link(owner, link_id=link.pk)
                finally:
                    close_old_connections()

            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(_remove).result()
            return res

        def sign_out(self, *, session_handle: str) -> SignOutResult:
            nonlocal sign_out_called
            sign_out_called = True
            return inner.sign_out(session_handle=session_handle)

    with caplog.at_level(logging.INFO, logger="megalogin.activity.security"):
        summary = process_scheduled_mega_runs(
            private_key_b64=private_b64,
            adapter=_UnlinkMidFlightAdapter(),
            link_id=link.pk,
            now_utc=due_now,
        )

    assert summary["processed"] == 1
    assert summary["outcomes"][0]["link_removed"] == "true"
    assert sign_out_called is True
    if scenario is SimulatedScenario.CONFIRMED:
        assert inner.open_sessions == frozenset()

    assert not MegaLink.objects.filter(pk=link.pk).exists()
    assert not Schedule.objects.filter(link_id=link.pk).exists()
    assert not Execution.objects.filter(link_id=link.pk).exists()

    removed_logs = [
        r
        for r in caplog.records
        if r.name == "megalogin.activity.security"
        and "event=mega_scheduled_run_link_removed" in r.getMessage()
    ]
    assert len(removed_logs) == 1
    assert removed_logs[0].levelname == expected_log_level
    assert canary_email not in removed_logs[0].getMessage()
    assert canary_secret not in removed_logs[0].getMessage()
    assert "sim-sess-" not in removed_logs[0].getMessage()


@pytest.mark.django_db(transaction=True)
def test_crash_boundaries_stale_reconciliation_fresh_guard_and_late_worker_claim_loss(
    caplog,
):
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    now = datetime(2026, 4, 22, 17, 30, tzinfo=dt_timezone.utc)

    # 1. Fresh running execution (> cutoff) is untouched by second tick
    link_fresh, sched_fresh = _setup_scheduled_link(
        owner,
        public_b64,
        private_b64,
        email="fresh-running@example.test",
        save_now_utc=datetime(2026, 4, 1, 8, 0, tzinfo=dt_timezone.utc),
    )
    MegaLink.objects.filter(pk=link_fresh.pk).update(
        automation_state=MegaLink.AUTOMATION_IN_PROGRESS
    )
    fresh_exec = Execution.objects.create(
        link=link_fresh,
        kind=Execution.KIND_SCHEDULED,
        effective_local_period="2026-04",
        due_at=datetime(2026, 4, 22, 17, 0, tzinfo=dt_timezone.utc),
        credential_version=1,
        schedule_revision=sched_fresh.schedule_revision,
        status=Execution.STATUS_RUNNING,
        claim_token=uuid.uuid4(),
        claimed_at=now - timedelta(seconds=60),
    )

    # 2. Stale running execution (<= cutoff) is reconciled and pauses without replay
    link_stale, sched_stale = _setup_scheduled_link(
        owner,
        public_b64,
        private_b64,
        email="stale-running@example.test",
        save_now_utc=datetime(2026, 4, 1, 8, 0, tzinfo=dt_timezone.utc),
    )
    MegaLink.objects.filter(pk=link_stale.pk).update(
        automation_state=MegaLink.AUTOMATION_IN_PROGRESS
    )
    stale_exec = Execution.objects.create(
        link=link_stale,
        kind=Execution.KIND_SCHEDULED,
        effective_local_period="2026-04",
        due_at=datetime(2026, 4, 22, 17, 0, tzinfo=dt_timezone.utc),
        credential_version=1,
        schedule_revision=sched_stale.schedule_revision,
        status=Execution.STATUS_RUNNING,
        claim_token=uuid.uuid4(),
        claimed_at=now - timedelta(seconds=900),
    )

    with caplog.at_level(logging.INFO, logger="megalogin.activity.security"):
        summary = process_scheduled_mega_runs(
            private_key_b64=private_b64,
            adapter=_ForbidAdapter(),
            now_utc=now,
            reconcile_stale_seconds=900,
        )

    assert summary == {
        "reconciled_stale": 1,
        "missed": 0,
        "processed": 0,
        "cancelled": 0,
        "outcomes": [],
    }
    fresh_exec.refresh_from_db()
    assert fresh_exec.status == Execution.STATUS_RUNNING

    stale_exec.refresh_from_db()
    link_stale.refresh_from_db()
    sched_stale.refresh_from_db()
    assert stale_exec.status == Execution.STATUS_COMPLETED
    assert stale_exec.signin_outcome == Execution.SIGNIN_UNKNOWN
    assert stale_exec.signout_outcome == Execution.SIGNOUT_UNCONFIRMED
    assert stale_exec.overall_outcome == Execution.OUTCOME_UNCONFIRMED
    assert stale_exec.failure_code == "worker_interrupted"
    assert stale_exec.stale_credential_result is False
    assert stale_exec.finished_at == now
    assert link_stale.verification_state == MegaLink.VERIFICATION_VERIFIED
    assert link_stale.automation_state == MegaLink.AUTOMATION_PAUSED
    assert sched_stale.is_enabled is False
    assert sched_stale.next_due_at is None
    assert sched_stale.last_successful_scheduled_run_at is None

    assert any(
        r.name == "megalogin.activity.security"
        and r.levelname == "ERROR"
        and "event=mega_scheduled_run_reconciled" in r.getMessage()
        and str(stale_exec.pk) in r.getMessage()
        for r in caplog.records
    )

    # Follow-up tick never auto-replays
    follow_up = process_scheduled_mega_runs(
        private_key_b64=private_b64,
        adapter=_ForbidAdapter(),
        link_id=link_stale.pk,
        now_utc=now + timedelta(minutes=5),
    )
    assert follow_up["processed"] == 0
    assert Execution.objects.filter(link=link_stale).count() == 1

    # 3. Late-waking hung worker hitting Transaction 2 after reconciliation hits claim-loss guard
    link_late, sched_late = _setup_scheduled_link(
        owner,
        public_b64,
        private_b64,
        email="late-hung@example.test",
        save_now_utc=datetime(2026, 4, 1, 8, 0, tzinfo=dt_timezone.utc),
    )
    waiting = process_scheduled_mega_runs(
        private_key_b64=private_b64,
        adapter=_ForbidAdapter(),
        link_id=link_late.pk,
        now_utc=now,
    )
    assert waiting["processed"] == 0
    assert not Execution.objects.filter(link=link_late).exists()
    assert (
        reconcile_stale_executions(
            now_utc=now + timedelta(minutes=16), link_id=link_fresh.pk
        )
        == 1
    )
    link_fresh.refresh_from_db()
    assert link_fresh.automation_state == MegaLink.AUTOMATION_PAUSED
    disable_mega_link_schedule(owner, link_id=link_late.pk)
    _, sched_late = enable_mega_link_schedule(
        owner, link_id=link_late.pk, now_utc=now + timedelta(minutes=16)
    )
    assert sched_late.effective_local_period == "2026-05"
    due_late = sched_late.next_due_at
    assert due_late is not None

    inner = SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED)

    class _HungThenReconciledAdapter:
        def sign_in(self, *, account_identifier: str, secret: str) -> SignInResult:
            res = inner.sign_in(account_identifier=account_identifier, secret=secret)

            def _reconcile_while_hung() -> None:
                close_old_connections()
                try:
                    reconciled = reconcile_stale_executions(
                        now_utc=due_late + timedelta(seconds=1000),
                        max_age_seconds=900,
                        link_id=link_late.pk,
                    )
                    assert reconciled == 1
                finally:
                    close_old_connections()

            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(_reconcile_while_hung).result()
            return res

        def sign_out(self, *, session_handle: str) -> SignOutResult:
            return inner.sign_out(session_handle=session_handle)

    caplog.clear()
    with caplog.at_level(logging.INFO, logger="megalogin.activity.security"):
        late_summary = process_scheduled_mega_runs(
            private_key_b64=private_b64,
            adapter=_HungThenReconciledAdapter(),
            link_id=link_late.pk,
            now_utc=due_late,
        )

    assert late_summary["processed"] == 0
    assert inner.open_sessions == frozenset()

    late_exec = Execution.objects.get(link=link_late)
    link_late.refresh_from_db()
    sched_late.refresh_from_db()
    assert late_exec.status == Execution.STATUS_COMPLETED
    assert late_exec.overall_outcome == Execution.OUTCOME_UNCONFIRMED
    assert late_exec.failure_code == "worker_interrupted"
    assert link_late.automation_state == MegaLink.AUTOMATION_PAUSED
    assert sched_late.is_enabled is False
    assert sched_late.last_successful_scheduled_run_at is None
    assert any(
        r.name == "megalogin.activity.security"
        and r.levelname == "WARNING"
        and "event=mega_scheduled_run_claim_lost" in r.getMessage()
        and str(late_exec.pk) in r.getMessage()
        for r in caplog.records
    )


@pytest.mark.django_db(transaction=True)
def test_concurrent_workers_and_duplicate_triggers_execute_at_most_once():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    link, sched = _setup_scheduled_link(
        owner,
        public_b64,
        private_b64,
        email="concurrent-sched@example.test",
        save_now_utc=datetime(2026, 4, 1, 8, 0, tzinfo=dt_timezone.utc),
    )
    due_now = sched.next_due_at
    assert due_now is not None

    barrier = threading.Barrier(2)
    sign_in_lock = threading.Lock()
    sign_in_calls = 0

    class _CountingAdapter:
        def __init__(self) -> None:
            self._inner = SimulatedMegaAdapter(
                default_scenario=SimulatedScenario.CONFIRMED
            )

        def sign_in(self, *, account_identifier: str, secret: str) -> SignInResult:
            nonlocal sign_in_calls
            with sign_in_lock:
                sign_in_calls += 1
            return self._inner.sign_in(
                account_identifier=account_identifier, secret=secret
            )

        def sign_out(self, *, session_handle: str) -> SignOutResult:
            return self._inner.sign_out(session_handle=session_handle)

    def _run_worker():
        close_old_connections()
        try:
            barrier.wait(timeout=5)
            return process_scheduled_mega_runs(
                private_key_b64=private_b64,
                adapter=_CountingAdapter(),
                now_utc=due_now,
            )
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        summaries = [
            f.result() for f in [pool.submit(_run_worker), pool.submit(_run_worker)]
        ]

    assert sign_in_calls == 1
    assert sum(s["processed"] for s in summaries) == 1
    assert Execution.objects.filter(link=link).count() == 1

    # Duplicate follow-up trigger at exact same now_utc processes 0
    dup_summary = process_scheduled_mega_runs(
        private_key_b64=private_b64,
        adapter=_ForbidAdapter(),
        now_utc=due_now,
    )
    assert dup_summary["processed"] == 0
    assert Execution.objects.filter(link=link).count() == 1


@pytest.mark.django_db
def test_multi_link_independence_across_six_distinct_account_states():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    feb_save = datetime(2026, 2, 1, 8, 0, tzinfo=dt_timezone.utc)
    apr_save = datetime(2026, 4, 1, 8, 0, tzinfo=dt_timezone.utc)
    run_now = datetime(2026, 4, 22, 17, 0, tzinfo=dt_timezone.utc)

    link_ok, _ = _setup_scheduled_link(
        owner,
        public_b64,
        private_b64,
        email="multi-ok@example.test",
        preferred_day=15,
        save_now_utc=apr_save,
    )
    link_mfa, _ = _setup_scheduled_link(
        owner,
        public_b64,
        private_b64,
        email="multi-mfa+sim-mfa@example.test",
        preferred_day=15,
        save_now_utc=apr_save,
    )
    link_unconfirmed, _ = _setup_scheduled_link(
        owner,
        public_b64,
        private_b64,
        email="multi-out+sim-signout-unconfirmed@example.test",
        preferred_day=15,
        save_now_utc=apr_save,
    )
    link_missed, _ = _setup_scheduled_link(
        owner,
        public_b64,
        private_b64,
        email="multi-missed@example.test",
        preferred_day=10,
        save_now_utc=datetime(2026, 3, 1, tzinfo=dt_timezone.utc),
    )
    link_disabled = _create_link(owner, public_b64, email="multi-disabled@example.test")
    _verify_link(owner, link_disabled, private_b64=private_b64)
    save_mega_link_schedule(
        owner,
        link_id=link_disabled.pk,
        preferred_day=15,
        time_zone="UTC",
        enable=False,
        now_utc=feb_save,
    )
    link_pending = _create_link(owner, public_b64, email="multi-pending@example.test")

    summary = process_scheduled_mega_runs(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(),
        now_utc=run_now,
    )
    assert summary["missed"] == 1
    assert summary["processed"] == 4
    assert summary["cancelled"] == 0

    link_ok.refresh_from_db()
    link_mfa.refresh_from_db()
    link_unconfirmed.refresh_from_db()
    link_missed.refresh_from_db()
    link_disabled.refresh_from_db()
    link_pending.refresh_from_db()

    assert link_ok.automation_state == MegaLink.AUTOMATION_SCHEDULED
    assert (
        Execution.objects.get(link=link_ok).overall_outcome
        == Execution.OUTCOME_SUCCESSFUL
    )

    assert link_mfa.verification_state == MegaLink.VERIFICATION_AUTH_REQUIRED
    assert link_mfa.automation_state == MegaLink.AUTOMATION_PAUSED
    assert Execution.objects.get(link=link_mfa).failure_code == "mfa_required"

    assert link_unconfirmed.verification_state == MegaLink.VERIFICATION_VERIFIED
    assert link_unconfirmed.automation_state == MegaLink.AUTOMATION_PAUSED
    assert (
        Execution.objects.get(link=link_unconfirmed).overall_outcome
        == Execution.OUTCOME_UNCONFIRMED
    )

    assert (
        Execution.objects.get(
            link=link_missed, effective_local_period="2026-04"
        ).overall_outcome
        == Execution.OUTCOME_SUCCESSFUL
    )
    assert link_missed.automation_state == MegaLink.AUTOMATION_SCHEDULED
    assert (
        Execution.objects.get(
            link=link_missed, effective_local_period="2026-03"
        ).overall_outcome
        == Execution.OUTCOME_MISSED
    )

    assert link_disabled.automation_state == MegaLink.AUTOMATION_DISABLED
    assert Execution.objects.filter(link=link_disabled).count() == 0

    assert link_pending.verification_state == MegaLink.VERIFICATION_PENDING
    assert Execution.objects.filter(link=link_pending).count() == 0


@pytest.mark.django_db
def test_run_scheduled_mega_runs_command_validation_rejects_bad_flags_and_roles():
    with override_settings(
        PROCESS_ROLE="web",
        MEGA_MODE="simulated",
        MEGA_LIVE_ENABLED=False,
        MEGA_SCHEDULING_ENABLED=False,
    ):
        with pytest.raises(CommandError):
            call_command("run_scheduled_mega_runs")

    _, private_b64 = _generate_keypair_b64()
    for bad_env in [
        {
            "MEGA_MODE": "live",
            "MEGA_LIVE_ENABLED": False,
            "MEGA_SCHEDULING_ENABLED": False,
        },
        {
            "MEGA_MODE": "simulated",
            "MEGA_LIVE_ENABLED": True,
            "MEGA_SCHEDULING_ENABLED": False,
        },
        {
            "MEGA_MODE": "simulated",
            "MEGA_LIVE_ENABLED": False,
            "MEGA_SCHEDULING_ENABLED": True,
        },
    ]:
        with override_settings(
            PROCESS_ROLE="worker",
            CREDENTIAL_PRIVATE_KEY=private_b64,
            **bad_env,
        ):
            with pytest.raises(CommandError):
                call_command("run_scheduled_mega_runs")

    with override_settings(
        PROCESS_ROLE="worker",
        CREDENTIAL_PRIVATE_KEY=private_b64,
        MEGA_MODE="simulated",
        MEGA_LIVE_ENABLED=False,
        MEGA_SCHEDULING_ENABLED=False,
    ):
        with pytest.raises(CommandError):
            call_command("run_scheduled_mega_runs", "--link-id=not-a-uuid")
        with pytest.raises(CommandError):
            call_command("run_scheduled_mega_runs", "--reconcile-stale-seconds=-1")
        with pytest.raises(CommandError):
            call_command("run_scheduled_mega_runs", "--now=2026-04-15T09:00:00")
        with pytest.raises(CommandError):
            call_command("run_scheduled_mega_runs", "--now=not-an-iso-timestamp")


def _worker_subprocess_env(*, private_b64: str | None) -> dict[str, str]:
    env = os.environ.copy()
    for key in (
        "CREDENTIAL_PUBLIC_KEY",
        "CREDENTIAL_KEY_VERSION",
        "CREDENTIAL_PRIVATE_KEY",
        "MEGA_MODE",
        "MEGA_LIVE_ENABLED",
        "MEGA_SCHEDULING_ENABLED",
        "PROCESS_ROLE",
    ):
        env.pop(key, None)
    if private_b64 is not None:
        env["CREDENTIAL_PRIVATE_KEY"] = private_b64
    return env


@pytest.mark.django_db(transaction=True)
def test_run_scheduled_mega_runs_subprocess_cli_executes_and_sanitizes_output():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    canary_email = "sched-cli-canary@example.test"
    canary_secret = "SchedCliCanarySecret!2026"
    link, sched = _setup_scheduled_link(
        owner,
        public_b64,
        private_b64,
        email=canary_email,
        password=canary_secret,
        save_now_utc=datetime(2026, 4, 1, 8, 0, tzinfo=dt_timezone.utc),
    )
    due_at = sched.next_due_at
    assert due_at is not None
    due_iso = due_at.isoformat()
    db_name = connection.settings_dict["NAME"]
    env = _worker_subprocess_env(private_b64=private_b64)

    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import os, sys; "
                "sys.path.insert(0, 'src'); "
                "os.environ['DJANGO_SETTINGS_MODULE'] = 'megalogin.config.worker'; "
                "import django; django.setup(); "
                "from django.conf import settings; "
                f"settings.DATABASES['default']['NAME'] = {db_name!r}; "
                "from django.core.management import call_command; "
                f"call_command('run_scheduled_mega_runs', '--link-id={link.pk}', '--scenario=confirmed', '--now={due_iso}')"
            ),
        ],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, f"stdout={result.stdout}\nstderr={result.stderr}"
    payload = json.loads(result.stdout.strip())
    assert payload["processed"] == 1
    assert payload["missed"] == 0
    assert payload["reconciled_stale"] == 0
    assert payload["cancelled"] == 0
    assert payload["outcomes"][0]["link_id"] == str(link.pk)
    assert payload["outcomes"][0]["overall_outcome"] == "successful"

    combined_output = result.stdout + "\n" + result.stderr
    assert canary_email not in combined_output
    assert canary_secret not in combined_output
    assert private_b64 not in combined_output
    assert "sim-sess-" not in combined_output

    link.refresh_from_db()
    sched.refresh_from_db()
    exec_row = Execution.objects.get(link=link)
    assert exec_row.overall_outcome == Execution.OUTCOME_SUCCESSFUL
    assert sched.last_successful_scheduled_run_at == due_at
    assert link.automation_state == MegaLink.AUTOMATION_SCHEDULED


def test_run_scheduled_mega_runs_manage_py_refuses_web_settings_and_scheduling_flag():
    public_b64, private_b64 = _generate_keypair_b64()
    env_web = _worker_subprocess_env(private_b64=None)
    env_web["CREDENTIAL_PUBLIC_KEY"] = public_b64
    env_web["CREDENTIAL_KEY_VERSION"] = "kv-cli-web"

    res_web = subprocess.run(
        [
            sys.executable,
            "manage.py",
            "run_scheduled_mega_runs",
            "--settings=megalogin.config.settings",
        ],
        cwd=REPO_ROOT,
        env=env_web,
        capture_output=True,
        text=True,
    )
    assert res_web.returncode != 0
    assert "worker" in res_web.stderr.lower()

    env_sched_flag = _worker_subprocess_env(private_b64=private_b64)
    env_sched_flag["MEGA_SCHEDULING_ENABLED"] = "true"
    res_flag = subprocess.run(
        [
            sys.executable,
            "manage.py",
            "run_scheduled_mega_runs",
            "--settings=megalogin.config.worker",
        ],
        cwd=REPO_ROOT,
        env=env_sched_flag,
        capture_output=True,
        text=True,
    )
    assert res_flag.returncode != 0
    assert private_b64 not in res_flag.stdout
    assert private_b64 not in res_flag.stderr


@pytest.mark.django_db
def test_run_credential_auth_cycle_direct_contract():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner(username="owner-auth-cycle")
    link = _create_link(owner, public_b64, email="cycle@example.test")
    cred = MegaCredential.objects.get(link=link)

    # Pre-signin check returning non-empty string skips adapter.sign_in and returns cancelled AuthCycleResult
    cancelled_res = run_credential_auth_cycle(
        ciphertext=bytes(cred.ciphertext),
        private_key_b64=private_b64,
        expected_owner_id=owner.pk,
        expected_link_id=link.pk,
        expected_credential_version=1,
        expected_key_version=cred.key_version,
        expected_account_identifier=link.normalized_identifier,
        adapter=_ForbidAdapter(),
        pre_signin_check=lambda: "schedule_disabled",
    )
    assert cancelled_res == AuthCycleResult(
        signin_outcome=Execution.SIGNIN_NOT_ATTEMPTED,
        signout_outcome=Execution.SIGNOUT_NOT_ATTEMPTED,
        overall_outcome=Execution.OUTCOME_CANCELLED,
        failure_code="schedule_disabled",
        cancelled=True,
    )


@pytest.mark.django_db(transaction=True)
def test_pre_signin_claim_lost_and_existing_period_dedup_and_24_month_cap(monkeypatch):
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner(username="owner-edge-guards")

    # 1. Pre-signin claim_lost (reconciled between Transaction 1 and sign_in)
    link_claim, sched_claim = _setup_scheduled_link(
        owner,
        public_b64,
        private_b64,
        email="precheck-claim-lost@example.test",
        save_now_utc=datetime(2026, 4, 1, 8, 0, tzinfo=dt_timezone.utc),
    )
    due_claim = sched_claim.next_due_at
    assert due_claim is not None

    real_decrypt = mega_worker_service.decrypt_credential_envelope

    def _reconcile_before_signin(*args, **kwargs):
        res = real_decrypt(*args, **kwargs)

        def _reconcile() -> None:
            close_old_connections()
            try:
                reconciled = reconcile_stale_executions(
                    now_utc=due_claim + timedelta(seconds=1000),
                    max_age_seconds=900,
                    link_id=link_claim.pk,
                )
                assert reconciled == 1
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(_reconcile).result()
        return res

    with monkeypatch.context() as mp:
        mp.setattr(
            mega_worker_service, "decrypt_credential_envelope", _reconcile_before_signin
        )
        claim_lost_summary = process_scheduled_mega_runs(
            private_key_b64=private_b64,
            adapter=_ForbidAdapter(),
            link_id=link_claim.pk,
            now_utc=due_claim,
        )

    assert claim_lost_summary["processed"] == 0
    assert claim_lost_summary["cancelled"] == 0
    exec_claim = Execution.objects.get(link=link_claim)
    assert exec_claim.overall_outcome == Execution.OUTCOME_UNCONFIRMED
    assert exec_claim.failure_code == "worker_interrupted"

    # 2. Existing scheduled Execution for effective_local_period advances schedule cleanly
    link_dup, sched_dup = _setup_scheduled_link(
        owner,
        public_b64,
        private_b64,
        email="existing-period@example.test",
        save_now_utc=datetime(2026, 4, 1, 8, 0, tzinfo=dt_timezone.utc),
    )
    due_dup = sched_dup.next_due_at
    assert due_dup is not None
    Execution.objects.create(
        link=link_dup,
        kind=Execution.KIND_SCHEDULED,
        effective_local_period="2026-04",
        due_at=due_dup,
        credential_version=1,
        schedule_revision=1,
        status=Execution.STATUS_CANCELLED,
        overall_outcome=Execution.OUTCOME_CANCELLED,
        failure_code="owner_disabled",
    )
    dup_summary = process_scheduled_mega_runs(
        private_key_b64=private_b64,
        adapter=_ForbidAdapter(),
        link_id=link_dup.pk,
        now_utc=due_dup,
    )
    assert dup_summary["processed"] == 0
    sched_dup.refresh_from_db()
    assert sched_dup.effective_local_period == "2026-05"
    assert Execution.objects.filter(link=link_dup).count() == 1

    # 3. 30-month outage is bounded by _MAX_MISSED_PERIODS_PER_RUN (24)
    link_cap, _ = _setup_scheduled_link(
        owner,
        public_b64,
        private_b64,
        email="cap-24@example.test",
        preferred_day=15,
        time_zone="UTC",
        save_now_utc=datetime(2024, 1, 1, 8, 0, tzinfo=dt_timezone.utc),
    )
    cap_summary = process_scheduled_mega_runs(
        private_key_b64=private_b64,
        adapter=_ForbidAdapter(),
        link_id=link_cap.pk,
        now_utc=datetime(2026, 7, 20, 9, 0, tzinfo=dt_timezone.utc),
    )
    assert cap_summary["missed"] == 24
    assert cap_summary["processed"] == 0
    assert Execution.objects.filter(link=link_cap).count() == 24


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("signout_outcome", "expected_signout", "signout_code"),
    [
        (SignOutOutcome.FAILED, Execution.SIGNOUT_FAILED, "signout_failed"),
        (
            SignOutOutcome.UNCONFIRMED,
            Execution.SIGNOUT_UNCONFIRMED,
            "signout_unconfirmed",
        ),
    ],
)
def test_account_mismatch_with_failed_or_unconfirmed_signout_resets_verification_and_pauses(
    signout_outcome,
    expected_signout,
    signout_code,
    caplog,
):
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    canary_email = f"mismatch-{signout_code}@example.test"
    canary_secret = f"MismatchSecret-{signout_code}!2026"
    link, schedule = _setup_scheduled_link(
        owner,
        public_b64,
        private_b64,
        email=canary_email,
        password=canary_secret,
        preferred_day=15,
        time_zone="UTC",
        save_now_utc=datetime(2026, 4, 1, 8, 0, tzinfo=dt_timezone.utc),
    )
    due_now = datetime(2026, 4, 22, 17, 0, tzinfo=dt_timezone.utc)

    class _MismatchAndBadSignOutAdapter:
        def sign_in(self, *, account_identifier: str, secret: str) -> SignInResult:
            return SignInResult(
                outcome=SignInOutcome.CONFIRMED,
                account_identifier="wrong-account@example.test",
                session_handle="sim-sess-mismatch-001",
            )

        def sign_out(self, *, session_handle: str) -> SignOutResult:
            return SignOutResult(
                outcome=signout_outcome,
                failure_code=signout_code,
            )

    with caplog.at_level(logging.INFO, logger="megalogin.activity.security"):
        summary = process_scheduled_mega_runs(
            private_key_b64=private_b64,
            adapter=_MismatchAndBadSignOutAdapter(),
            link_id=link.pk,
            now_utc=due_now,
        )

    assert summary["processed"] == 1
    assert summary["cancelled"] == 0
    execution = Execution.objects.get(link=link)
    link.refresh_from_db()
    schedule.refresh_from_db()

    assert execution.status == Execution.STATUS_COMPLETED
    assert execution.signin_outcome == Execution.SIGNIN_CONFIRMED
    assert execution.signout_outcome == expected_signout
    assert execution.overall_outcome == Execution.OUTCOME_FAILED
    assert execution.failure_code == "account_mismatch"
    assert execution.stale_credential_result is False

    assert link.verification_state == MegaLink.VERIFICATION_PENDING
    assert link.verified_at is None
    assert link.verified_credential_version is None
    assert link.automation_state == MegaLink.AUTOMATION_PAUSED

    assert schedule.is_enabled is False
    assert schedule.next_due_at is None
    assert schedule.effective_local_period == ""

    completed_logs = [
        r
        for r in caplog.records
        if r.name == "megalogin.activity.security"
        and "event=mega_scheduled_run_completed" in r.getMessage()
    ]
    assert len(completed_logs) == 1
    assert completed_logs[0].levelname == "ERROR"
    assert "failure_code=account_mismatch" in completed_logs[0].getMessage()
    for record in caplog.records:
        msg = record.getMessage()
        assert canary_email not in msg
        assert canary_secret not in msg
        assert "sim-sess-" not in msg


@pytest.mark.django_db
def test_reconcile_stale_executions_sets_stale_credential_result_flag():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    now = datetime(2026, 4, 22, 17, 30, tzinfo=dt_timezone.utc)

    link_current, sched_current = _setup_scheduled_link(
        owner,
        public_b64,
        private_b64,
        email="reconcile-current@example.test",
        save_now_utc=datetime(2026, 4, 1, 8, 0, tzinfo=dt_timezone.utc),
    )
    exec_current = Execution.objects.create(
        link=link_current,
        kind=Execution.KIND_SCHEDULED,
        effective_local_period="2026-04",
        due_at=datetime(2026, 4, 22, 17, 0, tzinfo=dt_timezone.utc),
        credential_version=1,
        schedule_revision=sched_current.schedule_revision,
        status=Execution.STATUS_RUNNING,
        claim_token=uuid.uuid4(),
        claimed_at=now - timedelta(seconds=1000),
    )

    link_rotated, sched_rotated = _setup_scheduled_link(
        owner,
        public_b64,
        private_b64,
        email="reconcile-rotated@example.test",
        save_now_utc=datetime(2026, 4, 1, 8, 0, tzinfo=dt_timezone.utc),
    )
    exec_stale = Execution.objects.create(
        link=link_rotated,
        kind=Execution.KIND_SCHEDULED,
        effective_local_period="2026-04",
        due_at=datetime(2026, 4, 22, 17, 0, tzinfo=dt_timezone.utc),
        credential_version=1,
        schedule_revision=sched_rotated.schedule_revision,
        status=Execution.STATUS_RUNNING,
        claim_token=uuid.uuid4(),
        claimed_at=now - timedelta(seconds=1000),
    )
    with override_settings(
        CREDENTIAL_PUBLIC_KEY=public_b64,
        CREDENTIAL_KEY_VERSION="kv-f04-2",
    ):
        update_mega_link_credentials(
            owner,
            link_id=link_rotated.pk,
            new_password="SyntheticRotatedStale!2",
        )

    reconciled = reconcile_stale_executions(now_utc=now, max_age_seconds=900)
    assert reconciled == 2

    exec_current.refresh_from_db()
    exec_stale.refresh_from_db()
    assert exec_current.status == Execution.STATUS_COMPLETED
    assert exec_current.failure_code == "worker_interrupted"
    assert exec_current.stale_credential_result is False

    assert exec_stale.status == Execution.STATUS_COMPLETED
    assert exec_stale.failure_code == "worker_interrupted"
    assert exec_stale.stale_credential_result is True
