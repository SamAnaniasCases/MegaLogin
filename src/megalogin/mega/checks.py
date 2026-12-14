import os
from typing import Any

from django.conf import settings
from django.core.checks import CheckMessage, Error, register

from .crypto import (
    KEY_VERSION_PATTERN,
    CredentialEncryptionConfigError,
    validate_private_key_config,
    validate_public_key_config,
)


def _check_mega_mode(errors: list[CheckMessage]) -> None:
    mega_mode = getattr(settings, "MEGA_MODE", "")
    mega_live_enabled = getattr(settings, "MEGA_LIVE_ENABLED", True)
    mega_scheduling_enabled = getattr(settings, "MEGA_SCHEDULING_ENABLED", True)
    if (
        mega_mode != "simulated"
        or mega_live_enabled is not False
        or mega_scheduling_enabled is not False
    ):
        errors.append(
            Error(
                "Live MEGA access and scheduling are disabled; MEGA_MODE must be 'simulated' and MEGA_LIVE_ENABLED and MEGA_SCHEDULING_ENABLED must be false.",
                id="megalogin.mega.E004",
            )
        )


@register()
def check_credential_encryption_config(
    app_configs: Any, **kwargs: Any
) -> list[CheckMessage]:
    errors: list[CheckMessage] = []
    process_role = getattr(settings, "PROCESS_ROLE", "")

    if process_role == "web":
        public_key_b64 = getattr(settings, "CREDENTIAL_PUBLIC_KEY", "")
        try:
            validate_public_key_config(public_key_b64, "check-probe-v1")
        except CredentialEncryptionConfigError:
            errors.append(
                Error(
                    "Set CREDENTIAL_PUBLIC_KEY to a base64-encoded 32-byte X25519 public key.",
                    id="megalogin.mega.E001",
                )
            )

        key_version = getattr(settings, "CREDENTIAL_KEY_VERSION", "")
        if not isinstance(key_version, str) or not KEY_VERSION_PATTERN.fullmatch(
            key_version
        ):
            errors.append(
                Error(
                    "Set CREDENTIAL_KEY_VERSION to a 1-32 character identifier using letters, digits, '.', '_', or '-'.",
                    id="megalogin.mega.E002",
                )
            )

        if os.environ.get("CREDENTIAL_PRIVATE_KEY"):
            errors.append(
                Error(
                    "CREDENTIAL_PRIVATE_KEY must not be set in the web process environment.",
                    id="megalogin.mega.E003",
                )
            )

        _check_mega_mode(errors)
    elif process_role in {"backup", "cleanup", "migration"}:
        _check_mega_mode(errors)
        if os.getenv("CREDENTIAL_PRIVATE_KEY") or os.getenv("BACKUP_PRIVATE_KEY"):
            errors.append(
                Error("Unexpected private material.", id="megalogin.mega.E007")
            )
    elif process_role == "worker":
        _check_mega_mode(errors)

        private_key_b64 = getattr(settings, "CREDENTIAL_PRIVATE_KEY", "")
        try:
            validate_private_key_config(private_key_b64)
        except CredentialEncryptionConfigError:
            errors.append(
                Error(
                    "Set CREDENTIAL_PRIVATE_KEY to a base64-encoded 32-byte X25519 private key.",
                    id="megalogin.mega.E005",
                )
            )
    else:
        errors.append(
            Error(
                "PROCESS_ROLE must be 'web' or 'worker'.",
                id="megalogin.mega.E006",
            )
        )

    return errors
