import base64
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from io import StringIO
from queue import Queue
from time import monotonic, sleep
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, connections, transaction
from nacl.public import PrivateKey

from megalogin.accounts.models import Owner
from megalogin.activity import history
from megalogin.activity.management.commands.prune_activity_history import _prune_batch
from megalogin.activity.models import Execution, Notice, Schedule
from megalogin.activity.notice_delivery import CLAIM_TIMEOUT, deliver_due_notices
from megalogin.activity.services import (
    latest_executions_by_link_id,
    latest_scheduled_executions_by_link_id,
    request_manual_mega_test,
)
from megalogin.activity.worker_service import (
    process_manual_mega_tests,
    process_scheduled_mega_runs,
)
from megalogin.mega.models import MegaCredential, MegaLink, MegaVerificationAttempt
from megalogin.mega.services import (
    MegaLinkNotFoundError,
    create_mega_link,
    list_owner_mega_links_for_dashboard,
    remove_mega_link,
    request_mega_link_verification,
)
from megalogin.mega.worker_service import process_queued_verifications

pytestmark = pytest.mark.django_db(transaction=True)
NOW = datetime(2028, 2, 29, 14, 1, tzinfo=UTC)
CUTOFF = datetime(2027, 2, 28, 14, 1, tzinfo=UTC)
EXPIRED = CUTOFF - timedelta(microseconds=1)


@pytest.fixture
def owner(settings, monkeypatch):
    settings.PROCESS_ROLE = "worker"
    settings.CREDENTIAL_PRIVATE_KEY = base64.b64encode(
        bytes(PrivateKey.generate())
    ).decode()
    monkeypatch.setattr(history, "read_now", lambda: NOW)
    return Owner.objects.create(
        user=get_user_model().objects.create_user(username="retention")
    )


def _link(owner, name):
    return create_mega_link(
        owner,
        account_identifier=f"{name}@example.test",
        password=uuid4().hex,
        eligibility_confirmed=True,
    )


def _miss(link, period, finished=EXPIRED):
    event = Execution.objects.create(
        link=link,
        kind="scheduled",
        credential_version=1,
        schedule_revision=1,
        due_at=finished,
        effective_local_period=period,
        status="completed",
        overall_outcome="missed",
        finished_at=finished,
    )
    return Notice.objects.create(
        execution=event, event_kind="missed", next_attempt_at=finished
    )


def _prune(now=NOW):
    out = StringIO()
    call_command("prune_activity_history", now=now.isoformat(), stdout=out)
    return json.loads(out.getvalue())


def _page(owner, link):
    return history.activity_page(
        owner, link_id=link.pk, kind=None, attention=False, cursor=None, now_utc=NOW
    )


def test_history_window_and_unlink(owner, settings):
    paused = _link(owner, "paused")
    removed = _link(owner, "removed")
    other = _link(owner, "other")
    MegaLink.objects.filter(pk=paused.pk).update(
        automation_state="paused", last_confirmed_signin_at=EXPIRED
    )
    Schedule.objects.create(
        link=paused,
        time_zone="Pacific/Kiritimati",
        preferred_day=1,
        last_successful_scheduled_run_at=EXPIRED,
    )
    guarded = _miss(paused, "2028-03")
    expired = _miss(paused, "2027-01")
    old_attempt = MegaVerificationAttempt.objects.create(
        link=paused, credential_version=1, status="cancelled", finished_at=EXPIRED
    )
    old_manual = Execution.objects.create(
        link=paused,
        kind="manual_test",
        credential_version=1,
        status="completed",
        finished_at=EXPIRED,
    )
    exact = _miss(other, "2027-02", CUTOFF)
    _miss(removed, "2028-02", NOW)
    request_mega_link_verification(owner, link_id=removed.pk)
    assert history.history_cutoff(NOW) == CUTOFF
    assert (
        history.history_cutoff(NOW.astimezone(ZoneInfo("Pacific/Kiritimati"))) == CUTOFF
    )
    assert not _page(owner, paused).entries
    assert _page(owner, other).entries[0].observed_at == CUTOFF
    assert not latest_scheduled_executions_by_link_id([paused.pk])
    assert latest_executions_by_link_id([paused.pk]) == ({}, {})
    assert (
        next(
            attempt
            for link, attempt, _ in list_owner_mega_links_for_dashboard(owner)
            if link == paused
        )
        is None
    )
    assert deliver_due_notices(now_utc=NOW, link_id=paused.pk)["processed"] == 0
    assert deliver_due_notices(now_utc=NOW, link_id=other.pk)["captured"] == 1
    assert _prune()["pruned"] == 3
    assert not MegaVerificationAttempt.objects.filter(pk=old_attempt.pk).exists()
    assert not Execution.objects.filter(
        pk__in=[expired.execution_id, old_manual.pk]
    ).exists()
    assert not Notice.objects.filter(pk=expired.pk).exists()
    assert Execution.objects.filter(pk=guarded.execution_id).exists()
    current = _page(owner, paused).summaries[0]
    assert current.link.automation_state == "paused"
    assert (
        current.link.last_confirmed_signin_at
        == current.schedule.last_successful_scheduled_run_at
        == EXPIRED
    )
    remove_mega_link(owner, link_id=removed.pk)
    for model in (MegaCredential, Execution, MegaVerificationAttempt):
        assert not model.objects.filter(link_id=removed.pk).exists()
    assert list(Notice.objects.values_list("pk", flat=True).order_by("pk")) == sorted(
        [exact.pk, guarded.pk]
    )
    with pytest.raises(MegaLink.DoesNotExist):
        _page(owner, removed)
    for request in [request_mega_link_verification, request_manual_mega_test]:
        with pytest.raises(MegaLinkNotFoundError):
            request(owner, link_id=removed.pk)
    for process in [
        process_queued_verifications,
        process_manual_mega_tests,
        process_scheduled_mega_runs,
    ]:
        assert (
            process(
                private_key_b64=settings.CREDENTIAL_PRIVATE_KEY, link_id=removed.pk
            )["processed"]
            == 0
        )
    assert deliver_due_notices(now_utc=NOW, link_id=removed.pk)["processed"] == 0
    relinked = _link(owner, "removed")
    assert relinked.pk != removed.pk and not _page(owner, relinked).entries
    assert _page(owner, other).entries[0].notice_status == "sent"


def test_unlink_waits_for_pruning_before_deleting_notices(owner, caplog):
    link = _link(owner, "pruning")
    notice = _miss(link, "2027-01")
    retained = _miss(link, "2028-02", NOW)
    pid = Queue()

    def unlink():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                pid.put(cursor.fetchone()[0])
            remove_mega_link(owner, link_id=link.pk)
        finally:
            connections.close_all()

    caplog.set_level("INFO", logger="megalogin.mega.security")
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic(), connection.cursor() as cursor:
            # Pause after acquiring the same execution lock as the pruning batch.
            Execution.objects.select_for_update().get(pk=notice.execution_id)
            removal = pool.submit(unlink)
            unlink_pid = pid.get(timeout=10)
            deadline = monotonic() + 10
            while True:
                cursor.execute(
                    "SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))",
                    [unlink_pid],
                )
                if cursor.fetchone()[0]:
                    break
                assert monotonic() < deadline, "Unlink never waited for pruning"
                sleep(0.01)
            # Unlink must not already hold the child notice lock.
            assert _prune_batch(NOW, CUTOFF) == 1
        removal.result(timeout=10)

    assert "had_active_execution=false" in caplog.text
    assert not MegaLink.objects.filter(pk=link.pk).exists()
    assert not Execution.objects.filter(pk=notice.execution_id).exists()
    assert not Notice.objects.filter(pk=notice.pk).exists()
    assert not Notice.objects.filter(pk=retained.pk).exists()


def test_prune_reconciles_before_expiry_and_skips_active_work(owner):
    link = _link(owner, "claimed")
    notice = _miss(link, "2027-01")
    Notice.objects.filter(pk=notice.pk).update(
        claim_token=uuid4(),
        claimed_at=NOW,
        attempt_count=1,
        last_attempt_at=NOW,
        next_attempt_at=None,
    )
    running = Execution.objects.create(
        link=link,
        kind="manual_test",
        credential_version=1,
        status="running",
        claimed_at=EXPIRED,
        claim_token=uuid4(),
    )
    queued = MegaVerificationAttempt.objects.create(link=link, credential_version=1)
    MegaVerificationAttempt.objects.filter(pk=queued.pk).update(requested_at=EXPIRED)
    assert _prune()["pruned"] == 0
    assert Notice.objects.filter(pk=notice.pk, status="pending").exists()
    assert _prune(NOW + CLAIM_TIMEOUT) == {"reconciled_stale": 1, "pruned": 1}
    assert not Notice.objects.filter(pk=notice.pk).exists()
    assert [(e.id, e.observed_at, e.badge) for e in _page(owner, link).entries] == [
        (queued.pk, EXPIRED + timedelta(seconds=900), "Expired"),
        (running.pk, EXPIRED, "Running"),
    ]
    assert MegaVerificationAttempt.objects.get(pk=queued.pk).status == "queued"
    assert Execution.objects.get(pk=running.pk).status == "running"


def test_active_work_remains_visible_across_simulated_clocks(owner):
    scheduled = _link(owner, "scheduled")
    manual = _link(owner, "manual")
    verifying = _link(owner, "verifying")
    _miss(scheduled, "2028-02", NOW)
    active = Execution.objects.create(
        link=scheduled,
        kind="scheduled",
        credential_version=1,
        schedule_revision=1,
        due_at=EXPIRED,
        effective_local_period="2028-03",
        status="running",
        claimed_at=EXPIRED,
        claim_token=uuid4(),
    )
    completed = Execution.objects.create(
        link=manual,
        kind="manual_test",
        credential_version=1,
        status="completed",
        finished_at=NOW,
    )
    queued = Execution.objects.create(
        link=manual, kind="manual_test", credential_version=1
    )
    Execution.objects.filter(pk=queued.pk).update(created_at=EXPIRED)
    verified = MegaVerificationAttempt.objects.create(
        link=verifying, credential_version=1, status="completed", finished_at=NOW
    )
    attempt = MegaVerificationAttempt.objects.create(
        link=verifying, credential_version=1
    )
    MegaVerificationAttempt.objects.filter(pk=attempt.pk).update(requested_at=EXPIRED)
    ids = [scheduled.pk, manual.pk, verifying.pk]
    runs, tests = latest_executions_by_link_id(ids)
    assert (
        runs[scheduled.pk]
        == latest_scheduled_executions_by_link_id(ids)[scheduled.pk]
        == active
    )
    assert tests[manual.pk] == completed
    assert (verifying, verified, None) in list_owner_mega_links_for_dashboard(owner)
    for link, request in [(manual, queued), (verifying, attempt)]:
        entries = _page(owner, link).entries
        assert [e.observed_at for e in entries] == [
            NOW,
            EXPIRED + timedelta(seconds=900),
        ]
        assert entries[1].id == request.pk and entries[1].badge == "Expired"
        request.refresh_from_db()
        assert request.status == "queued"

    future = NOW + timedelta(days=1)
    fresh = NOW - timedelta(seconds=899)
    Execution.objects.filter(pk=completed.pk).update(finished_at=future)
    MegaVerificationAttempt.objects.filter(pk=verified.pk).update(finished_at=future)
    Execution.objects.filter(pk=queued.pk).update(created_at=fresh)
    MegaVerificationAttempt.objects.filter(pk=attempt.pk).update(requested_at=fresh)
    runs, tests = latest_executions_by_link_id(ids)
    assert runs[scheduled.pk] == active
    assert tests[manual.pk] == queued
    assert (verifying, attempt, None) in list_owner_mega_links_for_dashboard(owner)
    for link in (manual, verifying):
        assert [e.observed_at for e in _page(owner, link).entries] == [future, fresh]


def test_prune_repeated_bounded_passes(owner, settings):
    link = _link(owner, "batch")
    MegaVerificationAttempt.objects.bulk_create(
        [
            MegaVerificationAttempt(
                link=link, credential_version=1, status="completed", finished_at=EXPIRED
            )
            for _ in range(101)
        ]
    )
    _miss(link, "2027-01")
    assert [_prune()["pruned"] for _ in range(3)] == [100, 2, 0]
    assert not Notice.objects.exists()
    settings.PROCESS_ROLE = "web"
    with pytest.raises(CommandError):
        _prune()
