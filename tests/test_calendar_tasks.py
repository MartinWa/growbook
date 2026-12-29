"""Planned tasks, their links and the month they are read in."""

from datetime import date
from uuid import uuid4

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, OperationalError, transaction
from django.utils import translation

from core import receipts
from core.writes import validated_write
from garden.models import PlantingCycle, PlantingEvent
from garden.services import (
    archive_area,
    create_area,
    create_crop,
    create_planting,
    create_planting_event,
    create_variety,
    edit_planting_event,
)
from planner import services
from planner.models import PlannedTask, PlannerSubmission, TaskLink
from planner.queries import (
    link_label,
    month_context,
    month_items,
    previous_year_items,
    task_label,
)

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def english_messages():
    """Assert the source messages; the Swedish catalog is checked separately."""
    with translation.override("en"):
        yield


@pytest.fixture
def garden(user):
    crop = create_crop(actor=user, name="Synthetic tomato").record
    parent = create_area(actor=user, name="Synthetic greenhouse").record
    child = create_area(actor=user, name="Synthetic bed", parent=parent).record
    planting = create_planting(
        actor=user, crop=crop, start_year=2026, area=child, label="Synthetic batch"
    ).record
    return {"crop": crop, "parent": parent, "child": child, "planting": planting}


def make_task(user, *, day=date(2026, 5, 10), title="Synthetic task", note="", links=()):
    return services.create_task(
        actor=user, planned_date=day, title=title, note=note, links=links
    ).task


def test_a_planned_task_sits_on_its_planned_day(user):
    task = make_task(user)
    items = month_items(2026, 5)
    assert [(item.kind, item.day, item.pk) for item in items] == [
        ("task", date(2026, 5, 10), task.pk)
    ]
    assert items[0].planned
    assert items[0].item_param == f"task-{task.pk}"


def test_a_completed_task_moves_to_its_completion_day_and_reopening_restores_it(user):
    task = make_task(user)
    services.complete_task(
        actor=user,
        pk=task.pk,
        completed_on=date(2026, 5, 20),
        expected_updated_at=task.updated_at,
    )
    task.refresh_from_db()
    assert task.completed_on == date(2026, 5, 20)
    items = month_items(2026, 5)
    assert [(item.day, item.planned) for item in items] == [(date(2026, 5, 20), False)]

    services.reopen_task(actor=user, pk=task.pk, expected_updated_at=task.updated_at)
    task.refresh_from_db()
    assert task.completed_on is None
    items = month_items(2026, 5)
    assert [(item.day, item.planned) for item in items] == [(date(2026, 5, 10), True)]


def test_a_task_completed_in_another_month_leaves_the_planned_month(user):
    task = make_task(user)
    services.complete_task(
        actor=user,
        pk=task.pk,
        completed_on=date(2026, 6, 3),
        expected_updated_at=task.updated_at,
    )
    assert month_items(2026, 5) == []
    items = month_items(2026, 6)
    assert [(item.day, item.planned) for item in items] == [(date(2026, 6, 3), False)]


def test_a_task_without_a_title_is_labelled_by_its_note_then_its_date(user):
    noted = make_task(user, title="", note="Turn the compost heap")
    assert task_label(noted) == "Turn the compost heap"
    # The constraint needs a title or a note, so only a stray row falls back to the date.
    stray = PlannedTask(planned_date=date(2026, 5, 11))
    with translation.override("sv"):
        assert task_label(stray) == "11 maj 2026"
    with translation.override("en"):
        assert task_label(stray) == "May 11, 2026"


def test_a_task_needs_a_title_or_a_note(user):
    with pytest.raises(ValidationError, match="title or a note"):
        services.create_task(actor=user, planned_date=date(2026, 5, 10), title=" ", note=" ")


def test_task_links_carry_one_target_and_drive_the_shared_filters(user, garden):
    area_task = make_task(user, title="Area task", links=(garden["child"],))
    make_task(user, title="Crop task", links=(("crop", garden["crop"].pk),))
    make_task(
        user,
        title="Planting task",
        links=(("planting", garden["planting"].pk, "sowing"),),
    )
    assert TaskLink.objects.filter(task=area_task).count() == 1

    def titles(**filters):
        return sorted(item.title for item in month_items(2026, 5, **filters))

    assert titles(area=garden["parent"]) == ["Area task", "Planting task"]
    assert titles(crop=garden["crop"]) == ["Crop task", "Planting task"]
    assert titles(planting=garden["planting"]) == ["Planting task"]
    assert titles(kinds=frozenset({"task"})) == ["Area task", "Crop task", "Planting task"]


def test_a_task_link_rejects_a_duplicate_or_a_missing_record(user, garden):
    with pytest.raises(ValidationError, match="only be linked once"):
        services.create_task(
            actor=user,
            planned_date=date(2026, 5, 10),
            title="Synthetic task",
            links=(garden["child"], ("area", garden["child"].pk)),
        )
    with pytest.raises(ValidationError, match="valid record"):
        services.create_task(
            actor=user,
            planned_date=date(2026, 5, 10),
            title="Synthetic task",
            links=(("planting", 999),),
        )


def test_a_planting_link_needs_an_event_kind(user, garden):
    with pytest.raises(ValidationError, match="event type for the linked plantings"):
        services.create_task(
            actor=user,
            planned_date=date(2026, 5, 10),
            title="Synthetic task",
            links=(("planting", garden["planting"].pk),),
        )
    assert not PlannedTask.objects.exists()


def test_a_link_rejects_an_unknown_event_kind(user, garden):
    with pytest.raises(ValidationError, match="valid event type"):
        services.create_task(
            actor=user,
            planned_date=date(2026, 5, 10),
            title="Synthetic task",
            links=(("planting", garden["planting"].pk, "harvest"),),
        )


def test_an_event_kind_belongs_to_a_planting_link(user, garden):
    with pytest.raises(ValidationError, match="valid record to link"):
        services.create_task(
            actor=user,
            planned_date=date(2026, 5, 10),
            title="Synthetic task",
            links=(("area", garden["child"].pk, "sowing"),),
        )
    task = make_task(user)
    link = TaskLink(task=task, area=garden["child"], event_kind="sowing")
    with pytest.raises(ValidationError, match="planting link"):
        link.full_clean()


def test_a_link_without_a_kind_keeps_its_receipt_digest_shape():
    """Receipts stored before event kinds existed stay replayable, byte for byte."""
    values = {"planned_date": date(2026, 5, 10), "title": "Synthetic task", "note": ""}
    legacy = services._fingerprint("task", "create", None, None, values, {("planting", 12): None})
    expected = receipts.fingerprint(
        {
            "version": 1,
            "kind": "task",
            "action": "create",
            "pk": None,
            "expected_updated_at": None,
            "values": receipts.canonical(values),
            "links": ["planting:12"],
        }
    )
    assert legacy == expected
    kinded = services._fingerprint(
        "task", "create", None, None, values, {("planting", 12): "sowing"}
    )
    assert kinded != legacy


def test_planting_out_is_a_known_event_kind(user, garden):
    event = create_planting_event(
        actor=user,
        planting=garden["planting"],
        kind="planting_out",
        actual_date=date(2026, 5, 15),
    ).record
    assert event.get_kind_display() == "Planting out"


def test_a_planting_link_is_named_by_its_kind_and_planting(user, garden):
    task = make_task(user, links=(("planting", garden["planting"].pk, "planting_out"),))
    assert link_label(task.links.get()) == "Planting out · Synthetic batch"
    assert month_items(2026, 5)[0].context == "Planting out · Synthetic batch"


def test_a_task_names_every_linked_planting_in_its_context(user, garden):
    other = create_planting(
        actor=user, crop=garden["crop"], start_year=2026, label="Synthetic second batch"
    ).record
    make_task(
        user,
        links=(
            ("planting", garden["planting"].pk, "sowing"),
            ("planting", other.pk, "sowing"),
        ),
    )
    item = month_items(2026, 5)[0]
    assert item.context_parts == (
        "Sowing · Synthetic batch",
        "Sowing · Synthetic second batch",
    )


def test_editing_a_task_replaces_its_links_and_keeps_the_completion(user, garden):
    task = make_task(user, links=(garden["child"],))
    services.complete_task(
        actor=user, pk=task.pk, completed_on=date(2026, 5, 12), expected_updated_at=task.updated_at
    )
    task.refresh_from_db()
    edited = services.edit_task(
        actor=user,
        pk=task.pk,
        planned_date=date(2026, 5, 10),
        title="Synthetic task",
        note="Reworded",
        links=(("planting", garden["planting"].pk, "sowing"),),
        expected_updated_at=task.updated_at,
    ).task
    assert edited.completed_on == date(2026, 5, 12)
    assert list(edited.links.values_list("planting_id", flat=True)) == [garden["planting"].pk]


def test_creating_a_task_replays_its_receipt_and_rejects_other_content(user):
    key = receipts.submission_key(None)
    values = {
        "actor": user,
        "planned_date": date(2026, 5, 10),
        "title": "Synthetic task",
        "submission_key": key,
    }
    services.create_task(**values)
    saved = PlannedTask.objects.get()
    replay = services.create_task(**values)
    assert replay.replayed and replay.task.pk == saved.pk
    assert PlannedTask.objects.count() == 1
    with pytest.raises(services.PlannerConflict, match="different content"):
        services.create_task(**{**values, "title": "Changed retry"})


def test_a_stale_task_version_is_rejected_but_a_retry_precedes_it(user):
    task = make_task(user)
    first = services.edit_task(
        actor=user,
        pk=task.pk,
        planned_date=date(2026, 5, 10),
        title="First edit",
        expected_updated_at=task.updated_at,
        submission_key=receipts.submission_key(None),
    ).task
    with pytest.raises(services.PlannerConflict, match="changed while the form was open"):
        services.edit_task(
            actor=user,
            pk=task.pk,
            planned_date=date(2026, 5, 10),
            title="Second edit",
            expected_updated_at=task.updated_at,
            submission_key=receipts.submission_key(None),
        )
    assert first.title == "First edit"


def test_completing_a_task_twice_with_one_submission_replays_it(user):
    task = make_task(user)
    key = receipts.submission_key(None)
    today = date(2026, 5, 15)
    first = services.complete_task(
        actor=user,
        pk=task.pk,
        completed_on=today,
        submission_key=key,
        expected_updated_at=task.updated_at,
    )
    replay = services.complete_task(
        actor=user,
        pk=task.pk,
        completed_on=today,
        submission_key=key,
        expected_updated_at=task.updated_at,
    )
    assert first.replayed is False and replay.replayed is True
    assert PlannerSubmission.objects.filter(key=key).count() == 1


def test_a_deleted_task_keeps_its_receipt_as_a_tombstone(user):
    task = make_task(user)
    version = task.updated_at
    key = receipts.submission_key(None)
    services.complete_task(
        actor=user,
        pk=task.pk,
        completed_on=date(2026, 5, 15),
        submission_key=key,
        expected_updated_at=version,
    )
    task.refresh_from_db()
    services.delete_task(actor=user, pk=task.pk, expected_updated_at=task.updated_at)
    receipt = PlannerSubmission.objects.get(key=key)
    assert receipt.task_id is None
    with pytest.raises(services.PlannerConflict, match="deleted"):
        services.complete_task(
            actor=user,
            pk=task.pk,
            completed_on=date(2026, 5, 15),
            submission_key=key,
            expected_updated_at=version,
        )


def test_deleting_a_task_needs_the_current_version(user):
    task = make_task(user)
    services.edit_task(
        actor=user,
        pk=task.pk,
        planned_date=date(2026, 5, 10),
        title="Later",
        expected_updated_at=task.updated_at,
        submission_key=receipts.submission_key(None),
    )
    with pytest.raises(services.PlannerConflict, match="changed while the form was open"):
        services.delete_task(actor=user, pk=task.pk, expected_updated_at=task.updated_at)


def test_inactive_accounts_cannot_write(user):
    user.is_active = False
    user.save(update_fields=["is_active"])
    with pytest.raises(PermissionDenied):
        services.create_task(actor=user, planned_date=date(2026, 5, 10), title="Synthetic task")


def test_the_previous_year_lists_completed_tasks_and_never_copies_them(user):
    done = services.create_task(actor=user, planned_date=date(2025, 5, 2), title="Old task").task
    services.complete_task(
        actor=user,
        pk=done.pk,
        completed_on=date(2025, 5, 4),
        expected_updated_at=done.updated_at,
    )
    items = previous_year_items(2026, 5)
    assert [(item.kind, item.day) for item in items] == [("task", date(2025, 5, 4))]
    assert month_items(2026, 5) == []


def test_the_month_context_places_the_new_task_date(user):
    context = month_context(2026, 5, today=date(2026, 5, 9), week_start=0)
    assert context["new_task_date"] == date(2026, 5, 9)
    other = month_context(2026, 6, today=date(2026, 5, 9), week_start=0)
    assert other["new_task_date"] == date(2026, 6, 1)


def test_a_task_and_an_event_on_one_day_are_separate_items(user, garden):
    make_task(user, day=date(2026, 5, 9))
    create_planting_event(
        actor=user, planting=garden["planting"], kind="sowing", actual_date=date(2026, 5, 9)
    )
    kinds = sorted(item.kind for item in month_items(2026, 5))
    assert kinds == ["event", "task"]


def test_a_changed_link_conflicts_with_the_same_submission_key(user, garden):
    key = receipts.submission_key(None)
    values = {
        "actor": user,
        "planned_date": date(2026, 5, 10),
        "title": "Synthetic task",
        "submission_key": key,
        "links": (garden["child"],),
    }
    first = services.create_task(**values)
    replay = services.create_task(**values)
    assert replay.replayed and replay.task.pk == first.task.pk
    with pytest.raises(services.PlannerConflict, match="different content"):
        services.create_task(
            **{**values, "links": (("planting", garden["planting"].pk, "sowing"),)}
        )
    assert list(first.task.links.values_list("area_id", flat=True)) == [garden["child"].pk]


def test_a_date_outside_the_calendar_year_range_is_rejected(user):
    with pytest.raises(ValidationError, match="year range"):
        services.create_task(actor=user, planned_date=date(1999, 5, 10), title="Synthetic task")
    task = make_task(user)
    with pytest.raises(ValidationError, match="year range"):
        services.complete_task(
            actor=user,
            pk=task.pk,
            completed_on=date(1999, 5, 10),
            expected_updated_at=task.updated_at,
        )


def test_a_task_can_link_several_records_and_an_event_is_one_of_them(user, garden):
    event = create_planting_event(
        actor=user, planting=garden["planting"], kind="sowing", planned_date=date(2026, 5, 12)
    ).record
    task = make_task(
        user,
        links=(
            ("area", garden["child"].pk),
            ("planting", garden["planting"].pk, "sowing"),
            ("event", event.pk),
        ),
    )
    addresses = {
        (field, getattr(link, f"{field}_id"))
        for link in task.links.all()
        for field in ("area", "crop", "variety", "planting", "event")
        if getattr(link, f"{field}_id") is not None
    }
    assert addresses == {
        ("area", garden["child"].pk),
        ("planting", garden["planting"].pk),
        ("event", event.pk),
    }
    assert [item.task for item in month_items(2026, 5) if item.task is not None] == [task]


def test_an_event_link_is_named_by_its_kind_and_day(user, garden):
    event = create_planting_event(
        actor=user,
        planting=garden["planting"],
        kind="harvest_start",
        planned_date=date(2026, 5, 12),
    ).record
    task = make_task(user, links=(("event", event.pk),))
    assert link_label(task.links.get()) == "Harvest start · May 12, 2026"
    assert month_items(2026, 5)[0].context == "Harvest start · May 12, 2026"


def test_an_event_link_names_exactly_one_target(user, garden):
    event = create_planting_event(
        actor=user, planting=garden["planting"], kind="sowing", planned_date=date(2026, 5, 12)
    ).record
    task = make_task(user, links=(("event", event.pk),))
    with pytest.raises(ValidationError, match="only be linked once"):
        services.edit_task(
            actor=user,
            pk=task.pk,
            planned_date=date(2026, 5, 10),
            title="Synthetic task",
            links=(("event", event.pk), ("event", event.pk)),
            expected_updated_at=task.updated_at,
        )
    # The row itself keeps the rule every other target kind already had. A second event,
    # unused by this task, is what proves the exactly-one rule rather than the per-target
    # uniqueness that would also reject the insert.
    spare = create_planting_event(
        actor=user, planting=garden["planting"], kind="transplant", planned_date=date(2026, 5, 13)
    ).record
    with (
        pytest.raises(IntegrityError, match="task_link_exactly_one_target"),
        transaction.atomic(),
        validated_write(),
    ):
        TaskLink(task=task, event=spare, crop=garden["crop"]).save()


def tick(user, task, day=date(2026, 5, 15)):
    return services.tick_task(
        actor=user, pk=task.pk, completed_on=day, expected_updated_at=task.updated_at
    )


def test_ticking_a_plain_task_completes_only_the_task(user):
    task = make_task(user)
    result = tick(user, task)
    assert result.replayed is False and result.outcomes == ()
    task.refresh_from_db()
    assert task.completed_on == date(2026, 5, 15)
    assert PlannerSubmission.objects.get(kind="tick").task_id == task.pk


def test_ticking_a_planting_link_records_the_chosen_event_on_the_completion_day(user, garden):
    task = make_task(user, links=(("planting", garden["planting"].pk, "planting_out"),))
    result = tick(user, task)
    event = PlantingEvent.objects.get(planting=garden["planting"])
    assert (event.kind, event.actual_date, event.planned_date) == (
        "planting_out",
        date(2026, 5, 15),
        None,
    )
    # The tick no longer starts the cycle; the event is the record of the completion.
    cycle = PlantingCycle.objects.get(pk=garden["planting"].cycle_id)
    assert cycle.status == PlantingCycle.Status.PLANNED
    assert [(outcome.written, outcome.failed) for outcome in result.outcomes] == [(True, False)]
    assert "event recorded on May 15, 2026" in result.outcomes[0].message


def test_ticking_two_planting_links_records_one_event_on_each(user, garden):
    other_crop = create_crop(actor=user, name="Synthetic bean").record
    other = create_planting(actor=user, crop=other_crop, start_year=2026).record
    task = make_task(
        user,
        links=(
            ("planting", garden["planting"].pk, "sowing"),
            ("planting", other.pk, "sowing"),
        ),
    )
    result = tick(user, task)
    assert [outcome.written for outcome in result.outcomes] == [True, True]
    for planting in (garden["planting"], other):
        event = PlantingEvent.objects.get(planting=planting)
        assert (event.kind, event.actual_date) == ("sowing", date(2026, 5, 15))


def test_a_resumed_tick_replays_the_planting_event_it_already_created(user, garden, monkeypatch):
    other_crop = create_crop(actor=user, name="Synthetic bean").record
    other = create_planting(actor=user, crop=other_crop, start_year=2026).record
    task = make_task(
        user,
        links=(
            ("planting", garden["planting"].pk, "sowing"),
            ("planting", other.pk, "sowing"),
        ),
    )
    key = receipts.submission_key(None)
    rendered_version = task.updated_at
    real = services._tick_link
    interrupted = {"raised": False}

    def fail_after_first(**kwargs):
        outcome = real(**kwargs)
        if not interrupted["raised"]:
            interrupted["raised"] = True
            raise OperationalError("synthetic interruption")
        return outcome

    monkeypatch.setattr(services, "_tick_link", fail_after_first)
    with pytest.raises(OperationalError):
        services.tick_task(
            actor=user,
            pk=task.pk,
            completed_on=date(2026, 5, 15),
            submission_key=key,
            expected_updated_at=rendered_version,
        )
    assert PlantingEvent.objects.filter(planting=garden["planting"]).count() == 1
    assert not PlannerSubmission.objects.filter(key=key).exists()

    # The same submission resumes: the derived key replays the first event instead of
    # writing a second one, and the link the interruption never reached is written now.
    monkeypatch.setattr(services, "_tick_link", real)
    result = services.tick_task(
        actor=user,
        pk=task.pk,
        completed_on=date(2026, 5, 15),
        submission_key=key,
        expected_updated_at=rendered_version,
    )
    assert PlantingEvent.objects.filter(planting=garden["planting"]).count() == 1
    assert PlantingEvent.objects.filter(planting=other).count() == 1
    assert [outcome.written for outcome in result.outcomes] == [True, True]
    assert PlannerSubmission.objects.filter(key=key, kind="tick").count() == 1


def test_ticking_an_event_link_dates_the_event_without_creating_another(user, garden):
    event = create_planting_event(
        actor=user, planting=garden["planting"], kind="sowing", planned_date=date(2026, 5, 12)
    ).record
    task = make_task(user, links=(("event", event.pk),))
    result = tick(user, task)
    event.refresh_from_db()
    assert event.actual_date == date(2026, 5, 15)
    assert PlantingEvent.objects.filter(planting=garden["planting"]).count() == 1
    assert result.outcomes[0].written
    assert "event dated" in result.outcomes[0].message


def test_ticking_an_event_that_records_an_area_moves_the_planting_then(user, garden):
    """The planned save stores the area; the tick that dates the event is what moves it."""
    planting = garden["planting"]
    field = create_area(actor=user, name="Synthetic field").record
    event = create_planting_event(
        actor=user,
        planting=planting,
        kind="transplant",
        planned_date=date(2026, 5, 20),
        area=field,
    ).record
    planting.refresh_from_db()
    assert planting.area_id == garden["child"].pk
    task = make_task(user, links=(("event", event.pk),))
    result = tick(user, task)
    planting.refresh_from_db()
    event.refresh_from_db()
    assert event.actual_date == date(2026, 5, 15)
    assert planting.area_id == field.pk
    assert result.outcomes[0].written
    assert "moved to Synthetic field" in result.outcomes[0].message


def test_ticking_two_events_of_one_planting_writes_both(user, garden):
    """The first link dates a record and bumps the planting; the second still has to write."""
    planting = garden["planting"]
    field = create_area(actor=user, name="Synthetic field").record
    sowing = create_planting_event(
        actor=user, planting=planting, kind="sowing", planned_date=date(2026, 5, 12)
    ).record
    transplant = create_planting_event(
        actor=user,
        planting=planting,
        kind="transplant",
        planned_date=date(2026, 5, 20),
        area=field,
    ).record
    task = make_task(user, links=(("event", sowing.pk), ("event", transplant.pk)))
    result = tick(user, task)
    assert [outcome.written for outcome in result.outcomes] == [True, True]
    assert not any(outcome.failed for outcome in result.outcomes)
    planting.refresh_from_db()
    assert planting.area_id == field.pk


def test_ticking_a_task_to_an_area_archived_since_the_plan_is_refused(user, garden):
    """A tick moves the planting, so it checks the destination as a planting edit would."""
    planting = garden["planting"]
    field = create_area(actor=user, name="Synthetic field").record
    other = create_area(actor=user, name="Synthetic border").record
    event = create_planting_event(
        actor=user,
        planting=planting,
        kind="transplant",
        planned_date=date(2026, 5, 20),
        area=field,
    ).record
    task = make_task(user, links=(("event", event.pk),))
    key = uuid4()
    values = {
        "actor": user,
        "pk": task.pk,
        "completed_on": date(2026, 5, 15),
        "submission_key": key,
        "expected_updated_at": task.updated_at,
    }
    archive_area(actor=user, pk=field.pk)
    first = services.tick_task(**values)
    planting.refresh_from_db()
    event.refresh_from_db()
    assert first.outcomes[0].failed
    assert "Choose an active area for a new association." in first.outcomes[0].message
    assert (event.actual_date, planting.area_id) == (None, garden["child"].pk)
    # The refusal keeps no tick receipt, so the same submission writes the day once the
    # destination is corrected.
    edit_planting_event(
        actor=user,
        pk=event.pk,
        planting=planting.pk,
        kind=event.kind,
        planned_date=event.planned_date,
        note=event.note,
        area=other,
        expected_updated_at=event.updated_at,
    )
    retry = services.tick_task(**values)
    planting.refresh_from_db()
    assert retry.outcomes[0].written
    assert planting.area_id == other.pk


def test_ticking_a_planting_and_its_own_event_writes_both(user, garden):
    """A kind-carrying planting link records its own event; nothing answers the event link."""
    event = create_planting_event(
        actor=user, planting=garden["planting"], kind="sowing", planned_date=date(2026, 5, 12)
    ).record
    task = make_task(
        user,
        links=(
            ("planting", garden["planting"].pk, "transplant"),
            ("event", event.pk),
        ),
    )
    result = tick(user, task)
    event.refresh_from_db()
    assert event.actual_date == date(2026, 5, 15)
    created = PlantingEvent.objects.get(planting=garden["planting"], kind="transplant")
    assert created.actual_date == date(2026, 5, 15)
    assert [outcome.written for outcome in result.outcomes] == [True, True]


def test_ticking_reports_a_context_link_as_unchanged(user, garden):
    task = make_task(user, links=(("area", garden["child"].pk),))
    result = tick(user, task)
    assert result.outcomes[0].written is False and result.outcomes[0].failed is False
    assert "unchanged" in result.outcomes[0].message


def test_ticking_a_legacy_planting_link_without_a_kind_still_starts_the_cycle(user, garden):
    """A link row written before event kinds existed keeps the old cycle-start tick."""
    task = make_task(user)
    with transaction.atomic(), validated_write():
        TaskLink(task=task, planting=garden["planting"]).save()
    result = tick(user, task)
    cycle = PlantingCycle.objects.get(pk=garden["planting"].cycle_id)
    assert (cycle.status, cycle.started_on) == (PlantingCycle.Status.ONGOING, date(2026, 5, 15))
    assert "cycle started" in result.outcomes[0].message

    second = make_task(user)
    with transaction.atomic(), validated_write():
        TaskLink(task=second, planting=garden["planting"]).save()
    result = tick(user, second)
    assert result.outcomes[0].written is False
    # The cycle already carries this completion day, which is the true statement to make.
    assert "already records May 15, 2026" in result.outcomes[0].message


def test_a_link_that_fails_names_the_links_the_tick_already_wrote(user, garden, monkeypatch):
    other_crop = create_crop(actor=user, name="Synthetic bean").record
    other = create_planting(actor=user, crop=other_crop, start_year=2026).record
    task = make_task(
        user,
        links=(
            ("planting", garden["planting"].pk, "sowing"),
            ("planting", other.pk, "sowing"),
        ),
    )
    real = services.garden_events.create_planting_event

    def refuse_one(**kwargs):
        # Only the second planting fails, so the tick has one record written by then.
        if kwargs["planting"] == other.pk:
            raise ValidationError("The event changed while the tick ran.")
        return real(**kwargs)

    monkeypatch.setattr(services.garden_events, "create_planting_event", refuse_one)
    result = tick(user, task)
    task.refresh_from_db()
    assert task.completed_on == date(2026, 5, 15)
    first, second = result.outcomes
    assert (first.written, first.failed) == (True, False)
    assert (second.written, second.failed) == (False, True)
    assert "The event changed while the tick ran." in second.message
    assert "Recorded before this: Sowing · Synthetic batch." in second.message
    assert PlantingEvent.objects.filter(planting=other).count() == 0


def test_reopening_a_ticked_task_keeps_the_recorded_event(user, garden):
    task = make_task(user, links=(("planting", garden["planting"].pk, "sowing"),))
    tick(user, task)
    task.refresh_from_db()
    services.reopen_task(actor=user, pk=task.pk, expected_updated_at=task.updated_at)
    task.refresh_from_db()
    assert task.completed_on is None
    event = PlantingEvent.objects.get(planting=garden["planting"])
    assert event.actual_date == date(2026, 5, 15)


def test_reticking_a_reopened_task_records_a_second_event(user, garden):
    """A reopen clears only the completion day; the next tick is a new submission.

    The event's receipt key derives from the tick's own submission key, so a reopened
    task ticked again records a second event on the same planting instead of replaying
    the first one.
    """
    task = make_task(user, links=(("planting", garden["planting"].pk, "sowing"),))
    tick(user, task, day=date(2026, 5, 15))
    task.refresh_from_db()
    services.reopen_task(actor=user, pk=task.pk, expected_updated_at=task.updated_at)
    task.refresh_from_db()
    result = tick(user, task, day=date(2026, 5, 20))
    assert result.outcomes[0].written
    events = PlantingEvent.objects.filter(planting=garden["planting"]).order_by("actual_date")
    assert [event.actual_date for event in events] == [date(2026, 5, 15), date(2026, 5, 20)]


def test_a_retried_tick_replays_its_receipt_and_writes_nothing_twice(user, garden):
    event = create_planting_event(
        actor=user, planting=garden["planting"], kind="sowing", planned_date=date(2026, 5, 12)
    ).record
    task = make_task(user, links=(("event", event.pk),))
    key = receipts.submission_key(None)
    values = {
        "actor": user,
        "pk": task.pk,
        "completed_on": date(2026, 5, 15),
        "submission_key": key,
        "expected_updated_at": task.updated_at,
    }
    first = services.tick_task(**values)
    replay = services.tick_task(**values)
    assert first.replayed is False and replay.replayed is True
    assert PlannerSubmission.objects.filter(kind="tick").count() == 1
    assert PlantingEvent.objects.filter(planting=garden["planting"]).count() == 1


def test_a_second_tick_keeps_the_event_date_it_found(user, garden):
    event = create_planting_event(
        actor=user, planting=garden["planting"], kind="sowing", planned_date=date(2026, 5, 12)
    ).record
    first = make_task(user, title="Synthetic first", links=(("event", event.pk),))
    tick(user, first, day=date(2026, 5, 15))
    # A second task may link the same event, so the tick must not rewrite what it found.
    second = make_task(user, title="Synthetic second", links=(("event", event.pk),))
    result = tick(user, second, day=date(2026, 5, 20))
    event.refresh_from_db()
    assert event.actual_date == date(2026, 5, 15)
    assert not result.outcomes[0].written and not result.outcomes[0].failed
    assert "already recorded on May 15, 2026" in result.outcomes[0].message


def test_ticking_a_planting_records_nothing_on_another_batch_member(user, garden):
    # A batch holds one planting per variety, so the second member needs its own.
    sibling = create_planting(
        actor=user,
        crop=garden["crop"],
        variety=create_variety(
            actor=user, crop=garden["crop"], name="Synthetic second variety"
        ).record,
        start_year=2026,
        area=garden["child"],
        batch_planting=garden["planting"].pk,
        label="Synthetic batch two",
    ).record
    assert sibling.cycle_id == garden["planting"].cycle_id
    event = create_planting_event(
        actor=user, planting=sibling, kind="sowing", planned_date=date(2026, 5, 12)
    ).record
    task = make_task(
        user,
        links=(
            ("planting", garden["planting"].pk, "transplant"),
            ("event", event.pk),
        ),
    )
    result = tick(user, task)
    event.refresh_from_db()
    # The planting link records its event on its own planting only; the sibling's linked
    # event is dated as an event link always was.
    assert PlantingEvent.objects.filter(planting=garden["planting"], kind="transplant").count() == 1
    assert PlantingEvent.objects.filter(planting=sibling, kind="transplant").count() == 0
    assert event.actual_date == date(2026, 5, 15)
    assert [outcome.written for outcome in result.outcomes] == [True, True]


def test_an_interrupted_tick_resumes_with_the_same_submission_key(user, garden, monkeypatch):
    events = [
        create_planting_event(
            actor=user,
            planting=garden["planting"],
            kind=kind,
            planned_date=date(2026, 5, day),
        ).record
        for kind, day in (("sowing", 12), ("transplant", 13))
    ]
    task = make_task(user, links=(("event", events[0].pk), ("event", events[1].pk)))
    key = receipts.submission_key(None)
    rendered_version = task.updated_at
    interrupted = {"raised": False}
    real = services._tick_link

    def fail_once(**kwargs):
        if not interrupted["raised"]:
            interrupted["raised"] = True
            raise OperationalError("synthetic interruption")
        return real(**kwargs)

    monkeypatch.setattr(services, "_tick_link", fail_once)
    with pytest.raises(OperationalError):
        services.tick_task(
            actor=user,
            pk=task.pk,
            completed_on=date(2026, 5, 15),
            submission_key=key,
            expected_updated_at=rendered_version,
        )
    task.refresh_from_db()
    assert task.completed_on == date(2026, 5, 15)
    assert not PlannerSubmission.objects.filter(key=key).exists()

    # The same submission resumes instead of failing the version check on a completed task,
    # sending the version the form was rendered with rather than a refreshed one.
    monkeypatch.setattr(services, "_tick_link", real)
    result = services.tick_task(
        actor=user,
        pk=task.pk,
        completed_on=date(2026, 5, 15),
        submission_key=key,
        expected_updated_at=rendered_version,
    )
    for event in events:
        event.refresh_from_db()
        assert event.actual_date == date(2026, 5, 15)
    assert [outcome.written for outcome in result.outcomes] == [True, True]
    assert PlannerSubmission.objects.filter(key=key, kind="tick").count() == 1


def test_a_filter_follows_a_task_through_its_event_link(user, garden):
    event = create_planting_event(
        actor=user, planting=garden["planting"], kind="sowing", planned_date=date(2026, 5, 12)
    ).record
    task = make_task(user, title="Synthetic event work", links=(("event", event.pk),))
    planting = garden["planting"]
    for filters in (
        {"planting": planting},
        {"crop": garden["crop"]},
        {"area": garden["child"]},
    ):
        items = month_items(2026, 5, **filters)
        assert any(item.task is not None and item.task.pk == task.pk for item in items), filters


def test_a_reused_key_with_another_day_is_a_conflict_not_a_resumption(user, garden, monkeypatch):
    event = create_planting_event(
        actor=user, planting=garden["planting"], kind="sowing", planned_date=date(2026, 5, 12)
    ).record
    task = make_task(user, links=(("event", event.pk),))
    key = receipts.submission_key(None)
    rendered_version = task.updated_at
    real = services._tick_link

    def fail_once(**kwargs):
        raise OperationalError("synthetic interruption")

    monkeypatch.setattr(services, "_tick_link", fail_once)
    with pytest.raises(OperationalError):
        services.tick_task(
            actor=user,
            pk=task.pk,
            completed_on=date(2026, 5, 15),
            submission_key=key,
            expected_updated_at=rendered_version,
        )
    # Same key, other content: the completion receipt does not match, so this is a conflict
    # and the linked record stays untouched.
    monkeypatch.setattr(services, "_tick_link", real)
    with pytest.raises(services.PlannerConflict, match="changed while the form was open"):
        services.tick_task(
            actor=user,
            pk=task.pk,
            completed_on=date(2026, 5, 16),
            submission_key=key,
            expected_updated_at=rendered_version,
        )
    event.refresh_from_db()
    assert event.actual_date is None


def test_ticking_a_planting_link_leaves_an_ongoing_cycle_alone(user, garden):
    planting = create_planting(
        actor=user,
        crop=garden["crop"],
        start_year=2026,
        area=garden["child"],
        label="Synthetic started batch",
        status=PlantingCycle.Status.ONGOING,
        started_on=date(2026, 5, 1),
    ).record
    task = make_task(user, links=(("planting", planting.pk, "harvest_start"),))
    result = tick(user, task)
    cycle = PlantingCycle.objects.get(pk=planting.cycle_id)
    assert (cycle.status, cycle.started_on) == (PlantingCycle.Status.ONGOING, date(2026, 5, 1))
    event = PlantingEvent.objects.get(planting=planting)
    assert (event.kind, event.actual_date) == ("harvest_start", date(2026, 5, 15))
    assert result.outcomes[0].written


def test_an_event_is_dated_when_only_it_is_linked_and_its_cycle_started_today(user, garden):
    planting = create_planting(
        actor=user,
        crop=garden["crop"],
        start_year=2026,
        area=garden["child"],
        label="Synthetic started batch",
        status=PlantingCycle.Status.ONGOING,
        started_on=date(2026, 5, 15),
    ).record
    event = create_planting_event(
        actor=user, planting=planting, kind="transplant", planned_date=date(2026, 5, 12)
    ).record
    task = make_task(user, links=(("event", event.pk),))
    result = tick(user, task)
    event.refresh_from_db()
    # The task links no planting, so nothing else can carry this completion.
    assert result.outcomes[0].written, result.outcomes[0].message
    assert event.actual_date == date(2026, 5, 15)


def test_a_resumed_tick_is_rejected_when_the_task_changed_after_it_was_completed(
    user, garden, monkeypatch
):
    recorded = create_planting_event(
        actor=user, planting=garden["planting"], kind="sowing", planned_date=date(2026, 5, 12)
    ).record
    task = make_task(user, links=(("event", recorded.pk),))
    key = receipts.submission_key(None)
    rendered_version = task.updated_at
    real = services._tick_link

    def fail_once(**kwargs):
        raise OperationalError("synthetic interruption")

    monkeypatch.setattr(services, "_tick_link", fail_once)
    with pytest.raises(OperationalError):
        services.tick_task(
            actor=user,
            pk=task.pk,
            completed_on=date(2026, 5, 15),
            submission_key=key,
            expected_updated_at=rendered_version,
        )
    # The links are edited before the retry, so the old completion day would land on a record
    # this submission never named.
    added = create_planting_event(
        actor=user, planting=garden["planting"], kind="transplant", planned_date=date(2026, 5, 13)
    ).record
    changed = PlannedTask.objects.get(pk=task.pk)
    services.edit_task(
        actor=user,
        pk=task.pk,
        planned_date=changed.planned_date,
        title=changed.title,
        links=(("event", recorded.pk), ("event", added.pk)),
        expected_updated_at=changed.updated_at,
    )
    monkeypatch.setattr(services, "_tick_link", real)
    with pytest.raises(services.PlannerConflict, match="changed after it was completed"):
        services.tick_task(
            actor=user,
            pk=task.pk,
            completed_on=date(2026, 5, 15),
            submission_key=key,
            expected_updated_at=rendered_version,
        )
    for event in (recorded, added):
        event.refresh_from_db()
        assert event.actual_date is None
