from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('disposisi', '0042_offline_recipient_options'),
    ]

    operations = [
        migrations.AddField(
            model_name='disposisi',
            name='klasifikasi',
            field=models.CharField(
                blank=True,
                choices=[
                    ('rendah', 'Rendah'),
                    ('sedang', 'Sedang'),
                    ('tinggi', 'Tinggi'),
                ],
                default='',
                max_length=10,
            ),
        ),
    ]
