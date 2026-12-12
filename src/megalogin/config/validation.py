"""Loopback-only web process in a disposable Linux container."""

from .ci_deploy import *  # noqa: F403
from .runtime import validate_keys, validation_database
from .settings import APP_DIR
from .settings import MIDDLEWARE as BASE_MIDDLEWARE

validate_keys("web")
DATABASES = {"default": validation_database("web")}
ALLOWED_HOSTS = ["localhost", "127.0.0.1"]
CSRF_TRUSTED_ORIGINS = ["https://localhost", "https://127.0.0.1"]
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
MIDDLEWARE = [
    BASE_MIDDLEWARE[0],
    "whitenoise.middleware.WhiteNoiseMiddleware",
    *BASE_MIDDLEWARE[1:],
]
STATIC_ROOT = APP_DIR.parent / "collected"
WHITENOISE_USE_FINDERS = True
WHITENOISE_AUTOREFRESH = False
