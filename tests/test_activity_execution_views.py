import base64
import logging
import uuid
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client, RequestFactory, override_settings
from nacl.public import PrivateKey

from megalogin.accounts.models import Owner
from megalogin.accounts.views import (
    build_dashboard_context,
    build_mega_link_display_entry,
)
from megalogin.activity.models import Execution, Schedule
from megalogin.activity.services import (
    enable_mega_link_schedule,
    save_mega_link_schedule,
)
from megalogin.activity.worker_service import (
    process_scheduled_mega_runs,
    reconcile_stale_executions,
)
from megalogin.mega.models import MegaCredential, MegaLink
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


OWNER_USERNAME = "owner-exec-views"
OWNER_PASSWORD = "Canary-Owner-Exec-Pass-2026!"
OTHER_PASSWORD = "Other-Exec-User-Pass-4321!"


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
        username="unrelated-exec-user",
        password=OTHER_PASSWORD,
    )


@pytest.fixture
def other_superuser(db):
    return User.objects.create_superuser(
        username="unrelated-exec-admin",
        email="exec-admin@example.invalid",
        password=OTHER_PASSWORD,
    )


def _create_link(
    owner: Owner,
    public_b64: str,
    *,
    email: str = "Exec.Owner@Example.TEST",
    password: str = "Canary-Exec-Mega-Secret-1111!",
    key_version: str = "kv-exec-v1",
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


def _verify_and_schedule_link(
    owner: Owner,
    public_b64: str,
    private_b64: str,
    *,
    email: str,
    password: str = "Canary-Exec-Mega-Secret-1111!",
    preferred_day: int = 15,
    time_zone: str = "America/New_York",
    now_utc: datetime = datetime(2026, 4, 1, 10, 0, tzinfo=dt_timezone.utc),
) -> tuple[MegaLink, Schedule]:
    link = _create_link(owner, public_b64, email=email, password=password)
    request_mega_link_verification(owner, link_id=link.pk)
    process_queued_verifications(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED),
        link_id=link.pk,
    )
    return save_mega_link_schedule(
        owner,
        link_id=link.pk,
        preferred_day=preferred_day,
        time_zone=time_zone,
        desired_enabled=True,
        now_utc=now_utc,
    )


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


@pytest.mark.django_db
def test_anonymous_and_non_owner_cannot_access_dashboard_execution_details(
    client, owner, keypair_b64, other_user, other_superuser
):
    public_b64, private_b64 = keypair_b64
    link, sched = _verify_and_schedule_link(
        owner,
        public_b64,
        private_b64,
        email="Private.Exec@Example.TEST",
    )
    assert sched.next_due_at is not None
    process_scheduled_mega_runs(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED),
        link_id=link.pk,
        now_utc=sched.next_due_at,
    )

    anon_resp = client.get("/dashboard/")
    assert anon_resp.status_code == 302
    assert anon_resp["Location"] == "/login/"
    assert "no-store" in anon_resp["Cache-Control"]
    anon_body = anon_resp.content.decode()
    assert link.display_identifier not in anon_body
    assert "Latest scheduled run" not in anon_body

    for non_owner in (other_user, other_superuser):
        client.force_login(non_owner)
        forbidden_resp = client.get("/dashboard/")
        assert forbidden_resp.status_code == 403
        assert "no-store" in forbidden_resp["Cache-Control"]
        forbidden_body = forbidden_resp.content.decode()
        assert forbidden_body == "Access denied."
        assert link.display_identifier not in forbidden_body
        assert "Latest scheduled run" not in forbidden_body


@pytest.mark.django_db
def test_dashboard_renders_scheduled_successful_in_progress_missed_and_queued(
    client, owner_user, owner, keypair_b64
):
    public_b64, private_b64 = keypair_b64
    _login_owner(client)

    now_init = datetime(2026, 4, 1, 10, 0, tzinfo=dt_timezone.utc)
    link_ok, sched_ok = _verify_and_schedule_link(
        owner,
        public_b64,
        private_b64,
        email="exec-success@example.test",
        preferred_day=15,
        time_zone="America/New_York",
        now_utc=now_init,
    )
    link_missed, sched_missed = _verify_and_schedule_link(
        owner,
        public_b64,
        private_b64,
        email="exec-missed@example.test",
        preferred_day=10,
        time_zone="Asia/Tokyo",
        now_utc=now_init,
    )
    link_prog, sched_prog = _verify_and_schedule_link(
        owner,
        public_b64,
        private_b64,
        email="exec-inprogress@example.test",
        preferred_day=20,
        time_zone="UTC",
        now_utc=now_init,
    )
    link_queued, sched_queued = _verify_and_schedule_link(
        owner,
        public_b64,
        private_b64,
        email="exec-queued@example.test",
        preferred_day=25,
        time_zone="UTC",
        now_utc=now_init,
    )

    assert sched_ok.next_due_at is not None
    process_scheduled_mega_runs(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED),
        link_id=link_ok.pk,
        now_utc=sched_ok.next_due_at,
    )

    assert sched_missed.next_due_at is not None
    # Next local calendar day in Asia/Tokyo (2026-04-11 00:00 JST = 2026-04-10 15:00 UTC)
    process_scheduled_mega_runs(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED),
        link_id=link_missed.pk,
        now_utc=datetime(2026, 4, 23, 16, 0, tzinfo=dt_timezone.utc),
    )

    assert sched_prog.next_due_at is not None
    MegaLink.objects.filter(pk=link_prog.pk).update(
        automation_state=MegaLink.AUTOMATION_IN_PROGRESS
    )
    Execution.objects.create(
        link=link_prog,
        kind=Execution.KIND_SCHEDULED,
        effective_local_period="2026-04",
        due_at=sched_prog.next_due_at,
        credential_version=1,
        schedule_revision=sched_prog.schedule_revision,
        status=Execution.STATUS_RUNNING,
        claim_token=uuid.uuid4(),
        claimed_at=sched_prog.next_due_at,
    )

    assert sched_queued.next_due_at is not None
    Execution.objects.create(
        link=link_queued,
        kind=Execution.KIND_SCHEDULED,
        effective_local_period="2026-04",
        due_at=sched_queued.next_due_at,
        credential_version=1,
        schedule_revision=sched_queued.schedule_revision,
        status=Execution.STATUS_QUEUED,
    )

    with connection.execute_wrapper(_assert_no_ciphertext_query):
        dash = client.get("/dashboard/")
    assert dash.status_code == 200
    assert "no-store" in dash["Cache-Control"]
    html = dash.content.decode()

    # 1. Successful link: Scheduled, updated Last successful scheduled run, next month planned, simulated copy
    ok_card = _card_for(html, "exec-success@example.test")
    ok_auto = _dd_text(ok_card, "Automation")
    assert "Scheduled" in ok_auto
    assert (
        "Simulated monthly scheduling is active (MEGA_MODE=simulated, zero live MEGA calls). "
        "Live MEGA execution remains off pending policy confirmation (V-03); for now, sign in to MEGA manually."
        in ok_auto
    )
    ok_sched = _dd_text(ok_card, "Monthly schedule")
    assert "Scheduled (simulated)" in ok_sched
    assert "2026-05-23 01:00 (UTC+08:00) · 2026-05-22 17:00 UTC" in ok_sched
    assert "Period 2026-05" in ok_sched
    ok_last = _dd_text(ok_card, "Last successful scheduled run")
    assert "2026-04-23 01:00 (UTC+08:00) · 2026-04-22 17:00 UTC" in ok_last
    ok_exec = _dd_text(ok_card, "Latest scheduled run")
    assert "Scheduled run successful" in ok_exec
    assert "Successful" in ok_exec
    assert "2026-04-23 01:00 (UTC+08:00) · 2026-04-22 17:00 UTC" in ok_exec
    assert "Period 2026-04" in ok_exec
    assert "MEGA_MODE=simulated" in ok_exec
    assert "Sign-in: Confirmed" in ok_exec
    assert "Sign-out: Confirmed" in ok_exec
    assert "alert-success" in ok_exec
    assert "does not prove MEGA inactivity credit" in ok_exec
    assert "Live MEGA remains disabled in Phase 5" in ok_exec
    assert 'href="https://mega.nz/login"' not in ok_exec

    # 2. Missed link: Missed, not attempted stages, next month kept, None yet last run, manual MEGA link
    missed_card = _card_for(html, "exec-missed@example.test")
    assert "Scheduled" in _dd_text(missed_card, "Automation")
    missed_sched = _dd_text(missed_card, "Monthly schedule")
    assert "2026-05-23 01:00 (UTC+08:00) · 2026-05-22 17:00 UTC" in missed_sched
    assert "None yet" in _dd_text(missed_card, "Last successful scheduled run")
    missed_exec = _dd_text(missed_card, "Latest scheduled run")
    assert "Missed" in missed_exec
    assert "Period 2026-04" in missed_exec
    assert "Sign-in: Not attempted" in missed_exec
    assert "Sign-out: Not attempted" in missed_exec
    assert 'role="alert"' in missed_exec
    assert "calendar day elapsed" in missed_exec
    assert "no catch-up" in missed_exec.lower()
    assert 'href="https://mega.nz/login"' in missed_exec
    assert 'rel="noopener noreferrer"' in missed_exec

    # 3. In progress link: Automation In progress + guidance, Monthly schedule Run in progress, Latest scheduled run In progress
    prog_card = _card_for(html, "exec-inprogress@example.test")
    prog_auto = _dd_text(prog_card, "Automation")
    assert "In progress" in prog_auto
    assert (
        "A simulated scheduled MEGA run is currently in progress (MEGA_MODE=simulated, zero live MEGA calls). "
        "Live MEGA execution remains off in Phase 5; for now, sign in to MEGA manually."
        in prog_auto
    )
    assert "Run in progress (simulated)" in _dd_text(prog_card, "Monthly schedule")
    prog_exec = _dd_text(prog_card, "Latest scheduled run")
    assert "Scheduled run in progress" in prog_exec
    assert "In progress" in prog_exec
    assert "Sign-in: Not attempted" in prog_exec
    assert "Sign-out: Not attempted" in prog_exec

    # 4. Queued link
    queued_card = _card_for(html, "exec-queued@example.test")
    queued_exec = _dd_text(queued_card, "Latest scheduled run")
    assert "Scheduled run queued" in queued_exec
    assert "Queued" in queued_exec
    assert "Sign-in: Not attempted" in queued_exec
    assert "Sign-out: Not attempted" in queued_exec


@pytest.mark.django_db
def test_dashboard_renders_all_paused_reasons_and_adverse_outcomes(
    client, owner_user, owner, keypair_b64
):
    public_b64, private_b64 = keypair_b64
    _login_owner(client)
    now_init = datetime(2026, 4, 1, 10, 0, tzinfo=dt_timezone.utc)

    paused_specs = [
        ("paused-mfa@example.test", SimulatedScenario.MFA_REQUIRED),
        ("paused-signout-fail@example.test", SimulatedScenario.SIGNOUT_FAILED),
        ("paused-signout-unconf@example.test", SimulatedScenario.SIGNOUT_UNCONFIRMED),
        ("paused-invalid-cred@example.test", SimulatedScenario.INVALID_CREDENTIALS),
        ("paused-mismatch@example.test", SimulatedScenario.ACCOUNT_MISMATCH),
    ]
    links: dict[str, MegaLink] = {}
    for email, scenario in paused_specs:
        link, sched = _verify_and_schedule_link(
            owner,
            public_b64,
            private_b64,
            email=email,
            now_utc=now_init,
        )
        assert sched.next_due_at is not None
        process_scheduled_mega_runs(
            private_key_b64=private_b64,
            adapter=SimulatedMegaAdapter(default_scenario=scenario),
            link_id=link.pk,
            now_utc=sched.next_due_at,
        )
        links[email] = link

    # Worker interrupted (stale running execution)
    link_interrupted, sched_interrupted = _verify_and_schedule_link(
        owner,
        public_b64,
        private_b64,
        email="paused-interrupted@example.test",
        now_utc=now_init,
    )
    assert sched_interrupted.next_due_at is not None
    Execution.objects.create(
        link=link_interrupted,
        kind=Execution.KIND_SCHEDULED,
        effective_local_period="2026-04",
        due_at=sched_interrupted.next_due_at,
        credential_version=1,
        schedule_revision=sched_interrupted.schedule_revision,
        status=Execution.STATUS_RUNNING,
        claim_token=uuid.uuid4(),
        claimed_at=sched_interrupted.next_due_at,
    )
    reconcile_stale_executions(
        now_utc=sched_interrupted.next_due_at + timedelta(minutes=30),
        max_age_seconds=900,
        link_id=link_interrupted.pk,
    )

    # Transient provider_error, network_error, and unknown_error stay Scheduled
    for email, scenario in [
        ("transient-provider@example.test", SimulatedScenario.PROVIDER_ERROR),
        ("transient-network@example.test", SimulatedScenario.NETWORK_ERROR),
        ("transient-unknown@example.test", SimulatedScenario.UNKNOWN_ERROR),
    ]:
        link_t, sched_t = _verify_and_schedule_link(
            owner,
            public_b64,
            private_b64,
            email=email,
            now_utc=now_init,
        )
        assert sched_t.next_due_at is not None
        process_scheduled_mega_runs(
            private_key_b64=private_b64,
            adapter=SimulatedMegaAdapter(default_scenario=scenario),
            link_id=link_t.pk,
            now_utc=sched_t.next_due_at,
        )

    # Crypto decryption failure -> Credential check failed + Paused
    link_crypto, sched_crypto = _verify_and_schedule_link(
        owner,
        public_b64,
        private_b64,
        email="paused-crypto@example.test",
        now_utc=now_init,
    )
    _, wrong_private_b64 = _generate_keypair_b64()
    assert sched_crypto.next_due_at is not None
    process_scheduled_mega_runs(
        private_key_b64=wrong_private_b64,
        adapter=SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED),
        link_id=link_crypto.pk,
        now_utc=sched_crypto.next_due_at,
    )

    # Crypto binding mismatch -> Credential check failed + Paused
    link_binding, sched_binding = _verify_and_schedule_link(
        owner,
        public_b64,
        private_b64,
        email="paused-binding@example.test",
        now_utc=now_init,
    )
    crypto_cred = MegaCredential.objects.get(link=link_crypto)
    MegaCredential.objects.filter(link=link_binding).update(
        ciphertext=bytes(crypto_cred.ciphertext)
    )
    assert sched_binding.next_due_at is not None
    process_scheduled_mega_runs(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED),
        link_id=link_binding.pk,
        now_utc=sched_binding.next_due_at,
    )

    # Account mismatch + unconfirmed sign-out -> Pending verification + Paused + alert
    link_mismatch_unconf, sched_mismatch_unconf = _verify_and_schedule_link(
        owner,
        public_b64,
        private_b64,
        email="paused-mismatch-unconf@example.test",
        now_utc=now_init,
    )

    class _MismatchUnconfirmedAdapter:
        def sign_in(self, *, account_identifier: str, secret: str) -> SignInResult:
            return SignInResult(
                outcome=SignInOutcome.CONFIRMED,
                account_identifier="wrong-account@example.test",
                session_handle="sim-sess-mismatch-unconf",
            )

        def sign_out(self, *, session_handle: str) -> SignOutResult:
            return SignOutResult(
                outcome=SignOutOutcome.UNCONFIRMED,
                failure_code="signout_unconfirmed",
            )

    assert sched_mismatch_unconf.next_due_at is not None
    process_scheduled_mega_runs(
        private_key_b64=private_b64,
        adapter=_MismatchUnconfirmedAdapter(),
        link_id=link_mismatch_unconf.pk,
        now_utc=sched_mismatch_unconf.next_due_at,
    )

    with connection.execute_wrapper(_assert_no_ciphertext_query):
        dash = client.get("/dashboard/")
    assert dash.status_code == 200
    html = dash.content.decode()

    # Verify each Paused reason is explicit, distinct, and includes Phase 5 simulated paused copy
    mfa_card = _card_for(html, "paused-mfa@example.test")
    mfa_auto = _dd_text(mfa_card, "Automation")
    assert "Paused" in mfa_auto
    assert "authentication challenge" in mfa_auto.lower()
    assert (
        "Simulated scheduling is paused (MEGA_MODE=simulated); live MEGA execution remains off in Phase 5."
        in mfa_auto
    )
    assert "Enable schedule" not in mfa_card
    mfa_exec = _dd_text(mfa_card, "Latest scheduled run")
    assert "MFA or challenge required" in mfa_exec
    assert "Failed" in mfa_exec
    assert "Sign-in: Authentication required" in mfa_exec
    assert "Sign-out: Not attempted" in mfa_exec
    assert 'href="https://mega.nz/login"' in mfa_exec

    so_fail_card = _card_for(html, "paused-signout-fail@example.test")
    so_fail_auto = _dd_text(so_fail_card, "Automation")
    assert "Paused" in so_fail_auto
    assert "immediate sign-out failed" in so_fail_auto.lower()
    assert "review active mega sessions" in so_fail_auto.lower()
    assert (
        "Simulated scheduling is paused (MEGA_MODE=simulated); live MEGA execution remains off in Phase 5."
        in so_fail_auto
    )
    assert "Enable schedule" in so_fail_card
    so_fail_exec = _dd_text(so_fail_card, "Latest scheduled run")
    assert "Session closure not confirmed" in so_fail_exec
    assert "Partial" in so_fail_exec
    assert "Sign-in: Confirmed" in so_fail_exec
    assert "Sign-out: Failed" in so_fail_exec
    assert 'role="alert"' in so_fail_exec
    assert "session may still be open" in so_fail_exec.lower()
    assert 'href="https://mega.nz/login"' in so_fail_exec

    so_unconf_card = _card_for(html, "paused-signout-unconf@example.test")
    so_unconf_auto = _dd_text(so_unconf_card, "Automation")
    assert "Paused" in so_unconf_auto
    assert "closure could not be confirmed" in so_unconf_auto.lower()
    assert so_unconf_auto != so_fail_auto
    assert (
        "Simulated scheduling is paused (MEGA_MODE=simulated); live MEGA execution remains off in Phase 5."
        in so_unconf_auto
    )
    assert "Enable schedule" in so_unconf_card
    so_unconf_exec = _dd_text(so_unconf_card, "Latest scheduled run")
    assert "Session closure not confirmed" in so_unconf_exec
    assert "Unconfirmed" in so_unconf_exec
    assert "Sign-in: Confirmed" in so_unconf_exec
    assert "Sign-out: Unconfirmed" in so_unconf_exec
    assert 'role="alert"' in so_unconf_exec
    assert 'href="https://mega.nz/login"' in so_unconf_exec

    inv_card = _card_for(html, "paused-invalid-cred@example.test")
    inv_auto = _dd_text(inv_card, "Automation")
    assert "Paused" in inv_auto
    assert "rejected the stored credentials" in inv_auto.lower()
    assert "update credentials" in inv_auto.lower()
    assert "Enable schedule" not in inv_card
    inv_exec = _dd_text(inv_card, "Latest scheduled run")
    assert "Credentials rejected" in inv_exec
    assert "Failed" in inv_exec
    assert "Sign-in: Rejected" in inv_exec
    assert "Sign-out: Not attempted" in inv_exec
    assert 'role="alert"' in inv_exec
    assert 'href="https://mega.nz/login"' not in inv_exec

    mismatch_card = _card_for(html, "paused-mismatch@example.test")
    mismatch_auto = _dd_text(mismatch_card, "Automation")
    assert "Paused" in mismatch_auto
    assert "expected mega account identifier" in mismatch_auto.lower()
    assert "update credentials" in mismatch_auto.lower()
    assert "Enable schedule" not in mismatch_card
    mismatch_exec = _dd_text(mismatch_card, "Latest scheduled run")
    assert "Account mismatch" in mismatch_exec
    assert "Failed" in mismatch_exec
    assert "Sign-in: Confirmed" in mismatch_exec
    assert "Sign-out: Confirmed" in mismatch_exec
    assert 'role="alert"' in mismatch_exec
    assert 'href="https://mega.nz/login"' not in mismatch_exec

    interrupted_card = _card_for(html, "paused-interrupted@example.test")
    interrupted_auto = _dd_text(interrupted_card, "Automation")
    assert "Paused" in interrupted_auto
    assert "interrupted before finishing" in interrupted_auto.lower()
    assert "review active mega sessions" in interrupted_auto.lower()
    assert "Enable schedule" in interrupted_card
    interrupted_exec = _dd_text(interrupted_card, "Latest scheduled run")
    assert "Outcome unconfirmed" in interrupted_exec
    assert "Unconfirmed" in interrupted_exec
    assert "Sign-in: Unknown" in interrupted_exec
    assert "Sign-out: Unconfirmed" in interrupted_exec
    assert 'role="alert"' in interrupted_exec
    assert "without automatic replay" in interrupted_exec.lower()
    assert 'href="https://mega.nz/login"' in interrupted_exec

    prov_card = _card_for(html, "transient-provider@example.test")
    assert "Scheduled" in _dd_text(prov_card, "Automation")
    assert "None yet" in _dd_text(prov_card, "Last successful scheduled run")
    prov_exec = _dd_text(prov_card, "Latest scheduled run")
    assert "Temporary service error" in prov_exec
    assert "Failed" in prov_exec
    assert "Sign-in: Service error" in prov_exec
    assert "Sign-out: Not attempted" in prov_exec
    assert 'href="https://mega.nz/login"' in prov_exec

    net_card = _card_for(html, "transient-network@example.test")
    assert "Scheduled" in _dd_text(net_card, "Automation")
    net_exec = _dd_text(net_card, "Latest scheduled run")
    assert "Network error" in net_exec
    assert "Failed" in net_exec
    assert "Sign-in: Service error" in net_exec
    assert 'href="https://mega.nz/login"' in net_exec

    unk_card = _card_for(html, "transient-unknown@example.test")
    assert "Scheduled" in _dd_text(unk_card, "Automation")
    unk_exec = _dd_text(unk_card, "Latest scheduled run")
    assert "Outcome unconfirmed" in unk_exec
    assert "Unconfirmed" in unk_exec
    assert "Sign-in: Unknown" in unk_exec
    assert 'href="https://mega.nz/login"' in unk_exec

    crypto_card = _card_for(html, "paused-crypto@example.test")
    crypto_auto = _dd_text(crypto_card, "Automation")
    assert "Paused" in crypto_auto
    assert (
        "Paused because stored credentials could not be checked safely." in crypto_auto
    )
    assert "update credentials and verify the account" in crypto_auto.lower()
    assert "Enable schedule" not in crypto_card
    crypto_exec = _dd_text(crypto_card, "Latest scheduled run")
    assert "Credential check failed" in crypto_exec
    assert "Failed" in crypto_exec
    assert "Sign-in: Not attempted" in crypto_exec
    assert "Sign-out: Not attempted" in crypto_exec
    assert 'href="https://mega.nz/login"' not in crypto_exec

    binding_card = _card_for(html, "paused-binding@example.test")
    binding_auto = _dd_text(binding_card, "Automation")
    assert "Paused" in binding_auto
    assert (
        "Paused because stored credentials could not be checked safely." in binding_auto
    )
    assert "update credentials and verify the account" in binding_auto.lower()
    assert "Enable schedule" not in binding_card
    binding_exec = _dd_text(binding_card, "Latest scheduled run")
    assert "Credential check failed" in binding_exec
    assert "Failed" in binding_exec
    assert "Sign-in: Not attempted" in binding_exec
    assert "Sign-out: Not attempted" in binding_exec
    assert 'href="https://mega.nz/login"' not in binding_exec

    mismatch_unconf_card = _card_for(html, "paused-mismatch-unconf@example.test")
    assert "Pending verification" in _dd_text(mismatch_unconf_card, "Verification")
    mismatch_unconf_auto = _dd_text(mismatch_unconf_card, "Automation")
    assert "Paused" in mismatch_unconf_auto
    assert "session closure was not confirmed" in mismatch_unconf_auto.lower()
    assert "update credentials" in mismatch_unconf_auto.lower()
    assert "Enable schedule" not in mismatch_unconf_card
    mismatch_unconf_exec = _dd_text(mismatch_unconf_card, "Latest scheduled run")
    assert "Account mismatch" in mismatch_unconf_exec
    assert "Failed" in mismatch_unconf_exec
    assert "Sign-in: Confirmed" in mismatch_unconf_exec
    assert "Sign-out: Unconfirmed" in mismatch_unconf_exec
    assert 'role="alert"' in mismatch_unconf_exec
    assert "session may still be open" in mismatch_unconf_exec.lower()
    assert 'href="https://mega.nz/login"' in mismatch_unconf_exec


@pytest.mark.django_db
def test_dashboard_reverified_link_after_mfa_pause_shows_enable_without_stale_guidance(
    client, owner_user, owner, keypair_b64
):
    public_b64, private_b64 = keypair_b64
    _login_owner(client)
    now_init = datetime(2026, 4, 1, 10, 0, tzinfo=dt_timezone.utc)

    # 1. MFA-paused link reverified without credential rotation -> prompt to re-enable, not reverify/update
    link_mfa, sched_mfa = _verify_and_schedule_link(
        owner,
        public_b64,
        private_b64,
        email="reverified-mfa@example.test",
        now_utc=now_init,
    )
    assert sched_mfa.next_due_at is not None
    process_scheduled_mega_runs(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(default_scenario=SimulatedScenario.MFA_REQUIRED),
        link_id=link_mfa.pk,
        now_utc=sched_mfa.next_due_at,
    )
    request_mega_link_verification(owner, link_id=link_mfa.pk)
    process_queued_verifications(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED),
        link_id=link_mfa.pk,
    )
    link_mfa.refresh_from_db()
    assert link_mfa.verification_state == MegaLink.VERIFICATION_VERIFIED
    assert (
        link_mfa.verified_credential_version == link_mfa.current_credential_version == 1
    )
    assert link_mfa.automation_state == MegaLink.AUTOMATION_PAUSED

    # 2. Account mismatch + unconfirmed sign-out reverified without rotation -> keep open-session warning
    link_mm, sched_mm = _verify_and_schedule_link(
        owner,
        public_b64,
        private_b64,
        email="reverified-mm-unconf@example.test",
        now_utc=now_init,
    )

    class _MismatchUnconfAdapter:
        def sign_in(self, *, account_identifier: str, secret: str) -> SignInResult:
            return SignInResult(
                outcome=SignInOutcome.CONFIRMED,
                account_identifier="wrong-mm@example.test",
                session_handle="sim-sess-mm-reverify",
            )

        def sign_out(self, *, session_handle: str) -> SignOutResult:
            return SignOutResult(
                outcome=SignOutOutcome.UNCONFIRMED,
                failure_code="signout_unconfirmed",
            )

    assert sched_mm.next_due_at is not None
    process_scheduled_mega_runs(
        private_key_b64=private_b64,
        adapter=_MismatchUnconfAdapter(),
        link_id=link_mm.pk,
        now_utc=sched_mm.next_due_at,
    )
    request_mega_link_verification(owner, link_id=link_mm.pk)
    process_queued_verifications(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED),
        link_id=link_mm.pk,
    )

    dash = client.get("/dashboard/")
    assert dash.status_code == 200
    html = dash.content.decode()

    mfa_card = _card_for(html, "reverified-mfa@example.test")
    assert "Verified" in _dd_text(mfa_card, "Verification")
    assert "Enable schedule" in mfa_card
    mfa_auto = _dd_text(mfa_card, "Automation")
    assert "Paused" in mfa_auto
    assert "verified" in mfa_auto.lower()
    assert "re-enable" in mfa_auto.lower()
    assert "MEGA_MODE=simulated" in mfa_auto
    assert "Phase 5" in mfa_auto
    assert "reverify" not in mfa_auto.lower()
    assert "update credentials" not in mfa_auto.lower()
    assert "verify the account" not in mfa_auto.lower()
    mfa_exec = _dd_text(mfa_card, "Latest scheduled run")
    assert "reverify" not in mfa_exec.lower()
    assert "update credentials" not in mfa_exec.lower()

    mm_card = _card_for(html, "reverified-mm-unconf@example.test")
    assert "Enable schedule" in mm_card
    mm_auto = _dd_text(mm_card, "Automation")
    assert "Paused" in mm_auto
    assert "review active mega sessions" in mm_auto.lower()
    assert "MEGA_MODE=simulated" in mm_auto


@pytest.mark.django_db
def test_dashboard_cancelled_stale_unmapped_code_and_manual_test_exclusion(
    client, owner_user, owner, keypair_b64
):
    public_b64, private_b64 = keypair_b64
    _login_owner(client)
    now_init = datetime(2026, 4, 1, 10, 0, tzinfo=dt_timezone.utc)

    # 1. Cancelled scheduled run
    link_cancel, sched_cancel = _verify_and_schedule_link(
        owner,
        public_b64,
        private_b64,
        email="exec-cancelled@example.test",
        now_utc=now_init,
    )
    assert sched_cancel.next_due_at is not None
    Execution.objects.create(
        link=link_cancel,
        kind=Execution.KIND_SCHEDULED,
        effective_local_period="2026-04",
        due_at=sched_cancel.next_due_at,
        credential_version=1,
        schedule_revision=sched_cancel.schedule_revision,
        status=Execution.STATUS_CANCELLED,
        overall_outcome=Execution.OUTCOME_CANCELLED,
        failure_code="schedule_disabled",
        finished_at=sched_cancel.next_due_at,
    )

    # 2. Stale successful execution (e.g. credential updated after scheduled run succeeded)
    link_stale_ok, sched_stale_ok = _verify_and_schedule_link(
        owner,
        public_b64,
        private_b64,
        email="exec-stale-ok@example.test",
        now_utc=now_init,
    )
    assert sched_stale_ok.next_due_at is not None
    process_scheduled_mega_runs(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED),
        link_id=link_stale_ok.pk,
        now_utc=sched_stale_ok.next_due_at,
    )
    with override_settings(
        CREDENTIAL_PUBLIC_KEY=public_b64,
        CREDENTIAL_KEY_VERSION="kv-exec-v2",
    ):
        update_mega_link_credentials(
            owner,
            link_id=link_stale_ok.pk,
            new_password="Rotated-Exec-Secret-2026!",
        )

    # 3. Stale mid-flight credential update + signout_failed preserves open-session warning
    link_stale_open, sched_stale_open = _verify_and_schedule_link(
        owner,
        public_b64,
        private_b64,
        email="exec-stale-open@example.test",
        now_utc=now_init,
    )
    assert sched_stale_open.next_due_at is not None

    class _MidFlightRotateSignoutFailAdapter:
        def sign_in(self, *, account_identifier: str, secret: str) -> SignInResult:
            del secret
            with override_settings(
                CREDENTIAL_PUBLIC_KEY=public_b64,
                CREDENTIAL_KEY_VERSION="kv-exec-v2",
            ):
                update_mega_link_credentials(
                    owner,
                    link_id=link_stale_open.pk,
                    new_password="MidFlight-Rotated-Exec-2026!",
                )
            return SignInResult(
                outcome=SignInOutcome.CONFIRMED,
                session_handle="sim-sess-midflight-exec",
                account_identifier=account_identifier,
            )

        def sign_out(self, *, session_handle: str) -> SignOutResult:
            del session_handle
            return SignOutResult(
                outcome=SignOutOutcome.FAILED,
                failure_code="signout_failed",
            )

    process_scheduled_mega_runs(
        private_key_b64=private_b64,
        adapter=_MidFlightRotateSignoutFailAdapter(),
        link_id=link_stale_open.pk,
        now_utc=sched_stale_open.next_due_at,
    )

    # 4. Unmapped failure_code canary while Paused (must never leak raw code verbatim)
    link_unmapped = _create_link(
        owner,
        public_b64,
        email="exec-unmapped@example.test",
    )
    MegaLink.objects.filter(pk=link_unmapped.pk).update(
        automation_state=MegaLink.AUTOMATION_PAUSED
    )
    Execution.objects.create(
        link=link_unmapped,
        kind=Execution.KIND_SCHEDULED,
        effective_local_period="2026-04",
        due_at=datetime(2026, 4, 15, 9, 0, tzinfo=dt_timezone.utc),
        credential_version=1,
        schedule_revision=1,
        status=Execution.STATUS_COMPLETED,
        signin_outcome=Execution.SIGNIN_UNKNOWN,
        signout_outcome=Execution.SIGNOUT_NOT_ATTEMPTED,
        overall_outcome=Execution.OUTCOME_UNCONFIRMED,
        failure_code="raw_unexpected_exec_code_canary",
        finished_at=datetime(2026, 4, 15, 9, 5, tzinfo=dt_timezone.utc),
    )

    # 5. Manual test execution only -> must NOT render Latest scheduled run
    link_manual = _create_link(owner, public_b64, email="exec-manual-only@example.test")
    Execution.objects.create(
        link=link_manual,
        kind=Execution.KIND_MANUAL_TEST,
        credential_version=1,
        status=Execution.STATUS_COMPLETED,
        signin_outcome=Execution.SIGNIN_CONFIRMED,
        signout_outcome=Execution.SIGNOUT_CONFIRMED,
        overall_outcome=Execution.OUTCOME_SUCCESSFUL,
        finished_at=datetime(2026, 4, 15, 9, 5, tzinfo=dt_timezone.utc),
    )

    with connection.execute_wrapper(_assert_no_ciphertext_query):
        dash = client.get("/dashboard/")
    assert dash.status_code == 200
    html = dash.content.decode()
    assert "raw_unexpected_exec_code_canary" not in html

    cancel_card = _card_for(html, "exec-cancelled@example.test")
    cancel_exec = _dd_text(cancel_card, "Latest scheduled run")
    assert "Cancelled" in cancel_exec
    assert "Sign-in: Not attempted" in cancel_exec
    assert "Sign-out: Not attempted" in cancel_exec
    assert "scheduling was paused" in cancel_exec.lower()

    stale_ok_card = _card_for(html, "exec-stale-ok@example.test")
    stale_ok_exec = _dd_text(stale_ok_card, "Latest scheduled run")
    assert "Superseded" in stale_ok_exec
    assert "Successful" not in stale_ok_exec
    assert "Scheduled run successful" not in stale_ok_exec
    assert "alert-success" not in stale_ok_exec
    assert "older credential version" in stale_ok_exec.lower()

    stale_open_card = _card_for(html, "exec-stale-open@example.test")
    stale_open_exec = _dd_text(stale_open_card, "Latest scheduled run")
    assert "older credential version" in stale_open_exec.lower()
    assert 'role="alert"' in stale_open_exec
    assert "session may still be open" in stale_open_exec.lower()
    assert 'href="https://mega.nz/login"' in stale_open_exec

    unmapped_card = _card_for(html, "exec-unmapped@example.test")
    assert "raw_unexpected_exec_code_canary" not in unmapped_card
    unmapped_auto = _dd_text(unmapped_card, "Automation")
    assert "Paused" in unmapped_auto
    assert "MEGA_MODE=simulated" in unmapped_auto
    unmapped_exec = _dd_text(unmapped_card, "Latest scheduled run")
    assert "Outcome unconfirmed" in unmapped_exec
    assert "Unconfirmed" in unmapped_exec
    assert "2026-04-15 09:05 UTC" in unmapped_exec
    assert 'href="https://mega.nz/login"' in unmapped_exec

    manual_card = _card_for(html, "exec-manual-only@example.test")
    assert "Latest scheduled run" not in manual_card


@pytest.mark.django_db
def test_dashboard_multi_link_card_isolation_and_strict_unverified_counts(
    client, owner_user, owner, keypair_b64, django_assert_num_queries
):
    public_b64, private_b64 = keypair_b64
    _login_owner(client)
    now_init = datetime(2026, 4, 1, 10, 0, tzinfo=dt_timezone.utc)
    dash_req = RequestFactory().get("/dashboard/")

    with connection.execute_wrapper(_assert_no_ciphertext_query):
        with django_assert_num_queries(1):
            empty_ctx = build_dashboard_context(dash_req, owner=owner)
    assert empty_ctx["mega_link_entries"] == []

    link_1, sched_1 = _verify_and_schedule_link(
        owner,
        public_b64,
        private_b64,
        email="multi-1-ok@example.test",
        preferred_day=15,
        time_zone="America/New_York",
        now_utc=now_init,
    )
    link_2, sched_2 = _verify_and_schedule_link(
        owner,
        public_b64,
        private_b64,
        email="multi-2-paused@example.test",
        preferred_day=16,
        time_zone="UTC",
        now_utc=now_init,
    )
    link_3, sched_3 = _verify_and_schedule_link(
        owner,
        public_b64,
        private_b64,
        email="multi-3-missed@example.test",
        preferred_day=10,
        time_zone="UTC",
        now_utc=now_init,
    )
    link_4 = _create_link(owner, public_b64, email="multi-4-pending@example.test")
    compat_entry = build_mega_link_display_entry(link_4, None)
    assert compat_entry.latest_execution is None
    assert (
        "Account verification (F-03)".lower()
        in compat_entry.automation_guidance_message.lower()
    )

    assert sched_1.next_due_at is not None
    process_scheduled_mega_runs(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED),
        link_id=link_1.pk,
        now_utc=sched_1.next_due_at,
    )
    assert sched_2.next_due_at is not None
    process_scheduled_mega_runs(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(
            default_scenario=SimulatedScenario.SIGNOUT_UNCONFIRMED
        ),
        link_id=link_2.pk,
        now_utc=sched_2.next_due_at,
    )
    assert sched_3.next_due_at is not None
    process_scheduled_mega_runs(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED),
        link_id=link_3.pk,
        now_utc=datetime(2026, 4, 24, 0, 0, tzinfo=dt_timezone.utc),
    )

    with connection.execute_wrapper(_assert_no_ciphertext_query):
        with django_assert_num_queries(3):
            ctx = build_dashboard_context(dash_req, owner=owner)
        dash = client.get("/dashboard/")
    assert len(ctx["mega_link_entries"]) == 4
    assert dash.status_code == 200
    html = dash.content.decode()

    cards = html.split('<article class="card">')[1:]
    assert len(cards) == 4

    card_1 = _card_for(html, "multi-1-ok@example.test")
    card_2 = _card_for(html, "multi-2-paused@example.test")
    card_3 = _card_for(html, "multi-3-missed@example.test")
    card_4 = _card_for(html, "multi-4-pending@example.test")

    assert "Scheduled" in _dd_text(card_1, "Automation")
    assert "Successful" in _dd_text(card_1, "Latest scheduled run")
    assert "None yet" not in _dd_text(card_1, "Last successful scheduled run")

    assert "Paused" in _dd_text(card_2, "Automation")
    assert "Unconfirmed" in _dd_text(card_2, "Latest scheduled run")
    assert "Enable schedule" in card_2

    assert "Scheduled" in _dd_text(card_3, "Automation")
    assert "Missed" in _dd_text(card_3, "Latest scheduled run")
    assert "None yet" in _dd_text(card_3, "Last successful scheduled run")

    assert card_4.count("Pending verification") == 1
    assert card_4.lower().count("disabled") == 1
    assert "Latest scheduled run" not in card_4
    assert "Latest verification" not in card_4
    assert "Enable schedule" not in card_4


@pytest.mark.django_db
def test_secret_canary_never_leaks_across_scheduled_runs_and_dashboard(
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
            email = f"Canary.Exec.{idx}@Example.TEST"
            secret = f"Canary-Exec-Secret-{scenario.value}-{idx}!"
            emails.append(email)
            secret_canaries.append(secret)

            link, sched = _verify_and_schedule_link(
                owner,
                public_b64,
                private_b64,
                email=email,
                password=secret,
                now_utc=now_init,
            )
            assert sched.next_due_at is not None
            process_scheduled_mega_runs(
                private_key_b64=private_b64,
                adapter=SimulatedMegaAdapter(default_scenario=scenario),
                link_id=link.pk,
                now_utc=sched.next_due_at,
            )
            responses.append(client.get("/dashboard/"))

        # Include a Missed link + worker_interrupted link in canary sweep
        missed_email = "Canary.Exec.Missed@Example.TEST"
        missed_secret = "Canary-Exec-Secret-Missed-99!"
        emails.append(missed_email)
        secret_canaries.append(missed_secret)
        link_missed, _ = _verify_and_schedule_link(
            owner,
            public_b64,
            private_b64,
            email=missed_email,
            password=missed_secret,
            preferred_day=5,
            time_zone="UTC",
            now_utc=now_init,
        )
        process_scheduled_mega_runs(
            private_key_b64=private_b64,
            adapter=SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED),
            link_id=link_missed.pk,
            now_utc=datetime(2026, 4, 24, 0, 0, tzinfo=dt_timezone.utc),
        )
        responses.append(client.get("/dashboard/"))

        interrupted_email = "Canary.Exec.Interrupted@Example.TEST"
        interrupted_secret = "Canary-Exec-Secret-Interrupted-98!"
        emails.append(interrupted_email)
        secret_canaries.append(interrupted_secret)
        link_interrupted, sched_interrupted = _verify_and_schedule_link(
            owner,
            public_b64,
            private_b64,
            email=interrupted_email,
            password=interrupted_secret,
            preferred_day=7,
            time_zone="UTC",
            now_utc=now_init,
        )
        assert sched_interrupted.next_due_at is not None
        Execution.objects.create(
            link=link_interrupted,
            kind=Execution.KIND_SCHEDULED,
            effective_local_period="2026-04",
            due_at=sched_interrupted.next_due_at,
            credential_version=1,
            schedule_revision=sched_interrupted.schedule_revision,
            status=Execution.STATUS_RUNNING,
            claim_token=uuid.uuid4(),
            claimed_at=sched_interrupted.next_due_at,
        )
        reconcile_stale_executions(
            now_utc=sched_interrupted.next_due_at + timedelta(minutes=30),
            max_age_seconds=900,
            link_id=link_interrupted.pk,
        )
        responses.append(client.get("/dashboard/"))

        # Re-enable check after signout_unconfirmed redirects cleanly without secrets
        unconf_link = MegaLink.objects.get(
            normalized_identifier="canary.exec.4@example.test"
        )
        with patch(
            "megalogin.activity.services._resolve_now_utc",
            return_value=datetime(2026, 4, 20, 10, 0, tzinfo=dt_timezone.utc),
        ):
            enable_mega_link_schedule(owner, link_id=unconf_link.pk)
        responses.append(client.get("/dashboard/?mega=schedule_enabled"))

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

    executions = list(Execution.objects.all())
    assert len(executions) == len(scenarios) + 2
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
