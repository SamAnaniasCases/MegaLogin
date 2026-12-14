import base64
import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from io import StringIO
from pathlib import Path

import pytest
from django.contrib.auth import get_user_model
from django.core.checks import run_checks
from django.core.management import CommandError, call_command
from django.db import connection
from django.test import override_settings
from django.utils import timezone
from nacl.public import PrivateKey
from psycopg.pq import TransactionStatus

from megalogin.accounts.models import Owner
from megalogin.activity import notice_delivery as delivery
from megalogin.activity import worker_service
from megalogin.activity.models import Notice
from megalogin.activity.services import save_mega_link_schedule
from megalogin.mega.provider import SimulatedMegaAdapter
from megalogin.mega.services import create_mega_link, request_mega_link_verification
from megalogin.mega.worker_service import process_queued_verifications

pytestmark = pytest.mark.django_db(transaction=True)
DUE = datetime(2026, 4, 22, 17, tzinfo=UTC)
NOW = DUE + timedelta(days=1)
COMMAND = "deliver_owner_notices"


@pytest.fixture
def link(settings):
    key = PrivateKey.generate()
    settings.CREDENTIAL_PUBLIC_KEY = base64.b64encode(bytes(key.public_key)).decode()
    settings.CREDENTIAL_KEY_VERSION = "kv-1"
    private = base64.b64encode(bytes(key)).decode()
    owner = Owner.objects.create(
        user=get_user_model().objects.create_user(username="owner-notices")
    )
    link = create_mega_link(
        owner,
        account_identifier="notice@example.test",
        password="synthetic-password",
        eligibility_confirmed=True,
    )
    request_mega_link_verification(owner, link_id=link.pk)
    process_queued_verifications(private_key_b64=private, link_id=link.pk)
    save_mega_link_schedule(
        owner,
        link_id=link.pk,
        preferred_day=15,
        time_zone="UTC",
        enable=True,
        now_utc=DUE.replace(day=1),
    )
    settings.PROCESS_ROLE = "worker"
    settings.CREDENTIAL_PRIVATE_KEY = private
    settings.CREDENTIAL_PUBLIC_KEY = ""
    settings.CREDENTIAL_KEY_VERSION = ""
    return link


@pytest.fixture
def pending(link, settings):
    worker_service.process_scheduled_mega_runs(
        private_key_b64=settings.CREDENTIAL_PRIVATE_KEY, now_utc=NOW
    )
    return Notice.objects.get(execution__link=link)


def _command(name, *args):
    output = StringIO()
    call_command(name, *args, skip_checks=True, stdout=output)
    return json.loads(output.getvalue())


def test_worker_guards(pending, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Operation reached an adapter")

    for target in (
        "socket.socket.connect",
        "smtplib.SMTP",
        "django.core.mail.send_mail",
        "django.core.mail.EmailMessage.send",
        "urllib.request.urlopen",
    ):
        monkeypatch.setattr(target, forbidden)
    monkeypatch.setattr(SimulatedMegaAdapter, "sign_in", forbidden)
    monkeypatch.setattr(delivery.SimulatedNoticeAdapter, "capture", forbidden)
    for role in ("web", "worker"):
        for bad in ("", "smtp"):
            with override_settings(PROCESS_ROLE=role, NOTICE_MODE=bad):
                assert "megalogin.activity.E001" in {error.id for error in run_checks()}
    for invalid in (
        {"PROCESS_ROLE": "web"},
        {"PROCESS_ROLE": "other"},
        {"CREDENTIAL_PRIVATE_KEY": ""},
        {"CREDENTIAL_PRIVATE_KEY": "bad"},
        {"NOTICE_MODE": ""},
        {"NOTICE_MODE": "smtp"},
        {"MEGA_MODE": "live"},
        {"MEGA_LIVE_ENABLED": True},
        {"MEGA_SCHEDULING_ENABLED": True},
    ):
        with override_settings(**invalid):
            with pytest.raises(ValueError):
                delivery.SimulatedNoticeAdapter()
            with pytest.raises(ValueError):
                delivery.deliver_due_notices(now_utc=NOW)
            for command in (COMMAND, "run_scheduled_mega_runs"):
                with pytest.raises(CommandError):
                    _command(command, f"--now={NOW.isoformat()}")

    for options in (
        {"limit": 0},
        {"limit": 26},
        {"limit": True},
        {"limit": 1.0},
        {"link_id": "bad"},
        {"now_utc": NOW.replace(tzinfo=None)},
        {"scenario": "live"},
    ):
        with pytest.raises(ValueError):
            delivery.deliver_due_notices(**({"now_utc": NOW} | options))
    for arg in (
        "--limit=0",
        "--limit=26",
        "--now=2026-04-16",
        "--now=bad",
        "--link-id=bad",
        "--scenario=live",
    ):
        with pytest.raises(CommandError):
            _command(COMMAND, arg)
    pending.refresh_from_db()
    assert pending.attempt_count == 0 and pending.claim_token is None
    with override_settings(NOTICE_MODE="smtp"):
        monkeypatch.setattr(delivery, "SimulatedNoticeAdapter", forbidden)
        with pytest.raises(ValueError):
            delivery.deliver_due_notices(now_utc=NOW)


def test_scheduled_capture_once_without_repeat_authentication(
    link, monkeypatch, caplog
):
    calls = []
    signins = []
    sign_in = SimulatedMegaAdapter.sign_in

    def sign_in_once(self, **kwargs):
        signins.append(True)
        return sign_in(self, **kwargs)

    def lose_result(self, message):
        if (
            connection.in_atomic_block
            or connection.connection.info.transaction_status != TransactionStatus.IDLE
        ):
            pytest.fail("Capture held a transaction")
        calls.append(message)
        raise TimeoutError("private adapter failure")

    monkeypatch.setattr(SimulatedMegaAdapter, "sign_in", sign_in_once)
    monkeypatch.setattr(delivery.SimulatedNoticeAdapter, "capture", lose_result)
    for count in (1, 0):
        result = _command(
            "run_scheduled_mega_runs",
            f"--link-id={link.pk}",
            "--scenario=signout_unconfirmed",
            f"--now={DUE.isoformat()}",
        )
        assert set(result) == {
            "processed",
            "cancelled",
            "reconciled_stale",
            "missed",
            "outcomes",
        }
        assert result["processed"] == count
        assert "private adapter failure" not in json.dumps(result) + caplog.text
    assert len(signins) == len(calls) == 1
    notice = Notice.objects.get()
    assert notice.status == "unconfirmed" and notice.last_attempt_at == DUE
    assert notice.execution.overall_outcome == "unconfirmed"
    body = calls[0].body
    assert "Partial" in body and "Sign-in confirmed. Sign-out unconfirmed." in body
    assert "active sessions" in body and "before resuming" in body
    assert link.display_identifier not in body
    assert _command(COMMAND, f"--now={NOW.isoformat()}")["processed"] == 0


def test_manual_reconciliation_waits_for_standalone_pass(link, monkeypatch):
    assert worker_service._claim_next_due_schedule(effective_now=DUE, link_id=link.pk)
    monkeypatch.setattr(timezone, "now", lambda: NOW)
    _command("run_manual_mega_tests", f"--link-id={link.pk}")
    assert Notice.objects.get().status == "pending"
    assert _command(COMMAND, "--scenario=rejected")["failed"] == 1
    assert (
        _command(COMMAND, "--scenario=uncertain", "--now=2026-04-24T01:05:00+08:00")[
            "unconfirmed"
        ]
        == 1
    )
    assert Notice.objects.get().status == "unconfirmed"


def test_standalone_persistence_across_worker_processes(pending, settings):
    env = os.environ.copy()
    for key in ("NOTICE_MODE", "CREDENTIAL_PUBLIC_KEY", "CREDENTIAL_KEY_VERSION"):
        env.pop(key, None)
    env["DJANGO_SETTINGS_MODULE"] = "megalogin.config.worker"
    env["CREDENTIAL_PRIVATE_KEY"] = settings.CREDENTIAL_PRIVATE_KEY
    database = connection.settings_dict["NAME"]
    for expected in (1, 0):
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys; sys.path.insert(0, 'src'); import django; django.setup(); "
                "from django.conf import settings; "
                f"settings.DATABASES['default']['NAME'] = {database!r}; "
                "from django.core.management import call_command; "
                f"call_command('{COMMAND}', '--link-id={pending.execution.link_id}', "
                f"'--limit=1', '--now={NOW.isoformat()}', skip_checks=False)",
            ],
            env=env,
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 0 and not result.stderr
        summary = json.loads(result.stdout)
        assert summary == {
            "processed": expected,
            "captured": expected,
            "failed": 0,
            "unconfirmed": 0,
            "reconciled_stale": 0,
        }
    pending.refresh_from_db()
    assert pending.status == "sent" and pending.attempt_count == 1
