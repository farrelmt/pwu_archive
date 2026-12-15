from django.db import migrations, models

import monitoring.models


class Migration(migrations.Migration):
    dependencies = [("monitoring", "0011_morning_briefing_session_details")]

    operations = [
        migrations.AlterField(
            model_name="briefingentry",
            name="signature_image",
            field=models.FileField(
                blank=True, upload_to=monitoring.models.briefing_signature_path,
                verbose_name="Tanda tangan absensi",
            ),
        ),
        migrations.AddField(
            model_name="briefingentry",
            name="documentation_photo",
            field=models.ImageField(
                blank=True, upload_to=monitoring.models.briefing_documentation_path,
                verbose_name="Foto dokumentasi briefing pagi",
            ),
        ),
    ]
