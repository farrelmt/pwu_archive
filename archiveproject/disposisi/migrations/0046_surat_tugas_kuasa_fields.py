from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('disposisi', '0045_outgoing_letter_numbers')]

    operations = [
        migrations.AddField(
            model_name='disposisi', name='kepada',
            field=models.CharField(blank=True, default='', max_length=255),
        ),
        migrations.AddField(
            model_name='disposisi', name='jenis_surat',
            field=models.CharField(
                blank=True, default='', max_length=12,
                choices=[
                    ('tugas', 'Surat Tugas'),
                    ('kuasa', 'Surat Kuasa'),
                    ('pernyataan', 'Surat Pernyataan'),
                ],
            ),
        ),
    ]
