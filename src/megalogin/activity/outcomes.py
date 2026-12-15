from dataclasses import dataclass

from megalogin.activity.deadlines import REQUEST_EXPIRED
from megalogin.activity.models import Execution
from megalogin.mega.models import MegaVerificationAttempt

_KIND_LABELS = {
    Execution.KIND_MANUAL_TEST: "Manual test",
    Execution.KIND_SCHEDULED: "Scheduled run",
}
_STATUS_LABELS = dict(Execution.STATUS_CHOICES)
_OVERALL_LABELS = dict(Execution.OVERALL_OUTCOME_CHOICES)
_SIGNIN_LABELS = dict(Execution.SIGNIN_OUTCOME_CHOICES)
_SIGNOUT_LABELS = dict(Execution.SIGNOUT_OUTCOME_CHOICES)

_SIGN_IN_DIRECTLY = "Sign in directly through MEGA."
_REVIEW_SESSIONS = "Review your active sessions directly in MEGA."
_UPDATE_CREDENTIALS = "Update the credentials for this account and verify again."
_CLOSURE_WARNING = "A MEGA session may still be open."
_SUPERSEDED = "This result was superseded by a credential update."
_MATCHED_SIGNIN_CODES = ("", "signout_failed", "signout_unconfirmed")
_UNCERTAIN = ("The authentication outcome could not be confirmed.", _SIGN_IN_DIRECTLY)
_CLOSURE = ("Session closure not confirmed.", _REVIEW_SESSIONS)
_ELAPSED = ("The scheduled local day elapsed before sign-in.", _SIGN_IN_DIRECTLY)
_REJECTED = ("MEGA rejected these credentials.", _UPDATE_CREDENTIALS)
_CHALLENGE = (
    "MEGA requested an additional authentication challenge.",
    _SIGN_IN_DIRECTLY,
)
_CREDENTIAL_CHECK_FAILED = (
    "Stored credentials could not be checked safely.",
    _UPDATE_CREDENTIALS,
)
_FAILURE_SIGNIN_STAGES = {
    "account_mismatch": Execution.SIGNIN_CONFIRMED,
    "credential_binding_mismatch": Execution.SIGNIN_NOT_ATTEMPTED,
    "credential_decryption_failed": Execution.SIGNIN_NOT_ATTEMPTED,
    "network_error": Execution.SIGNIN_ERROR,
    "provider_error": Execution.SIGNIN_ERROR,
}
_FAILURE_GUIDANCE = {
    "account_mismatch": (
        "Sign-in returned a different account.",
        "Check the linked account and verify again.",
    ),
    "credential_binding_mismatch": _CREDENTIAL_CHECK_FAILED,
    "credential_decryption_failed": _CREDENTIAL_CHECK_FAILED,
    "invalid_credentials": _REJECTED,
    "mfa_required": _CHALLENGE,
    "network_error": ("A network error interrupted authentication.", _SIGN_IN_DIRECTLY),
    "provider_error": (
        "The MEGA service was temporarily unavailable.",
        _SIGN_IN_DIRECTLY,
    ),
    "scheduled_day_elapsed": _ELAPSED,
    "signout_failed": _CLOSURE,
    "signout_unconfirmed": _CLOSURE,
    "unknown_error": _UNCERTAIN,
    "worker_interrupted": (
        "The worker stopped before confirming the outcome.",
        _SIGN_IN_DIRECTLY,
    ),
}
_CANCELLATION_GUIDANCE = {
    REQUEST_EXPIRED: (
        "Request expired before it started.",
        "Submit a new request from the dashboard to try again.",
    ),
    "claim_lost": (
        "The worker lost its claim before sign-in.",
        "Check recent activity.",
    ),
    "credentials_superseded": (_SUPERSEDED, "Verify the current credentials."),
    "eligibility_missing": (
        "Account eligibility was not confirmed.",
        "Confirm the account is eligible.",
    ),
    "link_removed": ("The link was removed before sign-in.", ""),
    "schedule_disabled": (
        "Scheduling was paused before sign-in.",
        "Review the schedule status.",
    ),
    "verification_required": (
        "The current credentials need verification.",
        "Verify the current credentials.",
    ),
}


@dataclass(frozen=True)
class OutcomeDisplay:
    kind: str
    status: str
    overall: str
    signin: str
    signout: str
    reason: str
    action: str
    closure_warning: str


def classify_completed_outcome(row: Execution | MegaVerificationAttempt) -> str:
    """Return the stable overall outcome code supported by the recorded stages."""
    code = row.failure_code
    if row.signin_outcome == Execution.SIGNIN_UNKNOWN:
        return Execution.OUTCOME_UNCONFIRMED
    if code and code not in _FAILURE_GUIDANCE:
        return Execution.OUTCOME_UNCONFIRMED
    if code in ("worker_interrupted", "unknown_error"):
        return Execution.OUTCOME_UNCONFIRMED
    if code in _FAILURE_SIGNIN_STAGES:
        return (
            Execution.OUTCOME_FAILED
            if row.signin_outcome == _FAILURE_SIGNIN_STAGES[code]
            else Execution.OUTCOME_UNCONFIRMED
        )
    if row.overall_outcome == Execution.OUTCOME_MISSED:
        return Execution.OUTCOME_MISSED
    if (
        row.signin_outcome == Execution.SIGNIN_CONFIRMED
        and code in _MATCHED_SIGNIN_CODES
    ):
        if row.signout_outcome == Execution.SIGNOUT_CONFIRMED:
            if row.overall_outcome == Execution.OUTCOME_SUCCESSFUL and not code:
                return Execution.OUTCOME_SUCCESSFUL
            return Execution.OUTCOME_UNCONFIRMED
        return (
            Execution.OUTCOME_PARTIAL
            if row.signout_outcome in _SIGNOUT_LABELS
            else Execution.OUTCOME_UNCONFIRMED
        )
    if row.signin_outcome in (
        Execution.SIGNIN_AUTH_REQUIRED,
        Execution.SIGNIN_REJECTED,
    ):
        return Execution.OUTCOME_FAILED
    return Execution.OUTCOME_UNCONFIRMED


def describe_outcome(row: Execution | MegaVerificationAttempt) -> OutcomeDisplay:
    """Describe the recorded stages using only fixed owner-facing text."""
    kind = (
        _KIND_LABELS.get(row.kind, "Activity")
        if isinstance(row, Execution)
        else "Verification"
    )
    overall = ""
    reason = ""
    action = ""
    if row.status == Execution.STATUS_COMPLETED:
        outcome = classify_completed_outcome(row)
        overall = _OVERALL_LABELS[outcome]
        if outcome == Execution.OUTCOME_UNCONFIRMED:
            reason, action = _UNCERTAIN
            if row.failure_code == "worker_interrupted" and row.signin_outcome in (
                Execution.SIGNIN_NOT_ATTEMPTED,
                Execution.SIGNIN_UNKNOWN,
            ):
                reason, action = _FAILURE_GUIDANCE["worker_interrupted"]
        elif outcome != Execution.OUTCOME_SUCCESSFUL:
            stage_guidance = {
                Execution.OUTCOME_MISSED: _ELAPSED,
                Execution.OUTCOME_PARTIAL: _CLOSURE,
            }
            signin_guidance = {
                Execution.SIGNIN_REJECTED: _REJECTED,
                Execution.SIGNIN_AUTH_REQUIRED: _CHALLENGE,
            }
            fallback = stage_guidance.get(outcome, _UNCERTAIN)
            if outcome == Execution.OUTCOME_FAILED:
                fallback = signin_guidance.get(row.signin_outcome, _UNCERTAIN)
            reason, action = _FAILURE_GUIDANCE.get(row.failure_code, fallback)
    elif row.status == Execution.STATUS_CANCELLED:
        reason, action = _CANCELLATION_GUIDANCE.get(
            row.failure_code,
            (
                "The operation was cancelled."
                if not row.failure_code
                else _UNCERTAIN[0],
                "",
            ),
        )
    elif row.status not in _STATUS_LABELS:
        reason, action = _UNCERTAIN

    if row.stale_credential_result and reason != _SUPERSEDED:
        reason = f"{_SUPERSEDED} {reason}".rstrip()

    closure_warning = ""
    if row.signout_outcome in (
        Execution.SIGNOUT_FAILED,
        Execution.SIGNOUT_UNCONFIRMED,
    ) or (
        row.status == Execution.STATUS_COMPLETED
        and row.signout_outcome != Execution.SIGNOUT_CONFIRMED
        and (
            row.signin_outcome in (Execution.SIGNIN_CONFIRMED, Execution.SIGNIN_UNKNOWN)
            or row.signin_outcome not in _SIGNIN_LABELS
            or row.failure_code == "worker_interrupted"
        )
    ):
        closure_warning = _CLOSURE_WARNING

    return OutcomeDisplay(
        kind=kind,
        status="Expired"
        if row.status == Execution.STATUS_CANCELLED
        and row.failure_code == REQUEST_EXPIRED
        else _STATUS_LABELS.get(row.status, "Unknown"),
        overall=overall,
        signin=_SIGNIN_LABELS.get(row.signin_outcome, "Unknown"),
        signout=_SIGNOUT_LABELS.get(row.signout_outcome, "Unknown"),
        reason=reason,
        action=action,
        closure_warning=closure_warning,
    )
