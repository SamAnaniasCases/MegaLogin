import base64
import os
import socket
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from django.core.checks import run_checks
from django.test import override_settings

from megalogin.mega.provider import (
    LiveMegaDisabledError,
    MegaProviderAdapter,
    SignInOutcome,
    SignInResult,
    SignOutOutcome,
    SignOutResult,
    SimulatedMegaAdapter,
    SimulatedScenario,
    get_mega_provider_adapter,
)

ALL_SCENARIOS = [
    SimulatedScenario.CONFIRMED,
    SimulatedScenario.INVALID_CREDENTIALS,
    SimulatedScenario.MFA_REQUIRED,
    SimulatedScenario.SIGNOUT_FAILED,
    SimulatedScenario.SIGNOUT_UNCONFIRMED,
    SimulatedScenario.PROVIDER_ERROR,
    SimulatedScenario.NETWORK_ERROR,
    SimulatedScenario.UNKNOWN_ERROR,
    SimulatedScenario.ACCOUNT_MISMATCH,
]

SCENARIOS_OPENING_SESSIONS = {
    SimulatedScenario.CONFIRMED,
    SimulatedScenario.SIGNOUT_FAILED,
    SimulatedScenario.SIGNOUT_UNCONFIRMED,
    SimulatedScenario.ACCOUNT_MISMATCH,
}

TAG_TO_SCENARIO = [
    ("owner+sim-invalid@example.test", SimulatedScenario.INVALID_CREDENTIALS),
    ("owner+sim-mfa@example.test", SimulatedScenario.MFA_REQUIRED),
    ("owner+sim-signout-failed@example.test", SimulatedScenario.SIGNOUT_FAILED),
    (
        "owner+sim-signout-unconfirmed@example.test",
        SimulatedScenario.SIGNOUT_UNCONFIRMED,
    ),
    ("owner+sim-provider-error@example.test", SimulatedScenario.PROVIDER_ERROR),
    ("owner+sim-network-error@example.test", SimulatedScenario.NETWORK_ERROR),
    ("owner+sim-unknown-error@example.test", SimulatedScenario.UNKNOWN_ERROR),
    ("owner+sim-mismatch@example.test", SimulatedScenario.ACCOUNT_MISMATCH),
]


def _assert_scenario_behavior(
    adapter: SimulatedMegaAdapter,
    email: str,
    scenario: SimulatedScenario,
    secret: str = "SyntheticSecretPassword!2026",
) -> None:
    sign_in = adapter.sign_in(account_identifier=email, secret=secret)
    assert isinstance(sign_in, SignInResult)
    assert secret not in sign_in.failure_code
    assert email.strip().casefold() not in sign_in.failure_code
    if sign_in.session_handle is not None:
        assert sign_in.session_handle.startswith("sim-sess-")
        assert secret not in sign_in.session_handle
        assert email.strip().casefold() not in sign_in.session_handle

    if scenario is SimulatedScenario.CONFIRMED:
        assert sign_in.outcome is SignInOutcome.CONFIRMED
        assert sign_in.session_handle is not None
        assert sign_in.account_identifier == email.strip().casefold()
        assert sign_in.failure_code == ""
        assert sign_in.session_handle in adapter.open_sessions

        sign_out = adapter.sign_out(session_handle=sign_in.session_handle)
        assert sign_out == SignOutResult(outcome=SignOutOutcome.CONFIRMED)
        assert sign_in.session_handle not in adapter.open_sessions

    elif scenario is SimulatedScenario.INVALID_CREDENTIALS:
        assert sign_in == SignInResult(
            outcome=SignInOutcome.REJECTED,
            session_handle=None,
            account_identifier=None,
            failure_code="invalid_credentials",
        )
        assert adapter.open_sessions == frozenset()

    elif scenario is SimulatedScenario.MFA_REQUIRED:
        assert sign_in == SignInResult(
            outcome=SignInOutcome.AUTHENTICATION_REQUIRED,
            session_handle=None,
            account_identifier=None,
            failure_code="mfa_required",
        )
        assert adapter.open_sessions == frozenset()

    elif scenario is SimulatedScenario.SIGNOUT_FAILED:
        assert sign_in.outcome is SignInOutcome.CONFIRMED
        assert sign_in.session_handle is not None
        assert sign_in.account_identifier == email.strip().casefold()
        assert sign_in.failure_code == ""
        assert sign_in.session_handle in adapter.open_sessions

        sign_out = adapter.sign_out(session_handle=sign_in.session_handle)
        assert sign_out == SignOutResult(
            outcome=SignOutOutcome.FAILED,
            failure_code="signout_failed",
        )
        assert sign_in.session_handle in adapter.open_sessions

    elif scenario is SimulatedScenario.SIGNOUT_UNCONFIRMED:
        assert sign_in.outcome is SignInOutcome.CONFIRMED
        assert sign_in.session_handle is not None
        assert sign_in.account_identifier == email.strip().casefold()
        assert sign_in.failure_code == ""
        assert sign_in.session_handle in adapter.open_sessions

        sign_out = adapter.sign_out(session_handle=sign_in.session_handle)
        assert sign_out == SignOutResult(
            outcome=SignOutOutcome.UNCONFIRMED,
            failure_code="signout_unconfirmed",
        )
        assert sign_in.session_handle in adapter.open_sessions

    elif scenario is SimulatedScenario.PROVIDER_ERROR:
        assert sign_in == SignInResult(
            outcome=SignInOutcome.ERROR,
            session_handle=None,
            account_identifier=None,
            failure_code="provider_error",
        )
        assert adapter.open_sessions == frozenset()

    elif scenario is SimulatedScenario.NETWORK_ERROR:
        assert sign_in == SignInResult(
            outcome=SignInOutcome.ERROR,
            session_handle=None,
            account_identifier=None,
            failure_code="network_error",
        )
        assert adapter.open_sessions == frozenset()

    elif scenario is SimulatedScenario.UNKNOWN_ERROR:
        assert sign_in == SignInResult(
            outcome=SignInOutcome.UNKNOWN,
            session_handle=None,
            account_identifier=None,
            failure_code="unknown_error",
        )
        assert adapter.open_sessions == frozenset()

    elif scenario is SimulatedScenario.ACCOUNT_MISMATCH:
        assert sign_in.outcome is SignInOutcome.CONFIRMED
        assert sign_in.session_handle is not None
        assert sign_in.account_identifier == "mismatched-account@example.invalid"
        assert sign_in.failure_code == ""
        assert sign_in.session_handle in adapter.open_sessions

        sign_out = adapter.sign_out(session_handle=sign_in.session_handle)
        assert sign_out == SignOutResult(outcome=SignOutOutcome.CONFIRMED)
        assert sign_in.session_handle not in adapter.open_sessions


@pytest.mark.parametrize("scenario", ALL_SCENARIOS)
def test_simulated_adapter_all_scenarios_via_default_scenario(scenario):
    adapter = SimulatedMegaAdapter(default_scenario=scenario)
    _assert_scenario_behavior(adapter, "Owner@Example.Test", scenario)


@pytest.mark.parametrize("scenario", ALL_SCENARIOS)
def test_simulated_adapter_all_scenarios_via_scenarios_by_email(scenario):
    adapter = SimulatedMegaAdapter(
        scenarios_by_email={"  OWNER@EXAMPLE.TEST  ": scenario}
    )
    _assert_scenario_behavior(adapter, "owner@example.test", scenario)


@pytest.mark.parametrize(("tagged_email", "expected_scenario"), TAG_TO_SCENARIO)
def test_simulated_adapter_resolves_local_part_tags(tagged_email, expected_scenario):
    adapter = SimulatedMegaAdapter()
    _assert_scenario_behavior(adapter, tagged_email, expected_scenario)


def test_simulated_adapter_defaults_to_confirmed_when_untagged():
    adapter = SimulatedMegaAdapter()
    _assert_scenario_behavior(
        adapter, "owner@example.test", SimulatedScenario.CONFIRMED
    )


def test_simulated_adapter_scenario_priority_order():
    # 1. scenarios_by_email beats default_scenario and local-part tag
    adapter_map_wins = SimulatedMegaAdapter(
        default_scenario=SimulatedScenario.NETWORK_ERROR,
        scenarios_by_email={
            "owner+sim-invalid@example.test": SimulatedScenario.MFA_REQUIRED
        },
    )
    result = adapter_map_wins.sign_in(
        account_identifier="OWNER+SIM-INVALID@EXAMPLE.TEST",
        secret="SyntheticSecret!",
    )
    assert result.outcome is SignInOutcome.AUTHENTICATION_REQUIRED
    assert result.failure_code == "mfa_required"

    # 2. explicit default_scenario beats local-part tag
    adapter_default_wins = SimulatedMegaAdapter(
        default_scenario=SimulatedScenario.PROVIDER_ERROR,
    )
    result = adapter_default_wins.sign_in(
        account_identifier="owner+sim-invalid@example.test",
        secret="SyntheticSecret!",
    )
    assert result.outcome is SignInOutcome.ERROR
    assert result.failure_code == "provider_error"


def test_simulated_adapter_never_branches_on_secret():
    adapter = SimulatedMegaAdapter()
    result = adapter.sign_in(
        account_identifier="owner@example.test",
        secret="owner+sim-invalid@example.test invalid_credentials",
    )
    assert result.outcome is SignInOutcome.CONFIRMED
    assert result.session_handle is not None


def test_sign_out_closes_only_exact_session_and_rejects_unknown_or_closed():
    adapter = SimulatedMegaAdapter()
    first = adapter.sign_in(
        account_identifier="first@example.test", secret="SyntheticSecret1!"
    )
    second = adapter.sign_in(
        account_identifier="second@example.test", secret="SyntheticSecret2!"
    )
    assert first.session_handle is not None
    assert second.session_handle is not None
    assert first.session_handle != second.session_handle
    assert adapter.open_sessions == frozenset(
        {first.session_handle, second.session_handle}
    )

    unknown_token = "sim-sess-forged-token-marker"
    unknown_result = adapter.sign_out(session_handle=unknown_token)
    assert unknown_result == SignOutResult(
        outcome=SignOutOutcome.FAILED,
        failure_code="unknown_session",
    )
    assert unknown_token not in unknown_result.failure_code
    assert adapter.open_sessions == frozenset(
        {first.session_handle, second.session_handle}
    )

    assert adapter.sign_out(session_handle=first.session_handle) == SignOutResult(
        outcome=SignOutOutcome.CONFIRMED
    )
    assert adapter.open_sessions == frozenset({second.session_handle})

    # Re-closing the already closed handle fails cleanly
    reclose_result = adapter.sign_out(session_handle=first.session_handle)
    assert reclose_result == SignOutResult(
        outcome=SignOutOutcome.FAILED,
        failure_code="unknown_session",
    )
    assert first.session_handle not in reclose_result.failure_code
    assert adapter.open_sessions == frozenset({second.session_handle})

    assert adapter.sign_out(session_handle=second.session_handle) == SignOutResult(
        outcome=SignOutOutcome.CONFIRMED
    )
    assert adapter.open_sessions == frozenset()


def test_provider_exposes_minimal_auth_only_surface():
    adapter_public_attrs = {
        name for name in dir(SimulatedMegaAdapter) if not name.startswith("_")
    }
    assert adapter_public_attrs == {"sign_in", "sign_out", "open_sessions"}

    protocol_public_methods = {
        name for name in MegaProviderAdapter.__dict__ if not name.startswith("_")
    }
    assert protocol_public_methods == {"sign_in", "sign_out"}


def test_simulated_adapter_makes_zero_network_calls():
    def _forbid_network(*args, **kwargs):
        raise AssertionError("SimulatedMegaAdapter must never open network sockets.")

    with (
        patch.object(socket, "socket", side_effect=_forbid_network),
        patch.object(socket, "create_connection", side_effect=_forbid_network),
    ):
        for scenario in ALL_SCENARIOS:
            adapter = SimulatedMegaAdapter(default_scenario=scenario)
            _assert_scenario_behavior(adapter, "owner@example.test", scenario)


def test_get_mega_provider_adapter_returns_simulated_adapter_in_simulated_mode():
    with override_settings(MEGA_MODE="simulated", MEGA_LIVE_ENABLED=False):
        adapter = get_mega_provider_adapter(
            scenario=SimulatedScenario.MFA_REQUIRED,
            scenarios_by_email={"special@example.test": SimulatedScenario.CONFIRMED},
        )

    assert isinstance(adapter, SimulatedMegaAdapter)
    assert (
        adapter.sign_in(
            account_identifier="special@example.test", secret="SyntheticSecret!"
        ).outcome
        is SignInOutcome.CONFIRMED
    )
    assert (
        adapter.sign_in(
            account_identifier="other@example.test", secret="SyntheticSecret!"
        ).outcome
        is SignInOutcome.AUTHENTICATION_REQUIRED
    )


@pytest.mark.parametrize(
    "settings_override",
    [
        {"MEGA_MODE": "live", "MEGA_LIVE_ENABLED": False},
        {"MEGA_MODE": "", "MEGA_LIVE_ENABLED": False},
        {"MEGA_MODE": "SIMULATED", "MEGA_LIVE_ENABLED": False},
        {"MEGA_MODE": "simulated", "MEGA_LIVE_ENABLED": True},
        {"MEGA_MODE": "live", "MEGA_LIVE_ENABLED": True},
    ],
)
def test_get_mega_provider_adapter_fails_closed_when_live_mode_or_flag_set(
    settings_override,
):
    with override_settings(**settings_override):
        with pytest.raises(LiveMegaDisabledError):
            get_mega_provider_adapter()


@pytest.mark.parametrize(
    ("raw_value", "expected_enabled"),
    [
        ("", False),
        ("0", False),
        ("false", False),
        ("  FALSE  ", False),
        ("no", False),
        ("off", False),
        ("1", True),
        ("true", True),
        ("yes", True),
        ("on", True),
        ("unrecognized-value", True),
    ],
)
def test_parse_fail_closed_bool_for_mega_scheduling_enabled(
    raw_value, expected_enabled
):
    from megalogin.config.settings import _parse_fail_closed_bool

    with patch.dict(os.environ, {"MEGA_SCHEDULING_ENABLED": raw_value}, clear=False):
        assert _parse_fail_closed_bool("MEGA_SCHEDULING_ENABLED") is expected_enabled


def test_system_check_e004_blocks_mega_scheduling_enabled_in_web_and_worker():
    from nacl.public import PrivateKey

    private_key = PrivateKey.generate()
    private_b64 = base64.b64encode(bytes(private_key)).decode("ascii")
    public_b64 = base64.b64encode(bytes(private_key.public_key)).decode("ascii")
    clean_env = {k: v for k, v in os.environ.items() if k != "CREDENTIAL_PRIVATE_KEY"}

    with (
        patch.dict(os.environ, clean_env, clear=True),
        override_settings(
            PROCESS_ROLE="web",
            CREDENTIAL_PUBLIC_KEY=public_b64,
            CREDENTIAL_KEY_VERSION="v1",
            MEGA_MODE="simulated",
            MEGA_LIVE_ENABLED=False,
            MEGA_SCHEDULING_ENABLED=True,
        ),
    ):
        web_errors = [
            error
            for error in run_checks()
            if error.id and error.id.startswith("megalogin.mega.")
        ]
    assert [error.id for error in web_errors] == ["megalogin.mega.E004"]

    with override_settings(
        PROCESS_ROLE="worker",
        CREDENTIAL_PRIVATE_KEY=private_b64,
        CREDENTIAL_PUBLIC_KEY="",
        CREDENTIAL_KEY_VERSION="",
        MEGA_MODE="simulated",
        MEGA_LIVE_ENABLED=False,
        MEGA_SCHEDULING_ENABLED=True,
    ):
        worker_errors = [
            error
            for error in run_checks()
            if error.id and error.id.startswith("megalogin.mega.")
        ]
    assert [error.id for error in worker_errors] == ["megalogin.mega.E004"]


@pytest.mark.parametrize(
    ("raw_value", "should_pass"),
    [
        ("", True),
        ("false", True),
        ("true", False),
        ("unrecognized-value", False),
    ],
)
def test_web_settings_mega_scheduling_enabled_subprocess_fail_closed(
    raw_value, should_pass
):
    from nacl.public import PrivateKey

    public_b64 = base64.b64encode(bytes(PrivateKey.generate().public_key)).decode(
        "ascii"
    )
    env = os.environ.copy()
    for key in (
        "CREDENTIAL_PRIVATE_KEY",
        "MEGA_MODE",
        "MEGA_LIVE_ENABLED",
        "MEGA_SCHEDULING_ENABLED",
        "PROCESS_ROLE",
    ):
        env.pop(key, None)
    env["DJANGO_SECRET_KEY"] = "synthetic-subprocess-django-secret-key"
    env["POSTGRES_PASSWORD"] = "synthetic-subprocess-postgres-password"
    env["CREDENTIAL_PUBLIC_KEY"] = public_b64
    env["CREDENTIAL_KEY_VERSION"] = "v1"
    if raw_value != "":
        env["MEGA_SCHEDULING_ENABLED"] = raw_value

    result = subprocess.run(
        [sys.executable, "manage.py", "check", "--settings=megalogin.config.settings"],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
    )

    if should_pass:
        assert result.returncode == 0, result.stderr
    else:
        assert result.returncode != 0
        assert "megalogin.mega.E004" in result.stderr
