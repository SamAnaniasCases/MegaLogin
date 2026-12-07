import base64
import json
import logging
import os
import subprocess
import sys
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, close_old_connections, connection, transaction
from django.test import override_settings
from django.utils import timezone
from nacl.public import PrivateKey
from psycopg.pq import TransactionStatus

from megalogin.accounts.models import Owner
from megalogin.mega.crypto import CredentialEncryptionConfigError
from megalogin.mega.models import MegaCredential, MegaLink, MegaVerificationAttempt
from megalogin.mega.provider import (
    LiveMegaDisabledError,
    SignInOutcome,
    SignInResult,
    SignOutOutcome,
    SignOutResult,
    SimulatedMegaAdapter,
    SimulatedScenario,
)
from megalogin.mega.services import (
    AutomationUnavailableError,
    MegaLinkNotFoundError,
    VerificationAlreadyInProgressError,
    create_mega_link,
    list_owner_mega_links_with_latest_verification,
    remove_mega_link,
    request_mega_link_verification,
    set_mega_automation_enabled,
    update_mega_link_credentials,
)
from megalogin.mega.worker_service import (
    process_queued_verifications,
    reconcile_stale_verifications,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _generate_keypair_b64() -> tuple[str, str]:
    private_key = PrivateKey.generate()
    private_b64 = base64.b64encode(bytes(private_key)).decode("ascii")
    public_b64 = base64.b64encode(bytes(private_key.public_key)).decode("ascii")
    return public_b64, private_b64


def _create_owner(username: str = "owner-f03") -> Owner:
    user_model = get_user_model()
    user = user_model.objects.create_user(
        username=username,
        email=f"{username}@example.test",
        password="SyntheticOwnerPassword!2026",
    )
    return Owner.objects.create(user=user)


def _assert_no_ciphertext_query(execute, sql, params, many, context):
    assert "ciphertext" not in sql.lower()
    return execute(sql, params, many, context)


def _create_link(
    owner: Owner,
    public_b64: str,
    *,
    email: str = "owner.mega@example.test",
    password: str = "SyntheticMegaPass!2026",
    key_version: str = "kv-f03-1",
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


@pytest.mark.django_db
def test_database_constraints_for_verified_link_and_verification_attempts():
    public_b64, _ = _generate_keypair_b64()
    owner = _create_owner()
    link = _create_link(owner, public_b64)
    other_link = _create_link(owner, public_b64, email="other.mega@example.test")

    # MegaLink verified constraint: verified requires verified_at + verified_credential_version == current
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            MegaLink.objects.filter(pk=link.pk).update(
                verification_state=MegaLink.VERIFICATION_VERIFIED,
                verified_at=None,
                verified_credential_version=1,
            )

    with pytest.raises(IntegrityError):
        with transaction.atomic():
            MegaLink.objects.filter(pk=link.pk).update(
                verification_state=MegaLink.VERIFICATION_VERIFIED,
                verified_at=timezone.now(),
                verified_credential_version=None,
            )

    with pytest.raises(IntegrityError):
        with transaction.atomic():
            MegaLink.objects.filter(pk=link.pk).update(
                verification_state=MegaLink.VERIFICATION_VERIFIED,
                verified_at=timezone.now(),
                current_credential_version=2,
                verified_credential_version=1,
            )

    # Valid verified update succeeds
    MegaLink.objects.filter(pk=link.pk).update(
        verification_state=MegaLink.VERIFICATION_VERIFIED,
        verified_at=timezone.now(),
        current_credential_version=2,
        verified_credential_version=2,
    )

    # credential_version must be >= 1
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            MegaVerificationAttempt.objects.create(link=link, credential_version=0)

    # successful overall_outcome requires BOTH signin=confirmed and signout=confirmed
    for bad_signin, bad_signout in [
        (
            MegaVerificationAttempt.SIGNIN_CONFIRMED,
            MegaVerificationAttempt.SIGNOUT_NOT_ATTEMPTED,
        ),
        (
            MegaVerificationAttempt.SIGNIN_CONFIRMED,
            MegaVerificationAttempt.SIGNOUT_FAILED,
        ),
        (
            MegaVerificationAttempt.SIGNIN_CONFIRMED,
            MegaVerificationAttempt.SIGNOUT_UNCONFIRMED,
        ),
        (
            MegaVerificationAttempt.SIGNIN_REJECTED,
            MegaVerificationAttempt.SIGNOUT_CONFIRMED,
        ),
    ]:
        with pytest.raises(IntegrityError):
            with transaction.atomic():
                MegaVerificationAttempt.objects.create(
                    link=link,
                    credential_version=2,
                    status=MegaVerificationAttempt.STATUS_COMPLETED,
                    signin_outcome=bad_signin,
                    signout_outcome=bad_signout,
                    overall_outcome=MegaVerificationAttempt.OUTCOME_SUCCESSFUL,
                )

    # Completed successful attempt with both confirmed is allowed
    completed_1 = MegaVerificationAttempt.objects.create(
        link=link,
        credential_version=2,
        status=MegaVerificationAttempt.STATUS_COMPLETED,
        signin_outcome=MegaVerificationAttempt.SIGNIN_CONFIRMED,
        signout_outcome=MegaVerificationAttempt.SIGNOUT_CONFIRMED,
        overall_outcome=MegaVerificationAttempt.OUTCOME_SUCCESSFUL,
    )
    # Multiple historical completed/cancelled attempts are allowed
    MegaVerificationAttempt.objects.create(
        link=link,
        credential_version=2,
        status=MegaVerificationAttempt.STATUS_CANCELLED,
        overall_outcome=MegaVerificationAttempt.OUTCOME_CANCELLED,
    )
    assert completed_1.pk is not None

    # Only one active (queued/running) attempt per link
    queued = MegaVerificationAttempt.objects.create(
        link=link,
        credential_version=2,
        status=MegaVerificationAttempt.STATUS_QUEUED,
    )
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            MegaVerificationAttempt.objects.create(
                link=link,
                credential_version=2,
                status=MegaVerificationAttempt.STATUS_QUEUED,
            )
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            MegaVerificationAttempt.objects.create(
                link=link,
                credential_version=2,
                status=MegaVerificationAttempt.STATUS_RUNNING,
            )

    # Distinct link can have its own active attempt
    other_active = MegaVerificationAttempt.objects.create(
        link=other_link,
        credential_version=1,
        status=MegaVerificationAttempt.STATUS_QUEUED,
    )
    assert other_active.pk != queued.pk


@pytest.mark.django_db
def test_request_and_list_verification_services_metadata_only(caplog):
    public_b64, _ = _generate_keypair_b64()
    owner = _create_owner()
    link_a = _create_link(owner, public_b64, email="alpha@example.test")
    link_b = _create_link(owner, public_b64, email="beta@example.test")

    with (
        caplog.at_level(logging.INFO, logger="megalogin.mega.security"),
        connection.execute_wrapper(_assert_no_ciphertext_query),
    ):
        attempt = request_mega_link_verification(owner, link_id=link_a.pk)
        pairs = list_owner_mega_links_with_latest_verification(owner)

    assert attempt.link_id == link_a.pk
    assert attempt.credential_version == 1
    assert attempt.status == MegaVerificationAttempt.STATUS_QUEUED
    assert attempt.overall_outcome == MegaVerificationAttempt.OUTCOME_PENDING
    assert pairs == [(link_a, attempt), (link_b, None)]

    # Duplicate active request rejected
    with pytest.raises(VerificationAlreadyInProgressError):
        request_mega_link_verification(owner, link_id=link_a.pk)

    # Also rejected when running
    MegaVerificationAttempt.objects.filter(pk=attempt.pk).update(
        status=MegaVerificationAttempt.STATUS_RUNNING,
        claim_token=uuid.uuid4(),
        claimed_at=timezone.now(),
    )
    with pytest.raises(VerificationAlreadyInProgressError):
        request_mega_link_verification(owner, link_id=link_a.pk)

    # Unknown link rejected
    with pytest.raises(MegaLinkNotFoundError):
        request_mega_link_verification(owner, link_id=uuid.uuid4())

    assert any(
        record.levelname == "INFO"
        and "event=mega_verification_requested" in record.getMessage()
        and str(attempt.pk) in record.getMessage()
        for record in caplog.records
        if record.name == "megalogin.mega.security"
    )


@pytest.mark.django_db(transaction=True)
def test_concurrent_request_mega_link_verification_allows_only_one():
    public_b64, _ = _generate_keypair_b64()
    owner = _create_owner()
    link = _create_link(owner, public_b64, email="race-verify@example.test")

    barrier = threading.Barrier(2)

    def _request() -> MegaVerificationAttempt:
        close_old_connections()
        try:
            barrier.wait(timeout=5)
            return request_mega_link_verification(owner, link_id=link.pk)
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(_request), executor.submit(_request)]
        created: list[MegaVerificationAttempt] = []
        conflicts: list[VerificationAlreadyInProgressError] = []
        for future in futures:
            try:
                created.append(future.result())
            except VerificationAlreadyInProgressError as exc:
                conflicts.append(exc)

    assert len(created) == 1
    assert len(conflicts) == 1
    assert MegaVerificationAttempt.objects.filter(link=link).count() == 1


@pytest.mark.django_db
def test_update_credentials_cancels_queued_only_and_remove_logs_active_flag(caplog):
    public_b64, _ = _generate_keypair_b64()
    owner = _create_owner()
    link_queued = _create_link(owner, public_b64, email="queued-upd@example.test")
    link_running = _create_link(owner, public_b64, email="running-upd@example.test")
    link_remove = _create_link(owner, public_b64, email="remove-active@example.test")
    link_remove_idle = _create_link(owner, public_b64, email="remove-idle@example.test")

    queued_attempt = request_mega_link_verification(owner, link_id=link_queued.pk)
    running_attempt = request_mega_link_verification(owner, link_id=link_running.pk)
    MegaVerificationAttempt.objects.filter(pk=running_attempt.pk).update(
        status=MegaVerificationAttempt.STATUS_RUNNING,
        claim_token=uuid.uuid4(),
        claimed_at=timezone.now(),
    )
    remove_queued = request_mega_link_verification(owner, link_id=link_remove.pk)

    with caplog.at_level(logging.INFO, logger="megalogin.mega.security"):
        with override_settings(
            CREDENTIAL_PUBLIC_KEY=public_b64,
            CREDENTIAL_KEY_VERSION="kv-f03-2",
        ):
            update_mega_link_credentials(
                owner,
                link_id=link_queued.pk,
                new_password="SyntheticNewPass1!",
            )
            update_mega_link_credentials(
                owner,
                link_id=link_running.pk,
                new_password="SyntheticNewPass2!",
            )

        remove_mega_link(owner, link_id=link_remove.pk)
        remove_mega_link(owner, link_id=link_remove_idle.pk)

    queued_attempt.refresh_from_db()
    assert queued_attempt.status == MegaVerificationAttempt.STATUS_CANCELLED
    assert queued_attempt.overall_outcome == MegaVerificationAttempt.OUTCOME_CANCELLED
    assert queued_attempt.failure_code == "credentials_superseded"
    assert queued_attempt.finished_at is not None

    running_attempt.refresh_from_db()
    assert running_attempt.status == MegaVerificationAttempt.STATUS_RUNNING
    assert running_attempt.overall_outcome == MegaVerificationAttempt.OUTCOME_PENDING

    assert not MegaVerificationAttempt.objects.filter(pk=remove_queued.pk).exists()
    assert not MegaLink.objects.filter(pk=link_remove.pk).exists()

    sec_messages = [
        r.getMessage() for r in caplog.records if r.name == "megalogin.mega.security"
    ]
    assert any(
        "event=mega_verification_cancelled" in msg
        and str(queued_attempt.pk) in msg
        and "credentials_superseded" in msg
        for msg in sec_messages
    )
    assert any(
        "event=mega_link_removed" in msg
        and str(link_remove.pk) in msg
        and "had_active_verification=true" in msg
        for msg in sec_messages
    )
    assert any(
        "event=mega_link_removed" in msg
        and str(link_remove_idle.pk) in msg
        and "had_active_verification=false" in msg
        for msg in sec_messages
    )


@pytest.mark.django_db
def test_set_mega_automation_enabled_message_for_verified_link():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    link = _create_link(owner, public_b64, email="verified-auto@example.test")
    request_mega_link_verification(owner, link_id=link.pk)
    process_queued_verifications(
        private_key_b64=private_b64,
        adapter=SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED),
    )

    link.refresh_from_db()
    assert link.verification_state == MegaLink.VERIFICATION_VERIFIED
    assert link.automation_state == MegaLink.AUTOMATION_DISABLED

    with pytest.raises(AutomationUnavailableError) as exc_info:
        set_mega_automation_enabled(owner, link_id=link.pk, enabled=True)

    assert str(exc_info.value) == (
        "Configure a monthly schedule (F-06) before enabling simulated scheduling. "
        "Verification alone does not establish unattended feasibility or inactivity "
        "credit; live MEGA execution remains disabled pending policy confirmation (V-03)."
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "scenario",
        "expected_signin",
        "expected_signout",
        "expected_overall",
        "expected_failure_code",
        "expected_link_state",
        "expected_log_level",
    ),
    [
        (
            SimulatedScenario.CONFIRMED,
            MegaVerificationAttempt.SIGNIN_CONFIRMED,
            MegaVerificationAttempt.SIGNOUT_CONFIRMED,
            MegaVerificationAttempt.OUTCOME_SUCCESSFUL,
            "",
            MegaLink.VERIFICATION_VERIFIED,
            "INFO",
        ),
        (
            SimulatedScenario.INVALID_CREDENTIALS,
            MegaVerificationAttempt.SIGNIN_REJECTED,
            MegaVerificationAttempt.SIGNOUT_NOT_ATTEMPTED,
            MegaVerificationAttempt.OUTCOME_FAILED,
            "invalid_credentials",
            MegaLink.VERIFICATION_PENDING,
            "WARNING",
        ),
        (
            SimulatedScenario.MFA_REQUIRED,
            MegaVerificationAttempt.SIGNIN_AUTH_REQUIRED,
            MegaVerificationAttempt.SIGNOUT_NOT_ATTEMPTED,
            MegaVerificationAttempt.OUTCOME_FAILED,
            "mfa_required",
            MegaLink.VERIFICATION_AUTH_REQUIRED,
            "WARNING",
        ),
        (
            SimulatedScenario.SIGNOUT_FAILED,
            MegaVerificationAttempt.SIGNIN_CONFIRMED,
            MegaVerificationAttempt.SIGNOUT_FAILED,
            MegaVerificationAttempt.OUTCOME_PARTIAL,
            "signout_failed",
            MegaLink.VERIFICATION_PENDING,
            "ERROR",
        ),
        (
            SimulatedScenario.SIGNOUT_UNCONFIRMED,
            MegaVerificationAttempt.SIGNIN_CONFIRMED,
            MegaVerificationAttempt.SIGNOUT_UNCONFIRMED,
            MegaVerificationAttempt.OUTCOME_UNCONFIRMED,
            "signout_unconfirmed",
            MegaLink.VERIFICATION_PENDING,
            "ERROR",
        ),
        (
            SimulatedScenario.PROVIDER_ERROR,
            MegaVerificationAttempt.SIGNIN_ERROR,
            MegaVerificationAttempt.SIGNOUT_NOT_ATTEMPTED,
            MegaVerificationAttempt.OUTCOME_FAILED,
            "provider_error",
            MegaLink.VERIFICATION_PENDING,
            "WARNING",
        ),
        (
            SimulatedScenario.NETWORK_ERROR,
            MegaVerificationAttempt.SIGNIN_ERROR,
            MegaVerificationAttempt.SIGNOUT_NOT_ATTEMPTED,
            MegaVerificationAttempt.OUTCOME_FAILED,
            "network_error",
            MegaLink.VERIFICATION_PENDING,
            "WARNING",
        ),
        (
            SimulatedScenario.UNKNOWN_ERROR,
            MegaVerificationAttempt.SIGNIN_UNKNOWN,
            MegaVerificationAttempt.SIGNOUT_NOT_ATTEMPTED,
            MegaVerificationAttempt.OUTCOME_UNCONFIRMED,
            "unknown_error",
            MegaLink.VERIFICATION_PENDING,
            "WARNING",
        ),
        (
            SimulatedScenario.ACCOUNT_MISMATCH,
            MegaVerificationAttempt.SIGNIN_CONFIRMED,
            MegaVerificationAttempt.SIGNOUT_CONFIRMED,
            MegaVerificationAttempt.OUTCOME_FAILED,
            "account_mismatch",
            MegaLink.VERIFICATION_PENDING,
            "WARNING",
        ),
    ],
)
def test_worker_processes_all_simulated_scenarios(
    scenario,
    expected_signin,
    expected_signout,
    expected_overall,
    expected_failure_code,
    expected_link_state,
    expected_log_level,
    caplog,
):
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    email = f"scenario-{scenario.value}@example.test"
    secret = f"CanarySecret-{scenario.value}!2026"
    link = _create_link(owner, public_b64, email=email, password=secret)
    attempt = request_mega_link_verification(owner, link_id=link.pk)

    adapter = SimulatedMegaAdapter(default_scenario=scenario)
    with caplog.at_level(logging.INFO, logger="megalogin.mega.security"):
        summary = process_queued_verifications(
            private_key_b64=private_b64,
            adapter=adapter,
        )

    assert summary["processed"] == 1
    assert summary["reconciled"] == 0
    assert len(summary["outcomes"]) == 1
    assert summary["outcomes"][0]["attempt_id"] == str(attempt.pk)
    assert summary["outcomes"][0]["overall_outcome"] == expected_overall

    attempt.refresh_from_db()
    link.refresh_from_db()

    assert attempt.status == MegaVerificationAttempt.STATUS_COMPLETED
    assert attempt.signin_outcome == expected_signin
    assert attempt.signout_outcome == expected_signout
    assert attempt.overall_outcome == expected_overall
    assert attempt.failure_code == expected_failure_code
    assert attempt.stale_credential_result is False
    assert attempt.claimed_at is not None
    assert attempt.finished_at is not None

    assert link.verification_state == expected_link_state
    assert link.automation_state == MegaLink.AUTOMATION_DISABLED
    if expected_link_state == MegaLink.VERIFICATION_VERIFIED:
        assert link.verified_at is not None
        assert link.verified_credential_version == 1
    else:
        assert link.verified_at is None
        assert link.verified_credential_version is None

    if scenario in (
        SimulatedScenario.CONFIRMED,
        SimulatedScenario.ACCOUNT_MISMATCH,
    ):
        assert adapter.open_sessions == frozenset()

    completed_records = [
        r
        for r in caplog.records
        if r.name == "megalogin.mega.security"
        and "event=mega_verification_completed" in r.getMessage()
    ]
    assert len(completed_records) == 1
    assert completed_records[0].levelname == expected_log_level

    for record in caplog.records:
        msg = record.getMessage()
        assert email not in msg
        assert secret not in msg
        assert private_b64 not in msg
        assert "sim-sess-" not in msg


@pytest.mark.django_db
def test_worker_handles_mismatch_with_failed_signout_and_unexpected_adapter_exceptions(
    caplog,
):
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()

    class _MismatchSignoutFailedAdapter:
        def sign_in(self, *, account_identifier: str, secret: str) -> SignInResult:
            del account_identifier, secret
            return SignInResult(
                outcome=SignInOutcome.CONFIRMED,
                session_handle="sim-sess-mismatch-fail",
                account_identifier="wrong@example.invalid",
            )

        def sign_out(self, *, session_handle: str) -> SignOutResult:
            del session_handle
            return SignOutResult(
                outcome=SignOutOutcome.FAILED,
                failure_code="signout_failed",
            )

    class _ExplodingSignInAdapter:
        def sign_in(self, *, account_identifier: str, secret: str) -> SignInResult:
            raise RuntimeError(f"boom {account_identifier} {secret}")

        def sign_out(self, *, session_handle: str) -> SignOutResult:
            raise AssertionError("sign_out must not be called")

    class _ExplodingSignOutAdapter:
        def sign_in(self, *, account_identifier: str, secret: str) -> SignInResult:
            del secret
            return SignInResult(
                outcome=SignInOutcome.CONFIRMED,
                session_handle="sim-sess-explode-out",
                account_identifier=account_identifier,
            )

        def sign_out(self, *, session_handle: str) -> SignOutResult:
            raise RuntimeError(f"signout boom {session_handle}")

    link_1 = _create_link(owner, public_b64, email="mismatch-fail@example.test")
    a1 = request_mega_link_verification(owner, link_id=link_1.pk)
    with caplog.at_level(logging.INFO, logger="megalogin.mega.security"):
        process_queued_verifications(
            private_key_b64=private_b64,
            adapter=_MismatchSignoutFailedAdapter(),
            link_id=link_1.pk,
        )
    a1.refresh_from_db()
    assert a1.signin_outcome == MegaVerificationAttempt.SIGNIN_CONFIRMED
    assert a1.signout_outcome == MegaVerificationAttempt.SIGNOUT_FAILED
    assert a1.overall_outcome == MegaVerificationAttempt.OUTCOME_FAILED
    assert a1.failure_code == "account_mismatch"

    link_2 = _create_link(owner, public_b64, email="explode-in@example.test")
    a2 = request_mega_link_verification(owner, link_id=link_2.pk)
    process_queued_verifications(
        private_key_b64=private_b64,
        adapter=_ExplodingSignInAdapter(),
        link_id=link_2.pk,
    )
    a2.refresh_from_db()
    assert a2.signin_outcome == MegaVerificationAttempt.SIGNIN_UNKNOWN
    assert a2.signout_outcome == MegaVerificationAttempt.SIGNOUT_NOT_ATTEMPTED
    assert a2.overall_outcome == MegaVerificationAttempt.OUTCOME_UNCONFIRMED
    assert a2.failure_code == "unknown_error"

    link_3 = _create_link(owner, public_b64, email="explode-out@example.test")
    a3 = request_mega_link_verification(owner, link_id=link_3.pk)
    process_queued_verifications(
        private_key_b64=private_b64,
        adapter=_ExplodingSignOutAdapter(),
        link_id=link_3.pk,
    )
    a3.refresh_from_db()
    assert a3.signin_outcome == MegaVerificationAttempt.SIGNIN_CONFIRMED
    assert a3.signout_outcome == MegaVerificationAttempt.SIGNOUT_UNCONFIRMED
    assert a3.overall_outcome == MegaVerificationAttempt.OUTCOME_UNCONFIRMED
    assert a3.failure_code == "signout_unconfirmed"

    for record in caplog.records:
        msg = record.getMessage()
        assert "sim-sess-" not in msg
        assert "explode-in@example.test" not in msg


@pytest.mark.django_db
def test_worker_handles_crypto_decryption_and_binding_errors_without_calling_adapter(
    caplog,
):
    public_b64, private_b64 = _generate_keypair_b64()
    _, wrong_private_b64 = _generate_keypair_b64()
    owner = _create_owner()

    class _ForbidAdapter:
        def sign_in(self, *, account_identifier: str, secret: str) -> SignInResult:
            raise AssertionError("Adapter sign_in must not be called on crypto failure")

        def sign_out(self, *, session_handle: str) -> SignOutResult:
            raise AssertionError(
                "Adapter sign_out must not be called on crypto failure"
            )

    link_a = _create_link(owner, public_b64, email="crypto-a@example.test")
    link_b = _create_link(owner, public_b64, email="crypto-b@example.test")

    # 1. Wrong private key -> CryptoError -> credential_decryption_failed
    a1 = request_mega_link_verification(owner, link_id=link_a.pk)
    with caplog.at_level(logging.INFO, logger="megalogin.mega.security"):
        process_queued_verifications(
            private_key_b64=wrong_private_b64,
            adapter=_ForbidAdapter(),
            link_id=link_a.pk,
        )
    a1.refresh_from_db()
    assert a1.status == MegaVerificationAttempt.STATUS_COMPLETED
    assert a1.signin_outcome == MegaVerificationAttempt.SIGNIN_NOT_ATTEMPTED
    assert a1.signout_outcome == MegaVerificationAttempt.SIGNOUT_NOT_ATTEMPTED
    assert a1.overall_outcome == MegaVerificationAttempt.OUTCOME_FAILED
    assert a1.failure_code == "credential_decryption_failed"

    # 2. Swapped ciphertext between links -> CredentialEnvelopeBindingError
    cred_a = MegaCredential.objects.get(link=link_a)
    MegaCredential.objects.filter(link=link_b).update(
        ciphertext=bytes(cred_a.ciphertext)
    )
    a2 = request_mega_link_verification(owner, link_id=link_b.pk)
    with caplog.at_level(logging.INFO, logger="megalogin.mega.security"):
        process_queued_verifications(
            private_key_b64=private_b64,
            adapter=_ForbidAdapter(),
            link_id=link_b.pk,
        )
    a2.refresh_from_db()
    assert a2.status == MegaVerificationAttempt.STATUS_COMPLETED
    assert a2.signin_outcome == MegaVerificationAttempt.SIGNIN_NOT_ATTEMPTED
    assert a2.signout_outcome == MegaVerificationAttempt.SIGNOUT_NOT_ATTEMPTED
    assert a2.overall_outcome == MegaVerificationAttempt.OUTCOME_FAILED
    assert a2.failure_code == "credential_binding_mismatch"

    error_logs = [
        r
        for r in caplog.records
        if r.name == "megalogin.mega.security" and r.levelname == "ERROR"
    ]
    assert len(error_logs) >= 2


@pytest.mark.django_db
def test_worker_startup_fail_closed_leaves_queued_attempts_untouched():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    link = _create_link(owner, public_b64, email="failclosed@example.test")
    attempt = request_mega_link_verification(owner, link_id=link.pk)

    bad_key = "not-a-valid-private-key-canary"
    with pytest.raises(CredentialEncryptionConfigError) as exc_info:
        process_queued_verifications(private_key_b64=bad_key)
    assert bad_key not in str(exc_info.value)

    attempt.refresh_from_db()
    assert attempt.status == MegaVerificationAttempt.STATUS_QUEUED

    with override_settings(MEGA_MODE="live", MEGA_LIVE_ENABLED=False):
        with pytest.raises(LiveMegaDisabledError):
            process_queued_verifications(private_key_b64=private_b64)

    with override_settings(MEGA_MODE="simulated", MEGA_LIVE_ENABLED=True):
        with pytest.raises(LiveMegaDisabledError):
            process_queued_verifications(private_key_b64=private_b64)

    attempt.refresh_from_db()
    assert attempt.status == MegaVerificationAttempt.STATUS_QUEUED


@pytest.mark.django_db(transaction=True)
def test_worker_holds_zero_open_db_transactions_during_adapter_calls():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    link = _create_link(owner, public_b64, email="no-tx@example.test")
    request_mega_link_verification(owner, link_id=link.pk)

    observed_states: list[tuple[str, bool, TransactionStatus]] = []
    inner = SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED)

    class _TxCheckingAdapter:
        def sign_in(self, *, account_identifier: str, secret: str) -> SignInResult:
            raw_conn = connection.connection
            assert raw_conn is not None
            observed_states.append(
                (
                    "sign_in",
                    connection.in_atomic_block,
                    raw_conn.info.transaction_status,
                )
            )
            return inner.sign_in(account_identifier=account_identifier, secret=secret)

        def sign_out(self, *, session_handle: str) -> SignOutResult:
            raw_conn = connection.connection
            assert raw_conn is not None
            observed_states.append(
                (
                    "sign_out",
                    connection.in_atomic_block,
                    raw_conn.info.transaction_status,
                )
            )
            return inner.sign_out(session_handle=session_handle)

    summary = process_queued_verifications(
        private_key_b64=private_b64,
        adapter=_TxCheckingAdapter(),
    )
    assert summary["processed"] == 1
    assert observed_states == [
        ("sign_in", False, TransactionStatus.IDLE),
        ("sign_out", False, TransactionStatus.IDLE),
    ]
    assert inner.open_sessions == frozenset()


@pytest.mark.django_db(transaction=True)
def test_worker_stale_credential_update_mid_verification_closes_session_and_does_not_verify():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    link = _create_link(owner, public_b64, email="stale-mid@example.test")
    attempt = request_mega_link_verification(owner, link_id=link.pk)

    inner = SimulatedMegaAdapter(default_scenario=SimulatedScenario.CONFIRMED)
    sign_out_called = False

    class _UpdateMidFlightAdapter:
        def sign_in(self, *, account_identifier: str, secret: str) -> SignInResult:
            res = inner.sign_in(account_identifier=account_identifier, secret=secret)

            def _rotate_in_other_thread() -> None:
                close_old_connections()
                try:
                    with override_settings(
                        CREDENTIAL_PUBLIC_KEY=public_b64,
                        CREDENTIAL_KEY_VERSION="kv-f03-2",
                    ):
                        update_mega_link_credentials(
                            owner,
                            link_id=link.pk,
                            new_password="SyntheticRotatedPass!2",
                        )
                finally:
                    close_old_connections()

            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(_rotate_in_other_thread).result()
            return res

        def sign_out(self, *, session_handle: str) -> SignOutResult:
            nonlocal sign_out_called
            sign_out_called = True
            return inner.sign_out(session_handle=session_handle)

    summary = process_queued_verifications(
        private_key_b64=private_b64,
        adapter=_UpdateMidFlightAdapter(),
    )
    assert summary["processed"] == 1
    assert sign_out_called is True
    assert inner.open_sessions == frozenset()

    attempt.refresh_from_db()
    link.refresh_from_db()

    assert attempt.status == MegaVerificationAttempt.STATUS_COMPLETED
    assert attempt.overall_outcome == MegaVerificationAttempt.OUTCOME_SUCCESSFUL
    assert attempt.stale_credential_result is True

    # Link MUST NOT be marked verified for superseded v1 credentials
    assert link.current_credential_version == 2
    assert link.verification_state == MegaLink.VERIFICATION_PENDING
    assert link.verified_at is None
    assert link.verified_credential_version is None


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("scenario", "expected_log_level"),
    [
        (SimulatedScenario.CONFIRMED, "INFO"),
        (SimulatedScenario.SIGNOUT_FAILED, "ERROR"),
    ],
)
def test_worker_unlink_mid_verification_closes_session_and_does_not_recreate_rows(
    scenario, expected_log_level, caplog
):
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    email = f"unlink-mid-{scenario.value}@example.test"
    secret = "SyntheticUnlinkMidSecret!1"
    link = _create_link(owner, public_b64, email=email, password=secret)
    attempt = request_mega_link_verification(owner, link_id=link.pk)

    inner = SimulatedMegaAdapter(default_scenario=scenario)
    sign_out_called = False

    class _RemoveMidFlightAdapter:
        def sign_in(self, *, account_identifier: str, secret: str) -> SignInResult:
            res = inner.sign_in(account_identifier=account_identifier, secret=secret)

            def _remove_in_other_thread() -> None:
                close_old_connections()
                try:
                    remove_mega_link(owner, link_id=link.pk)
                finally:
                    close_old_connections()

            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(_remove_in_other_thread).result()
            return res

        def sign_out(self, *, session_handle: str) -> SignOutResult:
            nonlocal sign_out_called
            sign_out_called = True
            return inner.sign_out(session_handle=session_handle)

    with caplog.at_level(logging.INFO, logger="megalogin.mega.security"):
        summary = process_queued_verifications(
            private_key_b64=private_b64,
            adapter=_RemoveMidFlightAdapter(),
        )

    assert summary["processed"] == 1
    assert sign_out_called is True
    if scenario is SimulatedScenario.CONFIRMED:
        assert inner.open_sessions == frozenset()

    assert not MegaLink.objects.filter(pk=link.pk).exists()
    assert not MegaCredential.objects.filter(link_id=link.pk).exists()
    assert not MegaVerificationAttempt.objects.filter(pk=attempt.pk).exists()

    removed_logs = [
        r
        for r in caplog.records
        if r.name == "megalogin.mega.security"
        and "event=mega_verification_link_removed" in r.getMessage()
    ]
    assert len(removed_logs) == 1
    assert removed_logs[0].levelname == expected_log_level
    assert email not in removed_logs[0].getMessage()
    assert secret not in removed_logs[0].getMessage()
    assert "sim-sess-" not in removed_logs[0].getMessage()


@pytest.mark.django_db(transaction=True)
def test_concurrent_workers_claim_distinct_attempts_once_without_deadlock():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    link_1 = _create_link(owner, public_b64, email="worker-1@example.test")
    link_2 = _create_link(owner, public_b64, email="worker-2@example.test")
    request_mega_link_verification(owner, link_id=link_1.pk)
    request_mega_link_verification(owner, link_id=link_2.pk)

    barrier = threading.Barrier(2)

    def _run_worker():
        close_old_connections()
        try:
            barrier.wait(timeout=5)
            return process_queued_verifications(
                private_key_b64=private_b64,
                adapter=SimulatedMegaAdapter(
                    default_scenario=SimulatedScenario.CONFIRMED
                ),
            )
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as executor:
        summaries = [
            f.result()
            for f in [executor.submit(_run_worker), executor.submit(_run_worker)]
        ]

    total_processed = sum(s["processed"] for s in summaries)
    assert total_processed == 2
    link_1.refresh_from_db()
    link_2.refresh_from_db()
    assert link_1.verification_state == MegaLink.VERIFICATION_VERIFIED
    assert link_2.verification_state == MegaLink.VERIFICATION_VERIFIED


@pytest.mark.django_db
def test_reconcile_stale_verifications_marks_only_old_running_and_never_verifies(
    caplog,
):
    public_b64, _ = _generate_keypair_b64()
    owner = _create_owner()
    link_stale = _create_link(owner, public_b64, email="stale-run@example.test")
    link_fresh = _create_link(owner, public_b64, email="fresh-run@example.test")

    stale_attempt = request_mega_link_verification(owner, link_id=link_stale.pk)
    fresh_attempt = request_mega_link_verification(owner, link_id=link_fresh.pk)
    now = timezone.now()

    MegaVerificationAttempt.objects.filter(pk=stale_attempt.pk).update(
        status=MegaVerificationAttempt.STATUS_RUNNING,
        claim_token=uuid.uuid4(),
        claimed_at=now - timedelta(seconds=1200),
    )
    MegaVerificationAttempt.objects.filter(pk=fresh_attempt.pk).update(
        status=MegaVerificationAttempt.STATUS_RUNNING,
        claim_token=uuid.uuid4(),
        claimed_at=now - timedelta(seconds=60),
    )

    with caplog.at_level(logging.WARNING, logger="megalogin.mega.security"):
        reconciled_count = reconcile_stale_verifications(max_age_seconds=900)

    assert reconciled_count == 1

    stale_attempt.refresh_from_db()
    fresh_attempt.refresh_from_db()
    link_stale.refresh_from_db()

    assert stale_attempt.status == MegaVerificationAttempt.STATUS_COMPLETED
    assert stale_attempt.overall_outcome == MegaVerificationAttempt.OUTCOME_UNCONFIRMED
    assert stale_attempt.failure_code == "worker_interrupted"
    assert stale_attempt.finished_at is not None
    assert link_stale.verification_state == MegaLink.VERIFICATION_PENDING
    assert link_stale.verified_at is None

    assert fresh_attempt.status == MegaVerificationAttempt.STATUS_RUNNING

    assert any(
        "event=mega_verification_reconciled" in r.getMessage()
        and str(stale_attempt.pk) in r.getMessage()
        for r in caplog.records
        if r.name == "megalogin.mega.security"
    )


@pytest.mark.django_db
def test_worker_cancels_superseded_queued_attempt_at_claim_time():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    link = _create_link(owner, public_b64, email="superseded-claim@example.test")
    attempt = request_mega_link_verification(owner, link_id=link.pk)

    # Simulate version bump out-of-band so queued attempt has stale credential_version
    MegaLink.objects.filter(pk=link.pk).update(current_credential_version=2)

    class _ForbidAdapter:
        def sign_in(self, *, account_identifier: str, secret: str) -> SignInResult:
            raise AssertionError("Adapter must not be called for superseded attempt")

        def sign_out(self, *, session_handle: str) -> SignOutResult:
            raise AssertionError("Adapter must not be called for superseded attempt")

    summary = process_queued_verifications(
        private_key_b64=private_b64,
        adapter=_ForbidAdapter(),
    )
    assert summary["processed"] == 0
    attempt.refresh_from_db()
    assert attempt.status == MegaVerificationAttempt.STATUS_CANCELLED
    assert attempt.overall_outcome == MegaVerificationAttempt.OUTCOME_CANCELLED
    assert attempt.failure_code == "credentials_superseded"
    assert attempt.finished_at is not None


@pytest.mark.django_db
def test_run_mega_verification_command_rejects_web_role_and_live_mode():
    with override_settings(
        PROCESS_ROLE="web",
        MEGA_MODE="simulated",
        MEGA_LIVE_ENABLED=False,
    ):
        with pytest.raises(CommandError):
            call_command("run_mega_verification")

    _, private_b64 = _generate_keypair_b64()
    with override_settings(
        PROCESS_ROLE="worker",
        CREDENTIAL_PRIVATE_KEY=private_b64,
        MEGA_MODE="live",
        MEGA_LIVE_ENABLED=False,
    ):
        with pytest.raises(CommandError):
            call_command("run_mega_verification")

    with override_settings(
        PROCESS_ROLE="worker",
        CREDENTIAL_PRIVATE_KEY=private_b64,
        MEGA_MODE="simulated",
        MEGA_LIVE_ENABLED=True,
    ):
        with pytest.raises(CommandError):
            call_command("run_mega_verification")

    with override_settings(
        PROCESS_ROLE="worker",
        CREDENTIAL_PRIVATE_KEY=private_b64,
        MEGA_MODE="simulated",
        MEGA_LIVE_ENABLED=False,
    ):
        with pytest.raises(CommandError):
            call_command("run_mega_verification", "--link-id=not-a-uuid")
        with pytest.raises(CommandError):
            call_command("run_mega_verification", "--reconcile-stale-seconds=-1")


def _worker_subprocess_env(*, private_b64: str | None) -> dict[str, str]:
    env = os.environ.copy()
    for key in (
        "CREDENTIAL_PUBLIC_KEY",
        "CREDENTIAL_KEY_VERSION",
        "CREDENTIAL_PRIVATE_KEY",
        "MEGA_MODE",
        "MEGA_LIVE_ENABLED",
        "PROCESS_ROLE",
    ):
        env.pop(key, None)
    if private_b64 is not None:
        env["CREDENTIAL_PRIVATE_KEY"] = private_b64
    return env


@pytest.mark.django_db(transaction=True)
def test_run_mega_verification_subprocess_cli_processes_and_sanitizes_output():
    public_b64, private_b64 = _generate_keypair_b64()
    owner = _create_owner()
    canary_email = "cli-canary-owner@example.test"
    canary_secret = "CliCanaryMegaSecret!2026"
    link = _create_link(owner, public_b64, email=canary_email, password=canary_secret)
    attempt = request_mega_link_verification(owner, link_id=link.pk)

    # Point worker subprocess at the exact Django test database name
    db_name = connection.settings_dict["NAME"]
    env = _worker_subprocess_env(private_b64=private_b64)
    # Run inline python snippet configuring the test DB name on megalogin.config.worker
    # so the subprocess executes manage.py's exact Command against the pytest DB.
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import os, sys; "
                "sys.path.insert(0, 'src'); "
                "os.environ['DJANGO_SETTINGS_MODULE'] = 'megalogin.config.worker'; "
                "import django; django.setup(); "
                "from django.conf import settings; "
                f"settings.DATABASES['default']['NAME'] = {db_name!r}; "
                "from django.core.management import call_command; "
                f"call_command('run_mega_verification', '--link-id={link.pk}', '--scenario=confirmed')"
            ),
        ],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, f"stdout={result.stdout}\nstderr={result.stderr}"
    payload = json.loads(result.stdout.strip())
    assert payload["processed"] == 1
    assert payload["reconciled"] == 0
    assert payload["outcomes"][0]["attempt_id"] == str(attempt.pk)
    assert payload["outcomes"][0]["link_id"] == str(link.pk)
    assert payload["outcomes"][0]["overall_outcome"] == "successful"

    combined_output = result.stdout + "\n" + result.stderr
    assert canary_email not in combined_output
    assert canary_secret not in combined_output
    assert private_b64 not in combined_output
    assert "sim-sess-" not in combined_output

    link.refresh_from_db()
    attempt.refresh_from_db()
    assert link.verification_state == MegaLink.VERIFICATION_VERIFIED
    assert attempt.status == MegaVerificationAttempt.STATUS_COMPLETED


def test_run_mega_verification_manage_py_refuses_web_settings():
    public_b64, _ = _generate_keypair_b64()
    env = _worker_subprocess_env(private_b64=None)
    env["CREDENTIAL_PUBLIC_KEY"] = public_b64
    env["CREDENTIAL_KEY_VERSION"] = "kv-cli-web"

    result = subprocess.run(
        [
            sys.executable,
            "manage.py",
            "run_mega_verification",
            "--settings=megalogin.config.settings",
        ],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )

    assert result.returncode != 0
    assert "worker" in result.stderr.lower()


def test_run_mega_verification_manage_py_refuses_live_mode():
    _, private_b64 = _generate_keypair_b64()
    env = _worker_subprocess_env(private_b64=private_b64)
    env["MEGA_LIVE_ENABLED"] = "true"

    result = subprocess.run(
        [
            sys.executable,
            "manage.py",
            "run_mega_verification",
            "--settings=megalogin.config.worker",
        ],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )

    assert result.returncode != 0
    assert private_b64 not in result.stdout
    assert private_b64 not in result.stderr
