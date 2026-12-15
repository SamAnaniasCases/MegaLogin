import uuid

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("activity", "0007_backup_cleanup_pending")]

    operations = [
        migrations.CreateModel(
            name="WorkerWake",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("scope", models.CharField(max_length=6)),
                ("event_id", models.CharField(max_length=32)),
                ("generation", models.PositiveBigIntegerField(default=1)),
                ("pending_at", models.DateTimeField(auto_now_add=True)),
                ("completed_at", models.DateTimeField(db_index=True, null=True)),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        fields=["scope", "event_id"], name="worker_wake_event"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(scope__in=["due", "queued"]),
                        name="worker_wake_scope",
                    ),
                ]
            },
        ),
    ]
