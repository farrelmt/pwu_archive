from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('disposisi', '0050_legal_secretary_recipient_label')]

    operations = [
        migrations.AddField(
            model_name='disposisi',
            name='signed_letter',
            field=models.FileField(blank=True, null=True, upload_to='signed_letters/'),
        ),
        migrations.AlterField(
            model_name='disposisi',
            name='status_pengajuan',
            field=models.CharField(
                choices=[
                    ('DIBUAT', 'Disposisi Telah Dibuat'),
                    ('DIAJUKAN', 'Disposisi Telah Diajukan'),
                    ('DIISI', 'Disposisi Telah Diisi'),
                    ('DIBAGIKAN', 'Disposisi Telah Dibagikan'),
                    ('VERIFIKASI', 'Menunggu Persetujuan Sekretaris'),
                    ('SELESAI', 'Disposisi Telah Selesai'),
                    ('ARSIP', 'Data Arsip'),
                    ('TUNGGU_TTD', 'Menunggu Tanda Tangan'),
                    ('TERIMA_TTD', 'Menunggu Penerimaan Sekretaris'),
                ],
                default='DIBUAT',
                max_length=10,
            ),
        ),
    ]
