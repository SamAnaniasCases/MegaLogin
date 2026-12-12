import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from queue import Queue
from time import monotonic, sleep
from uuid import uuid4

import pytest
from django.db import connection, connections, transaction
from nacl.public import SealedBox
from test_activity_batch import DUE, run
from test_activity_execution_worker import (
    _create_link,
    _create_owner,
    _generate_keypair_b64,
    _setup_scheduled_link,
    _verify_link,
)
from test_activity_shared_migration import login
from test_backup_requests import backup_key as backup_key
from test_backup_requests import unpack

from megalogin.activity import models, transition, worker_service
from megalogin.activity.backup_export import drain, prune
from megalogin.activity.backup_requests import enqueue, request_manual
from megalogin.activity.backup_storage import LocalStorage
from megalogin.activity.services import (
    disable_mega_link_schedule,
    save_mega_link_schedule,
)
from megalogin.mega.models import MegaLink

pytestmark = pytest.mark.django_db(transaction=True)


def test_different_link_snapshots_follow_commit_order(backup_key):
    owner = _create_owner()
    public, private = _generate_keypair_b64()
    first, second = [
        _setup_scheduled_link(owner, public, private, email=f"edit{i}@example.invalid")[
            0
        ]
        for i in range(2)
    ]
    pids = Queue()

    def disable_second():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                pids.put(cursor.fetchone()[0])
            disable_mega_link_schedule(owner, link_id=second.pk)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic(), connection.cursor() as cursor:
            disable_mega_link_schedule(owner, link_id=first.pk)
            future = pool.submit(disable_second)
            pid = pids.get(timeout=5)
            # Hold the first commit until the other writer finishes or waits for us.
            deadline = monotonic() + 5
            while not future.done():
                cursor.execute(
                    "SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [pid]
                )
                if cursor.fetchone()[0]:
                    break
                assert monotonic() < deadline
                sleep(0.01)
        future.result(timeout=5)
    latest, previous = models.BackupRequest.objects.order_by("-pk")[:2]
    assert sorted(
        link["enabled"] for link in unpack(backup_key, previous)["links"]
    ) == [False, True]
    assert [link["enabled"] for link in unpack(backup_key, latest)["links"]] == [
        False,
        False,
    ]


def test_link_creation_commits_during_calendar_confirmation(backup_key):
    owner = _create_owner()
    public, _ = _generate_keypair_b64()
    legacy = models.Schedule.objects.create(
        link=_create_link(owner, public), preferred_day=10, time_zone="UTC"
    )
    _, token = transition.preview_transition(owner, DUE)
    pids = Queue()

    def confirm():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                pids.put(cursor.fetchone()[0])
            return transition.confirm_transition(owner, token)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic(), connection.cursor() as cursor:
            new = _create_link(owner, public, email="concurrent@example.invalid")
            future = pool.submit(confirm)
            pid = pids.get(timeout=5)
            # Defer the new link's foreign-key check until conversion holds
            # its row locks and is waiting for our snapshot lock.
            deadline = monotonic() + 5
            while True:
                cursor.execute(
                    "SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [pid]
                )
                if cursor.fetchone()[0]:
                    break
                assert monotonic() < deadline
                sleep(0.01)
        assert future.result(timeout=5)
    legacy.refresh_from_db()
    assert legacy.calendar_id and not legacy.is_enabled
    assert not models.Schedule.objects.filter(link=new).exists()
    snapshot = unpack(backup_key, models.BackupRequest.objects.latest("pk"))
    assert {row["ref"]: row["shared"] for row in snapshot["links"]} == {
        str(legacy.link_id): True,
        str(new.pk): False,
    }


def test_unchanged_save_between_claim_and_precheck(backup_key, monkeypatch):
    owner = _create_owner()
    public, private = _generate_keypair_b64()
    link, schedule = _setup_scheduled_link(
        owner, public, private, email="claim@example.invalid"
    )
    precheck = worker_service._revalidate_before_signin
    count = models.BackupRequest.objects.count()

    def save_then_check(claimed):
        save_mega_link_schedule(
            owner,
            link_id=link.pk,
            preferred_day=23,
            time_zone="Asia/Manila",
            desired_enabled=True,
            expected_revision=schedule.schedule_revision,
            now_utc=DUE,
        )
        return precheck(claimed)

    monkeypatch.setattr(worker_service, "_revalidate_before_signin", save_then_check)
    run(private)
    assert models.Execution.objects.get().overall_outcome == "successful"
    assert models.BackupRequest.objects.filter(category="automatic").count() == count
    schedule.refresh_from_db()
    assert schedule.effective_local_period == "2026-05"


def test_failed_monthly_readback_keeps_failure_and_retries_cleanup(
    backup_key, tmp_path, client
):
    class Unavailable(LocalStorage):
        def read(self, name):
            raise OSError

        def delete(self, name):
            raise OSError

    login(client, _create_owner())
    row = enqueue("monthly", "2026-04", now=DUE)
    for minute in (0, 5, 35):
        assert drain(Unavailable(tmp_path), now=DUE + timedelta(minutes=minute)) == 0
    row.refresh_from_db()
    assert row.status == "failed" and row.payload is None
    store = LocalStorage(tmp_path)
    assert store.read(row.object_name)
    assert b"Storage cleanup pending" in client.get("/backups/").content
    prune(store, now=DUE + timedelta(days=1))
    row.refresh_from_db()
    assert row.status == "failed" and row.verified_at is None
    assert b"Storage cleanup pending" not in client.get("/backups/").content
    with pytest.raises(FileNotFoundError):
        store.read(row.object_name)


def test_failed_notify_preserves_snapshot_and_edit_during_export(
    backup_key, tmp_path, caplog
):
    owner = _create_owner()
    public, _ = _generate_keypair_b64()
    notifications = []

    def reject_notify(execute, sql, params, many, context):
        if "NOTIFY" in sql:
            notifications.append(connection.in_atomic_block)
            raise RuntimeError("synthetic-notification-detail")
        return execute(sql, params, many, context)

    with connection.execute_wrapper(reject_notify):
        with transaction.atomic():
            _create_link(owner, public)
            assert not notifications
    assert notifications == [False]
    assert "synthetic-notification-detail" not in caplog.text

    class Editing(LocalStorage):
        def create(self, name, payload):
            if not any(tmp_path.iterdir()):
                _create_link(owner, public, email="during@example.invalid")
            super().create(name, payload)

    store = Editing(tmp_path)
    assert drain(store) == 2
    assert [
        json.loads(SealedBox(backup_key).decrypt(store.read(row.object_name)))[
            "counts"
        ]["links"]
        for row in models.BackupRequest.objects.order_by("pk")
    ] == [1, 2]


def test_25_elapsed_legacy_dates_need_two_confirmations(client, monkeypatch):
    owner = _create_owner()
    public, private = _generate_keypair_b64()
    link = _verify_link(owner, _create_link(owner, public), private_b64=private)
    link.automation_state = MegaLink.AUTOMATION_SCHEDULED
    link.save()
    schedule = models.Schedule.objects.create(
        link=link,
        preferred_day=10,
        time_zone="UTC",
        is_enabled=True,
        next_due_at=datetime(2024, 12, 10, 9, tzinfo=UTC),
        effective_local_period="2024-12",
    )
    monkeypatch.setattr(
        "django.utils.timezone.now", lambda: datetime(2026, 12, 15, tzinfo=UTC)
    )
    login(client, owner)
    path = "/schedule/transition/"
    preview = client.get(path)
    assert b"Record 24 missed periods" in preview.content
    assert not models.Execution.objects.exists()
    first = {"confirmation": preview.context["confirmation"]}
    response = client.post(path, first, follow=True)
    assert (
        response.status_code == 200 and b"Confirm shared schedule" in response.content
    )
    second = {"confirmation": response.context["confirmation"]}
    assert client.post(path, first).status_code == 409
    schedule.refresh_from_db()
    assert schedule.calendar_id is None and schedule.effective_local_period == "2026-12"
    assert not models.SharedCalendar.objects.exists()
    assert models.Execution.objects.filter(overall_outcome="missed").count() == 24
    assert client.post(path, second).status_code == 302
    assert client.post(path, second).status_code == 302
    schedule.refresh_from_db()
    assert schedule.calendar_id and schedule.effective_local_period == "2027-01"
    assert models.Execution.objects.filter(overall_outcome="missed").count() == 25
    assert models.Execution.objects.count() == 25


@pytest.mark.parametrize("last_write_saved", [False, True])
def test_stale_writer_cannot_exceed_three_writes(
    backup_key, tmp_path, last_write_saved
):
    class Interrupted(BaseException):
        pass

    class Crashing(LocalStorage):
        writes = 0

        def create(self, name, payload):
            self.writes += 1
            if self.writes == 3 and last_write_saved:
                super().create(name, payload)
            raise Interrupted

    store = Crashing(tmp_path)
    row = request_manual(uuid4(), now=DUE)
    for minute in (0, 15, 30):
        with pytest.raises(Interrupted):
            drain(store, now=DUE + timedelta(minutes=minute))
    row.refresh_from_db()
    assert row.attempts == 3
    assert drain(store, now=DUE + timedelta(minutes=45)) == int(last_write_saved)
    row.refresh_from_db()
    assert row.status == ("verified" if last_write_saved else "failed")
    assert row.payload is None and row.attempts == store.writes == 3
