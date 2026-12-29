"""Calendar month reads, placement rules and the diary entry-to-event link."""

from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.utils import translation

from diary.actions import NewPlantingAction, PlantingEventAction
from diary.models import DiaryEntry
from diary.queries import filter_entries
from diary.services import create_entry, delete_entry, payload_fingerprint, update_entry
from garden.models import PlantingEvent
from garden.services import (
    create_area,
    create_crop,
    create_planting,
    create_planting_event,
    create_variety,
    delete_planting_event,
)
from planner.queries import (
    entry_label,
    entry_queryset,
    month_bounds,
    month_context,
    month_items,
    parse_day,
    parse_item,
    previous_year_items,
    weekday_names,
)
from planner.services import create_task

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def garden(user):
    crop = create_crop(actor=user, name="Synthetic tomato").record
    parent = create_area(actor=user, name="Synthetic greenhouse").record
    child = create_area(actor=user, name="Synthetic bed", parent=parent).record
    planting = create_planting(
        actor=user,
        crop=crop,
        start_year=2026,
        area=child,
        label="Synthetic batch",
    ).record
    return SimpleNamespace(crop=crop, parent=parent, child=child, planting=planting)


def make_event(user, garden, *, kind="sowing", planned=None, actual=None):
    return create_planting_event(
        actor=user, planting=garden.planting, kind=kind, planned_date=planned, actual_date=actual
    ).record


def make_entry(
    user,
    *,
    day=date(2026, 5, 9),
    title="",
    body="Synthetic observation",
    show_in_calendar=False,
    action=None,
    uploads=(),
):
    return create_entry(
        author=user,
        date=day,
        title=title,
        body=body,
        uploads=uploads,
        submission_key=uuid4(),
        show_in_calendar=show_in_calendar,
        action=action,
    ).entry


def make_task(user, *, day=date(2026, 5, 10), title="Synthetic task", links=()):
    return create_task(actor=user, planned_date=day, title=title, links=links).task


def test_month_bounds_include_the_leap_day():
    assert month_bounds(2028, 2) == (date(2028, 2, 1), date(2028, 2, 29))
    assert month_bounds(2026, 4) == (date(2026, 4, 1), date(2026, 4, 30))


def test_month_items_stay_inside_the_month(user, garden):
    make_event(user, garden, planned=date(2028, 1, 31))
    inside = make_event(user, garden, planned=date(2028, 2, 29))
    make_event(user, garden, planned=date(2028, 3, 1))
    items = month_items(2028, 2)
    assert [item.event.pk for item in items] == [inside.pk]
    assert items[0].day == date(2028, 2, 29)


def test_planned_and_done_events_move_to_their_actual_date(user, garden):
    planned = make_event(user, garden, planned=date(2026, 5, 10))
    done = make_event(user, garden, planned=date(2026, 5, 11), actual=date(2026, 5, 20))
    items = month_items(2026, 5)
    assert [(item.event.pk, item.day, item.planned) for item in items] == [
        (planned.pk, date(2026, 5, 10), True),
        (done.pk, date(2026, 5, 20), False),
    ]
    # A localized request elsewhere leaves the active language set; state it here.
    with translation.override("sv"):
        assert items[0].state_label == "Planerad"
        assert items[1].state_label == "Klart"


def test_event_with_only_a_planned_date_is_planned(user, garden):
    record = make_event(user, garden, planned=date(2026, 5, 10))
    item = month_items(2026, 5)[0]
    assert item.event == record
    with translation.override("sv"):
        # A cell names an event by its crop chain; the type lives in the meta and the panel.
        assert item.title == "Synthetic tomato · Synthetic batch"
        assert item.state_label == "Planerad"
        assert "Planerad" in item.meta
        assert "Sådd" in item.meta


def test_an_event_title_is_the_crop_chain_without_the_growing_area(user, garden):
    crop = create_crop(actor=user, name="Synthetic basil").record
    variety = create_variety(actor=user, crop=crop, name="Synthetic variety").record
    planting = create_planting(
        actor=user,
        crop=crop,
        variety=variety,
        start_year=2026,
        area=garden.child,
        label="Synthetic batch",
    ).record
    create_planting_event(
        actor=user, planting=planting, kind="sowing", planned_date=date(2026, 5, 10)
    )
    item = month_items(2026, 5)[0]
    assert item.title == "Synthetic basil · Synthetic variety · Synthetic batch"
    assert garden.child.name not in item.title


def test_a_label_that_repeats_the_crop_and_variety_is_trimmed(user, garden):
    variety = create_variety(actor=user, crop=garden.crop, name="Synthetic variety").record
    planting = create_planting(
        actor=user,
        crop=garden.crop,
        variety=variety,
        start_year=2026,
        label="Synthetic tomato Synthetic variety 2026",
    ).record
    create_planting_event(
        actor=user, planting=planting, kind="sowing", planned_date=date(2026, 5, 10)
    )
    assert month_items(2026, 5)[0].title == "Synthetic tomato · Synthetic variety · 2026"


def test_a_label_that_adds_something_is_kept_whole(user, garden):
    planting = create_planting(
        actor=user, crop=garden.crop, start_year=2026, label="Balcony box"
    ).record
    create_planting_event(
        actor=user, planting=planting, kind="sowing", planned_date=date(2026, 5, 10)
    )
    assert month_items(2026, 5)[0].title == "Synthetic tomato · Balcony box"


def test_a_hyphenated_label_that_repeats_the_crop_chain_is_trimmed(user, garden):
    variety = create_variety(actor=user, crop=garden.crop, name="Synthetic variety").record
    planting = create_planting(
        actor=user,
        crop=garden.crop,
        variety=variety,
        start_year=2026,
        label="Synthetic tomato-Synthetic variety 2026",
    ).record
    create_planting_event(
        actor=user, planting=planting, kind="sowing", planned_date=date(2026, 5, 10)
    )
    assert month_items(2026, 5)[0].title == "Synthetic tomato · Synthetic variety · 2026"


def test_a_label_that_repeats_only_the_variety_is_trimmed(user, garden):
    variety = create_variety(actor=user, crop=garden.crop, name="Synthetic variety").record
    planting = create_planting(
        actor=user,
        crop=garden.crop,
        variety=variety,
        start_year=2026,
        label="Synthetic variety 2026",
    ).record
    create_planting_event(
        actor=user, planting=planting, kind="sowing", planned_date=date(2026, 5, 10)
    )
    # The label opens with the variety, not the crop, and still loses only what repeats.
    assert month_items(2026, 5)[0].title == "Synthetic tomato · Synthetic variety · 2026"


def test_a_label_that_starts_with_the_longer_name_is_trimmed_at_once(user, garden):
    crop = create_crop(actor=user, name="Synthetic pepper").record
    variety = create_variety(actor=user, crop=crop, name="Synthetic pepper red").record
    planting = create_planting(
        actor=user,
        crop=crop,
        variety=variety,
        start_year=2026,
        label="Synthetic pepper red 2026",
    ).record
    create_planting_event(
        actor=user, planting=planting, kind="sowing", planned_date=date(2026, 5, 10)
    )
    # The repeat is taken whole, not eaten by the crop prefix it starts with.
    assert month_items(2026, 5)[0].title == "Synthetic pepper · Synthetic pepper red · 2026"


def test_a_name_is_stripped_once_so_a_hyphenated_word_survives(user, garden):
    crop = create_crop(actor=user, name="Synthetic pepper").record
    variety = create_variety(actor=user, crop=crop, name="Red").record
    planting = create_planting(
        actor=user,
        crop=crop,
        variety=variety,
        start_year=2026,
        label="Synthetic pepper Red Red-hot trial",
    ).record
    create_planting_event(
        actor=user, planting=planting, kind="sowing", planned_date=date(2026, 5, 10)
    )
    # The variety is consumed once; "Red-hot" is the label's own word, not another repeat.
    assert month_items(2026, 5)[0].title == "Synthetic pepper · Red · Red-hot trial"


def test_the_label_the_service_writes_from_the_names_is_not_repeated(user, garden):
    variety = create_variety(actor=user, crop=garden.crop, name="Synthetic variety").record
    planting = create_planting(
        actor=user, crop=garden.crop, variety=variety, start_year=2026
    ).record
    # A planting left without a label is labelled "crop-variety", which the chain already says.
    assert planting.label == "Synthetic tomato-Synthetic variety"
    create_planting_event(
        actor=user, planting=planting, kind="sowing", planned_date=date(2026, 5, 10)
    )
    assert month_items(2026, 5)[0].title == "Synthetic tomato · Synthetic variety"


def test_a_label_that_only_names_the_crop_is_not_repeated(user, garden):
    planting = create_planting(actor=user, crop=garden.crop, start_year=2026).record
    create_planting_event(
        actor=user, planting=planting, kind="sowing", planned_date=date(2026, 5, 10)
    )
    # A planting left without a label is labelled with its crop, which the chain opens with.
    assert planting.label == "Synthetic tomato"
    assert month_items(2026, 5)[0].title == "Synthetic tomato"


def test_an_unlabelled_planting_is_named_once_in_the_panel(user, garden):
    planting = create_planting(
        actor=user, crop=garden.crop, start_year=2026, area=garden.child
    ).record
    create_planting_event(
        actor=user, planting=planting, kind="sowing", planned_date=date(2026, 5, 10)
    )
    item = month_items(2026, 5)[0]
    with translation.override("sv"):
        assert item.title == "Synthetic tomato"
        # The title is the crop, so the meta adds the growing area alone.
        assert item.meta == "Planerad · Sådd · Synthetic bed"


def test_an_area_name_that_contains_the_separator_is_kept_whole(user, garden):
    area = create_area(actor=user, name="Synthetic tomato · West").record
    planting = create_planting(actor=user, crop=garden.crop, start_year=2026, area=area).record
    create_planting_event(
        actor=user, planting=planting, kind="sowing", planned_date=date(2026, 5, 10)
    )
    item = month_items(2026, 5)[0]
    with translation.override("sv"):
        assert item.title == "Synthetic tomato"
        # An area's own separator is not a boundary to cut an area name on.
        assert item.meta == "Planerad · Sådd · Synthetic tomato · West"


def test_an_area_named_like_the_crop_still_appears_in_the_meta(user, garden):
    area = create_area(actor=user, name="Synthetic tomato").record
    planting = create_planting(actor=user, crop=garden.crop, start_year=2026, area=area).record
    create_planting_event(
        actor=user, planting=planting, kind="sowing", planned_date=date(2026, 5, 10)
    )
    item = month_items(2026, 5)[0]
    with translation.override("sv"):
        assert item.title == "Synthetic tomato"
        # The area repeats the crop but still says where the planting grows.
        assert item.meta == "Planerad · Sådd · Synthetic tomato"


def test_a_task_keeps_its_linked_area_when_the_title_names_it(user, garden):
    make_task(
        user,
        day=date(2026, 5, 10),
        title=garden.child.name,
        links=(("area", garden.child.pk),),
    )
    item = month_items(2026, 5)[0]
    with translation.override("sv"):
        # Only an event's title speaks for its planting, so a task's context stays whole.
        assert item.meta == f"Planerad · Uppgift · {garden.child.name}"


def test_a_paired_item_keeps_the_planting_in_its_meta(user, garden):
    make_entry(
        user,
        day=date(2026, 5, 9),
        title="Synthetic paired note",
        show_in_calendar=True,
        action=PlantingEventAction(plantings=(garden.planting.pk,), kind="sowing"),
    )
    item = month_items(2026, 5)[0]
    assert item.kind == "combined"
    with translation.override("sv"):
        # Its title is the observation's, so the planting still belongs in the meta.
        assert item.meta == "Klart · Dagbok · Sådd · Synthetic batch · Synthetic bed"


def test_hidden_kind_labels_name_each_item_kind(user, garden):
    make_task(user, day=date(2026, 5, 10))
    make_event(user, garden, kind="other", planned=date(2026, 5, 11))
    make_entry(user, day=date(2026, 5, 9), show_in_calendar=True, title="Synthetic note")
    make_entry(
        user,
        day=date(2026, 5, 8),
        show_in_calendar=True,
        title="Synthetic paired note",
        action=PlantingEventAction(plantings=(garden.planting.pk,), kind="sowing"),
    )
    by_kind = {item.kind: item for item in month_items(2026, 5)}
    with translation.override("sv"):
        assert by_kind["task"].kind_labels == ("Uppgift",)
        assert by_kind["entry"].kind_labels == ("Dagbok",)
        # A generic event keeps its name for assistive technology, though the cell hides it.
        assert by_kind["event"].kind_labels == ("Annan",)
        assert by_kind["combined"].kind_labels == ("Dagbok", "Sådd")
        assert by_kind["task"].state_label == "Planerad"
        assert by_kind["event"].state_label == "Planerad"
        assert by_kind["entry"].state_label == ""
    with translation.override("en"):
        assert by_kind["event"].kind_labels == ("Other",)
        assert by_kind["combined"].kind_labels == ("Diary", "Sowing")


def test_entry_and_event_render_once_on_the_event_date(user, garden):
    entry = make_entry(
        user,
        day=date(2026, 5, 9),
        body="Sowed in the synthetic bed",
        show_in_calendar=True,
        action=PlantingEventAction(
            plantings=(garden.planting.pk,), kind="sowing", actual_date=date(2026, 5, 12)
        ),
    )
    items = month_items(2026, 5)
    assert len(items) == 1
    item = items[0]
    assert item.kind == "combined"
    assert item.day == date(2026, 5, 12)
    assert item.entry == entry
    assert item.entry_url == entry.get_absolute_url()
    assert item.event_url == entry.events.get().event.get_absolute_url()


def test_clearing_the_checkbox_leaves_only_the_event(user, garden):
    entry = make_entry(
        user,
        show_in_calendar=True,
        action=PlantingEventAction(plantings=(garden.planting.pk,), kind="sowing"),
    )
    assert month_items(2026, 5)[0].kind == "combined"
    update_entry(
        actor=user,
        pk=entry.pk,
        date=entry.date,
        body=entry.body,
        show_in_calendar=False,
        expected_updated_at=entry.updated_at,
    )
    items = month_items(2026, 5)
    assert len(items) == 1
    assert items[0].kind == "event"
    assert items[0].entry is None


def test_entry_alone_when_its_event_is_in_another_month(user, garden):
    entry = make_entry(
        user,
        day=date(2026, 5, 9),
        show_in_calendar=True,
        action=PlantingEventAction(
            plantings=(garden.planting.pk,), kind="sowing", actual_date=date(2026, 6, 1)
        ),
    )
    may = month_items(2026, 5)
    june = month_items(2026, 6)
    assert [(item.kind, item.day) for item in may] == [("entry", date(2026, 5, 9))]
    assert may[0].entry == entry
    assert [(item.kind, item.day) for item in june] == [("event", date(2026, 6, 1))]


def tag_entry(user, entry, *plantings):
    return update_entry(
        actor=user,
        pk=entry.pk,
        date=entry.date,
        body=entry.body,
        show_in_calendar=entry.show_in_calendar,
        links=[("planting", planting.pk) for planting in plantings],
        expected_updated_at=entry.updated_at,
    )


def test_tagged_entry_pairs_with_the_event_of_its_planting_on_the_same_day(user, garden):
    record = make_event(user, garden, actual=date(2026, 5, 9))
    entry = make_entry(user, day=date(2026, 5, 9), show_in_calendar=True)
    entry = tag_entry(user, entry, garden.planting)
    items = month_items(2026, 5)
    assert len(items) == 1
    assert items[0].kind == "combined"
    assert items[0].event == record
    assert items[0].entry == entry
    assert items[0].day == date(2026, 5, 9)


def test_pairing_keeps_an_event_on_another_day_separate(user, garden):
    record = make_event(user, garden, actual=date(2026, 5, 10))
    entry = make_entry(user, day=date(2026, 5, 9), show_in_calendar=True)
    entry = tag_entry(user, entry, garden.planting)
    items = month_items(2026, 5)
    assert [(item.kind, item.day) for item in items] == [
        ("entry", date(2026, 5, 9)),
        ("event", date(2026, 5, 10)),
    ]
    assert items[1].event == record
    assert items[0].event is None
    assert items[0].entry == entry


def test_ambiguous_events_are_not_paired(user, garden):
    make_event(user, garden, kind="sowing", actual=date(2026, 5, 9))
    make_event(user, garden, kind="other", actual=date(2026, 5, 9))
    entry = make_entry(user, day=date(2026, 5, 9), show_in_calendar=True)
    entry = tag_entry(user, entry, garden.planting)
    items = month_items(2026, 5)
    assert sorted(item.kind for item in items) == ["entry", "event", "event"]
    assert [item.entry for item in items if item.kind == "entry"] == [entry]


def test_one_event_pairs_with_only_one_entry(user, garden):
    make_event(user, garden, actual=date(2026, 5, 9))
    first = make_entry(user, day=date(2026, 5, 9), show_in_calendar=True)
    second = make_entry(user, day=date(2026, 5, 9), show_in_calendar=True)
    first = tag_entry(user, first, garden.planting)
    second = tag_entry(user, second, garden.planting)
    items = month_items(2026, 5)
    assert sorted(item.kind for item in items) == ["combined", "entry"]
    combined = next(item for item in items if item.kind == "combined")
    alone = next(item for item in items if item.kind == "entry")
    assert (combined.entry, alone.entry) == (first, second)


def test_a_second_planting_link_does_not_pair_the_entry(user, garden):
    other_crop = create_crop(actor=user, name="Synthetic bean").record
    other = create_planting(actor=user, crop=other_crop, start_year=2026).record
    make_event(user, garden, actual=date(2026, 5, 9))
    create_planting_event(actor=user, planting=other, kind="sowing", actual_date=date(2026, 5, 9))
    tag_entry(
        user,
        make_entry(user, day=date(2026, 5, 9), show_in_calendar=True),
        garden.planting,
        other,
    )
    assert sorted(item.kind for item in month_items(2026, 5)) == ["entry", "event", "event"]


def test_hidden_entry_is_absent_from_the_month(user):
    make_entry(user, show_in_calendar=False)
    assert month_items(2026, 5) == []


def test_untitled_photo_only_entry_is_labelled_with_its_localized_date(user, image_upload):
    entry = make_entry(user, day=date(2026, 5, 9), body="", uploads=[image_upload()])
    with translation.override("sv"):
        assert entry_label(entry) == "9 maj 2026"
    with translation.override("en"):
        assert entry_label(entry) == "May 9, 2026"


def test_entry_label_prefers_title_then_first_note_line(user):
    titled = make_entry(user, title="Synthetic title", body="Synthetic note")
    untitled = make_entry(user, body="First line\nSecond line")
    long = make_entry(user, body="x" * 120)
    assert entry_label(titled) == "Synthetic title"
    assert entry_label(untitled) == "First line"
    assert entry_label(long).endswith("…")
    assert len(entry_label(long)) == 80


def test_combined_item_links_both_records(user, garden):
    make_entry(
        user,
        title="Synthetic combined",
        show_in_calendar=True,
        action=PlantingEventAction(plantings=(garden.planting.pk,), kind="sowing"),
    )
    item = month_items(2026, 5)[0]
    entry = DiaryEntry.objects.get(title="Synthetic combined")
    assert item.primary_url == entry.get_absolute_url()
    assert item.event_url.endswith(f"#event-{entry.events.get().event_id}")


def test_entry_and_event_queries_share_diary_filter_semantics(user, garden):
    event_record = make_event(user, garden, planned=date(2026, 5, 10))
    entry = make_entry(user, day=date(2026, 5, 9), show_in_calendar=True)
    entry = update_entry(
        actor=user,
        pk=entry.pk,
        date=entry.date,
        body=entry.body,
        show_in_calendar=True,
        links=[("planting", garden.planting.pk)],
        expected_updated_at=entry.updated_at,
    )
    assert event_record.planting.area_id == garden.child.pk
    for kind, record in (
        ("area", garden.parent),
        ("area", garden.child),
        ("crop", garden.crop),
        ("planting", garden.planting),
    ):
        ours = set(entry_queryset(**{kind: record}).values_list("pk", flat=True))
        theirs = set(filter_entries(**{kind: record}).values_list("pk", flat=True))
        assert ours == theirs == {entry.pk}
    assert set(entry_queryset(planting=garden.planting).values_list("pk", flat=True)) == {entry.pk}
    assert set(entry_queryset().values_list("pk", flat=True)) == {entry.pk}


def test_event_filters_follow_the_planting(user, garden):
    other_crop = create_crop(actor=user, name="Synthetic bean").record
    outside = create_area(actor=user, name="Synthetic far bed").record
    other = create_planting(actor=user, crop=other_crop, start_year=2026, area=outside).record
    inside_event = make_event(user, garden, planned=date(2026, 5, 10))
    outside_event = create_planting_event(
        actor=user, planting=other, kind="sowing", planned_date=date(2026, 5, 11)
    ).record
    assert [item.event for item in month_items(2026, 5, area=garden.parent)] == [inside_event]
    assert [item.event for item in month_items(2026, 5, crop=other_crop)] == [outside_event]
    assert [item.event for item in month_items(2026, 5, planting=garden.planting)] == [inside_event]


def test_previous_year_items_are_bounded(user, garden):
    make_event(user, garden, planned=date(2000, 5, 10))
    assert [item.day for item in previous_year_items(2001, 5)] == [date(2000, 5, 10)]
    assert previous_year_items(2000, 5) == []


def test_navigation_is_bounded_to_the_year_range():
    first = month_context(2000, 1, week_start=0)
    assert first["previous"] is None
    assert first["following"]["year"] == 2000
    assert first["following"]["month"] == 2


def test_weekday_names_start_on_monday():
    with translation.override("en"):
        assert weekday_names(0) == ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    with translation.override("sv"):
        assert weekday_names(0)[0] == "mån"


def test_month_grid_is_monday_first_and_marks_today():
    context = month_context(2026, 5, today=date(2026, 5, 9), week_start=0)
    assert all(week[0].day.weekday() == 0 for week in context["weeks"])
    today = [day for week in context["weeks"] for day in week if day.is_today]
    assert [day.day for day in today] == [date(2026, 5, 9)]


def test_action_result_links_the_entry_to_its_new_event(user, garden):
    entry = make_entry(
        user,
        action=PlantingEventAction(plantings=(garden.planting.pk,), kind="sowing"),
    )
    link = entry.events.get()
    assert link.planting_id == garden.planting.pk
    assert link.event.planting_id == garden.planting.pk
    assert entry.links.filter(planting=garden.planting).exists()


def test_event_link_is_written_once_on_a_retry(user, garden):
    key = uuid4()
    action = PlantingEventAction(plantings=(garden.planting.pk,), kind="sowing")
    first = create_entry(
        author=user,
        date=date(2026, 5, 9),
        body="Synthetic retried observation",
        uploads=(),
        submission_key=key,
        action=action,
    )
    second = create_entry(
        author=user,
        date=date(2026, 5, 9),
        body="Synthetic retried observation",
        uploads=(),
        submission_key=key,
        action=action,
    )
    assert first.entry.pk == second.entry.pk
    assert not second.created
    assert PlantingEvent.objects.filter(planting=garden.planting).count() == 1
    first.entry.refresh_from_db()
    assert first.entry.events.count() == 1


def test_deleting_the_entry_keeps_the_event_and_deleting_the_event_clears_the_link(user, garden):
    entry = make_entry(
        user,
        action=PlantingEventAction(plantings=(garden.planting.pk,), kind="sowing"),
    )
    event_id = entry.events.get().event_id
    delete_entry(actor=user, pk=entry.pk, expected_updated_at=entry.updated_at)
    assert PlantingEvent.objects.filter(pk=event_id).exists()

    second = make_entry(
        user,
        action=PlantingEventAction(plantings=(garden.planting.pk,), kind="harvest_start"),
    )
    record = second.events.get().event
    delete_planting_event(actor=user, pk=record.pk, expected_updated_at=record.updated_at)
    second.refresh_from_db()
    assert not second.events.exists()


def test_hidden_calendar_visibility_does_not_change_existing_fingerprints():
    hidden = payload_fingerprint(date(2026, 5, 9), "Synthetic", ())
    assert payload_fingerprint(date(2026, 5, 9), "Synthetic", (), show_in_calendar=False) == hidden
    assert payload_fingerprint(date(2026, 5, 9), "Synthetic", (), show_in_calendar=True) != hidden


def test_create_receipt_matches_the_hidden_fingerprint(user):
    key = uuid4()
    result = create_entry(
        author=user,
        date=date(2026, 5, 9),
        body="Synthetic observation",
        uploads=(),
        submission_key=key,
    )
    from diary.models import DiarySubmission

    receipt = DiarySubmission.objects.get(key=key)
    expected = payload_fingerprint(date(2026, 5, 9), "Synthetic observation", ())
    assert receipt.payload_sha256 == expected
    assert not result.entry.show_in_calendar


def test_month_query_count_is_fixed_for_a_full_month(user, garden, django_assert_num_queries):
    make_event(user, garden, planned=date(2026, 5, 10))
    make_event(user, garden, actual=date(2026, 5, 12))
    for day in (3, 9, 20):
        tag_entry(
            user,
            make_entry(user, day=date(2026, 5, day), show_in_calendar=True),
            garden.planting,
        )
    for day in (4, 11, 21):
        make_task(
            user,
            day=date(2026, 5, day),
            links=(("planting", garden.planting.pk, "sowing"),),
        )
    variety = create_variety(actor=user, crop=garden.crop, name="Synthetic variety").record
    for day in (5, 12, 22):
        make_task(user, day=date(2026, 5, day), links=(("variety", variety.pk),))
    # One event on a planting with a variety, so naming an event by its crop chain is counted.
    varied = create_planting(
        actor=user, crop=garden.crop, variety=variety, start_year=2026, label="Synthetic batch"
    ).record
    create_planting_event(actor=user, planting=varied, kind="sowing", planned_date=date(2026, 5, 6))
    # Events, entries, tasks, one link query and one event-row query for entries and one
    # link query for tasks; the linked variety and planting labels load their crop with the
    # same query, and an event's variety arrives with its planting.
    with django_assert_num_queries(6):
        items = month_items(2026, 5)
        # Rendering every label must not re-fetch a linked variety's crop.
        labels = [item.meta for item in items]
        # Naming an event by its variety must not add a query per planting either.
        titles = [item.title for item in items]
    assert len(items) == len(labels) == len(titles) == 12
    assert "Synthetic tomato · Synthetic variety · Synthetic batch" in titles


def test_one_extra_row_costs_no_extra_query(user, garden, django_assert_num_queries):
    def read_month():
        items = month_items(2026, 5)
        # Rendering every label must not re-fetch anything per row either.
        return [(item.meta, item.title) for item in items]

    # One row of every kind, so each of the month's queries is exercised.
    make_event(user, garden, planned=date(2026, 5, 10))
    make_entry(user, day=date(2026, 5, 9), show_in_calendar=True)
    make_task(user, day=date(2026, 5, 12))
    with django_assert_num_queries(6):
        small = read_month()
    assert len(small) == 3

    # Ten more rows of every kind, on days of their own so nothing pairs up.
    for day in (2, 3, 4, 5, 6, 7, 8, 11, 13, 14):
        make_event(user, garden, planned=date(2026, 5, day))
    for day in (15, 16, 17, 18, 19, 20, 21, 22, 23, 24):
        make_entry(user, day=date(2026, 5, day), show_in_calendar=True)
    for day in (25, 26, 27, 28, 29, 30, 1, 2, 3, 4):
        make_task(user, day=date(2026, 5, day))
    # The same six queries return eleven times the rows: the count scales with the
    # querysets, never with the rows they return.
    with django_assert_num_queries(6):
        large = read_month()
    assert len(large) == 33


def test_a_first_event_from_a_new_planting_is_one_calendar_item(user, garden):
    make_entry(
        user,
        title="New sowing",
        show_in_calendar=True,
        action=NewPlantingAction(crop=garden.crop.pk, event_kind="sowing"),
    )
    items = month_items(2026, 5)
    assert [item.kind for item in items] == ["combined"]


def test_a_recorded_link_wins_over_an_inferred_pair(user, garden):
    older = make_entry(user, day=date(2026, 5, 9), show_in_calendar=True, title="Older note")
    older = tag_entry(user, older, garden.planting)
    newer = make_entry(
        user,
        day=date(2026, 5, 9),
        show_in_calendar=True,
        title="Newer note",
        action=PlantingEventAction(plantings=(garden.planting.pk,), kind="sowing"),
    )
    items = month_items(2026, 5)
    assert sorted((item.kind, (item.entry or item.event).pk) for item in items) == [
        ("combined", newer.pk),
        ("entry", older.pk),
    ]


def test_a_claimed_event_does_not_make_a_pair_unambiguous(user, garden):
    linked = make_entry(
        user,
        day=date(2026, 5, 9),
        show_in_calendar=True,
        action=PlantingEventAction(plantings=(garden.planting.pk,), kind="sowing"),
    )
    second = make_event(user, garden, kind="other", actual=date(2026, 5, 9))
    tagged = tag_entry(
        user, make_entry(user, day=date(2026, 5, 9), show_in_calendar=True), garden.planting
    )
    items = month_items(2026, 5)
    assert sorted(item.kind for item in items) == ["combined", "entry", "event"]
    assert sorted(value.pk for value in items if value.kind == "entry") == [tagged.pk]
    assert [value.event for value in items if value.kind == "event"] == [second]
    assert [value.entry for value in items if value.kind == "combined"] == [linked]


def test_every_event_an_observation_recorded_stays_out_of_inference(user, garden):
    other = create_planting(
        actor=user, crop=garden.crop, start_year=2026, label="Synthetic second"
    ).record
    recorded = make_entry(
        user,
        day=date(2026, 5, 9),
        title="Shared sowing",
        show_in_calendar=True,
        action=PlantingEventAction(
            plantings=(garden.planting.pk, other.pk),
            kind="sowing",
            actual_date=date(2026, 5, 9),
        ),
    )
    second = recorded.events.get(planting=other).event
    tagged = tag_entry(user, make_entry(user, day=date(2026, 5, 9), show_in_calendar=True), other)
    items = month_items(2026, 5)
    assert sorted(item.kind for item in items) == ["combined", "entry", "event"]
    # The observation keeps its own first event, and its other event is never handed to
    # another observation that merely tagged the same planting on the same day.
    assert [value.event for value in items if value.kind == "event"] == [second]
    assert [value.entry for value in items if value.kind == "entry"] == [tagged]
    assert [value.entry for value in items if value.kind == "combined"] == [recorded]


def record_second_event(user, entry, planting, link, day):
    """Add an event outside the month to an observation that already recorded one."""
    return update_entry(
        actor=user,
        pk=entry.pk,
        date=entry.date,
        body=entry.body,
        show_in_calendar=True,
        links=[("planting", link.planting_id), ("planting", planting.pk)],
        event_rows=[
            {
                "event": link.event_id,
                "planting": None,
                "expected_updated_at": link.event.updated_at,
                "kind": link.event.kind,
                "planned_date": link.event.planned_date,
                "actual_date": link.event.actual_date,
                "note": link.event.note,
                "remove": False,
            },
            {
                "event": None,
                "planting": planting.pk,
                "expected_updated_at": None,
                "kind": "other",
                "planned_date": None,
                "actual_date": day,
                "note": "",
                "remove": False,
            },
        ],
        expected_updated_at=entry.updated_at,
    )


def test_an_observation_follows_its_first_recorded_event_across_months(user, garden):
    other = create_planting(
        actor=user, crop=garden.crop, start_year=2026, label="Synthetic second"
    ).record
    entry = make_entry(
        user,
        day=date(2026, 5, 9),
        show_in_calendar=True,
        action=PlantingEventAction(
            plantings=(garden.planting.pk,), kind="sowing", actual_date=date(2026, 6, 2)
        ),
    )
    link = entry.events.get()
    entry = record_second_event(user, entry, other, link, date(2026, 5, 9))
    may = month_items(2026, 5)
    # The observation is paired with its first recorded event, which is in June, so it keeps
    # its own date instead of moving to the second event's day.
    assert sorted((item.kind, item.day) for item in may) == [
        ("entry", date(2026, 5, 9)),
        ("event", date(2026, 5, 9)),
    ]
    assert [item.entry for item in may if item.kind == "entry"] == [entry]


def test_an_observation_without_an_event_in_the_month_is_not_inferred(user, garden):
    entry = make_entry(
        user,
        day=date(2026, 5, 9),
        show_in_calendar=True,
        action=PlantingEventAction(
            plantings=(garden.planting.pk,), kind="sowing", actual_date=date(2026, 6, 2)
        ),
    )
    unrelated = make_event(user, garden, kind="harvest_end", actual=date(2026, 5, 9))
    may = month_items(2026, 5)
    # The observation recorded an event, so it never claims an event another save created.
    assert sorted(item.kind for item in may) == ["entry", "event"]
    assert [item.event for item in may if item.kind == "event"] == [unrelated]
    assert [item.entry for item in may if item.kind == "entry"] == [entry]


def test_a_hidden_observation_still_reserves_the_events_it_recorded(user, garden):
    other = create_planting(
        actor=user, crop=garden.crop, start_year=2026, label="Synthetic second"
    ).record
    recorded = make_entry(
        user,
        day=date(2026, 5, 9),
        action=PlantingEventAction(
            plantings=(garden.planting.pk, other.pk),
            kind="sowing",
            actual_date=date(2026, 5, 9),
        ),
    )
    second = recorded.events.get(planting=other).event
    tagged = tag_entry(user, make_entry(user, day=date(2026, 5, 9), show_in_calendar=True), other)
    items = month_items(2026, 5)
    # Both events of the hidden observation stay standalone, and neither is inferred onto
    # the observation that only tagged the same planting on the same day.
    assert sorted(item.kind for item in items) == ["entry", "event", "event"]
    assert second in [value.event for value in items if value.kind == "event"]
    assert [value.entry for value in items if value.kind == "entry"] == [tagged]


def test_two_planting_links_with_one_event_do_not_pair(user, garden):
    other_crop = create_crop(actor=user, name="Synthetic bean").record
    other = create_planting(actor=user, crop=other_crop, start_year=2026).record
    make_event(user, garden, actual=date(2026, 5, 9))
    tag_entry(
        user,
        make_entry(user, day=date(2026, 5, 9), show_in_calendar=True),
        garden.planting,
        other,
    )
    assert sorted(item.kind for item in month_items(2026, 5)) == ["entry", "event"]


def test_an_address_rejects_non_ascii_digits():
    assert parse_item("entry-²") is None
    assert parse_item("event-+1") is None
    assert parse_item("event-1_0") is None
    assert parse_item("entry-0") is None
    assert parse_item("entry-7") == ("entry", 7)
    assert parse_day("²", 2026, 5) is None
    assert parse_day("+9", 2026, 5) is None
    assert parse_day("0", 2026, 5) is None
    assert parse_day("9", 2026, 5) == date(2026, 5, 9)


def test_an_address_rejects_numbers_beyond_any_record():
    # More digits than int() accepts would raise instead of returning "not an address".
    huge = "9" * 5000
    assert parse_item(f"entry-{huge}") is None
    assert parse_day(huge, 2026, 5) is None
    assert parse_item("entry-" + "9" * 19) is None
    assert parse_item("entry-999999999999999999") == ("entry", 999999999999999999)
    assert parse_day("999999999", 2026, 5) is None
