import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("builds", "0007_build_factory"),
    ]

    operations = [
        migrations.AddField(
            model_name="build",
            name="base",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="changes",
                to="builds.build",
            ),
        ),
        migrations.AddField(
            model_name="build",
            name="change_request",
            field=models.TextField(blank=True),
        ),
    ]
