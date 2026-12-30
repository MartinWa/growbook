"""Overlapping calendar writes: one receipt per submission and one task per save."""

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from uuid import uuid4

import pytest
from django.db import OperationalError, close_old_connections, connection

from core.models import User
from planner import services
from planner.models import PlannedTask, PlannerSubmission, TaskSeries

pytestmark = pytest.mark.django_db(transaction=True)


def worker(callback):
    close_old_connections()
    try:
        return callback()
    finally:
        connection.close()


def test_simultaneous_same_key_task_retries_create_one_task(user):
    key = uuid4()
    start = threading.Barrier(2)

    def create():
        start.wait(timeout=10)
        return services.create_task(
            actor=User.objects.get(pk=user.pk),
            planned_date=date(2026, 5, 10),
            title="Concurrent task",
            submission_key=key,
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = [
            future.result(timeout=20)
            for future in [executor.submit(worker, create), executor.submit(worker, create)]
        ]
    assert results[0].task.pk == results[1].task.pk
    assert sorted(result.replayed for result in results) == [False, True]
    assert PlannedTask.objects.count() == 1
    assert PlannerSubmission.objects.filter(key=key).count() == 1


def test_simultaneous_same_key_ticks_complete_one_task(user):
    task = services.create_task(
        actor=user, planned_date=date(2026, 5, 10), title="Concurrent tick"
    ).task
    key = uuid4()
    start = threading.Barrier(2)

    def tick():
        start.wait(timeout=10)
        return services.tick_task(
            actor=User.objects.get(pk=user.pk),
            pk=task.pk,
            completed_on=date(2026, 5, 15),
            submission_key=key,
            expected_updated_at=task.updated_at,
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = [
            future.result(timeout=20)
            for future in [executor.submit(worker, tick), executor.submit(worker, tick)]
        ]
    assert sorted(result.replayed for result in results) == [False, True]
    assert PlannerSubmission.objects.filter(kind="tick").count() == 1
    assert PlannedTask.objects.get(pk=task.pk).completed_on == date(2026, 5, 15)


def test_simultaneous_ticks_of_one_planting_record_one_event_each(user):
    from garden.models import PlantingEvent
    from garden.services import (
        create_area,
        create_crop,
        create_planting,
    )

    crop = create_crop(actor=user, name="Synthetic tomato").record
    area = create_area(actor=user, name="Synthetic bed").record
    planting = create_planting(actor=user, crop=crop, start_year=2026, area=area).record
    tasks = [
        services.create_task(
            actor=user,
            planned_date=date(2026, 5, 10),
            title=f"Synthetic tick {number}",
            links=(("planting", planting.pk, "sowing"),),
        ).task
        for number in (1, 2)
    ]
    start = threading.Barrier(2)

    def tick(task):
        start.wait(timeout=10)
        return services.tick_task(
            actor=User.objects.get(pk=user.pk),
            pk=task.pk,
            completed_on=date(2026, 5, 15),
            expected_updated_at=task.updated_at,
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = [
            future.result(timeout=20)
            for future in [executor.submit(worker, lambda task=task: tick(task)) for task in tasks]
        ]
    # Each submission records its own event on the shared planting; the derived keys make
    # a retried submission replay its own event rather than write a second one.
    assert (
        PlantingEvent.objects.filter(
            planting=planting, kind="sowing", actual_date=date(2026, 5, 15)
        ).count()
        == 2
    )
    assert sorted(result.replayed for result in results) == [False, False]
    assert all(
        task.completed_on for task in PlannedTask.objects.filter(pk__in=[t.pk for t in tasks])
    )


def test_a_tick_whose_event_was_edited_meanwhile_records_the_day_once_on_a_retry(user, monkeypatch):
    """The tick's own version check cannot cover a save that lands after its read.

    Such a link fails, so the tick keeps no receipt and the same submission is sent again.
    The edited note must survive that retry, and the completion day must reach the event
    once, on the day the tick began with.
    """
    from garden.models import PlantingEvent
    from garden.services import (
        create_crop,
        create_planting,
        create_planting_event,
        edit_planting_event,
    )

    crop = create_crop(actor=user, name="Synthetic tomato").record
    planting = create_planting(actor=user, crop=crop, start_year=2026).record
    event = create_planting_event(
        actor=user,
        planting=planting,
        kind="sowing",
        planned_date=date(2026, 5, 12),
        note="Before the tick",
    ).record
    task = services.create_task(
        actor=user,
        planned_date=date(2026, 5, 10),
        title="Synthetic edited event",
        links=(("event", event.pk),),
    ).task
    key = uuid4()
    original = services._tick_link

    def edit_the_note_first(**kwargs):
        # The form left open in another tab, saved between the tick's read and its write.
        edit_planting_event(
            actor=User.objects.get(pk=user.pk),
            pk=event.pk,
            planting=planting.pk,
            kind=event.kind,
            planned_date=event.planned_date,
            note="Edited meanwhile",
            expected_updated_at=PlantingEvent.objects.get(pk=event.pk).updated_at,
        )
        monkeypatch.setattr(services, "_tick_link", original)
        return original(**kwargs)

    monkeypatch.setattr(services, "_tick_link", edit_the_note_first)
    values = {
        "actor": user,
        "pk": task.pk,
        "completed_on": date(2026, 5, 15),
        "submission_key": key,
        "expected_updated_at": task.updated_at,
    }
    first = services.tick_task(**values)
    # The task stands completed, the event stays planned, and nothing claims the submission.
    assert [outcome.failed for outcome in first.outcomes] == [True]
    assert first.replayed is False
    assert PlannedTask.objects.get(pk=task.pk).completed_on == date(2026, 5, 15)
    event.refresh_from_db()
    assert (event.actual_date, event.note) == (None, "Edited meanwhile")
    assert not PlannerSubmission.objects.filter(key=key, kind="tick").exists()

    retry = services.tick_task(**values)
    event.refresh_from_db()
    assert (event.actual_date, event.note) == (date(2026, 5, 15), "Edited meanwhile")
    assert [outcome.written for outcome in retry.outcomes] == [True]
    assert PlantingEvent.objects.filter(planting=planting).count() == 1
    assert PlannerSubmission.objects.filter(key=key, kind="tick").count() == 1
    assert PlannedTask.objects.get(pk=task.pk).completed_on == date(2026, 5, 15)


def test_simultaneous_generation_of_one_series_creates_each_occurrence_once(user):
    series = services.create_series(
        actor=user,
        start_date=date(2026, 5, 4),
        title="Concurrent series",
        interval=1,
        unit="weeks",
        today=date(2026, 5, 6),
    ).record
    start = threading.Barrier(2)

    def generate():
        start.wait(timeout=10)
        actor = User.objects.get(pk=user.pk)
        current = TaskSeries.objects.get(pk=series.pk)
        try:
            return services.ensure_occurrences(
                actor=actor, series=current, through_date=date(2026, 6, 30)
            )
        except OperationalError:
            # A locked database is retryable; the re-run skips the dates already written.
            return services.ensure_occurrences(
                actor=actor, series=current, through_date=date(2026, 6, 30)
            )

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(worker, generate) for _ in range(2)]
        for future in futures:
            future.result(timeout=20)
    # Each occurrence exists exactly once, however the two generations interleaved.
    dates = [
        task.planned_date
        for task in PlannedTask.objects.filter(series_id=series.pk).order_by("planned_date")
    ]
    assert dates == [
        date(2026, 5, 4),
        date(2026, 5, 11),
        date(2026, 5, 18),
        date(2026, 5, 25),
        date(2026, 6, 1),
        date(2026, 6, 8),
        date(2026, 6, 15),
        date(2026, 6, 22),
        date(2026, 6, 29),
    ]
    assert len(dates) == len(set(dates))
