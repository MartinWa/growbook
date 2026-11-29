import django.db.models.deletion
from django.db import migrations, models


def copy_entry_events(apps, schema_editor):
    """Move every entry's single event into the link table its planting already names."""
    DiaryEntry = apps.get_model("diary", "DiaryEntry")
    DiaryEntryEvent = apps.get_model("diary", "DiaryEntryEvent")
    PlantingEvent = apps.get_model("garden", "PlantingEvent")
    plantings = dict(PlantingEvent.objects.values_list("pk", "planting_id"))
    DiaryEntryEvent.objects.bulk_create(
        DiaryEntryEvent(
            entry_id=entry_id, event_id=event_id, planting_id=plantings[event_id]
        )
        for entry_id, event_id in DiaryEntry.objects.exclude(event__isnull=True).values_list(
            "pk", "event_id"
        )
        if event_id in plantings
    )


def restore_entry_events(apps, schema_editor):
    """Keep the first event of an entry, which a single-event column can hold."""
    DiaryEntry = apps.get_model("diary", "DiaryEntry")
    DiaryEntryEvent = apps.get_model("diary", "DiaryEntryEvent")
    for entry_id, event_id in DiaryEntryEvent.objects.order_by("id").values_list(
        "entry_id", "event_id"
    ):
        DiaryEntry.objects.filter(pk=entry_id, event__isnull=True).update(event_id=event_id)


class Migration(migrations.Migration):

    dependencies = [
        ("diary", "0005_diaryentry_calendar_fields"),
        ("garden", "0009_plantingevent_area_plantingcycle_started_on"),
    ]

    operations = [
        migrations.CreateModel(
            name="DiaryEntryEvent",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                (
                    "entry",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="events",
                        to="diary.diaryentry",
                    ),
                ),
                (
                    "event",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="diary_entry_events",
                        to="garden.plantingevent",
                        verbose_name="Planting event",
                    ),
                ),
                (
                    "planting",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="garden.planting",
                        verbose_name="Planting",
                    ),
                ),
            ],
            options={
                "verbose_name": "Diary entry event",
                "verbose_name_plural": "Diary entry events",
                "ordering": ["id"],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("event",), name="diary_entry_event_unique_event"
                    )
                ],
            },
        ),
        migrations.RunPython(copy_entry_events, restore_entry_events),
        migrations.RemoveField(model_name="diaryentry", name="event"),
    ]
