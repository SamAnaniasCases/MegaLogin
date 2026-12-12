from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from django.db import models

from megalogin.accounts.models import Owner


class MegaLink(models.Model):
    VERIFICATION_PENDING = "pending_verification"
    VERIFICATION_VERIFIED = "verified"
    VERIFICATION_AUTH_REQUIRED = "authentication_required"
    VERIFICATION_CHOICES = [
        (VERIFICATION_PENDING, "Pending verification"),
        (VERIFICATION_VERIFIED, "Verified"),
        (VERIFICATION_AUTH_REQUIRED, "Authentication required"),
    ]

    AUTOMATION_DISABLED = "disabled"
    AUTOMATION_SCHEDULED = "scheduled"
    AUTOMATION_IN_PROGRESS = "in_progress"
    AUTOMATION_PAUSED = "paused"
    AUTOMATION_CHOICES = [
        (AUTOMATION_DISABLED, "Disabled"),
        (AUTOMATION_SCHEDULED, "Scheduled"),
        (AUTOMATION_IN_PROGRESS, "In progress"),
        (AUTOMATION_PAUSED, "Paused"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(
        Owner,
        on_delete=models.PROTECT,
        related_name="mega_links",
    )
    if TYPE_CHECKING:
        owner_id: int
    display_identifier = models.CharField(max_length=254)
    normalized_identifier = models.CharField(max_length=254)
    eligibility_confirmed_at = models.DateTimeField()
    verification_state = models.CharField(
        max_length=32,
        choices=VERIFICATION_CHOICES,
        default=VERIFICATION_PENDING,
    )
    verified_at = models.DateTimeField(null=True, blank=True)
    last_confirmed_signin_at = models.DateTimeField(null=True, blank=True)
    verified_credential_version = models.PositiveIntegerField(null=True, blank=True)
    current_credential_version = models.PositiveIntegerField(default=1)
    automation_state = models.CharField(
        max_length=24,
        choices=AUTOMATION_CHOICES,
        default=AUTOMATION_DISABLED,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    credentials_updated_at = models.DateTimeField()

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["owner", "normalized_identifier"],
                name="mega_link_unique_owner_identifier",
            ),
            models.CheckConstraint(
                condition=models.Q(current_credential_version__gte=1),
                name="mega_link_cred_version_positive",
            ),
            models.CheckConstraint(
                condition=(
                    ~models.Q(automation_state="scheduled")
                    | models.Q(
                        verification_state="verified",
                        verified_credential_version__isnull=False,
                        verified_credential_version=models.F(
                            "current_credential_version"
                        ),
                    )
                ),
                name="mega_link_scheduled_requires_current_verification",
            ),
            models.CheckConstraint(
                condition=(
                    ~models.Q(verification_state="verified")
                    | models.Q(
                        verified_at__isnull=False,
                        verified_credential_version__isnull=False,
                        verified_credential_version=models.F(
                            "current_credential_version"
                        ),
                    )
                ),
                name="mega_link_verified_requires_timestamp_and_current_version",
            ),
        ]


class MegaCredential(models.Model):
    KIND_PASSWORD = "password"
    KIND_CHOICES = [
        (KIND_PASSWORD, "Password"),
    ]

    link = models.OneToOneField(
        MegaLink,
        on_delete=models.CASCADE,
        related_name="credential",
    )
    credential_kind = models.CharField(
        max_length=32,
        choices=KIND_CHOICES,
        default=KIND_PASSWORD,
    )
    credential_version = models.PositiveIntegerField()
    key_version = models.CharField(max_length=32)
    ciphertext = models.BinaryField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(credential_version__gte=1),
                name="mega_credential_version_positive",
            ),
        ]


class MegaVerificationAttempt(models.Model):
    STATUS_QUEUED = "queued"
    STATUS_RUNNING = "running"
    STATUS_COMPLETED = "completed"
    STATUS_CANCELLED = "cancelled"
    STATUS_CHOICES = [
        (STATUS_QUEUED, "Queued"),
        (STATUS_RUNNING, "Running"),
        (STATUS_COMPLETED, "Completed"),
        (STATUS_CANCELLED, "Cancelled"),
    ]

    SIGNIN_NOT_ATTEMPTED = "not_attempted"
    SIGNIN_CONFIRMED = "confirmed"
    SIGNIN_REJECTED = "rejected"
    SIGNIN_AUTH_REQUIRED = "authentication_required"
    SIGNIN_ERROR = "error"
    SIGNIN_UNKNOWN = "unknown"
    SIGNIN_OUTCOME_CHOICES = [
        (SIGNIN_NOT_ATTEMPTED, "Not attempted"),
        (SIGNIN_CONFIRMED, "Confirmed"),
        (SIGNIN_REJECTED, "Rejected"),
        (SIGNIN_AUTH_REQUIRED, "Authentication required"),
        (SIGNIN_ERROR, "Error"),
        (SIGNIN_UNKNOWN, "Unknown"),
    ]

    SIGNOUT_NOT_ATTEMPTED = "not_attempted"
    SIGNOUT_CONFIRMED = "confirmed"
    SIGNOUT_FAILED = "failed"
    SIGNOUT_UNCONFIRMED = "unconfirmed"
    SIGNOUT_OUTCOME_CHOICES = [
        (SIGNOUT_NOT_ATTEMPTED, "Not attempted"),
        (SIGNOUT_CONFIRMED, "Confirmed"),
        (SIGNOUT_FAILED, "Failed"),
        (SIGNOUT_UNCONFIRMED, "Unconfirmed"),
    ]

    OUTCOME_PENDING = "pending"
    OUTCOME_SUCCESSFUL = "successful"
    OUTCOME_PARTIAL = "partial"
    OUTCOME_FAILED = "failed"
    OUTCOME_UNCONFIRMED = "unconfirmed"
    OUTCOME_CANCELLED = "cancelled"
    OVERALL_OUTCOME_CHOICES = [
        (OUTCOME_PENDING, "Pending"),
        (OUTCOME_SUCCESSFUL, "Successful"),
        (OUTCOME_PARTIAL, "Partial"),
        (OUTCOME_FAILED, "Failed"),
        (OUTCOME_UNCONFIRMED, "Unconfirmed"),
        (OUTCOME_CANCELLED, "Cancelled"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    link = models.ForeignKey(
        MegaLink,
        on_delete=models.CASCADE,
        related_name="verification_attempts",
    )
    if TYPE_CHECKING:
        link_id: uuid.UUID
    credential_version = models.PositiveIntegerField()
    status = models.CharField(
        max_length=16,
        choices=STATUS_CHOICES,
        default=STATUS_QUEUED,
    )
    claim_token = models.UUIDField(null=True, blank=True)
    signin_outcome = models.CharField(
        max_length=32,
        choices=SIGNIN_OUTCOME_CHOICES,
        default=SIGNIN_NOT_ATTEMPTED,
    )
    signout_outcome = models.CharField(
        max_length=32,
        choices=SIGNOUT_OUTCOME_CHOICES,
        default=SIGNOUT_NOT_ATTEMPTED,
    )
    overall_outcome = models.CharField(
        max_length=24,
        choices=OVERALL_OUTCOME_CHOICES,
        default=OUTCOME_PENDING,
    )
    failure_code = models.CharField(max_length=48, blank=True, default="")
    stale_credential_result = models.BooleanField(default=False)
    requested_at = models.DateTimeField(auto_now_add=True)
    claimed_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-requested_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["link"],
                condition=models.Q(status__in=["queued", "running"]),
                name="mega_verification_one_active_per_link",
            ),
            models.CheckConstraint(
                condition=models.Q(credential_version__gte=1),
                name="mega_verification_cred_version_positive",
            ),
            models.CheckConstraint(
                condition=(
                    ~models.Q(overall_outcome="successful")
                    | models.Q(
                        signin_outcome="confirmed",
                        signout_outcome="confirmed",
                    )
                ),
                name="mega_verification_success_requires_signin_and_signout",
            ),
        ]
        indexes = [
            models.Index(
                fields=["link", "-requested_at"],
                name="mega_verif_link_req_idx",
            ),
            models.Index(
                fields=["status", "requested_at"],
                name="mega_verif_status_req_idx",
            ),
        ]
