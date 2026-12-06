import os
from typing import Any

from django.conf import settings
from django.core.checks import CheckMessage, Error, register
from nacl.public import PublicKey

from .crypto import (
    KEY_VERSION_PATTERN,
    CredentialEncryptionConfigError,
    _decode_key_bytes,
)


@register()
def check_credential_encryption_config(
    app_configs: Any, **kwargs: Any
) -> list[CheckMessage]:
    errors: list[CheckMessage] = []

    public_key_b64 = getattr(settings, "CREDENTIAL_PUBLIC_KEY", "")
    try:
        _decode_key_bytes(
            public_key_b64,
            PublicKey.SIZE,
            "Invalid CREDENTIAL_PUBLIC_KEY configuration.",
        )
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

    return errors
