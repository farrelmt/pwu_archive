from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("monitoring", "0006_assignment_collaborators"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="ResolutionEntry",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("performed_on", models.DateField(verbose_name="Tanggal")),
                ("description", models.TextField(max_length=1000, verbose_name="Yang dilakukan")),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("assignment", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="resolution_entries", to="monitoring.assignment")),
                ("created_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="monitoring_resolution_entries", to=settings.AUTH_USER_MODEL)),
            ],
            options={"ordering": ["-performed_on", "-pk"]},
        ),
    ]
