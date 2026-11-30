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
