import base64
import logging
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from datetime import timezone as dt_timezone

import pytest
from django.contrib.auth import get_user_model
from django.db import IntegrityError, close_old_connections, connection, transaction
from django.test import override_settings
from nacl.public import PrivateKey

from megalogin.accounts.models import Owner
from megalogin.activity.calendar import InvalidScheduleInputError
from megalogin.activity.models import Schedule
from megalogin.activity.services import (
    ScheduleEnablementBlockedError,
    ScheduleNotConfiguredError,
    SchedulePreview,
    ScheduleRevisionConflictError,
    _evaluate_link_enablement,
    disable_mega_link_schedule,
    enable_mega_link_schedule,
    get_owner_link_schedule,
    preview_mega_link_schedule,
    save_mega_link_schedule,
    suspend_schedule_for_locked_link,
)
from megalogin.mega.models import MegaCredential, MegaLink
from megalogin.mega.provider import (
    LiveMegaDisabledError,
    SimulatedMegaAdapter,
    SimulatedScenario,
)
from megalogin.mega.services import (
    AutomationUnavailableError,
    MegaLinkNotFoundError,
    create_mega_link,
    list_owner_mega_links_for_dashboard,
    remove_mega_link,
    request_mega_link_verification,
    set_mega_automation_enabled,
    update_mega_link_credentials,
)
from megalogin.mega.worker_service import process_queued_verifications


def _generate_keypair_b64() -> tuple[str, str]:
    private_key = PrivateKey.generate()
    private_b64 = base64.b64encode(bytes(private_key)).decode("ascii")
    public_b64 = base64.b64encode(bytes(private_key.public_key)).decode("ascii")
    return public_b64, private_b64


def _create_owner(username: str = "owner-f06") -> Owner:
    user_model = get_user_model()
    user = user_model.objects.create_user(
        username=username,
        email=f"{username}@example.test",
        password="SyntheticOwnerPassword!2026",
    )
    return Owner.objects.create(user=user)


def _create_link(
    owner: Owner,
    public_b64: str,
    *,
    email: str = "alpha.sched@example.test",
    password: str = "SyntheticMegaPass!2026",
    key_version: str = "kv-f06-1",
) -> MegaLink:
    with override_settings(
        CREDENTIAL_PUBLIC_KEY=public_b64,
        CREDENTIAL_KEY_VERSION=key_version,
    ):
        return create_mega_link(
            owner,
            account_identifier=email,
            password=password,
            eligibility_confirmed=True,
        )


def _verify_link(
    owner: Owner,
    link: MegaLink,
    *,
    private_b64: str,
    scenario: SimulatedScenario = SimulatedScenario.CONFIRMED,
) -> MegaLink:
    request_mega_link_verification(owner, link_id=link.pk)
    process_queued_verifications(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(default_scenario=scenario),
        link_id=link.pk,
    )
    link.refresh_from_db()
    return link


def _assert_no_ciphertext_query(execute, sql, params, many, context):
    assert "ciphertext" not in sql.lower()
    return execute(sql, params, many, context)


@pytest.mark.django_db
def test_schedule_database_constraints_and_partial_index():
    public_b64, _ = _generate_keypair_b64()
    owner = _create_owner()
    link = _create_link(owner, public_b64, email="constraints@example.test")
    due = datetime(2026, 4, 15, 9, 0, tzinfo=dt_timezone.utc)

    # preferred_day range 1..31
    for bad_day in (0, 32):
        with pytest.raises(IntegrityError):
            with transaction.atomic():
                Schedule.objects.create(
                    link=link,
                    preferred_day=bad_day,
                    time_zone="UTC",
                )

    # schedule_revision >= 1
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            Schedule.objects.create(
                link=link,
                preferred_day=15,
                time_zone="UTC",
                schedule_revision=0,
            )

    # time_zone non-empty
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            Schedule.objects.create(
                link=link,
                preferred_day=15,
                time_zone="",
            )

    # is_enabled=True requires non-null next_due_at and YYYY-MM effective_local_period
    for bad_due, bad_period in [
        (None, "2026-04"),
        (due, ""),
        (due, "2026-13"),
        (due, "2026-00"),
        (due, "2026-4"),
        (due, "abcd-04"),
    ]:
        with pytest.raises(IntegrityError):
            with transaction.atomic():
                Schedule.objects.create(
                    link=link,
                    preferred_day=15,
                    time_zone="UTC",
                    is_enabled=True,
                    next_due_at=bad_due,
                    effective_local_period=bad_period,
                )

    # is_enabled=False requires null next_due_at and empty effective_local_period
    for bad_due, bad_period in [
        (due, ""),
        (None, "2026-04"),
        (due, "2026-04"),
    ]:
        with pytest.raises(IntegrityError):
            with transaction.atomic():
                Schedule.objects.create(
                    link=link,
                    preferred_day=15,
                    time_zone="UTC",
                    is_enabled=False,
                    next_due_at=bad_due,
                    effective_local_period=bad_period,
                )

    # last_attempted_local_period format ("" or YYYY-MM with 01..12)
    for bad_attempted in ("2026-13", "2026-00", "2026-3", "invalid"):
        with pytest.raises(IntegrityError):
            with transaction.atomic():
                Schedule.objects.create(
                    link=link,
                    preferred_day=15,
                    time_zone="UTC",
                    last_attempted_local_period=bad_attempted,
                )

    # Valid disabled schedule creation succeeds
    schedule = Schedule.objects.create(
        link=link,
        preferred_day=15,
        time_zone="UTC",
        last_attempted_local_period="2026-03",
    )
    assert schedule.schedule_revision == 1
    assert schedule.is_enabled is False
    assert schedule.next_due_at is None
    assert schedule.effective_local_period == ""

    # Duplicate Schedule for the same MegaLink is rejected
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            Schedule.objects.create(
                link=link,
                preferred_day=20,
                time_zone="Asia/Tokyo",
            )

    # Partial index exists in PostgreSQL 17
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT indexdef
            FROM pg_indexes
            WHERE schemaname = 'public'
              AND tablename = %s
              AND indexname = 'activity_sched_active_due_idx'
            """,
            [Schedule._meta.db_table],
        )
        row = cursor.fetchone()
    assert row is not None
    assert "WHERE (is_enabled = true)" in row[0] or "WHERE is_enabled" in row[0]


@pytest.mark.django_db
def test_eligibility_verification_and_simulated_gates_block_unsafe_enablement():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    other_user = get_user_model().objects.create_user(
        username="other-owner-f06",
        email="other-owner-f06@example.test",
        password="SyntheticOwnerPassword!2026",
    )
    other_owner = Owner(pk=99, user=other_user)

    link_pending = _create_link(owner, public_b64, email="pending@example.test")
    link_mfa = _create_link(owner, public_b64, email="mfa+sim-mfa@example.test")
    _verify_link(
        owner,
        link_mfa,
        private_b64=private_b64,
        scenario=SimulatedScenario.MFA_REQUIRED,
    )
    assert link_mfa.verification_state == MegaLink.VERIFICATION_AUTH_REQUIRED

    link_stale = _create_link(owner, public_b64, email="stale@example.test")
    _verify_link(owner, link_stale, private_b64=private_b64)
    with override_settings(
        CREDENTIAL_PUBLIC_KEY=public_b64,
        CREDENTIAL_KEY_VERSION="kv-f06-2",
    ):
        link_stale = update_mega_link_credentials(
            owner,
            link_id=link_stale.pk,
            new_password="SyntheticStaleRotated!2",
        )
    assert link_stale.current_credential_version == 2
    assert link_stale.verified_credential_version is None
    assert link_stale.verification_state == MegaLink.VERIFICATION_PENDING

    now_init = datetime(2026, 3, 1, 0, 0, tzinfo=dt_timezone.utc)
    stale_mem_link = MegaLink(
        owner=owner,
        display_identifier="stale-mem@example.test",
        normalized_identifier="stale-mem@example.test",
        eligibility_confirmed_at=now_init,
        verification_state=MegaLink.VERIFICATION_VERIFIED,
        verified_at=now_init,
        verified_credential_version=1,
        current_credential_version=2,
        credentials_updated_at=now_init,
    )
    can_enable_mem, reason_mem, _ = _evaluate_link_enablement(stale_mem_link)
    assert can_enable_mem is False
    assert reason_mem == "verification_required"

    link_verified = _create_link(owner, public_b64, email="verified@example.test")
    _verify_link(owner, link_verified, private_b64=private_b64)

    now = datetime(2026, 3, 10, 8, 0, tzinfo=dt_timezone.utc)

    # Ownership & unknown link checks
    for fn_call in [
        lambda: get_owner_link_schedule(other_owner, link_id=link_verified.pk),
        lambda: get_owner_link_schedule(owner, link_id=uuid.uuid4()),
        lambda: preview_mega_link_schedule(
            other_owner,
            link_id=link_verified.pk,
            preferred_day=15,
            time_zone="UTC",
            now_utc=now,
        ),
        lambda: save_mega_link_schedule(
            other_owner,
            link_id=link_verified.pk,
            preferred_day=15,
            time_zone="UTC",
            now_utc=now,
        ),
        lambda: enable_mega_link_schedule(
            other_owner, link_id=link_verified.pk, now_utc=now
        ),
        lambda: disable_mega_link_schedule(other_owner, link_id=link_verified.pk),
    ]:
        with pytest.raises(MegaLinkNotFoundError):
            fn_call()

    # Invalid day / time zone / naive datetime inputs rejected with zero DB writes
    for bad_day in (0, 32, -1, True):
        with pytest.raises(InvalidScheduleInputError):
            save_mega_link_schedule(
                owner,
                link_id=link_verified.pk,
                preferred_day=bad_day,  # type: ignore[arg-type]
                time_zone="UTC",
                now_utc=now,
            )
    for bad_zone in ("", "Invalid/Zone", "UTC+8", " UTC "):
        with pytest.raises(InvalidScheduleInputError):
            save_mega_link_schedule(
                owner,
                link_id=link_verified.pk,
                preferred_day=15,
                time_zone=bad_zone,
                now_utc=now,
            )
    with pytest.raises(InvalidScheduleInputError):
        save_mega_link_schedule(
            owner,
            link_id=link_verified.pk,
            preferred_day=15,
            time_zone="UTC",
            now_utc=datetime(2026, 3, 10, 8, 0),
        )
    assert Schedule.objects.count() == 0

    # Enabling without a saved Schedule raises ScheduleNotConfiguredError
    with pytest.raises(ScheduleNotConfiguredError):
        enable_mega_link_schedule(owner, link_id=link_verified.pk, now_utc=now)

    # set_mega_automation_enabled keeps F-03 message for unverified, F-06 message for verified-without-schedule
    with pytest.raises(AutomationUnavailableError) as unverified_auto_exc:
        set_mega_automation_enabled(owner, link_id=link_pending.pk, enabled=True)
    assert (
        str(unverified_auto_exc.value)
        == "Automation is unavailable until account verification (F-03) and MEGA policy confirmation are complete."
    )

    with pytest.raises(AutomationUnavailableError) as verified_auto_exc:
        set_mega_automation_enabled(owner, link_id=link_verified.pk, enabled=True)
    assert str(verified_auto_exc.value) == (
        "Configure a monthly schedule (F-06) before enabling simulated scheduling. "
        "Verification alone does not establish unattended feasibility or inactivity "
        "credit; live MEGA execution remains disabled pending policy confirmation (V-03)."
    )

    # Unverified, auth-required, and stale-version links cannot enable via save or enable
    for blocked_link in (link_pending, link_mfa, link_stale):
        preview = preview_mega_link_schedule(
            owner,
            link_id=blocked_link.pk,
            preferred_day=15,
            time_zone="America/New_York",
            now_utc=now,
        )
        assert isinstance(preview, SchedulePreview)
        assert preview.can_enable is False
        assert preview.enable_blocked_reason
        assert preview.current_revision is None
        assert preview.is_simulated_mode is True

        with pytest.raises(ScheduleEnablementBlockedError):
            save_mega_link_schedule(
                owner,
                link_id=blocked_link.pk,
                preferred_day=15,
                time_zone="America/New_York",
                enable=True,
                now_utc=now,
            )
        assert not Schedule.objects.filter(link=blocked_link).exists()

        # Saving disabled preferences succeeds on unverified links
        saved_link, saved_sched = save_mega_link_schedule(
            owner,
            link_id=blocked_link.pk,
            preferred_day=15,
            time_zone="America/New_York",
            enable=False,
            now_utc=now,
        )
        assert saved_link.automation_state == MegaLink.AUTOMATION_DISABLED
        assert saved_sched.is_enabled is False
        assert saved_sched.next_due_at is None
        assert saved_sched.effective_local_period == ""

        with pytest.raises(ScheduleEnablementBlockedError):
            enable_mega_link_schedule(owner, link_id=blocked_link.pk, now_utc=now)
        blocked_link.refresh_from_db()
        saved_sched.refresh_from_db()
        assert blocked_link.automation_state == MegaLink.AUTOMATION_DISABLED
        assert saved_sched.is_enabled is False
        assert saved_sched.next_due_at is None

    # Verified link fails closed when MEGA_MODE != "simulated" or live/scheduling flags are true
    save_mega_link_schedule(
        owner,
        link_id=link_verified.pk,
        preferred_day=20,
        time_zone="UTC",
        enable=False,
        now_utc=now,
    )
    for unsafe_settings in (
        {
            "MEGA_MODE": "live",
            "MEGA_LIVE_ENABLED": False,
            "MEGA_SCHEDULING_ENABLED": False,
        },
        {
            "MEGA_MODE": "simulated",
            "MEGA_LIVE_ENABLED": True,
            "MEGA_SCHEDULING_ENABLED": False,
        },
        {
            "MEGA_MODE": "simulated",
            "MEGA_LIVE_ENABLED": False,
            "MEGA_SCHEDULING_ENABLED": True,
        },
    ):
        with override_settings(**unsafe_settings):
            live_preview = preview_mega_link_schedule(
                owner,
                link_id=link_verified.pk,
                preferred_day=20,
                time_zone="UTC",
                now_utc=now,
            )
            assert live_preview.is_simulated_mode is False
            assert live_preview.can_enable is False

            with pytest.raises(LiveMegaDisabledError):
                enable_mega_link_schedule(owner, link_id=link_verified.pk, now_utc=now)
            with pytest.raises(LiveMegaDisabledError):
                save_mega_link_schedule(
                    owner,
                    link_id=link_verified.pk,
                    preferred_day=21,
                    time_zone="UTC",
                    enable=True,
                    now_utc=now,
                )
        link_verified.refresh_from_db()
        assert link_verified.automation_state == MegaLink.AUTOMATION_DISABLED


@pytest.mark.django_db
def test_verified_schedule_lifecycle_revisions_and_in_progress_semantics():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    link = _create_link(owner, public_b64, email="lifecycle@example.test")
    _verify_link(owner, link, private_b64=private_b64)

    now_feb = datetime(2026, 2, 10, 12, 0, tzinfo=dt_timezone.utc)
    assert get_owner_link_schedule(owner, link_id=link.pk) is None

    # Expected revision conflict when no schedule exists yet
    with pytest.raises(ScheduleRevisionConflictError):
        save_mega_link_schedule(
            owner,
            link_id=link.pk,
            preferred_day=31,
            time_zone="America/New_York",
            expected_revision=1,
            now_utc=now_feb,
        )

    # Save disabled with expected_revision=0
    link, sched = save_mega_link_schedule(
        owner,
        link_id=link.pk,
        preferred_day=31,
        time_zone="America/New_York",
        enable=False,
        expected_revision=0,
        now_utc=now_feb,
    )
    assert sched.schedule_revision == 1
    assert sched.is_enabled is False
    assert sched.next_due_at is None
    assert sched.effective_local_period == ""
    assert link.automation_state == MegaLink.AUTOMATION_DISABLED

    # Stale expected_revision=0 now fails
    with pytest.raises(ScheduleRevisionConflictError):
        save_mega_link_schedule(
            owner,
            link_id=link.pk,
            preferred_day=15,
            time_zone="UTC",
            expected_revision=0,
            now_utc=now_feb,
        )

    # Enable -> clamps day 31 to Feb 28 09:00 EST (14:00 UTC)
    link, sched = enable_mega_link_schedule(
        owner,
        link_id=link.pk,
        expected_revision=1,
        now_utc=now_feb,
    )
    assert sched.schedule_revision == 2
    assert sched.is_enabled is True
    assert sched.effective_local_period == "2026-02"
    assert sched.next_due_at == datetime(2026, 2, 28, 14, 0, tzinfo=dt_timezone.utc)
    assert link.automation_state == MegaLink.AUTOMATION_SCHEDULED

    # Edit day & zone while enabled (enable=False keeps it enabled and recomputes)
    link, sched = save_mega_link_schedule(
        owner,
        link_id=link.pk,
        preferred_day=15,
        time_zone="Asia/Tokyo",
        enable=False,
        expected_revision=2,
        now_utc=now_feb,
    )
    assert sched.schedule_revision == 3
    assert sched.is_enabled is True
    assert sched.preferred_day == 15
    assert sched.time_zone == "Asia/Tokyo"
    assert sched.effective_local_period == "2026-02"
    assert sched.next_due_at == datetime(2026, 2, 15, 0, 0, tzinfo=dt_timezone.utc)
    assert link.automation_state == MegaLink.AUTOMATION_SCHEDULED

    # Disable via set_mega_automation_enabled(enabled=False) clears due/period, preserves day/zone
    link = set_mega_automation_enabled(owner, link_id=link.pk, enabled=False)
    sched.refresh_from_db()
    assert link.automation_state == MegaLink.AUTOMATION_DISABLED
    assert sched.is_enabled is False
    assert sched.next_due_at is None
    assert sched.effective_local_period == ""
    assert sched.preferred_day == 15
    assert sched.time_zone == "Asia/Tokyo"
    assert sched.schedule_revision == 4

    # Idempotent disable does not bump revision
    link, sched_again = disable_mega_link_schedule(owner, link_id=link.pk)
    assert sched_again is not None
    assert sched_again.schedule_revision == 4

    # Re-enable via set_mega_automation_enabled(enabled=True) when verified & configured
    link = set_mega_automation_enabled(owner, link_id=link.pk, enabled=True)
    sched.refresh_from_db()
    assert link.automation_state == MegaLink.AUTOMATION_SCHEDULED
    assert sched.is_enabled is True
    assert sched.next_due_at is not None
    assert sched.schedule_revision == 5

    # Current-month attempt blocks scheduling a second run in the same month and preserves last_successful_scheduled_run_at
    Schedule.objects.filter(pk=sched.pk).update(last_attempted_local_period="2026-02")
    link, sched = save_mega_link_schedule(
        owner,
        link_id=link.pk,
        preferred_day=20,
        time_zone="UTC",
        expected_revision=5,
        now_utc=now_feb,
    )
    assert sched.effective_local_period == "2026-03"
    assert sched.next_due_at == datetime(2026, 3, 20, 9, 0, tzinfo=dt_timezone.utc)
    assert sched.last_successful_scheduled_run_at is None
    assert sched.schedule_revision == 6

    # In-progress state: edits on an already-enabled schedule succeed and roll to next month,
    # explicit pause via desired_enabled=False disables it, and newly enabling stays blocked.
    Schedule.objects.filter(pk=sched.pk).update(last_attempted_local_period="")
    MegaLink.objects.filter(pk=link.pk).update(
        automation_state=MegaLink.AUTOMATION_IN_PROGRESS
    )
    with pytest.raises(ScheduleEnablementBlockedError):
        enable_mega_link_schedule(owner, link_id=link.pk, now_utc=now_feb)

    link, sched = save_mega_link_schedule(
        owner,
        link_id=link.pk,
        preferred_day=25,
        time_zone="UTC",
        enable=False,
        expected_revision=6,
        now_utc=now_feb,
    )
    assert link.automation_state == MegaLink.AUTOMATION_IN_PROGRESS
    assert sched.is_enabled is True
    assert sched.effective_local_period == "2026-03"
    assert sched.next_due_at == datetime(2026, 3, 25, 9, 0, tzinfo=dt_timezone.utc)
    assert sched.last_successful_scheduled_run_at is None
    assert sched.schedule_revision == 7

    link, sched = save_mega_link_schedule(
        owner,
        link_id=link.pk,
        preferred_day=26,
        time_zone="UTC",
        desired_enabled=True,
        expected_revision=7,
        now_utc=now_feb,
    )
    assert link.automation_state == MegaLink.AUTOMATION_IN_PROGRESS
    assert sched.is_enabled is True
    assert sched.effective_local_period == "2026-03"
    assert sched.next_due_at == datetime(2026, 3, 26, 9, 0, tzinfo=dt_timezone.utc)
    assert sched.schedule_revision == 8

    # Pausing via desired_enabled=False disables the schedule and resets automation_state
    link, sched = save_mega_link_schedule(
        owner,
        link_id=link.pk,
        preferred_day=27,
        time_zone="Asia/Tokyo",
        desired_enabled=False,
        expected_revision=8,
        now_utc=now_feb,
    )
    assert link.automation_state == MegaLink.AUTOMATION_DISABLED
    assert sched.is_enabled is False
    assert sched.preferred_day == 27
    assert sched.time_zone == "Asia/Tokyo"
    assert sched.next_due_at is None
    assert sched.effective_local_period == ""
    assert sched.schedule_revision == 9

    # Newly enabling a paused schedule while AUTOMATION_IN_PROGRESS remains blocked
    MegaLink.objects.filter(pk=link.pk).update(
        automation_state=MegaLink.AUTOMATION_IN_PROGRESS
    )
    for attempt_call in (
        lambda: enable_mega_link_schedule(owner, link_id=link.pk, now_utc=now_feb),
        lambda: save_mega_link_schedule(
            owner,
            link_id=link.pk,
            preferred_day=28,
            time_zone="UTC",
            enable=True,
            now_utc=now_feb,
        ),
        lambda: save_mega_link_schedule(
            owner,
            link_id=link.pk,
            preferred_day=28,
            time_zone="UTC",
            desired_enabled=True,
            now_utc=now_feb,
        ),
    ):
        with pytest.raises(ScheduleEnablementBlockedError):
            attempt_call()
    sched.refresh_from_db()
    assert sched.is_enabled is False
    assert sched.next_due_at is None
    assert sched.schedule_revision == 9


@pytest.mark.django_db
def test_cross_link_credential_rotation_reverification_and_unlink_lifecycle():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()

    link_a = _create_link(owner, public_b64, email="alpha.life@example.test")
    link_b = _create_link(owner, public_b64, email="beta.life@example.test")
    _verify_link(owner, link_a, private_b64=private_b64)
    _verify_link(owner, link_b, private_b64=private_b64)

    now = datetime(2026, 3, 5, 8, 0, tzinfo=dt_timezone.utc)
    link_a, sched_a = save_mega_link_schedule(
        owner,
        link_id=link_a.pk,
        preferred_day=28,
        time_zone="America/New_York",
        enable=True,
        now_utc=now,
    )
    link_b, sched_b = save_mega_link_schedule(
        owner,
        link_id=link_b.pk,
        preferred_day=18,
        time_zone="Asia/Manila",
        enable=True,
        now_utc=now,
    )
    b_due_before = sched_b.next_due_at
    b_period_before = sched_b.effective_local_period
    b_rev_before = sched_b.schedule_revision

    # 1. Updating Link A credentials suspends Link A's schedule (retaining day/zone) and leaves Link B untouched
    with override_settings(
        CREDENTIAL_PUBLIC_KEY=public_b64,
        CREDENTIAL_KEY_VERSION="kv-f06-2",
    ):
        link_a = update_mega_link_credentials(
            owner,
            link_id=link_a.pk,
            new_password="SyntheticRotatedPass!2",
        )

    sched_a.refresh_from_db()
    link_b.refresh_from_db()
    sched_b.refresh_from_db()

    assert link_a.verification_state == MegaLink.VERIFICATION_PENDING
    assert link_a.automation_state == MegaLink.AUTOMATION_DISABLED
    assert sched_a.is_enabled is False
    assert sched_a.next_due_at is None
    assert sched_a.effective_local_period == ""
    assert sched_a.preferred_day == 28
    assert sched_a.time_zone == "America/New_York"
    assert sched_a.schedule_revision == 2

    assert link_b.verification_state == MegaLink.VERIFICATION_VERIFIED
    assert link_b.automation_state == MegaLink.AUTOMATION_SCHEDULED
    assert sched_b.is_enabled is True
    assert sched_b.next_due_at == b_due_before
    assert sched_b.effective_local_period == b_period_before
    assert sched_b.schedule_revision == b_rev_before

    # 2. Confirmed reverification of Link B preserves its enabled schedule intact
    _verify_link(
        owner,
        link_b,
        private_b64=private_b64,
        scenario=SimulatedScenario.CONFIRMED,
    )
    sched_b.refresh_from_db()
    assert link_b.verification_state == MegaLink.VERIFICATION_VERIFIED
    assert link_b.automation_state == MegaLink.AUTOMATION_SCHEDULED
    assert sched_b.is_enabled is True
    assert sched_b.next_due_at == b_due_before
    assert sched_b.effective_local_period == b_period_before
    assert sched_b.schedule_revision == b_rev_before

    # 3. Reverify Link A, re-enable Link A, then fail reverification on Link A -> suspends Link A only
    _verify_link(owner, link_a, private_b64=private_b64)
    link_a, sched_a = enable_mega_link_schedule(owner, link_id=link_a.pk, now_utc=now)
    assert link_a.automation_state == MegaLink.AUTOMATION_SCHEDULED
    assert sched_a.is_enabled is True
    rev_before_fail = sched_a.schedule_revision

    for failure_scenario, expected_verif_state in [
        (SimulatedScenario.MFA_REQUIRED, MegaLink.VERIFICATION_AUTH_REQUIRED),
        (SimulatedScenario.SIGNOUT_UNCONFIRMED, MegaLink.VERIFICATION_PENDING),
    ]:
        if link_a.verification_state != MegaLink.VERIFICATION_VERIFIED:
            _verify_link(owner, link_a, private_b64=private_b64)
            link_a, sched_a = enable_mega_link_schedule(
                owner, link_id=link_a.pk, now_utc=now
            )
            rev_before_fail = sched_a.schedule_revision

        _verify_link(
            owner,
            link_a,
            private_b64=private_b64,
            scenario=failure_scenario,
        )
        sched_a.refresh_from_db()
        link_b.refresh_from_db()
        sched_b.refresh_from_db()

        assert link_a.verification_state == expected_verif_state
        assert link_a.automation_state == MegaLink.AUTOMATION_DISABLED
        assert sched_a.is_enabled is False
        assert sched_a.next_due_at is None
        assert sched_a.effective_local_period == ""
        assert sched_a.preferred_day == 28
        assert sched_a.time_zone == "America/New_York"
        assert sched_a.schedule_revision == rev_before_fail + 1

        assert link_b.automation_state == MegaLink.AUTOMATION_SCHEDULED
        assert sched_b.is_enabled is True
        assert sched_b.next_due_at == b_due_before

    # 4. Removing Link A cascades deletion of Link A's Schedule without affecting Link B
    remove_mega_link(owner, link_id=link_a.pk)
    assert not MegaLink.objects.filter(pk=link_a.pk).exists()
    assert not Schedule.objects.filter(link_id=link_a.pk).exists()
    assert MegaLink.objects.filter(pk=link_b.pk).exists()
    assert Schedule.objects.filter(pk=sched_b.pk, is_enabled=True).exists()


@pytest.mark.django_db(transaction=True)
def test_concurrent_credential_rotation_vs_schedule_enable_never_leaves_unverified_enabled():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()

    for round_idx in range(4):
        link = _create_link(
            owner,
            public_b64,
            email=f"race-rot-{round_idx}@example.test",
        )
        _verify_link(owner, link, private_b64=private_b64)
        save_mega_link_schedule(
            owner,
            link_id=link.pk,
            preferred_day=15,
            time_zone="UTC",
            enable=False,
        )

        barrier = threading.Barrier(2)

        def _rotate() -> None:
            close_old_connections()
            try:
                barrier.wait(timeout=5)
                with override_settings(
                    CREDENTIAL_PUBLIC_KEY=public_b64,
                    CREDENTIAL_KEY_VERSION="kv-race-2",
                ):
                    update_mega_link_credentials(
                        owner,
                        link_id=link.pk,
                        new_password=f"SyntheticRaceRotated!{round_idx}",
                    )
            finally:
                close_old_connections()

        def _enable() -> str:
            close_old_connections()
            try:
                barrier.wait(timeout=5)
                try:
                    enable_mega_link_schedule(owner, link_id=link.pk)
                    return "enabled"
                except ScheduleEnablementBlockedError:
                    return "blocked"
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as executor:
            rot_future = executor.submit(_rotate)
            ena_future = executor.submit(_enable)
            rot_future.result()
            ena_outcome = ena_future.result()

        assert ena_outcome in ("enabled", "blocked")
        link.refresh_from_db()
        sched = Schedule.objects.get(link=link)
        assert link.verification_state == MegaLink.VERIFICATION_PENDING
        assert link.automation_state == MegaLink.AUTOMATION_DISABLED
        assert sched.is_enabled is False
        assert sched.next_due_at is None
        assert sched.effective_local_period == ""


@pytest.mark.django_db(transaction=True)
def test_concurrent_save_expected_revision_enforces_optimistic_concurrency():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    link = _create_link(owner, public_b64, email="race-rev@example.test")
    _verify_link(owner, link, private_b64=private_b64)

    # Race 1: initial creation with expected_revision=0
    barrier_1 = threading.Barrier(2)

    def _create_race(day: int) -> str:
        close_old_connections()
        try:
            barrier_1.wait(timeout=5)
            try:
                save_mega_link_schedule(
                    owner,
                    link_id=link.pk,
                    preferred_day=day,
                    time_zone="UTC",
                    enable=True,
                    expected_revision=0,
                )
                return "saved"
            except ScheduleRevisionConflictError:
                return "conflict"
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes_1 = [
            f.result()
            for f in [
                executor.submit(_create_race, 10),
                executor.submit(_create_race, 20),
            ]
        ]

    assert sorted(outcomes_1) == ["conflict", "saved"]
    sched = Schedule.objects.get(link=link)
    assert sched.schedule_revision == 1
    assert sched.preferred_day in (10, 20)
    assert sched.is_enabled is True

    # Race 2: concurrent update with expected_revision=1
    barrier_2 = threading.Barrier(2)

    def _edit_race(day: int) -> str:
        close_old_connections()
        try:
            barrier_2.wait(timeout=5)
            try:
                save_mega_link_schedule(
                    owner,
                    link_id=link.pk,
                    preferred_day=day,
                    time_zone="Asia/Tokyo",
                    expected_revision=1,
                )
                return "saved"
            except ScheduleRevisionConflictError:
                return "conflict"
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes_2 = [
            f.result()
            for f in [
                executor.submit(_edit_race, 11),
                executor.submit(_edit_race, 22),
            ]
        ]

    assert sorted(outcomes_2) == ["conflict", "saved"]
    sched.refresh_from_db()
    assert sched.schedule_revision == 2
    assert sched.preferred_day in (11, 22)
    assert sched.time_zone == "Asia/Tokyo"


@pytest.mark.django_db
def test_zero_ciphertext_queries_dashboard_listing_and_sanitized_logs(
    caplog, django_assert_num_queries
):
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    assert list_owner_mega_links_for_dashboard(owner) == []

    canary_email_1 = "Canary.Sched.One@Example.TEST"
    canary_secret_1 = "CanaryScheduleSecretOne!99"
    canary_email_2 = "Canary.Sched.Two@Example.TEST"
    canary_secret_2 = "CanaryScheduleSecretTwo!88"

    link_1 = _create_link(
        owner,
        public_b64,
        email=canary_email_1,
        password=canary_secret_1,
    )
    link_2 = _create_link(
        owner,
        public_b64,
        email=canary_email_2,
        password=canary_secret_2,
    )
    _verify_link(owner, link_1, private_b64=private_b64)
    attempt_2 = request_mega_link_verification(owner, link_id=link_2.pk)

    ciphertext_1 = bytes(MegaCredential.objects.get(link=link_1).ciphertext)
    ciphertext_2 = bytes(MegaCredential.objects.get(link=link_2).ciphertext)
    now = datetime(2026, 3, 10, 8, 0, tzinfo=dt_timezone.utc)

    with caplog.at_level(logging.INFO, logger="megalogin.activity.security"):
        with connection.execute_wrapper(_assert_no_ciphertext_query):
            assert get_owner_link_schedule(owner, link_id=link_1.pk) is None
            preview_mega_link_schedule(
                owner,
                link_id=link_1.pk,
                preferred_day=15,
                time_zone="UTC",
                now_utc=now,
            )
            # Blocked attempt logs WARNING schedule_enable_blocked
            with pytest.raises(ScheduleEnablementBlockedError):
                save_mega_link_schedule(
                    owner,
                    link_id=link_2.pk,
                    preferred_day=15,
                    time_zone="UTC",
                    enable=True,
                    now_utc=now,
                )
            # Save disabled -> schedule_saved
            _, sched_1 = save_mega_link_schedule(
                owner,
                link_id=link_1.pk,
                preferred_day=15,
                time_zone="UTC",
                enable=False,
                now_utc=now,
            )
            # Enable -> schedule_enabled
            enable_mega_link_schedule(owner, link_id=link_1.pk, now_utc=now)
            # Dashboard query returns 3-tuples in 2 queries without touching ciphertext
            with django_assert_num_queries(2):
                dashboard_rows = list_owner_mega_links_for_dashboard(owner)
            # Disable -> schedule_disabled
            disable_mega_link_schedule(owner, link_id=link_1.pk)
            # Re-enable before credential update
            set_mega_automation_enabled(owner, link_id=link_1.pk, enabled=True)

        # Credential update writes new ciphertext and suspends active schedule -> schedule_suspended
        with override_settings(
            CREDENTIAL_PUBLIC_KEY=public_b64,
            CREDENTIAL_KEY_VERSION="kv-f06-log-2",
        ):
            update_mega_link_credentials(
                owner,
                link_id=link_1.pk,
                new_password="CanaryScheduleSecretOneUpdated!77",
            )

    sched_1.refresh_from_db()
    assert len(dashboard_rows) == 2
    assert dashboard_rows[0][0].pk == link_1.pk
    assert dashboard_rows[0][1] is not None
    assert dashboard_rows[0][2] is not None
    assert dashboard_rows[0][2].pk == sched_1.pk
    assert dashboard_rows[1][0].pk == link_2.pk
    assert dashboard_rows[1][1] == attempt_2
    assert dashboard_rows[1][2] is None

    activity_records = [
        record
        for record in caplog.records
        if record.name == "megalogin.activity.security"
    ]
    events = [(record.levelname, record.getMessage()) for record in activity_records]

    for expected_level, expected_event in [
        ("WARNING", "event=schedule_enable_blocked"),
        ("INFO", "event=schedule_saved"),
        ("INFO", "event=schedule_enabled"),
        ("INFO", "event=schedule_disabled"),
        ("INFO", "event=schedule_suspended"),
    ]:
        matching = [
            msg
            for level, msg in events
            if level == expected_level and expected_event in msg
        ]
        assert matching, f"Missing {expected_level} {expected_event}"
        for msg in matching:
            assert "owner_id=" in msg
            assert "link_id=" in msg
            assert "schedule_id=" in msg
            assert "schedule_revision=" in msg
            assert "effective_local_period=" in msg
            assert "reason=" in msg

    forbidden_substrings = [
        canary_email_1,
        canary_email_1.casefold(),
        canary_email_2,
        canary_email_2.casefold(),
        canary_secret_1,
        canary_secret_2,
        "CanaryScheduleSecretOneUpdated!77",
        private_b64,
        public_b64,
        base64.b64encode(ciphertext_1).decode("ascii"),
        base64.b64encode(ciphertext_2).decode("ascii"),
        ciphertext_1.hex(),
        ciphertext_2.hex(),
    ]
    for _, msg in events:
        for forbidden in forbidden_substrings:
            assert forbidden not in msg


@pytest.mark.django_db(transaction=True)
def test_concurrent_enable_vs_disable_keeps_link_and_schedule_consistent():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()

    for round_idx in range(4):
        link = _create_link(
            owner,
            public_b64,
            email=f"race-toggle-{round_idx}@example.test",
        )
        _verify_link(owner, link, private_b64=private_b64)
        save_mega_link_schedule(
            owner,
            link_id=link.pk,
            preferred_day=12,
            time_zone="UTC",
            enable=False,
        )

        barrier = threading.Barrier(2)

        def _enable() -> None:
            close_old_connections()
            try:
                barrier.wait(timeout=5)
                enable_mega_link_schedule(owner, link_id=link.pk)
            finally:
                close_old_connections()

        def _disable() -> None:
            close_old_connections()
            try:
                barrier.wait(timeout=5)
                disable_mega_link_schedule(owner, link_id=link.pk)
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as executor:
            f_enable = executor.submit(_enable)
            f_disable = executor.submit(_disable)
            f_enable.result()
            f_disable.result()

        link.refresh_from_db()
        sched = Schedule.objects.get(link=link)
        if sched.is_enabled:
            assert link.automation_state == MegaLink.AUTOMATION_SCHEDULED
            assert sched.next_due_at is not None
            assert sched.effective_local_period != ""
        else:
            assert link.automation_state == MegaLink.AUTOMATION_DISABLED
            assert sched.next_due_at is None
            assert sched.effective_local_period == ""


@pytest.mark.django_db(transaction=True)
def test_suspend_schedule_for_locked_link_requires_transaction():
    public_b64, _ = _generate_keypair_b64()
    owner = _create_owner()
    link = _create_link(owner, public_b64, email="notx-guard@example.test")

    with pytest.raises(RuntimeError):
        suspend_schedule_for_locked_link(link, reason="credentials_updated")


@pytest.mark.django_db
def test_save_schedule_desired_enabled_pause_and_in_progress_preview_and_logs(caplog):
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    link_sched = _create_link(owner, public_b64, email="pause-sched@example.test")
    link_prog = _create_link(owner, public_b64, email="pause-prog@example.test")
    _verify_link(owner, link_sched, private_b64=private_b64)
    _verify_link(owner, link_prog, private_b64=private_b64)

    now = datetime(2026, 3, 5, 10, 0, tzinfo=dt_timezone.utc)
    link_sched, sched_a = save_mega_link_schedule(
        owner,
        link_id=link_sched.pk,
        preferred_day=10,
        time_zone="UTC",
        desired_enabled=True,
        now_utc=now,
    )
    link_prog, sched_b = save_mega_link_schedule(
        owner,
        link_id=link_prog.pk,
        preferred_day=12,
        time_zone="UTC",
        desired_enabled=True,
        now_utc=now,
    )
    assert sched_a.is_enabled is True
    assert sched_b.is_enabled is True

    MegaLink.objects.filter(pk=link_prog.pk).update(
        automation_state=MegaLink.AUTOMATION_IN_PROGRESS
    )
    in_prog_preview = preview_mega_link_schedule(
        owner,
        link_id=link_prog.pk,
        preferred_day=20,
        time_zone="Europe/Berlin",
        now_utc=now,
    )
    assert in_prog_preview.can_enable is True
    assert in_prog_preview.enable_blocked_reason == ""
    assert in_prog_preview.slot.effective_local_period == "2026-04"

    caplog.clear()
    with caplog.at_level(logging.INFO, logger="megalogin.activity.security"):
        # 1. Edit already-enabled in_progress schedule with desired_enabled=True -> no duplicate schedule_enabled
        link_prog, sched_b = save_mega_link_schedule(
            owner,
            link_id=link_prog.pk,
            preferred_day=20,
            time_zone="Europe/Berlin",
            desired_enabled=True,
            expected_revision=sched_b.schedule_revision,
            now_utc=now,
        )
        assert link_prog.automation_state == MegaLink.AUTOMATION_IN_PROGRESS
        assert sched_b.is_enabled is True
        assert sched_b.effective_local_period == "2026-04"
        assert sched_b.next_due_at == datetime(
            2026, 4, 20, 7, 0, tzinfo=dt_timezone.utc
        )

        # 2. Pause already-enabled scheduled link via desired_enabled=False
        link_sched, sched_a = save_mega_link_schedule(
            owner,
            link_id=link_sched.pk,
            preferred_day=18,
            time_zone="Asia/Tokyo",
            desired_enabled=False,
            expected_revision=sched_a.schedule_revision,
            now_utc=now,
        )
        assert link_sched.automation_state == MegaLink.AUTOMATION_DISABLED
        assert sched_a.is_enabled is False
        assert sched_a.preferred_day == 18
        assert sched_a.time_zone == "Asia/Tokyo"
        assert sched_a.next_due_at is None
        assert sched_a.effective_local_period == ""

        # 3. Pause already-enabled in_progress link via desired_enabled=False (even if live flags set)
        with override_settings(MEGA_SCHEDULING_ENABLED=True):
            link_prog, sched_b = save_mega_link_schedule(
                owner,
                link_id=link_prog.pk,
                preferred_day=24,
                time_zone="America/New_York",
                desired_enabled=False,
                expected_revision=sched_b.schedule_revision,
                now_utc=now,
            )
        assert link_prog.automation_state == MegaLink.AUTOMATION_DISABLED
        assert sched_b.is_enabled is False
        assert sched_b.preferred_day == 24
        assert sched_b.time_zone == "America/New_York"
        assert sched_b.next_due_at is None
        assert sched_b.effective_local_period == ""

    messages = [
        r.getMessage()
        for r in caplog.records
        if r.name == "megalogin.activity.security"
    ]
    assert not any("event=schedule_enabled" in m for m in messages)
    saved_disabled = [
        m
        for m in messages
        if "event=schedule_saved" in m and "reason=saved_disabled" in m
    ]
    disabled_events = [
        m
        for m in messages
        if "event=schedule_disabled" in m and "reason=owner_disabled" in m
    ]
    assert len(saved_disabled) == 2
    assert len(disabled_events) == 2
