import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured


def required_env(name):
    value = os.environ.get(name)
    if not value:
        raise ImproperlyConfigured(f"Set {name} in the startup shell.")
    return value


APP_DIR = Path(__file__).resolve().parents[1]
SECRET_KEY = required_env("DJANGO_SECRET_KEY")
DEBUG = False
ALLOWED_HOSTS = ["localhost", "127.0.0.1", "[::1]"]
ROOT_URLCONF = "megalogin.config.urls"
WSGI_APPLICATION = "megalogin.config.wsgi.application"
INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "django.contrib.sessions",
    "django.contrib.staticfiles",
    "megalogin.accounts",
    "megalogin.mega",
    "megalogin.activity",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "megalogin.accounts.middleware.OwnerSessionDeadlineMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": "megalogin",
        "USER": "megalogin",
        "PASSWORD": required_env("POSTGRES_PASSWORD"),
        "HOST": "127.0.0.1",
        "PORT": "55432",
    }
}
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [APP_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
            ],
        },
    }
]
LOGIN_URL = "/login/"
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
STATIC_URL = "/static/"
STATICFILES_DIRS = [APP_DIR / "static"]
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.Argon2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
]

_VALIDATOR_NAMES = (
    "UserAttributeSimilarityValidator",
    "MinimumLengthValidator",
    "CommonPasswordValidator",
    "NumericPasswordValidator",
)
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": f"django.contrib.auth.password_validation.{name}"}
    for name in _VALIDATOR_NAMES
]

OWNER_SESSION_IDLE_TIMEOUT_SECONDS = 30 * 60
OWNER_SESSION_ABSOLUTE_TIMEOUT_SECONDS = 12 * 60 * 60

LOGIN_THROTTLE_MAX_ATTEMPTS = 5
LOGIN_THROTTLE_WINDOW_SECONDS = 10 * 60
LOGIN_THROTTLE_COOLDOWN_SECONDS = 10 * 60
LOGIN_THROTTLE_MAX_BUCKETS = 1024

CREDENTIAL_PUBLIC_KEY: str = os.environ.get("CREDENTIAL_PUBLIC_KEY", "")
CREDENTIAL_KEY_VERSION: str = os.environ.get("CREDENTIAL_KEY_VERSION", "")

PROCESS_ROLE: str = "web"
HOSTED_MANUAL_STAGE = False
NOTICE_MODE: str = os.environ.get("NOTICE_MODE", "simulated")
MEGA_MODE: str = os.environ.get("MEGA_MODE", "simulated").strip().casefold()

_FALSY_ENV_VALUES = frozenset({"", "0", "false", "no", "off"})


def _parse_fail_closed_bool(name: str) -> bool:
    return os.environ.get(name, "").strip().casefold() not in _FALSY_ENV_VALUES


MEGA_LIVE_ENABLED: bool = _parse_fail_closed_bool("MEGA_LIVE_ENABLED")
MEGA_SCHEDULING_ENABLED: bool = _parse_fail_closed_bool("MEGA_SCHEDULING_ENABLED")

BACKUP_PUBLIC_KEY = os.environ.get("BACKUP_PUBLIC_KEY", "")
