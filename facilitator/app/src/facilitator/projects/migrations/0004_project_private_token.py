from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("projects", "0003_message_option"),
    ]

    operations = [
        migrations.AddField(
            model_name="project",
            name="private_token",
            field=models.CharField(blank=True, editable=False, max_length=64, null=True, unique=True),
        ),
    ]
