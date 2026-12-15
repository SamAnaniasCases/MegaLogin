"""Never-started requests expire independently of the interrupted-claim policy."""

import base64
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from io import StringIO
from queue import Queue
from threading import Barrier, Event
from time import monotonic, sleep
from uuid import uuid4

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection, connections, transaction
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from nacl.public import PrivateKey, SealedBox
from test_activity_history_views import _login, _read

from megalogin.accounts.models import Owner
from megalogin.activity import batches, history
from megalogin.activity.models import BackupRequest, Execution, Notice, Schedule
from megalogin.activity.services import (
    ManualTestAlreadyInProgressError,
    request_manual_mega_test,
    save_mega_link_schedule,
)
from megalogin.activity.transition import preview_transition
from megalogin.activity.worker_service import (
    process_manual_mega_tests,
    process_scheduled_mega_runs,
)
from megalogin.mega.models import MegaLink, MegaVerificationAttempt
from megalogin.mega.provider import SimulatedMegaAdapter
from megalogin.mega.services import (
    VerificationAlreadyInProgressError,
    create_mega_link,
    request_mega_link_verification,
    update_mega_link_credentials,
)
from megalogin.mega.worker_service import process_queued_verifications

pytestmark = pytest.mark.django_db(transaction=True)
DUE = datetime(2026, 12, 22, 17, tzinfo=UTC)
SUBMITTED = DUE - timedelta(minutes=15)
TICK = timedelta(microseconds=1)
EXPIRED = "Request expired before it started"


class Trace(SimulatedMegaAdapter):
    calls = 0

    def sign_in(self, **kwargs):
        self.calls += 1
        return super().sign_in(**kwargs)


@pytest.fixture(params=["manual", "verification"])
def queue(request, settings, monkeypatch):
    class Requests:
        manual = request.param == "manual"
        submit = staticmethod(
            request_manual_mega_test if manual else request_mega_link_verification
        )
        process = staticmethod(
            process_manual_mega_tests if manual else process_queued_verifications
        )
        model = Execution if manual else MegaVerificationAttempt
        stamp = "created_at" if manual else "requested_at"
        route = "mega_link_test" if manual else "mega_link_verify"
        now = SUBMITTED
        adapter = Trace()
        private = PrivateKey.generate()
        backup = PrivateKey.generate()

        def create(self):
            link = create_mega_link(
                self.owner,
                account_identifier=f"{uuid4().hex}@example.invalid",
                password=uuid4().hex,
                eligibility_confirmed=True,
            )
            link.verification_state = "verified"
            link.verified_at = link.last_confirmed_signin_at = SUBMITTED - timedelta(
                days=1
            )
            link.verified_credential_version = 1
            link.save()
            return link

        def run(self, **kwargs):
            return self.process(
                private_key_b64=base64.b64encode(bytes(self.private)).decode(),
                adapter=self.adapter,
                **kwargs,
            )

    q = Requests()
    settings.CREDENTIAL_PUBLIC_KEY = base64.b64encode(
        bytes(q.private.public_key)
    ).decode()
    settings.BACKUP_PUBLIC_KEY = base64.b64encode(bytes(q.backup.public_key)).decode()
    monkeypatch.setattr(timezone, "now", lambda: q.now)
    monkeypatch.setattr(history, "read_now", lambda: q.now)
    q.owner = Owner.objects.create(
        user=get_user_model().objects.create_user(username="owner")
    )
    q.link = q.create()
    q.row = q.submit(q.owner, link_id=q.link.pk)
    assert getattr(q.row, q.stamp) == SUBMITTED
    return q


def assert_expired(row):
    row.refresh_from_db()
    assert row.status == row.overall_outcome == "cancelled"
    assert row.failure_code == "request_expired"
    assert row.finished_at == DUE
    assert row.signin_outcome == row.signout_outcome == "not_attempted"
    assert row.claim_token is row.claimed_at is None


@pytest.mark.parametrize("offset", [-1, 0, 1])
def test_boundary_and_repeated_wakes(queue, offset):
    q = queue
    q.now = DUE + offset * TICK
    before = BackupRequest.objects.count()
    link_state = MegaLink.objects.values().get()
    assert q.run()["processed"] == int(offset < 0)
    assert q.run()["processed"] == 0
    assert q.adapter.calls == int(offset < 0)
    assert BackupRequest.objects.count() == before + 1
    if offset < 0:
        q.row.refresh_from_db()
        assert q.row.claimed_at == q.now
        assert q.row.overall_outcome == "successful"
        return
    assert_expired(q.row)
    assert MegaLink.objects.values().get() == link_state
    assert not Notice.objects.exists()
    snapshot = BackupRequest.objects.get(requested_at=q.now)
    data = json.loads(SealedBox(q.backup).decrypt(bytes(snapshot.payload)))
    assert data["format"] == 1 and len(data["history"]) == 1
    assert data["history"][0]["overall_outcome"] == "cancelled"
    assert datetime.fromisoformat(data["history"][0]["finished_at"]) == DUE


def test_recheck_after_slow_first_account(queue):
    q = queue
    q.now += TICK
    second = q.submit(q.owner, link_id=q.create().pk)
    q.now = DUE - TICK

    class Slow(Trace):
        def sign_out(self, **kwargs):
            q.now = DUE + TICK
            return super().sign_out(**kwargs)

    q.adapter = Slow()
    assert q.run()["processed"] == q.adapter.calls == 1
    second.refresh_from_db()
    assert second.failure_code == "request_expired" and second.finished_at == DUE + TICK


def test_time_checked_after_preclaim_guard(queue):
    queue.now = DUE - TICK
    assert queue.run(before_claim=lambda: setattr(queue, "now", DUE))["processed"] == 0
    assert queue.adapter.calls == 0
    assert_expired(queue.row)


def test_claim_age_and_late_completion(queue):
    q = queue
    q.now = DUE - TICK

    observed = []

    class Late(Trace):
        def sign_out(self, **kwargs):
            q.now = DUE
            q.run()
            q.row.refresh_from_db()
            observed.append(q.row.status)
            q.now += timedelta(seconds=900) - TICK
            q.run()
            q.row.refresh_from_db()
            observed.append(q.row.status)
            return super().sign_out(**kwargs)

    q.adapter = Late()
    assert q.run()["processed"] == 0
    q.row.refresh_from_db()
    assert observed == ["running", "completed"]
    assert q.row.failure_code == "worker_interrupted"
    assert q.row.overall_outcome == "unconfirmed"
    assert q.adapter.calls == 1


@pytest.mark.parametrize("field", ["claimed_at", "claim_token"])
def test_partial_claim_never_replayed_or_expired(queue, field):
    q = queue
    q.model.objects.update(**{field: SUBMITTED if field == "claimed_at" else uuid4()})
    q.now = DUE
    assert q.run()["processed"] == q.adapter.calls == 0
    assert q.model.objects.get().status == "queued"
    rows = history.retained_executions() if q.manual else history.retained_attempts()
    record = rows.get()
    assert record.expired_deadline is None
    assert "claim_token" in record.get_deferred_fields()
    with pytest.raises(
        (ManualTestAlreadyInProgressError, VerificationAlreadyInProgressError)
    ):
        q.submit(q.owner, link_id=q.link.pk)


def test_request_replaced_by_credential_change(queue):
    q = queue
    q.now = DUE
    before = BackupRequest.objects.count()
    update_mega_link_credentials(q.owner, link_id=q.link.pk, new_password=uuid4().hex)
    assert_expired(q.row)
    assert BackupRequest.objects.count() == before + 1
    assert q.run()["processed"] == q.adapter.calls == 0


@pytest.mark.parametrize("delay", [0, 24])
def test_monthly_eligibility_at_deadline(queue, delay):
    q = queue
    save_mega_link_schedule(
        q.owner,
        link_id=q.link.pk,
        preferred_day=23,
        time_zone="Asia/Manila",
        enable=True,
    )
    result = process_scheduled_mega_runs(
        private_key_b64=base64.b64encode(bytes(q.private)).decode(),
        now_utc=DUE + timedelta(hours=delay),
        adapter=q.adapter,
    )
    assert_expired(q.row)
    assert result["processed"] == q.adapter.calls == int(delay == 0)
    assert result["missed"] == Notice.objects.count() == int(delay > 0)
    assert Schedule.objects.get().next_due_at == datetime(2027, 1, 22, 17, tzinfo=UTC)


def test_calendar_preview_is_read_only_then_confirms(queue, client):
    q = queue
    Schedule.objects.create(link=q.link, preferred_day=15, time_zone="UTC")
    _login(client, q.owner)
    path = "/schedule/transition/"
    q.now = DUE - TICK
    assert client.get(path).context["blocked"]
    q.now = DUE
    response = client.get(path)
    assert not response.context["blocked"]
    assert EXPIRED in response.content.decode()
    assert q.model.objects.get().status == "queued"
    assert (
        client.post(
            path, {"confirmation": response.context["confirmation"]}
        ).status_code
        == 302
    )
    assert_expired(q.row)
    assert Schedule.objects.get().calendar_id


def test_hosted_read_and_owner_retry(queue, settings, monkeypatch):
    q = queue
    settings.HOSTED_WAKES = True
    hints = []
    monkeypatch.setattr(
        "megalogin.runtime.hints._send_queued", lambda: hints.append(True)
    )
    client = Client(enforce_csrf_checks=True)
    _login(client, q.owner)
    q.now = DUE - TICK
    for path in ("/activity/", "/dashboard/"):
        assert EXPIRED not in _read(client, path)[0].content.decode()
    q.now = DUE + timedelta(minutes=5)
    for path in ("/activity/", "/dashboard/"):
        body = _read(client, path)[0].content.decode()
        assert EXPIRED in body and "2026-12-22 17:00" in body
        assert "Sign-in: Not attempted" in body and "Sign-out: Not attempted" in body
        assert "request_expired" not in body and str(q.row.pk) not in body
    url = reverse(q.route, args=[q.link.pk])
    assert client.post(url).status_code == 403
    assert not hints and q.model.objects.get().status == "queued"
    response = client.post(
        url, HTTP_X_CSRFTOKEN=client.cookies["csrftoken"].value, follow=True
    )
    body = response.content.decode()
    assert "Refresh to check the result" in body and "Run the" not in body
    assert hints == [True]
    assert_expired(q.row)
    fresh = q.model.objects.get(status="queued")
    assert fresh.pk != q.row.pk and getattr(fresh, q.stamp) == q.now
    assert EXPIRED in _read(client, "/activity/")[0].content.decode()


def test_deadline_order_survives_page_boundary_and_persistence(queue):
    q = queue
    q.now = DUE
    for i in range(25):
        MegaVerificationAttempt.objects.create(
            link=q.link,
            credential_version=1,
            status="completed",
            finished_at=DUE + (i - 1) * TICK,
        )

    def page(cursor):
        return history.activity_page(
            q.owner,
            link_id=None,
            kind=None,
            attention=False,
            cursor=cursor,
            now_utc=q.now,
        )

    first = page(None)
    assert len(first.entries) == 25 and first.next_cursor
    projected = next(entry for entry in first.entries if entry.id == q.row.pk)
    assert projected.observed_at == DUE and projected.outcome.reason.startswith(EXPIRED)
    q.run()
    persisted = page(None)
    assert persisted.entries == first.entries
    assert persisted.links == first.links and persisted.summaries == first.summaries
    # Django signs each cursor with its issuance time. Both must still resume
    # at exactly the same event boundary after the worker records expiry.
    assert persisted.next_cursor
    last = page(first.next_cursor)
    assert last == page(persisted.next_cursor)
    assert len(last.entries) == 1 and last.entries[0].observed_at == DUE - TICK


def test_retry_waiting_on_link_crosses_deadline(queue):
    q = queue
    q.now = DUE - TICK
    backend = Queue()

    def retry():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                backend.put(cursor.fetchone()[0])
            return q.submit(q.owner, link_id=q.link.pk)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic(), connection.cursor() as cursor:
            MegaLink.objects.select_for_update().get(pk=q.link.pk)
            future = pool.submit(retry)
            pid = backend.get(timeout=10)
            limit = monotonic() + 10
            while True:
                cursor.execute(
                    "SELECT pg_backend_pid()=ANY(pg_blocking_pids(%s))", [pid]
                )
                if cursor.fetchone()[0]:
                    break
                assert monotonic() < limit
                sleep(0.01)
            q.now = DUE
        fresh = future.result(timeout=10)
    assert_expired(q.row)
    assert getattr(fresh, q.stamp) == DUE and fresh.status == "queued"


def test_two_workers_and_retries_at_deadline(queue, client):
    q = queue
    q.now = DUE
    gate = Barrier(4)
    _login(client, q.owner)
    proof = _retry_proof(client, q)

    def compete(worker):
        try:
            gate.wait(timeout=10)
            if worker:
                q.run()
            else:
                try:
                    q.submit(q.owner, link_id=q.link.pk, retry_proof=proof)
                except (
                    ManualTestAlreadyInProgressError,
                    VerificationAlreadyInProgressError,
                ):
                    pass
        finally:
            connections.close_all()

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(compete, [True, True, False, False]))
    assert_expired(q.row)
    fresh = q.model.objects.exclude(pk=q.row.pk).get()
    assert getattr(fresh, q.stamp) == DUE
    q.run()
    fresh.refresh_from_db()
    assert fresh.overall_outcome == "successful"
    assert q.adapter.calls == 1


def test_manual_cli_cancellation_summary(settings):
    now = timezone.now()
    settings.PROCESS_ROLE = "worker"
    settings.CREDENTIAL_PRIVATE_KEY = base64.b64encode(
        bytes(PrivateKey.generate())
    ).decode()
    owner = Owner.objects.create(
        user=get_user_model().objects.create_user(username="cli")
    )
    link = create_mega_link(
        owner,
        account_identifier="cli@example.invalid",
        password=uuid4().hex,
        eligibility_confirmed=True,
    )
    manual = Execution.objects.create(
        link=link, kind="manual_test", credential_version=1
    )
    Execution.objects.filter(pk=manual.pk).update(
        created_at=now - timedelta(minutes=20)
    )
    stream = StringIO()
    call_command("run_manual_mega_tests", stdout=stream)
    result = json.loads(stream.getvalue())
    assert result["processed"] == 0 and result["cancelled"] == 1
    [record] = result["outcomes"]
    assert record["failure_code"] == "request_expired"
    assert record["overall_outcome"] == "cancelled"
    assert record["signin_outcome"] == record["signout_outcome"] == "not_attempted"


def test_transition_queue_projection_is_batched(queue, django_assert_max_num_queries):
    q = queue
    for link in [q.link, q.create(), q.create()]:
        Schedule.objects.create(link=link, preferred_day=15, time_zone="UTC")
        if link != q.link:
            q.submit(q.owner, link_id=link.pk)
    q.now = DUE
    with django_assert_max_num_queries(3):
        rows, _ = preview_transition(q.owner, q.now)
    assert len(rows) == 3
    assert all(not row.blocked and len(row.expired_requests) == 1 for row in rows)
    assert q.model.objects.filter(status="queued").count() == 3


def test_claim_just_before_deadline_blocks_retry(queue):
    q = queue
    started, release = Event(), Event()

    class Hold(Trace):
        def sign_in(self, **kwargs):
            started.set()
            release.wait(timeout=10)
            return super().sign_in(**kwargs)

    def worker():
        try:
            return q.run()
        finally:
            connections.close_all()

    q.adapter = Hold()
    q.now = DUE - TICK
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(worker)
        try:
            assert started.wait(timeout=10)
            q.now = DUE
            with pytest.raises(
                (ManualTestAlreadyInProgressError, VerificationAlreadyInProgressError)
            ):
                q.submit(q.owner, link_id=q.link.pk)
        finally:
            release.set()
        assert future.result(timeout=10)["processed"] == 1
    assert q.adapter.calls == 1
    result = q.model.objects.get()
    assert result.claimed_at == DUE - TICK and result.overall_outcome == "successful"


@pytest.mark.parametrize("hosted", [False, True])
def test_dashboard_refresh_drops_stale_queue_guidance(queue, hosted, client, settings):
    q = queue
    settings.HOSTED_WAKES = hosted
    _login(client, q.owner)
    selector = "manual_test_queued" if q.manual else "verification_queued"
    url = f"/dashboard/?mega={selector}"
    assert _read(client, url)[0].context["mega_status_message"]
    q.now = DUE
    refreshed = _read(client, url)[0]
    assert not refreshed.context["mega_status_message"]
    assert EXPIRED in refreshed.content.decode()


def _retry_proof(client, q):
    body = _read(client, "/dashboard/")[0].content.decode()
    assert str(q.row.pk) not in body and q.row.pk.hex not in body
    [proof] = re.findall(r'name="retry_proof" value="([0-9a-f]{64})"', body)
    return proof


def test_rendered_retry_cannot_be_replayed_after_fast_completion(queue):
    q = queue
    q.now = DUE
    client = Client(enforce_csrf_checks=True)
    _login(client, q.owner)
    url = reverse(q.route, args=[q.link.pk])
    retry = {
        "retry_proof": _retry_proof(client, q),
        "csrfmiddlewaretoken": client.cookies["csrftoken"].value,
    }
    assert client.post(url, {**retry, "retry_proof": "forged"}).status_code == 409
    # The worker can persist the same expiry between the GET and first POST.
    q.run()
    assert client.post(url, retry).status_code == 302
    assert q.run()["processed"] == 1
    assert client.post(url, retry).status_code == 409
    assert q.model.objects.count() == 2
    assert q.run()["processed"] == 0 and q.adapter.calls == 1
    assert_expired(q.row)
    assert b"retry_proof" not in _read(client, "/dashboard/")[0].content
    assert (
        client.post(
            url, {"csrfmiddlewaretoken": retry["csrfmiddlewaretoken"]}
        ).status_code
        == 302
    )
    assert q.model.objects.get(status="queued").pk != q.row.pk


def _schedule(q, link):
    save_mega_link_schedule(
        q.owner,
        link_id=link.pk,
        preferred_day=23,
        time_zone="Asia/Manila",
        enable=True,
    )


def _monthly(q):
    return process_scheduled_mega_runs(
        private_key_b64=base64.b64encode(bytes(q.private)).decode(),
        adapter=q.adapter,
    )


def test_midnight_reconciliation_rechecks_clock_after_lock(queue, monkeypatch):
    from megalogin.activity import worker_service

    q = queue
    _schedule(q, q.link)
    _schedule(q, q.create())
    midnight = datetime(2026, 12, 23, 16, tzinfo=UTC)
    q.model.objects.filter(pk=q.row.pk).update(
        **{q.stamp: midnight - timedelta(minutes=15) + TICK}
    )
    q.now = midnight - TICK

    class Slow(Trace):
        def sign_out(self, **kwargs):
            q.now = midnight
            return super().sign_out(**kwargs)

    q.adapter = Slow()
    original = worker_service.reconcile_overdue_schedules

    def delayed(**kwargs):
        if q.now == midnight:
            q.now += TICK
        return original(**kwargs)

    monkeypatch.setattr(worker_service, "reconcile_overdue_schedules", delayed)
    summary = _monthly(q)
    assert q.adapter.calls == summary["processed"] == 1
    assert summary["missed"] == 1
    q.row.refresh_from_db()
    assert (
        q.row.failure_code == "request_expired" and q.row.finished_at == midnight + TICK
    )


@pytest.mark.parametrize("operation", ["credentials", "monthly"])
def test_expiry_contends_with_mutation(queue, operation):
    q = queue
    _schedule(q, q.link)
    if operation == "monthly":
        # Establish the roster first. Inserting its foreign key would wait
        # for the link lock before the eligibility check we want to exercise.
        assert batches.start_batch(DUE, None)
    q.now = DUE - TICK
    ready, release = Event(), Event()
    backend = Queue()

    def hold():
        ready.set()
        if not release.wait(15):
            raise TimeoutError

    def worker():
        try:
            return q.run(before_claim=hold)
        finally:
            connections.close_all()

    def credentials():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                backend.put(cursor.fetchone()[0])
            return update_mega_link_credentials(
                q.owner, link_id=q.link.pk, new_password=uuid4().hex
            )
        finally:
            connections.close_all()

    with ThreadPoolExecutor(2) as pool:
        future = pool.submit(worker)
        try:
            assert ready.wait(10)
            q.now = DUE
            if operation == "monthly":
                assert _monthly(q)["processed"] == 0
                assert q.model.objects.get(pk=q.row.pk).status == "queued"
            else:
                edit = pool.submit(credentials)
                pid = backend.get(timeout=10)
                limit = monotonic() + 10
                with connection.cursor() as cursor:
                    while True:
                        cursor.execute(
                            "SELECT cardinality(pg_blocking_pids(%s))", [pid]
                        )
                        if cursor.fetchone()[0]:
                            break
                        assert monotonic() < limit
                        sleep(0.01)
        finally:
            release.set()
        assert future.result(timeout=10)["processed"] == q.adapter.calls == 0
        if operation == "monthly":
            assert _monthly(q)["processed"] == q.adapter.calls == 1
            assert _monthly(q)["processed"] == 0
            assert Execution.objects.filter(kind="scheduled").count() == 1
        else:
            assert edit.result(timeout=10).current_credential_version == 2
            assert not Schedule.objects.get().is_enabled
            assert q.adapter.calls == 0
    assert_expired(q.row)
    assert not Notice.objects.exists()


def test_future_monthly_expiry_does_not_block_new_action_after_retry(queue):
    q = queue
    _schedule(q, q.link)
    q.now = SUBMITTED + timedelta(minutes=5)
    monthly = process_scheduled_mega_runs(
        private_key_b64=base64.b64encode(bytes(q.private)).decode(),
        now_utc=DUE + TICK,
        adapter=q.adapter,
    )
    assert monthly["processed"] == 1
    assert_expired(q.row)
    client = Client(enforce_csrf_checks=True)
    _login(client, q.owner)
    url = reverse(q.route, args=[q.link.pk])
    proof = _retry_proof(client, q)
    csrf = {"csrfmiddlewaretoken": client.cookies["csrftoken"].value}
    retry = {**csrf, "retry_proof": proof}
    assert client.post(url, retry).status_code == 302
    assert q.run()["processed"] == 1
    assert client.post(url, retry).status_code == 409

    # Dashboard ordering still reflects the later simulated event. A fresh form
    # must no longer offer a proof for a request the owner already replaced.
    body = _read(client, "/dashboard/")[0].content.decode()
    assert EXPIRED in body and "retry_proof" not in body
    assert client.post(url, csrf).status_code == 302
    assert q.model.objects.get(status="queued").pk != q.row.pk
