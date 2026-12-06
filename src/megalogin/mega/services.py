from __future__ import annotations

import logging
import uuid

from django.core.exceptions import ValidationError
from django.core.validators import EmailValidator
from django.db import IntegrityError, transaction
from django.utils import timezone

from megalogin.accounts.models import Owner
from megalogin.mega.crypto import (
    CredentialEncryptionConfigError,
    encrypt_credential_envelope,
)
from megalogin.mega.models import MegaCredential, MegaLink

logger = logging.getLogger("megalogin.mega.security")

_EMAIL_VALIDATOR = EmailValidator()
_UNIQUE_OWNER_IDENTIFIER_CONSTRAINT = "mega_link_unique_owner_identifier"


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


def _is_duplicate_link_integrity_error(exc: IntegrityError) -> bool:
    cause = exc.__cause__
    diag = getattr(cause, "diag", None)
    constraint_name = getattr(diag, "constraint_name", None)
    if constraint_name == _UNIQUE_OWNER_IDENTIFIER_CONSTRAINT:
        return True
    return _UNIQUE_OWNER_IDENTIFIER_CONSTRAINT in str(exc)


def list_owner_mega_links(owner: Owner) -> list[MegaLink]:
    return list(MegaLink.objects.filter(owner=owner).order_by("created_at", "id"))


def get_owner_mega_link(owner: Owner, *, link_id: uuid.UUID) -> MegaLink:
    link = MegaLink.objects.filter(owner=owner, pk=link_id).first()
    if link is None:
        raise MegaLinkNotFoundError("Linked MEGA account was not found.")
    return link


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
    if not isinstance(new_password, str) or not new_password:
        raise ValueError("Enter a non-empty MEGA account password.")

    now = timezone.now()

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

        MegaCredential.objects.update_or_create(
            link=link,
            defaults={
                "credential_kind": MegaCredential.KIND_PASSWORD,
                "credential_version": next_version,
                "key_version": key_version,
                "ciphertext": ciphertext,
                "created_at": now,
            },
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
    with transaction.atomic():
        link = (
            MegaLink.objects.select_for_update().filter(owner=owner, pk=link_id).first()
        )
        if link is None:
            raise MegaLinkNotFoundError("Linked MEGA account was not found.")

        MegaCredential.objects.filter(link=link).delete()
        link.delete()

    logger.info(
        "event=mega_link_removed owner_id=%s link_id=%s",
        owner.pk,
        link_id,
    )


def set_mega_automation_enabled(
    owner: Owner,
    *,
    link_id: uuid.UUID,
    enabled: bool,
) -> MegaLink:
    with transaction.atomic():
        link = (
            MegaLink.objects.select_for_update().filter(owner=owner, pk=link_id).first()
        )
        if link is None:
            raise MegaLinkNotFoundError("Linked MEGA account was not found.")

        if enabled:
            logger.warning(
                "event=mega_automation_blocked owner_id=%s link_id=%s",
                owner.pk,
                link.pk,
            )
            raise AutomationUnavailableError(
                "Automation is unavailable until account verification (F-03) and MEGA policy confirmation are complete."
            )

        if link.automation_state != MegaLink.AUTOMATION_DISABLED:
            link.automation_state = MegaLink.AUTOMATION_DISABLED
            link.save(update_fields=["automation_state", "updated_at"])

    return link
