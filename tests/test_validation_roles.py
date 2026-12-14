from uuid import uuid4

import pytest
from django.core.management import CommandError, call_command
from django.db import connection
from django.test.utils import CaptureQueriesContext
from test_activity_execution_worker import (
    _create_link,
    _create_owner,
    _generate_keypair_b64,
)
from test_backup_requests import backup_key as backup_key

from megalogin.activity.backup_requests import request_manual
from megalogin.activity.models import BackupRequest
from megalogin.mega.services import update_mega_link_credentials


@pytest.mark.django_db(transaction=True)
def test_role_permissions(settings, tmp_path, backup_key):
    row = request_manual(uuid4())
    settings.LOCAL_BACKUP_DIR = str(tmp_path)
    with pytest.raises(CommandError):
        call_command("export_backups")
    settings.PROCESS_ROLE = "backup"
    call_command("export_backups")
    row.refresh_from_db()
    assert row.status == "verified"
    with pytest.raises(CommandError):
        call_command("prune_backups")
    settings.PROCESS_ROLE = "cleanup"
    call_command("prune_backups")
    settings.MEGA_SCHEDULING_ENABLED = True
    with pytest.raises(CommandError):
        call_command("prune_backups")
    assert BackupRequest.objects.count() == 1


@pytest.mark.django_db
def test_replacement_without_credential_read():
    public, _ = _generate_keypair_b64()
    owner = _create_owner()
    link = _create_link(owner, public)
    with CaptureQueriesContext(connection) as queries:
        update_mega_link_credentials(
            owner, link_id=link.pk, new_password="synthetic-only"
        )
    assert not any(
        q["sql"].startswith("SELECT") and "ciphertext" in q["sql"] for q in queries
    )
