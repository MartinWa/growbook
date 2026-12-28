"""Backfill the event kind on planting links written before the field existed.

Every link the task form writes now carries the event type a tick records on the
planting; a row saved before that field existed has none, and a tick would not know
which event to create. Such rows get ``other`` — the kind that claims nothing more
specific — while links that already carry a kind and links to other targets are left
alone. The reverse clears the kind back to null on planting links, restoring the
pre-field shape; like any data reverse it cannot tell a backfilled ``other`` from one
chosen later, so it is best used immediately after the forward migration.
"""

from django.db import migrations


def backfill_event_kind(apps, schema_editor):
    TaskLink = apps.get_model("planner", "TaskLink")
    TaskLink.objects.using(schema_editor.connection.alias).filter(
        planting__isnull=False, event_kind__isnull=True
    ).update(event_kind="other")


def clear_event_kind(apps, schema_editor):
    TaskLink = apps.get_model("planner", "TaskLink")
    TaskLink.objects.using(schema_editor.connection.alias).filter(
        planting__isnull=False, event_kind="other"
    ).update(event_kind=None)


class Migration(migrations.Migration):

    dependencies = [
        ("planner", "0004_tasklink_event_kind_and_more"),
    ]

    operations = [
        migrations.RunPython(backfill_event_kind, clear_event_kind),
    ]
