from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('disposisi', '0039_disposisilog_cancel_completed'),
    ]

    operations = [
        migrations.AddField(
            model_name='disposisi',
            name='document_type',
            field=models.CharField(
                choices=[
                    ('surat_masuk', 'Surat Masuk'),
                    ('nota_dinas', 'Nota Dinas'),
                    ('surat_keluar', 'Surat Keluar'),
                ],
                default='surat_masuk',
                max_length=20,
            ),
        ),
    ]
