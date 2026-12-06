from __future__ import annotations

from typing import Any

from django.conf import settings
from django.db import models
from django.utils import timezone


class Owner(models.Model):
    SINGLETON_PK = 1

    id = models.PositiveSmallIntegerField(
        primary_key=True,
        default=SINGLETON_PK,
        editable=False,
    )
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="owner_profile",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(id=1),
                name="owner_singleton_pk",
            ),
        ]

    @classmethod
    def get_current(cls) -> Owner | None:
        return cls.objects.select_related("user").filter(pk=cls.SINGLETON_PK).first()

    @classmethod
    def is_owner_user(cls, user: Any) -> bool:
        if user is None or not getattr(user, "is_authenticated", False):
            return False
        if not getattr(user, "is_active", False):
            return False
        return cls.objects.filter(pk=cls.SINGLETON_PK, user_id=user.pk).exists()


class LoginThrottle(models.Model):
    SCOPE_ACCOUNT = "account"
    SCOPE_SOURCE = "source"

    scope = models.CharField(max_length=16)
    key_digest = models.CharField(max_length=64)
    window_started_at = models.DateTimeField()
    failure_count = models.PositiveSmallIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["scope", "key_digest"],
                name="login_throttle_scope_key_unique",
            ),
        ]
        indexes = [
            models.Index(fields=["updated_at"], name="login_throttle_updated_idx"),
            models.Index(fields=["locked_until"], name="login_throttle_locked_idx"),
        ]
