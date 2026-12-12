import base64

import pytest
from django.core.exceptions import ImproperlyConfigured
from nacl.public import PrivateKey


def test_runtime_rejects_unsafe_modes(monkeypatch, tmp_path):
    from megalogin.config.runtime import validation_database

    ca = tmp_path / "local.crt"
    ca.touch()
    monkeypatch.setenv("LOCAL_PG_CA", str(ca))
    db = validation_database("web")
    assert db["OPTIONS"]["sslmode"] == "verify-full"
    assert db["USER"] == "phase4_web"
    with pytest.raises(ImproperlyConfigured):
        validation_database("unknown")
    for name, bad in [
        ("MEGA_MODE", "invalid"),
        ("NOTICE_MODE", "invalid"),
        ("MEGA_LIVE_ENABLED", "yes"),
        ("MEGA_SCHEDULING_ENABLED", "yes"),
        ("LOCAL_PG_CA", ""),
    ]:
        with monkeypatch.context() as ctx:
            ctx.setenv(name, bad)
            with pytest.raises(ImproperlyConfigured):
                validation_database("web")


def test_runtime_requires_independent_key(monkeypatch):
    from megalogin.config.runtime import validate_keys

    key = base64.b64encode(bytes(PrivateKey.generate().public_key)).decode()
    monkeypatch.setenv("CREDENTIAL_PUBLIC_KEY", key)
    monkeypatch.setenv("BACKUP_PUBLIC_KEY", key)
    with pytest.raises(ImproperlyConfigured):
        validate_keys("web")
    monkeypatch.setenv(
        "BACKUP_PUBLIC_KEY",
        base64.b64encode(bytes(PrivateKey.generate().public_key)).decode(),
    )
    validate_keys("web")
    monkeypatch.setenv("BACKUP_PRIVATE_KEY", "forbidden")
    with pytest.raises(ImproperlyConfigured):
        validate_keys("web")
