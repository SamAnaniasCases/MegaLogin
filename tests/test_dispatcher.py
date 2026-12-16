"""Only synthetic wake traffic, with a loopback substitute for the private worker."""

import hashlib
import hmac
import io
import json
import os
import secrets
import subprocess
import sys
import threading
import time
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from wsgiref.simple_server import WSGIRequestHandler, make_server

import pytest


def signature(key, sender, audience, path, timestamp, event, nonce):
    message = "\n".join(
        [
            "1",
            sender,
            audience,
            "POST",
            path,
            timestamp,
            event,
            nonce,
            hashlib.sha256(b"").hexdigest(),
        ]
    )
    return hmac.digest(bytes.fromhex(key), message.encode(), "sha256").hex()


def request(event, offset=0, nonce=None):
    stamp = str(int(time.time()) + offset)
    nonce = nonce or secrets.token_hex(16)
    return {
        "REQUEST_METHOD": "POST",
        "PATH_INFO": "/v1/due",
        "RAW_URI": "/v1/due",
        "QUERY_STRING": "",
        "CONTENT_LENGTH": "0",
        "wsgi.input": io.BytesIO(),
        "wsgi.input_terminated": True,
        "HTTP_X_WAKE_VERSION": "1",
        "HTTP_X_WAKE_SENDER": "scheduler",
        "HTTP_X_WAKE_AUDIENCE": "dispatcher",
        "HTTP_X_WAKE_TIMESTAMP": stamp,
        "HTTP_X_WAKE_EVENT": event,
        "HTTP_X_WAKE_NONCE": nonce,
        "HTTP_X_WAKE_SIGNATURE": signature(
            os.environ["WAKE_SCHEDULER_KEY"],
            "scheduler",
            "dispatcher",
            "/v1/due",
            stamp,
            event,
            nonce,
        ),
    }


def invoke(env):
    from megalogin.runtime.dispatcher import application

    statuses = []
    body = application(env, lambda status, headers: statuses.append(status))
    assert b"".join(body) == b""
    return int(statuses[0].split()[0])


@pytest.fixture
def worker(monkeypatch):
    calls = []
    responses: list[int | str | bytes | threading.Event | None] = []

    class Worker(BaseHTTPRequestHandler):
        def do_POST(self):
            calls.append((self.path, self.headers))
            status = responses.pop(0) if responses else 202
            if isinstance(status, threading.Event):
                status.wait(2)
                status = 202
            if isinstance(status, bytes):
                self.wfile.write(b"HTTP/1.1 202 Accepted\r\n" + status)
                return
            if status == "slow":
                for _ in range(10):
                    try:
                        self.wfile.write(b"H")
                    except OSError:
                        break
                    time.sleep(0.05)
                return
            if not isinstance(status, int):
                return
            self.send_response_only(status)
            self.send_header("Location", "/redirect")
            body = b"1" if status == 202 else b""
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    for name in list(os.environ):
        if name not in {"PATH", "SYSTEMROOT", "TEMP", "TMP", "HOME"}:
            monkeypatch.delenv(name)
    for name in ("WAKE_SCHEDULER_KEY", "WAKE_DUE_KEY"):
        monkeypatch.setenv(name, secrets.token_hex(32))
    monkeypatch.setenv("WAKE_WORKER_URL", "http://worker.railway.internal:8000")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    with ThreadingHTTPServer(("127.0.0.1", 0), Worker) as server:
        connect = HTTPConnection.connect

        def local(connection):
            if connection.host == "127.0.0.1":
                return connect(connection)
            assert (connection.host, connection.port) == (
                "worker.railway.internal",
                8000,
            )
            connection.host, connection.port = "127.0.0.1", server.server_port
            connect(connection)

        monkeypatch.setattr(HTTPConnection, "connect", local)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        try:
            yield calls, responses
        finally:
            server.shutdown()
            thread.join()


def test_only_signed_due_can_forward(worker):
    calls, _ = worker
    event = secrets.token_hex(16)
    for change in (
        {"REQUEST_METHOD": "GET"},
        {"PATH_INFO": "/v1/queued"},
        {"RAW_URI": "/v1/%64ue"},
        {"QUERY_STRING": "link=1"},
        {"HTTP_X_HTTP_METHOD_OVERRIDE": "POST"},
        {"HTTP_X_ORIGINAL_URL": "/"},
        {"HTTP_X_WAKE_URL": "ignored"},
        {"CONTENT_LENGTH": "1"},
        {"wsgi.input": io.BytesIO(b"x")},
        {"HTTP_TRANSFER_ENCODING": "chunked"},
        {"HTTP_X_WAKE_VERSION": "2"},
        {"HTTP_X_WAKE_SENDER": "web"},
        {"HTTP_X_WAKE_AUDIENCE": "worker"},
        {"HTTP_X_WAKE_TIMESTAMP": "1,1"},
        {"HTTP_X_WAKE_SIGNATURE": ""},
        {"HTTP_X_WAKE_SIGNATURE": "é" * 64},
        {"HTTP_X_WAKE_EVENT": secrets.token_hex(16)},
        {"HTTP_X_WAKE_NONCE": ""},
    ):
        assert invoke(request(event) | change) == 403
    for offset in (-62, 62):
        assert invoke(request(event, offset)) == 403
    assert not calls

    incoming = request(event)
    assert invoke(incoming) == 202
    assert invoke(incoming) == 403
    assert (
        invoke(request(secrets.token_hex(16), nonce=incoming["HTTP_X_WAKE_NONCE"]))
        == 403
    )
    assert invoke(request(event)) == 202
    [(path, headers)] = calls
    assert path == "/v1/due"
    assert headers["Content-Length"] == "0"
    assert headers["X-Wake-Event"] == event
    assert headers["X-Wake-Nonce"] != incoming["HTTP_X_WAKE_NONCE"]
    assert headers["X-Wake-Signature"] == signature(
        os.environ["WAKE_DUE_KEY"],
        "dispatcher",
        "worker",
        path,
        headers["X-Wake-Timestamp"],
        event,
        headers["X-Wake-Nonce"],
    )


def test_dispatcher_rejects_hosted_stage(worker, monkeypatch):
    calls, _ = worker
    for stage in ("manual", "", "full"):
        monkeypatch.setenv("HOSTED_STAGE", stage)
        assert invoke(request(secrets.token_hex(16))) == 403
    assert not calls


def test_cold_wake_and_lost_ack(worker):
    calls, responses = worker
    event = secrets.token_hex(16)
    responses.extend([None, 202])
    # Model M5's scheduler. The first public attempt hits a cold edge before WSGI.
    start = time.monotonic()
    deadline = start + 8
    public, offsets, statuses = [], [], []
    for offset in (0, 2, 6):
        time.sleep(max(0, start + offset - time.monotonic()))
        sent = time.monotonic()
        if sent >= deadline:
            break
        offsets.append(sent - start)
        public.append(request(event))
        status = 502 if len(public) == 1 else invoke(public[-1])
        assert time.monotonic() <= min(deadline, sent + 2)
        statuses.append(status)
        if status not in (502, 503):
            break
    assert offsets == pytest.approx([0, 2, 6], abs=0.5)
    assert statuses == [502, 503, 202]
    assert len(calls) == 2
    assert {env["HTTP_X_WAKE_EVENT"] for env in public} == {event}
    assert {headers["X-Wake-Event"] for _, headers in calls} == {event}
    nonces = {env["HTTP_X_WAKE_NONCE"] for env in public}
    nonces.update(headers["X-Wake-Nonce"] for _, headers in calls)
    assert len(nonces) == 5


@pytest.mark.parametrize(
    "partial",
    [
        b"Content-Length: 0\r\n",
        b"Content-Length: 1\r\n",
        b"Content-Length: 1\r\n\r\n",
        b"Content-Length: 1\r\n\r\n0",
    ],
)
def test_incomplete_ack_does_not_prevent_retry(worker, partial):
    calls, responses = worker
    event = secrets.token_hex(16)
    responses.extend([partial, 202])
    assert invoke(request(event)) == 503
    assert invoke(request(event)) == 202
    assert len(calls) == 2


def test_no_credentials_or_django_needed_for_boot():
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; from megalogin.runtime.dispatcher import application; assert 'django' not in sys.modules",
        ],
        env={"PYTHONPATH": "src", "SYSTEMROOT": os.getenv("SYSTEMROOT", "")},
        capture_output=True,
        timeout=10,
    )
    assert result.returncode == 0
    assert not result.stdout and not result.stderr


def test_node_vector_and_skew_boundaries(worker, monkeypatch):
    from megalogin.runtime import wake

    now = 1800000000
    monkeypatch.setattr(wake, "time", lambda: now)
    monkeypatch.setattr(time, "time", lambda: now)
    for skew in (-61, -60, 60, 61):
        env = request(secrets.token_hex(16), skew)
        vector = [
            os.environ["WAKE_SCHEDULER_KEY"],
            env["HTTP_X_WAKE_TIMESTAMP"],
            env["HTTP_X_WAKE_EVENT"],
            env["HTTP_X_WAKE_NONCE"],
        ]
        script = r"""
          const [key, stamp, event, nonce] = JSON.parse(require('fs').readFileSync(0));
          const {createHmac, createHash} = require('node:crypto');
          const message = ['1','scheduler','dispatcher','POST','/v1/due',stamp,event,nonce,
                           createHash('sha256').digest('hex')].join('\n');
          process.stdout.write(createHmac('sha256',Buffer.from(key,'hex')).update(message).digest('hex'));
        """
        signed = subprocess.run(
            ["node", "-e", script],
            input=json.dumps(vector),
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
        env["HTTP_X_WAKE_SIGNATURE"] = signed.stdout
        assert invoke(env) == (202 if abs(skew) == 60 else 403)
    calls, _ = worker
    assert len(calls) == 2


def test_destination_and_role_keys_fail_closed(worker, monkeypatch):
    calls, _ = worker
    for change in (
        {"WAKE_WORKER_URL": "http://worker.railway.internal:8000@external.invalid"},
        {"WAKE_WORKER_URL": "http://127.0.0.1:8000"},
        {"WAKE_DUE_KEY": os.environ["WAKE_SCHEDULER_KEY"]},
        {"WAKE_DUE_KEY": "short"},
        {"WAKE_DUE_KEY": ""},
        *(
            {name: secrets.token_hex(32)}
            for name in (
                "DATABASE_URL",
                "POSTGRES_PASSWORD",
                "S3_SECRET",
                "AWS_ACCESS_KEY_ID",
                "CREDENTIAL_PUBLIC_KEY",
                "DJANGO_SECRET_KEY",
                "MEGA_PASSWORD",
                "WAKE_QUEUED_KEY",
            )
        ),
    ):
        with monkeypatch.context() as patch:
            for key, value in change.items():
                patch.setenv(key, value)
            assert invoke(request(secrets.token_hex(16))) != 202
    assert not calls


def test_no_nested_retry_or_redirect(worker, monkeypatch, capsys, caplog):
    calls, responses = worker
    responses.extend([307, 401, 200, 503, b""])
    for count, status in enumerate((403, 403, 403, 503, 503), 1):
        assert invoke(request(secrets.token_hex(16))) == status
        assert len(calls) == count

    def refuse(connection):
        raise ConnectionRefusedError(os.environ["WAKE_DUE_KEY"])

    monkeypatch.setattr(HTTPConnection, "connect", refuse)
    assert invoke(request(secrets.token_hex(16))) == 503
    assert not caplog.text
    assert capsys.readouterr() == ("", "")


def test_slow_header_cannot_extend_deadline(worker, monkeypatch):
    from megalogin.runtime import wake

    calls, responses = worker
    monkeypatch.setattr(wake, "_TIMEOUT", 0.15, raising=False)
    responses.append("slow")
    start = time.monotonic()
    assert invoke(request(secrets.token_hex(16))) == 503
    assert time.monotonic() - start < 0.4
    assert len(calls) == 1


def test_web_retries_and_private_scope(worker, monkeypatch):
    from megalogin.runtime import wake

    calls, responses = worker
    monkeypatch.setenv("WAKE_QUEUED_KEY", secrets.token_hex(32))
    now = 0.0
    waits = []

    def wait(seconds):
        nonlocal now
        now += seconds
        waits.append(now)

    monkeypatch.setattr(wake, "monotonic", lambda: now)
    monkeypatch.setattr(wake, "sleep", wait, raising=False)
    event = secrets.token_hex(16)
    responses.extend([502, None, 202, 307, 503, 503, 503])
    assert wake.send_wake(wake.WakeKind.QUEUED, event)
    assert waits == [2, 6]
    assert len({h["X-Wake-Nonce"] for _, h in calls}) == 3
    for path, headers in calls:
        assert path == "/v1/queued"
        assert headers["X-Wake-Event"] == event
        assert headers["X-Wake-Signature"] == signature(
            os.environ["WAKE_QUEUED_KEY"],
            "web",
            "worker",
            path,
            headers["X-Wake-Timestamp"],
            event,
            headers["X-Wake-Nonce"],
        )
    assert not wake.send_wake(wake.WakeKind.QUEUED, event)
    assert len(calls) == 4
    assert not wake.send_wake(wake.WakeKind.QUEUED, event)
    assert len(calls) == 7
    monkeypatch.setattr(wake, "sleep", lambda seconds: wait(10))
    responses.extend([502, 202])
    assert not wake.send_wake(wake.WakeKind.QUEUED, event)
    assert len(calls) == 8


def test_real_empty_wsgi_request(worker):
    from megalogin.runtime.dispatcher import application
    from megalogin.runtime.wake import Hop, signed_headers

    class Quiet(WSGIRequestHandler):
        def log_message(self, *args):
            pass

    with make_server("127.0.0.1", 0, application, handler_class=Quiet) as server:
        thread = threading.Thread(target=server.handle_request)
        thread.start()
        client = HTTPConnection("127.0.0.1", server.server_port, timeout=1)
        try:
            headers = signed_headers(Hop.SCHEDULER, secrets.token_hex(16))
            client.request("POST", "/v1/due", body=b"", headers=headers)
            with client.getresponse() as response:
                assert response.status == 202
        finally:
            client.close()
            thread.join(timeout=2)


def test_inflight_is_not_acceptance(worker):
    calls, responses = worker
    event = secrets.token_hex(16)
    gate = threading.Event()
    responses.append(gate)
    first = []
    thread = threading.Thread(target=lambda: first.append(invoke(request(event))))
    thread.start()
    try:
        for _ in range(100):
            if calls:
                break
            time.sleep(0.005)
        assert len(calls) == 1
        assert invoke(request(event)) == 503
    finally:
        gate.set()
        thread.join()
    assert first == [202]
    assert invoke(request(event)) == 202
    assert len(calls) == 1
