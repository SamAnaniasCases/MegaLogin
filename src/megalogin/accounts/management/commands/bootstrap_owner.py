from __future__ import annotations

import getpass
from collections.abc import Callable
from typing import Any

from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError, transaction

from megalogin.accounts.models import Owner


class Command(BaseCommand):
    help = "Create the single local owner account for MegaLogin."

    def __init__(
        self,
        *args: Any,
        input_func: Callable[[str], str] | None = None,
        getpass_func: Callable[[str], str] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._input_func = input_func
        self._getpass_func = getpass_func

    def _read_input(self, prompt: str) -> str:
        if self._input_func is not None:
            return self._input_func(prompt)
        return input(prompt)

    def _read_password(self, prompt: str) -> str:
        if self._getpass_func is not None:
            return self._getpass_func(prompt)
        return getpass.getpass(prompt)

    def handle(self, *args: Any, **options: Any) -> None:
        if Owner.objects.exists():
            raise CommandError("An owner account already exists.")

        username = self._read_input("Owner username: ").strip()
        if not username:
            raise CommandError("Username cannot be blank.")
        if len(username) > 150:
            raise CommandError("Username must be 150 characters or fewer.")

        if User.objects.filter(username=username).exists():
            raise CommandError(
                "That username is already taken. Choose another username."
            )

        password = self._read_password("Owner password: ")
        confirmation = self._read_password("Confirm owner password: ")
        if password != confirmation:
            raise CommandError("Passwords do not match.")

        candidate_user = User(username=username)
        try:
            validate_password(password, user=candidate_user)
        except ValidationError as exc:
            raise CommandError(" ".join(exc.messages)) from exc

        try:
            with transaction.atomic():
                user = User.objects.create_user(
                    username=username,
                    password=password,
                    is_active=True,
                    is_staff=False,
                    is_superuser=False,
                )
                Owner.objects.create(id=Owner.SINGLETON_PK, user=user)
        except IntegrityError as exc:
            raise CommandError(
                "Could not create owner account because an owner or username already exists."
            ) from exc

        self.stdout.write(self.style.SUCCESS(f"Created owner account '{username}'."))
