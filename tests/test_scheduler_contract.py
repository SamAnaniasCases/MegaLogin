"""Synthetic Neon deliveries through the dispatcher and a disposable worker DB."""

import hashlib
import json
import os
import subprocess
import threading
from datetime import UTC, datetime, timedelta
from uuid import uuid4
from wsgiref.simple_server import WSGIRequestHandler, make_server
from zoneinfo import ZoneInfo

import pytest
from django.utils import timezone
from test_activity_execution_worker import (
    _create_owner,
    _generate_keypair_b64,
    _setup_scheduled_link,
)
from test_dispatcher import worker as worker
from test_worker_wake import post

from megalogin.activity.models import BackupRequest, Execution, MonthlyBatch, WorkerWake
from megalogin.runtime import dispatcher, wake

pytestmark = pytest.mark.django_db(transaction=True)
DUE = datetime(2026, 12, 22, 17, tzinfo=UTC)
CUTOFF = datetime(2026, 12, 23, 16, tzinfo=UTC)
MANILA = ZoneInfo("Asia/Manila")

# Keep the production URL fixed. Only this test transport substitutes loopback.
NODE = r"""
import {readFileSync} from 'node:fs';
import {scheduler} from './scheduler/index.ts';
const {port, env, deliveries, now, loseFirst} = JSON.parse(readFileSync(0, 'utf8'));
let attempts = 0;
const handler = scheduler(env, {
  wall: () => now,
  monotonic: () => performance.now(),
  sleep: ms => new Promise(resolve => setTimeout(resolve, ms)),
  async send(req) {
    if (req.url !== 'https://synthetic-dispatcher.up.railway.app/v1/due') throw Error();
    const response = await fetch('http://127.0.0.1:' + port + '/v1/due', req);
    if (++attempts === 1 && loseFirst) {
      await response.body.cancel();
      throw Error();
    }
    return response;
  }
});
for (const data of deliveries) {
  const response = await handler.fetch(new Request('https://function.invalid/schedule', {
    method:'POST', headers:{'content-type':'application/json',
      'X-Neon-Trigger-Invocation-Id':data.invocation_id},
    body:JSON.stringify(data)
  }));
  if (response.status !== 202 || await response.text()) process.exit(1);
}
"""


class QuietHandler(WSGIRequestHandler):
    def log_message(self, *args):
        pass


def deliver(now, names, *, lose_first=False):
    ids = {name: f"trigger-{uuid4()}" for name in ("monthly", "reconcile", "missed")}
    times = {
        "monthly": DUE,
        "reconcile": DUE + timedelta(minutes=20),
        "missed": CUTOFF + timedelta(minutes=5),
    }
    envelopes = {
        name: {
            "version": 1,
            "invocation_id": uuid4().hex,
            "trigger": {"id": identifier, "name": name, "type": "schedule"},
            "data": {"scheduled_at": times[name].strftime("%Y-%m-%dT%H:%M:%SZ")},
            "previous_attempts": [],
            "previous_attempts_omitted": 0,
        }
        for name, identifier in ids.items()
    }
    received = []

    def dispatch(environ, start_response):
        received.append(
            (environ.get("HTTP_X_WAKE_EVENT"), environ.get("HTTP_X_WAKE_NONCE"))
        )
        return dispatcher.application(environ, start_response)

    with make_server("127.0.0.1", 0, dispatch, handler_class=QuietHandler) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        try:
            result = subprocess.run(
                ["node", "--input-type=module", "-e", NODE],
                cwd="infra/neon",
                capture_output=True,
                text=True,
                timeout=15,
                input=json.dumps(
                    {
                        "port": server.server_port,
                        "now": now.timestamp() * 1000,
                        "loseFirst": lose_first,
                        "deliveries": [envelopes[name] for name in names],
                        "env": {
                            "APP_DB_ENDPOINT_SHA256": hashlib.sha256(
                                b"ep-local"
                            ).hexdigest(),
                            "WAKE_SCHEDULER_KEY": os.environ["WAKE_SCHEDULER_KEY"],
                            "WAKE_DISPATCHER_URL": "https://synthetic-dispatcher.up.railway.app",
                            **{
                                name.upper() + "_TRIGGER_ID": identifier
                                for name, identifier in ids.items()
                            },
                        },
                    }
                ),
            )
        finally:
            server.shutdown()
            thread.join()
    assert result.returncode == 0
    assert not result.stdout and not result.stderr
    assert len(received) == len(names) + int(lose_first)
    assert len(set(nonce for _, nonce in received)) == len(received)
    assert len(set(event for event, _ in received)) == len(set(names))


@pytest.mark.parametrize(
    ("now", "names", "lost"),
    [
        (DUE, ["monthly", "monthly"], True),
        (DUE + timedelta(minutes=20), ["reconcile", "monthly", "monthly"], False),
        (CUTOFF, ["monthly"], False),
        (CUTOFF + timedelta(minutes=5), ["missed", "monthly", "reconcile"], False),
        (CUTOFF + timedelta(minutes=5), ["missed"], False),
    ],
)
def test_worker_calendar_controls_delivery(
    worker, monkeypatch, settings, now, names, lost
):
    from megalogin.runtime import drain
    from megalogin.runtime.worker import supervisor

    assert DUE.astimezone(MANILA).isoformat() == "2026-12-23T01:00:00+08:00"
    assert CUTOFF.astimezone(MANILA).isoformat() == "2026-12-24T00:00:00+08:00"
    public, key = _generate_keypair_b64()
    settings.PROCESS_ROLE = "worker"
    settings.CREDENTIAL_PRIVATE_KEY = key
    _, schedule = _setup_scheduled_link(
        _create_owner(),
        public,
        key,
        email="calendar@example.invalid",
        save_now_utc=DUE - timedelta(days=3),
    )
    settings.HOSTED_WAKES = True
    # A new deployment for each independent clock scenario, one cache within it.
    monkeypatch.setattr(dispatcher, "_accepted", {})
    monkeypatch.setattr(wake, "time", now.timestamp)
    monkeypatch.setattr(timezone, "now", lambda: now)
    monkeypatch.setattr(supervisor, "wake", lambda: True)
    deliver(now, names, lose_first=lost)
    calls, _ = worker
    assert len(calls) == len(set(names))
    # Replay the captured private hop through the actual receipt and drain.
    for path, headers in calls:
        assert path == "/v1/due"
        assert post(wake.Hop.DUE, headers["X-Wake-Event"], headers=headers) == 202
        drain.drain_wakes()
    assert WorkerWake.objects.filter(completed_at__isnull=False).count() == len(
        set(names)
    )
    execution = Execution.objects.get()
    assert execution.effective_local_period == "2026-12"
    schedule.refresh_from_db()
    assert schedule.next_due_at == datetime(2027, 1, 22, 17, tzinfo=UTC)
    backups = BackupRequest.objects.filter(category="monthly")
    if now >= CUTOFF:
        assert execution.overall_outcome == Execution.OUTCOME_MISSED
        assert execution.signin_outcome == Execution.SIGNIN_NOT_ATTEMPTED
        assert not MonthlyBatch.objects.exists()
        assert not backups.exists()
    else:
        assert execution.overall_outcome == Execution.OUTCOME_SUCCESSFUL
        assert MonthlyBatch.objects.get().completed_at
        assert backups.get().source == "2026-12"
