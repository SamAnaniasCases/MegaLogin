from __future__ import annotations

import logging
from typing import Any, cast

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
from megalogin.mega.services import list_owner_mega_links

logger = logging.getLogger("megalogin.accounts.security")

MEGA_STATUS_MESSAGES: dict[str, str] = {
    "linked": "MEGA account linked. Verification is pending and automation remains disabled.",
    "credentials_updated": "MEGA credentials updated. Verification is pending and automation remains disabled.",
    "removed": "MEGA link removed and stored credentials deleted.",
    "automation_disabled": "Automation remains disabled for this MEGA account.",
}


def build_dashboard_context(
    request: HttpRequest,
    *,
    owner: Owner | None = None,
    automation_error: str | None = None,
) -> dict[str, Any]:
    current_owner = owner if owner is not None else Owner.get_current()
    mega_links = (
        list_owner_mega_links(current_owner) if current_owner is not None else []
    )
    mega_status_key = request.GET.get("mega", "")
    return {
        "password_changed": request.GET.get("password_changed") == "1",
        "mega_status_message": MEGA_STATUS_MESSAGES.get(mega_status_key),
        "automation_error": automation_error,
        "mega_links": mega_links,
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
