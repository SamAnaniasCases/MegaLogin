from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event

import pytest
from django.db import connections
from django.utils import timezone
from test_activity_execution_worker import (
    _create_owner,
    _generate_keypair_b64,
    _setup_scheduled_link,
)

from megalogin.activity import models, worker_service
from megalogin.mega.provider import SimulatedMegaAdapter

pytestmark = pytest.mark.django_db(transaction=True)
DUE = datetime(2026, 4, 22, 17, tzinfo=UTC)


@pytest.fixture
def pair():
    public, key = _generate_keypair_b64()
    owner = _create_owner()
    links = [
        _setup_scheduled_link(
            owner,
            public,
            key,
            preferred_day=23,
            time_zone="Asia/Manila",
            email=f"link{i}@example.invalid",
        )[0]
        for i in range(2)
    ]
    return key, links


def run(key, now=DUE, **kwargs):
    return worker_service.process_scheduled_mega_runs(
        private_key_b64=key, now_utc=now, **kwargs
    )


def test_peak_one_across_workers_and_links(pair):
    key, links = pair
    started, release = Event(), Event()

    class Holding(SimulatedMegaAdapter):
        def sign_in(self, **kwargs):
            started.set()
            release.wait(15)
            return super().sign_in(**kwargs)

    def first():
        try:
            return run(key, adapter=Holding())
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(first)
        try:
            assert started.wait(8)
            assert run(key)["processed"] == 0
            assert models.Execution.objects.count() == 1
        finally:
            release.set()
        assert future.result()["processed"] == 2
    assert models.MonthlyBatch.objects.get().completed_at
    assert run(key)["processed"] == 0
    assert models.Execution.objects.count() == len(links)


def test_midnight_before_second_claim(pair, monkeypatch):
    key, _ = pair
    now = DUE

    class Slow(SimulatedMegaAdapter):
        def sign_out(self, **kwargs):
            nonlocal now
            now = datetime(2026, 4, 23, 16, tzinfo=UTC)
            return super().sign_out(**kwargs)

    monkeypatch.setattr(timezone, "now", lambda: now)
    summary = run(key, None, adapter=Slow())
    assert (summary["processed"], summary["missed"]) == (1, 1)
    assert sorted(
        models.Execution.objects.values_list("overall_outcome", flat=True)
    ) == ["missed", "successful"]


def test_scoped_pass_cannot_finalize(pair):
    key, links = pair
    assert run(key, DUE - timedelta(seconds=1))["processed"] == 0
    assert run(key, link_id=links[0].pk)["processed"] == 1
    assert models.MonthlyBatch.objects.get().completed_at is None
    assert run(key, DUE + timedelta(days=1))["missed"] == 1
    assert models.MonthlyBatch.objects.get().completed_at
    assert sorted(models.BatchItem.objects.values_list("disposition", flat=True)) == [
        "missed",
        "successful",
    ]


def test_crash_before_and_after_result(pair, monkeypatch):
    key, _ = pair

    def interrupt(*args, **kwargs):
        raise RuntimeError("synthetic interruption")

    with monkeypatch.context() as ctx:
        ctx.setattr(worker_service, "_persist_scheduled_result", interrupt)
        with pytest.raises(RuntimeError, match="interruption"):
            run(key)
    assert run(key)["processed"] == 0
    assert run(key, DUE + timedelta(minutes=16))["processed"] == 1
    assert (
        models.Execution.objects.filter(failure_code="worker_interrupted").count() == 1
    )
    assert run(key, DUE + timedelta(minutes=17))["processed"] == 0
    assert models.MonthlyBatch.objects.get().completed_at
