from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("monitoring", "0007_resolution_entries"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="BriefingEntry",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("kind", models.CharField(choices=[("morning", "Briefing Pagi"), ("evening", "Briefing Sore")], max_length=7)),
                ("briefing_date", models.DateField(verbose_name="Tanggal briefing")),
                ("content", models.TextField(max_length=6000)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("author", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="monitoring_briefing_entries", to=settings.AUTH_USER_MODEL)),
            ],
            options={
                "ordering": ["-briefing_date", "-pk"],
                "indexes": [models.Index(fields=["kind", "briefing_date"], name="monitor_briefing_kind_date")],
                "constraints": [
                    models.UniqueConstraint(condition=models.Q(kind="morning"), fields=("briefing_date",), name="monitor_one_morning_per_day"),
                    models.UniqueConstraint(condition=models.Q(kind="evening"), fields=("briefing_date", "author"), name="monitor_one_evening_per_person"),
                ],
            },
        ),
    ]
