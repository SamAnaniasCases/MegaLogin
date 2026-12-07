from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from datetime import timezone as dt_timezone
from typing import Any, cast
from zoneinfo import ZoneInfo

from django.contrib.auth import login, logout, update_session_auth_hash
from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.sessions.models import Session
from django.http import HttpRequest, HttpResponseBase
from django.shortcuts import redirect, render
from django.urls import reverse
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
from megalogin.activity.models import Schedule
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
    "schedule_disabled": "Monthly schedule paused. Preferred day and time zone were kept, and the next planned run was cleared.",
}

_OPEN_SESSION_WARNING_MESSAGE = (
    "Sign-in succeeded, but immediate session closure was not confirmed. "
    "A MEGA session may still be open—review your active sessions in MEGA directly. "
    "Verification stays blocked until both sign-in and session closure are confirmed."
)
_STALE_CREDENTIAL_NOTICE = "This result was for an older credential version and did not verify the current credentials."
_SIGNIN_OUTCOME_LABELS: dict[str, str] = {
    MegaVerificationAttempt.SIGNIN_NOT_ATTEMPTED: "Not attempted",
    MegaVerificationAttempt.SIGNIN_CONFIRMED: "Confirmed",
    MegaVerificationAttempt.SIGNIN_REJECTED: "Rejected",
    MegaVerificationAttempt.SIGNIN_AUTH_REQUIRED: "Authentication required",
    MegaVerificationAttempt.SIGNIN_ERROR: "Service error",
    MegaVerificationAttempt.SIGNIN_UNKNOWN: "Unknown",
}
_SIGNOUT_OUTCOME_LABELS: dict[str, str] = {
    MegaVerificationAttempt.SIGNOUT_NOT_ATTEMPTED: "Not attempted",
    MegaVerificationAttempt.SIGNOUT_CONFIRMED: "Confirmed",
    MegaVerificationAttempt.SIGNOUT_FAILED: "Failed",
    MegaVerificationAttempt.SIGNOUT_UNCONFIRMED: "Unconfirmed",
}


@dataclass(frozen=True)
class MegaLinkDisplayEntry:
    link: MegaLink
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
        is_currently_verified
        and schedule is not None
        and not schedule.is_enabled
        and link.automation_state != MegaLink.AUTOMATION_IN_PROGRESS
    )
    if schedule is None:
        summary_label = "Not configured"
        if is_currently_verified:
            detail_text = "No monthly day or IANA time zone saved yet."
        else:
            detail_text = (
                "No monthly day or IANA time zone saved yet. "
                "Simulated scheduling stays off until verification is confirmed."
            )
        return (
            has_schedule,
            schedule_enabled,
            can_enable_schedule,
            summary_label,
            detail_text,
            "None yet",
        )

    if schedule.is_enabled and schedule.next_due_at is not None:
        local_due, utc_due = format_schedule_instant(
            schedule.next_due_at,
            schedule.time_zone,
        )
        summary_label = "Scheduled (simulated)"
        detail_text = (
            f"Preferred day {schedule.preferred_day} · {schedule.time_zone} · "
            f"Next planned run: {local_due} · {utc_due} · "
            f"Period {schedule.effective_local_period}"
        )
    else:
        summary_label = "Paused — next run unavailable"
        detail_text = (
            f"Preferred day {schedule.preferred_day} · {schedule.time_zone} · "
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


def build_mega_link_display_entry(
    link: MegaLink,
    latest_attempt: MegaVerificationAttempt | None,
    schedule: Schedule | None = None,
) -> MegaLinkDisplayEntry:
    (
        has_schedule,
        schedule_enabled,
        can_enable_schedule,
        schedule_summary_label,
        schedule_detail_text,
        last_successful_run_text,
    ) = _build_schedule_display(link, schedule)

    is_verified = link.verification_state == MegaLink.VERIFICATION_VERIFIED
    if latest_attempt is None:
        return MegaLinkDisplayEntry(
            link=link,
            latest_attempt=None,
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
            schedule=schedule,
            has_schedule=has_schedule,
            schedule_enabled=schedule_enabled,
            can_enable_schedule=can_enable_schedule,
            schedule_summary_label=schedule_summary_label,
            schedule_detail_text=schedule_detail_text,
            last_successful_run_text=last_successful_run_text,
        )

    has_active_attempt = latest_attempt.status in (
        MegaVerificationAttempt.STATUS_QUEUED,
        MegaVerificationAttempt.STATUS_RUNNING,
    )
    signin_label = _SIGNIN_OUTCOME_LABELS.get(latest_attempt.signin_outcome, "Unknown")
    signout_label = _SIGNOUT_OUTCOME_LABELS.get(
        latest_attempt.signout_outcome, "Unconfirmed"
    )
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
    is_stale_result = latest_attempt.stale_credential_result or (
        latest_attempt.status == MegaVerificationAttempt.STATUS_COMPLETED
        and latest_attempt.credential_version != link.current_credential_version
    )
    stale_notice = _STALE_CREDENTIAL_NOTICE if is_stale_result else ""
    open_session_warning = latest_attempt.failure_code in (
        "signout_failed",
        "signout_unconfirmed",
    ) or latest_attempt.signout_outcome in (
        MegaVerificationAttempt.SIGNOUT_FAILED,
        MegaVerificationAttempt.SIGNOUT_UNCONFIRMED,
    )
    open_session_warning_message = (
        _OPEN_SESSION_WARNING_MESSAGE if open_session_warning else ""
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
        or outcome == MegaVerificationAttempt.OUTCOME_CANCELLED
        or failure_code == "credentials_superseded"
    ):
        status_label = "Cancelled"
        guidance_message = "Previous verification attempt was cancelled because credentials were updated."
        alert_level = "info"
        show_manual_mega_link = False
    elif outcome == MegaVerificationAttempt.OUTCOME_SUCCESSFUL:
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
    elif failure_code == "account_mismatch":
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
    elif open_session_warning:
        status_label = "Session closure not confirmed"
        guidance_message = _OPEN_SESSION_WARNING_MESSAGE
        alert_level = "warning"
        show_manual_mega_link = True
    elif failure_code == "invalid_credentials":
        status_label = "Credentials rejected"
        guidance_message = (
            "MEGA rejected these credentials. Update credentials for this account "
            "and try verifying again."
        )
        alert_level = "danger"
        show_manual_mega_link = False
    elif failure_code == "mfa_required":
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

    return MegaLinkDisplayEntry(
        link=link,
        latest_attempt=latest_attempt,
        has_active_attempt=has_active_attempt,
        status_label=status_label,
        signin_label=signin_label,
        signout_label=signout_label,
        guidance_message=guidance_message,
        alert_level=alert_level,
        show_manual_mega_link=show_manual_mega_link,
        open_session_warning=open_session_warning,
        open_session_warning_message=open_session_warning_message,
        stale_notice=stale_notice,
        verify_button_label=verify_button_label,
        attempt_timestamp=attempt_timestamp,
        schedule=schedule,
        has_schedule=has_schedule,
        schedule_enabled=schedule_enabled,
        can_enable_schedule=can_enable_schedule,
        schedule_summary_label=schedule_summary_label,
        schedule_detail_text=schedule_detail_text,
        last_successful_run_text=last_successful_run_text,
    )


def build_dashboard_context(
    request: HttpRequest,
    *,
    owner: Owner | None = None,
    automation_error: str | None = None,
    verification_error: str | None = None,
) -> dict[str, Any]:
    current_owner = owner if owner is not None else Owner.get_current()
    link_rows = (
        list_owner_mega_links_for_dashboard(current_owner)
        if current_owner is not None
        else []
    )
    mega_links = [link for link, _, _ in link_rows]
    mega_link_entries = [
        build_mega_link_display_entry(link, latest_attempt, schedule)
        for link, latest_attempt, schedule in link_rows
    ]
    mega_status_key = request.GET.get("mega", "")
    return {
        "password_changed": request.GET.get("password_changed") == "1",
        "mega_status_message": MEGA_STATUS_MESSAGES.get(mega_status_key),
        "automation_error": automation_error,
        "verification_error": verification_error,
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
