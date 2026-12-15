from django.core.validators import FileExtensionValidator
from django.db import migrations, models
import disposisi.models


def update_classification_values(apps, schema_editor):
    Disposisi = apps.get_model('disposisi', 'Disposisi')
    for old, new in (
        ('rendah', 'biasa'),
        ('sedang', 'penting'),
        ('tinggi', 'rahasia'),
    ):
        Disposisi.objects.filter(klasifikasi=old).update(klasifikasi=new)


class Migration(migrations.Migration):
    dependencies = [('disposisi', '0046_surat_tugas_kuasa_fields')]

    operations = [
        migrations.AlterField(
            model_name='disposisi', name='klasifikasi',
            field=models.CharField(
                blank=True,
                choices=[
                    ('biasa', 'Biasa'),
                    ('penting', 'Penting'),
                    ('rahasia', 'Rahasia'),
                ],
                default='', max_length=10,
            ),
        ),
        migrations.AlterField(
            model_name='disposisi', name='dokumen_surat_masuk',
            field=models.FileField(
                blank=True, null=True,
                upload_to=disposisi.models.Disposisi.rename_dokumen_surat,
                validators=[FileExtensionValidator(allowed_extensions=['pdf', 'jpg', 'jpeg', 'png'])],
            ),
        ),
        migrations.RunPython(update_classification_values, migrations.RunPython.noop),
    ]
