import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from django.contrib.auth import get_user_model
from django.db import connection, connections, transaction
from nacl.public import PrivateKey
from psycopg.pq import TransactionStatus

from megalogin.accounts.models import Owner
from megalogin.activity import notice_delivery as delivery
from megalogin.activity.models import Execution, Notice
from megalogin.mega.models import MegaLink
from megalogin.mega.services import remove_mega_link

pytestmark = pytest.mark.django_db(transaction=True)
NOW = datetime(2026, 4, 16, 9, tzinfo=UTC)
TICK = timedelta(microseconds=1)


@pytest.fixture
def owner(settings):
    settings.PROCESS_ROLE = "worker"
    settings.CREDENTIAL_PRIVATE_KEY = base64.b64encode(
        bytes(PrivateKey.generate())
    ).decode()
    return Owner.objects.create(
        user=get_user_model().objects.create_user(username="notice-owner")
    )


def _miss(owner, name="first", *, due=NOW):
    link = MegaLink.objects.create(
        owner=owner,
        display_identifier=f"{name}@example.test",
        normalized_identifier=f"{name}@example.test",
        eligibility_confirmed_at=NOW,
        credentials_updated_at=NOW,
    )
    event = Execution.objects.create(
        link=link,
        kind="scheduled",
        effective_local_period="2026-04",
        due_at=NOW - timedelta(days=1),
        credential_version=1,
        schedule_revision=1,
        status="completed",
        overall_outcome="missed",
        failure_code="scheduled_day_elapsed",
        finished_at=due,
    )
    return Notice.objects.create(
        execution=event, event_kind="missed", next_attempt_at=due
    )


@pytest.fixture(autouse=True)
def local_only(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected external operation during local capture")

    for target in (
        "socket.socket.connect",
        "smtplib.SMTP",
        "urllib.request.urlopen",
        "django.core.mail.send_mail",
        "django.core.mail.EmailMessage.send",
        "megalogin.mega.provider.SimulatedMegaAdapter.sign_in",
        "megalogin.mega.provider.SimulatedMegaAdapter.sign_out",
        "megalogin.mega.provider.get_mega_provider_adapter",
    ):
        monkeypatch.setattr(target, forbidden)
    capture = delivery.SimulatedNoticeAdapter.capture

    def checked_capture(self, message):
        if (
            connection.in_atomic_block
            or connection.connection.info.transaction_status != TransactionStatus.IDLE
        ):
            pytest.fail("Capture held a transaction")
        return capture(self, message)

    monkeypatch.setattr(delivery.SimulatedNoticeAdapter, "capture", checked_capture)


def test_capture_boundary(owner, monkeypatch):
    notice = _miss(owner)
    start = Barrier(2)
    calls = []
    capture = delivery.SimulatedNoticeAdapter.capture

    def record(self, message):
        calls.append(message)
        return capture(self, message)

    monkeypatch.setattr(delivery.SimulatedNoticeAdapter, "capture", record)

    def worker():
        try:
            connection.ensure_connection()
            pid = connection.connection.info.backend_pid
            start.wait(timeout=10)
            return pid, delivery.deliver_due_notices(now_utc=NOW)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(worker) for _ in range(2)]
        (pid_a, a), (pid_b, b) = [result.result(timeout=15) for result in results]
    assert pid_a != pid_b
    assert a["captured"] + b["captured"] == len(calls) == 1
    notice.refresh_from_db()
    assert notice.status == "sent" and notice.sent_at == NOW
    assert notice.claim_token is notice.claimed_at is notice.next_attempt_at is None
    assert delivery.deliver_due_notices(now_utc=NOW)["processed"] == 0
    assert len(calls) == 1
    body = calls[0].body
    assert (
        "The scheduled day passed without a sign-in. Sign in directly through MEGA now."
        in body
    )
    assert "2026-04" in body and "2026-04-16T09:00:00+00:00" in body
    assert "Missed" in body and "simulat" in body.lower()
    assert body.endswith("https://mega.nz/login")
    assert "@" not in body and str(notice.execution.link_id) not in body


@pytest.mark.parametrize("before", [True, False])
def test_capture_boundary_unlink(owner, monkeypatch, before):
    notice = _miss(owner)
    link_id = notice.execution.link_id
    calls = []
    capture = delivery.SimulatedNoticeAdapter.capture

    def unlink():
        try:
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '2s'")
                remove_mega_link(owner, link_id=link_id)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:

        def record(self, message):
            calls.append(message)
            if not before:
                pool.submit(unlink).result(timeout=5)
            return capture(self, message)

        original = delivery._claim_next

        def claim(**kwargs):
            row = original(**kwargs)
            if row and before:
                pool.submit(unlink).result(timeout=5)
            return row

        monkeypatch.setattr(delivery, "_claim_next", claim)
        monkeypatch.setattr(delivery.SimulatedNoticeAdapter, "capture", record)
        assert delivery.deliver_due_notices(now_utc=NOW)["captured"] == 0
    assert len(calls) == (0 if before else 1)
    assert not Notice.objects.exists()
    assert delivery.deliver_due_notices(now_utc=NOW)["processed"] == 0


def test_delivery_recovery(owner):
    notice = _miss(owner)
    other = _miss(owner, "other")
    link_id = notice.execution.link_id
    for attempt, minute, retry in [(1, 0, 5), (2, 5, 35), (3, 35, None)]:
        now = NOW + timedelta(minutes=minute)
        assert (
            delivery.deliver_due_notices(now_utc=now - TICK, link_id=link_id)[
                "processed"
            ]
            == 0
        )
        summary = delivery.deliver_due_notices(
            now_utc=now, link_id=link_id, scenario="rejected"
        )
        assert summary["failed"] == summary["processed"] == 1
        notice.refresh_from_db()
        assert notice.status == "failed" and notice.attempt_count == attempt
        assert notice.last_attempt_at == now
        assert notice.claimed_at is notice.claim_token is notice.sent_at is None
        assert notice.next_attempt_at == (
            NOW + timedelta(minutes=retry) if retry else None
        )
    other.refresh_from_db()
    assert other.attempt_count == 0
    assert (
        delivery.deliver_due_notices(now_utc=NOW + timedelta(days=1))["captured"] == 1
    )
    other.refresh_from_db()
    assert other.status == "sent"
    notice.refresh_from_db()
    assert notice.status == "failed"


@pytest.mark.parametrize("after_capture", [False, True])
def test_delivery_recovery_crash_and_late_finalizer(owner, monkeypatch, after_capture):
    notice = _miss(owner)
    calls = []
    capture = delivery.SimulatedNoticeAdapter.capture

    class Crash(BaseException):
        pass

    def crash(self, message):
        if after_capture:
            calls.append(capture(self, message))
        raise Crash

    monkeypatch.setattr(delivery.SimulatedNoticeAdapter, "capture", crash)
    with pytest.raises(Crash):
        delivery.deliver_due_notices(now_utc=NOW)
    notice.refresh_from_db()
    assert notice.attempt_count == 1 and notice.claim_token
    assert notice.last_attempt_at == notice.claimed_at == NOW
    deadline = NOW + timedelta(minutes=15)
    assert (
        delivery.deliver_due_notices(now_utc=deadline - TICK)["reconciled_stale"] == 0
    )
    assert delivery.deliver_due_notices(now_utc=deadline)["reconciled_stale"] == 1
    assert not delivery._finalize(notice, delivery.CaptureResult.CAPTURED, deadline)
    notice.refresh_from_db()
    assert notice.status == "unconfirmed"
    assert notice.claim_token is notice.claimed_at is notice.sent_at is None
    assert delivery.deliver_due_notices(now_utc=deadline)["processed"] == 0
    assert len(calls) == int(after_capture)


def test_delivery_recovery_wrong_token(owner, monkeypatch):
    notice = _miss(owner)
    replacement = uuid4()
    capture = delivery.SimulatedNoticeAdapter.capture

    def replace_token(self, message):
        Notice.objects.filter(pk=notice.pk).update(claim_token=replacement)
        return capture(self, message)

    monkeypatch.setattr(delivery.SimulatedNoticeAdapter, "capture", replace_token)
    assert delivery.deliver_due_notices(now_utc=NOW)["captured"] == 0
    notice.refresh_from_db()
    assert notice.claim_token == replacement and notice.status == "pending"


def test_delivery_recovery_rollback_and_ambient_transaction(owner, monkeypatch):
    notice = _miss(owner)
    with transaction.atomic(), pytest.raises(RuntimeError):
        delivery.deliver_due_notices(now_utc=NOW)
    with monkeypatch.context() as patch:
        save = Notice.save

        def fail(self, **kwargs):
            save(self, **kwargs)
            assert self.claim_token is not None
            raise RuntimeError("test rollback")

        patch.setattr(Notice, "save", fail)
        patch.setattr(
            delivery.SimulatedNoticeAdapter,
            "capture",
            lambda *args: pytest.fail("Uncommitted capture"),
        )
        with pytest.raises(RuntimeError, match="test rollback"):
            delivery.deliver_due_notices(now_utc=NOW)
    notice.refresh_from_db()
    assert notice.attempt_count == 0 and notice.next_attempt_at == NOW
    assert delivery.deliver_due_notices(now_utc=NOW)["captured"] == 1


def test_delivery_recovery_skips_locked_oldest_and_limits_stale_claims(owner):
    oldest = _miss(owner, due=NOW - TICK)
    later = _miss(owner, "later")

    def run():
        try:
            return delivery.deliver_due_notices(now_utc=NOW, limit=1)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool, transaction.atomic():
        Notice.objects.select_for_update().get(pk=oldest.pk)
        assert pool.submit(run).result(timeout=5)["captured"] == 1
    later.refresh_from_db()
    assert later.status == "sent"
    _miss(owner, "third")
    for _ in range(2):
        assert delivery._claim_next(now_utc=NOW, link_id=None)
    deadline = NOW + timedelta(minutes=15)
    for remaining in (1, 0):
        result = delivery.deliver_due_notices(now_utc=deadline, limit=1)
        assert result["reconciled_stale"] == 1 and result["processed"] == 0
        assert Notice.objects.filter(status="pending").count() == remaining


def test_delivery_recovery_bounded_oldest_first(owner):
    rows = [_miss(owner, str(index)) for index in range(26)]
    oldest = _miss(owner, "oldest", due=NOW - TICK)
    assert delivery.deliver_due_notices(now_utc=NOW, limit=1)["captured"] == 1
    oldest.refresh_from_db()
    assert oldest.status == "sent"
    assert (
        delivery.deliver_due_notices(now_utc=NOW, scenario="uncertain")["unconfirmed"]
        == 25
    )
    assert Notice.objects.get(status="pending").pk == max(row.pk for row in rows)
    assert delivery.deliver_due_notices(now_utc=NOW)["captured"] == 1
