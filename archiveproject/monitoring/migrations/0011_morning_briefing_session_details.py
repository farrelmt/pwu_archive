from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("monitoring", "0010_alter_assignment_division")]

    operations = [
        migrations.AddField(
            model_name="briefingentry",
            name="start_time",
            field=models.TimeField(blank=True, null=True, verbose_name="Pukul"),
        ),
        migrations.AddField(
            model_name="briefingentry",
            name="location",
            field=models.TextField(blank=True, max_length=500, verbose_name="Tempat"),
        ),
        migrations.AddField(
            model_name="briefingentry",
            name="event_name",
            field=models.CharField(blank=True, max_length=220, verbose_name="Acara"),
        ),
        migrations.AddField(
            model_name="briefingentry",
            name="attendance_recorded",
            field=models.BooleanField(default=False),
        ),
    ]
