from datetime import timedelta

import pytest
from django.utils import timezone
from test_activity_schedule_services import (
    _create_link,
    _create_owner,
    _generate_keypair_b64,
    _verify_link,
)
from test_activity_shared_migration import login
from test_backup_requests import backup_key as backup_key

from megalogin.activity.models import BackupRequest, Execution, Schedule
from megalogin.activity.services import save_mega_link_schedule
from megalogin.mega.models import MegaLink

pytestmark = pytest.mark.django_db


@pytest.fixture
def participant(client, backup_key):
    owner = _create_owner()
    public, private = _generate_keypair_b64()
    link = _verify_link(owner, _create_link(owner, public), private_b64=private)
    login(client, owner)
    return owner, link


@pytest.mark.parametrize("path", ["schedule/", "schedule/enable/", "automation/"])
def test_manual_stage_rejects_enable_posts_without_mutation(
    participant, client, settings, path
):
    owner, link = participant
    _, schedule = save_mega_link_schedule(
        owner, link_id=link.pk, preferred_day=23, time_zone="Asia/Manila"
    )
    settings.HOSTED_MANUAL_STAGE = True
    before = BackupRequest.objects.count()
    response = client.post(
        f"/mega/links/{link.pk}/{path}",
        {
            "action": "enable",
            "intent": "confirm",
            "enable_now": "on",
            "expected_revision": schedule.schedule_revision,
        },
    )
    assert response.status_code == 409
    assert b"Monthly automation is paused" in response.content
    assert b"Confirm and enable" not in response.content
    assert BackupRequest.objects.count() == before
    assert Schedule.objects.get().schedule_revision == schedule.schedule_revision
    assert not Schedule.objects.get().is_enabled
    assert MegaLink.objects.get().automation_state == link.automation_state
    assert not Execution.objects.exists()


def test_manual_stage_cannot_confirm_old_calendar_preview(
    participant, client, settings
):
    _, link = participant
    Schedule.objects.create(link=link, preferred_day=12, time_zone="UTC")
    path = "/schedule/transition/"
    confirmation = client.get(path).context["confirmation"]
    settings.HOSTED_MANUAL_STAGE = True
    assert client.post(path, {"confirmation": confirmation}).status_code == 409
    assert Schedule.objects.get().calendar_id is None


def test_manual_stage_hides_forms_and_keeps_explicit_disable(
    participant, client, settings
):
    owner, link = participant
    save_mega_link_schedule(
        owner, link_id=link.pk, preferred_day=23, time_zone="Asia/Manila", enable=True
    )
    settings.HOSTED_MANUAL_STAGE = True
    base = f"/mega/links/{link.pk}/schedule/"
    for path in (base, base + "enable/", "/schedule/transition/"):
        page = client.get(path)
        assert page.status_code == 302 and page.url == "/dashboard/"
    dashboard = client.get("/dashboard/?mega=schedule_enabled").content
    assert b"Disable schedule" in dashboard
    assert b"Edit schedule" not in dashboard
    assert b"monthly schedule enabled" not in dashboard
    assert b"scheduling is active" not in dashboard
    for content in (dashboard, client.get("/activity/").content):
        assert b"Next planned run:" not in content
        assert b"Paused" in content
    assert Schedule.objects.get().is_enabled
    assert client.post(base + "disable/").status_code == 302
    assert not Schedule.objects.get().is_enabled
    assert b"Enable schedule" not in client.get("/dashboard/").content


def test_manual_stage_reports_retained_payloads_and_failures_read_only(
    settings, client
):
    settings.HOSTED_MANUAL_STAGE = True
    owner = _create_owner()
    now = timezone.now()
    for status, data, age in [
        ("pending", b"retained", 61),
        ("retry", b"retry", 0),
        ("running", b"running", 0),
        ("failed", None, 2),
        ("verified", None, 1),
    ]:
        BackupRequest.objects.create(
            category="manual",
            source=f"private-{status}",
            requested_at=now - timedelta(days=age),
            status=status,
            payload=data,
            verified_at=now if status == "verified" else None,
        )
    for path in ("/dashboard/", "/backups/"):
        assert client.get(path).status_code == 302
    login(client, owner)
    before = list(BackupRequest.objects.order_by("pk").values())
    for path in ("/dashboard/", "/backups/"):
        page = client.get(path)
        assert "no-store" in page["Cache-Control"]
        body = page.content.decode()
        assert "Monthly automation is paused" in body
        assert "Simulated verification and manual tests remain available" in body
        assert "queued for export" in body
        assert "not independently verified" in body
        assert "3 pending encrypted backups" in body
        assert "20 bytes" in body
        assert "1 failed request" in body
        assert "Remaining database space is unknown" in body
        assert "Stop" in body and "storage" in body
        assert "private-" not in body and "local worker" not in body
    assert list(BackupRequest.objects.order_by("pk").values()) == before


def test_manual_stage_empty_queue_and_old_pending_snapshot(client, settings):
    owner = _create_owner()
    login(client, owner)
    settings.HOSTED_MANUAL_STAGE = True
    page = client.get("/dashboard/")
    assert b"0 pending encrypted backups" in page.content
    assert b"0 bytes" in page.content
    row = BackupRequest.objects.create(
        category="automatic",
        status="pending",
        source="old",
        payload=b"old",
        requested_at=timezone.now() - timedelta(days=61),
    )
    page = client.get("/backups/")
    assert b"1 pending encrypted backup" in page.content
    assert b"3 bytes" in page.content
    assert b"Pending" in page.content
    assert b"past the 60-day" in page.content
    row.refresh_from_db()
    assert row.status == "pending" and row.payload == b"old"
