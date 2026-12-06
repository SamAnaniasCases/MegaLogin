import io
import threading

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, connections

from megalogin.accounts.management.commands.bootstrap_owner import (
    Command as BootstrapOwnerCommand,
)
from megalogin.accounts.models import Owner

User = get_user_model()

STRONG_PASSWORD = "Synthetic-Owner-Passphrase-9876!"


def _run_bootstrap(
    monkeypatch: pytest.MonkeyPatch,
    username: str,
    passwords: list[str],
) -> tuple[str, str]:
    password_iter = iter(passwords)
    monkeypatch.setattr("builtins.input", lambda _prompt="": username)
    monkeypatch.setattr("getpass.getpass", lambda _prompt="": next(password_iter))
    stdout = io.StringIO()
    stderr = io.StringIO()
    call_command("bootstrap_owner", stdout=stdout, stderr=stderr)
    return stdout.getvalue(), stderr.getvalue()


@pytest.mark.django_db
def test_bootstrap_owner_creates_singleton_argon2_owner(monkeypatch):
    stdout, stderr = _run_bootstrap(
        monkeypatch,
        username="owner-one",
        passwords=[STRONG_PASSWORD, STRONG_PASSWORD],
    )

    owner = Owner.get_current()
    assert owner is not None
    assert owner.pk == Owner.SINGLETON_PK == 1
    assert Owner.objects.count() == 1

    user = owner.user
    assert user.username == "owner-one"
    assert user.is_active is True
    assert user.is_staff is False
    assert user.is_superuser is False
    assert user.password.startswith("argon2$")
    assert user.check_password(STRONG_PASSWORD)

    assert STRONG_PASSWORD not in stdout
    assert STRONG_PASSWORD not in stderr
    assert user.password not in stdout
    assert user.password not in stderr


def test_bootstrap_owner_exposes_no_password_cli_argument():
    command = BootstrapOwnerCommand()
    parser = command.create_parser("manage.py", "bootstrap_owner")
    option_strings = {
        opt for action in parser._actions for opt in action.option_strings
    }
    assert not any("pass" in opt.lower() for opt in option_strings)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("username", "passwords"),
    [
        ("   ", [STRONG_PASSWORD, STRONG_PASSWORD]),
        ("owner-weak", ["12345678", "12345678"]),
        ("owneruser", ["owneruser123!", "owneruser123!"]),
        ("owner-mismatch", [STRONG_PASSWORD, "Different-Passphrase-9876!"]),
    ],
)
def test_bootstrap_owner_rejects_invalid_input_without_creating_records(
    monkeypatch, username, passwords
):
    password_iter = iter(passwords)
    monkeypatch.setattr("builtins.input", lambda _prompt="": username)
    monkeypatch.setattr("getpass.getpass", lambda _prompt="": next(password_iter, ""))
    stdout = io.StringIO()
    stderr = io.StringIO()

    with pytest.raises(CommandError) as exc_info:
        call_command("bootstrap_owner", stdout=stdout, stderr=stderr)

    assert Owner.objects.count() == 0
    assert User.objects.count() == 0
    for secret in passwords:
        assert secret not in str(exc_info.value)
        assert secret not in stdout.getvalue()
        assert secret not in stderr.getvalue()


@pytest.mark.django_db
def test_bootstrap_owner_rejects_occupied_superuser_username(monkeypatch):
    existing = User.objects.create_superuser(
        username="admin-existing",
        email="admin@example.invalid",
        password="Existing-Superuser-Pass-5432!",
    )
    original_hash = existing.password

    with pytest.raises(CommandError):
        _run_bootstrap(
            monkeypatch,
            username="admin-existing",
            passwords=[STRONG_PASSWORD, STRONG_PASSWORD],
        )

    existing.refresh_from_db()
    assert existing.password == original_hash
    assert existing.is_superuser is True
    assert existing.is_staff is True
    assert Owner.objects.count() == 0
    assert User.objects.count() == 1


@pytest.mark.django_db
def test_bootstrap_owner_refuses_repeat_setup(monkeypatch):
    _run_bootstrap(
        monkeypatch,
        username="first-owner",
        passwords=[STRONG_PASSWORD, STRONG_PASSWORD],
    )
    original_owner = Owner.objects.get(pk=Owner.SINGLETON_PK)
    original_username = original_owner.user.username
    original_hash = original_owner.user.password

    with pytest.raises(CommandError):
        _run_bootstrap(
            monkeypatch,
            username="second-owner",
            passwords=[
                "Another-Strong-Passphrase-1111!",
                "Another-Strong-Passphrase-1111!",
            ],
        )

    assert Owner.objects.count() == 1
    assert User.objects.count() == 1
    current_owner = Owner.objects.get(pk=Owner.SINGLETON_PK)
    assert current_owner.user_id == original_owner.user_id
    assert current_owner.user.username == original_username
    assert current_owner.user.password == original_hash


@pytest.mark.django_db(transaction=True)
def test_bootstrap_owner_handles_competing_transactions(monkeypatch):
    barrier = threading.Barrier(2)
    original_create = Owner.objects.create

    def synchronized_create(*args, **kwargs):
        barrier.wait(timeout=5)
        return original_create(*args, **kwargs)

    monkeypatch.setattr(Owner.objects, "create", synchronized_create)

    results: list[tuple[str, str, Exception | None]] = []
    lock = threading.Lock()

    def worker(username: str, password: str) -> None:
        try:
            password_iter = iter([password, password])
            cmd = BootstrapOwnerCommand(
                input_func=lambda _prompt="": username,
                getpass_func=lambda _prompt="": next(password_iter),
            )
            call_command(cmd, stdout=io.StringIO(), stderr=io.StringIO())
            outcome: tuple[str, str, Exception | None] = (username, "ok", None)
        except Exception as exc:
            outcome = (username, "error", exc)
        finally:
            connections.close_all()
        with lock:
            results.append(outcome)

    threads = [
        threading.Thread(
            target=worker,
            args=("race-owner-a", "Race-Owner-Alpha-Passphrase-1!"),
        ),
        threading.Thread(
            target=worker,
            args=("race-owner-b", "Race-Owner-Bravo-Passphrase-2!"),
        ),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert len(results) == 2
    successes = [r for r in results if r[1] == "ok"]
    failures = [r for r in results if r[1] == "error"]
    assert len(successes) == 1
    assert len(failures) == 1
    assert isinstance(failures[0][2], CommandError)

    winner_username = successes[0][0]
    loser_username = failures[0][0]
    assert Owner.objects.count() == 1
    assert User.objects.count() == 1
    owner = Owner.get_current()
    assert owner is not None
    assert owner.user.username == winner_username
    assert not User.objects.filter(username=loser_username).exists()


@pytest.mark.django_db
def test_owner_is_owner_user_checks():
    assert Owner.get_current() is None

    owner_user = User.objects.create_user(
        username="the-owner",
        password=STRONG_PASSWORD,
    )
    Owner.objects.create(id=Owner.SINGLETON_PK, user=owner_user)

    other_user = User.objects.create_user(
        username="other-user",
        password="Other-User-Passphrase-1234!",
    )
    superuser = User.objects.create_superuser(
        username="other-super",
        email="super@example.invalid",
        password="Super-User-Passphrase-1234!",
    )

    assert Owner.is_owner_user(owner_user) is True
    assert Owner.is_owner_user(other_user) is False
    assert Owner.is_owner_user(superuser) is False
    assert Owner.is_owner_user(AnonymousUser()) is False

    owner_user.is_active = False
    owner_user.save(update_fields=["is_active"])
    assert Owner.is_owner_user(owner_user) is False


@pytest.mark.django_db
def test_owner_singleton_check_constraint_rejects_pk_2():
    user = User.objects.create_user(
        username="constraint-user",
        password=STRONG_PASSWORD,
    )
    with pytest.raises(IntegrityError):
        Owner.objects.create(id=2, user=user)
