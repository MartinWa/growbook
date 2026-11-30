"""Overlapping calendar writes: one receipt per submission and one task per save."""

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from uuid import uuid4

import pytest
from django.db import close_old_connections, connection

from core.models import User
from planner import services
from planner.models import PlannedTask, PlannerSubmission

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


def test_simultaneous_ticks_of_one_planting_start_the_cycle_once_and_leave_the_event(user):
    from garden.models import PlantingCycle
    from garden.services import (
        create_area,
        create_crop,
        create_planting,
        create_planting_event,
    )

    crop = create_crop(actor=user, name="Synthetic tomato").record
    area = create_area(actor=user, name="Synthetic bed").record
    planting = create_planting(actor=user, crop=crop, start_year=2026, area=area).record
    event = create_planting_event(
        actor=user, planting=planting, kind="sowing", planned_date=date(2026, 5, 12)
    ).record
    tasks = [
        services.create_task(
            actor=user,
            planned_date=date(2026, 5, 10),
            title=f"Synthetic tick {number}",
            links=(("planting", planting.pk), ("event", event.pk)),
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
    cycle = PlantingCycle.objects.get(pk=planting.cycle_id)
    # One cycle records the completion; neither tick dates the event behind its back.
    assert (cycle.status, cycle.started_on) == (PlantingCycle.Status.ONGOING, date(2026, 5, 15))
    event.refresh_from_db()
    assert event.actual_date is None
    assert sorted(result.replayed for result in results) == [False, False]
    assert all(
        task.completed_on for task in PlannedTask.objects.filter(pk__in=[t.pk for t in tasks])
    )
