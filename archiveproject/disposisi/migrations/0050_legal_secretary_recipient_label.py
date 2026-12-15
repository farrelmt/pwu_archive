from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('disposisi', '0049_disposisilog_previous_step'),
    ]

    operations = [
        migrations.AlterField(
            model_name='disposisirecipient',
            name='role',
            field=models.CharField(
                choices=[
                    ('direktur_utama', 'Direktur Utama'),
                    ('direktur', 'Direktur'),
                    ('direktur_umum', 'Direktur'),
                    ('kadiv_akuntansi', 'Kepala Divisi Akuntansi'),
                    ('kadiv_keuangan', 'Kepala Divisi Keuangan'),
                    ('kadiv_risiko', 'Kepala Divisi Manajemen Risiko'),
                    ('kadiv_legal_umum', 'Plt. Ketua Divisi Legal dan Umum / Sekretaris Perusahaan'),
                    ('kadiv_aset', 'Kepala Divisi Aset'),
                    ('kadiv_spi', 'Kepala SPI'),
                    ('wirajatim_kso', 'KSO'),
                ],
                max_length=30,
            ),
        ),
    ]
