from django.db import migrations


def sync_outgoing_letter_numbers(apps, schema_editor):
    Disposisi = apps.get_model('disposisi', 'Disposisi')
    rows = list(
        Disposisi.objects.filter(
            document_type='surat_keluar', is_legacy_import=False,
        ).exclude(id_agenda__isnull=True).exclude(id_agenda='')
    )
    for row in rows:
        row.nomor_surat = row.id_agenda
    if rows:
        Disposisi.objects.bulk_update(rows, ['nomor_surat'], batch_size=500)


class Migration(migrations.Migration):
    dependencies = [('disposisi', '0044_surat_keluar_archive_fields')]

    operations = [migrations.RunPython(sync_outgoing_letter_numbers, migrations.RunPython.noop)]
