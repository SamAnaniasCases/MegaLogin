from __future__ import annotations

import uuid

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
    display_identifier = models.CharField(max_length=254)
    normalized_identifier = models.CharField(max_length=254)
    eligibility_confirmed_at = models.DateTimeField()
    verification_state = models.CharField(
        max_length=32,
        choices=VERIFICATION_CHOICES,
        default=VERIFICATION_PENDING,
    )
    verified_at = models.DateTimeField(null=True, blank=True)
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
