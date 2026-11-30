"""Add a planting event as a task link target and a tick as a receipt kind.

An event is deleted with its planting, so its link columns cascade rather than protect
the record; the existing link rows stay valid because every one of them already names
exactly one of the four earlier targets.
"""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("garden", "0009_plantingevent_area_plantingcycle_started_on"),
        ("planner", "0002_remove_month_note"),
    ]

    operations = [
        migrations.AddField(
            model_name="tasklink",
            name="event",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="task_links",
                to="garden.plantingevent",
                verbose_name="Planting event",
            ),
        ),
        # The constraint names every target kind, so it is replaced rather than relaxed.
        migrations.RemoveConstraint(
            model_name="tasklink",
            name="task_link_exactly_one_target",
        ),
        migrations.AddConstraint(
            model_name="tasklink",
            constraint=models.CheckConstraint(
                condition=(
                    models.Q(
                        area__isnull=False,
                        crop__isnull=True,
                        variety__isnull=True,
                        planting__isnull=True,
                        event__isnull=True,
                    )
                    | models.Q(
                        area__isnull=True,
                        crop__isnull=False,
                        variety__isnull=True,
                        planting__isnull=True,
                        event__isnull=True,
                    )
                    | models.Q(
                        area__isnull=True,
                        crop__isnull=True,
                        variety__isnull=False,
                        planting__isnull=True,
                        event__isnull=True,
                    )
                    | models.Q(
                        area__isnull=True,
                        crop__isnull=True,
                        variety__isnull=True,
                        planting__isnull=False,
                        event__isnull=True,
                    )
                    | models.Q(
                        area__isnull=True,
                        crop__isnull=True,
                        variety__isnull=True,
                        planting__isnull=True,
                        event__isnull=False,
                    )
                ),
                name="task_link_exactly_one_target",
            ),
        ),
        migrations.AddConstraint(
            model_name="tasklink",
            constraint=models.UniqueConstraint(
                condition=models.Q(("event__isnull", False)),
                fields=("task", "event"),
                name="task_link_unique_event",
            ),
        ),
        migrations.RemoveConstraint(
            model_name="plannersubmission",
            name="planner_receipt_kind",
        ),
        migrations.AddConstraint(
            model_name="plannersubmission",
            constraint=models.CheckConstraint(
                condition=models.Q(("kind__in", ["task", "tick"])),
                name="planner_receipt_kind",
            ),
        ),
    ]
