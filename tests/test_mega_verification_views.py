import base64
import logging
import uuid

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client, override_settings
from django.utils import timezone
from nacl.public import PrivateKey

from megalogin.accounts.models import Owner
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

OWNER_USERNAME = "owner-mega-verify-views"
OWNER_PASSWORD = "Canary-Owner-Verify-Pass-2026!"
OTHER_PASSWORD = "Other-Verify-User-Pass-4321!"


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
        username="unrelated-verify-user",
        password=OTHER_PASSWORD,
    )


@pytest.fixture
def other_superuser(db):
    return User.objects.create_superuser(
        username="unrelated-verify-admin",
        email="verify-admin@example.invalid",
        password=OTHER_PASSWORD,
    )


def _create_link(
    owner: Owner,
    public_b64: str,
    *,
    email: str = "Verify.Owner@Example.TEST",
    password: str = "Canary-Verify-Mega-Secret-1111!",
    key_version: str = "kv-verify-view-1",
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


@pytest.fixture
def existing_link(owner, keypair_b64) -> MegaLink:
    public_b64, _ = keypair_b64
    return _create_link(owner, public_b64)


def _login_owner(client: Client) -> None:
    resp = client.post(
        "/login/",
        {"username": OWNER_USERNAME, "password": OWNER_PASSWORD},
    )
    assert resp.status_code == 302
    assert resp["Location"] == "/dashboard/"


@pytest.mark.django_db
@pytest.mark.parametrize("use_existing", [True, False])
@pytest.mark.parametrize("method", ["get", "post"])
def test_anonymous_access_to_verify_route_redirects_to_login(
    client, existing_link, use_existing, method
):
    target_id = existing_link.pk if use_existing else uuid.uuid4()
    response = getattr(client, method)(f"/mega/links/{target_id}/verify/")
    assert response.status_code == 302
    assert response["Location"] == "/login/"
    assert "no-store" in response["Cache-Control"]
    body = response.content.decode()
    assert existing_link.display_identifier not in body
    assert OWNER_USERNAME not in body
    assert "MEGA" not in body
    assert MegaVerificationAttempt.objects.count() == 0


@pytest.mark.django_db
@pytest.mark.parametrize("user_fixture", ["other_user", "other_superuser"])
@pytest.mark.parametrize("use_existing", [True, False])
@pytest.mark.parametrize("method", ["get", "post"])
def test_authenticated_non_owner_gets_403_on_verify_route(
    client, existing_link, request, user_fixture, use_existing, method
):
    non_owner = request.getfixturevalue(user_fixture)
    client.force_login(non_owner)
    target_id = existing_link.pk if use_existing else uuid.uuid4()

    response = getattr(client, method)(f"/mega/links/{target_id}/verify/")
    assert response.status_code == 403
    assert "no-store" in response["Cache-Control"]
    body = response.content.decode()
    assert body == "Access denied."
    assert existing_link.display_identifier not in body
    assert OWNER_USERNAME not in body
    assert MegaVerificationAttempt.objects.count() == 0


@pytest.mark.django_db
def test_verify_route_enforces_csrf_method_and_not_found(
    client, owner_user, existing_link
):
    csrf_client = Client(enforce_csrf_checks=True)
    csrf_client.force_login(owner_user)
    csrf_resp = csrf_client.post(f"/mega/links/{existing_link.pk}/verify/")
    assert csrf_resp.status_code == 403
    assert MegaVerificationAttempt.objects.count() == 0

    _login_owner(client)

    get_resp = client.get(f"/mega/links/{existing_link.pk}/verify/")
    assert get_resp.status_code == 405
    assert "no-store" in get_resp["Cache-Control"]

    missing_resp = client.post(f"/mega/links/{uuid.uuid4()}/verify/")
    assert missing_resp.status_code == 404


@pytest.mark.django_db
def test_owner_queue_running_and_duplicate_conflict_flow(
    client, owner_user, existing_link
):
    _login_owner(client)

    # Initial dashboard renders verify button without ciphertext queries
    with connection.execute_wrapper(_assert_no_ciphertext_query):
        initial_dash = client.get("/dashboard/")
    assert initial_dash.status_code == 200
    assert "no-store" in initial_dash["Cache-Control"]
    initial_html = initial_dash.content.decode()
    assert f'action="/mega/links/{existing_link.pk}/verify/"' in initial_html
    assert ">Verify account</button>" in initial_html
    assert "Latest verification" not in initial_html

    # Queue verification -> 302 with no-store
    with connection.execute_wrapper(_assert_no_ciphertext_query):
        queue_resp = client.post(f"/mega/links/{existing_link.pk}/verify/")
    assert queue_resp.status_code == 302
    assert queue_resp["Location"] == "/dashboard/?mega=verification_queued"
    assert "no-store" in queue_resp["Cache-Control"]
    attempt = MegaVerificationAttempt.objects.get(link=existing_link)
    assert attempt.status == MegaVerificationAttempt.STATUS_QUEUED

    # Dashboard shows queued status, stage labels, and disabled button without ciphertext SQL
    with connection.execute_wrapper(_assert_no_ciphertext_query):
        queued_dash = client.get("/dashboard/?mega=verification_queued")
    assert queued_dash.status_code == 200
    assert "no-store" in queued_dash["Cache-Control"]
    queued_html = queued_dash.content.decode()
    assert (
        "Verification requested. Run the verification worker to check these credentials; "
        "automation remains disabled." in queued_html
    )
    assert "Verification queued" in queued_html
    assert (
        "Waiting for the verification worker to check credential version 1."
        in queued_html
    )
    assert "Sign-in: Not attempted" in queued_html
    assert "Sign-out: Not attempted" in queued_html
    assert "disabled>Verification in progress</button>" in queued_html

    # Duplicate POST while queued -> 409 Conflict with role="alert"
    with connection.execute_wrapper(_assert_no_ciphertext_query):
        dup_queued = client.post(f"/mega/links/{existing_link.pk}/verify/")
    assert dup_queued.status_code == 409
    assert "no-store" in dup_queued["Cache-Control"]
    dup_queued_html = dup_queued.content.decode()
    assert 'role="alert"' in dup_queued_html
    assert (
        "A verification attempt is already in progress for this account."
        in dup_queued_html
    )
    assert MegaVerificationAttempt.objects.filter(link=existing_link).count() == 1

    # Running state on dashboard + duplicate POST while running -> 409 Conflict
    MegaVerificationAttempt.objects.filter(pk=attempt.pk).update(
        status=MegaVerificationAttempt.STATUS_RUNNING,
        claim_token=uuid.uuid4(),
        claimed_at=timezone.now(),
    )
    with connection.execute_wrapper(_assert_no_ciphertext_query):
        running_dash = client.get("/dashboard/")
    assert running_dash.status_code == 200
    running_html = running_dash.content.decode()
    assert "Verification in progress" in running_html
    assert "The verification worker is checking credential version 1." in running_html
    assert "disabled>Verification in progress</button>" in running_html

    dup_running = client.post(f"/mega/links/{existing_link.pk}/verify/")
    assert dup_running.status_code == 409
    assert "no-store" in dup_running["Cache-Control"]
    assert 'role="alert"' in dup_running.content.decode()
    assert MegaVerificationAttempt.objects.filter(link=existing_link).count() == 1


@pytest.mark.django_db
def test_dashboard_confirmed_verification_and_automation_still_blocked(
    client, owner_user, owner, existing_link, keypair_b64
):
    _, private_b64 = keypair_b64
    _login_owner(client)

    request_mega_link_verification(owner, link_id=existing_link.pk)
    process_queued_verifications(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED),
    )

    with connection.execute_wrapper(_assert_no_ciphertext_query):
        dash = client.get("/dashboard/")
    assert dash.status_code == 200
    assert "no-store" in dash["Cache-Control"]
    html = dash.content.decode()

    assert "Verified" in html
    assert "Disabled" in html
    assert "Sign-in: Confirmed" in html
    assert "Sign-out: Confirmed" in html
    assert (
        "Both sign-in and immediate session closure were confirmed for credential version 1. "
        "Verification alone does not establish unattended feasibility or inactivity credit."
        in html
    )
    assert (
        "Configure and enable a simulated monthly schedule below (MEGA_MODE=simulated, "
        "zero live MEGA calls). Verification alone does not establish unattended "
        "feasibility or inactivity credit. Live MEGA execution remains off pending policy "
        "confirmation (V-03). For now, sign in to MEGA manually." in html
    )
    assert ">Reverify account</button>" in html
    assert "disabled>Reverify account</button>" not in html

    # Attempting to enable automation on a verified link is still blocked (409)
    auto_resp = client.post(
        f"/mega/links/{existing_link.pk}/automation/",
        {"action": "enable"},
    )
    assert auto_resp.status_code == 409
    assert "no-store" in auto_resp["Cache-Control"]
    auto_html = auto_resp.content.decode()
    assert 'role="alert"' in auto_html
    assert (
        "Verification alone does not establish unattended feasibility or inactivity credit."
        in auto_html
    )
    existing_link.refresh_from_db()
    assert existing_link.automation_state == MegaLink.AUTOMATION_DISABLED


@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "scenario",
        "expected_verification_display",
        "expected_signin_label",
        "expected_signout_label",
        "expected_message",
        "expect_manual_mega_link",
        "expect_alert_role",
    ),
    [
        (
            SimulatedScenario.INVALID_CREDENTIALS,
            "Pending verification",
            "Rejected",
            "Not attempted",
            "MEGA rejected these credentials. Update credentials for this account and try verifying again.",
            False,
            True,
        ),
        (
            SimulatedScenario.MFA_REQUIRED,
            "Authentication required",
            "Authentication required",
            "Not attempted",
            "MEGA requested an additional authentication challenge (such as two-factor authentication). "
            "MegaLogin does not store MFA codes or authenticator seeds. Sign in directly through MEGA instead.",
            True,
            True,
        ),
        (
            SimulatedScenario.SIGNOUT_FAILED,
            "Pending verification",
            "Confirmed",
            "Failed",
            "Sign-in succeeded, but immediate session closure was not confirmed. A MEGA session may "
            "still be open—review your active sessions in MEGA directly. Verification stays blocked "
            "until both sign-in and session closure are confirmed.",
            True,
            True,
        ),
        (
            SimulatedScenario.SIGNOUT_UNCONFIRMED,
            "Pending verification",
            "Confirmed",
            "Unconfirmed",
            "Sign-in succeeded, but immediate session closure was not confirmed. A MEGA session may "
            "still be open—review your active sessions in MEGA directly. Verification stays blocked "
            "until both sign-in and session closure are confirmed.",
            True,
            True,
        ),
        (
            SimulatedScenario.ACCOUNT_MISMATCH,
            "Pending verification",
            "Confirmed",
            "Confirmed",
            "Sign-in did not confirm the expected MEGA account identifier, so verification was "
            "rejected and the opened session was closed.",
            False,
            True,
        ),
        (
            SimulatedScenario.PROVIDER_ERROR,
            "Pending verification",
            "Service error",
            "Not attempted",
            "MEGA returned a temporary service error before verification completed. Try again later "
            "or sign in directly through MEGA.",
            True,
            True,
        ),
        (
            SimulatedScenario.NETWORK_ERROR,
            "Pending verification",
            "Service error",
            "Not attempted",
            "A network error interrupted verification before it completed. Try again later or sign "
            "in directly through MEGA.",
            True,
            True,
        ),
        (
            SimulatedScenario.UNKNOWN_ERROR,
            "Pending verification",
            "Unknown",
            "Not attempted",
            "Verification ended with an unknown outcome. Do not assume the account is verified—retry "
            "or sign in directly through MEGA.",
            True,
            True,
        ),
    ],
)
def test_dashboard_renders_distinct_failure_and_warning_states(
    client,
    owner_user,
    owner,
    existing_link,
    keypair_b64,
    scenario,
    expected_verification_display,
    expected_signin_label,
    expected_signout_label,
    expected_message,
    expect_manual_mega_link,
    expect_alert_role,
):
    _, private_b64 = keypair_b64
    _login_owner(client)

    request_mega_link_verification(owner, link_id=existing_link.pk)
    process_queued_verifications(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(default_scenario=scenario),
    )

    with connection.execute_wrapper(_assert_no_ciphertext_query):
        dash = client.get("/dashboard/")
    assert dash.status_code == 200
    html = dash.content.decode()

    assert expected_verification_display in html
    assert f"Sign-in: {expected_signin_label}" in html
    assert f"Sign-out: {expected_signout_label}" in html
    assert expected_message in html
    assert ">Verify account</button>" in html
    assert "Automation is unavailable until account verification (F-03)" in html
    if expect_alert_role:
        assert 'role="alert"' in html
    if expect_manual_mega_link:
        assert 'href="https://mega.nz/login"' in html
        assert 'rel="noopener noreferrer"' in html
    else:
        assert 'href="https://mega.nz/login"' not in html

    existing_link.refresh_from_db()
    assert existing_link.verification_state != MegaLink.VERIFICATION_VERIFIED


def _card_for(html: str, email: str) -> str:
    cards = html.split('<article class="card">')[1:]
    matches = [card for card in cards if email in card]
    assert len(matches) == 1
    return matches[0]


@pytest.mark.django_db
def test_dashboard_decryption_binding_cancelled_interrupted_and_unknown_fallback(
    client, owner_user, owner, keypair_b64
):
    public_b64, private_b64 = keypair_b64
    _, wrong_private_b64 = _generate_keypair_b64()
    _login_owner(client)

    # 1. Decryption failure
    link_decrypt = _create_link(owner, public_b64, email="decrypt-fail@example.test")
    request_mega_link_verification(owner, link_id=link_decrypt.pk)
    process_queued_verifications(
        private_key_b64=wrong_private_b64,
        adapter=SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED),
        link_id=link_decrypt.pk,
    )

    # 2. Binding mismatch
    link_bind = _create_link(owner, public_b64, email="bind-fail@example.test")
    cred_decrypt = MegaCredential.objects.get(link=link_decrypt)
    MegaCredential.objects.filter(link=link_bind).update(
        ciphertext=bytes(cred_decrypt.ciphertext)
    )
    request_mega_link_verification(owner, link_id=link_bind.pk)
    process_queued_verifications(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED),
        link_id=link_bind.pk,
    )

    # 3. Cancelled by credential update
    link_cancel = _create_link(owner, public_b64, email="cancel-upd@example.test")
    request_mega_link_verification(owner, link_id=link_cancel.pk)
    with override_settings(
        CREDENTIAL_PUBLIC_KEY=public_b64,
        CREDENTIAL_KEY_VERSION="kv-verify-view-2",
    ):
        update_mega_link_credentials(
            owner,
            link_id=link_cancel.pk,
            new_password="Updated-Secret-After-Queue-2026!",
        )

    # 4. Worker interrupted + unmapped failure_code never leaks verbatim
    link_interrupted = _create_link(owner, public_b64, email="interrupted@example.test")
    MegaVerificationAttempt.objects.create(
        link=link_interrupted,
        credential_version=1,
        status=MegaVerificationAttempt.STATUS_COMPLETED,
        signin_outcome=MegaVerificationAttempt.SIGNIN_NOT_ATTEMPTED,
        signout_outcome=MegaVerificationAttempt.SIGNOUT_NOT_ATTEMPTED,
        overall_outcome=MegaVerificationAttempt.OUTCOME_UNCONFIRMED,
        failure_code="worker_interrupted",
        finished_at=timezone.now(),
    )
    link_unmapped = _create_link(owner, public_b64, email="unmapped@example.test")
    MegaVerificationAttempt.objects.create(
        link=link_unmapped,
        credential_version=1,
        status=MegaVerificationAttempt.STATUS_COMPLETED,
        signin_outcome=MegaVerificationAttempt.SIGNIN_UNKNOWN,
        signout_outcome=MegaVerificationAttempt.SIGNOUT_NOT_ATTEMPTED,
        overall_outcome=MegaVerificationAttempt.OUTCOME_UNCONFIRMED,
        failure_code="raw_unexpected_internal_code_canary",
        finished_at=timezone.now(),
    )

    html = client.get("/dashboard/").content.decode()
    assert "raw_unexpected_internal_code_canary" not in html

    decrypt_card = _card_for(html, "decrypt-fail@example.test")
    assert (
        "Stored credentials could not be verified safely. Update credentials for this account "
        "and try verifying again." in decrypt_card
    )
    assert "Sign-in: Not attempted" in decrypt_card
    assert "Sign-out: Not attempted" in decrypt_card

    bind_card = _card_for(html, "bind-fail@example.test")
    assert (
        "Stored credentials could not be verified safely. Update credentials for this account "
        "and try verifying again." in bind_card
    )
    assert "Sign-in: Not attempted" in bind_card
    assert "Sign-out: Not attempted" in bind_card

    cancel_card = _card_for(html, "cancel-upd@example.test")
    assert (
        "Previous verification attempt was cancelled because credentials were updated."
        in cancel_card
    )
    assert "Sign-in: Not attempted" in cancel_card
    assert "Sign-out: Not attempted" in cancel_card
    assert ">Verify account</button>" in cancel_card

    interrupted_card = _card_for(html, "interrupted@example.test")
    assert (
        "Verification ended with an unknown outcome. Do not assume the account is verified—retry "
        "or sign in directly through MEGA." in interrupted_card
    )
    assert "Sign-in: Not attempted" in interrupted_card
    assert "Sign-out: Not attempted" in interrupted_card
    assert 'href="https://mega.nz/login"' in interrupted_card

    unmapped_card = _card_for(html, "unmapped@example.test")
    assert (
        "Verification ended with an unknown outcome. Do not assume the account is verified—retry "
        "or sign in directly through MEGA." in unmapped_card
    )
    assert "Sign-in: Unknown" in unmapped_card
    assert "Sign-out: Not attempted" in unmapped_card
    assert "raw_unexpected_internal_code_canary" not in unmapped_card


@pytest.mark.django_db
def test_dashboard_marks_completed_older_version_attempts_stale_after_credential_rotation(
    client, owner_user, owner, keypair_b64
):
    public_b64, private_b64 = keypair_b64
    _login_owner(client)

    # 1. Confirmed v1 -> update credentials to v2 (real rotation flow where DB stale_credential_result stays False)
    link_rotated_ok = _create_link(owner, public_b64, email="rotated-ok@example.test")
    attempt_ok = request_mega_link_verification(owner, link_id=link_rotated_ok.pk)
    process_queued_verifications(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED),
        link_id=link_rotated_ok.pk,
    )
    with override_settings(
        CREDENTIAL_PUBLIC_KEY=public_b64,
        CREDENTIAL_KEY_VERSION="kv-rot-2",
    ):
        update_mega_link_credentials(
            owner,
            link_id=link_rotated_ok.pk,
            new_password="Rotated-After-Confirm-Secret-2026!",
        )

    attempt_ok.refresh_from_db()
    assert attempt_ok.status == MegaVerificationAttempt.STATUS_COMPLETED
    assert attempt_ok.stale_credential_result is False
    assert attempt_ok.credential_version == 1

    # 2. Failed v1 -> update credentials to v2 also shows stale notice
    link_rotated_fail = _create_link(
        owner, public_b64, email="rotated-fail@example.test"
    )
    attempt_fail = request_mega_link_verification(owner, link_id=link_rotated_fail.pk)
    process_queued_verifications(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(
            default_scenario=SimulatedScenario.INVALID_CREDENTIALS
        ),
        link_id=link_rotated_fail.pk,
    )
    with override_settings(
        CREDENTIAL_PUBLIC_KEY=public_b64,
        CREDENTIAL_KEY_VERSION="kv-rot-2",
    ):
        update_mega_link_credentials(
            owner,
            link_id=link_rotated_fail.pk,
            new_password="Rotated-After-Fail-Secret-2026!",
        )
    attempt_fail.refresh_from_db()
    assert attempt_fail.status == MegaVerificationAttempt.STATUS_COMPLETED
    assert attempt_fail.stale_credential_result is False

    dash = client.get("/dashboard/")
    assert dash.status_code == 200
    html = dash.content.decode()

    ok_card = _card_for(html, "rotated-ok@example.test")
    assert "Pending verification" in ok_card
    assert "Credential version 2" in ok_card
    assert "Superseded" in ok_card
    assert (
        "This result was for an older credential version and did not verify the current credentials."
        in ok_card
    )
    assert "Verification confirmed" not in ok_card
    assert "alert-success" not in ok_card
    assert (
        "Both sign-in and immediate session closure were confirmed for credential version 1."
        not in ok_card
    )
    assert ">Verify account</button>" in ok_card

    fail_card = _card_for(html, "rotated-fail@example.test")
    assert "Pending verification" in fail_card
    assert "Credential version 2" in fail_card
    assert (
        "This result was for an older credential version and did not verify the current credentials."
        in fail_card
    )
    assert (
        "MEGA rejected these credentials. Update credentials for this account and try verifying again."
        in fail_card
    )


@pytest.mark.django_db
def test_dashboard_stale_credential_results_preserve_open_session_warning(
    client, owner_user, owner, keypair_b64
):
    public_b64, private_b64 = keypair_b64
    _login_owner(client)

    # Stale result with failed signout: must show stale notice AND prominent open-session alert
    link_stale_open = _create_link(owner, public_b64, email="stale-open@example.test")
    request_mega_link_verification(owner, link_id=link_stale_open.pk)

    class _UpdateMidFlightSignoutFailAdapter:
        def sign_in(self, *, account_identifier: str, secret: str) -> SignInResult:
            del secret
            with override_settings(
                CREDENTIAL_PUBLIC_KEY=public_b64,
                CREDENTIAL_KEY_VERSION="kv-stale-2",
            ):
                update_mega_link_credentials(
                    owner,
                    link_id=link_stale_open.pk,
                    new_password="Stale-New-Secret-2026!",
                )
            return SignInResult(
                outcome=SignInOutcome.CONFIRMED,
                session_handle="sim-sess-stale-open",
                account_identifier=account_identifier,
            )

        def sign_out(self, *, session_handle: str) -> SignOutResult:
            del session_handle
            return SignOutResult(
                outcome=SignOutOutcome.FAILED,
                failure_code="signout_failed",
            )

    process_queued_verifications(
        private_key_b64=private_b64,
        adapter=_UpdateMidFlightSignoutFailAdapter(),
        link_id=link_stale_open.pk,
    )

    dash = client.get("/dashboard/")
    assert dash.status_code == 200
    html = dash.content.decode()
    assert (
        "This result was for an older credential version and did not verify the current credentials."
        in html
    )
    assert 'role="alert"' in html
    assert (
        "Sign-in succeeded, but immediate session closure was not confirmed. A MEGA session may "
        "still be open—review your active sessions in MEGA directly. Verification stays blocked "
        "until both sign-in and session closure are confirmed." in html
    )
    assert 'href="https://mega.nz/login"' in html
    link_stale_open.refresh_from_db()
    assert link_stale_open.verification_state == MegaLink.VERIFICATION_PENDING

    # Stale successful result does NOT claim current credentials are verified
    link_stale_ok = _create_link(owner, public_b64, email="stale-ok@example.test")
    MegaVerificationAttempt.objects.create(
        link=link_stale_ok,
        credential_version=1,
        status=MegaVerificationAttempt.STATUS_COMPLETED,
        signin_outcome=MegaVerificationAttempt.SIGNIN_CONFIRMED,
        signout_outcome=MegaVerificationAttempt.SIGNOUT_CONFIRMED,
        overall_outcome=MegaVerificationAttempt.OUTCOME_SUCCESSFUL,
        stale_credential_result=True,
        finished_at=timezone.now(),
    )
    MegaLink.objects.filter(pk=link_stale_ok.pk).update(current_credential_version=2)

    dash_ok = client.get("/dashboard/")
    html_ok = dash_ok.content.decode()
    stale_ok_card = _card_for(html_ok, "stale-ok@example.test")
    assert "Superseded" in stale_ok_card
    assert "Verification confirmed" not in stale_ok_card
    assert "alert-success" not in stale_ok_card
    assert (
        "Both sign-in and immediate session closure were confirmed for credential version 1."
        not in stale_ok_card
    )
    assert (
        "This result was for an older credential version and did not verify the current credentials."
        in stale_ok_card
    )


@pytest.mark.django_db
def test_dashboard_cross_link_independence_and_no_ciphertext_query(
    client, owner_user, owner, keypair_b64
):
    public_b64, private_b64 = keypair_b64
    _login_owner(client)

    link_verified = _create_link(owner, public_b64, email="indep-verified@example.test")
    link_mfa = _create_link(owner, public_b64, email="indep-mfa@example.test")
    link_pending = _create_link(owner, public_b64, email="indep-pending@example.test")

    request_mega_link_verification(owner, link_id=link_verified.pk)
    request_mega_link_verification(owner, link_id=link_mfa.pk)
    process_queued_verifications(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(
            scenarios_by_email={
                "indep-verified@example.test": SimulatedScenario.CONFIRMED,
                "indep-mfa@example.test": SimulatedScenario.MFA_REQUIRED,
            }
        ),
    )

    with connection.execute_wrapper(_assert_no_ciphertext_query):
        dash = client.get("/dashboard/")
    assert dash.status_code == 200
    html = dash.content.decode()

    # Split rendered cards by article boundary to confirm per-link state isolation
    cards = html.split('<article class="card">')[1:]
    assert len(cards) == 3

    verified_card = next(c for c in cards if "indep-verified@example.test" in c)
    mfa_card = next(c for c in cards if "indep-mfa@example.test" in c)
    pending_card = next(c for c in cards if "indep-pending@example.test" in c)

    assert "Verified" in verified_card
    assert "Reverify account" in verified_card
    assert "Sign-in: Confirmed" in verified_card
    assert "Sign-out: Confirmed" in verified_card

    assert "Authentication required" in mfa_card
    assert "Verify account" in mfa_card
    assert "MegaLogin does not store MFA codes or authenticator seeds." in mfa_card
    assert 'href="https://mega.nz/login"' in mfa_card

    assert "Pending verification" in pending_card
    assert pending_card.count("Pending verification") == 1
    assert pending_card.lower().count("disabled") == 1
    assert f'action="/mega/links/{link_pending.pk}/verify/"' in pending_card
    assert "Verify account" in pending_card
    assert "Latest verification" not in pending_card
    assert (
        pending_card.count(
            "Automation is unavailable until account verification (F-03)"
        )
        == 1
    )


@pytest.mark.django_db
def test_secret_canary_never_leaks_across_verification_web_worker_db_and_logs(
    client, owner_user, owner, keypair_b64, caplog
):
    public_b64, private_b64 = keypair_b64
    _login_owner(client)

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
    secret_canaries: list[str] = [OWNER_PASSWORD, private_b64]
    responses = []

    with caplog.at_level(logging.INFO, logger="megalogin.mega.security"):
        for idx, scenario in enumerate(scenarios):
            email = f"Canary.Verif.{idx}@Example.TEST"
            secret = f"Canary-Verif-Secret-{scenario.value}-{idx}!"
            emails.append(email)
            secret_canaries.append(secret)

            link = _create_link(owner, public_b64, email=email, password=secret)
            responses.append(client.post(f"/mega/links/{link.pk}/verify/"))
            responses.append(client.post(f"/mega/links/{link.pk}/verify/"))
            responses.append(client.get("/dashboard/?mega=verification_queued"))

            process_queued_verifications(
                private_key_b64=private_b64,
                adapter=SimulatedMegaAdapter(default_scenario=scenario),
                link_id=link.pk,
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

    attempts = list(MegaVerificationAttempt.objects.all())
    assert len(attempts) == len(scenarios)
    for attempt in attempts:
        row_dump = " ".join(
            str(val)
            for val in (
                attempt.id,
                attempt.link_id,
                attempt.credential_version,
                attempt.status,
                attempt.claim_token,
                attempt.signin_outcome,
                attempt.signout_outcome,
                attempt.overall_outcome,
                attempt.failure_code,
            )
        )
        for secret in secret_canaries:
            assert secret not in row_dump
        assert "sim-sess-" not in row_dump
        for email in emails:
            assert email not in row_dump
            assert email.casefold() not in row_dump

    mega_logs = [
        record.getMessage()
        for record in caplog.records
        if record.name == "megalogin.mega.security"
    ]
    assert mega_logs
    for msg in mega_logs:
        for secret in secret_canaries:
            assert secret not in msg
        assert "sim-sess-" not in msg
        for email in emails:
            assert email not in msg
            assert email.casefold() not in msg
