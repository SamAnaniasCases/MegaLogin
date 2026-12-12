import re
from datetime import UTC, datetime, timedelta
from html import unescape
from uuid import uuid4

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client
from django.urls import reverse

from megalogin.accounts.middleware import (
    SESSION_CREATED_AT_KEY,
    SESSION_LAST_ACTIVITY_KEY,
    now_epoch,
)
from megalogin.accounts.models import Owner
from megalogin.activity.models import Execution
from megalogin.mega.models import MegaLink, MegaVerificationAttempt

NOW = datetime(2026, 12, 12, 9, tzinfo=UTC)


@pytest.fixture
def owner(db, monkeypatch):
    monkeypatch.setattr("megalogin.activity.history.read_now", lambda: NOW)

    def forbidden(*args, **kwargs):
        pytest.fail("An activity read called an adapter")

    for path in (
        "megalogin.mega.provider.SimulatedMegaAdapter.sign_in",
        "megalogin.mega.provider.SimulatedMegaAdapter.sign_out",
        "megalogin.activity.notice_delivery.SimulatedNoticeAdapter.capture",
    ):
        monkeypatch.setattr(path, forbidden)
    return Owner.objects.create(
        user=get_user_model().objects.create_user(username="reader")
    )


def _login(client, owner):
    client.force_login(owner.user)
    session = client.session
    session[SESSION_CREATED_AT_KEY] = session[SESSION_LAST_ACTIVITY_KEY] = now_epoch()
    session.save()


def _links(owner, count):
    return MegaLink.objects.bulk_create(
        [
            MegaLink(
                owner=owner,
                display_identifier=f"history{i}@example.test",
                normalized_identifier=f"history{i}@example.test",
                eligibility_confirmed_at=NOW,
                credentials_updated_at=NOW,
            )
            for i in range(count)
        ]
    )


def _read(client, path, expected=200):
    statements = []

    def inspect(execute, sql, params, many, context):
        assert "ciphertext" not in sql.lower()
        if sql.startswith(("INSERT", "UPDATE", "DELETE")):
            assert "django_session" in sql
        statements.append(sql.split()[0])
        return execute(sql, params, many, context)

    with connection.execute_wrapper(inspect):
        response = client.get(path)
    assert len(statements) <= 12
    assert response.status_code == expected
    assert response["Cache-Control"] == "no-store, private"
    return response, len(statements)


def test_history_access(owner):
    url = reverse("activity_history")
    assert url == "/activity/"
    client = Client(enforce_csrf_checks=True)
    bad = url + "?kind=bad"
    assert _read(client, bad, 302)[0].url == "/login/"
    client.force_login(owner.user)
    session = client.session
    session[SESSION_CREATED_AT_KEY] = session[SESSION_LAST_ACTIVITY_KEY] = (
        now_epoch() - 3600
    )
    session.save()
    assert _read(client, bad, 302)[0].url == "/login/"
    for admin in [False, True]:
        client.force_login(
            get_user_model().objects.create_user(
                username=f"other{admin}", is_superuser=admin
            )
        )
        assert _read(client, bad, 403)[0].content == b"Access denied."
    _login(client, owner)
    _read(client, "/dashboard/")
    assert client.post(url).status_code == 403
    response = client.post(url, HTTP_X_CSRFTOKEN=client.cookies["csrftoken"].value)
    assert response.status_code == 405
    assert response["Cache-Control"] == "no-store, private"
    assert not Execution.objects.exists()
    assert not MegaVerificationAttempt.objects.exists()


def test_invalid_filters(owner, client):
    _login(client, owner)
    for query in (
        "kind=bogus",
        "kind=scheduled&kind=scheduled",
        "attention=0",
        "link=a&link=b",
        "cursor=invalid",
        "cursor=",
        "cursor=" + "x" * 513,
        "unknown=value",
        "kind=" + "x" * 2048,
    ):
        assert (
            _read(client, "/activity/?" + query, 400)[0].content
            == b"Invalid activity filters."
        )
    (link,) = _links(owner, 1)
    link_id = link.pk
    link.delete()
    for value in ("malformed", uuid4(), link_id):
        assert (
            _read(client, f"/activity/?link={value}", 404)[0].content
            == b"Account not found."
        )


def test_constant_reads_and_pagination(owner, client):
    _login(client, owner)
    counts = []
    for size in (1, 100):
        links = _links(owner, size)
        link = links[0]
        Execution.objects.bulk_create(
            [
                Execution(
                    link=link,
                    credential_version=1,
                    kind="scheduled",
                    effective_local_period=f"{2024 + i // 12}-{i % 12 + 1:02d}",
                    due_at=NOW,
                    schedule_revision=1,
                    status="completed",
                    overall_outcome="missed",
                    finished_at=NOW - timedelta(minutes=i),
                )
                for i in range(26)
            ]
        )
        url = f"/activity/?link={link.pk}&kind=scheduled&attention=1"
        response, first = _read(client, url)
        html = response.content.decode()
        assert html.count("<article") == 25
        next_url = unescape(re.search(r'rel="next" href="([^"]+)"', html)[1])
        assert all(
            f in next_url
            for f in (f"link={link.pk}", "kind=scheduled", "attention=1", "cursor=")
        )
        last, second = _read(client, next_url)
        assert last.content.count(b"<article") == 1
        assert b'rel="next"' not in last.content
        counts.append(
            [
                first,
                second,
                *[
                    _read(client, path)[1]
                    for path in ("/activity/", "/activity/", "/dashboard/")
                ],
            ]
        )
        MegaLink.objects.filter(owner=owner).delete()
    assert counts[0] == counts[1]


def test_empty_states(owner, client):
    _login(client, owner)
    for path in ("/activity/", "/dashboard/"):
        assert b"No MEGA accounts linked yet." in _read(client, path)[0].content
    (link,) = _links(owner, 1)
    for path in ("/activity/", "/dashboard/"):
        body = _read(client, path)[0].content
        assert b"No attempt yet." in body
        assert b"No confirmed sign-in" in body
    MegaVerificationAttempt.objects.create(link=link, credential_version=1)
    for path in ("/activity/", "/dashboard/"):
        body = _read(client, path)[0].content
        assert b"No manual test or scheduled run yet." in body
        assert b"Queued" in body
    assert (
        b"No activity matches" in _read(client, "/activity/?kind=scheduled")[0].content
    )
    old = NOW.replace(year=2024)
    MegaLink.objects.update(created_at=old)
    MegaVerificationAttempt.objects.update(status="completed", finished_at=old)
    for path in ("/activity/", "/dashboard/"):
        body = _read(client, path)[0].content
        assert b"No activity in the last 12 months" in body
        assert b"No attempt yet." not in body
