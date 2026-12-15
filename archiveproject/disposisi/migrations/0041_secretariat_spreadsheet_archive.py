from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('disposisi', '0040_disposisi_document_type'),
    ]

    operations = [
        migrations.AddField(
            model_name='disposisi',
            name='is_legacy_import',
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name='disposisi',
            name='legacy_data',
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name='disposisi',
            name='source_cover_url',
            field=models.URLField(blank=True, default=''),
        ),
        migrations.AddField(
            model_name='disposisi',
            name='source_document_url',
            field=models.URLField(blank=True, default=''),
        ),
        migrations.AlterField(
            model_name='disposisi',
            name='document_type',
            field=models.CharField(
                choices=[
                    ('surat_masuk', 'Surat Masuk'),
                    ('nota_dinas', 'Nota Dinas'),
                    ('surat_keluar', 'Surat Keluar'),
                    ('surat_tugas_kuasa', 'Surat Tugas/Kuasa'),
                ],
                default='surat_masuk',
                max_length=20,
            ),
        ),
        migrations.AlterField(
            model_name='disposisi',
            name='id_agenda',
            field=models.CharField(blank=True, max_length=100, null=True),
        ),
        migrations.AlterField(
            model_name='disposisi',
            name='nomor_agenda',
            field=models.CharField(blank=True, default='', max_length=100),
        ),
        migrations.AlterField(
            model_name='disposisi',
            name='nomor_surat',
            field=models.CharField(max_length=255),
        ),
        migrations.AlterField(
            model_name='disposisi',
            name='pengirim',
            field=models.CharField(max_length=255),
        ),
        migrations.AlterField(
            model_name='disposisi',
            name='lampiran',
            field=models.CharField(max_length=255),
        ),
        migrations.AlterField(
            model_name='disposisi',
            name='tembusan',
            field=models.CharField(max_length=255),
        ),
        migrations.AlterField(
            model_name='disposisi',
            name='tujuan_disposisi',
            field=models.CharField(max_length=255),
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
                ],
                default='DIBUAT',
                max_length=10,
            ),
        ),
        migrations.AlterField(
            model_name='disposisi',
            name='tanggal_surat',
            field=models.DateField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name='disposisi',
            name='tanggal_surat_diterima',
            field=models.DateField(blank=True, null=True),
        ),
    ]
