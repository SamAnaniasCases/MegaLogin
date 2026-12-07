import base64
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from django.core.checks import run_checks
from django.test import override_settings

from megalogin.mega.crypto import (
    CredentialEncryptionConfigError,
    CredentialEnvelopeBindingError,
    decrypt_credential_envelope,
    encrypt_credential_envelope,
    validate_private_key_config,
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


def test_validate_private_key_config_accepts_valid_key():
    from nacl.public import PrivateKey

    _, private_b64 = _generate_keypair_b64()
    private_key = validate_private_key_config(private_b64)
    assert isinstance(private_key, PrivateKey)
    assert bytes(private_key) == base64.b64decode(private_b64)


@pytest.mark.parametrize(
    "bad_private_key",
    [
        "",
        "not-valid-base64!!!",
        "non-ascii-\u00e9-key",
        base64.b64encode(b"short-key").decode("ascii"),
        base64.b64encode(b"x" * 33).decode("ascii"),
        base64.b64encode(b"\x00" * 32).decode("ascii"),
    ],
)
def test_validate_private_key_config_rejects_invalid_without_echoing(bad_private_key):
    with pytest.raises(CredentialEncryptionConfigError) as exc_info:
        validate_private_key_config(bad_private_key)

    message = str(exc_info.value)
    if bad_private_key:
        assert bad_private_key not in message


def test_decrypt_checks_expected_account_identifier_when_provided():
    public_b64, private_b64 = _generate_keypair_b64()
    secret = "AccountBindingSecretValue!"
    account_email = "expected-owner@example.test"
    ciphertext, _ = encrypt_credential_envelope(
        owner_id=12,
        link_id="22222222-2222-2222-2222-222222222222",
        credential_version=1,
        credential_kind="password",
        account_identifier=account_email,
        secret=secret,
        public_key_b64=public_b64,
        key_version="v1",
    )

    decrypted = decrypt_credential_envelope(
        ciphertext,
        private_key_b64=private_b64,
        expected_owner_id=12,
        expected_link_id="22222222-2222-2222-2222-222222222222",
        expected_credential_version=1,
        expected_key_version="v1",
        expected_account_identifier=account_email,
    )
    assert decrypted["account_identifier"] == account_email
    assert decrypted["secret"] == secret

    with pytest.raises(CredentialEnvelopeBindingError) as exc_info:
        decrypt_credential_envelope(
            ciphertext,
            private_key_b64=private_b64,
            expected_owner_id=12,
            expected_link_id="22222222-2222-2222-2222-222222222222",
            expected_credential_version=1,
            expected_key_version="v1",
            expected_account_identifier="different-account@example.test",
        )

    message = str(exc_info.value)
    assert message == "Credential envelope binding mismatch."
    assert secret not in message
    assert account_email not in message


@pytest.mark.parametrize(
    "settings_override",
    [
        {"MEGA_MODE": "live", "MEGA_LIVE_ENABLED": False},
        {"MEGA_MODE": "", "MEGA_LIVE_ENABLED": False},
        {"MEGA_MODE": "simulated", "MEGA_LIVE_ENABLED": True},
    ],
)
def test_system_check_e004_blocks_live_mode_in_web_role(settings_override):
    public_b64, _ = _generate_keypair_b64()
    clean_env = {k: v for k, v in os.environ.items() if k != "CREDENTIAL_PRIVATE_KEY"}
    with (
        patch.dict(os.environ, clean_env, clear=True),
        override_settings(
            PROCESS_ROLE="web",
            CREDENTIAL_PUBLIC_KEY=public_b64,
            CREDENTIAL_KEY_VERSION="v1",
            **settings_override,
        ),
    ):
        errors = [
            error
            for error in run_checks()
            if error.id and error.id.startswith("megalogin.mega.")
        ]

    assert [error.id for error in errors] == ["megalogin.mega.E004"]


def test_worker_role_system_checks_pass_without_public_key_or_version():
    _, private_b64 = _generate_keypair_b64()
    with override_settings(
        PROCESS_ROLE="worker",
        CREDENTIAL_PRIVATE_KEY=private_b64,
        CREDENTIAL_PUBLIC_KEY="",
        CREDENTIAL_KEY_VERSION="",
        MEGA_MODE="simulated",
        MEGA_LIVE_ENABLED=False,
    ):
        errors = [
            error
            for error in run_checks()
            if error.id and error.id.startswith("megalogin.mega.")
        ]

    assert errors == []


@pytest.mark.parametrize(
    "bad_private_key",
    [
        "",
        "bad-private-key-marker-value",
        base64.b64encode(b"\x00" * 32).decode("ascii"),
    ],
)
def test_worker_role_system_check_e005_on_missing_or_invalid_private_key(
    bad_private_key,
):
    with override_settings(
        PROCESS_ROLE="worker",
        CREDENTIAL_PRIVATE_KEY=bad_private_key,
        CREDENTIAL_PUBLIC_KEY="",
        CREDENTIAL_KEY_VERSION="",
        MEGA_MODE="simulated",
        MEGA_LIVE_ENABLED=False,
    ):
        errors = [
            error
            for error in run_checks()
            if error.id and error.id.startswith("megalogin.mega.")
        ]

    assert [error.id for error in errors] == ["megalogin.mega.E005"]
    if bad_private_key:
        assert bad_private_key not in errors[0].msg


@pytest.mark.parametrize(
    "settings_override",
    [
        {"MEGA_MODE": "live", "MEGA_LIVE_ENABLED": False},
        {"MEGA_MODE": "simulated", "MEGA_LIVE_ENABLED": True},
    ],
)
def test_worker_role_system_check_e004_blocks_live_mode(settings_override):
    _, private_b64 = _generate_keypair_b64()
    with override_settings(
        PROCESS_ROLE="worker",
        CREDENTIAL_PRIVATE_KEY=private_b64,
        CREDENTIAL_PUBLIC_KEY="",
        CREDENTIAL_KEY_VERSION="",
        **settings_override,
    ):
        errors = [
            error
            for error in run_checks()
            if error.id and error.id.startswith("megalogin.mega.")
        ]

    assert [error.id for error in errors] == ["megalogin.mega.E004"]


@pytest.mark.parametrize("bad_role", ["", "admin", "scheduler", "WEB"])
def test_unknown_process_role_raises_e006_fail_closed(bad_role):
    with override_settings(
        PROCESS_ROLE=bad_role,
        MEGA_MODE="simulated",
        MEGA_LIVE_ENABLED=False,
    ):
        errors = [
            error
            for error in run_checks()
            if error.id and error.id.startswith("megalogin.mega.")
        ]

    assert [error.id for error in errors] == ["megalogin.mega.E006"]
    if bad_role:
        assert bad_role not in errors[0].msg


def _base_subprocess_env() -> dict[str, str]:
    env = os.environ.copy()
    for key in (
        "CREDENTIAL_PUBLIC_KEY",
        "CREDENTIAL_KEY_VERSION",
        "CREDENTIAL_PRIVATE_KEY",
        "MEGA_MODE",
        "MEGA_LIVE_ENABLED",
        "PROCESS_ROLE",
    ):
        env.pop(key, None)
    env["DJANGO_SECRET_KEY"] = "synthetic-subprocess-django-secret-key"
    env["POSTGRES_PASSWORD"] = "synthetic-subprocess-postgres-password"
    return env


def test_worker_settings_subprocess_passes_with_private_key_only():
    _, private_b64 = _generate_keypair_b64()
    env = _base_subprocess_env()
    env["CREDENTIAL_PRIVATE_KEY"] = private_b64

    result = subprocess.run(
        [sys.executable, "manage.py", "check", "--settings=megalogin.config.worker"],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    assert private_b64 not in result.stdout
    assert private_b64 not in result.stderr


def test_worker_settings_subprocess_fails_e005_without_private_key():
    env = _base_subprocess_env()

    result = subprocess.run(
        [sys.executable, "manage.py", "check", "--settings=megalogin.config.worker"],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
    )

    assert result.returncode != 0
    assert "megalogin.mega.E005" in result.stderr


def test_worker_settings_subprocess_fails_e004_on_live_flag():
    _, private_b64 = _generate_keypair_b64()
    env = _base_subprocess_env()
    env["CREDENTIAL_PRIVATE_KEY"] = private_b64
    env["MEGA_LIVE_ENABLED"] = "true"

    result = subprocess.run(
        [sys.executable, "manage.py", "check", "--settings=megalogin.config.worker"],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
    )

    assert result.returncode != 0
    assert "megalogin.mega.E004" in result.stderr
    assert private_b64 not in result.stderr


@pytest.mark.parametrize(
    ("raw_value", "expected_live_enabled"),
    [
        ("", False),
        ("0", False),
        ("false", False),
        ("  FALSE  ", False),
        ("no", False),
        ("off", False),
        ("1", True),
        ("true", True),
        ("yes", True),
        ("on", True),
        ("unrecognized-value", True),
    ],
)
def test_parse_fail_closed_bool_for_mega_live_enabled(raw_value, expected_live_enabled):
    from megalogin.config.settings import _parse_fail_closed_bool

    with patch.dict(os.environ, {"MEGA_LIVE_ENABLED": raw_value}, clear=False):
        assert _parse_fail_closed_bool("MEGA_LIVE_ENABLED") is expected_live_enabled


def test_web_settings_never_exposes_credential_private_key():
    from megalogin.config import settings as web_settings

    assert web_settings.PROCESS_ROLE == "web"
    assert not hasattr(web_settings, "CREDENTIAL_PRIVATE_KEY")


@pytest.mark.parametrize(
    ("raw_value", "should_pass"),
    [
        ("false", True),
        ("true", False),
        ("unrecognized-value", False),
    ],
)
def test_web_settings_mega_live_enabled_subprocess_fail_closed(raw_value, should_pass):
    public_b64, _ = _generate_keypair_b64()
    env = _base_subprocess_env()
    env["CREDENTIAL_PUBLIC_KEY"] = public_b64
    env["CREDENTIAL_KEY_VERSION"] = "v1"
    env["MEGA_LIVE_ENABLED"] = raw_value
    env["PROCESS_ROLE"] = "worker"  # Must be ignored by web settings.py

    result = subprocess.run(
        [sys.executable, "manage.py", "check", "--settings=megalogin.config.settings"],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
    )

    if should_pass:
        assert result.returncode == 0, result.stderr
    else:
        assert result.returncode != 0
        assert "megalogin.mega.E004" in result.stderr
