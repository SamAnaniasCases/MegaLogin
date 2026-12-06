from __future__ import annotations

from collections.abc import Callable
from functools import wraps
from typing import Any

from django.conf import settings
from django.http import HttpRequest, HttpResponseBase, HttpResponseForbidden
from django.shortcuts import redirect
from django.views.decorators.cache import never_cache

from megalogin.accounts.models import Owner


def no_store(
    view_func: Callable[..., HttpResponseBase],
) -> Callable[..., HttpResponseBase]:
    cached_view = never_cache(view_func)

    @wraps(view_func)
    def _wrapped(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
        response = cached_view(request, *args, **kwargs)
        response["Cache-Control"] = "no-store, private"
        return response

    return _wrapped


def owner_required(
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
