from django.db import migrations


def putu_account(apps, schema_editor):
    users = apps.get_model("accounts", "SystemUser").objects.using(schema_editor.connection.alias)
    return users.filter(username="umum_1", first_name__iexact="Putu Sherlyna", last_name__iexact="Arini Putri")


def move_putu_to_legal_dan_umum(apps, schema_editor):
    putu_account(apps, schema_editor).update(division="Divisi Legal dan Umum")


def restore_putu_division(apps, schema_editor):
    putu_account(apps, schema_editor).filter(division="Divisi Legal dan Umum").update(division="")


class Migration(migrations.Migration):
    dependencies = [("accounts", "0031_it_division")]

    operations = [migrations.RunPython(move_putu_to_legal_dan_umum, restore_putu_division)]
