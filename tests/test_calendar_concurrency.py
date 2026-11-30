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
