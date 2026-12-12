import base64
import logging
import uuid
from datetime import datetime
from datetime import timezone as dt_timezone
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client, RequestFactory, override_settings
from django.urls import reverse
from nacl.public import PrivateKey

from megalogin.accounts.models import Owner
from megalogin.accounts.views import (
    MEGA_STATUS_MESSAGES,
    build_dashboard_context,
    build_mega_link_display_entry,
)
from megalogin.activity.models import Execution, Schedule
from megalogin.activity.services import ManualTestBlockedError, save_mega_link_schedule
from megalogin.activity.worker_service import (
    process_manual_mega_tests,
    process_scheduled_mega_runs,
    reconcile_stale_executions,
)
from megalogin.mega.models import MegaCredential, MegaLink, MegaVerificationAttempt
from megalogin.mega.provider import (
    SignInOutcome,
    SignInResult,
    SignOutOutcome,
    SignOutResult,
    SimulatedMegaAdapter,
    SimulatedScenario,
)
from megalogin.mega.services import (
    create_mega_link,
    request_mega_link_verification,
    update_mega_link_credentials,
)
from megalogin.mega.worker_service import process_queued_verifications

User = get_user_model()


@pytest.fixture(autouse=True)
def _april_history_clock(monkeypatch):
    monkeypatch.setattr(
        "megalogin.activity.history.read_now",
        lambda: datetime(2026, 4, 30, tzinfo=dt_timezone.utc),
    )


OWNER_USERNAME = "owner-manual-views"
OWNER_PASSWORD = "Canary-Owner-Manual-Pass-2026!"
OTHER_PASSWORD = "Other-Manual-User-Pass-4321!"


def _generate_keypair_b64() -> tuple[str, str]:
    private_key = PrivateKey.generate()
    private_b64 = base64.b64encode(bytes(private_key)).decode("ascii")
    public_b64 = base64.b64encode(bytes(private_key.public_key)).decode("ascii")
    return public_b64, private_b64


def _assert_no_ciphertext_query(execute, sql, params, many, context):
    assert "ciphertext" not in sql.lower()
    return execute(sql, params, many, context)


@pytest.fixture
def keypair_b64() -> tuple[str, str]:
    return _generate_keypair_b64()


@pytest.fixture
def owner_user(db):
    user = User.objects.create_user(
        username=OWNER_USERNAME,
        password=OWNER_PASSWORD,
    )
    Owner.objects.create(id=Owner.SINGLETON_PK, user=user)
    return user


@pytest.fixture
def owner(owner_user) -> Owner:
    current = Owner.get_current()
    assert current is not None
    return current


@pytest.fixture
def other_user(db):
    return User.objects.create_user(
        username="unrelated-manual-user",
        password=OTHER_PASSWORD,
    )


@pytest.fixture
def other_superuser(db):
    return User.objects.create_superuser(
        username="unrelated-manual-admin",
        email="manual-admin@example.invalid",
        password=OTHER_PASSWORD,
    )


def _create_link(
    owner: Owner,
    public_b64: str,
    *,
    email: str = "Manual.Owner@Example.TEST",
    password: str = "Canary-Manual-Mega-Secret-1111!",
    key_version: str = "kv-f05-v1",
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
    public_b64: str,
    private_b64: str,
    *,
    email: str,
    password: str = "Canary-Manual-Mega-Secret-1111!",
    scenario: SimulatedScenario = SimulatedScenario.CONFIRMED,
) -> MegaLink:
    link = _create_link(owner, public_b64, email=email, password=password)
    request_mega_link_verification(owner, link_id=link.pk)
    process_queued_verifications(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(default_scenario=scenario),
        link_id=link.pk,
    )
    link.refresh_from_db()
    return link


def _verify_and_schedule_link(
    owner: Owner,
    public_b64: str,
    private_b64: str,
    *,
    email: str,
    password: str = "Canary-Manual-Mega-Secret-1111!",
    preferred_day: int = 15,
    time_zone: str = "America/New_York",
    desired_enabled: bool = True,
    now_utc: datetime = datetime(2026, 4, 1, 10, 0, tzinfo=dt_timezone.utc),
) -> tuple[MegaLink, Schedule]:
    link = _verify_link(
        owner,
        public_b64,
        private_b64,
        email=email,
        password=password,
    )
    link, sched = save_mega_link_schedule(
        owner,
        link_id=link.pk,
        preferred_day=preferred_day,
        time_zone=time_zone,
        desired_enabled=desired_enabled,
        now_utc=now_utc,
    )
    return link, sched


def _login_owner(client: Client) -> None:
    resp = client.post(
        "/login/",
        {"username": OWNER_USERNAME, "password": OWNER_PASSWORD},
    )
    assert resp.status_code == 302
    assert resp["Location"] == "/dashboard/"


def _card_for(html: str, email: str) -> str:
    cards = html.split('<article class="card">')[1:]
    matches = [card for card in cards if email in card]
    assert len(matches) == 1
    return matches[0]


def _dd_text(card: str, label: str) -> str:
    marker = f'<dt class="col-sm-4">{label}</dt>'
    assert marker in card
    after_dt = card.split(marker, 1)[1]
    assert "<dd" in after_dt and "</dd>" in after_dt
    return after_dt.split("</dd>", 1)[0]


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
def test_anonymous_and_non_owner_rejected_on_manual_test_endpoint_and_dashboard(
    client, owner, keypair_b64, other_user, other_superuser
):
    public_b64, private_b64 = keypair_b64
    link = _verify_link(
        owner,
        public_b64,
        private_b64,
        email="Private.Manual@Example.TEST",
    )
    Execution.objects.create(
        link=link,
        kind=Execution.KIND_MANUAL_TEST,
        credential_version=1,
        status=Execution.STATUS_COMPLETED,
        signin_outcome=Execution.SIGNIN_CONFIRMED,
        signout_outcome=Execution.SIGNOUT_CONFIRMED,
        overall_outcome=Execution.OUTCOME_SUCCESSFUL,
        finished_at=datetime(2026, 4, 15, 9, 5, tzinfo=dt_timezone.utc),
    )
    test_url = reverse("mega_link_test", kwargs={"link_id": link.pk})
    missing_url = reverse("mega_link_test", kwargs={"link_id": uuid.uuid4()})

    for url in (test_url, missing_url):
        for method in ("get", "post"):
            anon_resp = getattr(client, method)(url)
            assert anon_resp.status_code == 302
            assert anon_resp["Location"] == "/login/"
            assert "no-store" in anon_resp["Cache-Control"]
            assert link.display_identifier not in anon_resp.content.decode()

    anon_dash = client.get("/dashboard/")
    assert anon_dash.status_code == 302
    assert anon_dash["Location"] == "/login/"
    assert "no-store" in anon_dash["Cache-Control"]
    assert link.display_identifier not in anon_dash.content.decode()
    assert "Latest manual test" not in anon_dash.content.decode()

    for non_owner in (other_user, other_superuser):
        client.force_login(non_owner)
        for url in (test_url, missing_url):
            for method in ("get", "post"):
                resp = getattr(client, method)(url)
                assert resp.status_code == 403
                assert "no-store" in resp["Cache-Control"]
                assert resp.content.decode() == "Access denied."
                assert link.display_identifier not in resp.content.decode()
        dash_resp = client.get("/dashboard/")
        assert dash_resp.status_code == 403
        assert "no-store" in dash_resp["Cache-Control"]
        assert dash_resp.content.decode() == "Access denied."
        assert "Latest manual test" not in dash_resp.content.decode()

    assert Execution.objects.filter(kind=Execution.KIND_MANUAL_TEST).count() == 1


@pytest.mark.django_db
def test_manual_test_endpoint_csrf_method_and_404_enforcement(
    client, owner_user, owner, keypair_b64
):
    public_b64, private_b64 = keypair_b64
    link = _verify_link(
        owner,
        public_b64,
        private_b64,
        email="Csrf.Manual@Example.TEST",
    )
    test_url = reverse("mega_link_test", kwargs={"link_id": link.pk})

    csrf_client = Client(enforce_csrf_checks=True)
    dash_login = csrf_client.get("/login/")
    csrf_token = dash_login.cookies["csrftoken"].value
    login_resp = csrf_client.post(
        "/login/",
        {
            "username": OWNER_USERNAME,
            "password": OWNER_PASSWORD,
            "csrfmiddlewaretoken": csrf_token,
        },
    )
    assert login_resp.status_code == 302

    no_csrf_resp = csrf_client.post(test_url)
    assert no_csrf_resp.status_code == 403
    assert Execution.objects.count() == 0

    _login_owner(client)
    get_resp = client.get(test_url)
    assert get_resp.status_code == 405
    assert "no-store" in get_resp["Cache-Control"]

    not_found_resp = client.post(
        reverse("mega_link_test", kwargs={"link_id": uuid.uuid4()})
    )
    assert not_found_resp.status_code == 404
    assert Execution.objects.count() == 0


@pytest.mark.django_db
def test_manual_test_endpoint_returns_409_when_blocked_or_overlapping(
    client, owner_user, owner, keypair_b64
):
    public_b64, private_b64 = keypair_b64
    _login_owner(client)

    pending_link = _create_link(owner, public_b64, email="blocked-pending@example.test")
    auth_req_link = _verify_link(
        owner,
        public_b64,
        private_b64,
        email="blocked-mfa@example.test",
        scenario=SimulatedScenario.MFA_REQUIRED,
    )

    stale_link = _verify_link(
        owner, public_b64, private_b64, email="blocked-stale@example.test"
    )
    with override_settings(
        CREDENTIAL_PUBLIC_KEY=public_b64,
        CREDENTIAL_KEY_VERSION="kv-f05-v2",
    ):
        update_mega_link_credentials(
            owner,
            link_id=stale_link.pk,
            new_password="Rotated-Blocked-Pass-2026!",
        )

    for link, expected_snippet in (
        (pending_link, "verify"),
        (auth_req_link, "additional authentication"),
        (stale_link, "verify"),
    ):
        resp = client.post(reverse("mega_link_test", kwargs={"link_id": link.pk}))
        assert resp.status_code == 409
        assert "no-store" in resp["Cache-Control"]
        body = resp.content.decode()
        assert 'role="alert"' in body
        assert expected_snippet in body.lower()

    ineligible_mem_link = MegaLink(
        owner=owner,
        normalized_identifier="blocked-no-elig@example.test",
        display_identifier="blocked-no-elig@example.test",
        eligibility_confirmed_at=None,
        verification_state=MegaLink.VERIFICATION_VERIFIED,
        verified_at=datetime(2026, 4, 1, 10, 0, tzinfo=dt_timezone.utc),
        verified_credential_version=1,
        current_credential_version=1,
        credentials_updated_at=datetime(2026, 4, 1, 9, 0, tzinfo=dt_timezone.utc),
    )
    assert (
        build_mega_link_display_entry(ineligible_mem_link, None).show_test_now_button
        is False
    )
    with patch(
        "megalogin.activity.views.request_manual_mega_test",
        side_effect=ManualTestBlockedError(
            "Confirm personal account eligibility before running a manual test."
        ),
    ):
        elig_resp = client.post(
            reverse("mega_link_test", kwargs={"link_id": pending_link.pk})
        )
    assert elig_resp.status_code == 409
    assert "no-store" in elig_resp["Cache-Control"]
    elig_body = elig_resp.content.decode()
    assert 'role="alert"' in elig_body
    assert "eligibility" in elig_body.lower()

    verified_link = _verify_link(
        owner, public_b64, private_b64, email="blocked-modes@example.test"
    )
    url = reverse("mega_link_test", kwargs={"link_id": verified_link.pk})
    for bad_settings in (
        {"MEGA_LIVE_ENABLED": True},
        {"MEGA_SCHEDULING_ENABLED": True},
        {"MEGA_MODE": "live"},
    ):
        with override_settings(**bad_settings):
            resp = client.post(url)
        assert resp.status_code == 409
        assert "no-store" in resp["Cache-Control"]
        assert 'role="alert"' in resp.content.decode()
        assert "disabled" in resp.content.decode().lower()

    # Overlapping scheduled run (queued, then running)
    sched_exec = Execution.objects.create(
        link=verified_link,
        kind=Execution.KIND_SCHEDULED,
        effective_local_period="2026-04",
        due_at=datetime(2026, 4, 15, 13, 0, tzinfo=dt_timezone.utc),
        credential_version=1,
        schedule_revision=1,
        status=Execution.STATUS_QUEUED,
    )
    sched_queued_resp = client.post(url)
    assert sched_queued_resp.status_code == 409
    assert "no-store" in sched_queued_resp["Cache-Control"]
    assert (
        "scheduled mega run is currently in progress"
        in sched_queued_resp.content.decode().lower()
    )

    sched_exec.status = Execution.STATUS_RUNNING
    sched_exec.claim_token = uuid.uuid4()
    sched_exec.claimed_at = datetime(2026, 4, 15, 13, 1, tzinfo=dt_timezone.utc)
    sched_exec.save(update_fields=["status", "claim_token", "claimed_at"])
    sched_running_resp = client.post(url)
    assert sched_running_resp.status_code == 409
    assert (
        "scheduled mega run is currently in progress"
        in sched_running_resp.content.decode().lower()
    )
    sched_exec.delete()

    # Overlapping manual test (queued, then running)
    manual_exec = Execution.objects.create(
        link=verified_link,
        kind=Execution.KIND_MANUAL_TEST,
        credential_version=1,
        status=Execution.STATUS_QUEUED,
    )
    manual_queued_resp = client.post(url)
    assert manual_queued_resp.status_code == 409
    assert (
        "manual test is already in progress"
        in manual_queued_resp.content.decode().lower()
    )

    manual_exec.status = Execution.STATUS_RUNNING
    manual_exec.claim_token = uuid.uuid4()
    manual_exec.claimed_at = datetime(2026, 4, 15, 13, 2, tzinfo=dt_timezone.utc)
    manual_exec.save(update_fields=["status", "claim_token", "claimed_at"])
    manual_running_resp = client.post(url)
    assert manual_running_resp.status_code == 409
    assert (
        "manual test is already in progress"
        in manual_running_resp.content.decode().lower()
    )
    manual_exec.delete()

    # Overlapping verification attempt (queued, then running)
    attempt = MegaVerificationAttempt.objects.create(
        link=verified_link,
        credential_version=1,
        status=MegaVerificationAttempt.STATUS_QUEUED,
    )
    verif_queued_resp = client.post(url)
    assert verif_queued_resp.status_code == 409
    assert (
        "verification attempt is currently in progress"
        in verif_queued_resp.content.decode().lower()
    )

    attempt.status = MegaVerificationAttempt.STATUS_RUNNING
    attempt.claim_token = uuid.uuid4()
    attempt.claimed_at = datetime(2026, 4, 15, 13, 3, tzinfo=dt_timezone.utc)
    attempt.save(update_fields=["status", "claim_token", "claimed_at"])
    verif_running_resp = client.post(url)
    assert verif_running_resp.status_code == 409
    assert (
        "verification attempt is currently in progress"
        in verif_running_resp.content.decode().lower()
    )

    assert Execution.objects.filter(kind=Execution.KIND_MANUAL_TEST).count() == 0


@pytest.mark.django_db
def test_manual_test_endpoint_succeeds_across_schedule_states_without_touching_schedule(
    client, owner_user, owner, keypair_b64
):
    public_b64, private_b64 = keypair_b64
    _login_owner(client)
    now_init = datetime(2026, 4, 1, 10, 0, tzinfo=dt_timezone.utc)

    link_no_sched = _verify_link(
        owner, public_b64, private_b64, email="ok-no-sched@example.test"
    )
    link_disabled, sched_disabled = _verify_and_schedule_link(
        owner,
        public_b64,
        private_b64,
        email="ok-disabled-sched@example.test",
        desired_enabled=False,
        now_utc=now_init,
    )
    link_paused, sched_paused = _verify_and_schedule_link(
        owner,
        public_b64,
        private_b64,
        email="ok-paused-sched@example.test",
        desired_enabled=True,
        now_utc=now_init,
    )
    assert sched_paused.next_due_at is not None
    process_scheduled_mega_runs(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(
            default_scenario=SimulatedScenario.SIGNOUT_UNCONFIRMED
        ),
        link_id=link_paused.pk,
        now_utc=sched_paused.next_due_at,
    )
    link_paused.refresh_from_db()
    sched_paused.refresh_from_db()
    assert link_paused.automation_state == MegaLink.AUTOMATION_PAUSED

    link_enabled, sched_enabled = _verify_and_schedule_link(
        owner,
        public_b64,
        private_b64,
        email="ok-enabled-sched@example.test",
        desired_enabled=True,
        now_utc=now_init,
    )

    snapshots = {
        link_disabled.pk: _schedule_snapshot(sched_disabled),
        link_paused.pk: _schedule_snapshot(sched_paused),
        link_enabled.pk: _schedule_snapshot(sched_enabled),
    }

    with connection.execute_wrapper(_assert_no_ciphertext_query):
        for link in (link_no_sched, link_disabled, link_paused, link_enabled):
            resp = client.post(reverse("mega_link_test", kwargs={"link_id": link.pk}))
            assert resp.status_code == 302
            assert resp["Location"] == "/dashboard/?mega=manual_test_queued"
            assert "no-store" in resp["Cache-Control"]

        dash = client.get("/dashboard/?mega=manual_test_queued")
    assert dash.status_code == 200
    assert "no-store" in dash["Cache-Control"]
    html = dash.content.decode()
    assert MEGA_STATUS_MESSAGES["manual_test_queued"] in html

    for link in (link_no_sched, link_disabled, link_paused, link_enabled):
        card = _card_for(html, link.display_identifier)
        manual_dd = _dd_text(card, "Latest manual test")
        assert "Manual test queued" in manual_dd
        assert "Queued" in manual_dd
        assert "MEGA_MODE=simulated" in manual_dd
        assert "monthly schedule" in manual_dd.lower()
        assert "Sign-in: Not attempted" in manual_dd
        assert "Sign-out: Not attempted" in manual_dd
        assert "disabled>Manual test in progress</button>" in card
        assert "disabled>Reverify account</button>" in card
        assert "Latest scheduled run" not in _dd_text(card, "Latest manual test")

    for link, sched in (
        (link_disabled, sched_disabled),
        (link_paused, sched_paused),
        (link_enabled, sched_enabled),
    ):
        sched.refresh_from_db()
        assert _schedule_snapshot(sched) == snapshots[link.pk]

    link_no_sched.refresh_from_db()
    link_disabled.refresh_from_db()
    link_paused.refresh_from_db()
    link_enabled.refresh_from_db()
    assert link_no_sched.automation_state == MegaLink.AUTOMATION_DISABLED
    assert link_disabled.automation_state == MegaLink.AUTOMATION_DISABLED
    assert link_paused.automation_state == MegaLink.AUTOMATION_PAUSED
    assert link_enabled.automation_state == MegaLink.AUTOMATION_SCHEDULED


@pytest.mark.django_db
def test_dashboard_query_budget_zero_ciphertext_and_backcompat(
    client, owner_user, owner, keypair_b64, django_assert_num_queries
):
    public_b64, private_b64 = keypair_b64
    _login_owner(client)
    dash_req = RequestFactory().get("/dashboard/")

    with connection.execute_wrapper(_assert_no_ciphertext_query):
        with django_assert_num_queries(1):
            empty_ctx = build_dashboard_context(dash_req, owner=owner)
    assert empty_ctx["mega_link_entries"] == []

    now_init = datetime(2026, 4, 1, 10, 0, tzinfo=dt_timezone.utc)
    link_a, sched_a = _verify_and_schedule_link(
        owner,
        public_b64,
        private_b64,
        email="budget-a@example.test",
        now_utc=now_init,
    )
    link_b, sched_b = _verify_and_schedule_link(
        owner,
        public_b64,
        private_b64,
        email="budget-b@example.test",
        now_utc=now_init,
    )
    link_c = _create_link(owner, public_b64, email="budget-c@example.test")

    assert sched_a.next_due_at is not None
    process_scheduled_mega_runs(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED),
        link_id=link_a.pk,
        now_utc=sched_a.next_due_at,
    )
    assert sched_b.next_due_at is not None
    process_scheduled_mega_runs(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(default_scenario=SimulatedScenario.PROVIDER_ERROR),
        link_id=link_b.pk,
        now_utc=sched_b.next_due_at,
    )
    client.post(reverse("mega_link_test", kwargs={"link_id": link_a.pk}))
    client.post(reverse("mega_link_test", kwargs={"link_id": link_b.pk}))
    process_manual_mega_tests(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED),
        now_utc=datetime(2026, 4, 20, 10, 0, tzinfo=dt_timezone.utc),
    )

    with connection.execute_wrapper(_assert_no_ciphertext_query):
        with django_assert_num_queries(3):
            ctx = build_dashboard_context(dash_req, owner=owner)
        dash = client.get("/dashboard/")

    assert dash.status_code == 200
    assert len(ctx["mega_link_entries"]) == 3

    # Backward compatibility for 2, 3, and 4 positional arguments
    e2 = build_mega_link_display_entry(link_c, None)
    e3 = build_mega_link_display_entry(link_a, None, sched_a)
    e4 = build_mega_link_display_entry(link_a, None, sched_a, None)
    assert e2.latest_manual_test is None
    assert e2.show_test_now_button is False
    assert e3.show_test_now_button is True
    assert e4.latest_execution is None


@pytest.mark.django_db
def test_dashboard_renders_all_manual_test_outcomes_and_simultaneous_rows(
    client, owner_user, owner, keypair_b64
):
    public_b64, private_b64 = keypair_b64
    _login_owner(client)
    now_init = datetime(2026, 4, 1, 10, 0, tzinfo=dt_timezone.utc)

    # 1. Simultaneous Latest scheduled run + Latest manual test + Latest verification
    link_both, sched_both = _verify_and_schedule_link(
        owner,
        public_b64,
        private_b64,
        email="manual-both@example.test",
        preferred_day=15,
        time_zone="America/New_York",
        now_utc=now_init,
    )
    assert sched_both.next_due_at is not None
    process_scheduled_mega_runs(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED),
        link_id=link_both.pk,
        now_utc=sched_both.next_due_at,
    )
    client.post(reverse("mega_link_test", kwargs={"link_id": link_both.pk}))
    process_manual_mega_tests(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED),
        link_id=link_both.pk,
        now_utc=datetime(2026, 4, 16, 12, 0, tzinfo=dt_timezone.utc),
    )

    # 2. Manual-only card (no schedule, no scheduled run) -> must NOT mention Latest scheduled run
    link_manual_only = _verify_link(
        owner, public_b64, private_b64, email="manual-only-ok@example.test"
    )
    client.post(reverse("mega_link_test", kwargs={"link_id": link_manual_only.pk}))
    process_manual_mega_tests(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED),
        link_id=link_manual_only.pk,
        now_utc=datetime(2026, 4, 16, 13, 0, tzinfo=dt_timezone.utc),
    )

    # 3. Queued & Running
    link_queued = _verify_link(
        owner, public_b64, private_b64, email="manual-queued@example.test"
    )
    Execution.objects.create(
        link=link_queued,
        kind=Execution.KIND_MANUAL_TEST,
        credential_version=1,
        status=Execution.STATUS_QUEUED,
    )
    link_running = _verify_link(
        owner, public_b64, private_b64, email="manual-running@example.test"
    )
    Execution.objects.create(
        link=link_running,
        kind=Execution.KIND_MANUAL_TEST,
        credential_version=1,
        status=Execution.STATUS_RUNNING,
        claim_token=uuid.uuid4(),
        claimed_at=datetime(2026, 4, 16, 14, 0, tzinfo=dt_timezone.utc),
    )

    # 4. Cancelled
    link_cancelled = _verify_link(
        owner, public_b64, private_b64, email="manual-cancelled@example.test"
    )
    Execution.objects.create(
        link=link_cancelled,
        kind=Execution.KIND_MANUAL_TEST,
        credential_version=1,
        status=Execution.STATUS_CANCELLED,
        overall_outcome=Execution.OUTCOME_CANCELLED,
        failure_code="credentials_superseded",
        finished_at=datetime(2026, 4, 16, 14, 5, tzinfo=dt_timezone.utc),
    )

    # 5. Superseded (successful manual test followed by credential rotation)
    link_superseded = _verify_link(
        owner, public_b64, private_b64, email="manual-superseded@example.test"
    )
    client.post(reverse("mega_link_test", kwargs={"link_id": link_superseded.pk}))
    process_manual_mega_tests(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED),
        link_id=link_superseded.pk,
        now_utc=datetime(2026, 4, 16, 14, 10, tzinfo=dt_timezone.utc),
    )
    with override_settings(
        CREDENTIAL_PUBLIC_KEY=public_b64,
        CREDENTIAL_KEY_VERSION="kv-f05-v2",
    ):
        update_mega_link_credentials(
            owner,
            link_id=link_superseded.pk,
            new_password="Rotated-Manual-Superseded-2026!",
        )

    # 6. Stale mid-flight credential update + signout_failed preserves open-session warning
    link_stale_open = _verify_link(
        owner, public_b64, private_b64, email="manual-stale-open@example.test"
    )

    class _MidFlightRotateSignoutFailAdapter:
        def sign_in(self, *, account_identifier: str, secret: str) -> SignInResult:
            del secret
            with override_settings(
                CREDENTIAL_PUBLIC_KEY=public_b64,
                CREDENTIAL_KEY_VERSION="kv-f05-v2",
            ):
                update_mega_link_credentials(
                    owner,
                    link_id=link_stale_open.pk,
                    new_password="MidFlight-Rotated-Manual-2026!",
                )
            return SignInResult(
                outcome=SignInOutcome.CONFIRMED,
                session_handle="sim-sess-midflight-manual",
                account_identifier=account_identifier,
            )

        def sign_out(self, *, session_handle: str) -> SignOutResult:
            del session_handle
            return SignOutResult(
                outcome=SignOutOutcome.FAILED,
                failure_code="signout_failed",
            )

    client.post(reverse("mega_link_test", kwargs={"link_id": link_stale_open.pk}))
    process_manual_mega_tests(
        private_key_b64=private_b64,
        adapter=_MidFlightRotateSignoutFailAdapter(),
        link_id=link_stale_open.pk,
        now_utc=datetime(2026, 4, 16, 14, 15, tzinfo=dt_timezone.utc),
    )

    # 7. Adverse scenarios on scheduled links (verify pause attribution)
    adverse_cases = [
        ("manual-mfa@example.test", SimulatedScenario.MFA_REQUIRED),
        ("manual-invalid@example.test", SimulatedScenario.INVALID_CREDENTIALS),
        ("manual-so-fail@example.test", SimulatedScenario.SIGNOUT_FAILED),
        ("manual-so-unconf@example.test", SimulatedScenario.SIGNOUT_UNCONFIRMED),
        ("manual-mismatch-ok@example.test", SimulatedScenario.ACCOUNT_MISMATCH),
        ("manual-provider@example.test", SimulatedScenario.PROVIDER_ERROR),
        ("manual-network@example.test", SimulatedScenario.NETWORK_ERROR),
        ("manual-unknown@example.test", SimulatedScenario.UNKNOWN_ERROR),
    ]
    for email, scenario in adverse_cases:
        link_adv, _ = _verify_and_schedule_link(
            owner,
            public_b64,
            private_b64,
            email=email,
            now_utc=now_init,
        )
        client.post(reverse("mega_link_test", kwargs={"link_id": link_adv.pk}))
        process_manual_mega_tests(
            private_key_b64=private_b64,
            adapter=SimulatedMegaAdapter(default_scenario=scenario),
            link_id=link_adv.pk,
            now_utc=datetime(2026, 4, 16, 15, 0, tzinfo=dt_timezone.utc),
        )

    # 8. Account mismatch + unconfirmed sign-out
    link_mm_unconf, _ = _verify_and_schedule_link(
        owner,
        public_b64,
        private_b64,
        email="manual-mismatch-unconf@example.test",
        now_utc=now_init,
    )

    class _MismatchUnconfirmedAdapter:
        def sign_in(self, *, account_identifier: str, secret: str) -> SignInResult:
            del account_identifier, secret
            return SignInResult(
                outcome=SignInOutcome.CONFIRMED,
                account_identifier="wrong-manual@example.test",
                session_handle="sim-sess-mm-manual-unconf",
            )

        def sign_out(self, *, session_handle: str) -> SignOutResult:
            del session_handle
            return SignOutResult(
                outcome=SignOutOutcome.UNCONFIRMED,
                failure_code="signout_unconfirmed",
            )

    client.post(reverse("mega_link_test", kwargs={"link_id": link_mm_unconf.pk}))
    process_manual_mega_tests(
        private_key_b64=private_b64,
        adapter=_MismatchUnconfirmedAdapter(),
        link_id=link_mm_unconf.pk,
        now_utc=datetime(2026, 4, 16, 15, 5, tzinfo=dt_timezone.utc),
    )

    # 9. worker_interrupted via reconcile_stale_executions
    link_interrupted, _ = _verify_and_schedule_link(
        owner,
        public_b64,
        private_b64,
        email="manual-interrupted@example.test",
        now_utc=now_init,
    )
    Execution.objects.create(
        link=link_interrupted,
        kind=Execution.KIND_MANUAL_TEST,
        credential_version=1,
        status=Execution.STATUS_RUNNING,
        claim_token=uuid.uuid4(),
        claimed_at=datetime(2026, 4, 16, 15, 0, tzinfo=dt_timezone.utc),
    )
    reconcile_stale_executions(
        now_utc=datetime(2026, 4, 16, 15, 30, tzinfo=dt_timezone.utc),
        max_age_seconds=900,
        link_id=link_interrupted.pk,
    )

    # 10. Crypto decryption & binding errors
    link_crypto, _ = _verify_and_schedule_link(
        owner,
        public_b64,
        private_b64,
        email="manual-crypto@example.test",
        now_utc=now_init,
    )
    _, wrong_private_b64 = _generate_keypair_b64()
    client.post(reverse("mega_link_test", kwargs={"link_id": link_crypto.pk}))
    process_manual_mega_tests(
        private_key_b64=wrong_private_b64,
        adapter=SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED),
        link_id=link_crypto.pk,
        now_utc=datetime(2026, 4, 16, 15, 10, tzinfo=dt_timezone.utc),
    )

    link_binding, _ = _verify_and_schedule_link(
        owner,
        public_b64,
        private_b64,
        email="manual-binding@example.test",
        now_utc=now_init,
    )
    crypto_cred = MegaCredential.objects.get(link=link_crypto)
    MegaCredential.objects.filter(link=link_binding).update(
        ciphertext=bytes(crypto_cred.ciphertext)
    )
    client.post(reverse("mega_link_test", kwargs={"link_id": link_binding.pk}))
    process_manual_mega_tests(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED),
        link_id=link_binding.pk,
        now_utc=datetime(2026, 4, 16, 15, 15, tzinfo=dt_timezone.utc),
    )

    # 11. Unmapped failure_code canary
    link_unmapped = _verify_link(
        owner, public_b64, private_b64, email="manual-unmapped@example.test"
    )
    Execution.objects.create(
        link=link_unmapped,
        kind=Execution.KIND_MANUAL_TEST,
        credential_version=1,
        status=Execution.STATUS_COMPLETED,
        signin_outcome=Execution.SIGNIN_UNKNOWN,
        signout_outcome=Execution.SIGNOUT_NOT_ATTEMPTED,
        overall_outcome=Execution.OUTCOME_UNCONFIRMED,
        failure_code="raw_unexpected_manual_code_canary",
        finished_at=datetime(2026, 4, 16, 15, 20, tzinfo=dt_timezone.utc),
    )

    # 12. Earlier scheduled pause + later transient manual provider_error -> keeps scheduled pause reason
    link_sched_paused, sched_paused = _verify_and_schedule_link(
        owner,
        public_b64,
        private_b64,
        email="manual-preserves-sched-pause@example.test",
        now_utc=now_init,
    )
    assert sched_paused.next_due_at is not None
    process_scheduled_mega_runs(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(
            default_scenario=SimulatedScenario.SIGNOUT_UNCONFIRMED
        ),
        link_id=link_sched_paused.pk,
        now_utc=sched_paused.next_due_at,
    )
    client.post(reverse("mega_link_test", kwargs={"link_id": link_sched_paused.pk}))
    process_manual_mega_tests(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(default_scenario=SimulatedScenario.PROVIDER_ERROR),
        link_id=link_sched_paused.pk,
        now_utc=datetime(2026, 4, 16, 16, 0, tzinfo=dt_timezone.utc),
    )

    # 13. Reverified after manual MFA pause -> prompts re-enable referencing manual test
    link_reverify_manual, _ = _verify_and_schedule_link(
        owner,
        public_b64,
        private_b64,
        email="manual-reverified-mfa@example.test",
        now_utc=now_init,
    )
    client.post(reverse("mega_link_test", kwargs={"link_id": link_reverify_manual.pk}))
    process_manual_mega_tests(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(default_scenario=SimulatedScenario.MFA_REQUIRED),
        link_id=link_reverify_manual.pk,
        now_utc=datetime(2026, 4, 16, 16, 5, tzinfo=dt_timezone.utc),
    )
    request_mega_link_verification(owner, link_id=link_reverify_manual.pk)
    process_queued_verifications(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED),
        link_id=link_reverify_manual.pk,
    )

    with connection.execute_wrapper(_assert_no_ciphertext_query):
        dash = client.get("/dashboard/")
    assert dash.status_code == 200
    html = dash.content.decode()
    assert "raw_unexpected_manual_code_canary" not in html

    # Check simultaneous card
    both_card = _card_for(html, "manual-both@example.test")
    assert "Scheduled run successful" in _dd_text(both_card, "Latest scheduled run")
    both_manual = _dd_text(both_card, "Latest manual test")
    assert "Manual test successful" in both_manual
    assert "Successful" in both_manual
    assert "MEGA_MODE=simulated" in both_manual
    assert "Sign-in: Confirmed" in both_manual
    assert "Sign-out: Confirmed" in both_manual
    assert "does not prove MEGA inactivity credit" in both_manual
    assert "monthly schedule" in both_manual.lower()
    assert "Verification confirmed" in _dd_text(both_card, "Latest verification")

    # Check manual-only card never contains "Latest scheduled run"
    manual_only_card = _card_for(html, "manual-only-ok@example.test")
    assert "Latest scheduled run" not in manual_only_card
    manual_only_dd = _dd_text(manual_only_card, "Latest manual test")
    assert "Manual test successful" in manual_only_dd
    assert "alert-success" in manual_only_dd
    assert "Live MEGA remains disabled in Phase 5" in manual_only_dd
    assert "does not prove MEGA inactivity credit" in manual_only_dd
    assert "2026-04-16 13:00 UTC" in manual_only_dd
    assert 'href="https://mega.nz/login"' not in manual_only_dd

    # Queued / Running / Cancelled
    queued_dd = _dd_text(
        _card_for(html, "manual-queued@example.test"), "Latest manual test"
    )
    assert "Manual test queued" in queued_dd
    assert "Queued" in queued_dd
    assert "Sign-in: Not attempted" in queued_dd
    assert "Sign-out: Not attempted" in queued_dd

    running_dd = _dd_text(
        _card_for(html, "manual-running@example.test"), "Latest manual test"
    )
    assert "Manual test in progress" in running_dd
    assert "In progress" in running_dd
    assert "zero live MEGA calls" in running_dd

    cancel_dd = _dd_text(
        _card_for(html, "manual-cancelled@example.test"), "Latest manual test"
    )
    assert "Cancelled" in cancel_dd
    assert "credentials were updated" in cancel_dd.lower()

    # Superseded
    sup_dd = _dd_text(
        _card_for(html, "manual-superseded@example.test"), "Latest manual test"
    )
    assert "Superseded" in sup_dd
    assert "Successful" not in sup_dd
    assert "alert-success" not in sup_dd
    assert "older credential version" in sup_dd.lower()

    # Stale open-session warning
    stale_open_dd = _dd_text(
        _card_for(html, "manual-stale-open@example.test"), "Latest manual test"
    )
    assert "older credential version" in stale_open_dd.lower()
    assert 'role="alert"' in stale_open_dd
    assert "session may still be open" in stale_open_dd.lower()
    assert 'href="https://mega.nz/login"' in stale_open_dd

    # MFA
    mfa_card = _card_for(html, "manual-mfa@example.test")
    mfa_auto = _dd_text(mfa_card, "Automation")
    assert "Paused" in mfa_auto
    assert "manual test" in mfa_auto.lower()
    assert "scheduled run" not in mfa_auto.lower()
    mfa_dd = _dd_text(mfa_card, "Latest manual test")
    assert "MFA or challenge required" in mfa_dd
    assert "Failed" in mfa_dd
    assert "Sign-in: Authentication required" in mfa_dd
    assert "Sign-out: Not attempted" in mfa_dd
    assert 'href="https://mega.nz/login"' in mfa_dd

    # Invalid credentials
    inv_card = _card_for(html, "manual-invalid@example.test")
    inv_auto = _dd_text(inv_card, "Automation")
    assert "Paused" in inv_auto
    assert "manual test" in inv_auto.lower()
    inv_dd = _dd_text(inv_card, "Latest manual test")
    assert "Credentials rejected" in inv_dd
    assert "Failed" in inv_dd
    assert "Sign-in: Rejected" in inv_dd
    assert 'href="https://mega.nz/login"' not in inv_dd

    # Signout failed & unconfirmed
    so_fail_card = _card_for(html, "manual-so-fail@example.test")
    assert "manual test" in _dd_text(so_fail_card, "Automation").lower()
    so_fail_dd = _dd_text(so_fail_card, "Latest manual test")
    assert "Session closure not confirmed" in so_fail_dd
    assert "Partial" in so_fail_dd
    assert "Sign-in: Confirmed" in so_fail_dd
    assert "Sign-out: Failed" in so_fail_dd
    assert 'role="alert"' in so_fail_dd
    assert 'href="https://mega.nz/login"' in so_fail_dd

    so_unconf_card = _card_for(html, "manual-so-unconf@example.test")
    assert "manual test" in _dd_text(so_unconf_card, "Automation").lower()
    so_unconf_dd = _dd_text(so_unconf_card, "Latest manual test")
    assert "Session closure not confirmed" in so_unconf_dd
    assert "Unconfirmed" in so_unconf_dd
    assert "Sign-in: Confirmed" in so_unconf_dd
    assert "Sign-out: Unconfirmed" in so_unconf_dd
    assert 'role="alert"' in so_unconf_dd
    assert 'href="https://mega.nz/login"' in so_unconf_dd

    # Account mismatch confirmed vs unconfirmed signout
    mm_ok_card = _card_for(html, "manual-mismatch-ok@example.test")
    assert "manual test" in _dd_text(mm_ok_card, "Automation").lower()
    mm_ok_dd = _dd_text(mm_ok_card, "Latest manual test")
    assert "Account mismatch" in mm_ok_dd
    assert "Failed" in mm_ok_dd
    assert "Sign-in: Confirmed" in mm_ok_dd
    assert "Sign-out: Confirmed" in mm_ok_dd
    assert 'href="https://mega.nz/login"' not in mm_ok_dd

    mm_unconf_card = _card_for(html, "manual-mismatch-unconf@example.test")
    mm_unconf_auto = _dd_text(mm_unconf_card, "Automation")
    assert "manual test" in mm_unconf_auto.lower()
    assert "session closure was not confirmed" in mm_unconf_auto.lower()
    mm_unconf_dd = _dd_text(mm_unconf_card, "Latest manual test")
    assert "Account mismatch" in mm_unconf_dd
    assert "Failed" in mm_unconf_dd
    assert "Sign-in: Confirmed" in mm_unconf_dd
    assert "Sign-out: Unconfirmed" in mm_unconf_dd
    assert 'role="alert"' in mm_unconf_dd
    assert 'href="https://mega.nz/login"' in mm_unconf_dd

    # Transient provider/network/unknown
    prov_card = _card_for(html, "manual-provider@example.test")
    assert "Scheduled" in _dd_text(prov_card, "Automation")
    prov_dd = _dd_text(prov_card, "Latest manual test")
    assert "Temporary service error" in prov_dd
    assert "Failed" in prov_dd
    assert "Sign-in: Service error" in prov_dd
    assert "monthly schedule" in prov_dd.lower()
    assert 'href="https://mega.nz/login"' in prov_dd

    net_dd = _dd_text(
        _card_for(html, "manual-network@example.test"), "Latest manual test"
    )
    assert "Network error" in net_dd
    assert "Failed" in net_dd
    assert "Sign-in: Service error" in net_dd
    assert "monthly schedule" in net_dd.lower()
    assert 'href="https://mega.nz/login"' in net_dd

    unk_dd = _dd_text(
        _card_for(html, "manual-unknown@example.test"), "Latest manual test"
    )
    assert "Outcome unconfirmed" in unk_dd
    assert "Unconfirmed" in unk_dd
    assert "Sign-in: Unknown" in unk_dd
    assert 'href="https://mega.nz/login"' in unk_dd

    # Interrupted
    int_card = _card_for(html, "manual-interrupted@example.test")
    int_auto = _dd_text(int_card, "Automation")
    assert "Paused" in int_auto
    assert "previous manual test was interrupted" in int_auto.lower()
    int_dd = _dd_text(int_card, "Latest manual test")
    assert "Outcome unconfirmed" in int_dd
    assert "Unconfirmed" in int_dd
    assert "Sign-in: Unknown" in int_dd
    assert "Sign-out: Unconfirmed" in int_dd
    assert "not automatically replayed" in int_dd.lower()
    assert 'href="https://mega.nz/login"' in int_dd

    # Crypto decryption / binding
    for crypto_email in ("manual-crypto@example.test", "manual-binding@example.test"):
        c_card = _card_for(html, crypto_email)
        assert "manual test" in _dd_text(c_card, "Automation").lower()
        c_dd = _dd_text(c_card, "Latest manual test")
        assert "Credential check failed" in c_dd
        assert "Failed" in c_dd
        assert "Sign-in: Not attempted" in c_dd
        assert 'href="https://mega.nz/login"' not in c_dd

    # Unmapped
    unmapped_dd = _dd_text(
        _card_for(html, "manual-unmapped@example.test"), "Latest manual test"
    )
    assert "Outcome unconfirmed" in unmapped_dd
    assert "Unconfirmed" in unmapped_dd
    assert "raw_unexpected_manual_code_canary" not in unmapped_dd

    # Earlier scheduled pause not masked by later transient manual provider_error
    preserves_card = _card_for(html, "manual-preserves-sched-pause@example.test")
    preserves_auto = _dd_text(preserves_card, "Automation")
    assert "Paused" in preserves_auto
    assert "closure could not be confirmed" in preserves_auto.lower()

    # Reverified after manual MFA pause
    reverify_card = _card_for(html, "manual-reverified-mfa@example.test")
    reverify_auto = _dd_text(reverify_card, "Automation")
    assert "Paused after the previous manual test" in reverify_auto
    assert "now verified" in reverify_auto.lower()
    assert "Enable schedule" in reverify_card


@pytest.mark.django_db
def test_dashboard_button_visibility_and_disabled_state_matrix(
    client, owner_user, owner, keypair_b64
):
    public_b64, private_b64 = keypair_b64
    _login_owner(client)
    now_init = datetime(2026, 4, 1, 10, 0, tzinfo=dt_timezone.utc)

    # 1. Verified idle (no schedule) -> Test now enabled, Reverify enabled
    _verify_link(owner, public_b64, private_b64, email="btn-idle-nosched@example.test")

    # 2. Verified idle (scheduled) -> Test now enabled, Reverify enabled
    _verify_and_schedule_link(
        owner,
        public_b64,
        private_b64,
        email="btn-idle-sched@example.test",
        now_utc=now_init,
    )

    # 3. Verified with active scheduled run -> Test now disabled, Reverify disabled
    link_active_sched, sched_active = _verify_and_schedule_link(
        owner,
        public_b64,
        private_b64,
        email="btn-active-sched@example.test",
        now_utc=now_init,
    )
    assert sched_active.next_due_at is not None
    MegaLink.objects.filter(pk=link_active_sched.pk).update(
        automation_state=MegaLink.AUTOMATION_IN_PROGRESS
    )
    Execution.objects.create(
        link=link_active_sched,
        kind=Execution.KIND_SCHEDULED,
        effective_local_period="2026-04",
        due_at=sched_active.next_due_at,
        credential_version=1,
        schedule_revision=sched_active.schedule_revision,
        status=Execution.STATUS_RUNNING,
        claim_token=uuid.uuid4(),
        claimed_at=sched_active.next_due_at,
    )

    # 4. Verified with active verification -> Test now disabled, Verification in progress disabled
    link_active_verif = _verify_link(
        owner, public_b64, private_b64, email="btn-active-verif@example.test"
    )
    request_mega_link_verification(owner, link_id=link_active_verif.pk)

    # 5. Verified with active manual test -> Manual test in progress disabled, Reverify disabled
    link_active_manual = _verify_link(
        owner, public_b64, private_b64, email="btn-active-manual@example.test"
    )
    client.post(reverse("mega_link_test", kwargs={"link_id": link_active_manual.pk}))

    # 6. Pending verification -> Test now hidden, strict disabled count == 1
    _create_link(owner, public_b64, email="btn-pending@example.test")

    # 7. Authentication required -> Test now hidden
    _verify_link(
        owner,
        public_b64,
        private_b64,
        email="btn-mfa@example.test",
        scenario=SimulatedScenario.MFA_REQUIRED,
    )

    # 8. Stale credential version -> Test now hidden
    link_stale = _verify_link(
        owner, public_b64, private_b64, email="btn-stale@example.test"
    )
    with override_settings(
        CREDENTIAL_PUBLIC_KEY=public_b64,
        CREDENTIAL_KEY_VERSION="kv-f05-v2",
    ):
        update_mega_link_credentials(
            owner,
            link_id=link_stale.pk,
            new_password="Rotated-Btn-Stale-2026!",
        )

    dash = client.get("/dashboard/")
    assert dash.status_code == 200
    html = dash.content.decode()

    for email in ("btn-idle-nosched@example.test", "btn-idle-sched@example.test"):
        card = _card_for(html, email)
        assert ">Test now</button>" in card
        assert "disabled>Test now</button>" not in card
        assert ">Reverify account</button>" in card
        assert "disabled>Reverify account</button>" not in card

    active_sched_card = _card_for(html, "btn-active-sched@example.test")
    assert "disabled>Test now</button>" in active_sched_card
    assert "disabled>Reverify account</button>" in active_sched_card

    active_verif_card = _card_for(html, "btn-active-verif@example.test")
    assert "disabled>Test now</button>" in active_verif_card
    assert "disabled>Verification in progress</button>" in active_verif_card

    active_manual_card = _card_for(html, "btn-active-manual@example.test")
    assert "disabled>Manual test in progress</button>" in active_manual_card
    assert "disabled>Reverify account</button>" in active_manual_card

    pending_card = _card_for(html, "btn-pending@example.test")
    assert pending_card.count("Pending verification") == 1
    assert pending_card.lower().count("disabled") == 1
    assert "Test now" not in pending_card
    assert "/test/" not in pending_card

    mfa_card = _card_for(html, "btn-mfa@example.test")
    assert "Test now" not in mfa_card
    assert "/test/" not in mfa_card

    stale_card = _card_for(html, "btn-stale@example.test")
    assert "Test now" not in stale_card
    assert "/test/" not in stale_card


@pytest.mark.django_db
def test_secret_canary_never_leaks_across_manual_test_requests_worker_and_dashboard(
    client, owner_user, owner, keypair_b64, caplog
):
    public_b64, private_b64 = keypair_b64
    _login_owner(client)
    now_init = datetime(2026, 4, 1, 10, 0, tzinfo=dt_timezone.utc)

    scenarios = [
        SimulatedScenario.CONFIRMED,
        SimulatedScenario.INVALID_CREDENTIALS,
        SimulatedScenario.MFA_REQUIRED,
        SimulatedScenario.SIGNOUT_FAILED,
        SimulatedScenario.SIGNOUT_UNCONFIRMED,
        SimulatedScenario.PROVIDER_ERROR,
        SimulatedScenario.NETWORK_ERROR,
        SimulatedScenario.UNKNOWN_ERROR,
        SimulatedScenario.ACCOUNT_MISMATCH,
    ]
    emails: list[str] = []
    secret_canaries: list[str] = [OWNER_PASSWORD, private_b64, public_b64]
    responses = []

    with caplog.at_level(logging.INFO):
        for idx, scenario in enumerate(scenarios):
            email = f"Canary.Manual.{idx}@Example.TEST"
            secret = f"Canary-Manual-Secret-{scenario.value}-{idx}!"
            emails.append(email)
            secret_canaries.append(secret)

            link, _ = _verify_and_schedule_link(
                owner,
                public_b64,
                private_b64,
                email=email,
                password=secret,
                now_utc=now_init,
            )
            post_resp = client.post(
                reverse("mega_link_test", kwargs={"link_id": link.pk})
            )
            assert post_resp.status_code == 302
            responses.append(post_resp)
            process_manual_mega_tests(
                private_key_b64=private_b64,
                adapter=SimulatedMegaAdapter(default_scenario=scenario),
                link_id=link.pk,
                now_utc=datetime(2026, 4, 16, 10, idx, tzinfo=dt_timezone.utc),
            )
            responses.append(client.get("/dashboard/"))

        interrupted_email = "Canary.Manual.Interrupted@Example.TEST"
        interrupted_secret = "Canary-Manual-Secret-Interrupted-99!"
        emails.append(interrupted_email)
        secret_canaries.append(interrupted_secret)
        link_int, _ = _verify_and_schedule_link(
            owner,
            public_b64,
            private_b64,
            email=interrupted_email,
            password=interrupted_secret,
            now_utc=now_init,
        )
        Execution.objects.create(
            link=link_int,
            kind=Execution.KIND_MANUAL_TEST,
            credential_version=1,
            status=Execution.STATUS_RUNNING,
            claim_token=uuid.uuid4(),
            claimed_at=datetime(2026, 4, 16, 11, 0, tzinfo=dt_timezone.utc),
        )
        reconcile_stale_executions(
            now_utc=datetime(2026, 4, 16, 11, 30, tzinfo=dt_timezone.utc),
            max_age_seconds=900,
            link_id=link_int.pk,
        )
        responses.append(client.get("/dashboard/"))

    for resp in responses:
        body = resp.content.decode()
        location = resp.headers.get("Location", "")
        all_headers = "\n".join(f"{k}: {v}" for k, v in resp.headers.items())
        for secret in secret_canaries:
            assert secret not in body
            assert secret not in all_headers
            assert secret not in location
        assert "sim-sess-" not in body
        assert "sim-sess-" not in all_headers
        for email in emails:
            assert email not in location
            assert email.casefold() not in location

    executions = list(Execution.objects.filter(kind=Execution.KIND_MANUAL_TEST))
    assert len(executions) == len(scenarios) + 1
    for execution in executions:
        row_dump = " ".join(
            str(val)
            for val in (
                execution.id,
                execution.link_id,
                execution.kind,
                execution.effective_local_period,
                execution.credential_version,
                execution.schedule_revision,
                execution.status,
                execution.claim_token,
                execution.signin_outcome,
                execution.signout_outcome,
                execution.overall_outcome,
                execution.failure_code,
            )
        )
        for secret in secret_canaries:
            assert secret not in row_dump
        assert "sim-sess-" not in row_dump
        for email in emails:
            assert email not in row_dump
            assert email.casefold() not in row_dump

    security_logs = [
        record.getMessage()
        for record in caplog.records
        if record.name in ("megalogin.activity.security", "megalogin.mega.security")
    ]
    assert security_logs
    for msg in security_logs:
        for secret in secret_canaries:
            assert secret not in msg
        assert "sim-sess-" not in msg
        for email in emails:
            assert email not in msg
            assert email.casefold() not in msg
