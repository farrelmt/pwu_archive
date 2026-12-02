from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("monitoring", "0004_assignment_public_id"),
    ]

    operations = [
        migrations.AddField(
            model_name="assignment",
            name="notes",
            field=models.TextField(blank=True, verbose_name="Keterangan"),
        ),
    ]
