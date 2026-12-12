from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("mega", "0002_mega_verification")]

    operations = [
        migrations.AddField(
            model_name="megalink",
            name="last_confirmed_signin_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
