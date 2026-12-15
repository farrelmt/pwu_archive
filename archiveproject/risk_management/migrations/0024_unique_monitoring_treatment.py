from django.db import migrations, models


def remove_repeated_quarter_actions(apps, schema_editor):
    Action = apps.get_model("risk_management", "RiskActionPlan")
    actions = Action.objects.using(schema_editor.connection.alias).filter(
        monitoring__risk__risk_code="B/AKT/004/001",
        monitoring__year=2026,
        monitoring__quarter=3,
        treatment__isnull=False,
    )
    originals = {}
    for action in actions.order_by("pk"):
        original = originals.setdefault(action.treatment_id, action)
        if original.pk == action.pk:
            continue
        if (
            original.realization.strip()
            and original.realization.strip().casefold() != "belum terealisasi"
            and action.realization.strip().casefold() == "belum terealisasi"
            and action.target_date is None
            and action.realization_date is None
            and action.progress == 0
            and action.status == "planned"
            and action.description == original.description
            and action.responsible_person == original.responsible_person
        ):
            action.delete(using=schema_editor.connection.alias)
        else:
            raise RuntimeError("Conflicting realization details for B/AKT/004/001, Triwulan III 2026.")


class Migration(migrations.Migration):
    dependencies = [("risk_management", "0023_riskregister_risk_year")]

    operations = [
        migrations.RunPython(remove_repeated_quarter_actions, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="riskactionplan",
            constraint=models.UniqueConstraint(
                fields=("monitoring", "treatment"),
                condition=models.Q(treatment__isnull=False),
                name="risk_monitoring_treatment_unique",
            ),
        ),
    ]
