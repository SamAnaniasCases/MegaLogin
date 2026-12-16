"""The attended website can pause monthly work but cannot advance it."""

from datetime import UTC, datetime, timedelta

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings
from django.utils import timezone
from test_activity_execution_worker import (
    _create_link,
    _create_owner,
    _generate_keypair_b64,
    _setup_scheduled_link,
)
from test_activity_shared_migration import login

from megalogin.activity import batches, services, worker_service
from megalogin.activity.models import BackupRequest, Execution, MonthlyBatch, Schedule
from megalogin.activity.services import ScheduleEnablementBlockedError
from megalogin.activity.transition import confirm_transition, preview_transition
from megalogin.mega.models import MegaLink
from megalogin.mega.services import (
    AutomationUnavailableError,
    VerificationAlreadyInProgressError,
    request_mega_link_verification,
    set_mega_automation_enabled,
)
from megalogin.mega.worker_service import process_queued_verifications

pytestmark = pytest.mark.django_db(transaction=True)
DUE = datetime(2026, 4, 22, 17, tzinfo=UTC)


@pytest.fixture
def scheduled(settings):
    public, key = _generate_keypair_b64()
    owner = _create_owner()
    link, schedule = _setup_scheduled_link(
        owner, public, key, email="monthly@example.invalid"
    )
    assert schedule.next_due_at == DUE
    settings.HOSTED_MANUAL_STAGE = True
    return owner, link, key


def test_preview_blocks_eligible_link_and_owner_can_still_pause(scheduled):
    owner, link, _ = scheduled
    preview = services.preview_mega_link_schedule(
        owner, link_id=link.pk, preferred_day=23, time_zone="Asia/Manila"
    )
    assert not preview.can_enable
    assert "paused" in preview.enable_blocked_reason
    set_mega_automation_enabled(owner, link_id=link.pk, enabled=False)
    link.refresh_from_db()
    assert link.automation_state == MegaLink.AUTOMATION_DISABLED
    assert not link.schedule.is_enabled
    assert link.schedule.next_due_at is None


@pytest.mark.parametrize("path", ["save", "desired", "enable", "account"])
def test_cannot_reactivate_paused_schedule(scheduled, path):
    owner, link, _ = scheduled
    services.disable_mega_link_schedule(owner, link_id=link.pk)
    previous = Schedule.objects.values().get()
    snapshots = BackupRequest.objects.count()
    error = (
        AutomationUnavailableError
        if path == "account"
        else ScheduleEnablementBlockedError
    )
    with pytest.raises(error, match="paused"):
        if path == "account":
            set_mega_automation_enabled(owner, link_id=link.pk, enabled=True)
        elif path == "enable":
            services.enable_mega_link_schedule(owner, link_id=link.pk)
        else:
            services.save_mega_link_schedule(
                owner,
                link_id=link.pk,
                preferred_day=23,
                time_zone="Asia/Manila",
                enable=path == "save",
                desired_enabled=True if path == "desired" else None,
            )
    link.refresh_from_db()
    assert link.automation_state == MegaLink.AUTOMATION_DISABLED
    assert Schedule.objects.values().get() == previous
    assert BackupRequest.objects.count() == snapshots


def test_legacy_conversion_cannot_activate_scheduled_work(scheduled, monkeypatch):
    owner, link, _ = scheduled
    Schedule.objects.update(calendar=None)
    now = DUE - timedelta(days=1)
    monkeypatch.setattr(timezone, "now", lambda: now)
    _, token = preview_transition(owner, now)
    with pytest.raises(ScheduleEnablementBlockedError):
        confirm_transition(owner, token)
    assert Schedule.objects.get().calendar_id is None
    services.disable_mega_link_schedule(owner, link_id=link.pk)
    assert not Schedule.objects.get().is_enabled


@pytest.mark.parametrize("path", ["run", "claim", "overdue", "batch"])
def test_monthly_service_refuses_to_advance_work(scheduled, path):
    _, link, key = scheduled
    previous = Schedule.objects.values().get()
    with pytest.raises(ScheduleEnablementBlockedError):
        if path == "run":
            worker_service.process_scheduled_mega_runs(private_key_b64=key, now_utc=DUE)
        elif path == "claim":
            worker_service._claim_next_due_schedule(effective_now=DUE, link_id=link.pk)
        elif path == "overdue":
            worker_service.reconcile_overdue_schedules(now_utc=DUE + timedelta(days=1))
        else:
            batches.start_batch(DUE, None)
    assert not MonthlyBatch.objects.exists()
    assert not Execution.objects.exists()
    assert Schedule.objects.values().get() == previous


@pytest.mark.parametrize("path", ["roster", "finish"])
def test_pending_batch_stays_open_without_monthly_backup(scheduled, path):
    owner, link, _ = scheduled
    with override_settings(HOSTED_MANUAL_STAGE=False):
        pending = batches.start_batch(DUE, link.pk)
    services.disable_mega_link_schedule(owner, link_id=link.pk)
    with pytest.raises(ScheduleEnablementBlockedError):
        if path == "roster":
            batches.collect_members(pending, None)
        else:
            batches.finish_batches(DUE)
    batch = MonthlyBatch.objects.get()
    assert not batch.roster_complete
    assert batch.completed_at is None
    assert batch.items.get().disposition == ""
    assert not BackupRequest.objects.filter(category="monthly").exists()


def test_worker_command_refuses_monthly_run(scheduled, settings):
    _, _, key = scheduled
    settings.PROCESS_ROLE = "worker"
    settings.CREDENTIAL_PRIVATE_KEY = key
    with pytest.raises(CommandError, match="paused"):
        call_command("run_scheduled_mega_runs", now=DUE.isoformat())
    assert not Execution.objects.exists()
    assert not MonthlyBatch.objects.exists()


def test_paused_dashboard_treats_a_previous_claim_as_unresolved(scheduled, client):
    owner, link, _ = scheduled
    with override_settings(HOSTED_MANUAL_STAGE=False):
        assert worker_service._claim_next_due_schedule(
            effective_now=DUE, link_id=link.pk
        )
    login(client, owner)
    page = client.get("/dashboard/").content
    assert b"Unresolved scheduled run" in page
    assert b"In progress" not in page
    assert b"scheduled worker is running" not in page
    assert b"currently in progress" not in page
    assert b"Unresolved scheduled run" in client.get("/activity/").content
    with pytest.raises(services.ManualTestAlreadyInProgressError, match="unresolved"):
        services.request_manual_mega_test(owner, link_id=link.pk)
    with pytest.raises(VerificationAlreadyInProgressError, match="unresolved"):
        request_mega_link_verification(owner, link_id=link.pk)
    assert Execution.objects.get().status == "running"


def test_owner_work_does_not_reconcile_a_stale_monthly_claim(scheduled, monkeypatch):
    owner, link, _ = scheduled
    with override_settings(HOSTED_MANUAL_STAGE=False):
        assert worker_service._claim_next_due_schedule(
            effective_now=DUE, link_id=link.pk
        )
    claim = Execution.objects.values().get()
    previous = Schedule.objects.values().get()
    monkeypatch.setattr(timezone, "now", lambda: DUE + timedelta(minutes=15))
    public, key = _generate_keypair_b64()
    other = _create_link(owner, public, email="manual@example.invalid")
    attempt = request_mega_link_verification(owner, link_id=other.pk)
    process_queued_verifications(private_key_b64=key)
    attempt.refresh_from_db()
    assert attempt.overall_outcome == "successful"
    manual = services.request_manual_mega_test(owner, link_id=other.pk)
    result = worker_service.process_manual_mega_tests(private_key_b64=key)
    manual.refresh_from_db()
    assert manual.overall_outcome == "successful"
    assert result["reconciled_stale"] == 0
    assert Execution.objects.filter(link=link).values().get() == claim
    assert Schedule.objects.values().get() == previous
    link.refresh_from_db()
    assert link.automation_state == MegaLink.AUTOMATION_IN_PROGRESS
