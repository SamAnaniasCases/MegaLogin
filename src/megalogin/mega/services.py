from __future__ import annotations

import logging
import uuid
from datetime import datetime
from typing import cast

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import EmailValidator
from django.db import IntegrityError, transaction
from django.utils import timezone

from megalogin.accounts.models import Owner
from megalogin.activity.backup_requests import changed
from megalogin.activity.deadlines import (
    expire_locked_requests,
    for_display,
    is_latest_submission,
    retry_matches,
)
from megalogin.activity.history import owner_activity_links, retained_attempts
from megalogin.activity.models import Execution, Schedule
from megalogin.mega.crypto import (
    CredentialEncryptionConfigError,
    encrypt_credential_envelope,
)
from megalogin.mega.models import MegaCredential, MegaLink, MegaVerificationAttempt
from megalogin.runtime.hints import hint_queued_work

logger = logging.getLogger("megalogin.mega.security")

_EMAIL_VALIDATOR = EmailValidator()
_UNIQUE_OWNER_IDENTIFIER_CONSTRAINT = "mega_link_unique_owner_identifier"
_ACTIVE_VERIFICATION_CONSTRAINT = "mega_verification_one_active_per_link"


class MegaLinkError(Exception):
    """Base error for linked MEGA account operations."""


class DuplicateMegaLinkError(MegaLinkError):
    """Raised when the owner already linked the same normalized MEGA identifier."""


class MegaLinkNotFoundError(MegaLinkError):
    """Raised when a requested MEGA link does not exist for the owner."""


class EligibilityConfirmationRequiredError(MegaLinkError):
    """Raised when the owner has not confirmed account eligibility."""


class AutomationUnavailableError(MegaLinkError):
    """Raised when enabling automation is blocked by current policy or verification gates."""


class VerificationAlreadyInProgressError(MegaLinkError):
    """Raised when a MEGA link already has a queued or running verification attempt."""


def normalize_mega_identifier(raw_identifier: str) -> tuple[str, str]:
    if not isinstance(raw_identifier, str):
        raise ValueError("Enter a valid MEGA account email address.")
    display_identifier = raw_identifier.strip()
    if not display_identifier or len(display_identifier) > 254:
        raise ValueError("Enter a valid MEGA account email address.")
    try:
        _EMAIL_VALIDATOR(display_identifier)
    except ValidationError as exc:
        raise ValueError("Enter a valid MEGA account email address.") from exc
    normalized = display_identifier.casefold()
    if len(normalized) > 254:
        raise ValueError("Enter a valid MEGA account email address.")
    return display_identifier, normalized


def _is_constraint_integrity_error(exc: IntegrityError, constraint_name: str) -> bool:
    cause = exc.__cause__
    diag = getattr(cause, "diag", None)
    diag_constraint_name = getattr(diag, "constraint_name", None)
    if diag_constraint_name == constraint_name:
        return True
    return constraint_name in str(exc)


def _is_duplicate_link_integrity_error(exc: IntegrityError) -> bool:
    return _is_constraint_integrity_error(exc, _UNIQUE_OWNER_IDENTIFIER_CONSTRAINT)


def _is_active_verification_integrity_error(exc: IntegrityError) -> bool:
    return _is_constraint_integrity_error(exc, _ACTIVE_VERIFICATION_CONSTRAINT)


def list_owner_mega_links(owner: Owner) -> list[MegaLink]:
    return list(MegaLink.objects.filter(owner=owner).order_by("created_at", "id"))


def latest_attempts_by_link_id(
    links: list[MegaLink],
    *,
    now_utc: datetime | None = None,
) -> dict[uuid.UUID, MegaVerificationAttempt]:
    latest_attempts = (
        retained_attempts(now_utc)
        .filter(link_id__in=[link.pk for link in links])
        .annotate(is_latest_submission=is_latest_submission(MegaVerificationAttempt))
        .order_by("link_id", "-active_work", "-observed_at", "-requested_at", "-id")
        .distinct("link_id")
    )
    return {attempt.link_id: for_display(attempt) for attempt in latest_attempts}


def list_owner_mega_links_with_latest_verification(
    owner: Owner,
) -> list[tuple[MegaLink, MegaVerificationAttempt | None]]:
    links = list(MegaLink.objects.filter(owner=owner).order_by("created_at", "id"))
    if not links:
        return []

    latest_by_link_id = latest_attempts_by_link_id(links)
    return [(link, latest_by_link_id.get(link.pk)) for link in links]


def list_owner_mega_links_for_dashboard(
    owner: Owner,
    *,
    now_utc: datetime | None = None,
) -> list[tuple[MegaLink, MegaVerificationAttempt | None, Schedule | None]]:
    return dashboard_rows_for_links(
        list(owner_activity_links(owner, now_utc=now_utc)), now_utc=now_utc
    )


def dashboard_rows_for_links(
    links: list[MegaLink],
    *,
    now_utc: datetime | None = None,
) -> list[tuple[MegaLink, MegaVerificationAttempt | None, Schedule | None]]:
    if not links:
        return []

    latest_by_link_id = latest_attempts_by_link_id(links, now_utc=now_utc)
    rows: list[tuple[MegaLink, MegaVerificationAttempt | None, Schedule | None]] = []
    for link in links:
        schedule = cast(Schedule | None, getattr(link, "schedule", None))
        rows.append((link, latest_by_link_id.get(link.pk), schedule))
    return rows


def get_owner_mega_link(owner: Owner, *, link_id: uuid.UUID) -> MegaLink:
    link = MegaLink.objects.filter(owner=owner, pk=link_id).first()
    if link is None:
        raise MegaLinkNotFoundError("Linked MEGA account was not found.")
    return link


def request_mega_link_verification(
    owner: Owner,
    *,
    link_id: uuid.UUID,
    retry_proof: str | None = None,
) -> MegaVerificationAttempt:
    conflict_message = (
        "A verification attempt is already in progress for this account. "
        "Wait for it to finish before trying again."
    )
    with transaction.atomic():
        link = (
            MegaLink.objects.select_for_update().filter(owner=owner, pk=link_id).first()
        )
        if link is None:
            raise MegaLinkNotFoundError("Linked MEGA account was not found.")

        expire_locked_requests(link)
        if retry_proof is not None and not retry_matches(
            link, MegaVerificationAttempt, retry_proof
        ):
            raise VerificationAlreadyInProgressError(
                "Verification changed. Review the latest result before trying again."
            )
        if Execution.objects.filter(
            link=link,
            status__in=[
                Execution.STATUS_QUEUED,
                Execution.STATUS_RUNNING,
            ],
        ).exists():
            if settings.HOSTED_MANUAL_STAGE:
                raise VerificationAlreadyInProgressError(
                    "An earlier run is unresolved. Review its status before verifying."
                )
            raise VerificationAlreadyInProgressError(
                "A scheduled or manual MEGA run is currently in progress for this "
                "account. Wait for it to finish before verifying."
            )

        if MegaVerificationAttempt.objects.filter(
            link=link,
            status__in=[
                MegaVerificationAttempt.STATUS_QUEUED,
                MegaVerificationAttempt.STATUS_RUNNING,
            ],
        ).exists():
            raise VerificationAlreadyInProgressError(conflict_message)

        try:
            with transaction.atomic():
                attempt = MegaVerificationAttempt.objects.create(
                    link=link,
                    credential_version=link.current_credential_version,
                )
        except IntegrityError as exc:
            if _is_active_verification_integrity_error(exc):
                raise VerificationAlreadyInProgressError(conflict_message) from exc
            raise

        hint_queued_work()

    logger.info(
        "event=mega_verification_requested owner_id=%s link_id=%s attempt_id=%s credential_version=%s",
        owner.pk,
        link.pk,
        attempt.pk,
        attempt.credential_version,
    )
    return attempt


def create_mega_link(
    owner: Owner,
    *,
    account_identifier: str,
    password: str,
    eligibility_confirmed: bool,
) -> MegaLink:
    if eligibility_confirmed is not True:
        raise EligibilityConfirmationRequiredError(
            "Confirm that this personally owned MEGA account is eligible before linking."
        )
    if not isinstance(password, str) or not password:
        raise ValueError("Enter a non-empty MEGA account password.")

    display_identifier, normalized_identifier = normalize_mega_identifier(
        account_identifier
    )
    now = timezone.now()

    with transaction.atomic():
        if MegaLink.objects.filter(
            owner=owner,
            normalized_identifier=normalized_identifier,
        ).exists():
            raise DuplicateMegaLinkError("This MEGA account is already linked.")

        try:
            with transaction.atomic():
                link = MegaLink.objects.create(
                    owner=owner,
                    display_identifier=display_identifier,
                    normalized_identifier=normalized_identifier,
                    eligibility_confirmed_at=now,
                    verification_state=MegaLink.VERIFICATION_PENDING,
                    automation_state=MegaLink.AUTOMATION_DISABLED,
                    current_credential_version=1,
                    credentials_updated_at=now,
                )
        except IntegrityError as exc:
            if _is_duplicate_link_integrity_error(exc):
                raise DuplicateMegaLinkError(
                    "This MEGA account is already linked."
                ) from exc
            raise

        try:
            ciphertext, key_version = encrypt_credential_envelope(
                owner_id=owner.pk,
                link_id=str(link.pk),
                credential_version=1,
                credential_kind=MegaCredential.KIND_PASSWORD,
                account_identifier=normalized_identifier,
                secret=password,
            )
        except CredentialEncryptionConfigError:
            logger.error(
                "event=mega_credential_config_invalid owner_id=%s operation=create_mega_link",
                owner.pk,
            )
            raise

        MegaCredential.objects.create(
            link=link,
            credential_kind=MegaCredential.KIND_PASSWORD,
            credential_version=1,
            key_version=key_version,
            ciphertext=ciphertext,
        )

        changed()

    logger.info(
        "event=mega_link_created owner_id=%s link_id=%s credential_version=%s key_version=%s",
        owner.pk,
        link.pk,
        link.current_credential_version,
        key_version,
    )
    return link


def update_mega_link_credentials(
    owner: Owner,
    *,
    link_id: uuid.UUID,
    new_password: str,
) -> MegaLink:
    from megalogin.activity.services import (
        cancel_queued_executions_for_locked_link,
        suspend_schedule_for_locked_link,
    )

    if not isinstance(new_password, str) or not new_password:
        raise ValueError("Enter a non-empty MEGA account password.")

    cancelled_attempts: list[tuple[uuid.UUID, int]] = []

    with transaction.atomic():
        link = (
            MegaLink.objects.select_for_update().filter(owner=owner, pk=link_id).first()
        )
        if link is None:
            raise MegaLinkNotFoundError("Linked MEGA account was not found.")

        next_version = link.current_credential_version + 1
        try:
            ciphertext, key_version = encrypt_credential_envelope(
                owner_id=owner.pk,
                link_id=str(link.pk),
                credential_version=next_version,
                credential_kind=MegaCredential.KIND_PASSWORD,
                account_identifier=link.normalized_identifier,
                secret=new_password,
            )
        except CredentialEncryptionConfigError:
            logger.error(
                "event=mega_credential_config_invalid owner_id=%s link_id=%s operation=update_mega_link_credentials",
                owner.pk,
                link.pk,
            )
            raise

        # Strict global lock order: MegaLink -> Schedule -> Execution -> MegaVerificationAttempt
        suspend_schedule_for_locked_link(link, reason="credentials_updated")
        expire_locked_requests(link, snapshot=False)
        now = timezone.now()
        cancel_queued_executions_for_locked_link(
            link, reason="credentials_superseded", now_utc=now
        )

        queued_attempts = list(
            MegaVerificationAttempt.objects.select_for_update().filter(
                link=link,
                status=MegaVerificationAttempt.STATUS_QUEUED,
            )
        )
        for attempt in queued_attempts:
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
            cancelled_attempts.append((attempt.pk, attempt.credential_version))

        link.current_credential_version = next_version
        link.verification_state = MegaLink.VERIFICATION_PENDING
        link.verified_at = None
        link.verified_credential_version = None
        link.automation_state = MegaLink.AUTOMATION_DISABLED
        link.credentials_updated_at = now
        link.save(
            update_fields=[
                "current_credential_version",
                "verification_state",
                "verified_at",
                "verified_credential_version",
                "automation_state",
                "credentials_updated_at",
                "updated_at",
            ]
        )

        # The locked parent serializes replacement. The web role cannot read ciphertext.
        if not MegaCredential.objects.filter(link=link).update(
            credential_kind=MegaCredential.KIND_PASSWORD,
            credential_version=next_version,
            key_version=key_version,
            ciphertext=ciphertext,
            created_at=now,
        ):
            MegaCredential.objects.create(
                link=link,
                credential_kind=MegaCredential.KIND_PASSWORD,
                credential_version=next_version,
                key_version=key_version,
                ciphertext=ciphertext,
            )

        changed()

    for attempt_id, credential_version in cancelled_attempts:
        logger.info(
            "event=mega_verification_cancelled owner_id=%s link_id=%s attempt_id=%s credential_version=%s reason=%s",
            owner.pk,
            link.pk,
            attempt_id,
            credential_version,
            "credentials_superseded",
        )

    logger.info(
        "event=mega_credentials_updated owner_id=%s link_id=%s credential_version=%s key_version=%s",
        owner.pk,
        link.pk,
        link.current_credential_version,
        key_version,
    )
    return link


def remove_mega_link(owner: Owner, *, link_id: uuid.UUID) -> None:
    from megalogin.activity.services import cancel_queued_executions_for_locked_link

    now = timezone.now()
    cancelled_attempts: list[tuple[uuid.UUID, int]] = []
    with transaction.atomic():
        link = (
            MegaLink.objects.select_for_update().filter(owner=owner, pk=link_id).first()
        )
        if link is None:
            raise MegaLinkNotFoundError("Linked MEGA account was not found.")

        # Strict global lock order: MegaLink -> Schedule -> Execution -> MegaVerificationAttempt
        Schedule.objects.select_for_update().filter(link=link).first()
        # Match pruning's lock order even for completed runs. The deletion
        # cascade otherwise locks notices before their parent executions.
        statuses = set(
            Execution.objects.select_for_update()
            .filter(link=link)
            .order_by()
            .values_list("status", flat=True)
        )
        had_active_execution = bool(
            statuses & {Execution.STATUS_QUEUED, Execution.STATUS_RUNNING}
        )
        cancel_queued_executions_for_locked_link(
            link, reason="link_removed", now_utc=now
        )

        active_attempts = list(
            MegaVerificationAttempt.objects.select_for_update().filter(
                link=link,
                status__in=[
                    MegaVerificationAttempt.STATUS_QUEUED,
                    MegaVerificationAttempt.STATUS_RUNNING,
                ],
            )
        )
        had_active_verification = bool(active_attempts)
        for attempt in active_attempts:
            if attempt.status == MegaVerificationAttempt.STATUS_QUEUED:
                attempt.status = MegaVerificationAttempt.STATUS_CANCELLED
                attempt.overall_outcome = MegaVerificationAttempt.OUTCOME_CANCELLED
                attempt.failure_code = "link_removed"
                attempt.finished_at = now
                attempt.save(
                    update_fields=[
                        "status",
                        "overall_outcome",
                        "failure_code",
                        "finished_at",
                    ]
                )
                cancelled_attempts.append((attempt.pk, attempt.credential_version))

        MegaCredential.objects.filter(link=link).delete()
        link.delete()

        changed()

    for attempt_id, credential_version in cancelled_attempts:
        logger.info(
            "event=mega_verification_cancelled owner_id=%s link_id=%s attempt_id=%s credential_version=%s reason=%s",
            owner.pk,
            link_id,
            attempt_id,
            credential_version,
            "link_removed",
        )

    logger.info(
        "event=mega_link_removed owner_id=%s link_id=%s had_active_verification=%s had_active_execution=%s",
        owner.pk,
        link_id,
        str(had_active_verification).lower(),
        str(had_active_execution).lower(),
    )


def set_mega_automation_enabled(
    owner: Owner,
    *,
    link_id: uuid.UUID,
    enabled: bool,
) -> MegaLink:
    from megalogin.activity.services import (
        ScheduleEnablementBlockedError,
        ScheduleNotConfiguredError,
        disable_mega_link_schedule,
        enable_mega_link_schedule,
    )

    if not enabled:
        disabled_link, _ = disable_mega_link_schedule(owner, link_id=link_id)
        return disabled_link

    unconfigured_message = (
        "Configure a monthly schedule (F-06) before enabling simulated scheduling. "
        "Verification alone does not establish unattended feasibility or inactivity "
        "credit; live MEGA execution remains disabled pending policy confirmation (V-03)."
    )

    with transaction.atomic():
        link = (
            MegaLink.objects.select_for_update().filter(owner=owner, pk=link_id).first()
        )
        if link is None:
            raise MegaLinkNotFoundError("Linked MEGA account was not found.")

        is_currently_verified = (
            link.verification_state == MegaLink.VERIFICATION_VERIFIED
            and link.verified_credential_version == link.current_credential_version
        )
        if not is_currently_verified:
            logger.warning(
                "event=mega_automation_blocked owner_id=%s link_id=%s",
                owner.pk,
                link.pk,
            )
            raise AutomationUnavailableError(
                "Automation is unavailable until account verification (F-03) and MEGA policy confirmation are complete."
            )

        if not Schedule.objects.filter(link=link).exists():
            logger.warning(
                "event=mega_automation_blocked owner_id=%s link_id=%s",
                owner.pk,
                link.pk,
            )
            raise AutomationUnavailableError(unconfigured_message)

        try:
            updated_link, _ = enable_mega_link_schedule(owner, link_id=link.pk)
        except ScheduleNotConfiguredError as exc:
            raise AutomationUnavailableError(unconfigured_message) from exc
        except ScheduleEnablementBlockedError as exc:
            raise AutomationUnavailableError(str(exc)) from exc

    return updated_link
