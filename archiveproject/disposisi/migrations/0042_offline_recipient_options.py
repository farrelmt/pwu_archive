from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('disposisi', '0041_secretariat_spreadsheet_archive'),
    ]

    operations = [
        migrations.AddField(
            model_name='disposisi',
            name='offline_other_recipient',
            field=models.CharField(blank=True, default='', max_length=255),
        ),
        migrations.AlterField(
            model_name='disposisirecipient',
            name='role',
            field=models.CharField(choices=[
                ('direktur_utama', 'Direktur Utama'),
                ('direktur', 'Direktur'),
                ('direktur_umum', 'Direktur'),
                ('kadiv_akuntansi', 'Kepala Divisi Akuntansi'),
                ('kadiv_keuangan', 'Kepala Divisi Keuangan'),
                ('kadiv_risiko', 'Kepala Divisi Manajemen Risiko'),
                ('kadiv_legal_umum', 'Kepala Divisi Legal dan Umum/Sekretaris Perusahaan'),
                ('kadiv_aset', 'Kepala Divisi Aset'),
                ('kadiv_spi', 'Kepala SPI'),
                ('wirajatim_kso', 'KSO'),
            ], max_length=30),
        ),
    ]
