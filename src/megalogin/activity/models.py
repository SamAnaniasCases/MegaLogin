from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from django.db import models

from megalogin.mega.models import MegaLink

MAX_NOTICE_ATTEMPTS = 3


class WorkerWake(models.Model):
    """Authenticated, committed wake receipts. An event is independent of any link."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    scope = models.CharField(max_length=6)
    event_id = models.CharField(max_length=32)
    generation = models.PositiveBigIntegerField(default=1)
    pending_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, db_index=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["scope", "event_id"], name="worker_wake_event"
            ),
            models.CheckConstraint(
                condition=models.Q(scope__in=["due", "queued"]),
                name="worker_wake_scope",
            ),
        ]


class SharedCalendar(models.Model):
    owner = models.OneToOneField(
        "accounts.Owner", primary_key=True, on_delete=models.CASCADE
    )
    activated_at = models.DateTimeField()
    first_period = models.CharField(max_length=7)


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
        calendar_id: int | None
    # Null marks a pre-cutover row. Only an owner confirmation may adopt it.
    calendar = models.ForeignKey(SharedCalendar, null=True, on_delete=models.PROTECT)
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
                condition=models.Q(calendar__isnull=True)
                | models.Q(preferred_day=23, time_zone="Asia/Manila"),
                name="activity_shared_calendar_fixed",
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


class Notice(models.Model):
    """Durable capture state for one adverse scheduled execution."""

    EVENT_KIND_CHOICES = [
        (Execution.OUTCOME_MISSED, "Missed"),
        (Execution.OUTCOME_FAILED, "Failed"),
        (Execution.OUTCOME_PARTIAL, "Partial"),
        (Execution.OUTCOME_UNCONFIRMED, "Unconfirmed"),
    ]

    CHANNEL_SIMULATED = "simulated"

    STATUS_PENDING = "pending"
    STATUS_SENT = "sent"
    STATUS_FAILED = "failed"
    STATUS_UNCONFIRMED = "unconfirmed"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending capture"),
        (STATUS_SENT, "Captured in simulation"),
        (STATUS_FAILED, "Capture failed"),
        (STATUS_UNCONFIRMED, "Capture unconfirmed"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    execution = models.ForeignKey(
        Execution, on_delete=models.CASCADE, related_name="notices", db_index=False
    )
    if TYPE_CHECKING:
        execution_id: uuid.UUID
    event_kind = models.CharField(max_length=16, choices=EVENT_KIND_CHOICES)
    channel = models.CharField(
        max_length=16,
        choices=[(CHANNEL_SIMULATED, "Simulated")],
        default=CHANNEL_SIMULATED,
    )
    status = models.CharField(
        max_length=16, choices=STATUS_CHOICES, default=STATUS_PENDING
    )
    attempt_count = models.PositiveSmallIntegerField(default=0)
    claim_token = models.UUIDField(null=True, blank=True)
    claimed_at = models.DateTimeField(null=True, blank=True)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    next_attempt_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["execution", "channel"],
                name="activity_notice_event_channel_unique",
            ),
            models.CheckConstraint(
                condition=models.Q(channel="simulated"),
                name="activity_notice_simulated_channel",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    event_kind__in=["missed", "failed", "partial", "unconfirmed"]
                ),
                name="activity_notice_event_kind_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    status__in=["pending", "sent", "failed", "unconfirmed"]
                ),
                name="activity_notice_status_valid",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(attempt_count=0, last_attempt_at__isnull=True)
                    | models.Q(
                        attempt_count__range=(1, MAX_NOTICE_ATTEMPTS),
                        last_attempt_at__isnull=False,
                    )
                ),
                name="activity_notice_attempt_count_and_date",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(claim_token__isnull=True, claimed_at__isnull=True)
                    | models.Q(
                        status="pending",
                        attempt_count__gt=0,
                        claim_token__isnull=False,
                        claimed_at__isnull=False,
                    )
                ),
                name="activity_notice_claim_shape",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        status="pending", attempt_count=0, next_attempt_at__isnull=False
                    )
                    | models.Q(
                        status="pending",
                        claim_token__isnull=False,
                        next_attempt_at__isnull=True,
                    )
                    | models.Q(
                        status="failed",
                        attempt_count__range=(1, MAX_NOTICE_ATTEMPTS - 1),
                        next_attempt_at__isnull=False,
                    )
                    | models.Q(
                        status="failed",
                        attempt_count=MAX_NOTICE_ATTEMPTS,
                        next_attempt_at__isnull=True,
                    )
                    | models.Q(
                        status__in=["sent", "unconfirmed"],
                        attempt_count__gt=0,
                        next_attempt_at__isnull=True,
                    )
                ),
                name="activity_notice_due_state",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(status="sent", sent_at__isnull=False)
                    | (~models.Q(status="sent") & models.Q(sent_at__isnull=True))
                ),
                name="activity_notice_capture_date",
            ),
        ]
        indexes = [
            models.Index(
                fields=["next_attempt_at", "id"],
                condition=models.Q(next_attempt_at__isnull=False),
                name="activity_notice_due_idx",
            ),
            models.Index(
                fields=["claimed_at", "id"],
                condition=models.Q(claimed_at__isnull=False),
                name="activity_notice_claim_idx",
            ),
            models.Index(fields=["created_at"], name="activity_notice_created_idx"),
        ]


class MonthlyBatch(models.Model):
    if TYPE_CHECKING:
        calendar_id: int
        items: models.Manager["BatchItem"]
    calendar = models.ForeignKey(SharedCalendar, on_delete=models.CASCADE)
    period = models.CharField(max_length=7)
    started_at = models.DateTimeField()
    roster_complete = models.BooleanField(default=False)
    completed_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["calendar", "period"], name="activity_one_monthly_batch"
            )
        ]


class BatchItem(models.Model):
    batch = models.ForeignKey(
        MonthlyBatch, on_delete=models.CASCADE, related_name="items"
    )
    link = models.ForeignKey(MegaLink, null=True, on_delete=models.SET_NULL)
    disposition = models.CharField(max_length=32, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["batch", "link"], name="activity_one_batch_member"
            )
        ]


class BackupRequest(models.Model):
    CATEGORIES = ("automatic", "manual", "monthly")
    category = models.CharField(max_length=12)
    source = models.CharField(max_length=64)
    requested_at = models.DateTimeField()
    status = models.CharField(max_length=16, default="pending")
    attempts = models.PositiveSmallIntegerField(default=0)
    next_attempt_at = models.DateTimeField(null=True, db_index=True)
    claim = models.UUIDField(null=True)
    verified_at = models.DateTimeField(null=True)
    object_name = models.UUIDField(default=uuid.uuid4, unique=True)
    digest = models.CharField(max_length=64, blank=True)
    payload = models.BinaryField(null=True)
    cleanup_pending = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["category", "source"], name="activity_backup_source"
            ),
            models.CheckConstraint(
                condition=models.Q(
                    category__in=["automatic", "manual", "monthly"],
                    attempts__lte=3,
                    status__in=[
                        "pending",
                        "running",
                        "retry",
                        "failed",
                        "verified",
                        "expired",
                        "deleting",
                    ],
                ),
                name="activity_backup_valid_state",
            ),
            models.CheckConstraint(
                condition=~models.Q(status="verified")
                | models.Q(verified_at__isnull=False, payload__isnull=True),
                name="activity_backup_verified",
            ),
        ]
