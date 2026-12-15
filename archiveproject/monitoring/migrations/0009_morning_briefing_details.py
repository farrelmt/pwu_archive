from django.conf import settings
from django.db import migrations, models

import monitoring.models


class Migration(migrations.Migration):
    dependencies = [
        ("monitoring", "0008_briefingentry"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="briefingentry",
            name="title",
            field=models.CharField(blank=True, max_length=220, verbose_name="Materi"),
        ),
        migrations.AddField(
            model_name="briefingentry",
            name="attendees",
            field=models.ManyToManyField(
                blank=True, related_name="monitoring_briefing_attendance",
                to=settings.AUTH_USER_MODEL, verbose_name="Daftar hadir",
            ),
        ),
        migrations.AddField(
            model_name="briefingentry",
            name="signature_image",
            field=models.ImageField(
                blank=True, upload_to=monitoring.models.briefing_signature_path,
                verbose_name="Foto tanda tangan absensi",
            ),
        ),
    ]
