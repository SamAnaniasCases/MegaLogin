from datetime import UTC, datetime, timedelta

import pytest
from test_activity_schedule_services import (
    _create_link,
    _create_owner,
    _generate_keypair_b64,
    _verify_link,
)

from megalogin.activity import calendar
from megalogin.activity.models import Execution, Schedule
from megalogin.mega.models import MegaLink


def login(client, owner):
    resp = client.post(
        "/login/",
        {"username": owner.user.username, "password": "SyntheticOwnerPassword!2026"},
    )
    assert resp.status_code == 302


DUE = datetime(2026, 12, 22, 17, tzinfo=UTC)


def test_shared_slot_and_opt_in_boundary():
    assert calendar.DEFAULT_SCHEDULE_LOCAL_TIME.hour == 1
    assert (
        calendar.next_shared_slot(now_utc=DUE - timedelta(seconds=1)).utc_datetime
        == DUE
    )
    assert calendar.next_shared_slot(now_utc=DUE).utc_datetime == datetime(
        2027, 1, 22, 17, tzinfo=UTC
    )
    assert calendar.shared_slot(2028, 2).utc_datetime == datetime(
        2028, 2, 22, 17, tzinfo=UTC
    )


@pytest.mark.django_db
def test_migrate_mixed_schedules_once(client, monkeypatch):
    owner = _create_owner()
    public, private = _generate_keypair_b64()
    link = _verify_link(owner, _create_link(owner, public), private_b64=private)
    link.automation_state = MegaLink.AUTOMATION_SCHEDULED
    link.save()
    old = Schedule.objects.create(
        link=link,
        preferred_day=10,
        time_zone="UTC",
        is_enabled=True,
        next_due_at=datetime(2026, 12, 10, 9, tzinfo=UTC),
        effective_local_period="2026-12",
    )
    other = Schedule.objects.create(
        link=_create_link(owner, public, email="other@example.invalid"),
        preferred_day=31,
        time_zone="Asia/Tokyo",
    )
    monkeypatch.setattr(
        "django.utils.timezone.now", lambda: datetime(2026, 12, 15, tzinfo=UTC)
    )
    login(client, owner)
    path = "/schedule/transition/"
    preview = client.get(path)
    assert preview.status_code == 200
    assert b"2027-01-23" in preview.content and b"Asia/Tokyo" in preview.content
    assert not Execution.objects.exists()
    data = {"confirmation": preview.context["confirmation"]}
    other.schedule_revision += 1
    other.save()
    assert client.post(path, data).status_code == 409
    assert not Execution.objects.exists()
    data = {"confirmation": client.get(path).context["confirmation"]}
    assert client.post(path, data).status_code == 302
    assert client.post(path, data).status_code == 302
    old.refresh_from_db()
    other.refresh_from_db()
    assert old.next_due_at == datetime(2027, 1, 22, 17, tzinfo=UTC)
    assert not other.is_enabled and not other.next_due_at
    assert Execution.objects.get().overall_outcome == "missed"


@pytest.mark.django_db
def test_owner_cannot_override_shared_date(client):
    owner = _create_owner()
    public, private = _generate_keypair_b64()
    link = _verify_link(owner, _create_link(owner, public), private_b64=private)
    login(client, owner)
    path = f"/mega/links/{link.pk}/schedule/"
    page = client.get(path)
    assert b"Asia/Manila" in page.content and b"09:00" not in page.content
    client.post(
        path,
        {
            "intent": "confirm",
            "preferred_day": 15,
            "time_zone": "UTC",
            "enable_now": "on",
        },
    )
    assert not Schedule.objects.exists()


@pytest.mark.django_db
def test_legacy_claim_in_adjacent_manila_month_and_atomic_rollback(monkeypatch):
    from megalogin.activity import transition

    owner = _create_owner()
    public, private = _generate_keypair_b64()
    link = _verify_link(owner, _create_link(owner, public), private_b64=private)
    link.automation_state = MegaLink.AUTOMATION_SCHEDULED
    link.save()
    schedule = Schedule.objects.create(
        link=link,
        preferred_day=31,
        time_zone="America/Los_Angeles",
        is_enabled=True,
        next_due_at=datetime(2026, 12, 31, 17, tzinfo=UTC),
        effective_local_period="2026-12",
    )
    instant = datetime(2026, 11, 30, 22, tzinfo=UTC)
    Execution.objects.create(
        link=link,
        kind="scheduled",
        status="completed",
        effective_local_period="2026-11",
        credential_version=1,
        schedule_revision=1,
        claimed_at=instant,
        due_at=instant,
        finished_at=instant,
        signin_outcome="confirmed",
        signout_outcome="confirmed",
        overall_outcome="successful",
    )
    now = datetime(2026, 12, 1, 12, tzinfo=UTC)
    monkeypatch.setattr("django.utils.timezone.now", lambda: now)
    rows, token = transition.preview_transition(owner, now)
    assert rows[0].first.strftime("%Y-%m") == "2027-01"

    def fail():
        raise RuntimeError("rollback")

    with monkeypatch.context() as ctx:
        ctx.setattr(transition, "changed", fail)
        with pytest.raises(RuntimeError, match="rollback"):
            transition.confirm_transition(owner, token)
    schedule.refresh_from_db()
    assert schedule.calendar_id is None and schedule.time_zone == "America/Los_Angeles"
    transition.confirm_transition(owner, token)
    schedule.refresh_from_db()
    assert schedule.effective_local_period == "2027-01"
    assert Execution.objects.count() == 1
