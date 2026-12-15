from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("risk_management", "0020_riskmonitoring_is_priority"),
    ]

    operations = [
        migrations.AlterField(
            model_name="risktreatment",
            name="action_plan",
            field=models.TextField(blank=True, verbose_name="Rencana aksi perlakuan risiko"),
        ),
    ]
