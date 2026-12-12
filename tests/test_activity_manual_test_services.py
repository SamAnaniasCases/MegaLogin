import base64
import logging
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone

import pytest
from django.contrib.auth import get_user_model
from django.db import close_old_connections, connection
from django.test import Client, override_settings
from django.urls import reverse
from nacl.public import PrivateKey

from megalogin.accounts.models import Owner
from megalogin.activity.models import Execution, Schedule
from megalogin.activity.services import (
    ManualTestAlreadyInProgressError,
    ManualTestBlockedError,
    ManualTestError,
    _validate_manual_test_link_eligibility,
    disable_mega_link_schedule,
    latest_executions_by_link_id,
    latest_scheduled_executions_by_link_id,
    request_manual_mega_test,
    save_mega_link_schedule,
)
from megalogin.mega.models import MegaCredential, MegaLink, MegaVerificationAttempt
from megalogin.mega.provider import (
    LiveMegaDisabledError,
    SimulatedMegaAdapter,
    SimulatedScenario,
)
from megalogin.mega.services import (
    MegaLinkError,
    MegaLinkNotFoundError,
    VerificationAlreadyInProgressError,
    create_mega_link,
    list_owner_mega_links_for_dashboard,
    remove_mega_link,
    request_mega_link_verification,
    update_mega_link_credentials,
)
from megalogin.mega.worker_service import process_queued_verifications

OWNER_USERNAME = "owner-f05-svc"
OWNER_PASSWORD = "SyntheticOwnerPass!2026"


def _generate_keypair_b64() -> tuple[str, str]:
    private_key = PrivateKey.generate()
    private_b64 = base64.b64encode(bytes(private_key)).decode("ascii")
    public_b64 = base64.b64encode(bytes(private_key.public_key)).decode("ascii")
    return public_b64, private_b64


def _create_owner(username: str = OWNER_USERNAME) -> Owner:
    user_model = get_user_model()
    user = user_model.objects.create_user(
        username=username,
        email=f"{username}@example.test",
        password=OWNER_PASSWORD,
    )
    return Owner.objects.create(user=user)


def _create_link(
    owner: Owner,
    public_b64: str,
    *,
    email: str = "alpha.manual@example.test",
    password: str = "CanaryManualPass!2026",
    key_version: str = "kv-f05-1",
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


def _schedule_snapshot(schedule: Schedule) -> tuple:
    return (
        schedule.preferred_day,
        schedule.time_zone,
        schedule.is_enabled,
        schedule.effective_local_period,
        schedule.next_due_at,
        schedule.schedule_revision,
        schedule.last_attempted_local_period,
        schedule.last_successful_scheduled_run_at,
    )


@pytest.mark.django_db
def test_request_manual_mega_test_queues_without_mutating_schedule_or_automation(
    caplog,
):
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()

    canary_email_a = "Canary.Manual.None@example.test"
    canary_secret_a = "CanaryManualSecretA!99"
    canary_email_b = "Canary.Manual.Disabled@example.test"
    canary_secret_b = "CanaryManualSecretB!99"
    canary_email_c = "Canary.Manual.Enabled@example.test"
    canary_secret_c = "CanaryManualSecretC!99"

    link_no_sched = _create_link(
        owner, public_b64, email=canary_email_a, password=canary_secret_a
    )
    link_disabled_sched = _create_link(
        owner, public_b64, email=canary_email_b, password=canary_secret_b
    )
    link_enabled_sched = _create_link(
        owner, public_b64, email=canary_email_c, password=canary_secret_c
    )

    for link in (link_no_sched, link_disabled_sched, link_enabled_sched):
        _verify_link(owner, link, private_b64=private_b64)

    now = datetime(2026, 4, 1, 10, 0, tzinfo=dt_timezone.utc)
    link_disabled_sched, sched_disabled = save_mega_link_schedule(
        owner,
        link_id=link_disabled_sched.pk,
        preferred_day=12,
        time_zone="UTC",
        desired_enabled=False,
        now_utc=now,
    )
    link_enabled_sched, sched_enabled = save_mega_link_schedule(
        owner,
        link_id=link_enabled_sched.pk,
        preferred_day=18,
        time_zone="America/New_York",
        desired_enabled=True,
        now_utc=now,
    )
    disabled_snapshot = _schedule_snapshot(sched_disabled)
    enabled_snapshot = _schedule_snapshot(sched_enabled)

    ciphertexts = list(
        MegaCredential.objects.filter(
            link__in=[link_no_sched, link_disabled_sched, link_enabled_sched]
        ).values_list("ciphertext", flat=True)
    )

    caplog.clear()
    with (
        caplog.at_level(logging.INFO, logger="megalogin.activity.security"),
        connection.execute_wrapper(_assert_no_ciphertext_query),
    ):
        exec_none = request_manual_mega_test(owner, link_id=link_no_sched.pk)
        exec_dis = request_manual_mega_test(owner, link_id=link_disabled_sched.pk)
        exec_ena = request_manual_mega_test(owner, link_id=link_enabled_sched.pk)

    for link, execution, expected_auto in [
        (link_no_sched, exec_none, MegaLink.AUTOMATION_DISABLED),
        (link_disabled_sched, exec_dis, MegaLink.AUTOMATION_DISABLED),
        (link_enabled_sched, exec_ena, MegaLink.AUTOMATION_SCHEDULED),
    ]:
        link.refresh_from_db()
        assert link.automation_state == expected_auto
        assert execution.link_id == link.pk
        assert execution.kind == Execution.KIND_MANUAL_TEST
        assert execution.effective_local_period == ""
        assert execution.due_at is None
        assert execution.schedule_revision is None
        assert execution.credential_version == link.current_credential_version
        assert execution.status == Execution.STATUS_QUEUED
        assert execution.overall_outcome == Execution.OUTCOME_PENDING
        assert execution.signin_outcome == Execution.SIGNIN_NOT_ATTEMPTED
        assert execution.signout_outcome == Execution.SIGNOUT_NOT_ATTEMPTED

    sched_disabled.refresh_from_db()
    sched_enabled.refresh_from_db()
    assert _schedule_snapshot(sched_disabled) == disabled_snapshot
    assert _schedule_snapshot(sched_enabled) == enabled_snapshot

    records = [
        r.getMessage()
        for r in caplog.records
        if r.name == "megalogin.activity.security"
    ]
    requested_logs = [m for m in records if "event=mega_manual_test_requested" in m]
    assert len(requested_logs) == 3
    for execution, msg in zip([exec_none, exec_dis, exec_ena], requested_logs):
        assert f"owner_id={owner.pk}" in msg
        assert f"link_id={execution.link_id}" in msg
        assert f"execution_id={execution.pk}" in msg
        assert f"credential_version={execution.credential_version}" in msg

    forbidden_substrings = [
        canary_email_a,
        canary_email_a.casefold(),
        canary_email_b,
        canary_email_b.casefold(),
        canary_email_c,
        canary_email_c.casefold(),
        canary_secret_a,
        canary_secret_b,
        canary_secret_c,
        private_b64,
        public_b64,
        "sim-sess-",
        *[base64.b64encode(ct).decode("ascii") for ct in ciphertexts],
        *[ct.hex() for ct in ciphertexts],
    ]
    for msg in records:
        for forbidden in forbidden_substrings:
            assert forbidden not in msg

    assert issubclass(ManualTestBlockedError, ManualTestError)
    assert issubclass(ManualTestAlreadyInProgressError, ManualTestError)
    assert issubclass(ManualTestError, MegaLinkError)


@pytest.mark.django_db
def test_request_manual_mega_test_blocks_unverified_ineligible_stale_and_unknown():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    other_user = get_user_model().objects.create_user(
        username="other-owner-f05",
        email="other-owner-f05@example.test",
        password=OWNER_PASSWORD,
    )
    other_owner = Owner(pk=99, user=other_user)

    link_pending = _create_link(owner, public_b64, email="pending-f05@example.test")
    with pytest.raises(ManualTestBlockedError, match="F-03"):
        request_manual_mega_test(owner, link_id=link_pending.pk)

    link_mfa = _create_link(owner, public_b64, email="mfa-f05@example.test")
    _verify_link(
        owner,
        link_mfa,
        private_b64=private_b64,
        scenario=SimulatedScenario.MFA_REQUIRED,
    )
    with pytest.raises(ManualTestBlockedError, match="additional authentication"):
        request_manual_mega_test(owner, link_id=link_mfa.pk)

    link_stale_after_update = _create_link(
        owner, public_b64, email="stale-update-f05@example.test"
    )
    _verify_link(owner, link_stale_after_update, private_b64=private_b64)
    with override_settings(
        CREDENTIAL_PUBLIC_KEY=public_b64,
        CREDENTIAL_KEY_VERSION="kv-f05-2",
    ):
        link_stale_after_update = update_mega_link_credentials(
            owner,
            link_id=link_stale_after_update.pk,
            new_password="CanaryManualUpdated!2026",
        )
    with pytest.raises(ManualTestBlockedError, match="F-03"):
        request_manual_mega_test(owner, link_id=link_stale_after_update.pk)

    now_init = datetime(2026, 3, 1, 0, 0, tzinfo=dt_timezone.utc)
    stale_mem_link = MegaLink(
        owner=owner,
        display_identifier="stale-mem-f05@example.test",
        normalized_identifier="stale-mem-f05@example.test",
        eligibility_confirmed_at=now_init,
        verification_state=MegaLink.VERIFICATION_VERIFIED,
        verified_at=now_init,
        verified_credential_version=1,
        current_credential_version=2,
        credentials_updated_at=now_init,
    )
    with pytest.raises(ManualTestBlockedError, match="F-03"):
        _validate_manual_test_link_eligibility(stale_mem_link)

    ineligible_mem_link = MegaLink(
        owner=owner,
        display_identifier="ineligible-mem-f05@example.test",
        normalized_identifier="ineligible-mem-f05@example.test",
        eligibility_confirmed_at=None,
        verification_state=MegaLink.VERIFICATION_VERIFIED,
        verified_at=now_init,
        verified_credential_version=1,
        current_credential_version=1,
        credentials_updated_at=now_init,
    )
    with pytest.raises(ManualTestBlockedError, match="eligibility"):
        _validate_manual_test_link_eligibility(ineligible_mem_link)

    link_verified = _create_link(owner, public_b64, email="verified-f05@example.test")
    _verify_link(owner, link_verified, private_b64=private_b64)
    with pytest.raises(MegaLinkNotFoundError):
        request_manual_mega_test(other_owner, link_id=link_verified.pk)
    with pytest.raises(MegaLinkNotFoundError):
        request_manual_mega_test(owner, link_id=uuid.uuid4())

    assert Execution.objects.count() == 0


@pytest.mark.django_db
def test_request_manual_mega_test_fails_closed_when_live_or_scheduling_enabled():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    link = _create_link(owner, public_b64, email="failclosed-f05@example.test")
    _verify_link(owner, link, private_b64=private_b64)

    for bad_settings in [
        {"MEGA_MODE": "live"},
        {"MEGA_LIVE_ENABLED": True},
        {"MEGA_SCHEDULING_ENABLED": True},
    ]:
        with override_settings(**bad_settings):
            with pytest.raises(LiveMegaDisabledError):
                request_manual_mega_test(owner, link_id=link.pk)

    assert Execution.objects.count() == 0


@pytest.mark.django_db
def test_request_manual_mega_test_rejects_overlapping_operations_and_isolates_links():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    link_a = _create_link(owner, public_b64, email="overlap-a@example.test")
    link_b = _create_link(owner, public_b64, email="overlap-b@example.test")
    _verify_link(owner, link_a, private_b64=private_b64)
    _verify_link(owner, link_b, private_b64=private_b64)

    due = datetime(2026, 4, 15, 9, 0, tzinfo=dt_timezone.utc)
    # 1a. Queued scheduled Execution blocks with scheduled-run message
    sched_exec = Execution.objects.create(
        link=link_a,
        kind=Execution.KIND_SCHEDULED,
        effective_local_period="2026-04",
        due_at=due,
        credential_version=link_a.current_credential_version,
        schedule_revision=1,
        status=Execution.STATUS_QUEUED,
    )
    with pytest.raises(
        ManualTestAlreadyInProgressError,
        match="scheduled MEGA run is currently in progress",
    ):
        request_manual_mega_test(owner, link_id=link_a.pk)

    # 1b. Running scheduled Execution blocks with scheduled-run message
    Execution.objects.filter(pk=sched_exec.pk).update(
        status=Execution.STATUS_RUNNING,
        claim_token=uuid.uuid4(),
        claimed_at=due,
    )
    with pytest.raises(
        ManualTestAlreadyInProgressError,
        match="scheduled MEGA run is currently in progress",
    ):
        request_manual_mega_test(owner, link_id=link_a.pk)

    # Independent link_b can still queue simultaneously
    exec_b = request_manual_mega_test(owner, link_id=link_b.pk)
    assert exec_b.link_id == link_b.pk

    Execution.objects.filter(pk=sched_exec.pk).update(
        status=Execution.STATUS_COMPLETED,
        signin_outcome=Execution.SIGNIN_CONFIRMED,
        signout_outcome=Execution.SIGNOUT_CONFIRMED,
        overall_outcome=Execution.OUTCOME_SUCCESSFUL,
        finished_at=due + timedelta(seconds=1),
    )

    # 2. automation_state == IN_PROGRESS blocks even without active row
    MegaLink.objects.filter(pk=link_a.pk).update(
        automation_state=MegaLink.AUTOMATION_IN_PROGRESS
    )
    with pytest.raises(
        ManualTestAlreadyInProgressError,
        match="scheduled MEGA run is currently in progress",
    ):
        request_manual_mega_test(owner, link_id=link_a.pk)
    MegaLink.objects.filter(pk=link_a.pk).update(
        automation_state=MegaLink.AUTOMATION_DISABLED
    )

    # 3. Queued and running manual_test Execution block with manual-test message
    manual_a = request_manual_mega_test(owner, link_id=link_a.pk)
    with pytest.raises(
        ManualTestAlreadyInProgressError,
        match="manual test is already in progress",
    ):
        request_manual_mega_test(owner, link_id=link_a.pk)

    Execution.objects.filter(pk=manual_a.pk).update(
        status=Execution.STATUS_RUNNING,
        claim_token=uuid.uuid4(),
        claimed_at=due,
    )
    with pytest.raises(
        ManualTestAlreadyInProgressError,
        match="manual test is already in progress",
    ):
        request_manual_mega_test(owner, link_id=link_a.pk)

    Execution.objects.filter(pk=manual_a.pk).update(
        status=Execution.STATUS_CANCELLED,
        overall_outcome=Execution.OUTCOME_CANCELLED,
        failure_code="test_done",
        finished_at=due + timedelta(seconds=2),
    )

    # 4. Queued and running MegaVerificationAttempt block with verification message
    attempt_a = request_mega_link_verification(owner, link_id=link_a.pk)
    with pytest.raises(
        ManualTestAlreadyInProgressError,
        match="verification attempt is currently in progress",
    ):
        request_manual_mega_test(owner, link_id=link_a.pk)

    MegaVerificationAttempt.objects.filter(pk=attempt_a.pk).update(
        status=MegaVerificationAttempt.STATUS_RUNNING,
        claim_token=uuid.uuid4(),
        claimed_at=due,
    )
    with pytest.raises(
        ManualTestAlreadyInProgressError,
        match="verification attempt is currently in progress",
    ):
        request_manual_mega_test(owner, link_id=link_a.pk)


@pytest.mark.django_db
def test_manual_test_reverse_conflicts_and_lifecycle_hooks():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    link = _create_link(owner, public_b64, email="lifecycle-f05@example.test")
    _verify_link(owner, link, private_b64=private_b64)
    now = datetime(2026, 4, 1, 10, 0, tzinfo=dt_timezone.utc)
    link, _ = save_mega_link_schedule(
        owner,
        link_id=link.pk,
        preferred_day=15,
        time_zone="UTC",
        desired_enabled=True,
        now_utc=now,
    )

    exec_1 = request_manual_mega_test(owner, link_id=link.pk)

    # Active manual test blocks verification request
    with pytest.raises(VerificationAlreadyInProgressError):
        request_mega_link_verification(owner, link_id=link.pk)

    # Disabling schedule does NOT cancel queued manual test
    disable_mega_link_schedule(owner, link_id=link.pk)
    exec_1.refresh_from_db()
    assert exec_1.status == Execution.STATUS_QUEUED
    assert exec_1.overall_outcome == Execution.OUTCOME_PENDING

    # Updating credentials cancels queued manual test as credentials_superseded
    with override_settings(
        CREDENTIAL_PUBLIC_KEY=public_b64,
        CREDENTIAL_KEY_VERSION="kv-f05-2",
    ):
        link = update_mega_link_credentials(
            owner,
            link_id=link.pk,
            new_password="CanaryLifecycleUpdated!2026",
        )
    exec_1.refresh_from_db()
    assert exec_1.status == Execution.STATUS_CANCELLED
    assert exec_1.overall_outcome == Execution.OUTCOME_CANCELLED
    assert exec_1.failure_code == "credentials_superseded"
    assert exec_1.finished_at is not None

    # Re-verify, queue another manual test, then remove_mega_link deletes link & execution cleanly
    _verify_link(owner, link, private_b64=private_b64)
    exec_2 = request_manual_mega_test(owner, link_id=link.pk)
    assert Execution.objects.filter(pk=exec_2.pk).exists()
    remove_mega_link(owner, link_id=link.pk)
    assert not Execution.objects.filter(pk=exec_2.pk).exists()


@pytest.mark.django_db(transaction=True)
def test_concurrent_duplicate_request_manual_mega_test_allows_at_most_one():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    link = _create_link(owner, public_b64, email="concurrent-f05@example.test")
    _verify_link(owner, link, private_b64=private_b64)

    barrier = threading.Barrier(2)

    def _call() -> Execution | ManualTestAlreadyInProgressError:
        close_old_connections()
        try:
            barrier.wait(timeout=5)
            try:
                return request_manual_mega_test(owner, link_id=link.pk)
            except ManualTestAlreadyInProgressError as exc:
                return exc
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_call)
        f2 = pool.submit(_call)
        r1 = f1.result()
        r2 = f2.result()

    successes = [r for r in (r1, r2) if isinstance(r, Execution)]
    conflicts = [r for r in (r1, r2) if isinstance(r, ManualTestAlreadyInProgressError)]
    assert len(successes) == 1
    assert len(conflicts) == 1
    assert (
        Execution.objects.filter(
            link=link,
            kind=Execution.KIND_MANUAL_TEST,
            status=Execution.STATUS_QUEUED,
        ).count()
        == 1
    )


@pytest.mark.django_db
def test_latest_executions_by_link_id_single_query_and_preserves_existing_contracts(
    django_assert_num_queries,
):
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    link_a = _create_link(owner, public_b64, email="latest-f05-a@example.test")
    link_b = _create_link(owner, public_b64, email="latest-f05-b@example.test")
    link_c = _create_link(owner, public_b64, email="latest-f05-c@example.test")
    _verify_link(owner, link_a, private_b64=private_b64)

    with django_assert_num_queries(0):
        assert latest_executions_by_link_id([]) == ({}, {})
        assert latest_executions_by_link_id(set()) == ({}, {})

    t0 = datetime(2026, 3, 15, 9, 0, tzinfo=dt_timezone.utc)
    old_sched_a = Execution.objects.create(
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
    Execution.objects.filter(pk=old_sched_a.pk).update(created_at=t0)

    new_sched_a = Execution.objects.create(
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
    Execution.objects.filter(pk=new_sched_a.pk).update(
        created_at=t0 + timedelta(days=32)
    )

    old_manual_a = Execution.objects.create(
        link=link_a,
        kind=Execution.KIND_MANUAL_TEST,
        credential_version=1,
        status=Execution.STATUS_COMPLETED,
        signin_outcome=Execution.SIGNIN_REJECTED,
        signout_outcome=Execution.SIGNOUT_NOT_ATTEMPTED,
        overall_outcome=Execution.OUTCOME_FAILED,
        failure_code="invalid_credentials",
    )
    Execution.objects.filter(pk=old_manual_a.pk).update(
        created_at=t0 + timedelta(days=10)
    )

    new_manual_a = Execution.objects.create(
        link=link_a,
        kind=Execution.KIND_MANUAL_TEST,
        credential_version=1,
        status=Execution.STATUS_COMPLETED,
        signin_outcome=Execution.SIGNIN_CONFIRMED,
        signout_outcome=Execution.SIGNOUT_CONFIRMED,
        overall_outcome=Execution.OUTCOME_SUCCESSFUL,
    )
    Execution.objects.filter(pk=new_manual_a.pk).update(
        created_at=t0 + timedelta(days=40)
    )

    only_manual_b = Execution.objects.create(
        link=link_b,
        kind=Execution.KIND_MANUAL_TEST,
        credential_version=1,
        status=Execution.STATUS_QUEUED,
    )
    Execution.objects.filter(pk=only_manual_b.pk).update(
        created_at=t0 + timedelta(days=20)
    )

    with (
        connection.execute_wrapper(_assert_no_ciphertext_query),
        django_assert_num_queries(1),
    ):
        sched_map, manual_map = latest_executions_by_link_id(
            [link_a.pk, link_b.pk, link_c.pk]
        )

    assert set(sched_map.keys()) == {link_a.pk}
    assert sched_map[link_a.pk].pk == new_sched_a.pk
    assert set(manual_map.keys()) == {link_a.pk, link_b.pk}
    assert manual_map[link_a.pk].pk == new_manual_a.pk
    assert manual_map[link_b.pk].pk == only_manual_b.pk

    # Preserve existing contracts
    with django_assert_num_queries(1):
        legacy_sched = latest_scheduled_executions_by_link_id(
            [link_a.pk, link_b.pk, link_c.pk]
        )
    assert set(legacy_sched.keys()) == {link_a.pk}
    assert legacy_sched[link_a.pk].pk == new_sched_a.pk

    with django_assert_num_queries(2):
        dashboard_rows = list_owner_mega_links_for_dashboard(owner)
    assert len(dashboard_rows) == 3
    assert all(len(row) == 3 for row in dashboard_rows)


def _login_owner(client: Client) -> None:
    resp = client.post(
        "/login/",
        {"username": OWNER_USERNAME, "password": OWNER_PASSWORD},
    )
    assert resp.status_code == 302
    assert resp["Location"] == "/dashboard/"


@pytest.mark.django_db
def test_link_manual_test_view_route_smoke(client: Client):
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    link_verified = _create_link(owner, public_b64, email="route-ok@example.test")
    _verify_link(owner, link_verified, private_b64=private_b64)
    link_pending = _create_link(owner, public_b64, email="route-pend@example.test")

    _login_owner(client)

    url_verified = reverse("mega_link_test", kwargs={"link_id": link_verified.pk})
    assert url_verified == f"/mega/links/{link_verified.pk}/test/"

    resp_ok = client.post(url_verified)
    assert resp_ok.status_code == 302
    assert resp_ok["Location"] == "/dashboard/?mega=manual_test_queued"
    assert Execution.objects.filter(
        link=link_verified,
        kind=Execution.KIND_MANUAL_TEST,
        status=Execution.STATUS_QUEUED,
    ).exists()

    # Duplicate POST hits 409 Conflict
    resp_overlap = client.post(url_verified)
    assert resp_overlap.status_code == 409

    # Unverified link hits 409 Conflict
    url_pending = reverse("mega_link_test", kwargs={"link_id": link_pending.pk})
    resp_blocked = client.post(url_pending)
    assert resp_blocked.status_code == 409
