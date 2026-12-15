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
    from megalogin.activity.observer import observe

    assert observe(DUE, DUE + timedelta(minutes=15)) == {"completed adverse"}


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


def test_edit_during_signin_and_manual_snapshot_during_final_commit(
    pair, backup_key, monkeypatch
):
    from threading import Event

    from django.db import transaction

    from megalogin.activity import batches
    from megalogin.mega.provider import SimulatedMegaAdapter

    key, links = pair
    started, release, finishing = Event(), Event(), Event()
    finish = batches.finish_batches

    def complete(now):
        finishing.set()
        finish(now)

    monkeypatch.setattr(batches, "finish_batches", complete)

    class Hold(SimulatedMegaAdapter):
        def sign_in(self, **kwargs):
            started.set()
            assert release.wait(10)
            return super().sign_in(**kwargs)

    def background():
        try:
            return run(key, adapter=Hold())
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(background)
        try:
            assert started.wait(10)
            busy = models.Execution.objects.get().link_id
            other = next(link for link in links if link.pk != busy)
            disable_mega_link_schedule(other.owner, link_id=other.pk)
            with transaction.atomic():
                manual = request_manual(uuid4(), now=DUE)
                release.set()
                assert finishing.wait(10)
                assert not models.MonthlyBatch.objects.get().completed_at
        finally:
            release.set()
        assert future.result()["processed"] == 1
    assert not unpack(backup_key, manual)["items"]
    final = models.BackupRequest.objects.get(category="monthly")
    assert sorted(i["disposition"] for i in unpack(backup_key, final)["items"]) == [
        "skipped",
        "successful",
    ]
    assert run(key)["processed"] == 0


def test_notice_only_wakes_and_stale_boundary(pair, settings, monkeypatch):
    from megalogin.activity import notice_delivery as delivery
    from megalogin.mega.provider import SimulatedMegaAdapter

    key, _ = pair
    now = DUE + timedelta(days=1)
    assert run(key, now)["missed"] == 2
    settings.PROCESS_ROLE = "worker"
    settings.CREDENTIAL_PRIVATE_KEY = key
    monkeypatch.setattr(SimulatedMegaAdapter, "sign_in", lambda *a, **kw: pytest.fail())
    pending = delivery._claim_next(now_utc=now, link_id=None)
    assert pending

    def attempt(seconds, scenario="rejected"):
        return delivery.deliver_due_notices(
            now_utc=now + timedelta(seconds=seconds), scenario=scenario
        )

    assert attempt(0)["failed"] == 1
    assert attempt(299)["processed"] == 0
    assert attempt(300)["failed"] == 1
    assert attempt(899)["reconciled_stale"] == 0
    assert attempt(900)["reconciled_stale"] == 1
    assert attempt(2099)["processed"] == 0
    assert attempt(2100, "uncertain")["unconfirmed"] == 1
    assert attempt(86400)["processed"] == 0
    assert sorted(
        models.Notice.objects.filter(status="unconfirmed").values_list(
            "attempt_count", flat=True
        )
    ) == [1, 3]
    assert models.Execution.objects.count() == 2


def test_failed_batch_commit_has_no_signal_and_retry_never_signs_in_again(
    pair, backup_key, monkeypatch
):
    from django.db import transaction

    from megalogin.activity import batches, observer
    from megalogin.mega.provider import SimulatedMegaAdapter

    key, links = pair
    watch = observer.Collector()
    watch.expect(DUE)
    watch.record(DUE, "trigger")
    watch.record(DUE, "receipt")
    real = batches.enqueue

    def interrupted(*args, **kwargs):
        real(*args, **kwargs)
        transaction.on_commit(lambda: watch.record(DUE, "completed"))
        raise OperationalError

    with monkeypatch.context() as ctx:
        ctx.setattr(batches, "enqueue", interrupted)
        with pytest.raises(OperationalError):
            run(key)
    now = DUE + timedelta(minutes=15)
    assert watch.check(DUE, now) == {"missing commit"}
    assert observer.observe(DUE, now) == {"batch overdue"}
    assert not models.BackupRequest.objects.filter(category="monthly").exists()
    monkeypatch.setattr(SimulatedMegaAdapter, "sign_in", lambda *a, **kw: pytest.fail())
    assert run(key, now)["processed"] == 0
    assert models.Execution.objects.count() == len(links)
    assert models.BackupRequest.objects.filter(category="monthly").count() == 1
    assert observer.observe(DUE, now) == set()
