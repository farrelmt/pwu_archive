from django.db import migrations, models


def move_farrel_to_it(apps, schema_editor):
    users = apps.get_model("accounts", "SystemUser").objects.using(schema_editor.connection.alias)
    users.filter(username="it_pwu", first_name__iexact="Farrel", last_name__iexact="Muhammad Taqi").update(division="IT")


def restore_farrel_division(apps, schema_editor):
    users = apps.get_model("accounts", "SystemUser").objects.using(schema_editor.connection.alias)
    users.filter(
        username="it_pwu", first_name__iexact="Farrel", last_name__iexact="Muhammad Taqi", division="IT",
    ).update(division="Lainnya")


class Migration(migrations.Migration):
    dependencies = [("accounts", "0030_komite_audit_role")]

    operations = [
        migrations.AlterField(
            model_name="systemuser",
            name="division",
            field=models.CharField(
                max_length=120,
                verbose_name="Divisi",
                blank=True,
                default="",
                choices=[
                    ("", "Berdasarkan username"),
                    ("Direksi", "Direksi"),
                    ("Divisi Akuntansi", "Divisi Akuntansi"),
                    ("Divisi Aset", "Divisi Aset"),
                    ("Divisi Keuangan", "Divisi Keuangan"),
                    ("Divisi Legal dan Umum", "Divisi Legal dan Umum"),
                    ("Divisi Manajemen Risiko", "Divisi Manajemen Risiko"),
                    ("Divisi Sekretaris", "Divisi Sekretaris"),
                    ("Divisi Satuan Pengawas Internal", "Divisi Satuan Pengawas Internal"),
                    ("Divisi Umum", "Divisi Umum"),
                    ("Humas", "Humas"),
                    ("HRD", "HRD"),
                    ("Wirajatim KSO", "Wirajatim KSO"),
                    ("Divisi Umum & Legal", "Divisi Umum & Legal"),
                    ("IT", "IT"),
                    ("Lainnya", "Lainnya"),
                ],
            ),
        ),
        migrations.RunPython(move_farrel_to_it, restore_farrel_division),
    ]
