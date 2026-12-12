from django.db import migrations, models


def flag_failed_writes(apps, schema_editor):
    requests = apps.get_model("activity", "BackupRequest").objects
    requests.using(schema_editor.connection.alias).filter(
        status="failed", attempts__gt=0
    ).update(cleanup_pending=True)


class Migration(migrations.Migration):
    dependencies = [("activity", "0006_backup_request")]

    operations = [
        migrations.AddField(
            model_name="backuprequest",
            name="cleanup_pending",
            field=models.BooleanField(default=False),
        ),
        migrations.RunPython(flag_failed_writes, migrations.RunPython.noop),
    ]
