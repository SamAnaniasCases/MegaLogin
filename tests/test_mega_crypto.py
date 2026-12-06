import base64
import json
import os
from unittest.mock import patch

import pytest
from django.core.checks import run_checks
from django.test import override_settings

from megalogin.mega.crypto import (
    CredentialEncryptionConfigError,
    CredentialEnvelopeBindingError,
    decrypt_credential_envelope,
    encrypt_credential_envelope,
    validate_public_key_config,
)


def _generate_keypair_b64() -> tuple[str, str]:
    from nacl.public import PrivateKey

    private_key = PrivateKey.generate()
    private_b64 = base64.b64encode(bytes(private_key)).decode("ascii")
    public_b64 = base64.b64encode(bytes(private_key.public_key)).decode("ascii")
    return public_b64, private_b64


def test_sealed_box_round_trip():
    public_b64, private_b64 = _generate_keypair_b64()
    ciphertext, key_version = encrypt_credential_envelope(
        owner_id=42,
        link_id="11111111-2222-3333-4444-555555555555",
        credential_version=1,
        credential_kind="password",
        account_identifier="owner+mega@example.test",
        secret="SyntheticMegaPass!2026",
        public_key_b64=public_b64,
        key_version="v1",
    )

    assert isinstance(ciphertext, bytes)
    assert key_version == "v1"

    decrypted = decrypt_credential_envelope(
        ciphertext,
        private_key_b64=private_b64,
        expected_owner_id=42,
        expected_link_id="11111111-2222-3333-4444-555555555555",
        expected_credential_version=1,
        expected_key_version="v1",
    )

    assert decrypted == {
        "owner_id": 42,
        "link_id": "11111111-2222-3333-4444-555555555555",
        "credential_version": 1,
        "key_version": "v1",
        "credential_kind": "password",
        "account_identifier": "owner+mega@example.test",
        "secret": "SyntheticMegaPass!2026",
    }


def test_encrypt_is_non_deterministic_and_hides_plaintext():
    public_b64, _ = _generate_keypair_b64()
    secret = "SyntheticSuperSecretPass#99"
    account_email = "private-mega-account@example.test"

    ciphertext_a, _ = encrypt_credential_envelope(
        owner_id=7,
        link_id="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        credential_version=2,
        credential_kind="password",
        account_identifier=account_email,
        secret=secret,
        public_key_b64=public_b64,
        key_version="key-2026.01",
    )
    ciphertext_b, _ = encrypt_credential_envelope(
        owner_id=7,
        link_id="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        credential_version=2,
        credential_kind="password",
        account_identifier=account_email,
        secret=secret,
        public_key_b64=public_b64,
        key_version="key-2026.01",
    )

    assert ciphertext_a != ciphertext_b
    assert secret.encode("utf-8") not in ciphertext_a
    assert account_email.encode("utf-8") not in ciphertext_a


def test_single_byte_ciphertext_tamper_rejected():
    from nacl.exceptions import CryptoError

    public_b64, private_b64 = _generate_keypair_b64()
    ciphertext, _ = encrypt_credential_envelope(
        owner_id=1,
        link_id="12345678-1234-1234-1234-1234567890ab",
        credential_version=1,
        credential_kind="password",
        account_identifier="tamper@example.test",
        secret="TamperTestSecret!",
        public_key_b64=public_b64,
        key_version="v1",
    )

    tampered = bytearray(ciphertext)
    tampered[-1] ^= 0x01

    with pytest.raises(CryptoError):
        decrypt_credential_envelope(
            bytes(tampered),
            private_key_b64=private_b64,
            expected_owner_id=1,
            expected_link_id="12345678-1234-1234-1234-1234567890ab",
            expected_credential_version=1,
            expected_key_version="v1",
        )


@pytest.mark.parametrize(
    "override_kwargs",
    [
        {"expected_owner_id": 999},
        {"expected_link_id": "00000000-0000-0000-0000-000000000000"},
        {"expected_credential_version": 2},
        {"expected_key_version": "v2"},
    ],
)
def test_binding_mismatch_rejected_without_leaking_secret(override_kwargs):
    public_b64, private_b64 = _generate_keypair_b64()
    secret = "BindingSecretValueShouldNotLeak!"
    ciphertext, _ = encrypt_credential_envelope(
        owner_id=10,
        link_id="11111111-1111-1111-1111-111111111111",
        credential_version=1,
        credential_kind="password",
        account_identifier="binding@example.test",
        secret=secret,
        public_key_b64=public_b64,
        key_version="v1",
    )

    kwargs = {
        "private_key_b64": private_b64,
        "expected_owner_id": 10,
        "expected_link_id": "11111111-1111-1111-1111-111111111111",
        "expected_credential_version": 1,
        "expected_key_version": "v1",
        **override_kwargs,
    }

    with pytest.raises(CredentialEnvelopeBindingError) as exc_info:
        decrypt_credential_envelope(ciphertext, **kwargs)

    assert secret not in str(exc_info.value)


def test_malformed_envelope_version_rejected():
    from nacl.public import PublicKey, SealedBox

    public_b64, private_b64 = _generate_keypair_b64()
    bad_payload = json.dumps(
        {
            "v": 2,
            "owner_id": 10,
            "link_id": "11111111-1111-1111-1111-111111111111",
            "credential_version": 1,
            "key_version": "v1",
            "credential_kind": "password",
            "account_identifier": "bad-version@example.test",
            "secret": "MalformedSecret!",
        }
    ).encode("utf-8")
    ciphertext = bytes(
        SealedBox(PublicKey(base64.b64decode(public_b64))).encrypt(bad_payload)
    )

    with pytest.raises(CredentialEnvelopeBindingError) as exc_info:
        decrypt_credential_envelope(
            ciphertext,
            private_key_b64=private_b64,
            expected_owner_id=10,
            expected_link_id="11111111-1111-1111-1111-111111111111",
            expected_credential_version=1,
            expected_key_version="v1",
        )

    assert "MalformedSecret!" not in str(exc_info.value)


@pytest.mark.parametrize(
    "bad_public_key",
    [
        "",
        "not-valid-base64!!!",
        base64.b64encode(b"short-key").decode("ascii"),
        base64.b64encode(b"x" * 33).decode("ascii"),
    ],
)
def test_invalid_public_key_raises_config_error_without_echoing(bad_public_key):
    secret = "SecretMustNotAppearInError!"
    with pytest.raises(CredentialEncryptionConfigError) as exc_info:
        encrypt_credential_envelope(
            owner_id=1,
            link_id="11111111-1111-1111-1111-111111111111",
            credential_version=1,
            credential_kind="password",
            account_identifier="owner@example.test",
            secret=secret,
            public_key_b64=bad_public_key,
            key_version="v1",
        )

    message = str(exc_info.value)
    assert secret not in message
    if bad_public_key:
        assert bad_public_key not in message


@pytest.mark.parametrize(
    "bad_key_version",
    [
        "",
        "v1 with spaces",
        "v1/bad",
        "v1\n",
        "a" * 33,
    ],
)
def test_invalid_key_version_raises_config_error_without_echoing(bad_key_version):
    public_b64, _ = _generate_keypair_b64()
    with pytest.raises(CredentialEncryptionConfigError) as exc_info:
        validate_public_key_config(public_b64, bad_key_version)

    message = str(exc_info.value)
    assert public_b64 not in message
    if bad_key_version:
        assert bad_key_version not in message


def test_encrypt_uses_django_settings_by_default():
    public_b64, private_b64 = _generate_keypair_b64()
    with override_settings(
        CREDENTIAL_PUBLIC_KEY=public_b64,
        CREDENTIAL_KEY_VERSION="settings-v1",
    ):
        ciphertext, key_version = encrypt_credential_envelope(
            owner_id=5,
            link_id="55555555-5555-5555-5555-555555555555",
            credential_version=3,
            credential_kind="password",
            account_identifier="settings@example.test",
            secret="SettingsSecret!",
        )

    assert key_version == "settings-v1"
    decrypted = decrypt_credential_envelope(
        ciphertext,
        private_key_b64=private_b64,
        expected_owner_id=5,
        expected_link_id="55555555-5555-5555-5555-555555555555",
        expected_credential_version=3,
        expected_key_version="settings-v1",
    )
    assert decrypted["secret"] == "SettingsSecret!"


def test_system_checks_pass_with_valid_config_and_no_private_key():
    public_b64, _ = _generate_keypair_b64()
    clean_env = {k: v for k, v in os.environ.items() if k != "CREDENTIAL_PRIVATE_KEY"}
    with (
        patch.dict(os.environ, clean_env, clear=True),
        override_settings(
            CREDENTIAL_PUBLIC_KEY=public_b64,
            CREDENTIAL_KEY_VERSION="v1",
        ),
    ):
        errors = [
            error
            for error in run_checks()
            if error.id and error.id.startswith("megalogin.mega.")
        ]

    assert errors == []


def test_system_check_e001_on_invalid_or_missing_public_key():
    bad_key = "bad-public-key-marker-value"
    clean_env = {k: v for k, v in os.environ.items() if k != "CREDENTIAL_PRIVATE_KEY"}
    with (
        patch.dict(os.environ, clean_env, clear=True),
        override_settings(
            CREDENTIAL_PUBLIC_KEY=bad_key,
            CREDENTIAL_KEY_VERSION="v1",
        ),
    ):
        errors = [
            error
            for error in run_checks()
            if error.id and error.id.startswith("megalogin.mega.")
        ]

    assert [error.id for error in errors] == ["megalogin.mega.E001"]
    assert bad_key not in errors[0].msg


def test_system_check_e002_on_invalid_or_missing_key_version():
    public_b64, _ = _generate_keypair_b64()
    bad_version = "bad key version marker"
    clean_env = {k: v for k, v in os.environ.items() if k != "CREDENTIAL_PRIVATE_KEY"}
    with (
        patch.dict(os.environ, clean_env, clear=True),
        override_settings(
            CREDENTIAL_PUBLIC_KEY=public_b64,
            CREDENTIAL_KEY_VERSION=bad_version,
        ),
    ):
        errors = [
            error
            for error in run_checks()
            if error.id and error.id.startswith("megalogin.mega.")
        ]

    assert [error.id for error in errors] == ["megalogin.mega.E002"]
    assert bad_version not in errors[0].msg


def test_system_check_e003_when_private_key_present_in_web_env():
    public_b64, private_b64 = _generate_keypair_b64()
    with (
        patch.dict(os.environ, {"CREDENTIAL_PRIVATE_KEY": private_b64}, clear=False),
        override_settings(
            CREDENTIAL_PUBLIC_KEY=public_b64,
            CREDENTIAL_KEY_VERSION="v1",
        ),
    ):
        errors = [
            error
            for error in run_checks()
            if error.id and error.id.startswith("megalogin.mega.")
        ]

    assert [error.id for error in errors] == ["megalogin.mega.E003"]
    assert private_b64 not in errors[0].msg


def test_low_order_zero_public_key_rejected_fail_closed():
    zero_key_b64 = base64.b64encode(b"\x00" * 32).decode("ascii")
    with pytest.raises(CredentialEncryptionConfigError) as exc_info:
        validate_public_key_config(zero_key_b64, "v1")
    assert zero_key_b64 not in str(exc_info.value)

    with override_settings(
        CREDENTIAL_PUBLIC_KEY=zero_key_b64,
        CREDENTIAL_KEY_VERSION="v1",
    ):
        errors = run_checks()
    assert [err.id for err in errors] == ["megalogin.mega.E001"]
