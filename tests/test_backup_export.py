import json
from datetime import timedelta
from uuid import uuid4

import pytest
from nacl.exceptions import CryptoError
from nacl.public import PrivateKey, SealedBox
from test_activity_batch import DUE
from test_activity_execution_worker import (
    _create_link,
    _create_owner,
    _generate_keypair_b64,
)
from test_backup_requests import backup_key as backup_key

from megalogin.activity import models

pytestmark = pytest.mark.django_db(transaction=True)


def test_ciphertext_only_and_verified_readback(backup_key, tmp_path):
    from megalogin.activity.backup_export import drain
    from megalogin.activity.backup_storage import LocalStorage

    owner = _create_owner()
    public, _ = _generate_keypair_b64()
    _create_link(owner, public, email="canary@example.invalid", password="canary-pass")
    store = LocalStorage(tmp_path)
    assert drain(store) == 1
    row = models.BackupRequest.objects.get()
    assert row.verified_at and row.status == "verified" and not row.payload
    encrypted = store.read(row.object_name)
    assert b"links" not in encrypted
    plain = SealedBox(backup_key).decrypt(encrypted)
    assert json.loads(plain)["category"] == "automatic"
    for forbidden in (
        b"canary",
        b"ciphertext",
        b"password",
        b"session",
        b"token",
        b"identifier",
    ):
        assert forbidden not in plain
    with pytest.raises(CryptoError):
        SealedBox(PrivateKey.generate()).decrypt(encrypted)
    with pytest.raises(CryptoError):
        SealedBox(backup_key).decrypt(encrypted[:-1])
    assert drain(store) == 0


def test_corruption_and_retry_exhaustion(backup_key, tmp_path):
    from megalogin.activity.backup_export import drain
    from megalogin.activity.backup_requests import request_manual
    from megalogin.activity.backup_storage import LocalStorage

    class Corrupt(LocalStorage):
        def read(self, name):
            return b"corrupt"

    store = Corrupt(tmp_path)
    request_manual(uuid4(), now=DUE)
    for minute, expected in [(0, 1), (4, 1), (5, 2), (34, 2), (35, 3), (99, 3)]:
        assert drain(store, now=DUE + timedelta(minutes=minute)) == 0
        row = models.BackupRequest.objects.get()
        assert row.attempts == expected and not row.verified_at
    assert row.status == "failed"
    assert not models.Execution.objects.exists()


def test_oversized_snapshot_preserves_business_change(backup_key, monkeypatch):
    from types import SimpleNamespace

    from megalogin.activity import backup_requests

    owner = _create_owner()
    public, _ = _generate_keypair_b64()
    # Exercise the exact encoded-size guard without persisting 20 MB of history.
    monkeypatch.setattr(
        backup_requests,
        "json",
        SimpleNamespace(dumps=lambda *a, **kw: "x" * 20_000_001),
    )
    link = _create_link(owner, public)
    link.refresh_from_db()
    request = models.BackupRequest.objects.get()
    assert request.status == "failed" and request.payload is None
    assert request.next_attempt_at is None


def test_snapshot_field_allowlist_and_category_binding(backup_key):
    from test_activity_batch import run
    from test_activity_execution_worker import _setup_scheduled_link
    from test_backup_requests import unpack

    owner = _create_owner()
    public, private = _generate_keypair_b64()
    _setup_scheduled_link(owner, public, private, email="manifest@example.invalid")
    run(private)
    row = models.BackupRequest.objects.get(category="monthly")
    data = unpack(backup_key, row)
    assert set(data) == {
        "format",
        "category",
        "created",
        "counts",
        "object",
        "links",
        "history",
        "items",
    }
    assert data["format"] == 1 and data["category"] == row.category
    assert data["object"] == str(row.object_name)
    assert data["created"] == row.requested_at.isoformat()
    assert data["counts"] == {"links": 1, "history": 2, "items": 1}
    assert set(data["links"][0]) == {
        "ref",
        "verification_state",
        "automation_state",
        "last_confirmed_signin_at",
        "credentials_updated_at",
        "preferred_day",
        "time_zone",
        "enabled",
        "next_due_at",
        "last_attempted_local_period",
        "last_successful_scheduled_run_at",
        "shared",
    }
    for event in data["history"]:
        assert set(event) == {
            "ref",
            "kind",
            "period",
            "due_at",
            "finished_at",
            "signin_outcome",
            "signout_outcome",
            "overall_outcome",
            "stale_credential_result",
        }
    assert set(data["items"][0]) == {"ref", "period", "disposition"}
