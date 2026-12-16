"""Simulated web settings behind one explicitly trusted HTTPS ingress."""

import os
from collections.abc import Callable
from ipaddress import ip_address, ip_network

from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest

from .ci_deploy import *  # noqa: F403
from .runtime import (
    configure_hosted_runtime,
    hosted_configuration,
    hosted_host,
    hosted_port,
)
from .settings import MIDDLEWARE as BASE_MIDDLEWARE

PROCESS_ROLE = "web"
PORT = hosted_port("PORT", minimum=1024)
HOSTED_MANUAL_STAGE, _database = hosted_configuration(PROCESS_ROLE)
DATABASES = {"default": _database}
ALLOWED_HOSTS = [hosted_host("DJANGO_ALLOWED_HOST")]
CSRF_TRUSTED_ORIGINS = ["https://" + ALLOWED_HOSTS[0]]
if os.getenv("DJANGO_CSRF_TRUSTED_ORIGIN") != CSRF_TRUSTED_ORIGINS[0]:
    raise ImproperlyConfigured("Require matching HTTPS origin.")
try:
    TRUSTED_PROXY = ip_network(os.getenv("TRUSTED_PROXY_CIDR", ""))
    if TRUSTED_PROXY.prefixlen == 0:
        raise ValueError
except ValueError:
    raise ImproperlyConfigured("Require a trusted proxy network.") from None

SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
MIDDLEWARE = [
    "megalogin.config.hosted.trusted_ingress",
    BASE_MIDDLEWARE[0],
    "whitenoise.middleware.WhiteNoiseMiddleware",
    *BASE_MIDDLEWARE[1:],
]
WHITENOISE_USE_FINDERS = True
WHITENOISE_AUTOREFRESH = False
HOSTED_WAKES = True
LOGGING = configure_hosted_runtime()


def trusted_ingress(
    get_response: Callable[[HttpRequest], HttpResponse],
) -> Callable[[HttpRequest], HttpResponse]:
    """Validate the socket peer and a single scheme before redirects or static files."""

    def check(request: HttpRequest) -> HttpResponse:
        meta = request.META
        try:
            peer = ip_address(meta.get("REMOTE_ADDR", ""))
        except ValueError:
            return HttpResponseBadRequest()
        if (
            peer not in TRUSTED_PROXY
            or meta.get("HTTP_HOST", "").lower() != ALLOWED_HOSTS[0]
            or meta.get("HTTP_X_FORWARDED_HOST", ALLOWED_HOSTS[0]).lower()
            != ALLOWED_HOSTS[0]
            or meta.get("HTTP_X_FORWARDED_PORT", "443") != "443"
            or meta.get("HTTP_X_FORWARDED_PROTO") != "https"
            or any(
                name in meta
                for name in (
                    "HTTP_FORWARDED",
                    "HTTP_X_FORWARDED_SSL",
                    "HTTP_X_FORWARDED_PROTOCOL",
                )
            )
        ):
            return HttpResponseBadRequest()
        return get_response(request)

    return check
