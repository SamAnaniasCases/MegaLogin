import base64
import logging
import re
from datetime import UTC, datetime
from io import StringIO
from uuid import uuid4

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection
from django.test import override_settings
from nacl.public import PrivateKey

from megalogin.accounts.middleware import (
    SESSION_CREATED_AT_KEY,
    SESSION_LAST_ACTIVITY_KEY,
    now_epoch,
)
from megalogin.accounts.models import Owner
from megalogin.activity.models import Execution, Notice
from megalogin.activity.notice_delivery import SimulatedNoticeAdapter
from megalogin.mega.models import MegaCredential, MegaVerificationAttempt
from megalogin.mega.services import create_mega_link


@pytest.mark.django_db(transaction=True)
def test_notice_canaries(client, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    now = datetime(2026, 12, 12, 9, tzinfo=UTC)
    monkeypatch.setattr("megalogin.activity.history.read_now", lambda: now)
    owner = Owner.objects.create(
        user=get_user_model().objects.create_user(username="private")
    )
    private = PrivateKey.generate()
    key = base64.b64encode(bytes(private)).decode()
    public = base64.b64encode(bytes(private.public_key)).decode()
    address = f"{uuid4().hex}@example.test"
    password, handle, challenge, raw, thrown = [uuid4().hex for _ in range(5)]
    with override_settings(CREDENTIAL_PUBLIC_KEY=public, CREDENTIAL_KEY_VERSION="kv-1"):
        link = create_mega_link(
            owner,
            account_identifier=address,
            password=password,
            eligibility_confirmed=True,
        )
    encrypted = bytes(MegaCredential.objects.get(link=link).ciphertext)
    canaries = [
        key,
        public,
        password,
        handle,
        challenge,
        raw,
        thrown,
        encrypted.hex(),
        base64.b64encode(encrypted).decode(),
        repr(encrypted),
    ]
    event = Execution.objects.create(
        link=link,
        credential_version=1,
        schedule_revision=1,
        due_at=now,
        effective_local_period="2026-12",
        status="completed",
        finished_at=now,
        overall_outcome="unconfirmed",
        failure_code=f"<b>{raw}</b>",
    )
    Notice.objects.create(
        execution=event, event_kind="unconfirmed", next_attempt_at=now
    )
    # Exercise escaped owner-only labels and unknown state codes independently.
    link.display_identifier = f"<i>{address}</i>"
    link.automation_state = handle[:20]
    link.verification_state = challenge
    link.save(
        update_fields=["display_identifier", "automation_state", "verification_state"]
    )
    canaries.extend([link.display_identifier, link.automation_state])
    streams = StringIO()
    payloads = []

    def capture(self, message):
        payloads.append(message.body)
        raise RuntimeError(" ".join((address, handle, challenge, thrown)))

    def inspect(execute, sql, params, many, context):
        if "ciphertext" in sql.lower():
            pytest.fail("Unexpected credential access")
        return execute(sql, params, many, context)

    def check(text, *, label_allowed=False):
        if any(value in text for value in canaries) or (
            not label_allowed and address in text
        ):
            pytest.fail("Private material escaped the expected boundary", pytrace=False)

    monkeypatch.setattr(SimulatedNoticeAdapter, "capture", capture)
    with connection.execute_wrapper(inspect):
        with override_settings(
            PROCESS_ROLE="worker",
            CREDENTIAL_PRIVATE_KEY=key,
            CREDENTIAL_PUBLIC_KEY="",
            CREDENTIAL_KEY_VERSION="",
        ):
            call_command(
                "deliver_owner_notices",
                now=now.isoformat(),
                stdout=streams,
                stderr=streams,
            )
        assert len(payloads) == 1
        assert Notice.objects.get().status == "unconfirmed"
        check(str(payloads))
        check(streams.getvalue())
        anonymous = client.get("/activity/")
        check(str(anonymous.headers) + anonymous.content.decode())
        client.force_login(owner.user)
        session = client.session
        session[SESSION_CREATED_AT_KEY] = session[SESSION_LAST_ACTIVITY_KEY] = (
            now_epoch()
        )
        session.save()
        for path, status in (
            ("/dashboard/", 200),
            ("/activity/", 200),
            ("/activity/?kind=" + raw, 400),
            ("/activity/?link=" + handle, 404),
        ):
            response = client.get(path)
            assert response.status_code == status
            body = response.content.decode()
            check(body, label_allowed=status == 200)
            if status == 200 and f"&lt;i&gt;{address}&lt;/i&gt;" not in body:
                pytest.fail("Missing escaped private display label", pytrace=False)
            check(str(response.headers))
            check(str(re.findall(r'(?:href|action)="([^"]+)"', body)))
    # The deliberately injected failure code is the input to the display allowlist.
    for table in (Notice, Execution, MegaVerificationAttempt):
        for row in table.objects.values():
            if table is Execution:
                row.pop("failure_code")
            check(str(row))
    check(caplog.text)
