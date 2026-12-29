"""Upgrade the diary schema with the entry-event link table."""

from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor

pytestmark = pytest.mark.django_db(transaction=True)

BEFORE = [("diary", "0005_diaryentry_calendar_fields")]


def seed_before_state(apps):
    """Records every scenario needs at the last state with the single event column."""
    user = apps.get_model("core", "User").objects.create(username="synthetic-event-upgrade")
    crop = apps.get_model("garden", "Crop").objects.create(
        name="Synthetic tomato", name_key="synthetic tomato"
    )
    planting = apps.get_model("garden", "Planting").objects.create(
        cycle=apps.get_model("garden", "PlantingCycle").objects.create(),
        crop=crop,
        start_year=2026,
        label="Synthetic batch",
    )
    event_model = apps.get_model("garden", "PlantingEvent")
    entry_model = apps.get_model("diary", "DiaryEntry")

    def make_event(kind, day):
        return event_model.objects.create(
            planting=planting, kind=kind, actual_date=date(2026, 5, day)
        )

    def make_entry(label, linked_event):
        return entry_model.objects.create(
            author=user,
            date=date(2026, 5, 9),
            body=f"Synthetic {label} observation",
            submission_key=uuid4(),
            event=linked_event,
        )

    return SimpleNamespace(
        planting=planting, event_model=event_model, make_event=make_event, make_entry=make_entry
    )


def remove_event_row(event_model, event):
    """Delete an event row behind the ORM's back, leaving a dangling entry event id."""
    with connection.constraint_checks_disabled(), connection.cursor() as cursor:
        cursor.execute(f"DELETE FROM {event_model._meta.db_table} WHERE id = %s", [event.pk])


def test_the_entry_event_migration_copies_links_and_skips_orphaned_event_ids():
    executor = MigrationExecutor(connection)
    latest = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate(BEFORE)
        apps = executor.loader.project_state(BEFORE).apps
        records = seed_before_state(apps)
        first_event = records.make_event("sowing", 9)
        second_event = records.make_event("harvest_start", 10)
        first_entry = records.make_entry("first", first_event)
        second_entry = records.make_entry("second", second_event)
        orphan_event = records.make_event("other", 11)
        orphan_entry = records.make_entry("orphan", orphan_event)
        remove_event_row(records.event_model, orphan_event)

        executor = MigrationExecutor(connection)
        executor.migrate(latest)
        apps = executor.loader.project_state(latest).apps
        link_model = apps.get_model("diary", "DiaryEntryEvent")
        # Every entry with a live event gains one link row naming the event's planting.
        copied = {
            (link.entry_id, link.event_id): link.planting_id for link in link_model.objects.all()
        }
        assert copied == {
            (first_entry.pk, first_event.pk): records.planting.pk,
            (second_entry.pk, second_event.pk): records.planting.pk,
        }
        # The dangling event id is skipped silently, neither copied nor fatal.
        assert not link_model.objects.filter(entry_id=orphan_entry.pk).exists()
        # One link row per event: the unique constraint rejects a second use.
        with pytest.raises(IntegrityError), transaction.atomic():
            link_model.objects.create(
                entry_id=second_entry.pk,
                event_id=first_event.pk,
                planting_id=records.planting.pk,
            )
    finally:
        MigrationExecutor(connection).migrate(latest)


def test_the_entry_event_migration_reverse_restores_the_first_event_per_entry():
    executor = MigrationExecutor(connection)
    latest = executor.loader.graph.leaf_nodes()
    try:
        executor.migrate(BEFORE)
        apps = executor.loader.project_state(BEFORE).apps
        records = seed_before_state(apps)
        first_event = records.make_event("sowing", 9)
        second_event = records.make_event("harvest_start", 10)
        first_entry = records.make_entry("first", first_event)
        second_entry = records.make_entry("second", second_event)
        orphan_event = records.make_event("other", 11)
        orphan_entry = records.make_entry("orphan", orphan_event)
        remove_event_row(records.event_model, orphan_event)

        executor = MigrationExecutor(connection)
        executor.migrate(latest)
        apps = executor.loader.project_state(latest).apps
        link_model = apps.get_model("diary", "DiaryEntryEvent")
        # A second event linked to the same entry after the upgrade.
        extra_event = apps.get_model("garden", "PlantingEvent").objects.create(
            planting_id=records.planting.pk, kind="other", actual_date=date(2026, 5, 12)
        )
        link_model.objects.create(
            entry_id=first_entry.pk, event_id=extra_event.pk, planting_id=records.planting.pk
        )

        executor = MigrationExecutor(connection)
        executor.migrate(BEFORE)
        apps = executor.loader.project_state(BEFORE).apps
        entry_model = apps.get_model("diary", "DiaryEntry")
        # The single event column keeps the first link of each entry and no more.
        assert entry_model.objects.get(pk=first_entry.pk).event_id == first_event.pk
        assert entry_model.objects.get(pk=second_entry.pk).event_id == second_event.pk
        # The orphaned entry stays unset; the restore invents nothing for it.
        assert entry_model.objects.get(pk=orphan_entry.pk).event_id is None
    finally:
        MigrationExecutor(connection).migrate(latest)
