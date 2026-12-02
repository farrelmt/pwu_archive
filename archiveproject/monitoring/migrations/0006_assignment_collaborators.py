from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("monitoring", "0005_assignment_notes"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="assignment",
            name="primary_responsibility",
            field=models.CharField(blank=True, max_length=220, verbose_name="Tanggung jawab utama"),
        ),
        migrations.CreateModel(
            name="AssignmentCollaborator",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("responsibility", models.CharField(max_length=220, verbose_name="Tanggung jawab")),
                ("assignment", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="collaborators", to="monitoring.assignment")),
                ("user", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="monitoring_collaborations", to=settings.AUTH_USER_MODEL)),
            ],
            options={"ordering": ["pk"]},
        ),
        migrations.AddConstraint(
            model_name="assignmentcollaborator",
            constraint=models.UniqueConstraint(fields=("assignment", "user"), name="unique_assignment_collaborator"),
        ),
    ]
