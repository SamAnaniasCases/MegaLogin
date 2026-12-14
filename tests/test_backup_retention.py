from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from test_backup_requests import backup_key as backup_key

from megalogin.activity import models


@pytest.mark.django_db(transaction=True)
def test_category_rotation_and_idle_expiry(backup_key, tmp_path):
    from megalogin.activity.backup_export import drain, prune
    from megalogin.activity.backup_requests import enqueue
    from megalogin.activity.backup_storage import LocalStorage

    store = LocalStorage(tmp_path)
    start = datetime(2026, 7, 23, tzinfo=UTC)
    for day in range(4):
        now = start + timedelta(days=day)
        for kind in ["automatic", "manual", "monthly"]:
            enqueue(kind, str(uuid4()), now=now)
        assert drain(store, now=now) == 3
    copies = models.BackupRequest.objects.filter(status="verified")
    assert copies.count() == 9
    prune(store, now=start + timedelta(days=61, microseconds=-1))
    assert copies.count() == 9
    prune(store, now=start + timedelta(days=61))
    assert copies.count() == 7
    prune(store, now=start + timedelta(days=100))
    assert copies.count() == 3 and copies.filter(category="monthly").count() == 3
    assert len(list(tmp_path.iterdir())) == 3
