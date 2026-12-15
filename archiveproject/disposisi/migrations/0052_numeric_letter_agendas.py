import re

from django.db import migrations


def remove_date_suffix(apps, schema_editor):
    letter_model = apps.get_model('disposisi', 'Disposisi')
    letters = letter_model.objects.using(schema_editor.connection.alias).filter(
        document_type__in=['surat_keluar', 'surat_tugas_kuasa'],
        nomor_agenda__contains='/',
    )
    changed = []
    for letter in letters.only('pk', 'nomor_agenda').iterator():
        match = re.fullmatch(r'(\d+(?:\.\d+)?)/[IVXLCDM]+/\d{4}', letter.nomor_agenda.strip())
        if match:
            letter.nomor_agenda = match.group(1)
            changed.append(letter)
    letters.bulk_update(changed, ['nomor_agenda'], batch_size=500)


class Migration(migrations.Migration):
    dependencies = [('disposisi', '0051_letter_signature_workflow')]
    operations = [migrations.RunPython(remove_date_suffix, migrations.RunPython.noop)]
