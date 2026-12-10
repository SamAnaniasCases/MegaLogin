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
    request_manual_mega_test,
    save_mega_link_schedule,
)
from megalogin.activity.worker_service import (
    _ClaimedManualTest,
    _revalidate_manual_before_signin,
    process_manual_mega_tests,
    process_scheduled_mega_runs,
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
from megalogin.mega.worker_service import process_queued_verifications

REPO_ROOT = Path(__file__).resolve().parents[1]


def _generate_keypair_b64() -> tuple[str, str]:
    private_key = PrivateKey.generate()
    private_b64 = base64.b64encode(bytes(private_key)).decode("ascii")
    public_b64 = base64.b64encode(bytes(private_key.public_key)).decode("ascii")
    return public_b64, private_b64


def _create_owner(username: str = "owner-manual-worker") -> Owner:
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
    email: str = "manual.alpha@example.test",
    password: str = "SyntheticMegaPass!2026",
    key_version: str = "kv-f05-1",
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


def _setup_verified_link_with_schedule(
    owner: Owner,
    public_b64: str,
    private_b64: str,
    *,
    email: str,
    password: str = "SyntheticMegaPass!2026",
    enable: bool = True,
    preferred_day: int = 15,
    time_zone: str = "UTC",
    save_now_utc: datetime = datetime(2026, 4, 1, 8, 0, tzinfo=dt_timezone.utc),
) -> tuple[MegaLink, Schedule]:
    link = _create_link(owner, public_b64, email=email, password=password)
    _verify_link(owner, link, private_b64=private_b64)
    return save_mega_link_schedule(
        owner,
        link_id=link.pk,
        preferred_day=preferred_day,
        time_zone=time_zone,
        enable=enable,
        now_utc=save_now_utc,
    )


def _schedule_snapshot(schedule: Schedule) -> tuple:
    return (
        schedule.preferred_day,
        schedule.time_zone,
        schedule.is_enabled,
        schedule.effective_local_period,
        schedule.next_due_at,
        schedule.schedule_revision,
        schedule.last_attempted_local_period,
        schedule.last_successful_scheduled_run_at,
    )


class _ForbidAdapter:
    def sign_in(self, *, account_identifier: str, secret: str) -> SignInResult:
        raise AssertionError(
            f"Adapter sign_in must not be called ({account_identifier})"
        )

    def sign_out(self, *, session_handle: str) -> SignOutResult:
        raise AssertionError("Adapter sign_out must not be called")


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


@pytest.mark.django_db
def test_manual_worker_startup_fail_closed_checks_make_zero_changes():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    link, schedule = _setup_verified_link_with_schedule(
        owner,
        public_b64,
        private_b64,
        email="failclosed-manual@example.test",
        enable=True,
    )
    execution = request_manual_mega_test(owner, link_id=link.pk)
    now = datetime(2026, 4, 10, 12, 0, tzinfo=dt_timezone.utc)

    bad_key = "not-a-valid-private-key-canary"
    with pytest.raises(CredentialEncryptionConfigError) as exc_info:
        process_manual_mega_tests(
            private_key_b64=bad_key,
            adapter=_ForbidAdapter(),
            now_utc=now,
        )
    assert bad_key not in str(exc_info.value)

    with pytest.raises(CredentialEncryptionConfigError):
        process_manual_mega_tests(
            private_key_b64="",
            adapter=_ForbidAdapter(),
            now_utc=now,
        )

    for bad_settings in (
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
    ):
        with override_settings(**bad_settings):
            with pytest.raises(LiveMegaDisabledError):
                process_manual_mega_tests(
                    private_key_b64=private_b64,
                    adapter=_ForbidAdapter(),
                    now_utc=now,
                )

    with pytest.raises(ValueError):
        process_manual_mega_tests(
            private_key_b64=private_b64,
            adapter=_ForbidAdapter(),
            now_utc=now,
            reconcile_stale_seconds=-1,
        )

    with pytest.raises(InvalidScheduleInputError):
        process_manual_mega_tests(
            private_key_b64=private_b64,
            adapter=_ForbidAdapter(),
            now_utc=datetime(2026, 4, 10, 12, 0),
        )

    execution.refresh_from_db()
    link.refresh_from_db()
    schedule.refresh_from_db()
    assert execution.status == Execution.STATUS_QUEUED
    assert execution.overall_outcome == Execution.OUTCOME_PENDING
    assert link.automation_state == MegaLink.AUTOMATION_SCHEDULED
    assert schedule.last_attempted_local_period == ""
    assert schedule.last_successful_scheduled_run_at is None


@pytest.mark.django_db
def test_manual_worker_confirmed_across_schedule_states_and_subsequent_scheduled_run(
    caplog,
):
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    save_now = datetime(2026, 4, 1, 8, 0, tzinfo=dt_timezone.utc)
    manual_now = datetime(2026, 4, 10, 12, 0, tzinfo=dt_timezone.utc)
    prior_success_at = datetime(2026, 3, 15, 9, 0, tzinfo=dt_timezone.utc)

    # (a) No schedule
    canary_a_email = "manual-no-sched@example.test"
    canary_a_secret = "ManualNoSchedSecret!2026"
    link_none = _create_link(
        owner, public_b64, email=canary_a_email, password=canary_a_secret
    )
    _verify_link(owner, link_none, private_b64=private_b64)
    exec_none = request_manual_mega_test(owner, link_id=link_none.pk)

    # (b) Disabled schedule
    canary_b_email = "manual-disabled-sched@example.test"
    canary_b_secret = "ManualDisabledSecret!2026"
    link_disabled, sched_disabled = _setup_verified_link_with_schedule(
        owner,
        public_b64,
        private_b64,
        email=canary_b_email,
        password=canary_b_secret,
        enable=False,
        save_now_utc=save_now,
    )
    Schedule.objects.filter(pk=sched_disabled.pk).update(
        last_attempted_local_period="2026-03",
        last_successful_scheduled_run_at=prior_success_at,
    )
    sched_disabled.refresh_from_db()
    disabled_snap = _schedule_snapshot(sched_disabled)
    exec_disabled = request_manual_mega_test(owner, link_id=link_disabled.pk)

    # (c) Enabled schedule with prior period/timestamp
    canary_c_email = "manual-enabled-sched@example.test"
    canary_c_secret = "ManualEnabledSecret!2026"
    link_enabled, sched_enabled = _setup_verified_link_with_schedule(
        owner,
        public_b64,
        private_b64,
        email=canary_c_email,
        password=canary_c_secret,
        enable=True,
        preferred_day=15,
        time_zone="UTC",
        save_now_utc=save_now,
    )
    Schedule.objects.filter(pk=sched_enabled.pk).update(
        last_attempted_local_period="2026-03",
        last_successful_scheduled_run_at=prior_success_at,
    )
    sched_enabled.refresh_from_db()
    enabled_snap = _schedule_snapshot(sched_enabled)
    due_at = sched_enabled.next_due_at
    assert due_at is not None
    exec_enabled = request_manual_mega_test(owner, link_id=link_enabled.pk)

    adapter = SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED)
    with caplog.at_level(logging.INFO, logger="megalogin.activity.security"):
        summary = process_manual_mega_tests(
            private_key_b64=private_b64,
            adapter=adapter,
            now_utc=manual_now,
        )

    assert summary["reconciled_stale"] == 0
    assert summary["processed"] == 3
    assert summary["cancelled"] == 0
    assert len(summary["outcomes"]) == 3
    assert adapter.open_sessions == frozenset()

    for exec_row in (exec_none, exec_disabled, exec_enabled):
        exec_row.refresh_from_db()
        assert exec_row.kind == Execution.KIND_MANUAL_TEST
        assert exec_row.effective_local_period == ""
        assert exec_row.due_at is None
        assert exec_row.schedule_revision is None
        assert exec_row.status == Execution.STATUS_COMPLETED
        assert exec_row.signin_outcome == Execution.SIGNIN_CONFIRMED
        assert exec_row.signout_outcome == Execution.SIGNOUT_CONFIRMED
        assert exec_row.overall_outcome == Execution.OUTCOME_SUCCESSFUL
        assert exec_row.failure_code == ""
        assert exec_row.stale_credential_result is False
        assert exec_row.claimed_at == manual_now
        assert exec_row.finished_at == manual_now

    link_none.refresh_from_db()
    link_disabled.refresh_from_db()
    link_enabled.refresh_from_db()
    sched_disabled.refresh_from_db()
    sched_enabled.refresh_from_db()

    assert link_none.automation_state == MegaLink.AUTOMATION_DISABLED
    assert link_disabled.automation_state == MegaLink.AUTOMATION_DISABLED
    assert link_enabled.automation_state == MegaLink.AUTOMATION_SCHEDULED
    assert _schedule_snapshot(sched_disabled) == disabled_snap
    assert _schedule_snapshot(sched_enabled) == enabled_snap

    completed_logs = [
        r
        for r in caplog.records
        if r.name == "megalogin.activity.security"
        and "event=mega_manual_test_completed" in r.getMessage()
    ]
    assert len(completed_logs) == 3
    assert all(r.levelname == "INFO" for r in completed_logs)
    for record in caplog.records:
        msg = record.getMessage()
        for forbidden in (
            canary_a_email,
            canary_a_secret,
            canary_b_email,
            canary_b_secret,
            canary_c_email,
            canary_c_secret,
            private_b64,
            "sim-sess-",
        ):
            assert forbidden not in msg

    # Subsequent scheduled run in the same month (2026-04) still executes normally
    sched_summary = process_scheduled_mega_runs(
        private_key_b64=private_b64,
        adapter=adapter,
        link_id=link_enabled.pk,
        now_utc=due_at,
    )
    assert sched_summary["processed"] == 1
    assert adapter.open_sessions == frozenset()
    sched_enabled.refresh_from_db()
    assert sched_enabled.last_attempted_local_period == "2026-04"
    assert sched_enabled.last_successful_scheduled_run_at == due_at
    assert sched_enabled.effective_local_period == "2026-05"


@pytest.mark.django_db
def test_manual_worker_ignores_scheduled_rows_and_skips_busy_links():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    now = datetime(2026, 4, 15, 9, 0, tzinfo=dt_timezone.utc)

    # 1. Queued scheduled execution (untouched by manual worker)
    link_sched, sched = _setup_verified_link_with_schedule(
        owner,
        public_b64,
        private_b64,
        email="queued-sched@example.test",
    )
    queued_sched_exec = Execution.objects.create(
        link=link_sched,
        kind=Execution.KIND_SCHEDULED,
        effective_local_period="2026-04",
        due_at=datetime(2026, 4, 15, 9, 0, tzinfo=dt_timezone.utc),
        credential_version=1,
        schedule_revision=sched.schedule_revision,
        status=Execution.STATUS_QUEUED,
    )

    # 2. Queued manual test on a link marked AUTOMATION_IN_PROGRESS
    link_in_prog = _create_link(owner, public_b64, email="in-prog@example.test")
    _verify_link(owner, link_in_prog, private_b64=private_b64)
    manual_in_prog = request_manual_mega_test(owner, link_id=link_in_prog.pk)
    MegaLink.objects.filter(pk=link_in_prog.pk).update(
        automation_state=MegaLink.AUTOMATION_IN_PROGRESS
    )

    # 3. Queued manual test on a link that also has an active MegaVerificationAttempt
    link_verif = _create_link(owner, public_b64, email="busy-verif@example.test")
    _verify_link(owner, link_verif, private_b64=private_b64)
    manual_verif = request_manual_mega_test(owner, link_id=link_verif.pk)
    link_verif.verification_attempts.create(
        credential_version=1,
        status="queued",
    )

    summary = process_manual_mega_tests(
        private_key_b64=private_b64,
        adapter=_ForbidAdapter(),
        now_utc=now,
    )
    assert summary == {
        "reconciled_stale": 0,
        "processed": 0,
        "cancelled": 0,
        "outcomes": [],
    }

    queued_sched_exec.refresh_from_db()
    manual_in_prog.refresh_from_db()
    manual_verif.refresh_from_db()
    assert queued_sched_exec.status == Execution.STATUS_QUEUED
    assert manual_in_prog.status == Execution.STATUS_QUEUED
    assert manual_verif.status == Execution.STATUS_QUEUED


@pytest.mark.django_db(transaction=True)
def test_manual_worker_pre_claim_and_pre_signin_cancellations(monkeypatch, caplog):
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    now = datetime(2026, 4, 10, 12, 0, tzinfo=dt_timezone.utc)

    # 1. Pre-claim cancellation: credentials superseded after queueing
    link_sup = _create_link(owner, public_b64, email="preclaim-sup@example.test")
    _verify_link(owner, link_sup, private_b64=private_b64)
    exec_sup = request_manual_mega_test(owner, link_id=link_sup.pk)
    MegaLink.objects.filter(pk=link_sup.pk).update(
        current_credential_version=2,
        verification_state=MegaLink.VERIFICATION_PENDING,
        verified_at=None,
        verified_credential_version=None,
    )

    # 2. Pre-claim cancellation: verification reset after queueing
    link_unver = _create_link(owner, public_b64, email="preclaim-unver@example.test")
    _verify_link(owner, link_unver, private_b64=private_b64)
    exec_unver = request_manual_mega_test(owner, link_id=link_unver.pk)
    MegaLink.objects.filter(pk=link_unver.pk).update(
        verification_state=MegaLink.VERIFICATION_PENDING,
        verified_at=None,
        verified_credential_version=None,
    )

    with caplog.at_level(logging.INFO, logger="megalogin.activity.security"):
        preclaim_summary = process_manual_mega_tests(
            private_key_b64=private_b64,
            adapter=_ForbidAdapter(),
            now_utc=now,
        )

    assert preclaim_summary["processed"] == 0
    assert preclaim_summary["cancelled"] == 2
    assert {o["failure_code"] for o in preclaim_summary["outcomes"]} == {
        "credentials_superseded",
        "verification_required",
    }

    exec_sup.refresh_from_db()
    exec_unver.refresh_from_db()
    assert exec_sup.status == Execution.STATUS_CANCELLED
    assert exec_sup.overall_outcome == Execution.OUTCOME_CANCELLED
    assert exec_sup.failure_code == "credentials_superseded"
    assert exec_sup.stale_credential_result is True
    assert exec_sup.finished_at == now

    assert exec_unver.status == Execution.STATUS_CANCELLED
    assert exec_unver.overall_outcome == Execution.OUTCOME_CANCELLED
    assert exec_unver.failure_code == "verification_required"
    assert exec_unver.stale_credential_result is False
    assert exec_unver.finished_at == now

    cancelled_logs = [
        r
        for r in caplog.records
        if r.name == "megalogin.activity.security"
        and "event=mega_manual_test_cancelled" in r.getMessage()
    ]
    assert len(cancelled_logs) == 2

    # 3. Direct _revalidate_manual_before_signin contract (eligibility_missing + disabled schedule OK)
    link_ok, sched_ok = _setup_verified_link_with_schedule(
        owner,
        public_b64,
        private_b64,
        email="reval-disabled@example.test",
        enable=False,
    )
    cred_ok = MegaCredential.objects.get(link=link_ok)
    claim_tok = uuid.uuid4()
    exec_running = Execution.objects.create(
        link=link_ok,
        kind=Execution.KIND_MANUAL_TEST,
        credential_version=1,
        status=Execution.STATUS_RUNNING,
        claim_token=claim_tok,
        claimed_at=now,
    )
    claimed_ok = _ClaimedManualTest(
        execution_id=exec_running.pk,
        claim_token=claim_tok,
        owner_id=owner.pk,
        link_id=link_ok.pk,
        normalized_identifier=link_ok.normalized_identifier,
        credential_version=1,
        key_version=cred_ok.key_version,
        ciphertext=bytes(cred_ok.ciphertext),
    )
    assert _revalidate_manual_before_signin(claimed_ok) is None

    ineligible_mem = MegaLink.objects.get(pk=link_ok.pk)
    ineligible_mem.eligibility_confirmed_at = None  # type: ignore[assignment]
    with monkeypatch.context() as mp:
        mp.setattr(
            MegaLink.objects,
            "filter",
            lambda **kwargs: type("_QS", (), {"first": lambda self: ineligible_mem})(),
        )
        assert _revalidate_manual_before_signin(claimed_ok) == "eligibility_missing"
    Execution.objects.filter(pk=exec_running.pk).delete()

    # 4. Pre-signin mutations after claim (rotate, unverify, remove, claim_lost)
    real_decrypt = mega_worker_service.decrypt_credential_envelope
    for mutation, expected_code in (
        ("rotate", "credentials_superseded"),
        ("unverify", "verification_required"),
        ("remove", "link_removed"),
        ("claim_lost", "worker_interrupted"),
    ):
        link_m = _create_link(
            owner,
            public_b64,
            email=f"presignin-{mutation}@example.test",
        )
        _verify_link(owner, link_m, private_b64=private_b64)
        exec_m = request_manual_mega_test(owner, link_id=link_m.pk)

        def _mutating_decrypt(*args, _mutation=mutation, _link=link_m, **kwargs):
            res = real_decrypt(*args, **kwargs)

            def _mutate() -> None:
                close_old_connections()
                try:
                    if _mutation == "rotate":
                        with override_settings(
                            CREDENTIAL_PUBLIC_KEY=public_b64,
                            CREDENTIAL_KEY_VERSION="kv-f05-2",
                        ):
                            update_mega_link_credentials(
                                owner,
                                link_id=_link.pk,
                                new_password="SyntheticRotatedPre!2",
                            )
                    elif _mutation == "unverify":
                        MegaLink.objects.filter(pk=_link.pk).update(
                            verification_state=MegaLink.VERIFICATION_PENDING,
                            verified_at=None,
                            verified_credential_version=None,
                        )
                    elif _mutation == "remove":
                        remove_mega_link(owner, link_id=_link.pk)
                    elif _mutation == "claim_lost":
                        reconciled = reconcile_stale_executions(
                            now_utc=now + timedelta(seconds=1000),
                            max_age_seconds=900,
                            link_id=_link.pk,
                        )
                        assert reconciled == 1
                finally:
                    close_old_connections()

            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(_mutate).result()
            return res

        with monkeypatch.context() as mp:
            mp.setattr(
                mega_worker_service,
                "decrypt_credential_envelope",
                _mutating_decrypt,
            )
            res_summary = process_manual_mega_tests(
                private_key_b64=private_b64,
                adapter=_ForbidAdapter(),
                link_id=link_m.pk,
                now_utc=now,
            )

        if mutation == "claim_lost":
            assert res_summary["processed"] == 0
            assert res_summary["cancelled"] == 0
            exec_m.refresh_from_db()
            assert exec_m.overall_outcome == Execution.OUTCOME_UNCONFIRMED
            assert exec_m.failure_code == "worker_interrupted"
        elif mutation == "remove":
            assert res_summary["cancelled"] == 1
            assert res_summary["outcomes"][0]["link_removed"] == "true"
            assert not Execution.objects.filter(pk=exec_m.pk).exists()
        else:
            assert res_summary["cancelled"] == 1
            assert res_summary["outcomes"][0]["overall_outcome"] == "cancelled"
            assert res_summary["outcomes"][0]["failure_code"] == expected_code
            exec_m.refresh_from_db()
            assert exec_m.status == Execution.STATUS_CANCELLED
            assert exec_m.signin_outcome == Execution.SIGNIN_NOT_ATTEMPTED
            assert exec_m.signout_outcome == Execution.SIGNOUT_NOT_ATTEMPTED
            assert exec_m.failure_code == expected_code


@pytest.mark.django_db
@pytest.mark.parametrize("schedule_mode", ["enabled", "disabled"])
@pytest.mark.parametrize(
    (
        "scenario",
        "expected_signin",
        "expected_signout",
        "expected_overall",
        "expected_failure_code",
        "expected_verification",
        "expected_enabled_automation",
        "expected_enabled_sched_after",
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
def test_manual_worker_adverse_outcomes_and_option_a_schedule_policy(
    schedule_mode,
    scenario,
    expected_signin,
    expected_signout,
    expected_overall,
    expected_failure_code,
    expected_verification,
    expected_enabled_automation,
    expected_enabled_sched_after,
    expected_log_level,
    caplog,
):
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    canary_email = f"adverse-m-{schedule_mode}-{scenario.value}@example.test"
    canary_secret = f"AdverseManual-{schedule_mode}-{scenario.value}!2026"
    save_now = datetime(2026, 4, 1, 8, 0, tzinfo=dt_timezone.utc)
    prior_success_at = datetime(2026, 3, 15, 9, 0, tzinfo=dt_timezone.utc)
    manual_now = datetime(2026, 4, 10, 12, 0, tzinfo=dt_timezone.utc)

    link, schedule = _setup_verified_link_with_schedule(
        owner,
        public_b64,
        private_b64,
        email=canary_email,
        password=canary_secret,
        enable=(schedule_mode == "enabled"),
        save_now_utc=save_now,
    )
    Schedule.objects.filter(pk=schedule.pk).update(
        last_attempted_local_period="2026-03",
        last_successful_scheduled_run_at=prior_success_at,
    )
    schedule.refresh_from_db()
    initial_due = schedule.next_due_at
    initial_period = schedule.effective_local_period
    initial_rev = schedule.schedule_revision

    request_manual_mega_test(owner, link_id=link.pk)
    adapter = SimulatedMegaAdapter(default_scenario=scenario)
    with caplog.at_level(logging.INFO, logger="megalogin.activity.security"):
        summary = process_manual_mega_tests(
            private_key_b64=private_b64,
            adapter=adapter,
            link_id=link.pk,
            now_utc=manual_now,
        )

    assert summary["processed"] == 1
    assert summary["cancelled"] == 0
    assert summary["outcomes"][0]["overall_outcome"] == expected_overall

    execution = Execution.objects.get(link=link, kind=Execution.KIND_MANUAL_TEST)
    link.refresh_from_db()
    schedule.refresh_from_db()

    assert execution.status == Execution.STATUS_COMPLETED
    assert execution.signin_outcome == expected_signin
    assert execution.signout_outcome == expected_signout
    assert execution.overall_outcome == expected_overall
    assert execution.failure_code == expected_failure_code
    assert execution.stale_credential_result is False
    assert execution.finished_at == manual_now

    assert link.verification_state == expected_verification
    if expected_verification == MegaLink.VERIFICATION_VERIFIED:
        assert link.verified_at is not None
        assert link.verified_credential_version == 1
    else:
        assert link.verified_at is None
        assert link.verified_credential_version is None

    # Schedule history is NEVER modified by manual tests
    assert schedule.last_attempted_local_period == "2026-03"
    assert schedule.last_successful_scheduled_run_at == prior_success_at

    if schedule_mode == "disabled":
        assert link.automation_state == MegaLink.AUTOMATION_DISABLED
        assert schedule.is_enabled is False
        assert schedule.next_due_at is None
        assert schedule.effective_local_period == ""
        assert schedule.schedule_revision == initial_rev
    else:
        assert link.automation_state == expected_enabled_automation
        assert schedule.is_enabled is expected_enabled_sched_after
        if expected_enabled_sched_after:
            assert schedule.next_due_at == initial_due
            assert schedule.effective_local_period == initial_period
            assert schedule.schedule_revision == initial_rev
        else:
            assert schedule.next_due_at is None
            assert schedule.effective_local_period == ""
            assert schedule.schedule_revision == initial_rev + 1

    if scenario is SimulatedScenario.ACCOUNT_MISMATCH:
        assert adapter.open_sessions == frozenset()

    completed_logs = [
        r
        for r in caplog.records
        if r.name == "megalogin.activity.security"
        and "event=mega_manual_test_completed" in r.getMessage()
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
@pytest.mark.parametrize("schedule_mode", ["enabled", "disabled"])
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
def test_manual_worker_account_mismatch_with_bad_signout(
    schedule_mode,
    signout_outcome,
    expected_signout,
    signout_code,
    caplog,
):
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    canary_email = f"mismatch-m-{schedule_mode}-{signout_code}@example.test"
    canary_secret = f"MismatchManualSecret-{signout_code}!2026"
    link, schedule = _setup_verified_link_with_schedule(
        owner,
        public_b64,
        private_b64,
        email=canary_email,
        password=canary_secret,
        enable=(schedule_mode == "enabled"),
    )
    request_manual_mega_test(owner, link_id=link.pk)
    manual_now = datetime(2026, 4, 10, 12, 0, tzinfo=dt_timezone.utc)

    class _MismatchAndBadSignOutAdapter:
        def sign_in(self, *, account_identifier: str, secret: str) -> SignInResult:
            del account_identifier, secret
            return SignInResult(
                outcome=SignInOutcome.CONFIRMED,
                account_identifier="wrong-account@example.test",
                session_handle="sim-sess-manual-mismatch-001",
            )

        def sign_out(self, *, session_handle: str) -> SignOutResult:
            del session_handle
            return SignOutResult(
                outcome=signout_outcome,
                failure_code=signout_code,
            )

    with caplog.at_level(logging.INFO, logger="megalogin.activity.security"):
        summary = process_manual_mega_tests(
            private_key_b64=private_b64,
            adapter=_MismatchAndBadSignOutAdapter(),
            link_id=link.pk,
            now_utc=manual_now,
        )

    assert summary["processed"] == 1
    exec_row = Execution.objects.get(link=link, kind=Execution.KIND_MANUAL_TEST)
    link.refresh_from_db()
    schedule.refresh_from_db()

    assert exec_row.signin_outcome == Execution.SIGNIN_CONFIRMED
    assert exec_row.signout_outcome == expected_signout
    assert exec_row.overall_outcome == Execution.OUTCOME_FAILED
    assert exec_row.failure_code == "account_mismatch"
    assert link.verification_state == MegaLink.VERIFICATION_PENDING
    assert link.verified_at is None
    assert link.verified_credential_version is None
    if schedule_mode == "enabled":
        assert link.automation_state == MegaLink.AUTOMATION_PAUSED
        assert schedule.is_enabled is False
    else:
        assert link.automation_state == MegaLink.AUTOMATION_DISABLED
        assert schedule.is_enabled is False

    completed_logs = [
        r
        for r in caplog.records
        if r.name == "megalogin.activity.security"
        and "event=mega_manual_test_completed" in r.getMessage()
    ]
    assert len(completed_logs) == 1
    assert completed_logs[0].levelname == "ERROR"
    for record in caplog.records:
        msg = record.getMessage()
        assert canary_email not in msg
        assert canary_secret not in msg
        assert "sim-sess-" not in msg


@pytest.mark.django_db
@pytest.mark.parametrize("schedule_mode", ["enabled", "disabled"])
def test_manual_worker_crypto_errors_and_unexpected_adapter_exceptions(
    schedule_mode, caplog
):
    public_b64, private_b64 = _generate_keypair_b64()
    _, wrong_private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    manual_now = datetime(2026, 4, 10, 12, 0, tzinfo=dt_timezone.utc)
    enabled = schedule_mode == "enabled"

    # 1. CryptoError (wrong private key)
    link_crypto, sched_crypto = _setup_verified_link_with_schedule(
        owner,
        public_b64,
        private_b64,
        email=f"manual-crypto-{schedule_mode}@example.test",
        enable=enabled,
    )
    request_manual_mega_test(owner, link_id=link_crypto.pk)
    with caplog.at_level(logging.INFO, logger="megalogin.activity.security"):
        process_manual_mega_tests(
            private_key_b64=wrong_private_b64,
            adapter=_ForbidAdapter(),
            link_id=link_crypto.pk,
            now_utc=manual_now,
        )
    exec_crypto = Execution.objects.get(
        link=link_crypto, kind=Execution.KIND_MANUAL_TEST
    )
    link_crypto.refresh_from_db()
    sched_crypto.refresh_from_db()
    assert exec_crypto.signin_outcome == Execution.SIGNIN_NOT_ATTEMPTED
    assert exec_crypto.signout_outcome == Execution.SIGNOUT_NOT_ATTEMPTED
    assert exec_crypto.overall_outcome == Execution.OUTCOME_FAILED
    assert exec_crypto.failure_code == "credential_decryption_failed"
    assert link_crypto.verification_state == MegaLink.VERIFICATION_PENDING
    assert link_crypto.automation_state == (
        MegaLink.AUTOMATION_PAUSED if enabled else MegaLink.AUTOMATION_DISABLED
    )
    assert sched_crypto.is_enabled is False

    # 2. CredentialEnvelopeBindingError (swapped ciphertext)
    link_bind, sched_bind = _setup_verified_link_with_schedule(
        owner,
        public_b64,
        private_b64,
        email=f"manual-bind-{schedule_mode}@example.test",
        enable=enabled,
    )
    cred_other = MegaCredential.objects.get(link=link_crypto)
    MegaCredential.objects.filter(link=link_bind).update(
        ciphertext=bytes(cred_other.ciphertext)
    )
    request_manual_mega_test(owner, link_id=link_bind.pk)
    process_manual_mega_tests(
        private_key_b64=private_b64,
        adapter=_ForbidAdapter(),
        link_id=link_bind.pk,
        now_utc=manual_now,
    )
    exec_bind = Execution.objects.get(link=link_bind, kind=Execution.KIND_MANUAL_TEST)
    link_bind.refresh_from_db()
    sched_bind.refresh_from_db()
    assert exec_bind.failure_code == "credential_binding_mismatch"
    assert exec_bind.overall_outcome == Execution.OUTCOME_FAILED
    assert link_bind.verification_state == MegaLink.VERIFICATION_PENDING
    assert link_bind.automation_state == (
        MegaLink.AUTOMATION_PAUSED if enabled else MegaLink.AUTOMATION_DISABLED
    )
    assert sched_bind.is_enabled is False

    # 3. Unexpected exception in sign_in -> leaves MegaLink and Schedule untouched
    class _ExplodingSignInAdapter:
        def sign_in(self, *, account_identifier: str, secret: str) -> SignInResult:
            raise RuntimeError(f"boom {account_identifier} {secret}")

        def sign_out(self, *, session_handle: str) -> SignOutResult:
            raise AssertionError("sign_out must not be called")

    link_ex_in, sched_ex_in = _setup_verified_link_with_schedule(
        owner,
        public_b64,
        private_b64,
        email=f"manual-ex-in-{schedule_mode}@example.test",
        enable=enabled,
    )
    sched_snap_in = _schedule_snapshot(sched_ex_in)
    request_manual_mega_test(owner, link_id=link_ex_in.pk)
    process_manual_mega_tests(
        private_key_b64=private_b64,
        adapter=_ExplodingSignInAdapter(),
        link_id=link_ex_in.pk,
        now_utc=manual_now,
    )
    exec_ex_in = Execution.objects.get(link=link_ex_in, kind=Execution.KIND_MANUAL_TEST)
    link_ex_in.refresh_from_db()
    sched_ex_in.refresh_from_db()
    assert exec_ex_in.signin_outcome == Execution.SIGNIN_UNKNOWN
    assert exec_ex_in.signout_outcome == Execution.SIGNOUT_NOT_ATTEMPTED
    assert exec_ex_in.overall_outcome == Execution.OUTCOME_UNCONFIRMED
    assert exec_ex_in.failure_code == "unknown_error"
    assert link_ex_in.verification_state == MegaLink.VERIFICATION_VERIFIED
    assert link_ex_in.automation_state == (
        MegaLink.AUTOMATION_SCHEDULED if enabled else MegaLink.AUTOMATION_DISABLED
    )
    assert _schedule_snapshot(sched_ex_in) == sched_snap_in

    # 4. Unexpected exception in sign_out -> confirmed/unconfirmed/unconfirmed, stays verified, pauses only if enabled
    class _ExplodingSignOutAdapter:
        def sign_in(self, *, account_identifier: str, secret: str) -> SignInResult:
            del secret
            return SignInResult(
                outcome=SignInOutcome.CONFIRMED,
                session_handle="sim-sess-manual-explode-out",
                account_identifier=account_identifier,
            )

        def sign_out(self, *, session_handle: str) -> SignOutResult:
            raise RuntimeError(f"signout boom {session_handle}")

    link_ex_out, sched_ex_out = _setup_verified_link_with_schedule(
        owner,
        public_b64,
        private_b64,
        email=f"manual-ex-out-{schedule_mode}@example.test",
        enable=enabled,
    )
    request_manual_mega_test(owner, link_id=link_ex_out.pk)
    process_manual_mega_tests(
        private_key_b64=private_b64,
        adapter=_ExplodingSignOutAdapter(),
        link_id=link_ex_out.pk,
        now_utc=manual_now,
    )
    exec_ex_out = Execution.objects.get(
        link=link_ex_out, kind=Execution.KIND_MANUAL_TEST
    )
    link_ex_out.refresh_from_db()
    sched_ex_out.refresh_from_db()
    assert exec_ex_out.signin_outcome == Execution.SIGNIN_CONFIRMED
    assert exec_ex_out.signout_outcome == Execution.SIGNOUT_UNCONFIRMED
    assert exec_ex_out.overall_outcome == Execution.OUTCOME_UNCONFIRMED
    assert exec_ex_out.failure_code == "signout_unconfirmed"
    assert link_ex_out.verification_state == MegaLink.VERIFICATION_VERIFIED
    assert link_ex_out.automation_state == (
        MegaLink.AUTOMATION_PAUSED if enabled else MegaLink.AUTOMATION_DISABLED
    )
    assert sched_ex_out.is_enabled is False

    for record in caplog.records:
        msg = record.getMessage()
        assert "sim-sess-" not in msg
        assert f"manual-ex-in-{schedule_mode}@example.test" not in msg
        assert f"manual-ex-out-{schedule_mode}@example.test" not in msg


@pytest.mark.django_db(transaction=True)
def test_manual_worker_holds_zero_open_db_transactions_during_adapter_calls():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    link = _create_link(owner, public_b64, email="no-tx-manual@example.test")
    _verify_link(owner, link, private_b64=private_b64)
    request_manual_mega_test(owner, link_id=link.pk)
    manual_now = datetime(2026, 4, 10, 12, 0, tzinfo=dt_timezone.utc)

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

    summary = process_manual_mega_tests(
        private_key_b64=private_b64,
        adapter=_TxCheckingAdapter(),
        link_id=link.pk,
        now_utc=manual_now,
    )
    assert summary["processed"] == 1
    assert observed_states == [
        ("sign_in", False, TransactionStatus.IDLE),
        ("sign_out", False, TransactionStatus.IDLE),
    ]
    assert inner.open_sessions == frozenset()


@pytest.mark.django_db(transaction=True)
def test_manual_worker_mid_flight_credential_update_and_schedule_disable():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    manual_now = datetime(2026, 4, 10, 12, 0, tzinfo=dt_timezone.utc)

    # 1. Mid-flight credential update -> closes session, stale_credential_result=True
    link_rot, sched_rot = _setup_verified_link_with_schedule(
        owner,
        public_b64,
        private_b64,
        email="mid-rot-manual@example.test",
        enable=True,
    )
    request_manual_mega_test(owner, link_id=link_rot.pk)

    inner_rot = SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED)
    rot_sign_out_called = False

    class _RotateMidFlightAdapter:
        def sign_in(self, *, account_identifier: str, secret: str) -> SignInResult:
            res = inner_rot.sign_in(
                account_identifier=account_identifier, secret=secret
            )

            def _rotate() -> None:
                close_old_connections()
                try:
                    with override_settings(
                        CREDENTIAL_PUBLIC_KEY=public_b64,
                        CREDENTIAL_KEY_VERSION="kv-f05-2",
                    ):
                        update_mega_link_credentials(
                            owner,
                            link_id=link_rot.pk,
                            new_password="SyntheticManualRotate!2",
                        )
                finally:
                    close_old_connections()

            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(_rotate).result()
            return res

        def sign_out(self, *, session_handle: str) -> SignOutResult:
            nonlocal rot_sign_out_called
            rot_sign_out_called = True
            return inner_rot.sign_out(session_handle=session_handle)

    rot_summary = process_manual_mega_tests(
        private_key_b64=private_b64,
        adapter=_RotateMidFlightAdapter(),
        link_id=link_rot.pk,
        now_utc=manual_now,
    )
    assert rot_summary["processed"] == 1
    assert rot_sign_out_called is True
    assert inner_rot.open_sessions == frozenset()

    exec_rot = Execution.objects.get(link=link_rot, kind=Execution.KIND_MANUAL_TEST)
    link_rot.refresh_from_db()
    sched_rot.refresh_from_db()
    assert exec_rot.status == Execution.STATUS_COMPLETED
    assert exec_rot.overall_outcome == Execution.OUTCOME_SUCCESSFUL
    assert exec_rot.stale_credential_result is True
    assert link_rot.current_credential_version == 2
    assert link_rot.verification_state == MegaLink.VERIFICATION_PENDING
    assert link_rot.automation_state == MegaLink.AUTOMATION_DISABLED
    assert sched_rot.is_enabled is False

    # 2. Mid-flight owner schedule disable -> closes session, completes successful, keeps schedule disabled
    link_dis, sched_dis = _setup_verified_link_with_schedule(
        owner,
        public_b64,
        private_b64,
        email="mid-dis-manual@example.test",
        enable=True,
    )
    request_manual_mega_test(owner, link_id=link_dis.pk)
    inner_dis = SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED)

    class _DisableMidFlightAdapter:
        def sign_in(self, *, account_identifier: str, secret: str) -> SignInResult:
            res = inner_dis.sign_in(
                account_identifier=account_identifier, secret=secret
            )

            def _disable() -> None:
                close_old_connections()
                try:
                    disable_mega_link_schedule(owner, link_id=link_dis.pk)
                finally:
                    close_old_connections()

            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(_disable).result()
            return res

        def sign_out(self, *, session_handle: str) -> SignOutResult:
            return inner_dis.sign_out(session_handle=session_handle)

    dis_summary = process_manual_mega_tests(
        private_key_b64=private_b64,
        adapter=_DisableMidFlightAdapter(),
        link_id=link_dis.pk,
        now_utc=manual_now,
    )
    assert dis_summary["processed"] == 1
    assert inner_dis.open_sessions == frozenset()

    exec_dis = Execution.objects.get(link=link_dis, kind=Execution.KIND_MANUAL_TEST)
    link_dis.refresh_from_db()
    sched_dis.refresh_from_db()
    assert exec_dis.status == Execution.STATUS_COMPLETED
    assert exec_dis.overall_outcome == Execution.OUTCOME_SUCCESSFUL
    assert exec_dis.stale_credential_result is False
    assert link_dis.verification_state == MegaLink.VERIFICATION_VERIFIED
    assert link_dis.automation_state == MegaLink.AUTOMATION_DISABLED
    assert sched_dis.is_enabled is False
    assert sched_dis.next_due_at is None


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("scenario", "expected_log_level"),
    [
        (SimulatedScenario.CONFIRMED, "INFO"),
        (SimulatedScenario.SIGNOUT_FAILED, "ERROR"),
    ],
)
def test_manual_worker_mid_flight_unlink_closes_session_without_recreating_rows(
    scenario, expected_log_level, caplog
):
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    canary_email = f"mid-unlink-manual-{scenario.value}@example.test"
    canary_secret = "MidUnlinkManualSecret!2026"
    link, _ = _setup_verified_link_with_schedule(
        owner,
        public_b64,
        private_b64,
        email=canary_email,
        password=canary_secret,
        enable=True,
    )
    request_manual_mega_test(owner, link_id=link.pk)
    manual_now = datetime(2026, 4, 10, 12, 0, tzinfo=dt_timezone.utc)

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
        summary = process_manual_mega_tests(
            private_key_b64=private_b64,
            adapter=_UnlinkMidFlightAdapter(),
            link_id=link.pk,
            now_utc=manual_now,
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
        and "event=mega_manual_test_link_removed" in r.getMessage()
    ]
    assert len(removed_logs) == 1
    assert removed_logs[0].levelname == expected_log_level
    assert canary_email not in removed_logs[0].getMessage()
    assert canary_secret not in removed_logs[0].getMessage()
    assert "sim-sess-" not in removed_logs[0].getMessage()


@pytest.mark.django_db(transaction=True)
def test_manual_crash_boundaries_stale_reconciliation_and_late_worker_claim_loss(
    caplog,
):
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    now = datetime(2026, 4, 15, 9, 30, tzinfo=dt_timezone.utc)

    # 1. Fresh running manual test (> cutoff) stays untouched by BOTH workers
    link_fresh = _create_link(owner, public_b64, email="manual-fresh@example.test")
    _verify_link(owner, link_fresh, private_b64=private_b64)
    fresh_exec = Execution.objects.create(
        link=link_fresh,
        kind=Execution.KIND_MANUAL_TEST,
        credential_version=1,
        status=Execution.STATUS_RUNNING,
        claim_token=uuid.uuid4(),
        claimed_at=now - timedelta(seconds=60),
    )

    # 2. Stale running manual test on disabled-schedule link -> stays disabled
    link_stale_dis, sched_stale_dis = _setup_verified_link_with_schedule(
        owner,
        public_b64,
        private_b64,
        email="manual-stale-dis@example.test",
        enable=False,
    )
    stale_exec_dis = Execution.objects.create(
        link=link_stale_dis,
        kind=Execution.KIND_MANUAL_TEST,
        credential_version=1,
        status=Execution.STATUS_RUNNING,
        claim_token=uuid.uuid4(),
        claimed_at=now - timedelta(seconds=900),
    )

    # 3. Stale running manual test on enabled-schedule link -> pauses & suspends under Option A
    link_stale_en, sched_stale_en = _setup_verified_link_with_schedule(
        owner,
        public_b64,
        private_b64,
        email="manual-stale-en@example.test",
        enable=True,
    )
    stale_exec_en = Execution.objects.create(
        link=link_stale_en,
        kind=Execution.KIND_MANUAL_TEST,
        credential_version=1,
        status=Execution.STATUS_RUNNING,
        claim_token=uuid.uuid4(),
        claimed_at=now - timedelta(seconds=900),
    )

    # 4. Stale running manual test with rotated credentials -> stale_credential_result=True
    link_stale_rot, sched_stale_rot = _setup_verified_link_with_schedule(
        owner,
        public_b64,
        private_b64,
        email="manual-stale-rot@example.test",
        enable=True,
    )
    stale_exec_rot = Execution.objects.create(
        link=link_stale_rot,
        kind=Execution.KIND_MANUAL_TEST,
        credential_version=1,
        status=Execution.STATUS_RUNNING,
        claim_token=uuid.uuid4(),
        claimed_at=now - timedelta(seconds=900),
    )
    with override_settings(
        CREDENTIAL_PUBLIC_KEY=public_b64,
        CREDENTIAL_KEY_VERSION="kv-f05-2",
    ):
        update_mega_link_credentials(
            owner,
            link_id=link_stale_rot.pk,
            new_password="SyntheticManualRotated!2",
        )

    with caplog.at_level(logging.INFO, logger="megalogin.activity.security"):
        summary = process_manual_mega_tests(
            private_key_b64=private_b64,
            adapter=_ForbidAdapter(),
            now_utc=now,
            reconcile_stale_seconds=900,
        )

    assert summary == {
        "reconciled_stale": 3,
        "processed": 0,
        "cancelled": 0,
        "outcomes": [],
    }
    fresh_exec.refresh_from_db()
    assert fresh_exec.status == Execution.STATUS_RUNNING

    stale_exec_dis.refresh_from_db()
    link_stale_dis.refresh_from_db()
    sched_stale_dis.refresh_from_db()
    assert stale_exec_dis.status == Execution.STATUS_COMPLETED
    assert stale_exec_dis.signin_outcome == Execution.SIGNIN_UNKNOWN
    assert stale_exec_dis.signout_outcome == Execution.SIGNOUT_UNCONFIRMED
    assert stale_exec_dis.overall_outcome == Execution.OUTCOME_UNCONFIRMED
    assert stale_exec_dis.failure_code == "worker_interrupted"
    assert stale_exec_dis.stale_credential_result is False
    assert link_stale_dis.automation_state == MegaLink.AUTOMATION_DISABLED
    assert sched_stale_dis.is_enabled is False

    stale_exec_en.refresh_from_db()
    link_stale_en.refresh_from_db()
    sched_stale_en.refresh_from_db()
    assert stale_exec_en.overall_outcome == Execution.OUTCOME_UNCONFIRMED
    assert stale_exec_en.failure_code == "worker_interrupted"
    assert link_stale_en.verification_state == MegaLink.VERIFICATION_VERIFIED
    assert link_stale_en.automation_state == MegaLink.AUTOMATION_PAUSED
    assert sched_stale_en.is_enabled is False
    assert sched_stale_en.next_due_at is None

    stale_exec_rot.refresh_from_db()
    assert stale_exec_rot.stale_credential_result is True
    assert stale_exec_rot.failure_code == "worker_interrupted"

    reconciled_logs = [
        r
        for r in caplog.records
        if r.name == "megalogin.activity.security"
        and r.levelname == "ERROR"
        and "event=mega_manual_test_reconciled" in r.getMessage()
    ]
    assert len(reconciled_logs) == 3

    # Follow-up run never auto-replays
    follow_up = process_manual_mega_tests(
        private_key_b64=private_b64,
        adapter=_ForbidAdapter(),
        now_utc=now + timedelta(minutes=5),
    )
    assert follow_up["processed"] == 0
    assert Execution.objects.filter(link=link_stale_en).count() == 1

    # 5. Stale running manual test is ALSO reconciled by process_scheduled_mega_runs
    link_cross, sched_cross = _setup_verified_link_with_schedule(
        owner,
        public_b64,
        private_b64,
        email="manual-stale-cross@example.test",
        enable=True,
    )
    cross_exec = Execution.objects.create(
        link=link_cross,
        kind=Execution.KIND_MANUAL_TEST,
        credential_version=1,
        status=Execution.STATUS_RUNNING,
        claim_token=uuid.uuid4(),
        claimed_at=now - timedelta(seconds=900),
    )
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="megalogin.activity.security"):
        sched_cross_summary = process_scheduled_mega_runs(
            private_key_b64=private_b64,
            adapter=_ForbidAdapter(),
            link_id=link_cross.pk,
            now_utc=now,
            reconcile_stale_seconds=900,
        )
    assert sched_cross_summary["reconciled_stale"] == 1
    assert sched_cross_summary["processed"] == 0
    cross_exec.refresh_from_db()
    link_cross.refresh_from_db()
    sched_cross.refresh_from_db()
    assert cross_exec.overall_outcome == Execution.OUTCOME_UNCONFIRMED
    assert cross_exec.failure_code == "worker_interrupted"
    assert link_cross.automation_state == MegaLink.AUTOMATION_PAUSED
    assert sched_cross.is_enabled is False
    assert any(
        r.name == "megalogin.activity.security"
        and r.levelname == "ERROR"
        and "event=mega_manual_test_reconciled" in r.getMessage()
        and str(cross_exec.pk) in r.getMessage()
        for r in caplog.records
    )

    # 6. Late-waking hung manual-test worker hits claim-loss guard on Transaction 2
    link_late, sched_late = _setup_verified_link_with_schedule(
        owner,
        public_b64,
        private_b64,
        email="manual-late-hung@example.test",
        enable=True,
    )
    request_manual_mega_test(owner, link_id=link_late.pk)
    late_now = datetime(2026, 4, 10, 12, 0, tzinfo=dt_timezone.utc)
    inner = SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED)

    class _HungThenReconciledAdapter:
        def sign_in(self, *, account_identifier: str, secret: str) -> SignInResult:
            res = inner.sign_in(account_identifier=account_identifier, secret=secret)

            def _reconcile_while_hung() -> None:
                close_old_connections()
                try:
                    reconciled = reconcile_stale_executions(
                        now_utc=late_now + timedelta(seconds=1000),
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
        late_summary = process_manual_mega_tests(
            private_key_b64=private_b64,
            adapter=_HungThenReconciledAdapter(),
            link_id=link_late.pk,
            now_utc=late_now,
        )

    assert late_summary["processed"] == 0
    assert inner.open_sessions == frozenset()
    late_exec = Execution.objects.get(link=link_late, kind=Execution.KIND_MANUAL_TEST)
    link_late.refresh_from_db()
    sched_late.refresh_from_db()
    assert late_exec.status == Execution.STATUS_COMPLETED
    assert late_exec.overall_outcome == Execution.OUTCOME_UNCONFIRMED
    assert late_exec.failure_code == "worker_interrupted"
    assert link_late.automation_state == MegaLink.AUTOMATION_PAUSED
    assert sched_late.is_enabled is False
    assert any(
        r.name == "megalogin.activity.security"
        and r.levelname == "WARNING"
        and "event=mega_manual_test_claim_lost" in r.getMessage()
        and str(late_exec.pk) in r.getMessage()
        for r in caplog.records
    )


@pytest.mark.django_db(transaction=True)
def test_manual_concurrent_workers_execute_at_most_once():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    link = _create_link(owner, public_b64, email="concurrent-manual@example.test")
    _verify_link(owner, link, private_b64=private_b64)
    request_manual_mega_test(owner, link_id=link.pk)
    now = datetime(2026, 4, 10, 12, 0, tzinfo=dt_timezone.utc)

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
            return process_manual_mega_tests(
                private_key_b64=private_b64,
                adapter=_CountingAdapter(),
                now_utc=now,
            )
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        summaries = [
            f.result() for f in [pool.submit(_run_worker), pool.submit(_run_worker)]
        ]

    assert sign_in_calls == 1
    assert sum(s["processed"] for s in summaries) == 1
    assert (
        Execution.objects.filter(link=link, kind=Execution.KIND_MANUAL_TEST).count()
        == 1
    )

    follow_up = process_manual_mega_tests(
        private_key_b64=private_b64,
        adapter=_ForbidAdapter(),
        now_utc=now,
    )
    assert follow_up["processed"] == 0


@pytest.mark.django_db
def test_manual_multi_link_independence_across_five_links():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    now = datetime(2026, 4, 10, 12, 0, tzinfo=dt_timezone.utc)

    link_ok_none = _create_link(owner, public_b64, email="multi-m-ok@example.test")
    _verify_link(owner, link_ok_none, private_b64=private_b64)
    request_manual_mega_test(owner, link_id=link_ok_none.pk)

    link_mfa, sched_mfa = _setup_verified_link_with_schedule(
        owner,
        public_b64,
        private_b64,
        email="multi-m-mfa+sim-mfa@example.test",
        enable=True,
    )
    request_manual_mega_test(owner, link_id=link_mfa.pk)

    link_unconf, sched_unconf = _setup_verified_link_with_schedule(
        owner,
        public_b64,
        private_b64,
        email="multi-m-out+sim-signout-unconfirmed@example.test",
        enable=False,
    )
    request_manual_mega_test(owner, link_id=link_unconf.pk)

    link_prov, sched_prov = _setup_verified_link_with_schedule(
        owner,
        public_b64,
        private_b64,
        email="multi-m-prov+sim-provider-error@example.test",
        enable=True,
    )
    prov_snap = _schedule_snapshot(sched_prov)
    request_manual_mega_test(owner, link_id=link_prov.pk)

    link_unqueued, sched_unqueued = _setup_verified_link_with_schedule(
        owner,
        public_b64,
        private_b64,
        email="multi-m-idle@example.test",
        enable=True,
    )

    summary = process_manual_mega_tests(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(),
        now_utc=now,
    )
    assert summary["processed"] == 4
    assert summary["cancelled"] == 0

    for obj in (
        link_ok_none,
        link_mfa,
        sched_mfa,
        link_unconf,
        sched_unconf,
        link_prov,
        sched_prov,
        link_unqueued,
        sched_unqueued,
    ):
        obj.refresh_from_db()

    assert (
        Execution.objects.get(
            link=link_ok_none, kind=Execution.KIND_MANUAL_TEST
        ).overall_outcome
        == Execution.OUTCOME_SUCCESSFUL
    )
    assert link_ok_none.automation_state == MegaLink.AUTOMATION_DISABLED

    assert link_mfa.verification_state == MegaLink.VERIFICATION_AUTH_REQUIRED
    assert link_mfa.automation_state == MegaLink.AUTOMATION_PAUSED
    assert sched_mfa.is_enabled is False

    assert link_unconf.verification_state == MegaLink.VERIFICATION_VERIFIED
    assert link_unconf.automation_state == MegaLink.AUTOMATION_DISABLED
    assert sched_unconf.is_enabled is False

    assert link_prov.verification_state == MegaLink.VERIFICATION_VERIFIED
    assert link_prov.automation_state == MegaLink.AUTOMATION_SCHEDULED
    assert _schedule_snapshot(sched_prov) == prov_snap

    assert Execution.objects.filter(link=link_unqueued).count() == 0
    assert link_unqueued.automation_state == MegaLink.AUTOMATION_SCHEDULED


@pytest.mark.django_db
def test_run_manual_mega_tests_command_validation_rejects_bad_flags_and_roles():
    with override_settings(
        PROCESS_ROLE="web",
        MEGA_MODE="simulated",
        MEGA_LIVE_ENABLED=False,
        MEGA_SCHEDULING_ENABLED=False,
    ):
        with pytest.raises(CommandError):
            call_command("run_manual_mega_tests")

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
                call_command("run_manual_mega_tests")

    with override_settings(
        PROCESS_ROLE="worker",
        CREDENTIAL_PRIVATE_KEY="bad-private-key-canary",
        MEGA_MODE="simulated",
        MEGA_LIVE_ENABLED=False,
        MEGA_SCHEDULING_ENABLED=False,
    ):
        with pytest.raises(CommandError) as exc_info:
            call_command("run_manual_mega_tests")
        assert "bad-private-key-canary" not in str(exc_info.value)

    with override_settings(
        PROCESS_ROLE="worker",
        CREDENTIAL_PRIVATE_KEY=private_b64,
        MEGA_MODE="simulated",
        MEGA_LIVE_ENABLED=False,
        MEGA_SCHEDULING_ENABLED=False,
    ):
        with pytest.raises(CommandError):
            call_command("run_manual_mega_tests", "--link-id=not-a-uuid")
        with pytest.raises(CommandError):
            call_command("run_manual_mega_tests", "--reconcile-stale-seconds=-1")


@pytest.mark.django_db(transaction=True)
def test_run_manual_mega_tests_subprocess_cli_executes_and_sanitizes_output():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    canary_email = "manual-cli-canary@example.test"
    canary_secret = "ManualCliCanarySecret!2026"
    link = _create_link(
        owner,
        public_b64,
        email=canary_email,
        password=canary_secret,
    )
    _verify_link(owner, link, private_b64=private_b64)
    request_manual_mega_test(owner, link_id=link.pk)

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
                f"call_command('run_manual_mega_tests', '--link-id={link.pk}', '--scenario=confirmed')"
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
    assert payload["reconciled_stale"] == 0
    assert payload["cancelled"] == 0
    assert payload["outcomes"][0]["link_id"] == str(link.pk)
    assert payload["outcomes"][0]["overall_outcome"] == "successful"

    combined_output = result.stdout + "\n" + result.stderr
    assert canary_email not in combined_output
    assert canary_secret not in combined_output
    assert private_b64 not in combined_output
    assert "sim-sess-" not in combined_output

    exec_row = Execution.objects.get(link=link, kind=Execution.KIND_MANUAL_TEST)
    assert exec_row.overall_outcome == Execution.OUTCOME_SUCCESSFUL


def test_run_manual_mega_tests_manage_py_refuses_web_settings_and_scheduling_flag():
    public_b64, private_b64 = _generate_keypair_b64()
    env_web = _worker_subprocess_env(private_b64=None)
    env_web["CREDENTIAL_PUBLIC_KEY"] = public_b64
    env_web["CREDENTIAL_KEY_VERSION"] = "kv-f05-cli-web"

    res_web = subprocess.run(
        [
            sys.executable,
            "manage.py",
            "run_manual_mega_tests",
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
            "run_manual_mega_tests",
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
