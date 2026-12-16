"""One finite drain per signal. Database receipts survive process loss."""

from collections.abc import Callable
from datetime import timedelta
from threading import Lock, Thread
from time import monotonic

from django.conf import settings
from django.db import connection, connections
from django.utils import timezone

from megalogin.activity.batches import SCHEDULED_LOCK, has_unfinished_work
from megalogin.activity.locks import advisory_turn
from megalogin.activity.models import Execution, WorkerWake
from megalogin.activity.notice_delivery import (
    deliver_due_notices,
    require_notice_worker,
)
from megalogin.activity.worker_service import (
    process_manual_mega_tests,
    process_scheduled_mega_runs,
    reconcile_stale_executions,
)
from megalogin.mega.models import MegaVerificationAttempt
from megalogin.mega.worker_service import (
    process_queued_verifications,
    reconcile_stale_verifications,
)

from .wake import WakeKind

DRAIN_LOCK = 472304
DRAIN_SECONDS = 120
RETAIN = timedelta(days=4)


class _Stopped(Exception):
    pass


def _queued(check: Callable[[], None]) -> bool:
    key = settings.CREDENTIAL_PRIVATE_KEY
    process_manual_mega_tests(private_key_b64=key, before_claim=check)
    check()
    process_queued_verifications(private_key_b64=key, before_claim=check)
    return not (
        Execution.objects.filter(
            kind=Execution.KIND_MANUAL_TEST,
            status__in=[Execution.STATUS_QUEUED, Execution.STATUS_RUNNING],
        ).exists()
        or MegaVerificationAttempt.objects.filter(
            status__in=[
                MegaVerificationAttempt.STATUS_QUEUED,
                MegaVerificationAttempt.STATUS_RUNNING,
            ]
        ).exists()
    )


def _due(check: Callable[[], None]) -> bool:
    # Reentrant on the same session. A CLI lock miss also returns zero processed.
    with advisory_turn(SCHEDULED_LOCK) as acquired:
        if not acquired:
            return False
        process_scheduled_mega_runs(
            private_key_b64=settings.CREDENTIAL_PRIVATE_KEY, before_claim=check
        )
        check()
        deliver_due_notices(now_utc=timezone.now(), before_claim=check)
        return not has_unfinished_work(timezone.now())


def _running() -> bool:
    return True


def drain_wakes(*, running: Callable[[], bool] = _running) -> None:
    deadline = monotonic() + DRAIN_SECONDS
    pending = WorkerWake.objects.filter(completed_at=None)
    if settings.HOSTED_MANUAL_STAGE:
        # Exclude due receipts from both the initial snapshot and the retry check.
        pending = pending.filter(scope=WakeKind.QUEUED)
    try:
        require_notice_worker()
        while running() and monotonic() < deadline:
            with advisory_turn(DRAIN_LOCK) as acquired:
                if not acquired:
                    return
                session = connection.connection

                def check() -> None:
                    if not running() or monotonic() >= deadline:
                        raise _Stopped
                    if connection.connection is not session:
                        raise RuntimeError("Worker lost its database session.")

                WorkerWake.objects.filter(
                    completed_at__lt=timezone.now() - RETAIN
                ).delete()
                snapshot = set(pending.values_list("pk", "scope", "generation"))
                if snapshot:
                    reconcile_stale_executions()
                    reconcile_stale_verifications()
                # Process owner submissions first so the monthly eligibility check
                # sees any completed requests that previously blocked a link.
                for kind, process in ((WakeKind.QUEUED, _queued), (WakeKind.DUE, _due)):
                    ids = [pk for pk, scope, _ in snapshot if scope == kind]
                    if ids:
                        check()
                        if process(check):
                            check()
                            pending.filter(pk__in=ids).update(
                                completed_at=timezone.now()
                            )
            # A second process can commit just before unlock, then lose the try-lock.
            # A new event or a retry of the same pending event changes the snapshot.
            # Check *after* unlock. Do not spin on unchanged busy receipts.
            current = pending.values_list("pk", "scope", "generation")
            if snapshot.issuperset(current):
                return
    except _Stopped:
        return
    finally:
        connections.close_all()


class Supervisor:
    """Coalesce signals while busy. Make the idle transition under the same mutex."""

    def __init__(self, running: Callable[[], bool] = _running):
        self._running = running
        self._lock = Lock()
        self._again = False
        self._thread: Thread | None = None

    def wake(self) -> bool:
        with self._lock:
            if not self._running():
                return False
            if self._thread is None:
                thread = Thread(target=self._run, daemon=True)
                thread.start()
                self._thread = thread
            else:
                self._again = True
            return True

    def _run(self) -> None:
        while True:
            try:
                drain_wakes(running=self._running)
            except Exception:
                # Diagnostics could contain sensitive database or adapter details.
                # Leave incomplete receipts for another signal or process startup.
                pass
            with self._lock:
                if not self._again or not self._running():
                    self._thread = None
                    return
                self._again = False

    def join(self, seconds: float) -> None:
        with self._lock:
            thread = self._thread
        if thread is not None:
            thread.join(timeout=seconds)
