from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from django.db import models

from megalogin.mega.models import MegaLink


class Schedule(models.Model):
    """Monthly simulated run schedule for a single linked MEGA account."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    link = models.OneToOneField(
        MegaLink,
        on_delete=models.CASCADE,
        related_name="schedule",
    )
    if TYPE_CHECKING:
        link_id: uuid.UUID
    preferred_day = models.PositiveSmallIntegerField()
    time_zone = models.CharField(max_length=64)
    is_enabled = models.BooleanField(default=False)
    effective_local_period = models.CharField(max_length=7, blank=True, default="")
    next_due_at = models.DateTimeField(null=True, blank=True)
    schedule_revision = models.PositiveIntegerField(default=1)
    last_attempted_local_period = models.CharField(max_length=7, blank=True, default="")
    last_successful_scheduled_run_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(preferred_day__gte=1, preferred_day__lte=31),
                name="activity_schedule_preferred_day_range",
            ),
            models.CheckConstraint(
                condition=models.Q(schedule_revision__gte=1),
                name="activity_schedule_revision_positive",
            ),
            models.CheckConstraint(
                condition=~models.Q(time_zone=""),
                name="activity_schedule_time_zone_nonempty",
            ),
            models.CheckConstraint(
                condition=(
                    ~models.Q(is_enabled=True)
                    | models.Q(
                        next_due_at__isnull=False,
                        effective_local_period__regex=r"^[0-9]{4}-(0[1-9]|1[0-2])$",
                    )
                ),
                name="activity_schedule_enabled_requires_due_and_period",
            ),
            models.CheckConstraint(
                condition=(
                    ~models.Q(is_enabled=False)
                    | models.Q(
                        next_due_at__isnull=True,
                        effective_local_period="",
                    )
                ),
                name="activity_schedule_disabled_clears_due_and_period",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(last_attempted_local_period="")
                    | models.Q(
                        last_attempted_local_period__regex=r"^[0-9]{4}-(0[1-9]|1[0-2])$"
                    )
                ),
                name="activity_schedule_last_attempted_period_format",
            ),
        ]
        indexes = [
            models.Index(
                fields=["next_due_at"],
                condition=models.Q(is_enabled=True),
                name="activity_sched_active_due_idx",
            ),
        ]


class Execution(models.Model):
    """Durable record of a single scheduled or manual MEGA authentication cycle."""

    KIND_SCHEDULED = "scheduled"
    KIND_MANUAL_TEST = "manual_test"
    KIND_CHOICES = [
        (KIND_SCHEDULED, "Scheduled"),
        (KIND_MANUAL_TEST, "Manual test"),
    ]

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
        (SIGNIN_ERROR, "Service error"),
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
    OUTCOME_MISSED = "missed"
    OUTCOME_UNCONFIRMED = "unconfirmed"
    OUTCOME_CANCELLED = "cancelled"
    OVERALL_OUTCOME_CHOICES = [
        (OUTCOME_PENDING, "Pending"),
        (OUTCOME_SUCCESSFUL, "Successful"),
        (OUTCOME_PARTIAL, "Partial"),
        (OUTCOME_FAILED, "Failed"),
        (OUTCOME_MISSED, "Missed"),
        (OUTCOME_UNCONFIRMED, "Unconfirmed"),
        (OUTCOME_CANCELLED, "Cancelled"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    link = models.ForeignKey(
        MegaLink,
        on_delete=models.CASCADE,
        related_name="executions",
    )
    if TYPE_CHECKING:
        link_id: uuid.UUID
    kind = models.CharField(
        max_length=16,
        choices=KIND_CHOICES,
        default=KIND_SCHEDULED,
    )
    effective_local_period = models.CharField(max_length=7, blank=True, default="")
    due_at = models.DateTimeField(null=True, blank=True)
    credential_version = models.PositiveIntegerField()
    schedule_revision = models.PositiveIntegerField(null=True, blank=True)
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
    created_at = models.DateTimeField(auto_now_add=True)
    claimed_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["link", "effective_local_period"],
                condition=models.Q(kind="scheduled"),
                name="activity_exec_unique_scheduled_link_period",
            ),
            models.UniqueConstraint(
                fields=["link"],
                condition=models.Q(status__in=["queued", "running"]),
                name="activity_exec_one_active_per_link",
            ),
            models.CheckConstraint(
                condition=(
                    ~models.Q(overall_outcome="successful")
                    | models.Q(
                        signin_outcome="confirmed",
                        signout_outcome="confirmed",
                    )
                ),
                name="activity_exec_success_requires_signin_and_signout",
            ),
            models.CheckConstraint(
                condition=models.Q(credential_version__gte=1),
                name="activity_exec_cred_version_positive",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(schedule_revision__isnull=True)
                    | models.Q(schedule_revision__gte=1)
                ),
                name="activity_exec_sched_rev_positive",
            ),
            models.CheckConstraint(
                condition=(
                    ~models.Q(kind="scheduled")
                    | models.Q(
                        effective_local_period__regex=r"^[0-9]{4}-(0[1-9]|1[0-2])$",
                        due_at__isnull=False,
                        schedule_revision__isnull=False,
                    )
                ),
                name="activity_exec_scheduled_requires_period_due_and_rev",
            ),
            models.CheckConstraint(
                condition=(
                    ~models.Q(kind="manual_test")
                    | models.Q(
                        effective_local_period="",
                        due_at__isnull=True,
                    )
                ),
                name="activity_exec_manual_clears_period_and_due",
            ),
            models.CheckConstraint(
                condition=(
                    ~models.Q(overall_outcome="missed")
                    | models.Q(
                        kind="scheduled",
                        status="completed",
                        signin_outcome="not_attempted",
                        signout_outcome="not_attempted",
                    )
                ),
                name="activity_exec_missed_requires_not_attempted",
            ),
            models.CheckConstraint(
                condition=(
                    ~models.Q(status="running")
                    | models.Q(
                        claim_token__isnull=False,
                        claimed_at__isnull=False,
                    )
                ),
                name="activity_exec_running_requires_claim",
            ),
        ]
        indexes = [
            models.Index(
                fields=["link", "-created_at", "-id"],
                name="activity_exec_link_created_idx",
            ),
            models.Index(
                fields=["status", "claimed_at"],
                name="activity_exec_status_claim_idx",
            ),
            models.Index(
                fields=["kind", "due_at"],
                name="activity_exec_kind_due_idx",
            ),
        ]
