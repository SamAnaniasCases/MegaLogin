from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.db import close_old_connections
from django.test import Client, override_settings

from megalogin.accounts.middleware import (
    SESSION_CREATED_AT_KEY,
    SESSION_LAST_ACTIVITY_KEY,
)
from megalogin.accounts.models import LoginThrottle, Owner

User = get_user_model()

OWNER_USERNAME = "owner-session-canary"
OWNER_PASSWORD = "Synthetic-Session-Canary-Pass-2026!"
NEW_OWNER_PASSWORD = "Updated-Session-Canary-Pass-2027!"
WRONG_PASSWORD = "Wrong-Secret-Canary-Password-9999!"
PEER_IP = "127.0.0.1"


@pytest.fixture
def owner_user(db):
    user = User.objects.create_user(
        username=OWNER_USERNAME,
        password=OWNER_PASSWORD,
    )
    Owner.objects.create(id=Owner.SINGLETON_PK, user=user)
    return user


def _login_owner(
    client: Client,
    *,
    username: str = OWNER_USERNAME,
    password: str = OWNER_PASSWORD,
    remote_addr: str = PEER_IP,
    extra_headers: dict[str, str] | None = None,
):
    extra: dict[str, str] = {"REMOTE_ADDR": remote_addr}
    if extra_headers:
        extra.update(extra_headers)
    return client.post(
        "/login/",
        {"username": username, "password": password},
        **extra,
    )


@pytest.mark.django_db
def test_idle_timeout_exact_boundary_and_activity_refresh(client, owner_user):
    t0 = 1_800_000_000
    with patch("megalogin.accounts.middleware.now_epoch", return_value=t0):
        resp = _login_owner(client)
        assert resp.status_code == 302
        assert resp["Location"] == "/dashboard/"

    assert client.session[SESSION_CREATED_AT_KEY] == t0
    assert client.session[SESSION_LAST_ACTIVITY_KEY] == t0

    # At 1799s (1s before 30m idle timeout), session stays valid and refreshes last_activity.
    t1 = t0 + 1799
    with patch("megalogin.accounts.middleware.now_epoch", return_value=t1):
        resp = client.get("/dashboard/")
        assert resp.status_code == 200
    assert client.session[SESSION_LAST_ACTIVITY_KEY] == t1
    assert client.session[SESSION_CREATED_AT_KEY] == t0

    # Another 1799s later is still valid because t1 refreshed last_activity.
    t2 = t1 + 1799
    with patch("megalogin.accounts.middleware.now_epoch", return_value=t2):
        resp = client.get("/dashboard/")
        assert resp.status_code == 200
    assert client.session[SESSION_LAST_ACTIVITY_KEY] == t2

    # At exact 1800s idle from t2, session expires and DB session row is deleted.
    session_key = client.session.session_key
    assert session_key is not None
    assert Session.objects.filter(session_key=session_key).exists()

    t3 = t2 + 1800
    with patch("megalogin.accounts.middleware.now_epoch", return_value=t3):
        expired = client.get("/dashboard/")
        assert expired.status_code == 302
        assert expired["Location"] == "/login/"

    assert not Session.objects.filter(session_key=session_key).exists()


@pytest.mark.django_db
def test_absolute_timeout_exact_boundary_even_with_recent_activity(client, owner_user):
    t0 = 1_800_100_000
    with patch("megalogin.accounts.middleware.now_epoch", return_value=t0):
        resp = _login_owner(client)
        assert resp.status_code == 302

    # Keep session active well before idle timeout, right up to 43199s (12h - 1s).
    t_near = t0 + 43_199
    session = client.session
    session[SESSION_LAST_ACTIVITY_KEY] = t_near - 60
    session.save()

    with patch("megalogin.accounts.middleware.now_epoch", return_value=t_near):
        resp = client.get("/dashboard/")
        assert resp.status_code == 200

    session_key = client.session.session_key
    assert session_key is not None
    assert Session.objects.filter(session_key=session_key).exists()

    # At exact 43200s (12h), expires even though last activity was 1 second ago.
    t_exact = t0 + 43_200
    with patch("megalogin.accounts.middleware.now_epoch", return_value=t_exact):
        expired = client.get("/dashboard/")
        assert expired.status_code == 302
        assert expired["Location"] == "/login/"

    assert not Session.objects.filter(session_key=session_key).exists()


@pytest.mark.django_db
def test_owner_session_missing_timestamps_expires_fail_closed(client, owner_user):
    client.force_login(owner_user)
    session_key = client.session.session_key
    assert session_key is not None
    assert Session.objects.filter(session_key=session_key).exists()

    resp = client.get("/dashboard/")
    assert resp.status_code == 302
    assert resp["Location"] == "/login/"
    assert not Session.objects.filter(session_key=session_key).exists()


@pytest.mark.django_db
def test_session_key_rotates_on_login_and_deletes_on_logout(client, owner_user):
    # Establish an anonymous session before login.
    pre_session = client.session
    pre_session["pre_login_marker"] = "anon"
    pre_session.save()
    old_key = client.session.session_key
    assert old_key is not None

    resp = _login_owner(client)
    assert resp.status_code == 302
    assert resp["Location"] == "/dashboard/"

    new_key = client.session.session_key
    assert new_key is not None
    assert new_key != old_key
    assert Session.objects.filter(session_key=new_key).exists()

    logout_resp = client.post("/logout/")
    assert logout_resp.status_code == 302
    assert logout_resp["Location"] == "/login/"
    assert not Session.objects.filter(session_key=new_key).exists()


@pytest.mark.django_db
def test_signin_throttling_locks_after_five_failures_and_does_not_extend_cooldown(
    client, owner_user
):
    base_time = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)

    with patch("megalogin.accounts.throttling.now_utc", return_value=base_time):
        for _ in range(5):
            resp = _login_owner(client, password=WRONG_PASSWORD)
            assert resp.status_code == 200
            assert "Invalid username or password." in resp.content.decode()

    buckets = list(LoginThrottle.objects.all())
    assert len(buckets) == 2
    expected_lock_until = base_time + timedelta(seconds=600)
    for bucket in buckets:
        assert bucket.failure_count == 5
        assert bucket.locked_until == expected_lock_until

    # 6th attempt from a FRESH Client() with VALID credentials 120s into cooldown:
    # rejected with generic error, authenticate NOT called, locked_until NOT extended.
    fresh_client = Client()
    during_cooldown = base_time + timedelta(seconds=120)
    with (
        patch("megalogin.accounts.throttling.now_utc", return_value=during_cooldown),
        patch("megalogin.accounts.forms.authenticate") as mock_auth,
    ):
        blocked = _login_owner(fresh_client, password=OWNER_PASSWORD)
        assert blocked.status_code == 200
        assert "Invalid username or password." in blocked.content.decode()
        mock_auth.assert_not_called()

    for bucket in LoginThrottle.objects.all():
        assert bucket.locked_until == expected_lock_until

    # 1s before cooldown ends: still blocked.
    just_before = base_time + timedelta(seconds=599)
    with patch("megalogin.accounts.throttling.now_utc", return_value=just_before):
        still_blocked = _login_owner(fresh_client, password=OWNER_PASSWORD)
        assert still_blocked.status_code == 200
        assert "Invalid username or password." in still_blocked.content.decode()

    # Exact cooldown end (600s): valid login succeeds and clears buckets.
    at_cooldown_end = base_time + timedelta(seconds=600)
    with patch("megalogin.accounts.throttling.now_utc", return_value=at_cooldown_end):
        allowed = _login_owner(fresh_client, password=OWNER_PASSWORD)
        assert allowed.status_code == 302
        assert allowed["Location"] == "/dashboard/"

    assert LoginThrottle.objects.count() == 0


@pytest.mark.django_db
def test_throttling_unknown_username_ignores_xff_and_uses_keyed_digests(
    client, owner_user
):
    base_time = datetime(2026, 6, 1, 13, 0, 0, tzinfo=UTC)
    unknown_user = "nonexistent-probe-user"
    peer_ip = "198.51.100.24"

    with patch("megalogin.accounts.throttling.now_utc", return_value=base_time):
        for i in range(5):
            # Spoof X-Forwarded-For differently on every attempt; source bucket must still use REMOTE_ADDR.
            resp = _login_owner(
                client,
                username=unknown_user,
                password=WRONG_PASSWORD,
                remote_addr=peer_ip,
                extra_headers={"HTTP_X_FORWARDED_FOR": f"203.0.113.{i + 1}"},
            )
            assert resp.status_code == 200
            assert "Invalid username or password." in resp.content.decode()

        # Peer IP is now locked even for the real owner account.
        with patch("megalogin.accounts.forms.authenticate") as mock_auth:
            blocked = _login_owner(
                Client(),
                username=OWNER_USERNAME,
                password=OWNER_PASSWORD,
                remote_addr=peer_ip,
                extra_headers={"HTTP_X_FORWARDED_FOR": "203.0.113.99"},
            )
            assert blocked.status_code == 200
            assert "Invalid username or password." in blocked.content.decode()
            mock_auth.assert_not_called()

    rows = list(LoginThrottle.objects.all())
    assert len(rows) == 2
    for row in rows:
        assert len(row.key_digest) == 64
        assert unknown_user not in row.key_digest
        assert peer_ip not in row.key_digest
        assert OWNER_USERNAME not in row.key_digest


@pytest.mark.django_db(transaction=True)
def test_concurrent_failed_attempts_across_threads_lock_atomically(owner_user):
    base_time = datetime(2026, 6, 1, 14, 0, 0, tzinfo=UTC)

    def attempt(_idx: int) -> int:
        close_old_connections()
        try:
            thread_client = Client()
            resp = _login_owner(
                thread_client,
                username=OWNER_USERNAME,
                password=WRONG_PASSWORD,
                remote_addr="127.0.0.1",
            )
            return resp.status_code
        finally:
            close_old_connections()

    with patch("megalogin.accounts.throttling.now_utc", return_value=base_time):
        with ThreadPoolExecutor(max_workers=6) as pool:
            statuses = list(pool.map(attempt, range(6)))

    assert all(code == 200 for code in statuses)
    buckets = list(LoginThrottle.objects.all())
    assert len(buckets) == 2
    for bucket in buckets:
        assert bucket.failure_count >= 5
        assert bucket.locked_until == base_time + timedelta(seconds=600)


@pytest.mark.django_db
@override_settings(LOGIN_THROTTLE_MAX_BUCKETS=4)
def test_stale_and_bounded_bucket_cleanup(client, owner_user):
    t0 = datetime(2026, 6, 1, 15, 0, 0, tzinfo=UTC)
    with patch("megalogin.accounts.throttling.now_utc", return_value=t0):
        # Create 3 distinct (source, account) pairs -> 6 rows, pruned down to cap of 4.
        for i in range(3):
            _login_owner(
                client,
                username=f"probe-user-{i}",
                password=WRONG_PASSWORD,
                remote_addr=f"198.51.100.{10 + i}",
            )
    assert LoginThrottle.objects.count() <= 4

    # Advance past max(window, cooldown) = 600s; next failure prunes all stale buckets.
    t_stale = t0 + timedelta(seconds=601)
    with patch("megalogin.accounts.throttling.now_utc", return_value=t_stale):
        _login_owner(
            client,
            username="fresh-probe-user",
            password=WRONG_PASSWORD,
            remote_addr="198.51.100.99",
        )

    # Only the 2 fresh buckets from this attempt remain.
    assert LoginThrottle.objects.count() == 2


@pytest.mark.django_db
def test_security_logs_emit_allowlisted_events_without_secrets(
    client, owner_user, caplog
):
    caplog.set_level(logging.INFO, logger="megalogin.accounts.security")
    base_time = datetime(2026, 6, 1, 16, 0, 0, tzinfo=UTC)
    t0 = int(base_time.timestamp())

    # 1. Failed logins -> throttled login.
    with patch("megalogin.accounts.throttling.now_utc", return_value=base_time):
        for _ in range(5):
            _login_owner(client, password=WRONG_PASSWORD)
        _login_owner(client, password=OWNER_PASSWORD)

    # 2. Successful login after cooldown.
    after_cooldown = base_time + timedelta(seconds=600)
    with (
        patch("megalogin.accounts.throttling.now_utc", return_value=after_cooldown),
        patch("megalogin.accounts.middleware.now_epoch", return_value=t0 + 600),
    ):
        resp = _login_owner(client, password=OWNER_PASSWORD)
        assert resp.status_code == 302

    session_key_one = client.session.session_key
    assert session_key_one is not None

    # 3. Password change.
    with patch("megalogin.accounts.middleware.now_epoch", return_value=t0 + 610):
        pwd_resp = client.post(
            "/password/change/",
            {
                "old_password": OWNER_PASSWORD,
                "new_password1": NEW_OWNER_PASSWORD,
                "new_password2": NEW_OWNER_PASSWORD,
            },
        )
        assert pwd_resp.status_code == 302

    # 4. Logout.
    with patch("megalogin.accounts.middleware.now_epoch", return_value=t0 + 620):
        logout_resp = client.post("/logout/")
        assert logout_resp.status_code == 302

    # 5. Re-login with new password and expire via idle timeout.
    with (
        patch("megalogin.accounts.throttling.now_utc", return_value=after_cooldown),
        patch("megalogin.accounts.middleware.now_epoch", return_value=t0 + 700),
    ):
        assert _login_owner(client, password=NEW_OWNER_PASSWORD).status_code == 302
    session_key_two = client.session.session_key
    assert session_key_two is not None

    with patch("megalogin.accounts.middleware.now_epoch", return_value=t0 + 700 + 1800):
        assert client.get("/dashboard/").status_code == 302

    messages = [record.getMessage() for record in caplog.records]
    joined = "\n".join(messages)

    for expected_event in (
        "owner_login_failed",
        "owner_login_throttled",
        "owner_login_succeeded",
        "owner_password_changed",
        "owner_logout",
        "owner_session_expired",
    ):
        assert expected_event in joined

    for secret in (
        OWNER_USERNAME,
        OWNER_PASSWORD,
        NEW_OWNER_PASSWORD,
        WRONG_PASSWORD,
        PEER_IP,
        session_key_one,
        session_key_two,
    ):
        assert secret not in joined
