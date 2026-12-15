from django.db import migrations, models


def set_fachrudin_role(apps, schema_editor):
    users = apps.get_model("accounts", "SystemUser").objects.using(schema_editor.connection.alias)
    users.filter(username="spi_1", first_name__iexact="Fachrudin", role="employee").update(role="komite_audit")


def restore_fachrudin_role(apps, schema_editor):
    users = apps.get_model("accounts", "SystemUser").objects.using(schema_editor.connection.alias)
    users.filter(username="spi_1", first_name__iexact="Fachrudin", role="komite_audit").update(role="employee")


class Migration(migrations.Migration):
    dependencies = [("accounts", "0029_rename_legal_secretary_account")]

    operations = [
        migrations.AlterField(
            model_name="systemuser",
            name="role",
            field=models.CharField(
                max_length=30,
                choices=[
                    ("admin", "Admin"),
                    ("sekretaris", "Sekretaris"),
                    ("kadiv", "Kepala Divisi"),
                    ("direktur", "Direktur"),
                    ("direktur_utama", "Direktur Utama"),
                    ("direktur_umum", "Direktur"),
                    ("kadiv_akuntansi", "Kepala Divisi Akuntansi"),
                    ("kadiv_keuangan", "Kepala Divisi Keuangan"),
                    ("kadiv_risiko", "Kepala Divisi Manajemen Risiko"),
                    ("kadiv_legal_umum", "Plt. Ketua Divisi Legal dan Umum / Sekretaris Perusahaan"),
                    ("kadiv_aset", "Kepala Divisi Aset"),
                    ("kadiv_spi", "Kepala SPI"),
                    ("komite_audit", "Komite Audit"),
                    ("employee", "Pegawai"),
                ],
            ),
        ),
        migrations.RunPython(set_fachrudin_role, restore_fachrudin_role),
    ]
