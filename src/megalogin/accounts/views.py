from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from datetime import timezone as dt_timezone
from typing import Any, cast
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.auth import login, logout, update_session_auth_hash
from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.sessions.models import Session
from django.db.models import Count, Q, Sum
from django.db.models.functions import Length
from django.http import HttpRequest, HttpResponseBase
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST

from megalogin.accounts.decorators import no_store, owner_required
from megalogin.accounts.forms import (
    INVALID_CREDENTIALS_MESSAGE,
    OwnerLoginForm,
    OwnerPasswordChangeForm,
)
from megalogin.accounts.middleware import stamp_owner_session
from megalogin.accounts.models import Owner
from megalogin.accounts.throttling import (
    clear_login_throttle,
    is_login_throttled,
    record_login_failure,
)
from megalogin.activity import history
from megalogin.activity.backup_export import expired
from megalogin.activity.deadlines import REQUEST_EXPIRED, retry_proof_for
from megalogin.activity.history import (
    ActivityEntry,
    latest_unresolved_notice,
    notice_label,
)
from megalogin.activity.models import BackupRequest, Execution, Schedule
from megalogin.activity.outcomes import OutcomeDisplay, describe_outcome
from megalogin.activity.services import latest_executions_by_link_id
from megalogin.mega.models import MegaLink, MegaVerificationAttempt
from megalogin.mega.services import list_owner_mega_links_for_dashboard

logger = logging.getLogger("megalogin.accounts.security")

MEGA_STATUS_MESSAGES: dict[str, str] = {
    "linked": "MEGA account linked. Verification is pending and automation remains disabled.",
    "credentials_updated": "MEGA credentials updated. Verification is pending and automation remains disabled.",
    "removed": "MEGA link removed and stored credentials deleted.",
    "automation_disabled": "Automation remains disabled for this MEGA account.",
    "verification_queued": "Verification requested. Run the verification worker to check these credentials; automation remains disabled.",
    "schedule_saved": "Monthly schedule preferences saved. Simulated scheduling remains paused until enabled.",
    "schedule_enabled": (
        "Simulated monthly schedule enabled (MEGA_MODE=simulated, zero live MEGA calls). "
        "Live MEGA execution remains off pending policy confirmation (V-03)."
    ),
    "schedule_disabled": "Monthly schedule paused. The next planned run was cleared.",
    "manual_test_queued": (
        "Manual test requested. Run the manual test worker (run_manual_mega_tests) "
        "to check sign-in and immediate sign-out without changing your monthly schedule."
    ),
}

_HOSTED_QUEUE_MESSAGES = {
    "verification_queued": "Verification queued. Refresh to check the result.",
    "manual_test_queued": "Manual test queued. Refresh to check the result.",
}

_OPEN_SESSION_WARNING_MESSAGE = (
    "Sign-in succeeded, but immediate session closure was not confirmed. "
    "A MEGA session may still be open—review your active sessions in MEGA directly. "
    "Verification stays blocked until both sign-in and session closure are confirmed."
)
_STALE_CREDENTIAL_NOTICE = "This result was for an older credential version and did not verify the current credentials."
_EXEC_OPEN_SESSION_WARNING_MESSAGE = (
    "A MEGA session may still be open because immediate session closure was not confirmed. "
    "Review your active sessions in MEGA directly before re-enabling scheduled runs."
)
_EXEC_STALE_CREDENTIAL_NOTICE = (
    "This scheduled run result was for an older credential version and does not cover "
    "the current credentials."
)
_MANUAL_OPEN_SESSION_WARNING_MESSAGE = (
    "A MEGA session may still be open because immediate session closure was not "
    "confirmed during this manual test. Review your active sessions in MEGA "
    "directly before re-enabling automation."
)
_MANUAL_STALE_CREDENTIAL_NOTICE = (
    "This manual test result was for an older credential version and does not cover "
    "the current credentials."
)
_AUTOMATION_PAUSED_SUFFIX = (
    "Simulated scheduling is paused (MEGA_MODE=simulated); "
    "live MEGA execution remains off in Phase 5."
)
_PAUSE_REASONS_BY_CODE: dict[str, str] = {
    "worker_interrupted": (
        "Paused because the previous scheduled run was interrupted before finishing, "
        "leaving session state unconfirmed. Review active MEGA sessions directly "
        "before re-enabling."
    ),
    "mfa_required": (
        "Paused because MEGA requested an additional authentication challenge (MFA). "
        "Sign in directly through MEGA and reverify the account before re-enabling."
    ),
    "signout_failed": (
        "Paused because immediate sign-out failed after sign-in, so a MEGA session "
        "may still be open. Review active MEGA sessions directly before re-enabling."
    ),
    "signout_unconfirmed": (
        "Paused because immediate session closure could not be confirmed after "
        "sign-in, so a MEGA session may still be open. Review active MEGA sessions "
        "directly before re-enabling."
    ),
    "invalid_credentials": (
        "Paused because MEGA rejected the stored credentials. "
        "Update credentials and verify the account before re-enabling."
    ),
    "account_mismatch": (
        "Paused because sign-in did not confirm the expected MEGA account identifier. "
        "Update credentials and verify the account before re-enabling."
    ),
    "credential_decryption_failed": (
        "Paused because stored credentials could not be checked safely. "
        "Update credentials and verify the account before re-enabling."
    ),
    "credential_binding_mismatch": (
        "Paused because stored credentials could not be checked safely. "
        "Update credentials and verify the account before re-enabling."
    ),
}
_MANUAL_PAUSE_REASONS_BY_CODE: dict[str, str] = {
    "worker_interrupted": (
        "Paused because the previous manual test was interrupted before finishing, "
        "leaving session state unconfirmed. Review active MEGA sessions directly "
        "before re-enabling."
    ),
    "mfa_required": (
        "Paused because MEGA requested an additional authentication challenge (MFA) "
        "during the previous manual test. Sign in directly through MEGA and "
        "reverify the account before re-enabling."
    ),
    "signout_failed": (
        "Paused because immediate sign-out failed after sign-in during the previous "
        "manual test, so a MEGA session may still be open. Review active MEGA "
        "sessions directly before re-enabling."
    ),
    "signout_unconfirmed": (
        "Paused because immediate session closure could not be confirmed after "
        "sign-in during the previous manual test, so a MEGA session may still be "
        "open. Review active MEGA sessions directly before re-enabling."
    ),
    "invalid_credentials": (
        "Paused because MEGA rejected the stored credentials during the previous "
        "manual test. Update credentials and verify the account before re-enabling."
    ),
    "account_mismatch": (
        "Paused because sign-in during the previous manual test did not confirm the "
        "expected MEGA account identifier. Update credentials and verify the "
        "account before re-enabling."
    ),
    "credential_decryption_failed": (
        "Paused because stored credentials could not be checked safely during the "
        "previous manual test. Update credentials and verify the account before "
        "re-enabling."
    ),
    "credential_binding_mismatch": (
        "Paused because stored credentials could not be checked safely during the "
        "previous manual test. Update credentials and verify the account before "
        "re-enabling."
    ),
}
_VERIFICATION_INVALIDATING_PAUSE_CODES = frozenset(
    {
        "mfa_required",
        "invalid_credentials",
        "account_mismatch",
        "credential_decryption_failed",
        "credential_binding_mismatch",
    }
)
_EXEC_CANCEL_REASONS: dict[str, str] = {
    "credentials_superseded": (
        "Previous scheduled run was cancelled before contacting MEGA because "
        "credentials were updated."
    ),
    "schedule_disabled": (
        "Previous scheduled run was cancelled before contacting MEGA because "
        "scheduling was paused."
    ),
    "verification_required": (
        "Previous scheduled run was cancelled before contacting MEGA because "
        "current credentials must be verified first."
    ),
    "eligibility_missing": (
        "Previous scheduled run was cancelled before contacting MEGA because "
        "account eligibility confirmation was missing."
    ),
    "link_removed": (
        "Previous scheduled run was cancelled before contacting MEGA because "
        "the link was removed."
    ),
    "claim_lost": "Previous scheduled run was cancelled before contacting MEGA.",
}
_EXEC_FAILURE_GUIDANCE: dict[str, tuple[str, str, str, bool]] = {
    "invalid_credentials": (
        "Credentials rejected",
        (
            "MEGA rejected these credentials. Automation was paused; update "
            "credentials for this account and verify again before re-enabling."
        ),
        "danger",
        False,
    ),
    "provider_error": (
        "Temporary service error",
        (
            "MEGA returned a temporary service error before the scheduled run "
            "completed. The next monthly run date remains scheduled with no "
            "automatic retry; sign in directly through MEGA if needed."
        ),
        "warning",
        True,
    ),
    "network_error": (
        "Network error",
        (
            "A network error interrupted the scheduled run before it completed. "
            "The next monthly run date remains scheduled with no automatic retry; "
            "sign in directly through MEGA if needed."
        ),
        "warning",
        True,
    ),
    "credential_decryption_failed": (
        "Credential check failed",
        (
            "Stored credentials could not be checked safely. Automation was paused; "
            "update credentials for this account and verify again before re-enabling."
        ),
        "danger",
        False,
    ),
    "credential_binding_mismatch": (
        "Credential check failed",
        (
            "Stored credentials could not be checked safely. Automation was paused; "
            "update credentials for this account and verify again before re-enabling."
        ),
        "danger",
        False,
    ),
}
_MANUAL_CANCEL_REASONS: dict[str, str] = {
    "credentials_superseded": (
        "Previous manual test was cancelled before contacting MEGA because "
        "credentials were updated."
    ),
    "verification_required": (
        "Previous manual test was cancelled before contacting MEGA because "
        "current credentials must be verified first."
    ),
    "eligibility_missing": (
        "Previous manual test was cancelled before contacting MEGA because "
        "account eligibility confirmation was missing."
    ),
    "link_removed": (
        "Previous manual test was cancelled before contacting MEGA because "
        "the link was removed."
    ),
    "claim_lost": "Previous manual test was cancelled before contacting MEGA.",
}
_MANUAL_FAILURE_GUIDANCE: dict[str, tuple[str, str, str, bool]] = {
    "invalid_credentials": (
        "Credentials rejected",
        (
            "MEGA rejected these credentials during the manual test. Update "
            "credentials for this account and verify again before running another "
            "test or re-enabling your monthly schedule."
        ),
        "danger",
        False,
    ),
    "provider_error": (
        "Temporary service error",
        (
            "MEGA returned a temporary service error before the manual test "
            "completed. A manual test does not change your monthly schedule; try "
            "again later or sign in directly through MEGA."
        ),
        "warning",
        True,
    ),
    "network_error": (
        "Network error",
        (
            "A network error interrupted the manual test before it completed. A "
            "manual test does not change your monthly schedule; try again later or "
            "sign in directly through MEGA."
        ),
        "warning",
        True,
    ),
    "credential_decryption_failed": (
        "Credential check failed",
        (
            "Stored credentials could not be checked safely during the manual test. "
            "Update credentials for this account and verify again."
        ),
        "danger",
        False,
    ),
    "credential_binding_mismatch": (
        "Credential check failed",
        (
            "Stored credentials could not be checked safely during the manual test. "
            "Update credentials for this account and verify again."
        ),
        "danger",
        False,
    ),
}


@dataclass(frozen=True)
class MegaLinkDisplayEntry:
    link: MegaLink
    verification_state_label: str
    automation_state_label: str
    latest_attempt: MegaVerificationAttempt | None
    has_active_attempt: bool
    status_label: str
    signin_label: str
    signout_label: str
    guidance_message: str
    alert_level: str
    show_manual_mega_link: bool
    open_session_warning: bool
    open_session_warning_message: str
    stale_notice: str
    verify_button_label: str
    attempt_timestamp: datetime | None
    schedule: Schedule | None
    has_schedule: bool
    schedule_enabled: bool
    can_enable_schedule: bool
    schedule_summary_label: str
    schedule_detail_text: str
    last_successful_run_text: str
    verification_badge: str
    exec_notice_label: str
    attention: ActivityEntry | None
    empty_history: str
    automation_guidance_message: str = ""
    latest_execution: Execution | None = None
    exec_status_label: str = ""
    exec_outcome_label: str = ""
    exec_signin_label: str = ""
    exec_signout_label: str = ""
    exec_guidance_message: str = ""
    exec_alert_level: str = "info"
    exec_open_session_warning: bool = False
    exec_open_session_warning_message: str = ""
    exec_stale_notice: str = ""
    exec_show_manual_mega_link: bool = False
    exec_timestamp_text: str = ""
    exec_period: str = ""
    latest_manual_test: Execution | None = None
    show_test_now_button: bool = False
    test_now_disabled: bool = False
    test_now_button_label: str = "Test now"
    verify_button_disabled: bool = False
    manual_status_label: str = ""
    manual_outcome_label: str = ""
    manual_signin_label: str = ""
    manual_signout_label: str = ""
    manual_guidance_message: str = ""
    manual_alert_level: str = "info"
    manual_open_session_warning: bool = False
    manual_open_session_warning_message: str = ""
    manual_stale_notice: str = ""
    manual_show_manual_mega_link: bool = False
    manual_timestamp_text: str = ""
    manual_retry_proof: str = ""
    verification_retry_proof: str = ""


@dataclass(frozen=True)
class _VerificationDisplay:
    badge: str
    has_active_attempt: bool
    status_label: str
    signin_label: str
    signout_label: str
    guidance_message: str
    alert_level: str
    show_manual_mega_link: bool
    open_session_warning: bool
    open_session_warning_message: str
    stale_notice: str
    verify_button_label: str
    attempt_timestamp: datetime | None


@dataclass(frozen=True)
class _ExecutionDisplay:
    notice_label: str
    exec_status_label: str
    exec_outcome_label: str
    exec_signin_label: str
    exec_signout_label: str
    exec_guidance_message: str
    exec_alert_level: str
    exec_open_session_warning: bool
    exec_open_session_warning_message: str
    exec_stale_notice: str
    exec_show_manual_mega_link: bool
    exec_timestamp_text: str
    exec_period: str


@dataclass(frozen=True)
class _ManualTestDisplay:
    manual_status_label: str
    manual_outcome_label: str
    manual_signin_label: str
    manual_signout_label: str
    manual_guidance_message: str
    manual_alert_level: str
    manual_open_session_warning: bool
    manual_open_session_warning_message: str
    manual_stale_notice: str
    manual_show_manual_mega_link: bool
    manual_timestamp_text: str


def _format_utc_offset(local_dt: datetime) -> str:
    offset = local_dt.strftime("%z")
    if len(offset) == 5:
        return f"UTC{offset[:3]}:{offset[3:]}"
    return "UTC"


def format_schedule_instant(dt: datetime, time_zone: str) -> tuple[str, str]:
    """Return (local_formatted, utc_formatted) strings in the selected IANA zone and UTC."""
    local_dt = dt.astimezone(ZoneInfo(time_zone))
    utc_dt = dt.astimezone(dt_timezone.utc)
    local_text = (
        f"{local_dt.strftime('%Y-%m-%d %H:%M')} ({_format_utc_offset(local_dt)})"
    )
    utc_text = utc_dt.strftime("%Y-%m-%d %H:%M UTC")
    return local_text, utc_text


def _build_schedule_display(
    link: MegaLink,
    schedule: Schedule | None,
) -> tuple[bool, bool, bool, str, str, str]:
    is_currently_verified = (
        link.eligibility_confirmed_at is not None
        and link.verification_state == MegaLink.VERIFICATION_VERIFIED
        and link.verified_credential_version == link.current_credential_version
    )
    has_schedule = schedule is not None
    schedule_enabled = schedule is not None and schedule.is_enabled
    can_enable_schedule = (
        not settings.HOSTED_MANUAL_STAGE
        and is_currently_verified
        and schedule is not None
        and not schedule.is_enabled
        and link.automation_state != MegaLink.AUTOMATION_IN_PROGRESS
    )
    if schedule is None:
        summary_label = "Not configured"
        detail_text = "No participation saved for the 23rd at 01:00 Asia/Manila."
        if not is_currently_verified and not settings.HOSTED_MANUAL_STAGE:
            detail_text += (
                " Simulated scheduling stays off until verification is confirmed."
            )
        return (
            has_schedule,
            schedule_enabled,
            can_enable_schedule,
            summary_label,
            detail_text,
            "None yet",
        )

    if settings.HOSTED_MANUAL_STAGE:
        summary_label = "Paused"
        detail_text = (
            "Participation is saved. You can still disable this schedule."
            if schedule_enabled
            else "Participation is disabled."
        )
    elif schedule.calendar_id is None:
        schedule_enabled = can_enable_schedule = False
        summary_label = "Awaiting confirmation"
        detail_text = "Review the shared schedule before this account can run."
        if schedule.is_enabled and schedule.next_due_at:
            local_due, utc_due = format_schedule_instant(
                schedule.next_due_at, schedule.time_zone
            )
            detail_text += f" Previous plan (on hold) · {schedule.time_zone} · {local_due} · {utc_due}"
        else:
            detail_text += " Next planned run: unavailable while paused."
    elif schedule.is_enabled and schedule.next_due_at is not None:
        local_due, utc_due = format_schedule_instant(
            schedule.next_due_at,
            schedule.time_zone,
        )
        summary_label = (
            "Run in progress (simulated)"
            if link.automation_state == MegaLink.AUTOMATION_IN_PROGRESS
            else "Scheduled (simulated)"
        )
        detail_text = (
            f"Shared day {schedule.preferred_day} · {schedule.time_zone} · "
            f"Next planned run: {local_due} · {utc_due} · "
            f"Period {schedule.effective_local_period}"
        )
    else:
        summary_label = "Paused — next run unavailable"
        detail_text = (
            f"Shared day {schedule.preferred_day} · {schedule.time_zone} · "
            "Next planned run: unavailable while paused"
        )

    if schedule.last_successful_scheduled_run_at is None:
        last_run_text = "None yet"
    else:
        local_last, utc_last = format_schedule_instant(
            schedule.last_successful_scheduled_run_at,
            schedule.time_zone,
        )
        last_run_text = f"{local_last} · {utc_last}"

    return (
        has_schedule,
        schedule_enabled,
        can_enable_schedule,
        summary_label,
        detail_text,
        last_run_text,
    )


def _is_stale_credential_result(
    *,
    stale_flag: bool,
    status: str,
    completed_status: str,
    credential_version: int,
    current_credential_version: int,
) -> bool:
    return stale_flag or (
        status == completed_status and credential_version != current_credential_version
    )


def _build_automation_guidance_message(
    link: MegaLink,
    latest_execution: Execution | None,
    latest_manual_test: Execution | None = None,
) -> str:
    """Return owner guidance aligned to the link's automation and pause state."""
    state = link.automation_state
    if state == MegaLink.AUTOMATION_IN_PROGRESS:
        if settings.HOSTED_MANUAL_STAGE:
            return "Unresolved scheduled run. Review its outcome before taking further action."
        return (
            "A simulated scheduled MEGA run is currently in progress "
            "(MEGA_MODE=simulated, zero live MEGA calls). "
            "Live MEGA execution remains off in Phase 5; for now, sign in to MEGA manually."
        )
    if state == MegaLink.AUTOMATION_PAUSED:
        reason = _resolve_pause_reason(link, latest_execution, latest_manual_test)
        return f"{reason} {_AUTOMATION_PAUSED_SUFFIX}"
    if settings.HOSTED_MANUAL_STAGE:
        return "Monthly automation is paused for all accounts."
    if state == MegaLink.AUTOMATION_SCHEDULED:
        return (
            "Simulated monthly scheduling is active (MEGA_MODE=simulated, "
            "zero live MEGA calls). Live MEGA execution remains off pending "
            "policy confirmation (V-03); for now, sign in to MEGA manually."
        )
    if link.verification_state == MegaLink.VERIFICATION_VERIFIED:
        return (
            "Configure and enable a simulated monthly schedule below "
            "(MEGA_MODE=simulated, zero live MEGA calls). Verification alone does "
            "not establish unattended feasibility or inactivity credit. Live MEGA "
            "execution remains off pending policy confirmation (V-03). For now, "
            "sign in to MEGA manually."
        )
    return (
        "Automation is unavailable until account verification (F-03) and MEGA "
        "policy confirmation are complete. For now, sign in to MEGA manually."
    )


def _execution_sort_key(execution: Execution) -> tuple[datetime, int]:
    ts = execution.finished_at or execution.claimed_at or execution.created_at
    if ts is None:
        ts = datetime.min.replace(tzinfo=dt_timezone.utc)
    kind_priority = 1 if execution.kind == Execution.KIND_SCHEDULED else 0
    return (ts, kind_priority)


def _is_pause_causing_execution(execution: Execution) -> bool:
    return (
        execution.failure_code in _PAUSE_REASONS_BY_CODE
        or execution.signin_outcome == Execution.SIGNIN_AUTH_REQUIRED
        or execution.signout_outcome
        in (Execution.SIGNOUT_FAILED, Execution.SIGNOUT_UNCONFIRMED)
    )


def _pick_pause_causal_execution(
    latest_execution: Execution | None,
    latest_manual_test: Execution | None,
) -> Execution | None:
    candidates = [
        ex
        for ex in (latest_execution, latest_manual_test)
        if ex is not None
        and ex.status == Execution.STATUS_COMPLETED
        and _is_pause_causing_execution(ex)
    ]
    return max(candidates, key=_execution_sort_key, default=None)


def _resolve_pause_reason(
    link: MegaLink,
    latest_execution: Execution | None,
    latest_manual_test: Execution | None = None,
) -> str:
    is_currently_verified = (
        link.verification_state == MegaLink.VERIFICATION_VERIFIED
        and link.verified_credential_version == link.current_credential_version
    )
    causal_execution = _pick_pause_causal_execution(
        latest_execution,
        latest_manual_test,
    )
    if causal_execution is not None:
        is_manual = causal_execution.kind == Execution.KIND_MANUAL_TEST
        reasons_by_code = (
            _MANUAL_PAUSE_REASONS_BY_CODE if is_manual else _PAUSE_REASONS_BY_CODE
        )
        code = causal_execution.failure_code
        signout = causal_execution.signout_outcome
        if (
            not is_currently_verified
            and code == "account_mismatch"
            and signout
            in (
                Execution.SIGNOUT_FAILED,
                Execution.SIGNOUT_UNCONFIRMED,
            )
        ):
            if is_manual:
                return (
                    "Paused because sign-in during the previous manual test did not "
                    "confirm the expected MEGA account identifier and session closure "
                    "was not confirmed. Review active MEGA sessions directly, update "
                    "credentials, and verify the account before re-enabling."
                )
            return (
                "Paused because sign-in did not confirm the expected MEGA account "
                "identifier and session closure was not confirmed. Review active "
                "MEGA sessions directly, update credentials, and verify the account "
                "before re-enabling."
            )
        if code in reasons_by_code and (
            not is_currently_verified
            or code not in _VERIFICATION_INVALIDATING_PAUSE_CODES
        ):
            return reasons_by_code[code]
        if (
            not is_currently_verified
            and causal_execution.signin_outcome == Execution.SIGNIN_AUTH_REQUIRED
        ):
            return reasons_by_code["mfa_required"]
        if signout == Execution.SIGNOUT_FAILED:
            return reasons_by_code["signout_failed"]
        if signout == Execution.SIGNOUT_UNCONFIRMED:
            return reasons_by_code["signout_unconfirmed"]
        if is_currently_verified and (
            code in _VERIFICATION_INVALIDATING_PAUSE_CODES
            or causal_execution.signin_outcome == Execution.SIGNIN_AUTH_REQUIRED
        ):
            if settings.HOSTED_MANUAL_STAGE:
                return "Current credentials are verified. Monthly automation remains paused."
            if is_manual:
                return (
                    "Paused after the previous manual test, though current credentials "
                    "are now verified. Re-enable the schedule when ready."
                )
            return (
                "Paused after the previous scheduled run, though current credentials "
                "are now verified. Re-enable the schedule when ready."
            )

    if link.verification_state == MegaLink.VERIFICATION_AUTH_REQUIRED:
        action = (
            "Sign in directly through MEGA and reverify the account before re-enabling."
        )
    elif not is_currently_verified:
        action = "Update credentials and verify the account before re-enabling."
    else:
        action = "Review active MEGA sessions directly before re-enabling."
    return f"The reason for this pause is unavailable. {action}"


def _build_verification_display(
    link: MegaLink,
    latest_attempt: MegaVerificationAttempt | None,
) -> _VerificationDisplay:
    is_verified = link.verification_state == MegaLink.VERIFICATION_VERIFIED
    if latest_attempt is None:
        return _VerificationDisplay(
            badge="",
            has_active_attempt=False,
            status_label="",
            signin_label="",
            signout_label="",
            guidance_message="",
            alert_level="info",
            show_manual_mega_link=False,
            open_session_warning=False,
            open_session_warning_message="",
            stale_notice="",
            verify_button_label="Reverify account" if is_verified else "Verify account",
            attempt_timestamp=None,
        )

    has_active_attempt = latest_attempt.status in (
        MegaVerificationAttempt.STATUS_QUEUED,
        MegaVerificationAttempt.STATUS_RUNNING,
    )
    display = describe_outcome(latest_attempt)
    if has_active_attempt:
        verify_button_label = "Verification in progress"
    elif is_verified:
        verify_button_label = "Reverify account"
    else:
        verify_button_label = "Verify account"

    attempt_timestamp = (
        latest_attempt.finished_at
        or latest_attempt.claimed_at
        or latest_attempt.requested_at
    )
    is_stale_result = _is_stale_credential_result(
        stale_flag=latest_attempt.stale_credential_result,
        status=latest_attempt.status,
        completed_status=MegaVerificationAttempt.STATUS_COMPLETED,
        credential_version=latest_attempt.credential_version,
        current_credential_version=link.current_credential_version,
    )
    stale_notice = _STALE_CREDENTIAL_NOTICE if is_stale_result else ""
    open_session_warning = bool(display.closure_warning)
    open_session_warning_message = ""
    if open_session_warning:
        open_session_warning_message = (
            _OPEN_SESSION_WARNING_MESSAGE
            if display.overall == "Partial"
            else "A MEGA session may still be open. Review your active sessions directly in MEGA."
        )

    version = latest_attempt.credential_version
    status = latest_attempt.status
    outcome = latest_attempt.overall_outcome
    failure_code = latest_attempt.failure_code

    if status == MegaVerificationAttempt.STATUS_QUEUED:
        status_label = "Verification queued"
        guidance_message = f"Waiting for the verification worker to check credential version {version}."
        alert_level = "info"
        show_manual_mega_link = False
    elif status == MegaVerificationAttempt.STATUS_RUNNING:
        status_label = "Verification in progress"
        guidance_message = (
            f"The verification worker is checking credential version {version}."
        )
        alert_level = "info"
        show_manual_mega_link = False
    elif (
        status == MegaVerificationAttempt.STATUS_CANCELLED
        and failure_code == REQUEST_EXPIRED
    ):
        status_label = display.reason
        guidance_message = display.action
        alert_level = "info"
        show_manual_mega_link = False
    elif (
        status == MegaVerificationAttempt.STATUS_CANCELLED
        or outcome == MegaVerificationAttempt.OUTCOME_CANCELLED
        or failure_code == "credentials_superseded"
    ):
        status_label = "Cancelled"
        guidance_message = "Previous verification attempt was cancelled because credentials were updated."
        alert_level = "info"
        show_manual_mega_link = False
    elif display.overall == "Successful":
        if is_stale_result:
            status_label = "Superseded"
            guidance_message = ""
            alert_level = "info"
        else:
            status_label = "Verification confirmed"
            guidance_message = (
                f"Both sign-in and immediate session closure were confirmed for credential version {version}. "
                "Verification alone does not establish unattended feasibility or inactivity credit."
            )
            alert_level = "success"
        show_manual_mega_link = False
    elif display.overall == "Failed" and failure_code == "account_mismatch":
        status_label = "Account mismatch"
        if latest_attempt.signout_outcome == MegaVerificationAttempt.SIGNOUT_CONFIRMED:
            guidance_message = (
                "Sign-in did not confirm the expected MEGA account identifier, so verification "
                "was rejected and the opened session was closed."
            )
        else:
            guidance_message = (
                "Sign-in did not confirm the expected MEGA account identifier, so verification "
                "was rejected."
            )
        alert_level = "warning" if open_session_warning else "danger"
        show_manual_mega_link = open_session_warning
    elif display.overall == "Partial":
        status_label = "Session closure not confirmed"
        guidance_message = _OPEN_SESSION_WARNING_MESSAGE
        alert_level = "warning"
        show_manual_mega_link = True
    elif (
        display.overall == "Failed"
        and latest_attempt.signin_outcome == MegaVerificationAttempt.SIGNIN_REJECTED
    ):
        status_label = "Credentials rejected"
        guidance_message = (
            "MEGA rejected these credentials. Update credentials for this account "
            "and try verifying again."
        )
        alert_level = "danger"
        show_manual_mega_link = False
    elif (
        display.overall == "Failed"
        and latest_attempt.signin_outcome
        == MegaVerificationAttempt.SIGNIN_AUTH_REQUIRED
    ):
        status_label = "MFA or challenge required"
        guidance_message = (
            "MEGA requested an additional authentication challenge (such as two-factor authentication). "
            "MegaLogin does not store MFA codes or authenticator seeds. "
            "Sign in directly through MEGA instead."
        )
        alert_level = "warning"
        show_manual_mega_link = True
    elif failure_code == "provider_error":
        status_label = "Temporary service error"
        guidance_message = (
            "MEGA returned a temporary service error before verification completed. "
            "Try again later or sign in directly through MEGA."
        )
        alert_level = "warning"
        show_manual_mega_link = True
    elif failure_code == "network_error":
        status_label = "Network error"
        guidance_message = (
            "A network error interrupted verification before it completed. "
            "Try again later or sign in directly through MEGA."
        )
        alert_level = "warning"
        show_manual_mega_link = True
    elif failure_code in (
        "credential_decryption_failed",
        "credential_binding_mismatch",
    ):
        status_label = "Credential check failed"
        guidance_message = (
            "Stored credentials could not be verified safely. "
            "Update credentials for this account and try verifying again."
        )
        alert_level = "danger"
        show_manual_mega_link = False
    else:
        status_label = "Outcome unconfirmed"
        guidance_message = (
            "Verification ended with an unknown outcome. "
            "Do not assume the account is verified—retry or sign in directly through MEGA."
        )
        alert_level = "warning"
        show_manual_mega_link = True

    return _VerificationDisplay(
        badge=""
        if status_label == "Superseded"
        else (display.overall or display.status),
        has_active_attempt=has_active_attempt,
        status_label=status_label,
        signin_label=display.signin,
        signout_label=display.signout,
        guidance_message=guidance_message,
        alert_level=alert_level,
        show_manual_mega_link=show_manual_mega_link,
        open_session_warning=open_session_warning,
        open_session_warning_message=open_session_warning_message,
        stale_notice=stale_notice,
        verify_button_label=verify_button_label,
        attempt_timestamp=attempt_timestamp,
    )


def _classify_execution_outcome(
    latest_execution: Execution,
    *,
    is_stale_result: bool,
    display: OutcomeDisplay,
) -> tuple[str, str, str, str, bool]:
    """Return (status_label, outcome_label, guidance, alert_level, show_manual_link)."""
    version = latest_execution.credential_version
    status = latest_execution.status
    open_session_warning = bool(display.closure_warning)
    failure_code = latest_execution.failure_code

    if settings.HOSTED_MANUAL_STAGE and status in (
        Execution.STATUS_QUEUED,
        Execution.STATUS_RUNNING,
    ):
        return (
            "Unresolved scheduled run",
            "Paused",
            "The manual worker leaves this request untouched. Review its status before resuming automation.",
            "warning",
            False,
        )
    if status == Execution.STATUS_QUEUED:
        return (
            "Scheduled run queued",
            "Queued",
            (
                f"Waiting for the scheduled worker to run for credential version {version} "
                "(MEGA_MODE=simulated). Live MEGA execution remains off in Phase 5."
            ),
            "info",
            False,
        )
    if status == Execution.STATUS_RUNNING:
        return (
            "Scheduled run in progress",
            "Running (In progress)",
            (
                f"The scheduled worker is running a simulated cycle for credential version "
                f"{version} (MEGA_MODE=simulated, zero live MEGA calls). "
                "Live MEGA execution remains off in Phase 5."
            ),
            "info",
            False,
        )
    if status == Execution.STATUS_CANCELLED:
        return (
            "Cancelled",
            "Cancelled",
            _EXEC_CANCEL_REASONS.get(
                failure_code,
                "Previous scheduled run was cancelled before contacting MEGA.",
            ),
            "info",
            False,
        )
    if display.overall == "Successful":
        if is_stale_result:
            return ("Superseded", "Superseded", "", "info", False)
        return (
            "Scheduled run successful",
            "Successful",
            (
                f"Simulated sign-in and immediate sign-out succeeded for credential version "
                f"{version} (MEGA_MODE=simulated). Live MEGA remains disabled in Phase 5, "
                "and simulated success does not prove MEGA inactivity credit."
            ),
            "success",
            False,
        )
    if display.overall == "Missed":
        return (
            "Missed",
            "Missed",
            (
                "The planned local calendar day elapsed before this scheduled run could "
                "execute. Next month's scheduled date was kept with no catch-up run. "
                "Sign in manually through MEGA to maintain account activity."
            ),
            "warning",
            True,
        )
    if display.overall == "Failed" and failure_code == "account_mismatch":
        if latest_execution.signout_outcome == Execution.SIGNOUT_CONFIRMED:
            guidance = (
                "Sign-in did not confirm the expected MEGA account identifier, so the "
                "scheduled run failed and the opened session was closed. Automation was "
                "paused; update credentials and verify the account before re-enabling."
            )
        else:
            guidance = (
                "Sign-in did not confirm the expected MEGA account identifier, so the "
                "scheduled run failed. Automation was paused; update credentials and "
                "verify the account before re-enabling."
            )
        return (
            "Account mismatch",
            "Failed",
            guidance,
            "warning" if open_session_warning else "danger",
            open_session_warning,
        )
    if failure_code == "worker_interrupted":
        return (
            "Outcome unconfirmed",
            "Unconfirmed",
            (
                "The previous scheduled run was interrupted. Session closure is uncertain. "
                "Review active MEGA sessions directly. Monthly automation remains paused without replay."
                if settings.HOSTED_MANUAL_STAGE
                else "The previous scheduled run was interrupted before finishing, leaving the "
                "session state uncertain. Automation was paused without automatic replay; "
                "review active MEGA sessions and explicitly re-enable scheduling."
            ),
            "warning",
            True,
        )
    if display.overall == "Partial":
        return (
            "Session closure not confirmed",
            display.overall,
            _EXEC_OPEN_SESSION_WARNING_MESSAGE,
            "warning",
            True,
        )
    if (
        display.overall == "Failed"
        and latest_execution.signin_outcome == Execution.SIGNIN_AUTH_REQUIRED
    ):
        return (
            "MFA or challenge required",
            "Failed",
            (
                "MEGA requested an additional authentication challenge (such as "
                "two-factor authentication). MegaLogin does not store MFA codes or "
                "authenticator seeds. Automation was paused; sign in directly through "
                "MEGA instead."
            ),
            "warning",
            True,
        )
    if (
        display.overall == "Failed"
        and latest_execution.signin_outcome == Execution.SIGNIN_REJECTED
    ):
        failure_code = "invalid_credentials"
    if display.overall == "Failed" and failure_code in _EXEC_FAILURE_GUIDANCE:
        label, guidance, level, show_link = _EXEC_FAILURE_GUIDANCE[failure_code]
        return label, "Failed", guidance, level, show_link

    return (
        "Outcome unconfirmed",
        display.overall or display.status,
        (
            "The scheduled run ended with an unknown or unconfirmed outcome. "
            "Do not assume MEGA received activity—sign in directly through MEGA if needed."
        ),
        "warning",
        True,
    )


def _format_execution_timestamp(
    execution: Execution,
    schedule: Schedule | None,
) -> str:
    exec_timestamp = (
        execution.finished_at or execution.claimed_at or execution.created_at
    )
    if exec_timestamp is None:
        return ""
    if schedule is not None:
        local_exec, utc_exec = format_schedule_instant(
            exec_timestamp,
            schedule.time_zone,
        )
        return f"{local_exec} · {utc_exec}"
    return exec_timestamp.astimezone(dt_timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _build_execution_display(
    link: MegaLink,
    schedule: Schedule | None,
    latest_execution: Execution | None,
) -> _ExecutionDisplay:
    if latest_execution is None:
        return _ExecutionDisplay(
            notice_label="",
            exec_status_label="",
            exec_outcome_label="",
            exec_signin_label="",
            exec_signout_label="",
            exec_guidance_message="",
            exec_alert_level="info",
            exec_open_session_warning=False,
            exec_open_session_warning_message="",
            exec_stale_notice="",
            exec_show_manual_mega_link=False,
            exec_timestamp_text="",
            exec_period="",
        )

    display = describe_outcome(latest_execution)
    exec_timestamp_text = _format_execution_timestamp(latest_execution, schedule)

    is_stale_result = _is_stale_credential_result(
        stale_flag=latest_execution.stale_credential_result,
        status=latest_execution.status,
        completed_status=Execution.STATUS_COMPLETED,
        credential_version=latest_execution.credential_version,
        current_credential_version=link.current_credential_version,
    )
    stale_notice = _EXEC_STALE_CREDENTIAL_NOTICE if is_stale_result else ""
    open_session_warning = bool(display.closure_warning)
    open_session_warning_message = (
        _EXEC_OPEN_SESSION_WARNING_MESSAGE if open_session_warning else ""
    )

    status_label, outcome_label, guidance, alert_level, show_manual_link = (
        _classify_execution_outcome(
            latest_execution,
            is_stale_result=is_stale_result,
            display=display,
        )
    )
    return _ExecutionDisplay(
        notice_label=notice_label(
            latest_execution.kind,
            display,
            getattr(latest_execution, "notice_status", None),
        ),
        exec_status_label=status_label,
        exec_outcome_label=outcome_label,
        exec_signin_label=display.signin,
        exec_signout_label=display.signout,
        exec_guidance_message=guidance,
        exec_alert_level=alert_level,
        exec_open_session_warning=open_session_warning,
        exec_open_session_warning_message=open_session_warning_message,
        exec_stale_notice=stale_notice,
        exec_show_manual_mega_link=show_manual_link,
        exec_timestamp_text=exec_timestamp_text,
        exec_period=latest_execution.effective_local_period,
    )


def _classify_manual_test_outcome(
    latest_manual_test: Execution,
    *,
    is_stale_result: bool,
    display: OutcomeDisplay,
) -> tuple[str, str, str, str, bool]:
    """Return (status_label, outcome_label, guidance, alert_level, show_manual_link)."""
    version = latest_manual_test.credential_version
    status = latest_manual_test.status
    open_session_warning = bool(display.closure_warning)
    failure_code = latest_manual_test.failure_code

    if status == Execution.STATUS_QUEUED:
        return (
            "Manual test queued",
            "Queued",
            (
                f"Waiting for the manual test worker to test credential version "
                f"{version} (MEGA_MODE=simulated). Live MEGA remains off in Phase 5, "
                "and a manual test does not change your monthly schedule."
            ),
            "info",
            False,
        )
    if status == Execution.STATUS_RUNNING:
        return (
            "Manual test in progress",
            "Running (In progress)",
            (
                f"The manual test worker is running a simulated sign-in and immediate "
                f"sign-out test for credential version {version} "
                "(MEGA_MODE=simulated, zero live MEGA calls). Live MEGA remains off in "
                "Phase 5, and a manual test does not change your monthly schedule."
            ),
            "info",
            False,
        )
    if status == Execution.STATUS_CANCELLED:
        if failure_code == REQUEST_EXPIRED:
            return (display.reason, display.status, display.action, "info", False)
        return (
            "Cancelled",
            "Cancelled",
            _MANUAL_CANCEL_REASONS.get(
                failure_code,
                "Previous manual test was cancelled before contacting MEGA.",
            ),
            "info",
            False,
        )
    if display.overall == "Successful":
        if is_stale_result:
            return ("Superseded", "Superseded", "", "info", False)
        return (
            "Manual test successful",
            "Successful",
            (
                f"Simulated sign-in and immediate sign-out succeeded for credential "
                f"version {version} (MEGA_MODE=simulated). Live MEGA remains disabled "
                "in Phase 5; a manual test does not prove MEGA inactivity credit or "
                "change your monthly schedule."
            ),
            "success",
            False,
        )
    if display.overall == "Failed" and failure_code == "account_mismatch":
        if latest_manual_test.signout_outcome == Execution.SIGNOUT_CONFIRMED:
            guidance = (
                "Sign-in did not confirm the expected MEGA account identifier, so the "
                "manual test failed and the opened session was closed. Update "
                "credentials and verify the account again."
            )
        else:
            guidance = (
                "Sign-in did not confirm the expected MEGA account identifier, so the "
                "manual test failed. Review active MEGA sessions directly, update "
                "credentials, and verify the account again."
            )
        return (
            "Account mismatch",
            "Failed",
            guidance,
            "warning" if open_session_warning else "danger",
            open_session_warning,
        )
    if failure_code == "worker_interrupted":
        return (
            "Outcome unconfirmed",
            "Unconfirmed",
            (
                "The previous manual test was interrupted before finishing, leaving "
                "session state uncertain. It was not automatically replayed; review "
                "active MEGA sessions directly."
            ),
            "warning",
            True,
        )
    if display.overall == "Partial":
        return (
            "Session closure not confirmed",
            display.overall,
            _MANUAL_OPEN_SESSION_WARNING_MESSAGE,
            "warning",
            True,
        )
    if (
        display.overall == "Failed"
        and latest_manual_test.signin_outcome == Execution.SIGNIN_AUTH_REQUIRED
    ):
        return (
            "MFA or challenge required",
            "Failed",
            (
                "MEGA requested an additional authentication challenge (such as "
                "two-factor authentication) during the manual test. MegaLogin does "
                "not store MFA codes or authenticator seeds. Sign in directly through "
                "MEGA instead."
            ),
            "warning",
            True,
        )
    if (
        display.overall == "Failed"
        and latest_manual_test.signin_outcome == Execution.SIGNIN_REJECTED
    ):
        failure_code = "invalid_credentials"
    if display.overall == "Failed" and failure_code in _MANUAL_FAILURE_GUIDANCE:
        label, guidance, level, show_link = _MANUAL_FAILURE_GUIDANCE[failure_code]
        return label, "Failed", guidance, level, show_link

    return (
        "Outcome unconfirmed",
        display.overall or display.status,
        (
            "The manual test ended with an unknown or unconfirmed outcome. "
            "Do not assume MEGA received activity—sign in directly through MEGA if needed."
        ),
        "warning",
        True,
    )


def _build_manual_test_display(
    link: MegaLink,
    schedule: Schedule | None,
    latest_manual_test: Execution | None,
) -> _ManualTestDisplay:
    if latest_manual_test is None:
        return _ManualTestDisplay(
            manual_status_label="",
            manual_outcome_label="",
            manual_signin_label="",
            manual_signout_label="",
            manual_guidance_message="",
            manual_alert_level="info",
            manual_open_session_warning=False,
            manual_open_session_warning_message="",
            manual_stale_notice="",
            manual_show_manual_mega_link=False,
            manual_timestamp_text="",
        )

    display = describe_outcome(latest_manual_test)
    manual_timestamp_text = _format_execution_timestamp(latest_manual_test, schedule)

    is_stale_result = _is_stale_credential_result(
        stale_flag=latest_manual_test.stale_credential_result,
        status=latest_manual_test.status,
        completed_status=Execution.STATUS_COMPLETED,
        credential_version=latest_manual_test.credential_version,
        current_credential_version=link.current_credential_version,
    )
    stale_notice = _MANUAL_STALE_CREDENTIAL_NOTICE if is_stale_result else ""
    open_session_warning = bool(display.closure_warning)
    open_session_warning_message = (
        _MANUAL_OPEN_SESSION_WARNING_MESSAGE if open_session_warning else ""
    )

    status_label, outcome_label, guidance, alert_level, show_manual_link = (
        _classify_manual_test_outcome(
            latest_manual_test,
            is_stale_result=is_stale_result,
            display=display,
        )
    )
    return _ManualTestDisplay(
        manual_status_label=status_label,
        manual_outcome_label=outcome_label,
        manual_signin_label=display.signin,
        manual_signout_label=display.signout,
        manual_guidance_message=guidance,
        manual_alert_level=alert_level,
        manual_open_session_warning=open_session_warning,
        manual_open_session_warning_message=open_session_warning_message,
        manual_stale_notice=stale_notice,
        manual_show_manual_mega_link=show_manual_link,
        manual_timestamp_text=manual_timestamp_text,
    )


def build_mega_link_display_entry(
    link: MegaLink,
    latest_attempt: MegaVerificationAttempt | None,
    schedule: Schedule | None = None,
    latest_execution: Execution | None = None,
    latest_manual_test: Execution | None = None,
) -> MegaLinkDisplayEntry:
    (
        has_schedule,
        schedule_enabled,
        can_enable_schedule,
        schedule_summary_label,
        schedule_detail_text,
        last_successful_run_text,
    ) = _build_schedule_display(link, schedule)
    verif = _build_verification_display(link, latest_attempt)
    exec_display = _build_execution_display(link, schedule, latest_execution)
    manual_display = _build_manual_test_display(link, schedule, latest_manual_test)

    is_currently_verified_and_eligible = (
        link.eligibility_confirmed_at is not None
        and link.verification_state == MegaLink.VERIFICATION_VERIFIED
        and link.verified_at is not None
        and link.verified_credential_version == link.current_credential_version
    )
    has_active_scheduled = link.automation_state == MegaLink.AUTOMATION_IN_PROGRESS or (
        latest_execution is not None
        and latest_execution.status
        in (Execution.STATUS_QUEUED, Execution.STATUS_RUNNING)
    )
    has_active_manual_test = (
        latest_manual_test is not None
        and latest_manual_test.status
        in (Execution.STATUS_QUEUED, Execution.STATUS_RUNNING)
    )
    show_test_now_button = is_currently_verified_and_eligible or has_active_manual_test
    test_now_disabled = (
        verif.has_active_attempt or has_active_scheduled or has_active_manual_test
    )
    test_now_button_label = (
        "Manual test in progress" if has_active_manual_test else "Test now"
    )
    verify_button_disabled = (
        verif.has_active_attempt or has_active_scheduled or has_active_manual_test
    )

    empty_history = ""
    if latest_execution is None and latest_manual_test is None:
        if getattr(link, "history_may_have_expired", False):
            if latest_attempt is None:
                empty_history = "No activity in the last 12 months."
            else:
                empty_history = "No manual test or scheduled run in the last 12 months."
        elif latest_attempt is None:
            empty_history = "No attempt yet."
        else:
            empty_history = "No manual test or scheduled run yet."

    automation_labels = dict(MegaLink.AUTOMATION_CHOICES)
    if settings.HOSTED_MANUAL_STAGE:
        automation_labels[MegaLink.AUTOMATION_SCHEDULED] = "Paused"
        automation_labels[MegaLink.AUTOMATION_IN_PROGRESS] = "Unresolved scheduled run"
    return MegaLinkDisplayEntry(
        link=link,
        verification_state_label=dict(MegaLink.VERIFICATION_CHOICES).get(
            link.verification_state, "Unknown"
        ),
        automation_state_label=automation_labels.get(link.automation_state, "Unknown"),
        verification_badge=verif.badge,
        manual_retry_proof=retry_proof_for(link, latest_manual_test),
        verification_retry_proof=retry_proof_for(link, latest_attempt),
        exec_notice_label=exec_display.notice_label,
        attention=latest_unresolved_notice(link),
        empty_history=empty_history,
        latest_attempt=latest_attempt,
        has_active_attempt=verif.has_active_attempt,
        status_label=verif.status_label,
        signin_label=verif.signin_label,
        signout_label=verif.signout_label,
        guidance_message=verif.guidance_message,
        alert_level=verif.alert_level,
        show_manual_mega_link=verif.show_manual_mega_link,
        open_session_warning=verif.open_session_warning,
        open_session_warning_message=verif.open_session_warning_message,
        stale_notice=verif.stale_notice,
        verify_button_label=verif.verify_button_label,
        attempt_timestamp=verif.attempt_timestamp,
        schedule=schedule,
        has_schedule=has_schedule,
        schedule_enabled=schedule_enabled,
        can_enable_schedule=can_enable_schedule,
        schedule_summary_label=schedule_summary_label,
        schedule_detail_text=schedule_detail_text,
        last_successful_run_text=last_successful_run_text,
        automation_guidance_message=_build_automation_guidance_message(
            link, latest_execution, latest_manual_test
        ),
        latest_execution=latest_execution,
        exec_status_label=exec_display.exec_status_label,
        exec_outcome_label=exec_display.exec_outcome_label,
        exec_signin_label=exec_display.exec_signin_label,
        exec_signout_label=exec_display.exec_signout_label,
        exec_guidance_message=exec_display.exec_guidance_message,
        exec_alert_level=exec_display.exec_alert_level,
        exec_open_session_warning=exec_display.exec_open_session_warning,
        exec_open_session_warning_message=exec_display.exec_open_session_warning_message,
        exec_stale_notice=exec_display.exec_stale_notice,
        exec_show_manual_mega_link=exec_display.exec_show_manual_mega_link,
        exec_timestamp_text=exec_display.exec_timestamp_text,
        exec_period=exec_display.exec_period,
        latest_manual_test=latest_manual_test,
        show_test_now_button=show_test_now_button,
        test_now_disabled=test_now_disabled,
        test_now_button_label=test_now_button_label,
        verify_button_disabled=verify_button_disabled,
        manual_status_label=manual_display.manual_status_label,
        manual_outcome_label=manual_display.manual_outcome_label,
        manual_signin_label=manual_display.manual_signin_label,
        manual_signout_label=manual_display.manual_signout_label,
        manual_guidance_message=manual_display.manual_guidance_message,
        manual_alert_level=manual_display.manual_alert_level,
        manual_open_session_warning=manual_display.manual_open_session_warning,
        manual_open_session_warning_message=manual_display.manual_open_session_warning_message,
        manual_stale_notice=manual_display.manual_stale_notice,
        manual_show_manual_mega_link=manual_display.manual_show_manual_mega_link,
        manual_timestamp_text=manual_display.manual_timestamp_text,
    )


def build_link_entries(
    link_rows: list[tuple[MegaLink, MegaVerificationAttempt | None, Schedule | None]],
    *,
    now_utc: datetime | None = None,
) -> list[MegaLinkDisplayEntry]:
    latest_execs, latest_manual_tests = latest_executions_by_link_id(
        [link.pk for link, _, _ in link_rows], now_utc=now_utc
    )
    return [
        build_mega_link_display_entry(
            link,
            latest_attempt,
            schedule,
            latest_execution=latest_execs.get(link.pk),
            latest_manual_test=latest_manual_tests.get(link.pk),
        )
        for link, latest_attempt, schedule in link_rows
    ]


def manual_backup_summary() -> dict[str, int] | None:
    if not settings.HOSTED_MANUAL_STAGE:
        return None
    # Include retained payloads even after their export window has elapsed.
    # PostgreSQL length(bytea) counts bytes without fetching ciphertext into Django.
    pending = Q(status__in=("pending", "retry", "running"), payload__isnull=False)
    return BackupRequest.objects.aggregate(
        pending=Count("pk", filter=pending),
        overdue=Count("pk", filter=pending & expired(timezone.now())),
        payload_bytes=Sum(Length("payload"), filter=pending, default=0),
        failed=Count("pk", filter=Q(status="failed")),
    )


def build_dashboard_context(
    request: HttpRequest,
    *,
    owner: Owner | None = None,
    automation_error: str | None = None,
    verification_error: str | None = None,
    manual_test_error: str | None = None,
) -> dict[str, Any]:
    current_owner = owner if owner is not None else Owner.get_current()
    now = history.read_now()
    link_rows = (
        list_owner_mega_links_for_dashboard(current_owner, now_utc=now)
        if current_owner is not None
        else []
    )
    mega_links = [link for link, _, _ in link_rows]
    mega_link_entries = build_link_entries(link_rows, now_utc=now)
    mega_status_key = request.GET.get("mega", "")
    message = MEGA_STATUS_MESSAGES.get(mega_status_key)
    if settings.HOSTED_MANUAL_STAGE and mega_status_key in (
        "schedule_enabled",
        "schedule_saved",
    ):
        message = None
    if getattr(settings, "HOSTED_WAKES", False):
        message = _HOSTED_QUEUE_MESSAGES.get(mega_status_key, message)
    if mega_status_key in _HOSTED_QUEUE_MESSAGES:
        # Refreshing the POST redirect can outlive the queued request.
        pending = (
            entry.latest_manual_test
            if mega_status_key == "manual_test_queued"
            else entry.latest_attempt
            for entry in mega_link_entries
        )
        if not any(row and row.status == Execution.STATUS_QUEUED for row in pending):
            message = None
    return {
        "manual_backups": manual_backup_summary(),
        "password_changed": request.GET.get("password_changed") == "1",
        "mega_status_message": message,
        "automation_error": automation_error,
        "verification_error": verification_error,
        "manual_test_error": manual_test_error,
        "mega_links": mega_links,
        "mega_link_entries": mega_link_entries,
    }


def _invalidate_other_sessions(request: HttpRequest, user_pk: Any) -> None:
    current_key = request.session.session_key
    target_user_id = str(user_pk)
    queryset = Session.objects.all()
    if current_key:
        queryset = queryset.exclude(session_key=current_key)
    for session in queryset:
        decoded = session.get_decoded()
        if str(decoded.get("_auth_user_id", "")) == target_user_id:
            session.delete()


@require_http_methods(["GET"])
def home(request: HttpRequest) -> HttpResponseBase:
    return render(
        request,
        "home.html",
        {"is_owner": Owner.is_owner_user(request.user)},
    )


@no_store
@require_http_methods(["GET", "POST"])
def login_view(request: HttpRequest) -> HttpResponseBase:
    if Owner.is_owner_user(request.user):
        return redirect("dashboard")

    if request.method == "POST":
        raw_username = request.POST.get("username", "")
        if is_login_throttled(request, raw_username):
            logger.warning("owner_login_throttled")
            form = OwnerLoginForm(request=request)
            form.cleaned_data = {}
            form.add_error(None, INVALID_CREDENTIALS_MESSAGE)
            return render(request, "accounts/login.html", {"form": form})

        form = OwnerLoginForm(request=request, data=request.POST)
        if form.is_valid():
            user = form.get_user()
            if user is not None:
                clear_login_throttle(request, raw_username)
                login(request, user)
                stamp_owner_session(request)
                logger.info("owner_login_succeeded")
                return redirect("dashboard")
        record_login_failure(request, raw_username)
        logger.warning("owner_login_failed")
    else:
        form = OwnerLoginForm(request=request)

    return render(request, "accounts/login.html", {"form": form})


@no_store
@owner_required
@require_http_methods(["GET"])
def dashboard_view(request: HttpRequest) -> HttpResponseBase:
    return render(
        request,
        "accounts/dashboard.html",
        build_dashboard_context(request),
    )


@no_store
@owner_required
@require_http_methods(["GET", "POST"])
def password_change_view(request: HttpRequest) -> HttpResponseBase:
    user = cast(AbstractBaseUser, request.user)
    if request.method == "POST":
        form = OwnerPasswordChangeForm(user=user, data=request.POST)
        if form.is_valid():
            updated_user = form.save()
            update_session_auth_hash(request, updated_user)
            _invalidate_other_sessions(request, updated_user.pk)
            logger.info("owner_password_changed")
            return redirect(f"{reverse('dashboard')}?password_changed=1")
    else:
        form = OwnerPasswordChangeForm(user=user)

    return render(request, "accounts/password_change.html", {"form": form})


@no_store
@require_POST
def logout_view(request: HttpRequest) -> HttpResponseBase:
    was_owner = Owner.is_owner_user(request.user)
    logout(request)
    if was_owner:
        logger.info("owner_logout")
    return redirect("login")
