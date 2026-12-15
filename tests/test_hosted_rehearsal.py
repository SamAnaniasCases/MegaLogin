"""Synthetic expected periods do not depend on a first successful invocation."""

from datetime import UTC, datetime, timedelta

import pytest
from test_activity_batch import pair as pair
from test_backup_requests import backup_key as backup_key
from test_request_expiry import queue as queue

from megalogin.activity import observer

DUE = datetime(2026, 12, 22, 17, tzinfo=UTC)
MINUTE = timedelta(minutes=1)


@pytest.mark.parametrize(
    ("signals", "problem"),
    [
        ([], "missing trigger"),
        (["trigger"], "failed wake"),
        (["trigger", "database unavailable"], "database unavailable"),
        (["trigger", "receipt"], "missing commit"),
        (["trigger", "receipt", "adverse"], "completed adverse"),
        (["trigger", "receipt", "completed"], "missing export"),
    ],
)
def test_independent_collector_without_app_or_database(signals, problem):
    watch = observer.Collector()
    watch.expect(DUE)
    watch.expect(DUE.replace(month=11))
    watch.record(DUE.replace(month=11), "completed")
    for signal in signals:
        watch.record(DUE, signal)
    assert watch.check(DUE, DUE + 14 * MINUTE) == set()
    assert watch.check(DUE, DUE + 15 * MINUTE) == (
        set() if problem == "missing export" else {problem}
    )
    assert watch.check(DUE, DUE + 60 * MINUTE) == {problem, "missing export"}
    assert watch.check(DUE, DUE + 60 * MINUTE, observing=False) == {
        "missing observation"
    }


def test_other_backups_have_individual_deadlines():
    watch = observer.Collector()
    watch.expect(DUE)
    watch.record(DUE, "completed")
    watch.record(DUE, "exported")
    watch.backup(1, DUE)
    watch.backup(2, DUE + MINUTE)
    watch.verified(1)
    assert watch.check(DUE, DUE + 60 * MINUTE) == set()
    assert watch.check(DUE, DUE + 61 * MINUTE) == {"backup overdue"}
    watch.verified(2)
    assert watch.check(DUE, DUE + 62 * MINUTE) == set()


def test_rehearsal_rejects_remote_image_before_docker(monkeypatch):
    from infra.validation import hosted_smoke

    monkeypatch.setattr(hosted_smoke, "docker", lambda *a, **kw: pytest.fail())
    with pytest.raises(ValueError):
        hosted_smoke.main("registry.example.invalid/app:latest")


@pytest.mark.django_db(transaction=True)
def test_owner_disconnect_then_expiry_and_fresh_wake(queue, settings, monkeypatch):
    import base64
    import secrets

    from django.db import transaction
    from test_request_expiry import assert_expired
    from test_worker_wake import post

    from megalogin.activity.models import WorkerWake
    from megalogin.runtime import drain, wake, worker

    q = queue
    settings.HOSTED_WAKES = True
    settings.CREDENTIAL_PRIVATE_KEY = base64.b64encode(bytes(q.private)).decode()
    settings.PROCESS_ROLE = "worker"
    monkeypatch.setenv("WAKE_QUEUED_KEY", secrets.token_hex(32))
    monkeypatch.setattr(worker.supervisor, "wake", lambda: True)
    monkeypatch.setattr(wake, "post_export", lambda role: 503)
    # Lose the response once the private receipt is already durable.
    with pytest.raises(BrokenPipeError):
        post(wake.Hop.QUEUED, secrets.token_hex(16), disconnect=True)
    q.now = DUE
    drain.drain_wakes()
    assert_expired(q.row)
    assert WorkerWake.objects.get().completed_at
    events = []

    def accept_hint(kind, event):
        assert not transaction.get_connection().in_atomic_block
        events.append(event)
        return True

    monkeypatch.setattr(wake, "send_wake", accept_hint)
    settings.PROCESS_ROLE = "web"
    from django.core.handlers.wsgi import WSGIHandler
    from django.test import Client, RequestFactory
    from django.urls import reverse
    from test_activity_history_views import _login
    from test_request_expiry import _retry_proof

    client = Client(enforce_csrf_checks=True)
    _login(client, q.owner)
    proof = _retry_proof(client, q)
    req = RequestFactory().post(
        reverse(q.route, args=[q.link.pk]),
        {
            "retry_proof": proof,
            "csrfmiddlewaretoken": client.cookies["csrftoken"].value,
        },
        HTTP_COOKIE=client.cookies.output(header="", sep="; "),
    )

    def disconnected(status, headers):
        assert status.startswith("302")
        raise BrokenPipeError

    with pytest.raises(BrokenPipeError):
        WSGIHandler()(req.environ, disconnected)
    retry = q.model.objects.get(status="queued")
    settings.PROCESS_ROLE = "worker"
    assert len(events) == 1 and retry.pk != q.row.pk
    assert post(wake.Hop.QUEUED, events[0]) == 202
    drain.drain_wakes()
    retry.refresh_from_db()
    assert retry.overall_outcome == "successful"
    assert_expired(q.row)


@pytest.mark.django_db(transaction=True)
def test_monitor_sees_only_durable_signals_even_when_observation_is_dropped(
    pair, backup_key, tmp_path
):
    import secrets

    from django.db import transaction
    from test_activity_batch import DUE as due
    from test_activity_batch import run

    from infra.validation import hosted_smoke
    from megalogin.activity.backup_export import drain
    from megalogin.activity.backup_storage import LocalStorage
    from megalogin.activity.models import WorkerWake

    key, _ = pair
    with hosted_smoke.commit_signals() as receive:
        with transaction.atomic():
            WorkerWake.objects.create(scope="due", event_id=secrets.token_hex(16))
            transaction.set_rollback(True)
        assert receive() == []
        WorkerWake.objects.create(scope="due", event_id=secrets.token_hex(16))
        assert run(key)["processed"] == 2
        batch = receive()
        assert batch == ["receipt", "completed"]
        drain(LocalStorage(tmp_path), now=due)
        signals = receive()
        assert signals == ["exported"]
        assert observer.observe(due, due + 60 * MINUTE) == set()
        watch = observer.Collector()
        watch.expect(due)
        hosted_smoke.relay(watch, due, batch + signals, drop=True)
        assert watch.check(due, due + 60 * MINUTE) == {
            "missing commit",
            "missing export",
        }
        with pytest.raises(ValueError):
            hosted_smoke.relay(watch, due, ["unexpected"])


def test_bucket_requires_single_final_object():
    from infra.validation import hosted_smoke

    with pytest.raises(AssertionError):
        hosted_smoke.check_bucket({"monthly": b"", "orphan": b""}, "monthly")
