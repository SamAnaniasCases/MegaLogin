import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from django.conf import settings


class SignInOutcome(StrEnum):
    CONFIRMED = "confirmed"
    REJECTED = "rejected"
    AUTHENTICATION_REQUIRED = "authentication_required"
    ERROR = "error"
    UNKNOWN = "unknown"


class SignOutOutcome(StrEnum):
    NOT_ATTEMPTED = "not_attempted"
    CONFIRMED = "confirmed"
    FAILED = "failed"
    UNCONFIRMED = "unconfirmed"


class SimulatedScenario(StrEnum):
    CONFIRMED = "confirmed"
    INVALID_CREDENTIALS = "invalid_credentials"
    MFA_REQUIRED = "mfa_required"
    SIGNOUT_FAILED = "signout_failed"
    SIGNOUT_UNCONFIRMED = "signout_unconfirmed"
    PROVIDER_ERROR = "provider_error"
    NETWORK_ERROR = "network_error"
    UNKNOWN_ERROR = "unknown_error"
    ACCOUNT_MISMATCH = "account_mismatch"


@dataclass(frozen=True)
class SignInResult:
    outcome: SignInOutcome
    session_handle: str | None = None
    account_identifier: str | None = None
    failure_code: str = ""


@dataclass(frozen=True)
class SignOutResult:
    outcome: SignOutOutcome
    failure_code: str = ""


class MegaProviderAdapter(Protocol):
    def sign_in(self, *, account_identifier: str, secret: str) -> SignInResult: ...

    def sign_out(self, *, session_handle: str) -> SignOutResult: ...


class LiveMegaDisabledError(RuntimeError):
    """Raised whenever live MEGA access is requested while disabled."""


_LOCAL_PART_TAG_SCENARIOS: dict[str, SimulatedScenario] = {
    "+sim-invalid": SimulatedScenario.INVALID_CREDENTIALS,
    "+sim-mfa": SimulatedScenario.MFA_REQUIRED,
    "+sim-signout-failed": SimulatedScenario.SIGNOUT_FAILED,
    "+sim-signout-unconfirmed": SimulatedScenario.SIGNOUT_UNCONFIRMED,
    "+sim-provider-error": SimulatedScenario.PROVIDER_ERROR,
    "+sim-network-error": SimulatedScenario.NETWORK_ERROR,
    "+sim-unknown-error": SimulatedScenario.UNKNOWN_ERROR,
    "+sim-mismatch": SimulatedScenario.ACCOUNT_MISMATCH,
}

_MISMATCHED_ACCOUNT_IDENTIFIER = "mismatched-account@example.invalid"


class SimulatedMegaAdapter:
    """Deterministic simulated MEGA provider supporting only sign-in and sign-out."""

    def __init__(
        self,
        *,
        default_scenario: SimulatedScenario | None = None,
        scenarios_by_email: Mapping[str, SimulatedScenario] | None = None,
    ) -> None:
        self._default_scenario = default_scenario
        self._scenarios_by_email: dict[str, SimulatedScenario] = {
            email.strip().casefold(): scenario
            for email, scenario in (scenarios_by_email or {}).items()
        }
        self._active_sessions: dict[str, SimulatedScenario] = {}

    @property
    def open_sessions(self) -> frozenset[str]:
        return frozenset(self._active_sessions)

    def _resolve_scenario(self, normalized_identifier: str) -> SimulatedScenario:
        if normalized_identifier in self._scenarios_by_email:
            return self._scenarios_by_email[normalized_identifier]
        if self._default_scenario is not None:
            return self._default_scenario
        local_part = normalized_identifier.partition("@")[0]
        _, separator, suffix = local_part.partition("+")
        if separator:
            for segment in suffix.split("+"):
                tag = f"+{segment}"
                if tag in _LOCAL_PART_TAG_SCENARIOS:
                    return _LOCAL_PART_TAG_SCENARIOS[tag]
        return SimulatedScenario.CONFIRMED

    def sign_in(self, *, account_identifier: str, secret: str) -> SignInResult:
        del secret
        normalized_identifier = account_identifier.strip().casefold()
        scenario = self._resolve_scenario(normalized_identifier)

        if scenario is SimulatedScenario.INVALID_CREDENTIALS:
            return SignInResult(
                outcome=SignInOutcome.REJECTED,
                failure_code="invalid_credentials",
            )
        if scenario is SimulatedScenario.MFA_REQUIRED:
            return SignInResult(
                outcome=SignInOutcome.AUTHENTICATION_REQUIRED,
                failure_code="mfa_required",
            )
        if scenario is SimulatedScenario.PROVIDER_ERROR:
            return SignInResult(
                outcome=SignInOutcome.ERROR,
                failure_code="provider_error",
            )
        if scenario is SimulatedScenario.NETWORK_ERROR:
            return SignInResult(
                outcome=SignInOutcome.ERROR,
                failure_code="network_error",
            )
        if scenario is SimulatedScenario.UNKNOWN_ERROR:
            return SignInResult(
                outcome=SignInOutcome.UNKNOWN,
                failure_code="unknown_error",
            )

        session_handle = f"sim-sess-{secrets.token_hex(16)}"
        self._active_sessions[session_handle] = scenario
        returned_identifier = (
            _MISMATCHED_ACCOUNT_IDENTIFIER
            if scenario is SimulatedScenario.ACCOUNT_MISMATCH
            else normalized_identifier
        )
        return SignInResult(
            outcome=SignInOutcome.CONFIRMED,
            session_handle=session_handle,
            account_identifier=returned_identifier,
        )

    def sign_out(self, *, session_handle: str) -> SignOutResult:
        scenario = self._active_sessions.get(session_handle)
        if scenario is None:
            return SignOutResult(
                outcome=SignOutOutcome.FAILED,
                failure_code="unknown_session",
            )
        if scenario is SimulatedScenario.SIGNOUT_FAILED:
            return SignOutResult(
                outcome=SignOutOutcome.FAILED,
                failure_code="signout_failed",
            )
        if scenario is SimulatedScenario.SIGNOUT_UNCONFIRMED:
            return SignOutResult(
                outcome=SignOutOutcome.UNCONFIRMED,
                failure_code="signout_unconfirmed",
            )
        del self._active_sessions[session_handle]
        return SignOutResult(outcome=SignOutOutcome.CONFIRMED)


def get_mega_provider_adapter(
    *,
    scenario: SimulatedScenario | None = None,
    scenarios_by_email: Mapping[str, SimulatedScenario] | None = None,
) -> MegaProviderAdapter:
    if (
        getattr(settings, "MEGA_MODE", "") != "simulated"
        or getattr(settings, "MEGA_LIVE_ENABLED", True) is not False
    ):
        raise LiveMegaDisabledError(
            "Live MEGA access is disabled; only simulated mode is permitted."
        )
    return SimulatedMegaAdapter(
        default_scenario=scenario,
        scenarios_by_email=scenarios_by_email,
    )
