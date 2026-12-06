from __future__ import annotations

import logging
from collections.abc import Callable
from functools import wraps
from typing import Any, cast

from django.conf import settings
from django.contrib.auth import login, logout, update_session_auth_hash
from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.sessions.models import Session
from django.http import HttpRequest, HttpResponseBase, HttpResponseForbidden
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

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

logger = logging.getLogger("megalogin.accounts.security")


def _no_store(
    view_func: Callable[..., HttpResponseBase],
) -> Callable[..., HttpResponseBase]:
    cached_view = never_cache(view_func)

    @wraps(view_func)
    def _wrapped(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
        response = cached_view(request, *args, **kwargs)
        response["Cache-Control"] = "no-store, private"
        return response

    return _wrapped


def _owner_required(
    view_func: Callable[..., HttpResponseBase],
) -> Callable[..., HttpResponseBase]:
    @wraps(view_func)
    def _wrapped(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
        if not request.user.is_authenticated:
            return redirect(settings.LOGIN_URL)
        if not Owner.is_owner_user(request.user):
            return HttpResponseForbidden(
                "Access denied.",
                content_type="text/plain",
            )
        return view_func(request, *args, **kwargs)

    return _wrapped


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


@_no_store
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


@_no_store
@_owner_required
@require_http_methods(["GET"])
def dashboard_view(request: HttpRequest) -> HttpResponseBase:
    return render(
        request,
        "accounts/dashboard.html",
        {"password_changed": request.GET.get("password_changed") == "1"},
    )


@_no_store
@_owner_required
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


@_no_store
@require_POST
def logout_view(request: HttpRequest) -> HttpResponseBase:
    was_owner = Owner.is_owner_user(request.user)
    logout(request)
    if was_owner:
        logger.info("owner_logout")
    return redirect("login")
