from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("risk_management", "0022_riskregister_additional_indications")]

    operations = [
        migrations.AddField(
            model_name="riskregister",
            name="risk_year",
            field=models.PositiveSmallIntegerField(
                "Tahun Risiko", null=True, blank=True,
                validators=[MinValueValidator(1), MaxValueValidator(9999)],
            ),
        ),
    ]
