"""Empty authenticated POSTs. Only a worker receipt can acknowledge a wake."""

import hashlib
import hmac
import os
import re
import secrets
from concurrent.futures import Future
from contextlib import suppress
from enum import Enum, StrEnum
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from socket import SHUT_RDWR
from threading import BoundedSemaphore, Lock, Thread
from time import monotonic, sleep, time
from typing import Any


class WakeKind(StrEnum):
    DUE = "due"
    QUEUED = "queued"
    DRAIN = "drain"


class Hop(Enum):
    SCHEDULER = ("scheduler", "dispatcher", WakeKind.DUE)
    DUE = ("dispatcher", "worker", WakeKind.DUE)
    QUEUED = ("web", "worker", WakeKind.QUEUED)
    EXPORT_WEB = ("web", "exporter", WakeKind.DRAIN)
    EXPORT_WORKER = ("worker", "exporter", WakeKind.DRAIN)

    def __init__(self, sender: str, audience: str, kind: WakeKind):
        self.sender = sender
        self.audience = audience
        self.path = f"/v1/{kind}"
        self.key_name = f"WAKE_{self.name}_KEY"


_ID = re.compile("[0-9a-f]{32}")
_HEX = re.compile("[0-9a-f]{64}")
_EMPTY = hashlib.sha256(b"").hexdigest()
REPLAY_WINDOW = 121
CACHE_LIMIT = 1024
_FIELDS = ("Version", "Sender", "Audience", "Timestamp", "Event", "Nonce", "Signature")
_HEADERS = {"HTTP_X_WAKE_" + field.upper() for field in _FIELDS}
_OVERRIDES = {
    "HTTP_X_HTTP_METHOD_OVERRIDE",
    "HTTP_X_METHOD_OVERRIDE",
    "HTTP_X_HTTP_METHOD",
    "HTTP_X_ORIGINAL_URL",
    "HTTP_X_REWRITE_URL",
    "HTTP_TRANSFER_ENCODING",
}


def _key(hop: Hop) -> bytes:
    key = os.getenv(hop.key_name, "")
    if not _HEX.fullmatch(key) or any(
        os.getenv(other.key_name) == key for other in Hop if other != hop
    ):
        raise ValueError("Require separate wake keys.")
    return bytes.fromhex(key)


def _signature(hop: Hop, stamp: str, event: str, nonce: str) -> str:
    message = "\n".join(
        ("1", hop.sender, hop.audience, "POST", hop.path, stamp, event, nonce, _EMPTY)
    )
    return hmac.digest(_key(hop), message.encode("ascii"), "sha256").hex()


def signed_headers(hop: Hop, event_id: str) -> dict[str, str]:
    if not _ID.fullmatch(event_id):
        raise ValueError("Invalid wake event.")
    stamp = str(int(time()))
    nonce = secrets.token_hex(16)
    values = (
        "1",
        hop.sender,
        hop.audience,
        stamp,
        event_id,
        nonce,
        _signature(hop, stamp, event_id, nonce),
    )
    return {"X-Wake-" + k: v for k, v in zip(_FIELDS, values, strict=True)}


class Recent:
    """Keep each entry for the full signature window, even under pressure."""

    def __init__(self):
        self._lock = Lock()
        self._expires: dict[str, float] = {}

    def add(self, key: str) -> bool:
        with self._lock:
            now = monotonic()
            while self._expires:
                first = next(iter(self._expires))
                if self._expires[first] > now:
                    break
                del self._expires[first]
            if key in self._expires or len(self._expires) >= CACHE_LIMIT:
                return False
            self._expires[key] = now + REPLAY_WINDOW
            return True


_nonces = Recent()


def verify_wake(env: dict[str, Any], hop: Hop) -> str | None:
    """Return an authenticated event ID once per nonce. No business data crosses."""
    if (
        env.get("REQUEST_METHOD") != "POST"
        or env.get("PATH_INFO") != hop.path
        or env.get("RAW_URI", hop.path) != hop.path
        or env.get("QUERY_STRING")
        or env.get("SCRIPT_NAME")
        or env.get("CONTENT_LENGTH") != "0"
        or _OVERRIDES.intersection(env)
        or {k for k in env if k.startswith("HTTP_X_WAKE_")} != _HEADERS
        or env["HTTP_X_WAKE_VERSION"] != "1"
        or env["HTTP_X_WAKE_SENDER"] != hop.sender
        or env["HTTP_X_WAKE_AUDIENCE"] != hop.audience
    ):
        return None
    stamp = env["HTTP_X_WAKE_TIMESTAMP"]
    event = env["HTTP_X_WAKE_EVENT"]
    nonce = env["HTTP_X_WAKE_NONCE"]
    signature = env["HTTP_X_WAKE_SIGNATURE"]
    if (
        not re.fullmatch("[1-9][0-9]{9}", stamp)
        or abs(int(time()) - int(stamp)) > 60
        or not _ID.fullmatch(event)
        or not _ID.fullmatch(nonce)
        or not _HEX.fullmatch(signature)
        or not hmac.compare_digest(_signature(hop, stamp, event, nonce), signature)
        # A raw WSGI stream may block beyond Content-Length, even on an empty POST.
        or (env.get("wsgi.input_terminated") and env["wsgi.input"].read(1))
        or not _nonces.add(nonce)
    ):
        return None
    return event


TRANSIENT = {408, 429, 500, 502, 503, 504}
WORKER_ACK = b"1"
_TIMEOUT = 1.5
_slots = BoundedSemaphore(4)


def export_host() -> str:
    origin = os.getenv("WAKE_EXPORT_URL", "")
    if not re.fullmatch(
        r"https://[a-z0-9][a-z0-9-]{0,52}[a-z0-9]-exporter\.compute\."
        r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.ap-southeast-1\.aws\.neon\.tech",
        origin,
    ):
        raise ValueError("Invalid exporter destination.")
    return origin.removeprefix("https://")


def post_export(role: str) -> int:
    """One best-effort hint. The independent sweep can recover a lost hint."""
    hop = {"web": Hop.EXPORT_WEB, "worker": Hop.EXPORT_WORKER}[role]
    return _post(
        hop,
        secrets.token_hex(16),
        HTTPSConnection(export_host(), timeout=_TIMEOUT),
        _TIMEOUT,
    )


def post_worker(hop: Hop, event_id: str, *, remaining: float = 2) -> int:
    """One direct attempt. Require a complete worker receipt before accepting."""
    if hop not in (Hop.DUE, Hop.QUEUED) or os.getenv("WAKE_WORKER_URL") != (
        "http://worker.railway.internal:8000"
    ):
        raise ValueError("Invalid worker destination.")
    timeout = min(_TIMEOUT, remaining)
    return _post(
        hop,
        event_id,
        HTTPConnection("worker.railway.internal", 8000, timeout=timeout),
        timeout,
    )


def _post(hop: Hop, event_id: str, connection: HTTPConnection, timeout: float) -> int:
    headers = signed_headers(hop, event_id)
    if timeout <= 0 or not _slots.acquire(blocking=False):
        return 503
    deadline = monotonic() + timeout
    result: Future[int] = Future()

    def exchange() -> None:
        status = 503
        try:
            connection.connect()
            if monotonic() >= deadline:
                return
            connection.request("POST", hop.path, body=b"", headers=headers)
            with connection.getresponse() as response:
                # http.client tolerates EOF in headers. A mandatory byte after
                # the header terminator distinguishes a complete acknowledgement.
                if (
                    hop.audience == "worker"
                    and response.status == 202
                    and (
                        response.getheader("Content-Length") != "1"
                        or response.getheader("Transfer-Encoding") is not None
                        or response.read(1) != WORKER_ACK
                    )
                ):
                    return
                status = response.status
        except (OSError, HTTPException, ValueError):
            pass
        finally:
            with suppress(OSError):
                connection.close()
            _slots.release()
            result.set_result(status)

    # A socket timeout alone bounds neither DNS nor a trickle of header bytes.
    try:
        Thread(target=exchange, daemon=True).start()
    except RuntimeError:
        _slots.release()
        return 503
    try:
        return result.result(timeout=max(0, deadline - monotonic()))
    except TimeoutError:
        sock = connection.sock
        if sock:
            with suppress(OSError):
                sock.shutdown(SHUT_RDWR)
        return 503


def send_wake(kind: WakeKind, event_id: str) -> bool:
    """Web owns queued retries. The upstream scheduler owns due retries."""
    if kind not in (WakeKind.QUEUED, WakeKind.DUE):
        return False
    start = monotonic()
    offsets = (0, 2, 6) if kind is WakeKind.QUEUED else (0,)
    try:
        for offset in offsets:
            wait = start + offset - monotonic()
            if wait > 0:
                sleep(wait)
            remaining = start + 8 - monotonic()
            if remaining <= 0:
                break
            status = post_worker(Hop[kind.name], event_id, remaining=remaining)
            if status not in TRANSIENT:
                return status == 202
    except ValueError:
        pass
    return False
