import base64
import binascii
import json
import re
from typing import TypedDict

from django.conf import settings
from nacl.exceptions import CryptoError
from nacl.exceptions import RuntimeError as NaclRuntimeError
from nacl.public import PrivateKey, PublicKey, SealedBox


class CredentialEncryptionConfigError(RuntimeError):
    """Raised when credential encryption key configuration is missing or invalid."""


class CredentialEnvelopeBindingError(ValueError):
    """Raised when a decrypted credential envelope fails schema or binding checks."""


class DecryptedCredentialEnvelope(TypedDict):
    owner_id: int
    link_id: str
    credential_version: int
    key_version: str
    credential_kind: str
    account_identifier: str
    secret: str


KEY_VERSION_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,32}$")


def _decode_key_bytes(key_b64: str, expected_size: int, error_message: str) -> bytes:
    if not isinstance(key_b64, str) or not key_b64 or not key_b64.isascii():
        raise CredentialEncryptionConfigError(error_message)
    try:
        raw_bytes = base64.b64decode(key_b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise CredentialEncryptionConfigError(error_message) from exc
    if len(raw_bytes) != expected_size:
        raise CredentialEncryptionConfigError(error_message)
    return raw_bytes


def validate_public_key_config(
    public_key_b64: str, key_version: str
) -> tuple[PublicKey, str]:
    raw_bytes = _decode_key_bytes(
        public_key_b64,
        PublicKey.SIZE,
        "Invalid CREDENTIAL_PUBLIC_KEY configuration.",
    )
    if not isinstance(key_version, str) or not KEY_VERSION_PATTERN.fullmatch(
        key_version
    ):
        raise CredentialEncryptionConfigError(
            "Invalid CREDENTIAL_KEY_VERSION configuration."
        )
    public_key = PublicKey(raw_bytes)
    try:
        SealedBox(public_key).encrypt(b"")
    except (CryptoError, NaclRuntimeError):
        raise CredentialEncryptionConfigError(
            "Invalid CREDENTIAL_PUBLIC_KEY configuration."
        ) from None
    return public_key, key_version


def validate_private_key_config(private_key_b64: str) -> PrivateKey:
    raw_bytes = _decode_key_bytes(
        private_key_b64,
        PrivateKey.SIZE,
        "Invalid CREDENTIAL_PRIVATE_KEY configuration.",
    )
    if raw_bytes == b"\x00" * PrivateKey.SIZE:
        raise CredentialEncryptionConfigError(
            "Invalid CREDENTIAL_PRIVATE_KEY configuration."
        )
    private_key = PrivateKey(raw_bytes)
    try:
        probe = SealedBox(private_key.public_key).encrypt(b"")
        SealedBox(private_key).decrypt(probe)
    except (CryptoError, NaclRuntimeError):
        raise CredentialEncryptionConfigError(
            "Invalid CREDENTIAL_PRIVATE_KEY configuration."
        ) from None
    return private_key


def encrypt_credential_envelope(
    *,
    owner_id: int,
    link_id: str,
    credential_version: int,
    credential_kind: str,
    account_identifier: str,
    secret: str,
    public_key_b64: str | None = None,
    key_version: str | None = None,
) -> tuple[bytes, str]:
    resolved_public_key_b64 = (
        settings.CREDENTIAL_PUBLIC_KEY if public_key_b64 is None else public_key_b64
    )
    resolved_key_version = (
        settings.CREDENTIAL_KEY_VERSION if key_version is None else key_version
    )
    public_key, validated_key_version = validate_public_key_config(
        resolved_public_key_b64, resolved_key_version
    )
    payload = {
        "v": 1,
        "owner_id": owner_id,
        "link_id": link_id,
        "credential_version": credential_version,
        "key_version": validated_key_version,
        "credential_kind": credential_kind,
        "account_identifier": account_identifier,
        "secret": secret,
    }
    plaintext = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode(
        "utf-8"
    )
    try:
        ciphertext = SealedBox(public_key).encrypt(plaintext)
    except (CryptoError, NaclRuntimeError):
        raise CredentialEncryptionConfigError(
            "Invalid CREDENTIAL_PUBLIC_KEY configuration."
        ) from None
    return bytes(ciphertext), validated_key_version


def decrypt_credential_envelope(
    ciphertext: bytes,
    *,
    private_key_b64: str,
    expected_owner_id: int,
    expected_link_id: str,
    expected_credential_version: int,
    expected_key_version: str,
    expected_account_identifier: str | None = None,
) -> DecryptedCredentialEnvelope:
    private_key = validate_private_key_config(private_key_b64)
    plaintext = SealedBox(private_key).decrypt(ciphertext)
    try:
        decoded = json.loads(plaintext.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise CredentialEnvelopeBindingError(
            "Malformed credential envelope payload."
        ) from None

    if not isinstance(decoded, dict):
        raise CredentialEnvelopeBindingError("Malformed credential envelope payload.")

    version = decoded.get("v")
    owner_id = decoded.get("owner_id")
    link_id = decoded.get("link_id")
    credential_version = decoded.get("credential_version")
    key_version = decoded.get("key_version")
    credential_kind = decoded.get("credential_kind")
    account_identifier = decoded.get("account_identifier")
    secret = decoded.get("secret")

    if (
        type(version) is not int
        or version != 1
        or type(owner_id) is not int
        or not isinstance(link_id, str)
        or type(credential_version) is not int
        or not isinstance(key_version, str)
        or not isinstance(credential_kind, str)
        or not isinstance(account_identifier, str)
        or not isinstance(secret, str)
    ):
        raise CredentialEnvelopeBindingError("Malformed credential envelope fields.")

    if (
        owner_id != expected_owner_id
        or link_id != expected_link_id
        or credential_version != expected_credential_version
        or key_version != expected_key_version
        or (
            expected_account_identifier is not None
            and account_identifier != expected_account_identifier
        )
    ):
        raise CredentialEnvelopeBindingError("Credential envelope binding mismatch.")

    return {
        "owner_id": owner_id,
        "link_id": link_id,
        "credential_version": credential_version,
        "key_version": key_version,
        "credential_kind": credential_kind,
        "account_identifier": account_identifier,
        "secret": secret,
    }
