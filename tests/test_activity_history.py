from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from django.contrib.auth import get_user_model
from django.db import connection

from megalogin.accounts.models import Owner
from megalogin.activity.history import activity_page
from megalogin.activity.models import Execution, Notice, Schedule
from megalogin.mega.models import MegaLink, MegaVerificationAttempt

NOW = datetime(2026, 12, 12, 9, tzinfo=UTC)


@pytest.fixture
def owner(db):
    return Owner.objects.create(
        user=get_user_model().objects.create_user(username="history")
    )


def _links(owner, count):
    return MegaLink.objects.bulk_create(
        [
            MegaLink(
                owner=owner,
                display_identifier=f"{i}@example.test",
                normalized_identifier=f"{i}@example.test",
                eligibility_confirmed_at=NOW,
                credentials_updated_at=NOW,
            )
            for i in range(count)
        ]
    )


def _page(owner, *, link_id=None, kind=None, attention=False, cursor=None):
    return activity_page(
        owner,
        link_id=link_id,
        kind=kind,
        attention=attention,
        cursor=cursor,
        now_utc=NOW,
    )


def _key(entry):
    return entry.observed_at, entry.kind, entry.id


def test_timeline_pages(owner):
    a, b = _links(owner, 2)
    schedule = Schedule.objects.create(link=a, time_zone="Asia/Manila", preferred_day=1)
    expected = []
    # Ties span a page boundary, including a UUID shared between two tables.
    for i in range(17):
        observed = NOW - timedelta(minutes=i // 10)
        period = f"2026-{i // 2 + 1:02}"
        link = a if i % 2 == 0 else b
        attempt = MegaVerificationAttempt.objects.create(
            link=link,
            credential_version=1,
            status="completed",
            finished_at=observed,
            overall_outcome="unconfirmed",
            signin_outcome="confirmed",
            signout_outcome="unconfirmed",
            failure_code="signout_unconfirmed",
        )
        manual = Execution.objects.create(
            id=attempt.pk,
            link=link,
            kind="manual_test",
            credential_version=1,
            status="cancelled",
            finished_at=observed,
            overall_outcome="cancelled",
        )
        miss = Execution.objects.create(
            link=link,
            kind="scheduled",
            effective_local_period=period,
            due_at=NOW.replace(month=i // 2 + 1, day=1),
            schedule_revision=1,
            credential_version=1,
            status="completed",
            finished_at=observed,
            overall_outcome="missed",
        )
        expected.extend(
            [
                (observed, "verification", attempt.pk),
                (observed, manual.kind, manual.pk),
                (observed, miss.kind, miss.pk),
            ]
        )

    first = _page(owner)
    assert first.entries[0].outcome.overall == "Partial"
    assert first.entries[0].outcome.signout == "Unconfirmed"
    MegaVerificationAttempt.objects.create(
        link=a,
        credential_version=1,
        status="completed",
        finished_at=NOW + timedelta(seconds=1),
    )
    schedule.time_zone = "America/New_York"
    schedule.preferred_day = 23
    schedule.save()
    second = _page(owner, cursor=first.next_cursor)
    third = _page(owner, cursor=second.next_cursor)
    pages = [first, second, third]
    assert [len(p.entries) for p in pages] == [25, 25, 1]
    assert third.next_cursor is None
    assert [_key(e) for p in pages for e in p.entries] == sorted(expected, reverse=True)
    assert (
        next(s.schedule for s in second.summaries if s.link == a).time_zone
        == "America/New_York"
    )
    for p in pages:
        for entry in p.entries:
            if entry.kind == "scheduled":
                assert entry.due_at.day == 1
                assert entry.effective_local_period == entry.due_at.strftime("%Y-%m")
    for kind, count in [("verification", 18), ("scheduled", 17), ("manual_test", 17)]:
        filtered = _page(owner, kind=kind, cursor=first.next_cursor)
        assert len(filtered.entries) == count
        assert all(e.kind == kind for e in filtered.entries)
    assert len(_page(owner, attention=True, cursor=first.next_cursor).entries) == 17
    assert len(_page(owner, link_id=b.pk, cursor=first.next_cursor).entries) == 24
    with pytest.raises(ValueError):
        _page(owner, cursor=first.next_cursor + "x")


def test_filters_and_ownership(owner):
    a, b = _links(owner, 2)
    assert not _page(owner).entries
    for i, status in enumerate(["sent", "pending", None]):
        event = Execution.objects.create(
            link=a,
            kind="scheduled",
            credential_version=1,
            schedule_revision=1,
            due_at=NOW,
            effective_local_period=f"2026-0{i + 1}",
            status="completed",
            overall_outcome="failed",
            finished_at=NOW - timedelta(minutes=i),
        )
        if status:
            captured = status == "sent"
            Notice.objects.create(
                execution=event,
                event_kind="failed",
                status=status,
                attempt_count=int(captured),
                next_attempt_at=None if captured else NOW,
                last_attempt_at=NOW if captured else None,
                sent_at=NOW if captured else None,
            )
    Execution.objects.create(
        link=a,
        kind="scheduled",
        credential_version=1,
        schedule_revision=1,
        due_at=NOW,
        effective_local_period="2026-12",
        status="completed",
        overall_outcome="successful",
        signin_outcome="confirmed",
        signout_outcome="confirmed",
        finished_at=NOW,
    )
    Execution.objects.create(link=b, kind="manual_test", credential_version=1)
    MegaVerificationAttempt.objects.create(link=b, credential_version=1)
    page = _page(owner, link_id=a.pk, attention=True, kind="scheduled")
    assert [s.link.pk for s in page.summaries] == [a.pk]
    assert {link.pk for link in page.links} == {a.pk, b.pk}
    assert [e.notice_status for e in page.entries] == ["sent", "pending", None]
    assert not _page(owner, link_id=b.pk, attention=True).entries
    assert not _page(owner, kind="manual_test", attention=True).entries
    unrelated = Owner(pk=Owner.SINGLETON_PK + 1)
    assert not _page(unrelated).entries
    assert not _page(unrelated).links
    with pytest.raises(MegaLink.DoesNotExist):
        _page(unrelated, link_id=a.pk)
    with pytest.raises(MegaLink.DoesNotExist):
        _page(owner, link_id=uuid4())
    for invalid in ["forged", "z" * 1024, ""]:
        with pytest.raises(ValueError):
            _page(owner, cursor=invalid)
    with pytest.raises(ValueError):
        _page(owner, kind="invalid")


@pytest.mark.parametrize("count", [1, 100])
def test_constant_queries(owner, count, django_assert_max_num_queries):
    links = _links(owner, count)
    Execution.objects.bulk_create(
        [
            Execution(
                link=links[i % count],
                kind="manual_test",
                credential_version=1,
                status="cancelled",
                finished_at=NOW,
            )
            for i in range(max(51, count))
        ]
    )
    MegaVerificationAttempt.objects.create(link=links[0], credential_version=1)

    def inspect(execute, sql, params, many, context):
        assert "ciphertext" not in sql.lower()
        # Expiry checks nullity in PostgreSQL without returning the token.
        assert "claim_token" not in sql.lower().replace('"claim_token" is null', "")
        if "UNION ALL" in sql:
            assert "LIMIT 26" in sql
        return execute(sql, params, many, context)

    cursor = None
    for _ in range(2):
        with connection.execute_wrapper(inspect), django_assert_max_num_queries(3):
            page = _page(owner, cursor=cursor)
            assert len(page.links) == len(page.summaries) == count
            assert all(s.schedule is None for s in page.summaries)
            assert len(page.entries) == 25
            cursor = page.next_cursor
            assert cursor
