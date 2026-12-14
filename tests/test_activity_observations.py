import base64
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone
from nacl.public import PrivateKey

from megalogin.accounts.models import Owner
from megalogin.activity.models import Execution, Schedule
from megalogin.activity.outcomes import describe_outcome
from megalogin.activity.services import (
    enable_mega_link_schedule,
    request_manual_mega_test,
    save_mega_link_schedule,
)
from megalogin.activity.worker_service import (
    process_manual_mega_tests,
    process_scheduled_mega_runs,
)
from megalogin.mega.models import MegaVerificationAttempt
from megalogin.mega.provider import (
    SignOutOutcome,
    SignOutResult,
    SimulatedMegaAdapter,
    SimulatedScenario,
)
from megalogin.mega.services import (
    create_mega_link,
    request_mega_link_verification,
    update_mega_link_credentials,
)
from megalogin.mega.worker_service import (
    process_queued_verifications,
    reconcile_stale_verifications,
)


@pytest.fixture
def owner_key(settings):
    private_key = PrivateKey.generate()
    settings.CREDENTIAL_PUBLIC_KEY = base64.b64encode(
        bytes(private_key.public_key)
    ).decode("ascii")
    settings.CREDENTIAL_KEY_VERSION = "kv-1"
    owner = Owner.objects.create(
        user=get_user_model().objects.create_user(username="owner-observations")
    )
    return owner, base64.b64encode(bytes(private_key)).decode("ascii")


def _link(owner, name="alpha"):
    link = create_mega_link(
        owner,
        account_identifier=f"{name}@example.test",
        password="synthetic-observation-password",
        eligibility_confirmed=True,
    )
    request_mega_link_verification(owner, link_id=link.pk)
    return link


def _confirmed_dates(link):
    link.refresh_from_db()
    last_success = (
        Schedule.objects.filter(link=link)
        .values_list("last_successful_scheduled_run_at", flat=True)
        .first()
    )
    return link.last_confirmed_signin_at, last_success


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "scenario",
    [SimulatedScenario.SIGNOUT_UNCONFIRMED, SimulatedScenario.SIGNOUT_FAILED],
)
def test_confirmed_dates_diverge(monkeypatch, owner_key, scenario):
    owner, key = owner_key
    t1 = datetime(2026, 1, 1, tzinfo=UTC)
    t2 = datetime(2026, 1, 22, 17, tzinfo=UTC)
    t3 = datetime(2026, 1, 24, tzinfo=UTC)
    t4 = datetime(2026, 2, 22, 17, tzinfo=UTC)
    t5 = t4 + timedelta(seconds=30)
    t6 = datetime(2026, 3, 24, 9, tzinfo=UTC)
    link = _link(owner)

    with monkeypatch.context() as clock:
        clock.setattr(timezone, "now", lambda: t1)
        process_queued_verifications(private_key_b64=key, link_id=link.pk)
    assert _confirmed_dates(link) == (t1, None)
    save_mega_link_schedule(
        owner,
        link_id=link.pk,
        preferred_day=15,
        time_zone="UTC",
        enable=True,
        now_utc=t1,
    )

    process_scheduled_mega_runs(private_key_b64=key, link_id=link.pk, now_utc=t2)
    assert _confirmed_dates(link) == (t2, t2)

    request_manual_mega_test(owner, link_id=link.pk)
    process_manual_mega_tests(private_key_b64=key, link_id=link.pk, now_utc=t3)
    assert _confirmed_dates(link) == (t3, t2)
    manual_result = link.executions.get(kind=Execution.KIND_MANUAL_TEST)
    assert describe_outcome(manual_result).kind == "Manual test"

    now = t4

    class SlowSignOut(SimulatedMegaAdapter):
        def sign_out(self, *, session_handle):
            nonlocal now
            now = t5
            return super().sign_out(session_handle=session_handle)

    with monkeypatch.context() as clock:
        clock.setattr(timezone, "now", lambda: now)
        process_scheduled_mega_runs(
            private_key_b64=key,
            link_id=link.pk,
            adapter=SlowSignOut(default_scenario=scenario),
        )
    assert _confirmed_dates(link) == (t4, t2)
    assert link.executions.get(effective_local_period="2026-02").finished_at == t5

    enable_mega_link_schedule(owner, link_id=link.pk, now_utc=t5)
    missed = process_scheduled_mega_runs(
        private_key_b64=key, link_id=link.pk, now_utc=t6
    )
    assert missed["missed"] == 1
    assert _confirmed_dates(link) == (t4, t2)

    request_manual_mega_test(owner, link_id=link.pk)
    process_manual_mega_tests(
        private_key_b64=key,
        link_id=link.pk,
        now_utc=t6,
        adapter=SimulatedMegaAdapter(default_scenario=SimulatedScenario.UNKNOWN_ERROR),
    )
    assert _confirmed_dates(link) == (t4, t2)

    request_manual_mega_test(owner, link_id=link.pk)
    process_manual_mega_tests(private_key_b64=key, link_id=link.pk, now_utc=t3)
    assert _confirmed_dates(link) == (t4, t2)

    update_mega_link_credentials(
        owner, link_id=link.pk, new_password="synthetic-rotation"
    )
    assert _confirmed_dates(link) == (t4, t2)

    second = _link(owner, "beta")
    assert _confirmed_dates(second) == (None, None)
    with monkeypatch.context() as clock:
        clock.setattr(timezone, "now", lambda: t5)
        process_queued_verifications(private_key_b64=key, link_id=second.pk)
    request_manual_mega_test(owner, link_id=second.pk)
    process_manual_mega_tests(private_key_b64=key, link_id=second.pk, now_utc=t6)
    assert not Schedule.objects.filter(link=second).exists()
    assert _confirmed_dates(second) == (t6, None)
    assert _confirmed_dates(link) == (t4, t2)


@pytest.mark.parametrize(
    ("status", "stored", "signin", "signout", "code", "stale", "expected", "warning"),
    [
        ("queued", "pending", "not_attempted", "not_attempted", "", False, "", False),
        ("running", "pending", "not_attempted", "not_attempted", "", False, "", False),
        (
            "cancelled",
            "cancelled",
            "not_attempted",
            "not_attempted",
            "",
            False,
            "",
            False,
        ),
        (
            "completed",
            "successful",
            "confirmed",
            "confirmed",
            "",
            False,
            "Successful",
            False,
        ),
        (
            "completed",
            "unconfirmed",
            "confirmed",
            "unconfirmed",
            "signout_unconfirmed",
            False,
            "Partial",
            True,
        ),
        (
            "completed",
            "partial",
            "confirmed",
            "failed",
            "signout_failed",
            False,
            "Partial",
            True,
        ),
        (
            "completed",
            "unconfirmed",
            "confirmed",
            "not_attempted",
            "signout_unconfirmed",
            False,
            "Partial",
            True,
        ),
        (
            "completed",
            "failed",
            "confirmed",
            "failed",
            "account_mismatch",
            False,
            "Failed",
            True,
        ),
        (
            "completed",
            "failed",
            "rejected",
            "not_attempted",
            "invalid_credentials",
            False,
            "Failed",
            False,
        ),
        (
            "completed",
            "failed",
            "authentication_required",
            "not_attempted",
            "mfa_required",
            False,
            "Failed",
            False,
        ),
        (
            "completed",
            "failed",
            "error",
            "not_attempted",
            "provider_error",
            False,
            "Failed",
            False,
        ),
        (
            "completed",
            "missed",
            "not_attempted",
            "not_attempted",
            "scheduled_day_elapsed",
            False,
            "Missed",
            False,
        ),
        (
            "completed",
            "unconfirmed",
            "not_attempted",
            "not_attempted",
            "worker_interrupted",
            False,
            "Unconfirmed",
            True,
        ),
        (
            "completed",
            "unconfirmed",
            "unknown",
            "unconfirmed",
            "worker_interrupted",
            False,
            "Unconfirmed",
            True,
        ),
        (
            "completed",
            "unconfirmed",
            "unknown",
            "not_attempted",
            "synthetic_private_value",
            False,
            "Unconfirmed",
            True,
        ),
        (
            "completed",
            "successful",
            "confirmed",
            "confirmed",
            "",
            True,
            "Successful",
            False,
        ),
    ],
)
def test_stage_evidence(
    status, stored, signin, signout, code, stale, expected, warning
):
    row = Execution(
        status=status,
        overall_outcome=stored,
        signin_outcome=signin,
        signout_outcome=signout,
        failure_code=code,
        stale_credential_result=stale,
    )
    display = describe_outcome(row)
    assert display.kind == "Scheduled run"
    assert display.status == status.capitalize()
    assert display.overall == expected
    assert display.signin == dict(Execution.SIGNIN_OUTCOME_CHOICES)[signin]
    assert display.signout == dict(Execution.SIGNOUT_OUTCOME_CHOICES)[signout]
    assert bool(display.closure_warning) is warning
    if expected and expected != "Successful":
        assert display.reason and display.action
    if code == "worker_interrupted":
        assert display.reason == "The worker stopped before confirming the outcome."
    if stale:
        assert "superseded" in display.reason.lower()
    if code:
        assert code not in str(display)
    assert row.overall_outcome == stored


@pytest.mark.parametrize(
    "code", ["network_error", "provider_error", "account_mismatch"]
)
def test_unknown_signin_with_descriptive_failure_code(code):
    row = Execution(
        status=Execution.STATUS_COMPLETED,
        overall_outcome=Execution.OUTCOME_UNCONFIRMED,
        signin_outcome=Execution.SIGNIN_UNKNOWN,
        signout_outcome=Execution.SIGNOUT_NOT_ATTEMPTED,
        failure_code=code,
    )

    display = describe_outcome(row)

    assert display.overall == "Unconfirmed"
    assert display.signin == "Unknown"
    assert display.signout == "Not attempted"
    assert display.reason == "The authentication outcome could not be confirmed."
    assert display.action == "Sign in directly through MEGA."
    assert display.closure_warning
    assert row.overall_outcome == Execution.OUTCOME_UNCONFIRMED


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "case", ["mismatch", "missing_handle", "logout_exception", "lost", "rotated"]
)
def test_stage_evidence_from_verification(owner_key, case):
    owner, key = owner_key
    link = _link(owner)
    close_calls = []

    class Adapter(SimulatedMegaAdapter):
        def sign_in(self, *, account_identifier, secret):
            result = super().sign_in(
                account_identifier=account_identifier, secret=secret
            )
            if case == "mismatch":
                return replace(result, account_identifier="wrong@example.invalid")
            if case == "missing_handle":
                return replace(result, session_handle=None)
            return result

        def sign_out(self, *, session_handle):
            close_calls.append(True)
            if case == "mismatch":
                return SignOutResult(outcome=SignOutOutcome.FAILED)
            if case == "logout_exception":
                raise RuntimeError("synthetic error")
            if case == "lost":
                reconcile_stale_verifications(max_age_seconds=0)
            if case == "rotated":
                update_mega_link_credentials(
                    owner, link_id=link.pk, new_password="synthetic-rotation"
                )
            return super().sign_out(session_handle=session_handle)

    process_queued_verifications(
        private_key_b64=key, link_id=link.pk, adapter=Adapter()
    )
    attempt = MegaVerificationAttempt.objects.get(link=link)
    display = describe_outcome(attempt)
    assert display.kind == "Verification"
    assert close_calls == ([] if case == "missing_handle" else [True])
    if case == "mismatch":
        assert (display.overall, display.signin, display.signout) == (
            "Failed",
            "Confirmed",
            "Failed",
        )
        assert display.closure_warning
        assert attempt.failure_code == "account_mismatch"
    elif case in ("missing_handle", "logout_exception"):
        assert display.overall == "Partial"
        assert display.signout == (
            "Not attempted" if case == "missing_handle" else "Unconfirmed"
        )
        assert display.closure_warning
        assert attempt.overall_outcome == MegaVerificationAttempt.OUTCOME_UNCONFIRMED
    elif case == "lost":
        assert display.overall == "Unconfirmed"
        assert display.closure_warning
        assert attempt.failure_code == "worker_interrupted"
    else:
        assert attempt.stale_credential_result
        assert "superseded" in display.reason.lower()

    link.refresh_from_db()
    assert (link.last_confirmed_signin_at is not None) is (
        case in ("missing_handle", "logout_exception")
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("error", ["clock", "mapping"])
def test_targeted_signout_survives_observation_error(monkeypatch, owner_key, error):
    owner, key = owner_key
    link = _link(owner)
    close_calls = []

    def broken_clock():
        raise RuntimeError("synthetic clock error")

    class Adapter(SimulatedMegaAdapter):
        def sign_in(self, *, account_identifier, secret):
            result = super().sign_in(
                account_identifier=account_identifier, secret=secret
            )
            if error == "clock":
                monkeypatch.setattr(timezone, "now", broken_clock)
                return result
            return replace(result, account_identifier=42)

        def sign_out(self, *, session_handle):
            close_calls.append(True)
            return super().sign_out(session_handle=session_handle)

    adapter = Adapter()
    expected_error = RuntimeError if error == "clock" else AttributeError
    with pytest.raises(expected_error):
        process_queued_verifications(
            private_key_b64=key, link_id=link.pk, adapter=adapter
        )

    assert close_calls == [True]
    assert not adapter.open_sessions
    attempt = MegaVerificationAttempt.objects.get(link=link)
    assert attempt.status == MegaVerificationAttempt.STATUS_RUNNING
