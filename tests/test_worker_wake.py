"""Private worker contract against disposable PostgreSQL and simulated adapters."""

import os
import secrets
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event

import pytest
from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone
from psycopg.pq import TransactionStatus
from test_activity_execution_worker import (
    _create_link,
    _create_owner,
    _generate_keypair_b64,
    _setup_scheduled_link,
    _verify_link,
)
from test_hosted_config import hosted as hosted

from megalogin.accounts.views import build_dashboard_context
from megalogin.activity import models
from megalogin.activity.batches import SCHEDULED_LOCK
from megalogin.activity.locks import advisory_turn
from megalogin.activity.services import request_manual_mega_test
from megalogin.mega.models import MegaVerificationAttempt
from megalogin.mega.provider import SimulatedMegaAdapter
from megalogin.mega.services import request_mega_link_verification
from megalogin.runtime import wake
from megalogin.runtime.wake import Hop

pytestmark = pytest.mark.django_db(transaction=True)
DUE = datetime(2026, 4, 22, 17, tzinfo=UTC)


@pytest.fixture
def private(settings, monkeypatch):
    public, key = _generate_keypair_b64()
    settings.PROCESS_ROLE = "worker"
    settings.CREDENTIAL_PRIVATE_KEY = key
    settings.HOSTED_WAKES = True
    for hop in (Hop.DUE, Hop.QUEUED):
        monkeypatch.setenv(hop.key_name, secrets.token_hex(32))
    return public, key


def post(hop, event, *, path=None, disconnect=False, headers=None):
    from megalogin.runtime import worker

    env = {
        "REQUEST_METHOD": "POST",
        "PATH_INFO": path or hop.path,
        "CONTENT_LENGTH": "0",
        **{
            "HTTP_" + name.upper().replace("-", "_"): value
            for name, value in (headers or wake.signed_headers(hop, event)).items()
        },
    }
    response = []

    def start(status, headers):
        if disconnect:
            assert not connection.in_atomic_block
            assert models.WorkerWake.objects.filter(event_id=event).exists()
            raise BrokenPipeError
        response.append(int(status[:3]))
        if response[0] == 202:
            assert dict(headers)["Content-Length"] == "1"
            assert "Transfer-Encoding" not in dict(headers)

    body = b"".join(worker.application(env, start))
    assert body == (b"1" if response[0] == 202 else b"")
    return response[0]


def test_commit_before_wake_and_disconnect(settings, monkeypatch, rf):
    public, key = _generate_keypair_b64()
    owner = _create_owner()
    link = _verify_link(owner, _create_link(owner, public), private_b64=key)
    settings.HOSTED_WAKES = True
    sent = []

    def disconnected(kind, event):
        sent.append((kind, event, connection.in_atomic_block))
        raise ConnectionError

    monkeypatch.setattr(wake, "send_wake", disconnected)
    with transaction.atomic():
        request_manual_mega_test(owner, link_id=link.pk)
        request_mega_link_verification(
            owner, link_id=_create_link(owner, public, email="other@example.invalid").pk
        )
        transaction.set_rollback(True)
    assert not sent
    other = _create_link(owner, public, email="other@example.invalid")
    with transaction.atomic():
        manual = request_manual_mega_test(owner, link_id=link.pk)
        verification = request_mega_link_verification(owner, link_id=other.pk)
        assert not sent
    assert [(kind, opened) for kind, _, opened in sent] == [("queued", False)] * 2
    assert len({event for _, event, _ in sent}) == 2
    assert all(
        event not in {manual.pk.hex, verification.pk.hex} for _, event, _ in sent
    )
    for request in (manual, verification):
        request.refresh_from_db()
        assert request.status == "queued"
    for selector in ("manual_test_queued", "verification_queued"):
        message = build_dashboard_context(rf.get("/", {"mega": selector}), owner=owner)[
            "mega_status_message"
        ].lower()
        assert (
            "queued" in message and "worker" not in message and "success" not in message
        )


def test_duplicate_after_restart(private, monkeypatch):
    from megalogin.runtime import drain, worker

    public, _ = private
    owner = _create_owner()
    link = _create_link(owner, public)
    attempt = request_mega_link_verification(owner, link_id=link.pk)
    event = secrets.token_hex(16)
    # Lose both the acknowledgement and process before the drain can start.
    with monkeypatch.context() as ctx:
        ctx.setattr(worker.supervisor, "wake", lambda: True)
        with pytest.raises(BrokenPipeError):
            post(Hop.QUEUED, event, disconnect=True)
    assert models.WorkerWake.objects.get().completed_at is None
    held, release = Event(), Event()
    calls = []
    signin = SimulatedMegaAdapter.sign_in

    def hold(self, **kwargs):
        calls.append(connection.connection.info.transaction_status)
        held.set()
        release.wait(10)
        return signin(self, **kwargs)

    monkeypatch.setattr(SimulatedMegaAdapter, "sign_in", hold)
    supervisor = drain.Supervisor()
    monkeypatch.setattr(worker, "supervisor", supervisor)
    try:
        supervisor.wake()
        assert held.wait(6)
        assert post(Hop.QUEUED, event) == 202
        assert models.WorkerWake.objects.get().completed_at is None
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(drain.drain_wakes).result(timeout=4)
        assert calls == [TransactionStatus.IDLE]
    finally:
        release.set()
        supervisor.join(10)
    assert models.WorkerWake.objects.get().completed_at
    attempt.refresh_from_db()
    assert attempt.overall_outcome == "successful"
    assert post(Hop.QUEUED, event) == 202
    supervisor.join(10)
    assert calls == [TransactionStatus.IDLE]


def test_private_scope_and_interruption(private, monkeypatch, client):
    from megalogin.runtime import drain, worker

    monkeypatch.setattr(worker.supervisor, "wake", lambda: True)
    event = secrets.token_hex(16)
    for src, dst in [(Hop.DUE, Hop.QUEUED), (Hop.QUEUED, Hop.DUE)]:
        assert client.post(dst.path).status_code == 404
        assert post(src, event, path=dst.path) == 403
        with monkeypatch.context() as ctx:
            ctx.setenv(dst.key_name, os.environ[src.key_name])
            ctx.delenv(src.key_name)
            forged = wake.signed_headers(dst, event)
        assert post(dst, event, headers=forged) == 403
    assert not models.WorkerWake.objects.exists()
    assert post(Hop.DUE, event) == 202
    with (
        advisory_turn(SCHEDULED_LOCK) as acquired,
        ThreadPoolExecutor(max_workers=1) as pool,
    ):
        assert acquired
        pool.submit(drain.drain_wakes).result(timeout=5)
        assert models.WorkerWake.objects.get().completed_at is None
    assert post(Hop.DUE, event) == 202
    assert post(Hop.QUEUED, event) == 202
    drain.drain_wakes()
    assert models.WorkerWake.objects.filter(completed_at__isnull=False).count() == 2
    assert not models.Execution.objects.exists()
    assert not MegaVerificationAttempt.objects.exists()
    assert connection.connection is not None
    models.WorkerWake.objects.filter(scope="due").update(
        completed_at=timezone.now() - timedelta(days=5)
    )
    models.WorkerWake.objects.filter(scope="queued").update(
        completed_at=timezone.now() - timedelta(hours=73)
    )
    drain.drain_wakes()
    assert connection.connection is None
    assert models.WorkerWake.objects.get().scope == "queued"


def test_manual_stage_only_accepts_fresh_queued_signatures(
    private, settings, monkeypatch
):
    from megalogin.runtime import worker

    settings.HOSTED_MANUAL_STAGE = True
    monkeypatch.setattr(worker.supervisor, "wake", lambda: True)
    event = secrets.token_hex(16)
    # Even a valid signature from a previous full configuration cannot wake due work.
    assert post(Hop.DUE, event) == 403
    monkeypatch.delenv(Hop.DUE.key_name)
    headers = wake.signed_headers(Hop.QUEUED, event)
    assert post(Hop.QUEUED, event, path=Hop.DUE.path, headers=headers) == 403
    assert post(Hop.QUEUED, event, headers=headers | {"X-Wake-Signature": ""}) == 403
    assert not models.WorkerWake.objects.exists()
    assert post(Hop.QUEUED, event, headers=headers) == 202
    assert post(Hop.QUEUED, event, headers=headers) == 403
    receipt = models.WorkerWake.objects.get()
    assert receipt.scope == "queued" and receipt.generation == 1


def test_manual_stage_restart_drains_only_queued_work(private, settings, monkeypatch):
    from megalogin.runtime import drain

    public, key = private
    owner = _create_owner()
    _setup_scheduled_link(owner, public, key, email="due@example.invalid")
    monkeypatch.setattr(timezone, "now", lambda: DUE)
    settings.HOSTED_MANUAL_STAGE = True
    due = models.WorkerWake.objects.create(scope="due", event_id=secrets.token_hex(16))
    link = _verify_link(owner, _create_link(owner, public), private_b64=key)
    manual = request_manual_mega_test(owner, link_id=link.pk)
    other = _create_link(owner, public, email="other@example.invalid")
    verification = request_mega_link_verification(owner, link_id=other.pk)
    queued = models.WorkerWake.objects.create(
        scope="queued", event_id=secrets.token_hex(16)
    )
    supervisor = drain.Supervisor()
    assert supervisor.wake()
    supervisor.join(10)
    for request in (manual, verification):
        request.refresh_from_db()
        assert request.overall_outcome == "successful"
    queued.refresh_from_db()
    assert queued.completed_at
    # The supervisor catches errors to survive process loss. A second boot must
    # also return cleanly without reaching the scheduled service's refusal.
    drain.drain_wakes()
    due.refresh_from_db()
    assert due.completed_at is None and due.generation == 1
    assert not models.MonthlyBatch.objects.exists()
    assert not models.Execution.objects.filter(kind="scheduled").exists()


def test_manual_stage_due_only_restart_returns_after_one_turn(private, settings):
    from megalogin.runtime import drain

    settings.HOSTED_MANUAL_STAGE = True
    models.WorkerWake.objects.create(scope="due", event_id=secrets.token_hex(16))
    turns = 0

    def running():
        nonlocal turns
        turns += 1
        return turns == 1

    drain.drain_wakes(running=running)
    assert turns == 1
    assert models.WorkerWake.objects.get().completed_at is None


def test_manual_to_full_restart_preserves_queued_work_and_snapshots(
    private, settings, monkeypatch
):
    from megalogin.runtime import drain

    settings.HOSTED_MANUAL_STAGE = True
    settings.BACKUP_PUBLIC_KEY = _generate_keypair_b64()[0]
    monkeypatch.setattr(wake, "send_wake", lambda *args: True)
    hints = []
    monkeypatch.setattr(wake, "post_export", lambda role: hints.append(role) or 202)
    public, key = private
    owner = _create_owner()
    link = _verify_link(owner, _create_link(owner, public), private_b64=key)
    manual = request_manual_mega_test(owner, link_id=link.pk)
    models.WorkerWake.objects.create(scope="queued", event_id=secrets.token_hex(16))
    pending = models.BackupRequest.objects.filter(status="pending")
    sealed = list(pending.order_by("pk").values_list("pk", "payload"))
    assert sealed and all(payload for _, payload in sealed) and not hints

    # Operational preconditions before releasing an already-reviewed full worker.
    assert not models.Schedule.objects.filter(is_enabled=True).exists()
    assert not models.WorkerWake.objects.filter(scope="due", completed_at=None).exists()
    settings.HOSTED_MANUAL_STAGE = False
    drain.drain_wakes()
    drain.drain_wakes()
    manual.refresh_from_db()
    assert manual.overall_outcome == "successful"
    assert models.WorkerWake.objects.get().completed_at
    assert models.Execution.objects.get() == manual
    assert not models.MonthlyBatch.objects.exists()
    assert hints == ["worker"]
    for pk, payload in sealed:
        assert pending.get(pk=pk).payload == payload


def test_process_death_after_intent(private, settings, monkeypatch):
    from megalogin.runtime import drain

    public, key = private
    owner = _create_owner()
    _setup_scheduled_link(owner, public, key, email="kill@example.invalid")
    models.WorkerWake.objects.create(scope="due", event_id=secrets.token_hex(16))
    script = """
import os,django
from datetime import datetime
django.setup()
from django.conf import settings
from django.utils import timezone
from megalogin.mega.provider import SimulatedMegaAdapter
from megalogin.runtime.drain import drain_wakes
settings.DATABASES["default"]["NAME"]=os.environ["TEST_DB"]
settings.CREDENTIAL_PRIVATE_KEY=os.environ["TEST_KEY"]
settings.PROCESS_ROLE="worker"
timezone.now=lambda:datetime.fromisoformat(os.environ["TEST_TIME"])
SimulatedMegaAdapter.sign_in=lambda *a,**kw:os._exit(42)
drain_wakes()
"""
    child = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        timeout=15,
        env=dict(
            os.environ,
            PYTHONPATH=os.path.abspath("src"),
            TEST_DB=connection.settings_dict["NAME"],
            TEST_TIME=DUE.isoformat(),
            TEST_KEY=key,
        ),
    )
    assert child.returncode == 42
    assert models.Execution.objects.get().status == "running"
    now = DUE + timedelta(minutes=1)
    monkeypatch.setattr(timezone, "now", lambda: now)
    drain.drain_wakes()
    assert not models.WorkerWake.objects.get().completed_at
    assert not models.MonthlyBatch.objects.get().completed_at
    now += timedelta(minutes=15)
    drain.drain_wakes()
    assert models.Execution.objects.get().failure_code == "worker_interrupted"
    assert models.MonthlyBatch.objects.get().completed_at
    assert models.WorkerWake.objects.get().completed_at
    assert models.Notice.objects.get().status == "sent"


def test_upgrade_from_0007_preserves_queued_requests():
    executor = MigrationExecutor(connection)
    latest = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate([("activity", "0007_backup_cleanup_pending")])
        public, _ = _generate_keypair_b64()
        owner = _create_owner()
        link = _create_link(owner, public)
        attempt = request_mega_link_verification(owner, link_id=link.pk)
        MigrationExecutor(connection).migrate(latest)
        attempt.refresh_from_db()
        assert attempt.status == "queued"
        assert not models.WorkerWake.objects.exists()
    finally:
        MigrationExecutor(connection).migrate(latest)


def test_shutdown_finishes_claim_and_leaves_next_pending(private, monkeypatch):
    from megalogin.runtime import drain

    public, key = private
    owner = _create_owner()
    links = [
        _setup_scheduled_link(
            owner, public, key, email=f"scheduled{i}@example.invalid"
        )[0]
        for i in range(2)
    ]
    monkeypatch.setattr(timezone, "now", lambda: DUE)
    models.WorkerWake.objects.create(scope="due", event_id=secrets.token_hex(16))
    stopped = Event()
    original = SimulatedMegaAdapter.sign_in

    def stopping(self, **kwargs):
        stopped.set()
        return original(self, **kwargs)

    monkeypatch.setattr(SimulatedMegaAdapter, "sign_in", stopping)
    supervisor = drain.Supervisor(lambda: not stopped.is_set())
    assert supervisor.wake()
    supervisor.join(10)
    assert not supervisor.wake()
    assert models.Execution.objects.get().overall_outcome == "successful"
    assert not models.WorkerWake.objects.get().completed_at
    drain.drain_wakes()
    assert models.Execution.objects.filter(overall_outcome="successful").count() == len(
        links
    )
    assert models.WorkerWake.objects.get().completed_at


def test_concurrent_hint_at_unlock(private, monkeypatch):
    from contextlib import contextmanager

    from megalogin.runtime import drain

    public, key = private
    owner = _create_owner()
    link = _verify_link(owner, _create_link(owner, public), private_b64=key)
    manual = request_manual_mega_test(owner, link_id=link.pk)
    models.WorkerWake.objects.create(scope="due", event_id=secrets.token_hex(16))
    leaving, release = Event(), Event()

    @contextmanager
    def turn(number):
        with advisory_turn(number) as acquired:
            yield acquired
            if number == drain.DRAIN_LOCK and acquired and not leaving.is_set():
                leaving.set()
                release.wait(10)

    monkeypatch.setattr(drain, "advisory_turn", turn)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(drain.drain_wakes)
        try:
            assert leaving.wait(6)
            models.WorkerWake.objects.create(
                scope="queued", event_id=secrets.token_hex(16)
            )
            drain.drain_wakes()
            manual.refresh_from_db()
            assert manual.status == "queued"
        finally:
            release.set()
        future.result(timeout=10)
    manual.refresh_from_db()
    assert manual.overall_outcome == "successful"
    assert models.WorkerWake.objects.filter(completed_at__isnull=False).count() == 2


def test_locked_next_day_missed_stays_pending(private, monkeypatch):
    from megalogin.runtime import drain, worker

    public, key = private
    owner = _create_owner()
    link, _ = _setup_scheduled_link(owner, public, key, email="late@example.invalid")
    monkeypatch.setattr(timezone, "now", lambda: DUE + timedelta(days=1))
    monkeypatch.setattr(worker.supervisor, "wake", lambda: True)
    calls = []
    monkeypatch.setattr(
        SimulatedMegaAdapter, "sign_in", lambda *a, **kw: calls.append(1)
    )
    event = secrets.token_hex(16)
    assert post(Hop.DUE, event) == 202
    with transaction.atomic(), ThreadPoolExecutor(max_workers=1) as pool:
        type(link).objects.select_for_update().get(pk=link.pk)
        pool.submit(drain.drain_wakes).result(timeout=5)
        assert not models.MonthlyBatch.objects.exists()
        assert not models.Execution.objects.exists()
        assert not models.WorkerWake.objects.get().completed_at
    assert post(Hop.DUE, event) == 202
    drain.drain_wakes()
    assert models.WorkerWake.objects.get().completed_at
    assert models.Execution.objects.get().overall_outcome == "missed"
    assert not calls


def test_pending_duplicate_at_unlock(private, monkeypatch):
    from contextlib import contextmanager

    from megalogin.runtime import drain, worker

    public, key = private
    owner = _create_owner()
    link = _verify_link(owner, _create_link(owner, public), private_b64=key)
    manual = request_manual_mega_test(owner, link_id=link.pk)
    event = secrets.token_hex(16)
    models.WorkerWake.objects.create(scope="queued", event_id=event)
    leaving, release = Event(), Event()

    @contextmanager
    def turn(number):
        with advisory_turn(number) as acquired:
            yield acquired
            if number == drain.DRAIN_LOCK and acquired and not leaving.is_set():
                leaving.set()
                release.wait(12)

    monkeypatch.setattr(drain, "advisory_turn", turn)
    second = drain.Supervisor()
    monkeypatch.setattr(worker, "supervisor", second)
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            with transaction.atomic():
                type(link).objects.select_for_update().get(pk=link.pk)
                first = pool.submit(drain.drain_wakes)
                assert leaving.wait(6)
                assert not models.WorkerWake.objects.get().completed_at
            assert post(Hop.QUEUED, event) == 202
            second.join(5)
            manual.refresh_from_db()
            assert manual.status == "queued"
        finally:
            release.set()
        first.result(timeout=10)
    manual.refresh_from_db()
    assert manual.overall_outcome == "successful"
    assert models.WorkerWake.objects.get().completed_at


def test_blocked_finalization_releases_drain(private, monkeypatch, hosted):
    from unittest.mock import patch

    from django.db import OperationalError

    from megalogin.activity.batches import start_batch
    from megalogin.config.runtime import hosted_database
    from megalogin.runtime import drain

    public, key = private
    owner = _create_owner()
    _setup_scheduled_link(owner, public, key, email="held@example.invalid")
    monkeypatch.setattr(timezone, "now", lambda: DUE)
    batch = start_batch(DUE, None)
    models.WorkerWake.objects.create(scope="due", event_id=secrets.token_hex(16))
    del hosted["CREDENTIAL_PUBLIC_KEY"], hosted["WAKE_WORKER_URL"]
    hosted.update(
        POSTGRES_USER="phase4_worker",
        WAKE_EXPORT_WORKER_KEY=hosted.pop("WAKE_EXPORT_WEB_KEY"),
        CREDENTIAL_PRIVATE_KEY=key,
        WAKE_DUE_KEY=secrets.token_hex(32),
    )
    with patch.dict(os.environ, hosted, clear=True):
        options = hosted_database("worker")["OPTIONS"]

    def blocked():
        # Keep local test DB credentials. Exercise the real libpq worker timeouts.
        connection.settings_dict = {
            **connection.settings_dict,
            "OPTIONS": {"options": options.get("options", "")},
        }
        drain.drain_wakes()

    with ThreadPoolExecutor(max_workers=1) as pool, transaction.atomic():
        models.MonthlyBatch.objects.select_for_update().get(pk=batch.pk)
        with pytest.raises(OperationalError) as error:
            pool.submit(blocked).result(timeout=7)
        assert error.value.__cause__.sqlstate == "55P03"
        with advisory_turn(drain.DRAIN_LOCK) as acquired:
            assert acquired
        assert not models.WorkerWake.objects.get().completed_at
        assert models.Execution.objects.get().overall_outcome == "successful"
    drain.drain_wakes()
    assert models.WorkerWake.objects.get().completed_at
    assert models.MonthlyBatch.objects.get().completed_at
    assert models.Execution.objects.count() == 1
