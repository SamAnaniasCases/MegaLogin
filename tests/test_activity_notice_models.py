import uuid
from datetime import UTC, datetime, timedelta

import pytest
from django.contrib.auth import get_user_model
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor

from megalogin.accounts.models import Owner
from megalogin.activity.models import Execution, Notice
from megalogin.mega.models import MegaLink

NOW = datetime(2026, 4, 16, 9, tzinfo=UTC)


def _link_fields(name):
    return {
        "display_identifier": f"{name}@example.test",
        "normalized_identifier": f"{name}@example.test",
        "eligibility_confirmed_at": NOW,
        "credentials_updated_at": NOW,
    }


def _miss_fields(period, *, due_at=NOW):
    return {
        "kind": "scheduled",
        "effective_local_period": period,
        "due_at": due_at,
        "credential_version": 1,
        "schedule_revision": 1,
        "status": "completed",
        "overall_outcome": "missed",
        "failure_code": "scheduled_day_elapsed",
        "finished_at": NOW,
    }


@pytest.mark.django_db
def test_notice_constraints():
    assert connection.vendor == "postgresql"
    owner = Owner.objects.create(
        user=get_user_model().objects.create_user(username="notice-schema-owner")
    )
    alpha = MegaLink.objects.create(owner=owner, **_link_fields("alpha"))
    beta = MegaLink.objects.create(owner=owner, **_link_fields("beta"))
    event = Execution.objects.create(link=alpha, **_miss_fields("2026-04"))
    other_period = Execution.objects.create(link=alpha, **_miss_fields("2026-03"))
    other_link = Execution.objects.create(link=beta, **_miss_fields("2026-04"))

    defaults = {"event_kind": "missed", "next_attempt_at": NOW}
    claim = {"claim_token": uuid.uuid4(), "claimed_at": NOW}
    attempted = {"attempt_count": 1, "last_attempt_at": NOW}
    retry = {
        "status": "failed",
        **attempted,
        "next_attempt_at": NOW + timedelta(minutes=5),
    }

    for invalid in (
        {"channel": "email"},
        {"event_kind": "successful"},
        {"status": "queued"},
        {"attempt_count": -1},
        {
            "attempt_count": 4,
            "last_attempt_at": NOW,
            "next_attempt_at": None,
            "status": "failed",
        },
        {"last_attempt_at": NOW},
        {"attempt_count": 1},
        {"claim_token": claim["claim_token"], **attempted, "next_attempt_at": None},
        {"claimed_at": NOW, **attempted, "next_attempt_at": None},
        {**claim, "next_attempt_at": None},
        {**claim, **attempted},
        {"next_attempt_at": None},
        attempted,
        {"sent_at": NOW},
        {**retry, "next_attempt_at": None},
        {**retry, "attempt_count": 3},
        {**retry, "sent_at": NOW},
        {**retry, **claim},
        {"status": "failed"},
        {"status": "sent", **attempted, "next_attempt_at": None},
        {"status": "sent", **attempted, "sent_at": NOW},
        {"status": "unconfirmed", **attempted},
        {"status": "unconfirmed", **attempted, **claim, "next_attempt_at": None},
        {"status": "unconfirmed", "next_attempt_at": None},
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            Notice.objects.create(execution=event, **(defaults | invalid))

    notice = Notice.objects.create(execution=event, **defaults)
    for event_kind in ("missed", "failed"):
        with pytest.raises(IntegrityError), transaction.atomic():
            Notice.objects.create(
                execution=event, **(defaults | {"event_kind": event_kind})
            )
    for execution in (other_period, other_link):
        assert Notice.objects.create(execution=execution, **defaults).pk != notice.pk

    for fields in (
        {**claim, **attempted, "next_attempt_at": None},
        retry,
        {"status": "failed", **attempted, "attempt_count": 3, "next_attempt_at": None},
        {"status": "sent", **attempted, "next_attempt_at": None, "sent_at": NOW},
        {"status": "unconfirmed", **attempted, "next_attempt_at": None},
    ):
        Notice.objects.filter(pk=notice.pk).update(
            **({"claim_token": None, "claimed_at": None, "sent_at": None} | fields)
        )

    fields = {field.column for field in Notice._meta.concrete_fields}
    assert fields == {
        "id",
        "execution_id",
        "event_kind",
        "channel",
        "status",
        "attempt_count",
        "claim_token",
        "claimed_at",
        "last_attempt_at",
        "next_attempt_at",
        "sent_at",
        "created_at",
        "updated_at",
    }
    table = Notice._meta.db_table
    with connection.cursor() as cursor:
        assert {
            column.name
            for column in connection.introspection.get_table_description(cursor, table)
        } == fields
        schema = connection.introspection.get_constraints(cursor, table)
        cursor.execute(
            "SELECT indexname, indexdef FROM pg_indexes WHERE tablename = %s", [table]
        )
        indexes = dict(cursor.fetchall())

    assert any(
        value["unique"] and value["columns"] == ["execution_id", "channel"]
        for value in schema.values()
    )
    assert any(
        value["foreign_key"] == (Execution._meta.db_table, "id")
        and value["columns"] == ["execution_id"]
        for value in schema.values()
    )
    assert (
        "(next_attempt_at, id) WHERE (next_attempt_at IS NOT NULL)"
        in indexes["activity_notice_due_idx"]
    )
    assert (
        "(claimed_at, id) WHERE (claimed_at IS NOT NULL)"
        in indexes["activity_notice_claim_idx"]
    )
    assert "(created_at)" in indexes["activity_notice_created_idx"]

    alpha.delete()
    assert list(Notice.objects.values_list("execution_id", flat=True)) == [
        other_link.pk
    ]


@pytest.mark.django_db(transaction=True)
def test_notice_migration_preserves_preexisting_activity():
    previous = [("mega", "0002_mega_verification"), ("activity", "0002_execution")]
    executor = MigrationExecutor(connection)
    latest = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate(previous)
        old_apps = executor.loader.project_state(previous).apps
        user = old_apps.get_model("auth", "User").objects.create(
            username="notice-migration-owner"
        )
        owner = old_apps.get_model("accounts", "Owner").objects.create(user_id=user.pk)
        link = old_apps.get_model("mega", "MegaLink").objects.create(
            owner_id=owner.pk,
            verification_state="verified",
            verified_credential_version=1,
            verified_at=NOW,
            automation_state="scheduled",
            **_link_fields("migration"),
        )
        old_apps.get_model("mega", "MegaVerificationAttempt").objects.create(
            link_id=link.pk,
            credential_version=1,
            status="completed",
            finished_at=NOW,
            signin_outcome="confirmed",
            signout_outcome="confirmed",
            overall_outcome="successful",
        )
        old_apps.get_model("activity", "Schedule").objects.create(
            link_id=link.pk,
            preferred_day=15,
            time_zone="UTC",
            is_enabled=True,
            effective_local_period="2026-05",
            next_due_at=datetime(2026, 5, 15, 9, tzinfo=UTC),
            last_attempted_local_period="2026-04",
            last_successful_scheduled_run_at=NOW - timedelta(days=31),
        )
        executions = old_apps.get_model("activity", "Execution").objects
        executions.create(link_id=link.pk, **_miss_fields("2026-04"))
        executions.create(
            link_id=link.pk,
            **(
                _miss_fields("2026-03")
                | {
                    "signin_outcome": "confirmed",
                    "signout_outcome": "confirmed",
                    "overall_outcome": "successful",
                    "failure_code": "",
                }
            ),
        )

        def snapshots(apps):
            return {
                (app, model): list(
                    apps.get_model(app, model).objects.order_by("pk").values()
                )
                for app, model in (
                    ("mega", "MegaLink"),
                    ("mega", "MegaVerificationAttempt"),
                    ("activity", "Schedule"),
                    ("activity", "Execution"),
                )
            }

        before = snapshots(old_apps)
        executor = MigrationExecutor(connection)
        executor.migrate(latest)
        new_apps = executor.loader.project_state(latest).apps
        after = snapshots(new_apps)
        assert set(after["mega", "MegaLink"][0]) - set(
            before["mega", "MegaLink"][0]
        ) == {"last_confirmed_signin_at"}
        after["mega", "MegaLink"][0].pop("last_confirmed_signin_at")
        # Schema migration preserves the old schedule without opting it in.
        assert after["activity", "Schedule"][0].pop("calendar_id") is None
        assert not new_apps.get_model("activity", "SharedCalendar").objects.exists()
        assert after == before
        assert not new_apps.get_model("activity", "Notice").objects.exists()
    finally:
        MigrationExecutor(connection).migrate(latest)
