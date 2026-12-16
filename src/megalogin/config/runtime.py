"""Opt-in simulated runtimes. Development settings retain their loopback defaults."""

import base64
import os
import re
import sys
from pathlib import Path
from typing import Any

from django.core.exceptions import ImproperlyConfigured
from django.db.backends.signals import connection_created
from nacl.public import PublicKey, SealedBox

from megalogin.mega.crypto import KEY_VERSION_PATTERN, validate_private_key_config
from megalogin.runtime.wake import export_host

_MODES = {
    "MEGA_MODE": "simulated",
    "NOTICE_MODE": "simulated",
    "MEGA_LIVE_ENABLED": "false",
    "MEGA_SCHEDULING_ENABLED": "false",
}


def validation_database(role: str) -> dict[str, Any]:
    cert = Path(os.getenv("LOCAL_PG_CA", ""))
    if (
        role not in {"web", "worker", "backup", "cleanup", "migration"}
        or not cert.is_absolute()
        or not cert.is_file()
        or any(os.getenv(k) != v for k, v in _MODES.items())
    ):
        raise ImproperlyConfigured(
            "Require an isolated role, simulated modes and local CA."
        )
    return {
        "ENGINE": "django.db.backends.postgresql",
        "HOST": "127.0.0.1",
        "PORT": "5432",
        "NAME": "megalogin",
        "USER": "phase4_" + role,
        "PASSWORD": os.environ["POSTGRES_PASSWORD"],
        "OPTIONS": {
            "sslmode": "verify-full",
            "sslrootcert": str(cert),
            "connect_timeout": 5,
        },
    }


def validate_keys(role: str) -> None:
    if os.getenv("BACKUP_PRIVATE_KEY") or (
        role != "worker" and os.getenv("CREDENTIAL_PRIVATE_KEY")
    ):
        raise ImproperlyConfigured("Unexpected private material.")
    if role in {"web", "worker"}:
        try:
            key = PublicKey(
                base64.b64decode(os.environ["BACKUP_PUBLIC_KEY"], validate=True)
            )
            if role == "worker":
                private = validate_private_key_config(
                    os.environ["CREDENTIAL_PRIVATE_KEY"]
                )
                if bytes(key) == bytes(private):
                    raise ValueError
                other = private.public_key
            else:
                other = PublicKey(
                    base64.b64decode(os.environ["CREDENTIAL_PUBLIC_KEY"], validate=True)
                )
            if key == other:
                raise ValueError
            for public in (key, other):
                SealedBox(public).encrypt(b"local-probe")
        except Exception:
            raise ImproperlyConfigured("Require separate valid test keys.") from None


def hosted_port(name: str, minimum: int = 1) -> str:
    value = os.getenv(name, "")
    if (
        not re.fullmatch(r"[1-9][0-9]{0,4}", value)
        or not minimum <= int(value) <= 65535
    ):
        raise ImproperlyConfigured("Invalid hosted port.")
    return value


def hosted_host(name: str) -> str:
    host = os.getenv(name, "")
    if len(host) > 253 or any(
        not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
        for label in host.split(".")
    ):
        raise ImproperlyConfigured("Invalid hosted hostname.")
    return host


def _validate_hosted_environment(role: str) -> bool:
    """Return the manual-stage flag only for a valid combination of settings."""
    stage = os.getenv("HOSTED_STAGE")
    if stage is not None and (stage != "manual" or role not in {"web", "worker"}):
        raise ImproperlyConfigured("Invalid hosted stage.")
    manual = stage == "manual"
    allowed = {
        "DJANGO_SECRET_KEY",
        "POSTGRES_HOST",
        "POSTGRES_PORT",
        "POSTGRES_DB",
        "POSTGRES_USER",
        "POSTGRES_PASSWORD",
        "POSTGRES_SSLROOTCERT",
        "POSTGRES_SSLMODE",
        "GPG_KEY",  # Python image's public signing fingerprint
    }
    if role == "web":
        allowed.update({"BACKUP_PUBLIC_KEY", "CREDENTIAL_PUBLIC_KEY"})
        if not KEY_VERSION_PATTERN.fullmatch(os.getenv("CREDENTIAL_KEY_VERSION", "")):
            raise ImproperlyConfigured("Invalid key version.")
    elif role == "worker":
        allowed.update({"BACKUP_PUBLIC_KEY", "CREDENTIAL_PRIVATE_KEY"})
    elif role != "migration":
        raise ImproperlyConfigured("Invalid hosted role.")
    if role in {"web", "worker"}:
        required = ["WAKE_QUEUED_KEY"]
        if not manual:
            try:
                export_host()
            except ValueError as exc:
                raise ImproperlyConfigured("Invalid exporter destination.") from exc
            allowed.add("WAKE_EXPORT_URL")
            required.append(f"WAKE_EXPORT_{role.upper()}_KEY")
            if role == "worker":
                required.append("WAKE_DUE_KEY")
        allowed.update(required)
        if role == "web":
            allowed.add("WAKE_WORKER_URL")
            if os.getenv("WAKE_WORKER_URL") != "http://worker.railway.internal:8000":
                raise ImproperlyConfigured("Invalid private worker destination.")
        keys = [os.getenv(name, "") for name in required]
        if (
            any(not re.fullmatch("[0-9a-f]{64}", key) for key in keys)
            or len(set(keys)) != len(keys)
            or any(
                key in (os.getenv("DJANGO_SECRET_KEY"), os.getenv("POSTGRES_PASSWORD"))
                for key in keys
            )
        ):
            raise ImproperlyConfigured("Require separate wake keys.")
    for name in os.environ:
        if name in allowed:
            continue
        if (
            name.startswith(
                ("WAKE_", "PG", "AWS_", "S3_", "BUCKET_", "EXPORT_", "CLEANUP_")
            )
            or {
                "DATABASE",
                "POSTGRES",
                "POSTGRESQL",
                "DB",
                "DSN",
                "MIGRATION",
            }.intersection(name.upper().split("_"))
            or name.endswith(("_PASSWORD", "_KEY", "_SECRET", "_TOKEN"))
            or name in {"LOCAL_PG_CA", "GUNICORN_CMD_ARGS", "FORWARDED_ALLOW_IPS"}
        ):
            raise ImproperlyConfigured("Unexpected hosted configuration.")
    if (
        any(os.getenv(k) != v for k, v in _MODES.items())
        or any(os.getenv(k, "false") != "false" for k in ("DEBUG", "DJANGO_DEBUG"))
        or len(os.getenv("DJANGO_SECRET_KEY", "")) < 50
        or os.getenv("DJANGO_SECRET_KEY") == os.getenv("POSTGRES_PASSWORD")
    ):
        raise ImproperlyConfigured("Require isolated simulated settings.")
    validate_keys(role)
    return manual


def hosted_database(role: str) -> dict[str, Any]:
    return hosted_configuration(role)[1]


def hosted_configuration(role: str) -> tuple[bool, dict[str, Any]]:
    manual = _validate_hosted_environment(role)
    host = hosted_host("POSTGRES_HOST")
    name = os.getenv("POSTGRES_DB", "")
    user = os.getenv("POSTGRES_USER")
    roots = Path(os.getenv("POSTGRES_SSLROOTCERT", ""))
    if (
        "pooler" in host
        or not re.fullmatch(r"[A-Za-z0-9_-]{1,63}", name)
        or user != "phase4_" + role
        or not os.getenv("POSTGRES_PASSWORD", "").strip()
        or os.getenv("POSTGRES_SSLMODE", "verify-full") != "verify-full"
        or not roots.is_absolute()
        or not roots.is_file()
    ):
        raise ImproperlyConfigured("Require a direct, verified, role-bound database.")
    return manual, {
        "ENGINE": "django.db.backends.postgresql",
        "HOST": host,
        "PORT": hosted_port("POSTGRES_PORT"),
        "NAME": name,
        "USER": user,
        "PASSWORD": os.environ["POSTGRES_PASSWORD"],
        "CONN_MAX_AGE": 0,
        "OPTIONS": {
            "sslmode": "verify-full",
            "sslrootcert": str(roots),
            "connect_timeout": 5,
            # Bound waiting while the sole drain owns a session advisory lock.
            **(
                {"options": "-c lock_timeout=2s -c statement_timeout=15s"}
                if role == "worker"
                else {}
            ),
        },
    }


def _require_pg17(connection: Any, **kwargs: Any) -> None:
    info = connection.connection.info
    if (
        info.server_version // 10000 != 17
        or info.user != connection.settings_dict["USER"]
    ):
        connection.close()
        raise ImproperlyConfigured("Require PostgreSQL 17 and the configured login.")


def _report_failure(*args: Any) -> None:
    # Unhandled management-command exceptions may contain SQL or connection details.
    print("Hosted process failed.", file=sys.stderr)


def configure_hosted_runtime() -> dict[str, Any]:
    connection_created.connect(_require_pg17)
    sys.excepthook = _report_failure
    return {
        "version": 1,
        "disable_existing_loggers": True,
        "handlers": {"discard": {"class": "logging.NullHandler"}},
        "root": {"handlers": ["discard"]},
    }
