import re
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from django.contrib.auth import get_user_model

from megalogin.accounts.middleware import (
    SESSION_CREATED_AT_KEY,
    SESSION_LAST_ACTIVITY_KEY,
    now_epoch,
)
from megalogin.accounts.models import Owner
from megalogin.activity.models import Execution, Notice, Schedule
from megalogin.mega.models import MegaLink, MegaVerificationAttempt

NOW = datetime(2026, 12, 12, 9, tzinfo=UTC)


@pytest.fixture
def account(db, client, monkeypatch):
    monkeypatch.setattr("megalogin.activity.history.read_now", lambda: NOW)
    owner = Owner.objects.create(
        user=get_user_model().objects.create_user(username="attention")
    )
    client.force_login(owner.user)
    session = client.session
    session[SESSION_CREATED_AT_KEY] = session[SESSION_LAST_ACTIVITY_KEY] = now_epoch()
    session.save()
    a, _ = MegaLink.objects.bulk_create(
        [
            MegaLink(
                owner=owner,
                display_identifier=name,
                normalized_identifier=name,
                eligibility_confirmed_at=NOW,
                credentials_updated_at=NOW,
            )
            for name in ("first@example.test", "second@example.test")
        ]
    )
    return a


def _event(link, when, **fields):
    return Execution.objects.create(
        link=link,
        credential_version=1,
        schedule_revision=1,
        effective_local_period=when.strftime("%Y-%m"),
        due_at=when - timedelta(hours=1),
        status="completed",
        finished_at=when,
        **fields,
    )


def _capture(event, status):
    pending = status == "pending"
    Notice.objects.create(
        execution=event,
        event_kind=event.overall_outcome,
        status=status,
        attempt_count=int(not pending),
        last_attempt_at=None if pending else NOW,
        next_attempt_at=NOW if pending or status == "failed" else None,
        sent_at=NOW if status == "sent" else None,
    )


def _pages(client, link):
    dashboard = client.get("/dashboard/").content.decode()
    cards = re.findall(r'<article class="card">(.*?)</article>', dashboard, re.S)
    assert len(cards) == 2
    by_link = {}
    for card in cards:
        match = re.search(r'href="/activity/\?link=([^"]+)"', card)
        assert match
        by_link[UUID(match[1])] = card
    target = by_link.pop(link.pk)
    (clean,) = by_link.values()
    assert all(
        s not in clean
        for s in (
            "Pending capture",
            "Capture failed",
            "Capture unconfirmed",
            "Captured in simulation",
            "Confirmed by",
        )
    )
    history = client.get(f"/activity/?link={link.pk}").content.decode()
    for html in (dashboard, history):
        assert (
            "MegaLogin shows only what it observed in simulated mode (MEGA_MODE=simulated). Live MEGA remains disabled in Phase 5. These records do not prove MEGA inactivity credit or file retention."
            in html
        )
        assert "does not confirm receipt" in html
    return target, history


def test_attention_cards_with_clean_link_first_on_timestamp_tie(account, client):
    MegaLink.objects.exclude(pk=account.pk).update(
        created_at=account.created_at, id=UUID(int=1)
    )
    assert MegaLink.objects.first().pk == UUID(int=1)
    _capture(_event(account, NOW, overall_outcome="missed"), "pending")
    for html in _pages(client, account):
        assert "Pending capture" in html


@pytest.mark.parametrize("later_test", [False, True])
def test_pause_after_manual_evidence_expires(account, client, later_test):
    account.automation_state = "paused"
    account.verification_state = "verified"
    account.verified_at = NOW.replace(year=2025, month=10)
    account.verified_credential_version = 1
    account.save()
    Schedule.objects.create(link=account, preferred_day=1, time_zone="UTC")
    Execution.objects.create(
        link=account,
        kind="manual_test",
        credential_version=1,
        status="completed",
        finished_at=NOW.replace(year=2025, month=11),
        signin_outcome="confirmed",
        signout_outcome="unconfirmed",
        overall_outcome="unconfirmed",
        failure_code="signout_unconfirmed",
    )
    if later_test:
        Execution.objects.create(
            link=account,
            kind="manual_test",
            credential_version=1,
            status="completed",
            finished_at=NOW,
            signin_outcome="confirmed",
            signout_outcome="confirmed",
            overall_outcome="successful",
        )
    for html in _pages(client, account):
        assert "Paused after" not in html
        assert "The reason for this pause is unavailable." in html
        assert "Review active MEGA sessions directly before re-enabling." in html
        assert "unavailable while paused" in html
        assert ("Successful" in html) == later_test


@pytest.mark.parametrize(
    ("verification", "action"),
    [
        ("pending_verification", "Update credentials and verify the account"),
        ("authentication_required", "Sign in directly through MEGA and reverify"),
    ],
)
def test_pause_without_evidence_keeps_current_recovery_step(
    account, client, verification, action
):
    account.automation_state = "paused"
    account.verification_state = verification
    account.save()
    for html in _pages(client, account):
        assert "The reason for this pause is unavailable." in html
        assert "Paused because" not in html
        assert action in html


@pytest.mark.parametrize(
    ("status", "label"),
    [
        ("pending", "Pending capture"),
        ("failed", "Capture failed"),
        ("unconfirmed", "Capture unconfirmed"),
    ],
)
def test_attention_survives_later_success(account, client, status, label):
    _capture(_event(account, NOW.replace(month=10), overall_outcome="missed"), status)
    _capture(_event(account, NOW.replace(month=11), overall_outcome="missed"), "sent")
    _event(
        account,
        NOW,
        overall_outcome="successful",
        signin_outcome="confirmed",
        signout_outcome="confirmed",
    )
    account.automation_state = "scheduled"
    account.verification_state = "verified"
    account.verified_at = NOW
    account.verified_credential_version = 1
    account.last_confirmed_signin_at = NOW - timedelta(minutes=1)
    account.save()
    Schedule.objects.create(
        link=account,
        preferred_day=12,
        time_zone="Asia/Manila",
        is_enabled=True,
        next_due_at=NOW.replace(year=2027, month=1),
        effective_local_period="2027-01",
        last_successful_scheduled_run_at=NOW,
    )
    for html in _pages(client, account):
        assert "1 unresolved notice" in html
        assert label in html and "Missed" in html and "Successful" in html
        assert "2026-10-12 09:00 UTC" in html
        assert "Sign in directly through MEGA" in html
        assert "Sign-in: Not attempted" in html and "Sign-out: Not attempted" in html
        assert "2026-12-12 08:59 UTC" in html and "2026-12-12 09:00 UTC" in html
        assert "2027-01-12 17:00" in html and "Asia/Manila" in html
        assert f"?link={account.pk}&amp;attention=1" in html
    issues = client.get(f"/activity/?link={account.pk}&attention=1").content.decode()
    assert issues.count("<article") == 2
    assert "Captured in simulation" in issues
    assert 'datetime="2026-10-12T08:00:00+00:00">2026-10-12 08:00 UTC' in issues
    assert 'datetime="2026-10-12T09:00:00+00:00">2026-10-12 09:00 UTC' in issues


@pytest.mark.parametrize("kind", ["scheduled", "manual_test", "verification"])
@pytest.mark.parametrize("closure", ["failed", "unconfirmed", "not_attempted"])
def test_stage_evidence_and_legacy_time(account, client, kind, closure):
    fields = dict(
        signin_outcome="confirmed",
        signout_outcome=closure,
        overall_outcome="unconfirmed",
        failure_code="signout_unconfirmed",
    )
    if kind == "scheduled":
        _capture(_event(account, NOW, **fields), "sent")
        account.automation_state = "paused"
        account.save()
        Schedule.objects.create(link=account, preferred_day=1, time_zone="UTC")
    else:
        model = MegaVerificationAttempt if kind == "verification" else Execution
        if kind == "manual_test":
            fields["kind"] = kind
        model.objects.create(
            link=account,
            credential_version=1,
            status="completed",
            finished_at=NOW,
            **fields,
        )
    for html in _pages(client, account):
        assert re.search(r'<span class="badge [^"]+">Partial</span>', html)
        assert "Sign-in: Confirmed" in html
        assert "Sign-out: " + closure.replace("_", " ").capitalize() in html
        assert "session may still be open" in html
        assert (
            "Confirmed by" in html
            and "2026-12-12 09:00 UTC" in html
            and "completion time" in html
        )
        if kind == "scheduled":
            assert "Captured in simulation" in html and "unresolved notice" not in html
            assert "Paused because immediate session closure" in html
            assert "unavailable while paused" in html


@pytest.mark.parametrize(
    "code,expected",
    [
        ("account_mismatch", "Failed"),
        ("opaque_reason", "Unconfirmed"),
        ("claim_lost", "Unconfirmed"),
    ],
)
def test_no_false_confirmation(account, client, code, expected):
    _event(
        account,
        NOW,
        signin_outcome="confirmed",
        signout_outcome="failed",
        overall_outcome="failed",
        failure_code=code,
    )
    for html in _pages(client, account):
        assert code not in html and "No confirmed sign-in" in html
        assert f'">{expected}</span>' in html
        assert "No notice recorded" in html and "session may still be open" in html


def test_confirmation_survives_edit_but_excludes_stale_at_completion(account, client):
    _event(
        account,
        NOW.replace(month=10),
        signin_outcome="confirmed",
        signout_outcome="confirmed",
        overall_outcome="successful",
    )
    _event(
        account,
        NOW,
        signin_outcome="confirmed",
        signout_outcome="confirmed",
        overall_outcome="successful",
        stale_credential_result=True,
    )
    account.current_credential_version = 2
    account.save()
    for html in _pages(client, account):
        assert "2026-10-12 09:00 UTC" in html and "Confirmed by" in html
        assert "Superseded" in html


@pytest.mark.parametrize("status", ["queued", "running", "cancelled"])
def test_manual_status_does_not_change_automation(account, client, status):
    Execution.objects.create(
        link=account,
        kind="manual_test",
        credential_version=1,
        status=status,
        claim_token=uuid4() if status == "running" else None,
        claimed_at=NOW if status == "running" else None,
        finished_at=NOW if status == "cancelled" else None,
        overall_outcome="cancelled" if status == "cancelled" else "pending",
    )
    for html in _pages(client, account):
        assert "Manual test" in html or "Latest manual test" in html
        assert status.capitalize() in html
        assert "Disabled" in html and "Successful" not in html
        assert "Sign-in: Not attempted" in html and "Sign-out: Not attempted" in html
        assert "No notice recorded" not in html


@pytest.mark.parametrize(
    ("stage", "code", "expected"),
    [
        ("authentication_required", "mfa_required", "Authentication required"),
        ("rejected", "invalid_credentials", "Rejected"),
        ("unknown", "worker_interrupted", "Unknown"),
    ],
)
def test_scheduled_authentication_problems(account, client, stage, code, expected):
    interrupted = stage == "unknown"
    if stage == "authentication_required":
        account.verification_state = "authentication_required"
    account.automation_state = "paused"
    account.save()
    _event(
        account,
        NOW,
        signin_outcome=stage,
        failure_code=code,
        overall_outcome="unconfirmed" if interrupted else "failed",
    )
    for html in _pages(client, account):
        assert "Paused because" in html and "No confirmed sign-in" in html
        assert f"Sign-in: {expected}" in html and "Sign-out: Not attempted" in html
        assert ('">Unconfirmed</span>' if interrupted else '">Failed</span>') in html
        assert ("session may still be open" in html) == interrupted
