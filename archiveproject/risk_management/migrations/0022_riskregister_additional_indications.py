from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("risk_management", "0021_risktreatment_optional_action_plan"),
    ]

    operations = [
        migrations.AddField(
            model_name="riskregister",
            name="additional_indications",
            field=models.JSONField(blank=True, default=list, verbose_name="Indikasi risiko tambahan"),
        ),
    ]
