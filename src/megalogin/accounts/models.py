from __future__ import annotations

from typing import Any

from django.conf import settings
from django.db import models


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
