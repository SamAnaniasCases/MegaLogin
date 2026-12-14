import base64
import logging
import uuid
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone

import pytest
from django.contrib.auth import get_user_model
from django.db import IntegrityError, connection, transaction
from django.test import override_settings
from nacl.public import PrivateKey

from megalogin.accounts.models import Owner
from megalogin.activity.models import Execution, Schedule
from megalogin.activity.services import (
    cancel_queued_executions_for_locked_link,
    enable_mega_link_schedule,
    latest_scheduled_executions_by_link_id,
    preview_mega_link_schedule,
    save_mega_link_schedule,
)
from megalogin.mega.models import MegaCredential, MegaLink
from megalogin.mega.provider import SimulatedMegaAdapter, SimulatedScenario
from megalogin.mega.services import (
    VerificationAlreadyInProgressError,
    create_mega_link,
    list_owner_mega_links_for_dashboard,
    remove_mega_link,
    request_mega_link_verification,
    update_mega_link_credentials,
)
from megalogin.mega.worker_service import process_queued_verifications


def _generate_keypair_b64() -> tuple[str, str]:
    private_key = PrivateKey.generate()
    private_b64 = base64.b64encode(bytes(private_key)).decode("ascii")
    public_b64 = base64.b64encode(bytes(private_key.public_key)).decode("ascii")
    return public_b64, private_b64


def _create_owner(username: str = "owner-exec") -> Owner:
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
    email: str = "exec.alpha@example.test",
    password: str = "SyntheticMegaPass!2026",
    key_version: str = "kv-f04-1",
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


def _verify_link(owner: Owner, link: MegaLink, *, private_b64: str) -> MegaLink:
    request_mega_link_verification(owner, link_id=link.pk)
    process_queued_verifications(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED),
        link_id=link.pk,
    )
    link.refresh_from_db()
    return link


def _assert_no_ciphertext_query(execute, sql, params, many, context):
    assert "ciphertext" not in sql.lower()
    return execute(sql, params, many, context)


@pytest.mark.django_db
def test_execution_database_constraints_and_indexes():
    public_b64, _ = _generate_keypair_b64()
    owner = _create_owner()
    link_a = _create_link(owner, public_b64, email="constraints-a@example.test")
    link_b = _create_link(owner, public_b64, email="constraints-b@example.test")
    due = datetime(2026, 4, 15, 9, 0, tzinfo=dt_timezone.utc)
    claimed_now = datetime(2026, 4, 15, 9, 1, tzinfo=dt_timezone.utc)

    # 4. credential_version >= 1
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            Execution.objects.create(
                link=link_a,
                kind=Execution.KIND_MANUAL_TEST,
                credential_version=0,
            )

    # 5. schedule_revision is NULL or >= 1
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            Execution.objects.create(
                link=link_a,
                kind=Execution.KIND_SCHEDULED,
                effective_local_period="2026-04",
                due_at=due,
                credential_version=1,
                schedule_revision=0,
            )

    # 6. scheduled requires valid YYYY-MM period, non-null due_at, non-null schedule_revision
    for bad_period, bad_due, bad_rev in [
        ("", due, 1),
        ("2026-00", due, 1),
        ("2026-13", due, 1),
        ("2026-4", due, 1),
        ("abcd-04", due, 1),
        ("2026-04", None, 1),
        ("2026-04", due, None),
    ]:
        with pytest.raises(IntegrityError):
            with transaction.atomic():
                Execution.objects.create(
                    link=link_a,
                    kind=Execution.KIND_SCHEDULED,
                    effective_local_period=bad_period,
                    due_at=bad_due,
                    credential_version=1,
                    schedule_revision=bad_rev,
                )

    # 7. manual_test clears effective_local_period and due_at
    for bad_period, bad_due in [("2026-04", None), ("", due), ("2026-04", due)]:
        with pytest.raises(IntegrityError):
            with transaction.atomic():
                Execution.objects.create(
                    link=link_a,
                    kind=Execution.KIND_MANUAL_TEST,
                    effective_local_period=bad_period,
                    due_at=bad_due,
                    credential_version=1,
                )

    # 3. overall_outcome="successful" requires signin_outcome="confirmed" and signout_outcome="confirmed"
    for bad_signin, bad_signout in [
        (Execution.SIGNIN_NOT_ATTEMPTED, Execution.SIGNOUT_NOT_ATTEMPTED),
        (Execution.SIGNIN_CONFIRMED, Execution.SIGNOUT_NOT_ATTEMPTED),
        (Execution.SIGNIN_CONFIRMED, Execution.SIGNOUT_FAILED),
        (Execution.SIGNIN_CONFIRMED, Execution.SIGNOUT_UNCONFIRMED),
        (Execution.SIGNIN_REJECTED, Execution.SIGNOUT_CONFIRMED),
    ]:
        with pytest.raises(IntegrityError):
            with transaction.atomic():
                Execution.objects.create(
                    link=link_a,
                    kind=Execution.KIND_SCHEDULED,
                    effective_local_period="2026-04",
                    due_at=due,
                    credential_version=1,
                    schedule_revision=1,
                    status=Execution.STATUS_COMPLETED,
                    signin_outcome=bad_signin,
                    signout_outcome=bad_signout,
                    overall_outcome=Execution.OUTCOME_SUCCESSFUL,
                )

    # 8. overall_outcome="missed" requires kind="scheduled", status="completed", both stages "not_attempted"
    for bad_kind, bad_status, bad_signin, bad_signout in [
        (
            Execution.KIND_MANUAL_TEST,
            Execution.STATUS_COMPLETED,
            Execution.SIGNIN_NOT_ATTEMPTED,
            Execution.SIGNOUT_NOT_ATTEMPTED,
        ),
        (
            Execution.KIND_SCHEDULED,
            Execution.STATUS_QUEUED,
            Execution.SIGNIN_NOT_ATTEMPTED,
            Execution.SIGNOUT_NOT_ATTEMPTED,
        ),
        (
            Execution.KIND_SCHEDULED,
            Execution.STATUS_CANCELLED,
            Execution.SIGNIN_NOT_ATTEMPTED,
            Execution.SIGNOUT_NOT_ATTEMPTED,
        ),
        (
            Execution.KIND_SCHEDULED,
            Execution.STATUS_COMPLETED,
            Execution.SIGNIN_ERROR,
            Execution.SIGNOUT_NOT_ATTEMPTED,
        ),
        (
            Execution.KIND_SCHEDULED,
            Execution.STATUS_COMPLETED,
            Execution.SIGNIN_NOT_ATTEMPTED,
            Execution.SIGNOUT_UNCONFIRMED,
        ),
    ]:
        with pytest.raises(IntegrityError):
            with transaction.atomic():
                Execution.objects.create(
                    link=link_a,
                    kind=bad_kind,
                    effective_local_period=(
                        "2026-04" if bad_kind == Execution.KIND_SCHEDULED else ""
                    ),
                    due_at=due if bad_kind == Execution.KIND_SCHEDULED else None,
                    credential_version=1,
                    schedule_revision=(
                        1 if bad_kind == Execution.KIND_SCHEDULED else None
                    ),
                    status=bad_status,
                    signin_outcome=bad_signin,
                    signout_outcome=bad_signout,
                    overall_outcome=Execution.OUTCOME_MISSED,
                )

    # 9. status="running" requires non-null claim_token and claimed_at
    for bad_token, bad_claimed_at in [
        (None, claimed_now),
        (uuid.uuid4(), None),
        (None, None),
    ]:
        with pytest.raises(IntegrityError):
            with transaction.atomic():
                Execution.objects.create(
                    link=link_a,
                    kind=Execution.KIND_SCHEDULED,
                    effective_local_period="2026-04",
                    due_at=due,
                    credential_version=1,
                    schedule_revision=1,
                    status=Execution.STATUS_RUNNING,
                    claim_token=bad_token,
                    claimed_at=bad_claimed_at,
                )

    # Valid active running execution on link_a
    exec_a_active = Execution.objects.create(
        link=link_a,
        kind=Execution.KIND_SCHEDULED,
        effective_local_period="2026-04",
        due_at=due,
        credential_version=1,
        schedule_revision=1,
        status=Execution.STATUS_RUNNING,
        claim_token=uuid.uuid4(),
        claimed_at=claimed_now,
    )

    # 2. Only one active (queued or running) execution per link
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            Execution.objects.create(
                link=link_a,
                kind=Execution.KIND_MANUAL_TEST,
                credential_version=1,
                status=Execution.STATUS_QUEUED,
            )
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            Execution.objects.create(
                link=link_a,
                kind=Execution.KIND_MANUAL_TEST,
                credential_version=1,
                status=Execution.STATUS_RUNNING,
                claim_token=uuid.uuid4(),
                claimed_at=claimed_now,
            )

    # Independent link_b CAN have simultaneous active execution AND identical effective_local_period
    exec_b_active = Execution.objects.create(
        link=link_b,
        kind=Execution.KIND_SCHEDULED,
        effective_local_period="2026-04",
        due_at=due,
        credential_version=1,
        schedule_revision=1,
        status=Execution.STATUS_RUNNING,
        claim_token=uuid.uuid4(),
        claimed_at=claimed_now,
    )
    assert exec_b_active.pk != exec_a_active.pk

    # Complete link_a's 2026-04 execution as successful
    Execution.objects.filter(pk=exec_a_active.pk).update(
        status=Execution.STATUS_COMPLETED,
        signin_outcome=Execution.SIGNIN_CONFIRMED,
        signout_outcome=Execution.SIGNOUT_CONFIRMED,
        overall_outcome=Execution.OUTCOME_SUCCESSFUL,
        finished_at=claimed_now + timedelta(seconds=1),
    )

    # 1. Unique scheduled (link, effective_local_period) forbids a second scheduled execution for 2026-04
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            Execution.objects.create(
                link=link_a,
                kind=Execution.KIND_SCHEDULED,
                effective_local_period="2026-04",
                due_at=due,
                credential_version=1,
                schedule_revision=2,
                status=Execution.STATUS_COMPLETED,
                signin_outcome=Execution.SIGNIN_NOT_ATTEMPTED,
                signout_outcome=Execution.SIGNOUT_NOT_ATTEMPTED,
                overall_outcome=Execution.OUTCOME_MISSED,
                failure_code="scheduled_day_elapsed",
            )

    # Another queued execution on link_a works for a new period and manual_test works when finished
    exec_a_missed_may = Execution.objects.create(
        link=link_a,
        kind=Execution.KIND_SCHEDULED,
        effective_local_period="2026-05",
        due_at=datetime(2026, 5, 15, 9, 0, tzinfo=dt_timezone.utc),
        credential_version=1,
        schedule_revision=1,
        status=Execution.STATUS_COMPLETED,
        signin_outcome=Execution.SIGNIN_NOT_ATTEMPTED,
        signout_outcome=Execution.SIGNOUT_NOT_ATTEMPTED,
        overall_outcome=Execution.OUTCOME_MISSED,
        failure_code="scheduled_day_elapsed",
    )
    assert exec_a_missed_may.overall_outcome == Execution.OUTCOME_MISSED

    exec_a_queued_june = Execution.objects.create(
        link=link_a,
        kind=Execution.KIND_SCHEDULED,
        effective_local_period="2026-06",
        due_at=datetime(2026, 6, 15, 9, 0, tzinfo=dt_timezone.utc),
        credential_version=1,
        schedule_revision=1,
        status=Execution.STATUS_QUEUED,
    )
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            Execution.objects.create(
                link=link_a,
                kind=Execution.KIND_MANUAL_TEST,
                credential_version=1,
                status=Execution.STATUS_QUEUED,
            )
    assert exec_a_queued_june.status == Execution.STATUS_QUEUED

    # All 3 PostgreSQL 17 indexes exist in pg_indexes
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT indexname
            FROM pg_indexes
            WHERE schemaname = 'public'
              AND tablename = %s
            """,
            [Execution._meta.db_table],
        )
        index_names = {row[0] for row in cursor.fetchall()}

    assert {
        "activity_exec_link_created_idx",
        "activity_exec_status_claim_idx",
        "activity_exec_kind_due_idx",
        "activity_exec_unique_scheduled_link_period",
        "activity_exec_one_active_per_link",
    }.issubset(index_names)


@pytest.mark.django_db
def test_latest_scheduled_executions_by_link_id_queries_and_filters(
    django_assert_num_queries,
):
    public_b64, _ = _generate_keypair_b64()
    owner = _create_owner()
    link_a = _create_link(owner, public_b64, email="latest-a@example.test")
    link_b = _create_link(owner, public_b64, email="latest-b@example.test")
    link_c = _create_link(owner, public_b64, email="latest-c@example.test")

    with django_assert_num_queries(0):
        assert latest_scheduled_executions_by_link_id([]) == {}
        assert latest_scheduled_executions_by_link_id(set()) == {}

    t0 = datetime(2026, 3, 15, 9, 0, tzinfo=dt_timezone.utc)
    older_sched_a = Execution.objects.create(
        link=link_a,
        kind=Execution.KIND_SCHEDULED,
        effective_local_period="2026-03",
        due_at=t0,
        credential_version=1,
        schedule_revision=1,
        status=Execution.STATUS_COMPLETED,
        signin_outcome=Execution.SIGNIN_CONFIRMED,
        signout_outcome=Execution.SIGNOUT_CONFIRMED,
        overall_outcome=Execution.OUTCOME_SUCCESSFUL,
    )
    Execution.objects.filter(pk=older_sched_a.pk).update(created_at=t0)

    newer_sched_a = Execution.objects.create(
        link=link_a,
        kind=Execution.KIND_SCHEDULED,
        effective_local_period="2026-04",
        due_at=t0 + timedelta(days=31),
        credential_version=1,
        schedule_revision=1,
        status=Execution.STATUS_COMPLETED,
        signin_outcome=Execution.SIGNIN_NOT_ATTEMPTED,
        signout_outcome=Execution.SIGNOUT_NOT_ATTEMPTED,
        overall_outcome=Execution.OUTCOME_MISSED,
        failure_code="scheduled_day_elapsed",
    )
    Execution.objects.filter(pk=newer_sched_a.pk).update(
        created_at=t0 + timedelta(days=32)
    )

    # Newer manual_test on link_a and only manual_test on link_b must be ignored
    manual_a = Execution.objects.create(
        link=link_a,
        kind=Execution.KIND_MANUAL_TEST,
        credential_version=1,
        status=Execution.STATUS_COMPLETED,
        signin_outcome=Execution.SIGNIN_CONFIRMED,
        signout_outcome=Execution.SIGNOUT_CONFIRMED,
        overall_outcome=Execution.OUTCOME_SUCCESSFUL,
    )
    Execution.objects.filter(pk=manual_a.pk).update(created_at=t0 + timedelta(days=40))

    Execution.objects.create(
        link=link_b,
        kind=Execution.KIND_MANUAL_TEST,
        credential_version=1,
        status=Execution.STATUS_COMPLETED,
        signin_outcome=Execution.SIGNIN_CONFIRMED,
        signout_outcome=Execution.SIGNOUT_CONFIRMED,
        overall_outcome=Execution.OUTCOME_SUCCESSFUL,
    )

    with connection.execute_wrapper(_assert_no_ciphertext_query):
        with django_assert_num_queries(1):
            latest = latest_scheduled_executions_by_link_id(
                [link_a.pk, link_b.pk, link_c.pk]
            )

    assert set(latest.keys()) == {link_a.pk}
    assert latest[link_a.pk].pk == newer_sched_a.pk


@pytest.mark.django_db
def test_schedule_preview_save_enable_detect_existing_scheduled_execution():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    link = _create_link(owner, public_b64, email="attempted-exec@example.test")
    _verify_link(owner, link, private_b64=private_b64)

    # Create a completed scheduled Execution for 2026-04 while Schedule has empty last_attempted_local_period
    Execution.objects.create(
        link=link,
        kind=Execution.KIND_SCHEDULED,
        effective_local_period="2026-04",
        due_at=datetime(2026, 4, 15, 9, 0, tzinfo=dt_timezone.utc),
        credential_version=1,
        schedule_revision=1,
        status=Execution.STATUS_COMPLETED,
        signin_outcome=Execution.SIGNIN_CONFIRMED,
        signout_outcome=Execution.SIGNOUT_CONFIRMED,
        overall_outcome=Execution.OUTCOME_SUCCESSFUL,
    )
    now = datetime(2026, 4, 10, 8, 0, tzinfo=dt_timezone.utc)

    preview = preview_mega_link_schedule(
        owner,
        link_id=link.pk,
        preferred_day=20,
        time_zone="UTC",
        now_utc=now,
    )
    assert preview.slot.effective_local_period == "2026-05"
    assert preview.slot.reason == "current_month_already_attempted"

    # Save disabled then enable_mega_link_schedule also sees the existing 2026-04 Execution
    _, sched = save_mega_link_schedule(
        owner,
        link_id=link.pk,
        preferred_day=20,
        time_zone="UTC",
        enable=False,
        now_utc=now,
    )
    assert sched.last_attempted_local_period == ""

    _, enabled_sched = enable_mega_link_schedule(
        owner,
        link_id=link.pk,
        now_utc=now,
    )
    assert enabled_sched.effective_local_period == "2026-05"
    assert enabled_sched.next_due_at == datetime(
        2026, 5, 22, 17, 0, tzinfo=dt_timezone.utc
    )

    # save_mega_link_schedule with enable=True also rolls to next month when Execution exists
    link2 = _create_link(owner, public_b64, email="attempted-exec2@example.test")
    _verify_link(owner, link2, private_b64=private_b64)
    Execution.objects.create(
        link=link2,
        kind=Execution.KIND_SCHEDULED,
        effective_local_period="2026-04",
        due_at=datetime(2026, 4, 5, 9, 0, tzinfo=dt_timezone.utc),
        credential_version=1,
        schedule_revision=1,
        status=Execution.STATUS_CANCELLED,
        overall_outcome=Execution.OUTCOME_CANCELLED,
        failure_code="owner_disabled",
    )
    _, saved_enabled = save_mega_link_schedule(
        owner,
        link_id=link2.pk,
        preferred_day=20,
        time_zone="UTC",
        enable=True,
        now_utc=now,
    )
    assert saved_enabled.effective_local_period == "2026-05"
    assert saved_enabled.next_due_at == datetime(
        2026, 5, 22, 17, 0, tzinfo=dt_timezone.utc
    )

    # A manual_test Execution does NOT block current month scheduling
    link3 = _create_link(owner, public_b64, email="manual-does-not-block@example.test")
    _verify_link(owner, link3, private_b64=private_b64)
    Execution.objects.create(
        link=link3,
        kind=Execution.KIND_MANUAL_TEST,
        credential_version=1,
        status=Execution.STATUS_COMPLETED,
        signin_outcome=Execution.SIGNIN_CONFIRMED,
        signout_outcome=Execution.SIGNOUT_CONFIRMED,
        overall_outcome=Execution.OUTCOME_SUCCESSFUL,
    )
    preview_manual = preview_mega_link_schedule(
        owner,
        link_id=link3.pk,
        preferred_day=20,
        time_zone="UTC",
        now_utc=now,
    )
    assert preview_manual.slot.effective_local_period == "2026-04"
    assert preview_manual.slot.reason == "scheduled_preferred_day"


@pytest.mark.django_db
def test_execution_lifecycle_hooks_verification_block_update_and_remove(
    caplog, django_assert_num_queries
):
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()

    canary_email = "Lifecycle.Secret@Example.TEST"
    canary_secret_1 = "LifecycleMegaSecretOne!99"
    canary_secret_2 = "LifecycleMegaSecretTwo!88"

    link_queued = _create_link(
        owner,
        public_b64,
        email=canary_email,
        password=canary_secret_1,
        key_version="kv-f04-1",
    )
    link_running = _create_link(owner, public_b64, email="running-exec@example.test")
    link_other = _create_link(owner, public_b64, email="other-exec@example.test")

    _verify_link(owner, link_queued, private_b64=private_b64)
    _verify_link(owner, link_running, private_b64=private_b64)

    now = datetime(2026, 4, 1, 8, 0, tzinfo=dt_timezone.utc)
    save_mega_link_schedule(
        owner,
        link_id=link_queued.pk,
        preferred_day=15,
        time_zone="UTC",
        enable=True,
        now_utc=now,
    )
    save_mega_link_schedule(
        owner,
        link_id=link_running.pk,
        preferred_day=15,
        time_zone="UTC",
        enable=True,
        now_utc=now,
    )

    queued_exec = Execution.objects.create(
        link=link_queued,
        kind=Execution.KIND_SCHEDULED,
        effective_local_period="2026-04",
        due_at=datetime(2026, 4, 15, 9, 0, tzinfo=dt_timezone.utc),
        credential_version=1,
        schedule_revision=1,
        status=Execution.STATUS_QUEUED,
    )
    running_exec = Execution.objects.create(
        link=link_running,
        kind=Execution.KIND_SCHEDULED,
        effective_local_period="2026-04",
        due_at=datetime(2026, 4, 15, 9, 0, tzinfo=dt_timezone.utc),
        credential_version=1,
        schedule_revision=1,
        status=Execution.STATUS_RUNNING,
        claim_token=uuid.uuid4(),
        claimed_at=now,
    )
    other_exec = Execution.objects.create(
        link=link_other,
        kind=Execution.KIND_SCHEDULED,
        effective_local_period="2026-04",
        due_at=datetime(2026, 4, 15, 9, 0, tzinfo=dt_timezone.utc),
        credential_version=1,
        schedule_revision=1,
        status=Execution.STATUS_QUEUED,
    )

    # Active Execution blocks request_mega_link_verification only on the affected link
    with pytest.raises(VerificationAlreadyInProgressError):
        request_mega_link_verification(owner, link_id=link_queued.pk)
    with pytest.raises(VerificationAlreadyInProgressError):
        request_mega_link_verification(owner, link_id=link_running.pk)

    link_idle = _create_link(owner, public_b64, email="idle-exec@example.test")
    attempt_idle = request_mega_link_verification(owner, link_id=link_idle.pk)
    assert attempt_idle.status == "queued"

    # Dashboard helper contract remains unchanged (3-tuples in 2 queries)
    with connection.execute_wrapper(_assert_no_ciphertext_query):
        with django_assert_num_queries(2):
            rows = list_owner_mega_links_for_dashboard(owner)
    assert len(rows) == 4
    assert all(len(row) == 3 for row in rows)

    ciphertext_1 = bytes(MegaCredential.objects.get(link=link_queued).ciphertext)
    with caplog.at_level(logging.INFO):
        with override_settings(
            CREDENTIAL_PUBLIC_KEY=public_b64,
            CREDENTIAL_KEY_VERSION="kv-f04-2",
        ):
            update_mega_link_credentials(
                owner,
                link_id=link_queued.pk,
                new_password=canary_secret_2,
            )

        # Queued execution is cancelled, Schedule suspended, other links untouched
        queued_exec.refresh_from_db()
        assert queued_exec.status == Execution.STATUS_CANCELLED
        assert queued_exec.overall_outcome == Execution.OUTCOME_CANCELLED
        assert queued_exec.failure_code == "credentials_superseded"
        assert queued_exec.finished_at is not None

        sched_queued = Schedule.objects.get(link=link_queued)
        assert sched_queued.is_enabled is False
        assert sched_queued.next_due_at is None

        # Running execution is NOT cancelled by update_mega_link_credentials
        running_exec.refresh_from_db()
        assert running_exec.status == Execution.STATUS_RUNNING
        assert running_exec.overall_outcome == Execution.OUTCOME_PENDING

        # Re-queue a new execution on link_queued, then remove_mega_link
        queued_exec_2 = Execution.objects.create(
            link=link_queued,
            kind=Execution.KIND_MANUAL_TEST,
            credential_version=2,
            status=Execution.STATUS_QUEUED,
        )
        remove_mega_link(owner, link_id=link_queued.pk)

    assert not MegaLink.objects.filter(pk=link_queued.pk).exists()
    assert not Execution.objects.filter(pk=queued_exec.pk).exists()
    assert not Execution.objects.filter(pk=queued_exec_2.pk).exists()

    # Other link's queued Execution remains intact
    other_exec.refresh_from_db()
    assert other_exec.status == Execution.STATUS_QUEUED

    activity_msgs = [
        r.getMessage()
        for r in caplog.records
        if r.name == "megalogin.activity.security"
    ]
    mega_msgs = [
        r.getMessage() for r in caplog.records if r.name == "megalogin.mega.security"
    ]
    assert any(
        "event=mega_execution_cancelled" in msg
        and str(queued_exec.pk) in msg
        and "reason=credentials_superseded" in msg
        for msg in activity_msgs
    )
    assert any(
        "event=mega_execution_cancelled" in msg
        and str(queued_exec_2.pk) in msg
        and "reason=link_removed" in msg
        for msg in activity_msgs
    )
    assert any(
        "event=mega_link_removed" in msg
        and str(link_queued.pk) in msg
        and "had_active_verification=false" in msg
        for msg in mega_msgs
    )

    forbidden = [
        canary_email,
        canary_email.casefold(),
        canary_secret_1,
        canary_secret_2,
        public_b64,
        private_b64,
        base64.b64encode(ciphertext_1).decode("ascii"),
        ciphertext_1.hex(),
        "sim-sess-",
    ]
    for msg in activity_msgs + mega_msgs:
        for secret in forbidden:
            assert secret not in msg


@pytest.mark.django_db(transaction=True)
def test_cancel_queued_executions_for_locked_link_requires_transaction():
    public_b64, _ = _generate_keypair_b64()
    owner = _create_owner(username="owner-exec-notx")
    link = _create_link(owner, public_b64, email="notx-exec@example.test")

    assert connection.in_atomic_block is False
    with pytest.raises(RuntimeError):
        cancel_queued_executions_for_locked_link(link, reason="credentials_superseded")
