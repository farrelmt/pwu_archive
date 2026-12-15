from django.db import migrations, models


def rename_legal_secretary(apps, schema_editor):
    users = apps.get_model('accounts', 'SystemUser').objects.using(schema_editor.connection.alias)
    if not users.filter(username='sekper_0').exists():
        users.filter(username='legal_umum_0', role='kadiv_legal_umum').update(username='sekper_0')


class Migration(migrations.Migration):
    dependencies = [
        ('accounts', '0028_alter_systemuser_role'),
    ]

    operations = [
        migrations.AlterField(
            model_name='systemuser',
            name='role',
            field=models.CharField(
                choices=[
                    ('admin', 'Admin'),
                    ('sekretaris', 'Sekretaris'),
                    ('kadiv', 'Kepala Divisi'),
                    ('direktur', 'Direktur'),
                    ('direktur_utama', 'Direktur Utama'),
                    ('direktur_umum', 'Direktur'),
                    ('kadiv_akuntansi', 'Kepala Divisi Akuntansi'),
                    ('kadiv_keuangan', 'Kepala Divisi Keuangan'),
                    ('kadiv_risiko', 'Kepala Divisi Manajemen Risiko'),
                    ('kadiv_legal_umum', 'Plt. Ketua Divisi Legal dan Umum / Sekretaris Perusahaan'),
                    ('kadiv_aset', 'Kepala Divisi Aset'),
                    ('kadiv_spi', 'Kepala SPI'),
                    ('employee', 'Pegawai'),
                ],
                max_length=30,
            ),
        ),
        migrations.RunPython(rename_legal_secretary, migrations.RunPython.noop),
    ]
