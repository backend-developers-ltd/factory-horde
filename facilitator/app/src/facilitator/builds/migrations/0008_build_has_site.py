from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("builds", "0007_build_factory"),
    ]

    operations = [
        migrations.AddField(
            model_name="build",
            name="has_site",
            field=models.BooleanField(blank=True, null=True),
        ),
    ]
