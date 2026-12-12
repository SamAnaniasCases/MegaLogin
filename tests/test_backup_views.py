from uuid import uuid4

import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from test_activity_schedule_services import _create_owner
from test_activity_shared_migration import login
from test_backup_requests import backup_key as backup_key

from megalogin.activity.backup_export import drain
from megalogin.activity.backup_storage import LocalStorage
from megalogin.activity.models import BackupRequest, Execution


@pytest.mark.django_db
def test_backup_authorization_and_privacy(client, backup_key, tmp_path):
    owner = _create_owner()
    url = "/backups/now/"
    assert client.get("/backups/").status_code == 302
    assert client.post(url).status_code == 302
    other = get_user_model().objects.create_user(
        username="other", password="SyntheticOwnerPassword!2026"
    )
    client.force_login(other)
    assert client.get("/backups/").status_code == 403
    assert client.post(url).status_code == 403
    strict = Client(enforce_csrf_checks=True)
    strict.force_login(owner.user)
    assert strict.post(url).status_code == 403
    client.logout()
    login(client, owner)
    assert client.get(url).status_code == 405
    assert client.post(url, {"action": "invalid"}).status_code == 400
    data = {"action": str(uuid4())}
    for _ in range(2):
        assert client.post(url, data).status_code == 302
    page = client.get("/backups/")
    assert "no-store" in page["Cache-Control"]
    assert b"Pending" in page.content
    assert drain(LocalStorage(tmp_path)) == 1
    row = BackupRequest.objects.get()
    page = client.get("/backups/")
    assert (
        b"Verified" in page.content
        and str(row.object_name).encode() not in page.content
    )
    assert not Execution.objects.exists()


@pytest.mark.django_db
def test_failed_request_preserves_last_verification(
    client, backup_key, settings, tmp_path
):
    owner = _create_owner()
    login(client, owner)
    client.post("/backups/now/", {"action": str(uuid4())})
    assert drain(LocalStorage(tmp_path)) == 1
    settings.BACKUP_PUBLIC_KEY = "invalid-private-canary"
    client.post("/backups/now/", {"action": str(uuid4())})
    page = client.get("/backups/")
    assert b"Failed" in page.content and b"1 of 3" in page.content
    assert b"invalid-private-canary" not in page.content
    assert BackupRequest.objects.count() == 2
    session = client.session
    from megalogin.accounts.middleware import SESSION_LAST_ACTIVITY_KEY

    session[SESSION_LAST_ACTIVITY_KEY] = 1
    session.save()
    assert client.post("/backups/now/", {"action": str(uuid4())}).status_code == 302
    assert BackupRequest.objects.count() == 2
