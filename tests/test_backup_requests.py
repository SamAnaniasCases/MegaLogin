import base64
import hashlib
import json
from datetime import timedelta
from uuid import uuid4

import pytest
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from nacl.public import PrivateKey, SealedBox
from test_activity_batch import DUE, run
from test_activity_execution_worker import (
    _create_link,
    _create_owner,
    _generate_keypair_b64,
    _setup_scheduled_link,
)

from megalogin.activity import models
from megalogin.activity.services import (
    disable_mega_link_schedule,
    enable_mega_link_schedule,
)
from megalogin.mega.provider import SimulatedMegaAdapter, SimulatedScenario
from megalogin.mega.services import remove_mega_link

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def backup_key(settings):
    key = PrivateKey.generate()
    settings.BACKUP_PUBLIC_KEY = base64.b64encode(bytes(key.public_key)).decode()
    return key


def unpack(key, request):
    return json.loads(SealedBox(key).decrypt(bytes(request.payload)))


def test_commit_and_rollback_matrix(backup_key):
    owner = _create_owner()
    public, _ = _generate_keypair_b64()
    with transaction.atomic():
        _create_link(owner, public)
        transaction.set_rollback(True)
    assert not models.BackupRequest.objects.exists()
    link = _create_link(owner, public)
    assert models.BackupRequest.objects.count() == 1
    link.refresh_from_db()
    assert models.BackupRequest.objects.count() == 1
    remove_mega_link(owner, link_id=link.pk)
    assert models.BackupRequest.objects.count() == 2
    assert unpack(backup_key, models.BackupRequest.objects.latest("pk"))["links"] == []


def test_rapid_reverse_edit_preserves_each_revision(backup_key):
    owner = _create_owner()
    public, private = _generate_keypair_b64()
    link, _ = _setup_scheduled_link(
        owner, public, private, email="rapid@example.invalid"
    )
    assert models.BackupRequest.objects.count() == 3
    disable_mega_link_schedule(owner, link_id=link.pk)
    disable_mega_link_schedule(owner, link_id=link.pk)
    enable_mega_link_schedule(owner, link_id=link.pk, now_utc=DUE - timedelta(days=1))
    requests = list(models.BackupRequest.objects.order_by("pk"))
    assert len(requests) == 5
    assert [unpack(backup_key, r)["links"][0]["enabled"] for r in requests[-3:]] == [
        True,
        False,
        True,
    ]


def test_edit_during_batch(backup_key):
    owner = _create_owner()
    public, private = _generate_keypair_b64()
    _setup_scheduled_link(owner, public, private, email="one@example.invalid")

    class Editing(SimulatedMegaAdapter):
        def sign_out(self, **kwargs):
            _create_link(owner, public, email="new@example.invalid")
            return super().sign_out(**kwargs)

    assert run(private, adapter=Editing())["processed"] == 1
    assert models.BackupRequest.objects.filter(category="automatic").count() == 4
    assert models.BackupRequest.objects.filter(category="monthly").count() == 1


def test_failed_last_item_still_exports(backup_key):
    owner = _create_owner()
    public, private = _generate_keypair_b64()
    _setup_scheduled_link(owner, public, private, email="final@example.invalid")
    _create_link(owner, public, email="off@example.invalid")
    assert (
        run(
            private,
            adapter=SimulatedMegaAdapter(
                default_scenario=SimulatedScenario.INVALID_CREDENTIALS
            ),
        )["processed"]
        == 1
    )
    assert run(private)["processed"] == 0
    request = models.BackupRequest.objects.get(category="monthly")
    payload = unpack(backup_key, request)
    assert sorted(x["disposition"] for x in payload["items"]) == ["failed", "skipped"]
    assert models.BackupRequest.objects.filter(category="automatic").count() == 4


@pytest.mark.parametrize("role", ["web", "worker"])
def test_manual_stage_seals_without_export_or_notify(
    backup_key, settings, monkeypatch, role
):
    from megalogin.activity.backup_requests import request_manual
    from megalogin.runtime import wake

    settings.HOSTED_MANUAL_STAGE = True
    settings.PROCESS_ROLE = role
    settings.HOSTED_WAKES = True
    monkeypatch.setattr(
        wake, "post_export", lambda role: pytest.fail("Export attempted")
    )
    owner = _create_owner()
    public, _ = _generate_keypair_b64()
    with CaptureQueriesContext(connection) as queries:
        with transaction.atomic():
            request_manual(uuid4())
            transaction.set_rollback(True)
        link = _create_link(owner, public)
        request_manual(uuid4())
    assert not any("NOTIFY" in q["sql"].upper() for q in queries)
    requests = list(models.BackupRequest.objects.order_by("pk"))
    assert [r.category for r in requests] == ["automatic", "manual"]
    for request in requests:
        assert request.status == "pending" and request.verified_at is None
        assert request.attempts == 0 and request.next_attempt_at == request.requested_at
        assert request.digest == hashlib.sha256(request.payload).hexdigest()
        assert unpack(backup_key, request)["links"][0]["ref"] == str(link.pk)


def test_manual_idempotency(backup_key):
    from megalogin.activity.backup_requests import request_manual

    _create_owner()
    action = uuid4()
    request_manual(action)
    request_manual(action)
    request_manual(uuid4())
    assert models.BackupRequest.objects.filter(category="manual").count() == 2
    assert not models.Execution.objects.exists()
