"""Strictly local validation using the disposable database's network namespace."""

import base64
import os
from pathlib import Path
from typing import Any

from django.core.exceptions import ImproperlyConfigured
from nacl.public import PrivateKey, PublicKey, SealedBox


def validation_database(role: str) -> dict[str, Any]:
    cert = Path(os.getenv("LOCAL_PG_CA", ""))
    if (
        role not in {"web", "worker", "backup", "cleanup", "migration"}
        or not cert.is_absolute()
        or not cert.is_file()
        or any(
            os.getenv(k) != v
            for k, v in {
                "MEGA_MODE": "simulated",
                "NOTICE_MODE": "simulated",
                "MEGA_LIVE_ENABLED": "false",
                "MEGA_SCHEDULING_ENABLED": "false",
            }.items()
        )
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
                other = PrivateKey(
                    base64.b64decode(
                        os.environ["CREDENTIAL_PRIVATE_KEY"], validate=True
                    )
                ).public_key
            else:
                other = PublicKey(
                    base64.b64decode(os.environ["CREDENTIAL_PUBLIC_KEY"], validate=True)
                )
            if key == other:
                raise ValueError
            for public in (key, other):
                SealedBox(public).encrypt(b"local-probe")
        except Exception:
            raise ImproperlyConfigured(
                "Require separate valid local test keys."
            ) from None
