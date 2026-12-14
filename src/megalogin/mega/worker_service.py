from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TypedDict

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from nacl.exceptions import CryptoError

from megalogin.activity.backup_requests import changed
from megalogin.activity.deadlines import UNCLAIMED, expire_locked_request
from megalogin.activity.services import suspend_schedule_for_locked_link
from megalogin.mega.crypto import (
    CredentialEnvelopeBindingError,
    DecryptedCredentialEnvelope,
    decrypt_credential_envelope,
    validate_private_key_config,
)
from megalogin.mega.models import MegaCredential, MegaLink, MegaVerificationAttempt
from megalogin.mega.provider import (
    LiveMegaDisabledError,
    MegaProviderAdapter,
    SignInOutcome,
    SignInResult,
    SignOutOutcome,
    SignOutResult,
    get_mega_provider_adapter,
)

logger = logging.getLogger("megalogin.mega.security")

_SAFE_FAILURE_CODE_RE = re.compile(r"^[a-z0-9_]{1,48}$")
_CLAIM_BATCH_SIZE = 32
_ERROR_FAILURE_CODES = frozenset(
    {
        "signout_failed",
        "signout_unconfirmed",
        "credential_decryption_failed",
        "credential_binding_mismatch",
    }
)


class WorkerExecutionSummary(TypedDict):
    processed: int
    reconciled: int
    outcomes: list[dict[str, str]]


@dataclass(frozen=True)
class _ClaimedAttempt:
    attempt_id: uuid.UUID
    claim_token: uuid.UUID
    owner_id: int
    link_id: uuid.UUID
    normalized_identifier: str
    credential_version: int
    key_version: str
    ciphertext: bytes


@dataclass(frozen=True)
class AuthCycleResult:
    """Outcome of a transaction-free credential decryption, sign-in, and sign-out cycle."""

    signin_outcome: str
    signout_outcome: str
    overall_outcome: str
    failure_code: str
    cancelled: bool = False
    signin_confirmed_at: datetime | None = None


def record_confirmed_signin(link: MegaLink, result: AuthCycleResult) -> None:
    """Advance the summary for a locked link after revalidating its claim."""
    confirmed_at = result.signin_confirmed_at
    previous = link.last_confirmed_signin_at
    if confirmed_at is not None and (previous is None or confirmed_at > previous):
        link.last_confirmed_signin_at = confirmed_at
        link.save(update_fields=["last_confirmed_signin_at"])


def _sanitize_failure_code(raw_code: str, *, default: str) -> str:
    if isinstance(raw_code, str) and _SAFE_FAILURE_CODE_RE.fullmatch(raw_code):
        return raw_code
    return default


def _ensure_simulated_mode_only() -> None:
    if (
        getattr(settings, "MEGA_MODE", "") != "simulated"
        or getattr(settings, "MEGA_LIVE_ENABLED", True) is not False
    ):
        raise LiveMegaDisabledError(
            "Live MEGA access is disabled; only simulated mode is permitted."
        )


def reconcile_stale_verifications(*, max_age_seconds: int = 900) -> int:
    if max_age_seconds < 0:
        raise ValueError("max_age_seconds must be non-negative.")

    now = timezone.now()
    cutoff = now - timedelta(seconds=max_age_seconds)
    reconciled_records: list[tuple[uuid.UUID, uuid.UUID, int]] = []

    with transaction.atomic():
        stale_attempts = list(
            MegaVerificationAttempt.objects.select_for_update(skip_locked=True)
            .filter(
                status=MegaVerificationAttempt.STATUS_RUNNING,
                claimed_at__lte=cutoff,
            )
            .order_by("claimed_at", "id")
        )
        for attempt in stale_attempts:
            attempt.status = MegaVerificationAttempt.STATUS_COMPLETED
            attempt.overall_outcome = MegaVerificationAttempt.OUTCOME_UNCONFIRMED
            attempt.failure_code = "worker_interrupted"
            attempt.finished_at = now
            attempt.save(
                update_fields=[
                    "status",
                    "overall_outcome",
                    "failure_code",
                    "finished_at",
                ]
            )
            reconciled_records.append(
                (attempt.pk, attempt.link_id, attempt.credential_version)
            )

        if reconciled_records:
            changed()

    for attempt_id, link_id, credential_version in reconciled_records:
        logger.warning(
            "event=mega_verification_reconciled link_id=%s attempt_id=%s credential_version=%s overall_outcome=%s failure_code=%s",
            link_id,
            attempt_id,
            credential_version,
            MegaVerificationAttempt.OUTCOME_UNCONFIRMED,
            "worker_interrupted",
        )

    return len(reconciled_records)


def _claim_next_queued_attempt(
    *,
    link_id: uuid.UUID | None,
    before_claim: Callable[[], None] | None = None,
) -> _ClaimedAttempt | None:
    skipped_attempt_ids: set[uuid.UUID] = set()

    while True:
        candidate_qs = MegaVerificationAttempt.objects.filter(UNCLAIMED)
        if link_id is not None:
            candidate_qs = candidate_qs.filter(link_id=link_id)
        if skipped_attempt_ids:
            candidate_qs = candidate_qs.exclude(pk__in=skipped_attempt_ids)

        candidates = list(
            candidate_qs.order_by("requested_at", "id").values_list("id", "link_id")[
                :_CLAIM_BATCH_SIZE
            ]
        )
        if not candidates:
            return None

        any_cancelled = False
        for cand_attempt_id, cand_link_id in candidates:
            claimed: _ClaimedAttempt | None = None
            cancelled_info: tuple[int, uuid.UUID, uuid.UUID, int] | None = None

            with transaction.atomic():
                # Acquire MegaLink before MegaVerificationAttempt to maintain
                # strict global lock ordering across web and worker transactions.
                link = (
                    MegaLink.objects.select_for_update(skip_locked=True)
                    .filter(pk=cand_link_id)
                    .first()
                )
                if link is None:
                    skipped_attempt_ids.add(cand_attempt_id)
                    continue

                attempt = (
                    MegaVerificationAttempt.objects.select_for_update(skip_locked=True)
                    .filter(
                        UNCLAIMED,
                        pk=cand_attempt_id,
                        link=link,
                    )
                    .first()
                )
                if attempt is None:
                    skipped_attempt_ids.add(cand_attempt_id)
                    continue

                cred = MegaCredential.objects.filter(link=link).first()
                if before_claim:
                    before_claim()
                now = timezone.now()
                if expire_locked_request(attempt, now):
                    changed()
                    continue
                if (
                    attempt.credential_version != link.current_credential_version
                    or cred is None
                    or cred.credential_version != attempt.credential_version
                ):
                    attempt.status = MegaVerificationAttempt.STATUS_CANCELLED
                    attempt.overall_outcome = MegaVerificationAttempt.OUTCOME_CANCELLED
                    attempt.failure_code = "credentials_superseded"
                    attempt.finished_at = now
                    attempt.save(
                        update_fields=[
                            "status",
                            "overall_outcome",
                            "failure_code",
                            "finished_at",
                        ]
                    )
                    cancelled_info = (
                        link.owner_id,
                        link.pk,
                        attempt.pk,
                        attempt.credential_version,
                    )
                else:
                    claim_token = uuid.uuid4()
                    attempt.status = MegaVerificationAttempt.STATUS_RUNNING
                    attempt.claim_token = claim_token
                    attempt.claimed_at = now
                    attempt.save(
                        update_fields=[
                            "status",
                            "claim_token",
                            "claimed_at",
                        ]
                    )
                    claimed = _ClaimedAttempt(
                        attempt_id=attempt.pk,
                        claim_token=claim_token,
                        owner_id=link.owner_id,
                        link_id=link.pk,
                        normalized_identifier=link.normalized_identifier,
                        credential_version=attempt.credential_version,
                        key_version=cred.key_version,
                        ciphertext=bytes(cred.ciphertext),
                    )

            if cancelled_info is not None:
                any_cancelled = True
                c_owner_id, c_link_id, c_attempt_id, c_cred_version = cancelled_info
                logger.info(
                    "event=mega_verification_cancelled owner_id=%s link_id=%s attempt_id=%s credential_version=%s reason=%s",
                    c_owner_id,
                    c_link_id,
                    c_attempt_id,
                    c_cred_version,
                    "credentials_superseded",
                )
                continue

            if claimed is not None:
                return claimed

        if not any_cancelled and len(candidates) < _CLAIM_BATCH_SIZE:
            return None


def run_credential_auth_cycle(
    *,
    ciphertext: bytes,
    private_key_b64: str,
    expected_owner_id: int,
    expected_link_id: uuid.UUID,
    expected_credential_version: int,
    expected_key_version: str,
    expected_account_identifier: str,
    adapter: MegaProviderAdapter,
    pre_signin_check: Callable[[], str | None] | None = None,
    now_utc: datetime | None = None,
) -> AuthCycleResult:
    """Decrypt credentials, optionally revalidate, and run sign-in/sign-out outside DB transactions."""
    decrypted: DecryptedCredentialEnvelope | None = None
    try:
        decrypted = decrypt_credential_envelope(
            ciphertext,
            private_key_b64=private_key_b64,
            expected_owner_id=expected_owner_id,
            expected_link_id=str(expected_link_id),
            expected_credential_version=expected_credential_version,
            expected_key_version=expected_key_version,
            expected_account_identifier=expected_account_identifier,
        )
    except CryptoError:
        return AuthCycleResult(
            signin_outcome=MegaVerificationAttempt.SIGNIN_NOT_ATTEMPTED,
            signout_outcome=MegaVerificationAttempt.SIGNOUT_NOT_ATTEMPTED,
            overall_outcome=MegaVerificationAttempt.OUTCOME_FAILED,
            failure_code="credential_decryption_failed",
        )
    except CredentialEnvelopeBindingError:
        return AuthCycleResult(
            signin_outcome=MegaVerificationAttempt.SIGNIN_NOT_ATTEMPTED,
            signout_outcome=MegaVerificationAttempt.SIGNOUT_NOT_ATTEMPTED,
            overall_outcome=MegaVerificationAttempt.OUTCOME_FAILED,
            failure_code="credential_binding_mismatch",
        )

    account_identifier = decrypted["account_identifier"]
    secret = decrypted["secret"]
    decrypted = None

    sign_in_result: SignInResult | None = None
    try:
        if pre_signin_check is not None:
            cancel_reason = pre_signin_check()
            if cancel_reason:
                return AuthCycleResult(
                    signin_outcome=MegaVerificationAttempt.SIGNIN_NOT_ATTEMPTED,
                    signout_outcome=MegaVerificationAttempt.SIGNOUT_NOT_ATTEMPTED,
                    overall_outcome=MegaVerificationAttempt.OUTCOME_CANCELLED,
                    failure_code=_sanitize_failure_code(
                        cancel_reason, default="cancelled"
                    ),
                    cancelled=True,
                )
        try:
            sign_in_result = adapter.sign_in(
                account_identifier=account_identifier,
                secret=secret,
            )
        except Exception:
            return AuthCycleResult(
                signin_outcome=MegaVerificationAttempt.SIGNIN_UNKNOWN,
                signout_outcome=MegaVerificationAttempt.SIGNOUT_NOT_ATTEMPTED,
                overall_outcome=MegaVerificationAttempt.OUTCOME_UNCONFIRMED,
                failure_code="unknown_error",
            )
    finally:
        secret = ""
        account_identifier = ""

    sign_out_result: SignOutResult | None = None
    signin_observed_at = None
    try:
        if sign_in_result.outcome == SignInOutcome.CONFIRMED:
            observed_at = now_utc if now_utc is not None else timezone.now()
            signin_observed_at = observed_at.astimezone(UTC)
    finally:
        # An open session still needs targeted closure if reading the clock fails.
        if sign_in_result.session_handle:
            try:
                sign_out_result = adapter.sign_out(
                    session_handle=sign_in_result.session_handle
                )
            except Exception:
                sign_out_result = SignOutResult(
                    outcome=SignOutOutcome.UNCONFIRMED,
                    failure_code="signout_unconfirmed",
                )

    if sign_out_result is None:
        signout_outcome = MegaVerificationAttempt.SIGNOUT_NOT_ATTEMPTED
    elif sign_out_result.outcome == SignOutOutcome.CONFIRMED:
        signout_outcome = MegaVerificationAttempt.SIGNOUT_CONFIRMED
    elif sign_out_result.outcome == SignOutOutcome.FAILED:
        signout_outcome = MegaVerificationAttempt.SIGNOUT_FAILED
    else:
        signout_outcome = MegaVerificationAttempt.SIGNOUT_UNCONFIRMED

    expected_normalized = expected_account_identifier.strip().casefold()
    if sign_in_result.outcome == SignInOutcome.CONFIRMED:
        signin_outcome = MegaVerificationAttempt.SIGNIN_CONFIRMED
        returned_identifier = (
            (sign_in_result.account_identifier or "").strip().casefold()
        )
        if returned_identifier != expected_normalized:
            return AuthCycleResult(
                signin_outcome=signin_outcome,
                signout_outcome=signout_outcome,
                overall_outcome=MegaVerificationAttempt.OUTCOME_FAILED,
                failure_code="account_mismatch",
            )
        if signout_outcome == MegaVerificationAttempt.SIGNOUT_CONFIRMED:
            return AuthCycleResult(
                signin_outcome=signin_outcome,
                signout_outcome=signout_outcome,
                overall_outcome=MegaVerificationAttempt.OUTCOME_SUCCESSFUL,
                failure_code="",
                signin_confirmed_at=signin_observed_at,
            )
        if signout_outcome == MegaVerificationAttempt.SIGNOUT_FAILED:
            return AuthCycleResult(
                signin_outcome=signin_outcome,
                signout_outcome=signout_outcome,
                overall_outcome=MegaVerificationAttempt.OUTCOME_PARTIAL,
                failure_code="signout_failed",
                signin_confirmed_at=signin_observed_at,
            )
        return AuthCycleResult(
            signin_outcome=signin_outcome,
            signout_outcome=signout_outcome,
            overall_outcome=MegaVerificationAttempt.OUTCOME_UNCONFIRMED,
            failure_code="signout_unconfirmed",
            signin_confirmed_at=signin_observed_at,
        )

    if sign_in_result.outcome == SignInOutcome.REJECTED:
        return AuthCycleResult(
            signin_outcome=MegaVerificationAttempt.SIGNIN_REJECTED,
            signout_outcome=signout_outcome,
            overall_outcome=MegaVerificationAttempt.OUTCOME_FAILED,
            failure_code="invalid_credentials",
        )

    if sign_in_result.outcome == SignInOutcome.AUTHENTICATION_REQUIRED:
        return AuthCycleResult(
            signin_outcome=MegaVerificationAttempt.SIGNIN_AUTH_REQUIRED,
            signout_outcome=signout_outcome,
            overall_outcome=MegaVerificationAttempt.OUTCOME_FAILED,
            failure_code="mfa_required",
        )

    if sign_in_result.outcome == SignInOutcome.ERROR:
        return AuthCycleResult(
            signin_outcome=MegaVerificationAttempt.SIGNIN_ERROR,
            signout_outcome=signout_outcome,
            overall_outcome=MegaVerificationAttempt.OUTCOME_FAILED,
            failure_code=_sanitize_failure_code(
                sign_in_result.failure_code, default="provider_error"
            ),
        )

    return AuthCycleResult(
        signin_outcome=MegaVerificationAttempt.SIGNIN_UNKNOWN,
        signout_outcome=signout_outcome,
        overall_outcome=MegaVerificationAttempt.OUTCOME_UNCONFIRMED,
        failure_code=_sanitize_failure_code(
            sign_in_result.failure_code, default="unknown_error"
        ),
    )


def _execute_verification(
    claimed: _ClaimedAttempt,
    *,
    private_key_b64: str,
    adapter: MegaProviderAdapter,
) -> AuthCycleResult:
    return run_credential_auth_cycle(
        ciphertext=claimed.ciphertext,
        private_key_b64=private_key_b64,
        expected_owner_id=claimed.owner_id,
        expected_link_id=claimed.link_id,
        expected_credential_version=claimed.credential_version,
        expected_key_version=claimed.key_version,
        expected_account_identifier=claimed.normalized_identifier,
        adapter=adapter,
    )


def _persist_verification_result(
    claimed: _ClaimedAttempt,
    result: AuthCycleResult,
) -> dict[str, str] | None:
    now = timezone.now()
    link_removed = False
    persisted = False
    is_stale = False

    with transaction.atomic():
        link = MegaLink.objects.select_for_update().filter(pk=claimed.link_id).first()
        if link is None:
            link_removed = True
        else:
            attempt = (
                MegaVerificationAttempt.objects.select_for_update()
                .filter(
                    pk=claimed.attempt_id,
                    claim_token=claimed.claim_token,
                    status=MegaVerificationAttempt.STATUS_RUNNING,
                )
                .first()
            )
            if attempt is not None:
                is_stale = link.current_credential_version != attempt.credential_version
                attempt.status = MegaVerificationAttempt.STATUS_COMPLETED
                attempt.signin_outcome = result.signin_outcome
                attempt.signout_outcome = result.signout_outcome
                attempt.overall_outcome = result.overall_outcome
                attempt.failure_code = result.failure_code
                attempt.stale_credential_result = is_stale
                attempt.finished_at = now
                attempt.save(
                    update_fields=[
                        "status",
                        "signin_outcome",
                        "signout_outcome",
                        "overall_outcome",
                        "failure_code",
                        "stale_credential_result",
                        "finished_at",
                    ]
                )
                persisted = True

                if not is_stale:
                    record_confirmed_signin(link, result)
                    if (
                        result.overall_outcome
                        == MegaVerificationAttempt.OUTCOME_SUCCESSFUL
                        and result.signin_outcome
                        == MegaVerificationAttempt.SIGNIN_CONFIRMED
                        and result.signout_outcome
                        == MegaVerificationAttempt.SIGNOUT_CONFIRMED
                    ):
                        link.verification_state = MegaLink.VERIFICATION_VERIFIED
                        link.verified_at = now
                        link.verified_credential_version = attempt.credential_version
                        link.save(
                            update_fields=[
                                "verification_state",
                                "verified_at",
                                "verified_credential_version",
                                "updated_at",
                            ]
                        )
                    else:
                        if (
                            result.signin_outcome
                            == MegaVerificationAttempt.SIGNIN_AUTH_REQUIRED
                        ):
                            link.verification_state = (
                                MegaLink.VERIFICATION_AUTH_REQUIRED
                            )
                        else:
                            link.verification_state = MegaLink.VERIFICATION_PENDING
                        link.verified_at = None
                        link.verified_credential_version = None
                        link.automation_state = MegaLink.AUTOMATION_DISABLED
                        link.save(
                            update_fields=[
                                "verification_state",
                                "verified_at",
                                "verified_credential_version",
                                "automation_state",
                                "updated_at",
                            ]
                        )
                        suspend_schedule_for_locked_link(
                            link, reason="verification_failed"
                        )

                changed()

    if link_removed:
        log_fn = (
            logger.error
            if result.signout_outcome
            in (
                MegaVerificationAttempt.SIGNOUT_FAILED,
                MegaVerificationAttempt.SIGNOUT_UNCONFIRMED,
            )
            else logger.info
        )
        log_fn(
            "event=mega_verification_link_removed owner_id=%s link_id=%s attempt_id=%s credential_version=%s signin_outcome=%s signout_outcome=%s overall_outcome=%s failure_code=%s",
            claimed.owner_id,
            claimed.link_id,
            claimed.attempt_id,
            claimed.credential_version,
            result.signin_outcome,
            result.signout_outcome,
            result.overall_outcome,
            result.failure_code,
        )
        return {
            "attempt_id": str(claimed.attempt_id),
            "link_id": str(claimed.link_id),
            "signin_outcome": result.signin_outcome,
            "signout_outcome": result.signout_outcome,
            "overall_outcome": result.overall_outcome,
            "failure_code": result.failure_code,
            "stale_credential_result": "false",
            "link_removed": "true",
        }

    if not persisted:
        logger.warning(
            "event=mega_verification_claim_lost owner_id=%s link_id=%s attempt_id=%s credential_version=%s signin_outcome=%s signout_outcome=%s",
            claimed.owner_id,
            claimed.link_id,
            claimed.attempt_id,
            claimed.credential_version,
            result.signin_outcome,
            result.signout_outcome,
        )
        return None

    if result.failure_code in _ERROR_FAILURE_CODES or result.signout_outcome in (
        MegaVerificationAttempt.SIGNOUT_FAILED,
        MegaVerificationAttempt.SIGNOUT_UNCONFIRMED,
    ):
        log_fn = logger.error
    elif result.overall_outcome == MegaVerificationAttempt.OUTCOME_SUCCESSFUL:
        log_fn = logger.info
    else:
        log_fn = logger.warning

    log_fn(
        "event=mega_verification_completed owner_id=%s link_id=%s attempt_id=%s credential_version=%s signin_outcome=%s signout_outcome=%s overall_outcome=%s failure_code=%s stale=%s",
        claimed.owner_id,
        claimed.link_id,
        claimed.attempt_id,
        claimed.credential_version,
        result.signin_outcome,
        result.signout_outcome,
        result.overall_outcome,
        result.failure_code,
        str(is_stale).lower(),
    )
    return {
        "attempt_id": str(claimed.attempt_id),
        "link_id": str(claimed.link_id),
        "signin_outcome": result.signin_outcome,
        "signout_outcome": result.signout_outcome,
        "overall_outcome": result.overall_outcome,
        "failure_code": result.failure_code,
        "stale_credential_result": str(is_stale).lower(),
    }


def process_queued_verifications(
    *,
    private_key_b64: str,
    adapter: MegaProviderAdapter | None = None,
    link_id: uuid.UUID | None = None,
    reconcile_stale_seconds: int = 900,
    before_claim: Callable[[], None] | None = None,
) -> WorkerExecutionSummary:
    _ensure_simulated_mode_only()
    resolved_adapter = get_mega_provider_adapter() if adapter is None else adapter
    validate_private_key_config(private_key_b64)
    if reconcile_stale_seconds < 0:
        raise ValueError("reconcile_stale_seconds must be non-negative.")

    reconciled = reconcile_stale_verifications(max_age_seconds=reconcile_stale_seconds)
    outcomes: list[dict[str, str]] = []

    while True:
        claimed = _claim_next_queued_attempt(link_id=link_id, before_claim=before_claim)
        if claimed is None:
            break
        result = _execute_verification(
            claimed,
            private_key_b64=private_key_b64,
            adapter=resolved_adapter,
        )
        outcome_record = _persist_verification_result(claimed, result)
        if outcome_record is not None:
            outcomes.append(outcome_record)

    return {
        "processed": len(outcomes),
        "reconciled": reconciled,
        "outcomes": outcomes,
    }
