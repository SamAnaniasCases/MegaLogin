"""Private WSGI listener. Start with Gunicorn's megalogin.runtime.worker_hooks."""

from typing import Any

import django
from django.apps import apps
from django.conf import settings
from django.db import connections, transaction
from django.db.models import F

from .wake import WORKER_ACK, Hop, verify_wake

if not apps.ready:
    django.setup()

from megalogin.activity.models import WorkerWake  # noqa: E402

from .drain import Supervisor  # noqa: E402

supervisor = Supervisor()


def _accept(environ: dict[str, Any]) -> int:
    if settings.PROCESS_ROLE != "worker" or not getattr(
        settings, "HOSTED_WAKES", False
    ):
        return 403
    hop = Hop.DUE if environ.get("PATH_INFO") == Hop.DUE.path else Hop.QUEUED
    if settings.HOSTED_MANUAL_STAGE and hop is Hop.DUE:
        return 403
    event = verify_wake(environ, hop)
    if not event:
        return 403
    with transaction.atomic(durable=True):
        receipt, created = WorkerWake.objects.get_or_create(
            scope=hop.name.lower(), event_id=event
        )
        if not created and receipt.completed_at is None:
            # A concurrent drain that skipped busy work needs to see this retry.
            WorkerWake.objects.filter(pk=receipt.pk, completed_at=None).update(
                generation=F("generation") + 1
            )
    return 202 if supervisor.wake() else 503


def application(environ: dict[str, Any], start_response: Any) -> list[bytes]:
    try:
        code = _accept(environ)
    except Exception:
        code = 503
    finally:
        connections.close_all()
    body = WORKER_ACK if code == 202 else b""
    statuses = {
        202: "202 Accepted",
        403: "403 Forbidden",
        503: "503 Service Unavailable",
    }
    start_response(
        statuses[code],
        [("Content-Length", str(len(body))), ("Cache-Control", "no-store")],
    )
    return [body]
