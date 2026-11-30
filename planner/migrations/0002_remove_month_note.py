"""Drop the shared month note in favour of the month's own items.

The note is removed rather than kept without a reader, so the stored bodies and the
receipts of kind ``note`` go with it. That is the one deliberate exception to receipts
being immutable while their record exists, recorded in the backup guide.
"""

from django.db import migrations, models


def delete_month_notes(apps, schema_editor):
    """Delete the note receipts first, then the notes they could point at."""
    alias = schema_editor.connection.alias
    submission = apps.get_model("planner", "PlannerSubmission")
    submission.objects.using(alias).filter(kind="note").delete()
    apps.get_model("planner", "MonthNote").objects.using(alias).all().delete()


class Migration(migrations.Migration):

    dependencies = [
        ("planner", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(delete_month_notes, migrations.RunPython.noop),
        # The constraint names the note field, which Django will not remove while it exists.
        migrations.RemoveConstraint(
            model_name="plannersubmission",
            name="planner_receipt_one_target",
        ),
        migrations.RemoveField(
            model_name="plannersubmission",
            name="note",
        ),
        # Only after the note rows are gone may the kind constraint name one kind.
        migrations.RemoveConstraint(
            model_name="plannersubmission",
            name="planner_receipt_kind",
        ),
        migrations.AddConstraint(
            model_name="plannersubmission",
            constraint=models.CheckConstraint(
                condition=models.Q(("kind", "task")), name="planner_receipt_kind"
            ),
        ),
        migrations.DeleteModel(
            name="MonthNote",
        ),
    ]
