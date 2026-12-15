from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('disposisi', '0043_disposisi_klasifikasi')]

    operations = [
        migrations.AddField(
            model_name='disposisi', name='petunjuk_no_surat_lain',
            field=models.TextField(blank=True, default=''),
        ),
        migrations.AddField(
            model_name='disposisi', name='keterangan',
            field=models.TextField(blank=True, default=''),
        ),
        migrations.AlterField(
            model_name='disposisi', name='tujuan',
            field=models.CharField(
                blank=True, choices=[('DIRUT', 'Direktur Utama'), ('DIR', 'Direktur'), ('DIREKSI', 'Direksi')],
                default='', max_length=20,
            ),
        ),
    ]
