import base64
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from io import StringIO
from threading import Barrier

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection, connections, transaction
from django.utils import timezone
from nacl.public import PrivateKey

from megalogin.accounts.models import Owner
from megalogin.activity import outcomes, worker_service
from megalogin.activity.models import Execution, Notice, Schedule
from megalogin.activity.notices import enqueue_scheduled_notice
from megalogin.activity.services import (
    disable_mega_link_schedule,
    request_manual_mega_test,
    save_mega_link_schedule,
)
from megalogin.activity.worker_service import (
    process_manual_mega_tests,
    process_scheduled_mega_runs,
)
from megalogin.mega.models import MegaLink
from megalogin.mega.provider import SimulatedMegaAdapter, SimulatedScenario
from megalogin.mega.services import (
    create_mega_link,
    remove_mega_link,
    request_mega_link_verification,
    update_mega_link_credentials,
)
from megalogin.mega.worker_service import process_queued_verifications

pytestmark = pytest.mark.django_db(transaction=True)
START = datetime(2026, 4, 1, tzinfo=UTC)
DUE = datetime(2026, 4, 22, 17, tzinfo=UTC)


@pytest.fixture
def owner_key(settings):
    private_key = PrivateKey.generate()
    settings.CREDENTIAL_PUBLIC_KEY = base64.b64encode(
        bytes(private_key.public_key)
    ).decode("ascii")
    settings.CREDENTIAL_KEY_VERSION = "kv-1"
    owner = Owner.objects.create(
        user=get_user_model().objects.create_user(username="owner-notice-enqueue")
    )
    return owner, base64.b64encode(bytes(private_key)).decode("ascii")


def _link(owner, name="alpha"):
    return create_mega_link(
        owner,
        account_identifier=f"{name}@example.test",
        password="synthetic-enqueue-password",
        eligibility_confirmed=True,
    )


def _scheduled_link(owner, key, name="alpha"):
    link = _link(owner, name)
    request_mega_link_verification(owner, link_id=link.pk)
    process_queued_verifications(private_key_b64=key, link_id=link.pk)
    _, schedule = save_mega_link_schedule(
        owner,
        link_id=link.pk,
        preferred_day=15,
        time_zone="UTC",
        enable=True,
        now_utc=START,
    )
    assert schedule.next_due_at == DUE
    return link, schedule


class _CountingAdapter(SimulatedMegaAdapter):
    def __init__(self, scenario=SimulatedScenario.PROVIDER_ERROR):
        super().__init__(default_scenario=scenario)
        self.signins = 0

    def sign_in(self, *, account_identifier, secret):
        self.signins += 1
        return super().sign_in(account_identifier=account_identifier, secret=secret)


def _notice(event, kind, now):
    assert Notice.objects.filter(execution=event).count() == 1
    notice = Notice.objects.get(execution=event)
    assert notice.event_kind == kind
    assert notice.channel == "simulated"
    assert notice.status == "pending"
    assert notice.attempt_count == 0
    assert notice.next_attempt_at == now == event.finished_at
    assert (
        notice.claim_token
        is notice.claimed_at
        is notice.last_attempt_at
        is notice.sent_at
        is None
    )
    return notice


@pytest.mark.parametrize(
    ("scenario", "kind"),
    [
        (SimulatedScenario.INVALID_CREDENTIALS, "failed"),
        (SimulatedScenario.SIGNOUT_UNCONFIRMED, "partial"),
        (SimulatedScenario.UNKNOWN_ERROR, "unconfirmed"),
        (SimulatedScenario.CONFIRMED, None),
    ],
)
def test_atomic_attention_for_scheduled_results(owner_key, scenario, kind):
    owner, key = owner_key
    link, _ = _scheduled_link(owner, key)
    adapter = _CountingAdapter(scenario)
    summary = process_scheduled_mega_runs(
        private_key_b64=key,
        adapter=adapter,
        link_id=link.pk,
        now_utc=DUE,
    )
    assert summary["processed"] == 1
    event = link.executions.get()
    if kind is None:
        assert event.overall_outcome == "successful"
        assert not Notice.objects.exists()
        return

    notice = _notice(event, kind, DUE)
    if kind == "partial":
        assert event.overall_outcome == "unconfirmed"
    Notice.objects.filter(pk=notice.pk).update(
        status="sent",
        attempt_count=1,
        last_attempt_at=DUE,
        next_attempt_at=None,
        sent_at=DUE,
    )
    duplicate = process_scheduled_mega_runs(
        private_key_b64=key,
        adapter=adapter,
        link_id=link.pk,
        now_utc=DUE,
    )
    assert duplicate["processed"] == duplicate["missed"] == 0
    with transaction.atomic():
        locked = Execution.objects.select_for_update().get(pk=event.pk)
        assert enqueue_scheduled_notice(locked).pk == notice.pk
    assert Notice.objects.filter(execution=event).count() == 1
    notice.refresh_from_db()
    assert notice.status == "sent"
    assert notice.attempt_count == 1
    assert notice.next_attempt_at is None
    assert adapter.signins == 1


def test_notice_kind_is_independent_of_rendered_label(owner_key, monkeypatch):
    owner, key = owner_key
    link, _ = _scheduled_link(owner, key)
    monkeypatch.setitem(outcomes._OVERALL_LABELS, "partial", "Incomplete")
    process_scheduled_mega_runs(
        private_key_b64=key,
        adapter=_CountingAdapter(SimulatedScenario.SIGNOUT_UNCONFIRMED),
        link_id=link.pk,
        now_utc=DUE,
    )
    event = link.executions.get()
    assert event.overall_outcome == "unconfirmed"
    assert outcomes.describe_outcome(event).overall == "Incomplete"
    _notice(event, "partial", DUE)


def test_atomic_attention_for_concurrent_overdue_ticks(owner_key):
    owner, key = owner_key
    link, schedule = _scheduled_link(owner, key)
    now = datetime(2026, 6, 24, tzinfo=UTC)
    barrier = Barrier(2)
    adapter = _CountingAdapter()

    def tick():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                pid = cursor.fetchone()[0]
            barrier.wait(timeout=10)
            return pid, process_scheduled_mega_runs(
                private_key_b64=key,
                adapter=adapter,
                link_id=link.pk,
                now_utc=now,
            )
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        workers = [pool.submit(tick) for _ in range(2)]
        (first_pid, first), (second_pid, second) = [
            worker.result(timeout=15) for worker in workers
        ]

    assert first_pid != second_pid
    assert first["missed"] + second["missed"] == 3
    duplicate = process_scheduled_mega_runs(
        private_key_b64=key,
        adapter=adapter,
        link_id=link.pk,
        now_utc=now,
    )
    assert duplicate["missed"] == duplicate["processed"] == 0
    periods = link.executions.order_by("effective_local_period")
    assert [event.effective_local_period for event in periods] == [
        "2026-04",
        "2026-05",
        "2026-06",
    ]
    for event in periods:
        _notice(event, "missed", now)
    assert adapter.signins == 0
    schedule.refresh_from_db()
    assert schedule.effective_local_period == "2026-07"


@pytest.mark.parametrize(
    "command", ["run_scheduled_mega_runs", "run_manual_mega_tests"]
)
def test_atomic_attention_for_stale_scheduled_claims_from_either_command(
    owner_key,
    settings,
    monkeypatch,
    command,
):
    owner, key = owner_key
    link, schedule = _scheduled_link(owner, key)
    claim = worker_service._claim_next_due_schedule(effective_now=DUE, link_id=link.pk)
    assert claim is not None
    assert not Notice.objects.exists()

    now = DUE + timedelta(minutes=15)
    adapter = _CountingAdapter()
    module = f"megalogin.activity.management.commands.{command}"
    monkeypatch.setattr(f"{module}.get_mega_provider_adapter", lambda **kwargs: adapter)
    enqueued = []

    def observe_enqueue(event):
        notice = enqueue_scheduled_notice(event)
        assert notice == _notice(event, "unconfirmed", now)
        enqueued.append(notice.pk)
        return notice

    monkeypatch.setattr(worker_service, "enqueue_scheduled_notice", observe_enqueue)
    monkeypatch.setattr(timezone, "now", lambda: now)
    settings.PROCESS_ROLE = "worker"
    settings.CREDENTIAL_PRIVATE_KEY = key
    settings.CREDENTIAL_PUBLIC_KEY = ""
    settings.CREDENTIAL_KEY_VERSION = ""

    for expected in (1, 0):
        output = StringIO()
        call_command(command, link_id=str(link.pk), stdout=output)
        summary = json.loads(output.getvalue())
        assert summary["reconciled_stale"] == expected
        assert summary["processed"] == 0

    event = link.executions.get()
    assert event.pk == claim.execution_id
    assert event.failure_code == "worker_interrupted"
    assert [Notice.objects.get(execution=event).pk] == enqueued
    schedule.refresh_from_db()
    assert not schedule.is_enabled
    assert adapter.signins == 0


@pytest.mark.parametrize("after_insert", [False, True])
def test_atomic_attention_rolls_back_result_and_schedule(
    owner_key, monkeypatch, after_insert
):
    owner, key = owner_key
    link, schedule = _scheduled_link(owner, key)
    adapter = _CountingAdapter()

    def read_from_another_connection():
        try:
            event = link.executions.get()
            current_schedule = Schedule.objects.get(pk=schedule.pk)
            return (
                event.status,
                current_schedule.effective_local_period,
                Notice.objects.count(),
            )
        finally:
            connections.close_all()

    class SimulatedWriteFailure(Exception):
        pass

    def fail_during_enqueue(event):
        assert event.status == "completed"
        assert Schedule.objects.get(pk=schedule.pk).effective_local_period == "2026-05"
        if after_insert:
            assert enqueue_scheduled_notice(event) is not None
            assert Notice.objects.filter(execution=event).count() == 1
        with ThreadPoolExecutor(max_workers=1) as pool:
            observed = pool.submit(read_from_another_connection).result(timeout=10)
        assert observed == ("running", "2026-04", 0)
        raise SimulatedWriteFailure

    with monkeypatch.context() as patch:
        patch.setattr(worker_service, "enqueue_scheduled_notice", fail_during_enqueue)
        with pytest.raises(SimulatedWriteFailure):
            process_scheduled_mega_runs(
                private_key_b64=key,
                adapter=adapter,
                link_id=link.pk,
                now_utc=DUE,
            )

    event = link.executions.get()
    assert event.status == "running"
    assert event.finished_at is None
    assert not Notice.objects.exists()
    schedule.refresh_from_db()
    assert schedule.effective_local_period == "2026-04"
    assert schedule.next_due_at == DUE

    now = DUE + timedelta(minutes=15)
    summary = process_scheduled_mega_runs(
        private_key_b64=key,
        adapter=adapter,
        link_id=link.pk,
        now_utc=now,
    )
    assert summary["reconciled_stale"] == 1
    assert summary["processed"] == 0
    assert adapter.signins == 1
    event.refresh_from_db()
    _notice(event, "unconfirmed", now)


@pytest.mark.parametrize("change", ["credentials", "claim", "unlink"])
def test_atomic_attention_respects_mid_flight_changes(owner_key, change):
    owner, key = owner_key
    link, schedule = _scheduled_link(owner, key)

    class ChangingAdapter(_CountingAdapter):
        def sign_out(self, *, session_handle):
            if change == "credentials":
                update_mega_link_credentials(
                    owner, link_id=link.pk, new_password="synthetic-rotation"
                )
            elif change == "claim":
                Execution.objects.filter(link=link).update(claim_token=uuid.uuid4())
            else:
                remove_mega_link(owner, link_id=link.pk)
            return super().sign_out(session_handle=session_handle)

    adapter = ChangingAdapter(SimulatedScenario.SIGNOUT_UNCONFIRMED)
    summary = process_scheduled_mega_runs(
        private_key_b64=key,
        adapter=adapter,
        link_id=link.pk,
        now_utc=DUE,
    )
    assert adapter.signins == 1
    if change == "credentials":
        event = link.executions.get()
        assert event.stale_credential_result
        _notice(event, "partial", DUE)
        schedule.refresh_from_db()
        assert not schedule.is_enabled
        assert schedule.last_successful_scheduled_run_at is None
    else:
        if change == "claim":
            assert summary["processed"] == 0
            assert link.executions.get().status == "running"
        else:
            assert not Execution.objects.filter(link_id=link.pk).exists()
            assert not MegaLink.objects.filter(pk=link.pk).exists()
        assert not Notice.objects.exists()


def test_atomic_attention_skips_cancelled_manual_and_verification_work(
    owner_key, monkeypatch
):
    owner, key = owner_key
    link, _ = _scheduled_link(owner, key)
    verify = _link(owner, "verification")
    request_mega_link_verification(owner, link_id=verify.pk)
    adapter = _CountingAdapter(SimulatedScenario.INVALID_CREDENTIALS)
    process_queued_verifications(
        private_key_b64=key, link_id=verify.pk, adapter=adapter
    )
    assert verify.verification_attempts.get().overall_outcome == "failed"
    assert not Notice.objects.exists()

    request_manual_mega_test(owner, link_id=link.pk)
    assert link.executions.get().status == "queued"
    assert not Notice.objects.exists()
    process_manual_mega_tests(
        private_key_b64=key, adapter=adapter, link_id=link.pk, now_utc=START
    )
    assert link.executions.get().overall_outcome == "failed"
    assert not Notice.objects.exists()

    scheduled, _ = _scheduled_link(owner, key, "cancelled")
    original = worker_service._revalidate_before_signin

    def disable_after_claim(claim):
        disable_mega_link_schedule(owner, link_id=scheduled.pk)
        return original(claim)

    monkeypatch.setattr(
        worker_service, "_revalidate_before_signin", disable_after_claim
    )
    summary = process_scheduled_mega_runs(
        private_key_b64=key,
        adapter=adapter,
        link_id=scheduled.pk,
        now_utc=DUE,
    )
    assert summary["cancelled"] == 1
    assert scheduled.executions.get().status == "cancelled"
    assert not Notice.objects.exists()
