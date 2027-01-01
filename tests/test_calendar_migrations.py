"""Upgrade the calendar schema with synthetic note rows and receipts."""

from datetime import date
from uuid import uuid4

import pytest
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor

pytestmark = pytest.mark.django_db(transaction=True)


def test_the_month_note_migration_drops_notes_and_note_receipts_and_keeps_tasks():
    executor = MigrationExecutor(connection)
    latest = executor.loader.graph.leaf_nodes()
    before = [("planner", "0001_initial")]
    try:
        executor.migrate(before)
        apps = executor.loader.project_state(before).apps
        user = apps.get_model("core", "User").objects.create(username="synthetic-note-upgrade")
        note = apps.get_model("planner", "MonthNote").objects.create(
            year=2026, month=5, body="Synthetic shared note"
        )
        task = apps.get_model("planner", "PlannedTask").objects.create(
            planned_date=date(2026, 5, 10), title="Synthetic kept task"
        )
        note_key, task_key = uuid4(), uuid4()
        submission = apps.get_model("planner", "PlannerSubmission")
        submission.objects.create(
            key=note_key, author=user, kind="note", note=note, payload_sha256="0" * 64
        )
        submission.objects.create(
            key=task_key, author=user, kind="task", task=task, payload_sha256="1" * 64
        )

        executor = MigrationExecutor(connection)
        executor.migrate(latest)
        apps = executor.loader.project_state(latest).apps
        submission = apps.get_model("planner", "PlannerSubmission")
        # The note and its receipt are deliberately gone; the task and its receipt stay.
        assert not submission.objects.filter(key=note_key).exists()
        assert submission.objects.get(key=task_key).task_id == task.pk
        assert apps.get_model("planner", "PlannedTask").objects.filter(pk=task.pk).exists()
        # The narrowed constraint accepts the task kind and nothing else.
        with pytest.raises(IntegrityError), transaction.atomic():
            submission.objects.filter(key=task_key).update(kind="note")
    finally:
        MigrationExecutor(connection).migrate(latest)


def test_the_event_link_migration_keeps_existing_task_links_and_accepts_a_tick():
    executor = MigrationExecutor(connection)
    latest = executor.loader.graph.leaf_nodes()
    before = [("planner", "0002_remove_month_note")]
    try:
        executor.migrate(before)
        apps = executor.loader.project_state(before).apps
        user = apps.get_model("core", "User").objects.create(username="synthetic-link-upgrade")
        crop = apps.get_model("garden", "Crop").objects.create(
            name="Synthetic tomato", name_key="synthetic tomato"
        )
        task = apps.get_model("planner", "PlannedTask").objects.create(
            planned_date=date(2026, 5, 10), title="Synthetic kept task"
        )
        link = apps.get_model("planner", "TaskLink").objects.create(task=task, crop=crop)

        executor = MigrationExecutor(connection)
        executor.migrate(latest)
        apps = executor.loader.project_state(latest).apps
        # A link row written before the event target existed survives the table rebuild.
        kept = apps.get_model("planner", "TaskLink").objects.get(pk=link.pk)
        assert (kept.crop_id, kept.event_id) == (crop.pk, None)
        submission = apps.get_model("planner", "PlannerSubmission")
        # Author and task are read through this state's own models, not the earlier ones.
        author = apps.get_model("core", "User").objects.get(pk=user.pk)
        migrated_task = apps.get_model("planner", "PlannedTask").objects.get(pk=task.pk)
        submission.objects.create(
            key=uuid4(), author=author, kind="tick", task=migrated_task, payload_sha256="2" * 64
        )
        # The note kind stays gone: the tick widened the constraint, it did not relax it.
        with pytest.raises(IntegrityError), transaction.atomic():
            submission.objects.filter(kind="tick").update(kind="note")
    finally:
        MigrationExecutor(connection).migrate(latest)


def test_the_event_kind_backfill_gives_legacy_planting_links_the_other_kind():
    executor = MigrationExecutor(connection)
    latest = executor.loader.graph.leaf_nodes()
    before = [("planner", "0004_tasklink_event_kind_and_more")]
    try:
        executor.migrate(before)
        apps = executor.loader.project_state(before).apps
        crop = apps.get_model("garden", "Crop").objects.create(
            name="Synthetic tomato", name_key="synthetic tomato"
        )
        cycle_model = apps.get_model("garden", "PlantingCycle")
        planting_model = apps.get_model("garden", "Planting")
        task_model = apps.get_model("planner", "PlannedTask")
        link_model = apps.get_model("planner", "TaskLink")

        def planting(label):
            # One cycle per planting: a cycle holds one variety-less member.
            return planting_model.objects.create(
                cycle=cycle_model.objects.create(), crop=crop, start_year=2026, label=label
            )

        legacy = task_model.objects.create(planned_date=date(2026, 5, 10), title="Legacy task")
        legacy_link = link_model.objects.create(task=legacy, planting=planting("Legacy batch"))
        kinded = task_model.objects.create(planned_date=date(2026, 5, 10), title="Kinded task")
        kinded_link = link_model.objects.create(
            task=kinded, planting=planting("Kinded batch"), event_kind="sowing"
        )
        plain = task_model.objects.create(planned_date=date(2026, 5, 10), title="Plain task")
        plain_link = link_model.objects.create(task=plain, crop=crop)

        executor = MigrationExecutor(connection)
        executor.migrate(latest)
        apps = executor.loader.project_state(latest).apps
        link_model = apps.get_model("planner", "TaskLink")
        # A planting link written before the kind existed gets the unspecific kind.
        assert link_model.objects.get(pk=legacy_link.pk).event_kind == "other"
        # A link that already carries a kind and a link to another target are untouched.
        assert link_model.objects.get(pk=kinded_link.pk).event_kind == "sowing"
        assert link_model.objects.get(pk=plain_link.pk).event_kind is None

        # The reverse clears the backfilled kind back to null, restoring the old shape.
        executor = MigrationExecutor(connection)
        executor.migrate(before)
        apps = executor.loader.project_state(before).apps
        link_model = apps.get_model("planner", "TaskLink")
        assert link_model.objects.get(pk=legacy_link.pk).event_kind is None
        assert link_model.objects.get(pk=kinded_link.pk).event_kind == "sowing"
        assert link_model.objects.get(pk=plain_link.pk).event_kind is None
    finally:
        MigrationExecutor(connection).migrate(latest)


def test_the_series_migration_keeps_tasks_and_enforces_one_occurrence_per_date():
    executor = MigrationExecutor(connection)
    latest = executor.loader.graph.leaf_nodes()
    before = [("planner", "0005_backfill_tasklink_event_kind")]
    try:
        executor.migrate(before)
        apps = executor.loader.project_state(before).apps
        task = apps.get_model("planner", "PlannedTask").objects.create(
            planned_date=date(2026, 5, 10), title="Synthetic kept task"
        )

        executor = MigrationExecutor(connection)
        executor.migrate(latest)
        apps = executor.loader.project_state(latest).apps
        task_model = apps.get_model("planner", "PlannedTask")
        # The plain task survives with the new nullable columns empty.
        kept = task_model.objects.get(pk=task.pk)
        assert (kept.series_id, kept.started_planting_id) == (None, None)
        # The new tables exist and accept rows.
        crop = apps.get_model("garden", "Crop").objects.create(
            name="Synthetic tomato", name_key="synthetic tomato"
        )
        series = apps.get_model("planner", "TaskSeries").objects.create(
            start_date=date(2026, 5, 4), title="Synthetic series", interval=1, unit="weeks"
        )
        occurrence = task_model.objects.create(
            series=series, planned_date=date(2026, 5, 11), title="Synthetic occurrence"
        )
        apps.get_model("planner", "TaskPlantingStart").objects.create(
            task=occurrence, crop=crop, label="Synthetic batch"
        )
        # One row per (series, planned_date).
        with pytest.raises(IntegrityError), transaction.atomic():
            task_model.objects.create(
                series=series, planned_date=date(2026, 5, 11), title="Synthetic duplicate"
            )
        # One-off tasks (null series) on the same date stay allowed.
        task_model.objects.create(planned_date=date(2026, 5, 11), title="Synthetic one-off")
        task_model.objects.create(planned_date=date(2026, 5, 11), title="Synthetic other one-off")
    finally:
        MigrationExecutor(connection).migrate(latest)


def test_the_series_migration_reverse_removes_only_series_receipts():
    executor = MigrationExecutor(connection)
    latest = executor.loader.graph.leaf_nodes()
    before = [("planner", "0005_backfill_tasklink_event_kind")]
    try:
        executor.migrate(before)
        executor = MigrationExecutor(connection)
        executor.migrate(latest)
        apps = executor.loader.project_state(latest).apps
        author = apps.get_model("core", "User").objects.create(username="synthetic-series-receipt")
        task = apps.get_model("planner", "PlannedTask").objects.create(
            planned_date=date(2026, 5, 10), title="Synthetic kept task"
        )
        series = apps.get_model("planner", "TaskSeries").objects.create(
            start_date=date(2026, 5, 4), title="Synthetic series", interval=1, unit="weeks"
        )
        submissions = apps.get_model("planner", "PlannerSubmission")
        task_key, tick_key, series_key = uuid4(), uuid4(), uuid4()
        for kind, key in (("task", task_key), ("tick", tick_key)):
            submissions.objects.create(
                key=key,
                author=author,
                kind=kind,
                task=task,
                payload_sha256="3" * 64,
            )
        submissions.objects.create(
            key=series_key,
            author=author,
            kind="series",
            series=series,
            payload_sha256="4" * 64,
        )

        executor = MigrationExecutor(connection)
        executor.migrate(before)
        apps = executor.loader.project_state(before).apps
        submissions = apps.get_model("planner", "PlannerSubmission")
        assert submissions.objects.filter(key=task_key).exists()
        assert submissions.objects.filter(key=tick_key).exists()
        assert not submissions.objects.filter(key=series_key).exists()
    finally:
        MigrationExecutor(connection).migrate(latest)
