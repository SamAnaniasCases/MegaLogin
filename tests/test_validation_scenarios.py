from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import uuid4

import pytest
from django.db import OperationalError, connections
from test_activity_batch import DUE, run
from test_activity_batch import pair as pair
from test_backup_requests import backup_key as backup_key
from test_backup_requests import unpack

from megalogin.activity import models
from megalogin.activity.backup_export import drain
from megalogin.activity.backup_requests import request_manual
from megalogin.activity.backup_storage import LocalStorage
from megalogin.activity.services import (
    disable_mega_link_schedule,
    save_mega_link_schedule,
)
from megalogin.mega.models import MegaCredential

pytestmark = pytest.mark.django_db(transaction=True)


def test_monthly_rehearsal_without_web(backup_key, pair, tmp_path):
    from megalogin.activity.observer import observe

    key, links = pair
    for link in links:
        disable_mega_link_schedule(link.owner, link_id=link.pk)
    assert run(key)["processed"] == 0
    row = models.BackupRequest.objects.get(category="monthly")
    assert [x["disposition"] for x in unpack(backup_key, row)["items"]] == [
        "skipped",
        "skipped",
    ]
    assert observe(DUE, DUE + timedelta(hours=1)) == {"monthly backup overdue"}
    drain(LocalStorage(tmp_path), now=DUE)
    assert observe(DUE, DUE + timedelta(hours=1)) == set()


def test_missing_completion_is_not_success(pair, monkeypatch):
    from megalogin.activity.observer import observe

    key, _ = pair
    assert observe(DUE, DUE + timedelta(minutes=15)) == {"batch overdue"}
    assert run(key, DUE + timedelta(days=1))["missed"] == 2
    assert not models.MonthlyBatch.objects.exists()
    assert not models.BackupRequest.objects.filter(category="monthly").exists()
    assert observe(DUE, DUE + timedelta(days=1)) == {
        "batch overdue",
        "monthly backup overdue",
    }

    def unavailable(**kwargs):
        raise OperationalError

    monkeypatch.setattr(models.MonthlyBatch.objects, "filter", unavailable)
    assert observe(DUE, DUE + timedelta(days=1)) == {"observation unavailable"}


def test_resaving_enabled_link_does_not_move_due_work(pair, backup_key):
    key, links = pair
    link = links[0]
    total = models.BackupRequest.objects.count()
    save_mega_link_schedule(
        link.owner,
        link_id=link.pk,
        preferred_day=23,
        time_zone="Asia/Manila",
        enable=True,
        now_utc=DUE,
    )
    assert models.BackupRequest.objects.count() == total
    assert run(key)["processed"] == 2


def test_missing_credential_cannot_hold_other_accounts(pair):
    key, links = pair
    MegaCredential.objects.filter(link=links[0]).delete()
    assert run(key)["processed"] == 1
    assert models.MonthlyBatch.objects.get().completed_at
    assert models.BatchItem.objects.get(link=links[0]).disposition == "ineligible"


def test_orphan_recovery_and_parallel_drain(tmp_path, backup_key):
    row = request_manual(uuid4(), now=DUE)
    store = LocalStorage(tmp_path)
    store.create(row.object_name, bytes(row.payload))

    def consume():
        try:
            return drain(store, now=DUE)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(pool.map(lambda _: consume(), range(2))) == 1
    assert len(list(tmp_path.iterdir())) == 1
    assert not models.Execution.objects.exists()


def test_failed_fourth_month_never_replaces_three_verified(tmp_path, backup_key):
    from megalogin.activity.backup_requests import enqueue

    class Offline(LocalStorage):
        def create(self, *args):
            raise OSError

    for month in (7, 8, 9):
        now = DUE.replace(month=month)
        enqueue("monthly", str(month), now=now)
        assert drain(LocalStorage(tmp_path), now=now) == 1
    now = DUE.replace(month=10)
    enqueue("monthly", "10", now=now)
    for minutes in (0, 5, 35):
        assert drain(Offline(tmp_path), now=now + timedelta(minutes=minutes)) == 0
    assert models.BackupRequest.objects.filter(status="verified").count() == 3
    assert len(list(tmp_path.iterdir())) == 3


def test_lost_response_after_commit_and_partial_results(pair, backup_key):
    from megalogin.mega.provider import SimulatedMegaAdapter, SimulatedScenario

    key, links = pair

    def wake():
        run(
            key,
            adapter=SimulatedMegaAdapter(
                default_scenario=SimulatedScenario.SIGNOUT_FAILED
            ),
        )
        return 502

    assert wake() == 502
    assert run(key)["processed"] == 0
    assert models.Execution.objects.count() == len(links)
    request = models.BackupRequest.objects.get(category="monthly")
    snapshot = unpack(backup_key, request)
    scheduled = [row for row in snapshot["history"] if row["kind"] == "scheduled"]
    assert len(scheduled) == 2
    assert all(
        row["signin_outcome"] == "confirmed" and row["signout_outcome"] == "failed"
        for row in scheduled
    )
    assert len(snapshot["items"]) == 2


def test_cleanup_failure_and_delayed_old_copy(backup_key, tmp_path):
    from megalogin.activity.backup_export import prune

    class Offline(LocalStorage):
        def delete(self, name):
            raise OSError

    for day in (1, 2, 3, 0):
        request_manual(uuid4(), now=DUE + timedelta(days=day))
        assert drain(LocalStorage(tmp_path), now=DUE + timedelta(days=4)) == 1
    assert models.BackupRequest.objects.get(requested_at=DUE).status == "expired"
    prune(Offline(tmp_path), now=DUE + timedelta(days=61))
    assert models.BackupRequest.objects.filter(status="deleting").count() == 1
    prune(LocalStorage(tmp_path), now=DUE + timedelta(days=61))
    assert len(list(tmp_path.iterdir())) == 2
