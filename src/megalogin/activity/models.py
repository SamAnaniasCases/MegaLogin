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
