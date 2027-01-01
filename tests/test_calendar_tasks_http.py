"""Calendar task writes over HTTP: forms, receipts and permissions."""

import re
from datetime import date, timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import pytest
from django.db import OperationalError
from django.urls import reverse
from django.utils import timezone

from core import receipts
from diary.services import create_entry
from garden.models import PlantingCycle, PlantingEvent
from garden.services import (
    create_area,
    create_crop,
    create_planting,
    create_planting_event,
    create_variety,
    edit_planting_event,
    transition_cycle,
)
from planner import services
from planner.models import PlannedTask, TaskPlantingStart, TaskSeries
from planner.queries import month_bounds, month_items

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def garden(user):
    crop = create_crop(actor=user, name="Synthetic tomato").record
    area = create_area(actor=user, name="Synthetic bed").record
    planting = create_planting(
        actor=user, crop=crop, start_year=2026, area=area, label="Synthetic batch"
    ).record
    return SimpleNamespace(crop=crop, area=area, planting=planting)


def task_payload(**changes):
    values = {
        "submission_key": str(uuid4()),
        "planned_date": "2026-05-12",
        "title": "Synthetic task",
        "note": "",
    }
    return {**values, **changes}


def test_new_and_edit_forms_need_a_signed_in_member(client, db):
    new_url = reverse("planner:task-new", args=[2026, 5])
    response = client.get(new_url)
    assert response.status_code == 302 and "/login/" in response["Location"]
    assert client.post(new_url, task_payload()).status_code == 302


def test_a_new_task_is_created_and_lands_on_the_plain_month(client, user):
    client.force_login(user)
    url = reverse("planner:task-new", args=[2026, 5])
    response = client.post(url, task_payload())
    assert PlannedTask.objects.count() == 1
    assert response.status_code == 302
    assert response["Location"] == "/calendar/2026/5/"
    page = client.get(response["Location"])
    assert page.status_code == 200
    assert b"Synthetic task" in page.content
    # No item is opened: the save does not highlight the new task.
    assert page.context["panel"] is None


def test_a_retried_new_task_returns_the_same_task(client, user):
    client.force_login(user)
    url = reverse("planner:task-new", args=[2026, 5])
    payload = task_payload()
    first = client.post(url, payload)
    second = client.post(url, payload)
    assert first.status_code == second.status_code == 302
    assert first["Location"] == second["Location"] == "/calendar/2026/5/"
    assert PlannedTask.objects.count() == 1


@pytest.mark.parametrize("editing", [False, True])
def test_htmx_task_saves_and_retries_confirm_the_key_before_redirecting(client, user, editing):
    client.force_login(user)
    payload = task_payload()
    if editing:
        task = services.create_task(
            actor=user, planned_date=date(2026, 5, 10), title="Original task"
        ).task
        url = reverse("planner:task-edit", args=[task.pk])
        payload["expected_updated_at"] = task.updated_at.isoformat()
    else:
        url = reverse("planner:task-new", args=[2026, 5])
    for _attempt in range(2):
        response = client.post(url, payload, HTTP_HX_REQUEST="true")
        task = PlannedTask.objects.get()
        assert response.status_code == 204
        if editing:
            # An edit keeps the highlighted landing on the task itself.
            assert response["HX-Redirect"] == f"/calendar/2026/5/?item=task-{task.pk}"
        else:
            # A new task returns to the plain month, with no item opened.
            assert response["HX-Redirect"] == "/calendar/2026/5/"
        assert response["X-Growbook-Saved-Key"] == payload["submission_key"]
    assert task.title == payload["title"]


def test_a_failed_htmx_task_save_returns_field_errors_without_replacing_the_form(client, user):
    client.force_login(user)
    response = client.post(
        reverse("planner:task-new", args=[2026, 5]),
        task_payload(planned_date="1999-05-12"),
        HTTP_HX_REQUEST="true",
    )
    assert response.status_code == 422
    assert b'data-field-errors="planned_date"' in response.content
    assert b"<form" not in response.content
    assert not PlannedTask.objects.exists()


def test_a_task_form_needs_a_title_or_a_note(client, user):
    client.force_login(user)
    response = client.post(
        reverse("planner:task-new", args=[2026, 5]), task_payload(title="", note="")
    )
    assert response.status_code == 422
    assert PlannedTask.objects.count() == 0


def test_the_month_page_offers_the_new_task_link_and_the_overview(client, user):
    client.force_login(user)
    response = client.get(reverse("planner:month", args=[2026, 5]) + "?area=")
    assert response.status_code == 200
    assert reverse("planner:task-new", args=[2026, 5]).encode() in response.content
    assert b'class="calendar-overview"' in response.content
    assert b'name="note-body"' not in response.content


def test_a_previous_year_item_prefills_the_new_task_form(client, user, garden):
    event = create_planting_event(
        actor=user, planting=garden.planting, kind="sowing", actual_date=date(2025, 5, 4)
    ).record
    client.force_login(user)
    page = client.get(reverse("planner:month", args=[2026, 5]))
    assert f"?from=event-{event.pk}".encode() in page.content
    response = client.get(reverse("planner:task-new", args=[2026, 5]) + f"?from=event-{event.pk}")
    assert response.status_code == 200
    assert b'value="2026-05-04"' in response.content
    assert b"Synthetic batch" in response.content
    form = response.context["form"]
    assert form["plantings"].value() == [f"planting-{garden.planting.pk}"]
    assert form.initial["event_kind"] == "sowing"


def test_copying_an_observations_planting_link_preselects_the_picker(client, user, garden):
    entry = create_entry(
        author=user,
        date=date(2025, 5, 4),
        title="Synthetic linked observation",
        body="Synthetic work to repeat",
        uploads=(),
        submission_key=uuid4(),
        show_in_calendar=True,
        links=(garden.planting,),
    ).entry
    client.force_login(user)
    url = reverse("planner:task-new", args=[2026, 5])
    page = client.get(url, {"from": f"entry-{entry.pk}"})
    assert page.status_code == 200
    form = page.context["form"]
    assert form["plantings"].value() == [f"planting-{garden.planting.pk}"]
    assert form.initial["planned_date"] == date(2026, 5, 4)
    response = client.post(
        url,
        task_payload(
            planned_date="2026-05-04",
            title=form["title"].value(),
            note=form["note"].value(),
            plantings=form["plantings"].value(),
            event_kind="sowing",
        ),
    )
    assert response.status_code == 302
    task = PlannedTask.objects.get()
    link = task.links.get()
    assert (link.planting_id, link.event_kind) == (garden.planting.pk, "sowing")
    assert [item.task.pk for item in month_items(2026, 5, planting=garden.planting)] == [task.pk]


@pytest.mark.parametrize("kind", ["area", "crop", "variety"])
def test_copying_an_observations_register_link_leaves_the_task_unlinked(client, user, garden, kind):
    """Area, crop and variety links have no counterpart in the planting picker."""
    target = (
        create_variety(actor=user, crop=garden.crop, name="Synthetic variety").record
        if kind == "variety"
        else getattr(garden, kind)
    )
    entry = create_entry(
        author=user,
        date=date(2025, 5, 4),
        title="Synthetic linked observation",
        body="Synthetic work to repeat",
        uploads=(),
        submission_key=uuid4(),
        show_in_calendar=True,
        links=(target,),
    ).entry
    client.force_login(user)
    page = client.get(reverse("planner:task-new", args=[2026, 5]), {"from": f"entry-{entry.pk}"})
    assert page.status_code == 200
    assert not page.context["form"]["plantings"].value()


def test_copying_an_observation_with_several_non_planting_tags_does_not_guess_a_link(
    client, user, garden
):
    entry = create_entry(
        author=user,
        date=date(2025, 5, 4),
        body="Synthetic shared work",
        uploads=(),
        submission_key=uuid4(),
        show_in_calendar=True,
        links=(garden.area, garden.crop),
    ).entry
    client.force_login(user)
    page = client.get(reverse("planner:task-new", args=[2026, 5]), {"from": f"entry-{entry.pk}"})
    assert page.status_code == 200
    assert not page.context["form"]["plantings"].value()


def test_an_unknown_previous_year_item_is_not_found(client, user):
    client.force_login(user)
    response = client.get(reverse("planner:task-new", args=[2026, 5]) + "?from=event-999")
    assert response.status_code == 404


def test_editing_a_task_rejects_a_stale_version(client, user):
    task = services.create_task(
        actor=user, planned_date=date(2026, 5, 10), title="Synthetic task"
    ).task
    version = task.updated_at
    services.edit_task(
        actor=user,
        pk=task.pk,
        planned_date=date(2026, 5, 10),
        title="Later title",
        expected_updated_at=version,
        submission_key=receipts.submission_key(None),
    )
    client.force_login(user)
    url = reverse("planner:task-edit", args=[task.pk])
    payload = {
        "submission_key": str(uuid4()),
        "planned_date": "2026-05-10",
        "title": "Stale title",
        "expected_updated_at": version.isoformat(),
    }
    response = client.post(url, payload)
    assert response.status_code == 409
    task.refresh_from_db()
    assert task.title == "Later title"
    fresh = {
        **payload,
        "expected_updated_at": task.updated_at.isoformat(),
        "submission_key": str(uuid4()),
    }
    assert client.post(url, fresh).status_code == 302
    task.refresh_from_db()
    assert task.title == "Stale title"


def test_the_panel_completes_and_reopens_a_task(client, user):
    client.force_login(user)
    task = services.create_task(
        actor=user, planned_date=date(2026, 5, 10), title="Synthetic task"
    ).task
    panel = client.get(reverse("planner:month", args=[2026, 5]) + f"?item=task-{task.pk}")
    assert reverse("planner:task-complete", args=[task.pk]).encode() in panel.content
    assert b'name="completed_on"' in panel.content
    assert f'value="{timezone.localdate().isoformat()}"'.encode() in panel.content
    response = client.post(
        reverse("planner:task-complete", args=[task.pk]),
        {
            "submission_key": str(uuid4()),
            "expected_updated_at": task.updated_at.isoformat(),
            "completed_on": "2026-05-12",
        },
    )
    assert response.status_code == 302
    task.refresh_from_db()
    assert task.completed_on == date(2026, 5, 12)
    day = client.get(reverse("planner:month", args=[2026, 5]))
    cell = re.search(r'data-date="2026-05-12">(.*?)</td>', day.text, re.S).group(1)
    assert f"item=task-{task.pk}" in cell
    panel = client.get(reverse("planner:month", args=[2026, 5]) + f"?item=task-{task.pk}")
    assert reverse("planner:task-reopen", args=[task.pk]).encode() in panel.content
    response = client.post(
        reverse("planner:task-reopen", args=[task.pk]),
        {
            "submission_key": str(uuid4()),
            "expected_updated_at": task.updated_at.isoformat(),
        },
    )
    assert response.status_code == 302
    task.refresh_from_db()
    assert task.completed_on is None


def test_a_stale_panel_action_changes_nothing(client, user):
    client.force_login(user)
    task = services.create_task(
        actor=user, planned_date=date(2026, 5, 10), title="Synthetic task"
    ).task
    version = task.updated_at
    services.edit_task(
        actor=user,
        pk=task.pk,
        planned_date=date(2026, 5, 10),
        title="Later title",
        expected_updated_at=version,
        submission_key=receipts.submission_key(None),
    )
    response = client.post(
        reverse("planner:task-complete", args=[task.pk]),
        {
            "submission_key": str(uuid4()),
            "expected_updated_at": version.isoformat(),
            "completed_on": "2026-05-12",
        },
    )
    assert response.status_code == 302
    task.refresh_from_db()
    assert task.completed_on is None


def test_deleting_a_task_needs_confirmation(client, user):
    client.force_login(user)
    task = services.create_task(
        actor=user, planned_date=date(2026, 5, 10), title="Synthetic task"
    ).task
    url = reverse("planner:task-delete", args=[task.pk])
    assert client.get(url).status_code == 200
    refused = client.post(url, {"expected_updated_at": task.updated_at.isoformat()})
    assert refused.status_code == 422
    assert PlannedTask.objects.filter(pk=task.pk).exists()
    accepted = client.post(
        url,
        {"expected_updated_at": task.updated_at.isoformat(), "confirm": "on"},
    )
    assert accepted.status_code == 302
    assert not PlannedTask.objects.filter(pk=task.pk).exists()


def test_an_out_of_range_month_has_no_calendar_page(client, user):
    client.force_login(user)
    assert client.get(reverse("planner:task-new", args=[1999, 5])).status_code == 404
    assert client.get(reverse("planner:month", args=[1999, 5])).status_code == 404


def test_an_inactive_account_cannot_write(client, user):
    task = services.create_task(
        actor=user, planned_date=date(2026, 5, 10), title="Synthetic task"
    ).task
    user.is_active = False
    user.save(update_fields=["is_active"])
    client.force_login(user)
    response = client.post(
        reverse("planner:task-complete", args=[task.pk]),
        {
            "submission_key": str(uuid4()),
            "expected_updated_at": task.updated_at.isoformat(),
            "completed_on": "2026-05-12",
        },
    )
    # A deactivated account is signed out rather than served the write.
    assert response.status_code == 302 and "/login/" in response["Location"]
    task.refresh_from_db()
    assert task.completed_on is None


def test_the_edit_form_preselects_the_linked_planting_and_its_kind(client, user, garden):
    task = services.create_task(
        actor=user,
        planned_date=date(2026, 5, 10),
        title="Synthetic task",
        links=(("planting", garden.planting.pk, "planting_out"),),
    ).task
    client.force_login(user)
    page = client.get(reverse("planner:task-edit", args=[task.pk]))
    assert page.status_code == 200
    content = page.content.decode()
    assert re.search(rf'<input[^>]*value="planting-{garden.planting.pk}"[^>]*checked', content)
    assert '<option value="planting_out" selected>' in content


def test_a_retry_survives_the_linked_cycle_completing(client, user, garden):
    client.force_login(user)
    payload = {
        "submission_key": str(uuid4()),
        "planned_date": "2026-05-12",
        "title": "Synthetic task",
        "note": "",
        "plantings": [f"planting-{garden.planting.pk}"],
        "event_kind": "sowing",
    }
    url = reverse("planner:task-new", args=[2026, 5])
    first = client.post(url, payload)
    assert first.status_code == 302
    # The cycle completes after the first save; the retry must still reach its receipt.
    cycle = PlantingCycle.objects.get(pk=garden.planting.cycle_id)
    started = transition_cycle(
        actor=user,
        pk=cycle.pk,
        action="start",
        date=date(2026, 5, 1),
        expected_updated_at=cycle.updated_at,
    ).record
    transition_cycle(
        actor=user,
        pk=cycle.pk,
        action="complete",
        date=date(2026, 5, 20),
        expected_updated_at=started.updated_at,
    )
    retry = client.post(url, payload)
    assert retry.status_code == 302
    assert retry["Location"] == first["Location"]
    assert PlannedTask.objects.count() == 1
    assert PlannedTask.objects.get().links.get().planting_id == garden.planting.pk


@pytest.mark.parametrize(
    "value",
    [
        "area-²",
        "area-" + "9" * 4301,
        "area-0",
        "area-99999999999999999999",
        "area-1x",
        "elsewhere-1",
    ],
)
def test_a_malformed_link_address_is_a_form_error(value):
    from django import forms as django_forms

    from planner.forms import parse_link

    with pytest.raises(django_forms.ValidationError):
        parse_link(value)


def test_a_malformed_link_address_is_unprocessable_not_a_server_error(client, user):
    client.force_login(user)
    response = client.post(
        reverse("planner:task-new", args=[2026, 5]),
        task_payload(plantings=["planting-²"], event_kind="sowing"),
    )
    assert response.status_code == 422
    assert PlannedTask.objects.count() == 0


def test_a_non_planting_address_is_refused_by_the_picker(client, user, garden):
    client.force_login(user)
    response = client.post(
        reverse("planner:task-new", args=[2026, 5]),
        task_payload(plantings=[f"area-{garden.area.pk}"], event_kind="sowing"),
    )
    assert response.status_code == 422
    assert PlannedTask.objects.count() == 0


def todo_panel(response):
    """The side-column to-do list, which must be the only thing open in its details."""
    pattern = r'<details class="calendar-todo">(.*?)</details>'
    return re.search(pattern, response.text, re.S).group(1)


def test_a_task_saves_several_plantings_with_one_event_kind(client, user, garden):
    other = create_planting(
        actor=user, crop=garden.crop, start_year=2026, label="Synthetic second batch"
    ).record
    client.force_login(user)
    response = client.post(
        reverse("planner:task-new", args=[2026, 5]),
        task_payload(
            plantings=[f"planting-{garden.planting.pk}", f"planting-{other.pk}"],
            event_kind="sowing",
        ),
    )
    assert response.status_code == 302
    task = PlannedTask.objects.get()
    assert task.links.count() == 2
    assert set(task.links.values_list("planting_id", flat=True)) == {
        garden.planting.pk,
        other.pk,
    }
    assert set(task.links.values_list("event_kind", flat=True)) == {"sowing"}


def test_a_task_with_plantings_needs_an_event_kind(client, user, garden):
    client.force_login(user)
    client.cookies["django_language"] = "en"
    response = client.post(
        reverse("planner:task-new", args=[2026, 5]),
        task_payload(plantings=[f"planting-{garden.planting.pk}"]),
    )
    assert response.status_code == 422
    assert b"Choose an event type for the linked plantings." in response.content
    assert not PlannedTask.objects.exists()


def test_an_event_kind_without_plantings_is_refused(client, user):
    """The reverse direction too: a chosen kind with no planting selected saves nothing."""
    client.force_login(user)
    client.cookies["django_language"] = "en"
    response = client.post(
        reverse("planner:task-new", args=[2026, 5]),
        task_payload(event_kind="sowing"),
    )
    assert response.status_code == 422
    assert (
        b"Choose at least one planting for the event type, or clear the event type."
        in response.content
    )
    assert not PlannedTask.objects.exists()


def test_the_task_form_offers_only_plantings_on_open_cycles(client, user, garden):
    finished = create_planting(
        actor=user,
        crop=garden.crop,
        start_year=2025,
        label="Synthetic finished batch",
        status=PlantingCycle.Status.COMPLETED,
        started_on=date(2025, 5, 1),
        completed_on=date(2025, 9, 30),
    ).record
    client.force_login(user)
    client.cookies["django_language"] = "en"
    new = client.get(reverse("planner:task-new", args=[2026, 5])).content.decode()
    assert f'value="planting-{garden.planting.pk}"' in new
    assert f'value="planting-{finished.pk}"' not in new
    # The search field and the event-type selector are separate from the checkbox list.
    assert "data-planting-search" in new
    assert 'name="event_kind"' in new
    # The collapse is applied by script: the served markup hides the trigger and the
    # search behind it, and the panel is a plain in-flow div with no popover attribute,
    # so without JavaScript the plain checkbox list stands.
    assert re.search(r"<button[^>]*data-planting-trigger[^>]*hidden>", new)
    # Choose all is an enhancement too: served hidden, shown by script beside Done.
    assert re.search(r"<button[^>]*data-planting-choose-all[^>]*hidden>", new)
    assert ">Choose all</button>" in new
    assert "data-planting-chips" in new
    assert "data-planting-done" in new
    panel_tag = re.search(r"<div[^>]*data-planting-panel[^>]*>", new).group(0)
    assert " popover" not in panel_tag
    # The event type is required only when plantings are linked, and its marker says so
    # rather than calling the field optional.
    assert "(required when plantings are linked)" in new
    assert "Ticking the task records this event on each linked planting." in new


def test_a_planting_on_a_finished_cycle_is_refused(client, user, garden):
    finished = create_planting(
        actor=user,
        crop=garden.crop,
        start_year=2025,
        status=PlantingCycle.Status.COMPLETED,
        started_on=date(2025, 5, 1),
        completed_on=date(2025, 9, 30),
    ).record
    client.force_login(user)
    response = client.post(
        reverse("planner:task-new", args=[2026, 5]),
        task_payload(plantings=[f"planting-{finished.pk}"], event_kind="sowing"),
    )
    assert response.status_code == 422
    assert not PlannedTask.objects.exists()


def test_the_edit_form_keeps_a_linked_planting_whose_cycle_finished(client, user, garden):
    task = services.create_task(
        actor=user,
        planned_date=date(2026, 5, 10),
        title="Synthetic task",
        links=(("planting", garden.planting.pk, "sowing"),),
    ).task
    cycle = PlantingCycle.objects.get(pk=garden.planting.cycle_id)
    started = transition_cycle(
        actor=user,
        pk=cycle.pk,
        action="start",
        date=date(2026, 5, 1),
        expected_updated_at=cycle.updated_at,
    ).record
    transition_cycle(
        actor=user,
        pk=cycle.pk,
        action="complete",
        date=date(2026, 5, 20),
        expected_updated_at=started.updated_at,
    )
    client.force_login(user)
    url = reverse("planner:task-edit", args=[task.pk])
    # The finished cycle keeps its linked planting selectable, so editing never drops it.
    edit = client.get(url).content.decode()
    assert re.search(rf'<input[^>]*value="planting-{garden.planting.pk}"[^>]*checked', edit)
    response = client.post(
        url,
        task_payload(
            planned_date="2026-05-10",
            plantings=[f"planting-{garden.planting.pk}"],
            event_kind="sowing",
            expected_updated_at=task.updated_at.isoformat(),
        ),
    )
    assert response.status_code == 302
    link = PlannedTask.objects.get(pk=task.pk).links.get()
    assert (link.planting_id, link.event_kind) == (garden.planting.pk, "sowing")


def test_editing_a_task_drops_its_register_links_and_keeps_planting_links(client, user, garden):
    event = create_planting_event(
        actor=user, planting=garden.planting, kind="sowing", planned_date=date(2026, 5, 12)
    ).record
    task = services.create_task(
        actor=user,
        planned_date=date(2026, 5, 10),
        title="Synthetic task",
        links=(
            ("area", garden.area.pk),
            ("planting", garden.planting.pk, "sowing"),
            ("event", event.pk),
        ),
    ).task
    client.force_login(user)
    response = client.post(
        reverse("planner:task-edit", args=[task.pk]),
        task_payload(
            planned_date="2026-05-10",
            plantings=[f"planting-{garden.planting.pk}"],
            event_kind="sowing",
            expected_updated_at=task.updated_at.isoformat(),
        ),
    )
    assert response.status_code == 302
    # An edit keeps the highlighted landing on the task itself; only creation changed.
    assert response["Location"] == f"/calendar/2026/5/?item=task-{task.pk}"
    # The form no longer offers area or event links, so the save drops them; the
    # planting link the picker carried is kept.
    links = list(PlannedTask.objects.get(pk=task.pk).links.all())
    assert [(link.planting_id, link.event_kind) for link in links] == [
        (garden.planting.pk, "sowing")
    ]


def test_the_edit_form_warns_that_saving_drops_an_old_tasks_other_links(client, user, garden):
    """The drop is intended, but the reader is told about it when the form opens."""
    client.force_login(user)
    client.cookies["django_language"] = "en"
    planted = services.create_task(
        actor=user,
        planned_date=date(2026, 5, 10),
        title="Synthetic planted task",
        links=(("planting", garden.planting.pk, "sowing"),),
    ).task
    page = client.get(reverse("planner:task-edit", args=[planted.pk]))
    assert page.status_code == 200
    assert b"Saving this task drops" not in page.content

    legacy = services.create_task(
        actor=user,
        planned_date=date(2026, 5, 10),
        title="Synthetic legacy task",
        links=(("area", garden.area.pk),),
    ).task
    page = client.get(reverse("planner:task-edit", args=[legacy.pk]))
    assert page.status_code == 200
    assert (
        b"Saving this task drops its links to growing areas, crops, varieties and "
        b"planting events" in page.content
    )


def test_the_to_do_panel_lists_planned_work_with_a_tick(client, user, garden):
    event = create_planting_event(
        actor=user, planting=garden.planting, kind="sowing", planned_date=date(2026, 5, 12)
    ).record
    planned = services.create_task(
        actor=user,
        planned_date=date(2026, 5, 10),
        title="Synthetic planned work",
        links=(("planting", garden.planting.pk, "sowing"), ("event", event.pk)),
    ).task
    done = services.create_task(
        actor=user, planned_date=date(2026, 5, 11), title="Synthetic finished work"
    ).task
    services.complete_task(
        actor=user,
        pk=done.pk,
        completed_on=date(2026, 5, 11),
        expected_updated_at=done.updated_at,
    )
    client.force_login(user)
    client.cookies["django_language"] = "en"
    page = client.get(reverse("planner:month", args=[2026, 5]))
    # A collapsed summary on load, not an open list.
    assert '<details class="calendar-todo">' in page.text
    assert 'class="calendar-todo" open' not in page.text
    panel = todo_panel(page)
    assert "Synthetic planned work" in panel
    assert "Synthetic finished work" not in panel
    assert reverse("planner:task-complete", args=[planned.pk]) in panel
    assert 'name="expected_updated_at"' in panel
    # Several links are named one by one rather than collapsed into a count, and a
    # planting link names the event type a tick records on it.
    assert "Sowing · Synthetic batch" in panel
    assert "Sowing · May 12, 2026" in panel
    # The tick is final, and the panel says so beside its list.
    assert "A tick is final" in panel


def test_the_to_do_panel_ignores_filters_and_stays_out_of_the_way(client, user, garden):
    elsewhere = create_area(actor=user, name="Synthetic far bed").record
    planting = create_planting(actor=user, crop=garden.crop, start_year=2026, area=elsewhere).record
    task = services.create_task(
        actor=user,
        planned_date=date(2026, 5, 10),
        title="Synthetic filtered work",
        links=(("planting", planting.pk, "sowing"),),
    ).task
    client.force_login(user)
    page = client.get(f"{reverse('planner:month', args=[2026, 5])}?area={garden.area.pk}")
    assert task.title in todo_panel(page)
    # A row opens the panel from the list it was read on, and returns focus to that row.
    row = re.search(r'href="([^"]*from=todo[^"]*)"', todo_panel(page)).group(1)
    assert "from=todo" in row
    month = reverse("planner:month", args=[2026, 5])
    opened = client.get(f"{month}?area={garden.area.pk}&item=task-{task.pk}&from=todo")
    assert opened.context["panel"]["item"].task.pk == task.pk
    assert f'data-return-focus="calendar-todo-item-task-{task.pk}"' in opened.text
    assert 'class="calendar-todo" open' in opened.text


def test_a_tick_from_the_to_do_panel_writes_the_linked_record(client, user, garden):
    event = create_planting_event(
        actor=user, planting=garden.planting, kind="sowing", planned_date=date(2026, 5, 12)
    ).record
    task = services.create_task(
        actor=user,
        planned_date=date(2026, 5, 10),
        title="Synthetic ticked work",
        links=(("event", event.pk),),
    ).task
    client.force_login(user)
    client.cookies["django_language"] = "en"
    response = client.post(
        reverse("planner:task-complete", args=[task.pk]),
        {
            "submission_key": str(uuid4()),
            "expected_updated_at": task.updated_at.isoformat(),
            "completed_on": "2026-05-15",
        },
    )
    assert response.status_code == 302
    task.refresh_from_db()
    event.refresh_from_db()
    assert task.completed_on == date(2026, 5, 15)
    assert event.actual_date == date(2026, 5, 15)
    page = client.get(response.url)
    # The completed task leaves the planned list and the report names what was written.
    assert "Synthetic ticked work" not in todo_panel(page)
    assert "event dated" in page.text


def test_the_tick_reports_each_linked_record_it_wrote(client, user, garden):
    event = create_planting_event(
        actor=user, planting=garden.planting, kind="sowing", planned_date=date(2026, 5, 12)
    ).record
    task = services.create_task(
        actor=user,
        planned_date=date(2026, 5, 10),
        title="Synthetic ticked work",
        links=(("planting", garden.planting.pk, "transplant"), ("event", event.pk)),
    ).task
    client.force_login(user)
    client.cookies["django_language"] = "en"
    response = client.post(
        reverse("planner:task-complete", args=[task.pk]),
        {
            "submission_key": str(uuid4()),
            "expected_updated_at": task.updated_at.isoformat(),
            "completed_on": "2026-05-15",
        },
    )
    assert response.status_code == 302
    page = client.get(response.url)
    # The planting link records its chosen event; the event link is dated as before.
    assert "event recorded on" in page.text
    assert "event dated" in page.text


def test_copying_a_previous_year_task_maps_its_links_onto_the_picker(client, user, garden):
    recorded = create_planting_event(
        actor=user, planting=garden.planting, kind="sowing", actual_date=date(2025, 5, 4)
    ).record
    outstanding = create_planting_event(
        actor=user, planting=garden.planting, kind="transplant", planned_date=date(2025, 5, 6)
    ).record
    client.force_login(user)
    url = reverse("planner:task-new", args=[2026, 5])

    # A recorded event belongs to the year that recorded it, so the copy carries no link.
    task = services.create_task(
        actor=user,
        planned_date=date(2025, 5, 4),
        title="Synthetic copying",
        links=(("event", recorded.pk),),
    ).task
    page = client.get(url, {"from": f"task-{task.pk}"})
    assert page.status_code == 200
    assert not page.context["form"]["plantings"].value()

    # An outstanding event maps onto its planting with the event's kind.
    task = services.create_task(
        actor=user,
        planned_date=date(2025, 5, 4),
        title="Synthetic copying",
        links=(("event", outstanding.pk),),
    ).task
    page = client.get(url, {"from": f"task-{task.pk}"})
    assert page.context["form"]["plantings"].value() == [f"planting-{garden.planting.pk}"]
    assert page.context["form"].initial["event_kind"] == "transplant"

    # A planting link keeps its planting and its own kind.
    task = services.create_task(
        actor=user,
        planned_date=date(2025, 5, 4),
        title="Synthetic copying",
        links=(("planting", garden.planting.pk, "planting_out"),),
    ).task
    page = client.get(url, {"from": f"task-{task.pk}"})
    assert page.context["form"]["plantings"].value() == [f"planting-{garden.planting.pk}"]
    assert page.context["form"].initial["event_kind"] == "planting_out"


def test_copying_a_task_leaves_out_a_planting_whose_cycle_has_finished(client, user, garden):
    """A copy preselects only what the save would accept, so a finished cycle is left out."""
    finished = create_planting(
        actor=user, crop=garden.crop, start_year=2025, label="Synthetic finished batch"
    ).record
    task = services.create_task(
        actor=user,
        planned_date=date(2025, 5, 4),
        title="Synthetic copying",
        links=(("planting", finished.pk, "sowing"),),
    ).task
    cycle = PlantingCycle.objects.get(pk=finished.cycle_id)
    started = transition_cycle(
        actor=user,
        pk=cycle.pk,
        action="start",
        date=date(2025, 5, 1),
        expected_updated_at=cycle.updated_at,
    ).record
    transition_cycle(
        actor=user,
        pk=cycle.pk,
        action="complete",
        date=date(2025, 9, 30),
        expected_updated_at=started.updated_at,
    )
    client.force_login(user)
    page = client.get(reverse("planner:task-new", args=[2026, 5]), {"from": f"task-{task.pk}"})
    assert page.status_code == 200
    # Neither the picker value nor the event kind is carried over for a planting the
    # save would refuse, and the finished planting is not even offered as a choice.
    assert not page.context["form"]["plantings"].value()
    assert page.context["form"].initial["event_kind"] == ""
    assert f'value="planting-{finished.pk}"' not in page.content.decode()


def test_a_tick_that_stops_partway_is_finished_with_the_day_it_began(
    client, user, garden, monkeypatch
):
    event = create_planting_event(
        actor=user, planting=garden.planting, kind="sowing", planned_date=date(2026, 5, 12)
    ).record
    task = services.create_task(
        actor=user,
        planned_date=date(2026, 5, 10),
        title="Synthetic interrupted work",
        links=(("event", event.pk),),
    ).task
    real_tick = services.tick_task
    attempts = []

    def stops_once(**kwargs):
        attempts.append(kwargs)
        if len(attempts) == 1:
            raise OperationalError("synthetic interruption")
        return real_tick(**kwargs)

    monkeypatch.setattr(services, "tick_task", stops_once)
    client.force_login(user)
    client.cookies["django_language"] = "en"
    key = uuid4()
    response = client.post(
        reverse("planner:task-complete", args=[task.pk]),
        {
            "submission_key": str(key),
            "expected_updated_at": task.updated_at.isoformat(),
            "completed_on": "2026-05-12",
        },
    )
    # The panel offers the same submission again, with the day it was given rather than today.
    assert response.status_code == 302
    assert response.url.startswith(
        reverse("planner:month", args=[2026, 5]) + f"?item=task-{task.pk}&retry="
    )
    carried = parse_qs(urlparse(response.url).query)
    assert carried["retry"] == [str(key)]
    assert carried["retry_task"] == [str(task.pk)]
    assert carried["retry_version"] == [task.updated_at.isoformat()]
    assert carried["retry_date"] == ["2026-05-12"]
    page = client.get(response.url)
    retry_form = page.context["retry_form"]
    assert retry_form is not None
    assert retry_form["completed_on"].value() == date(2026, 5, 12)
    assert str(retry_form["submission_key"].value()) == str(key)
    # The day is carried in the form the panel renders, not only in the form object.
    assert 'name="completed_on" value="2026-05-12"' in page.text
    assert "Finish this tick" in page.text
    # The offer belongs to the task that stopped: no calendar link carries it onward.
    assert "retry=" not in page.context["panel"]["close_url"]
    rows = re.findall(r'class="calendar-item-title"[^>]*href="([^"]+)"', page.text)
    assert rows
    assert not [link for link in rows if "retry=" in link]
    other = services.create_task(
        actor=user, planned_date=date(2026, 5, 11), title="Synthetic other work"
    ).task
    elsewhere = client.get(response.url.replace(f"item=task-{task.pk}", f"item=task-{other.pk}"))
    assert elsewhere.context["retry_form"] is None
    assert "Finish this tick" not in elsewhere.text
    assert "Mark done" in elsewhere.text
    finished = client.post(
        reverse("planner:task-complete", args=[task.pk]),
        {
            "submission_key": str(retry_form["submission_key"].value()),
            "expected_updated_at": retry_form["expected_updated_at"].value(),
            "completed_on": retry_form["completed_on"].value(),
        },
    )
    assert finished.status_code == 302
    task.refresh_from_db()
    event.refresh_from_db()
    # The link the interrupted tick never reached is written with the day the tick began with.
    assert task.completed_on == date(2026, 5, 12)
    assert event.actual_date == date(2026, 5, 12)


def test_a_tick_whose_linked_event_was_edited_is_offered_again(client, user, garden, monkeypatch):
    """A link that fails its own version check leaves the tick unfinished, not claimed.

    The panel must offer the same submission rather than report the task as already done,
    and finishing it writes the day the tick began with.
    """
    event = create_planting_event(
        actor=user, planting=garden.planting, kind="sowing", planned_date=date(2026, 5, 12)
    ).record
    task = services.create_task(
        actor=user,
        planned_date=date(2026, 5, 10),
        title="Synthetic edited event",
        links=(("event", event.pk),),
    ).task
    original = services._tick_link

    def edit_the_note_first(**kwargs):
        stored = PlantingEvent.objects.get(pk=event.pk)
        edit_planting_event(
            actor=user,
            pk=event.pk,
            planting=garden.planting.pk,
            kind=stored.kind,
            planned_date=stored.planned_date,
            note="Edited meanwhile",
            expected_updated_at=stored.updated_at,
        )
        monkeypatch.setattr(services, "_tick_link", original)
        return original(**kwargs)

    monkeypatch.setattr(services, "_tick_link", edit_the_note_first)
    client.force_login(user)
    client.cookies["django_language"] = "en"
    key = uuid4()
    submission = {
        "submission_key": str(key),
        "expected_updated_at": task.updated_at.isoformat(),
        # A day in another month than the plan: a completed task is shown in the month it
        # was completed in, so the offer has to open that month to find the task at all.
        "completed_on": "2026-06-03",
    }
    response = client.post(reverse("planner:task-complete", args=[task.pk]), submission)
    assert response.status_code == 302
    assert response.url.startswith(
        reverse("planner:month", args=[2026, 6]) + f"?item=task-{task.pk}&retry="
    )
    carried = parse_qs(urlparse(response.url).query)
    assert carried["retry"] == [str(key)]
    assert carried["retry_version"] == [task.updated_at.isoformat()]
    assert carried["retry_date"] == ["2026-06-03"]
    page = client.get(response.url)
    assert page.status_code == 200
    assert page.context["retry_form"] is not None
    assert "Finish this tick" in page.text
    finished = client.post(reverse("planner:task-complete", args=[task.pk]), submission)
    assert finished.status_code == 302
    event.refresh_from_db()
    # The note the reader saved survives, and the day reaches the event once.
    assert (event.actual_date, event.note) == (date(2026, 6, 3), "Edited meanwhile")
    assert PlannedTask.objects.get(pk=task.pk).completed_on == date(2026, 6, 3)


# --- Repeats and planting-start tasks over HTTP ---


def next_month_day(today):
    """The first day of the month after ``today``'s."""
    return (today.replace(day=1) + timedelta(days=32)).replace(day=1)


def test_a_repeating_task_save_creates_the_series_and_its_occurrences(client, user):
    client.force_login(user)
    client.cookies["django_language"] = "en"
    response = client.post(
        reverse("planner:task-new", args=[2026, 5]),
        task_payload(planned_date="2026-05-12", repeat_unit="weeks", repeat_interval="2"),
    )
    assert response.status_code == 302
    # A new repeat returns to the month of its anchor date.
    assert response["Location"] == "/calendar/2026/5/"
    series = TaskSeries.objects.get()
    assert (series.start_date, series.interval, series.unit) == (date(2026, 5, 12), 2, "weeks")
    occurrences = [
        task.planned_date
        for task in PlannedTask.objects.filter(series=series).order_by("planned_date")
    ]
    # The anchor month always holds the first two occurrences, whatever today is.
    assert [day for day in occurrences if (day.year, day.month) == (2026, 5)] == [
        date(2026, 5, 12),
        date(2026, 5, 26),
    ]
    # Generation ran through the horizon: the end of the month of the later of start and today.
    today = timezone.localdate()
    anchor = max(series.start_date, today)
    horizon = month_bounds(anchor.year, anchor.month)[1]
    assert occurrences == services.occurrence_dates(series, horizon)
    page = client.get(response["Location"])
    assert page.status_code == 200
    assert "Repeat saved." in page.text


def test_a_retried_repeat_save_returns_the_same_series(client, user):
    client.force_login(user)
    client.cookies["django_language"] = "en"
    url = reverse("planner:task-new", args=[2026, 5])
    payload = task_payload(planned_date="2026-05-12", repeat_unit="weeks", repeat_interval="2")
    first = client.post(url, payload)
    assert first.status_code == 302
    # The same submission again, this time over HTMX: the receipt replays, not a second series.
    replay = client.post(url, payload, HTTP_HX_REQUEST="true")
    assert replay.status_code == 204
    assert replay["HX-Redirect"] == "/calendar/2026/5/"
    assert replay["X-Growbook-Saved-Key"] == payload["submission_key"]
    assert TaskSeries.objects.count() == 1
    page = client.get(replay["HX-Redirect"])
    assert "Repeat already saved." in page.text


def test_a_task_with_a_planting_start_spec_is_created_from_the_form(client, user, garden):
    variety = create_variety(actor=user, crop=garden.crop, name="Synthetic variety").record
    client.force_login(user)
    response = client.post(
        reverse("planner:task-new", args=[2026, 5]),
        task_payload(
            when_ticked="planting",
            start_crop=str(garden.crop.pk),
            start_variety=str(variety.pk),
            start_area=str(garden.area.pk),
            start_label="Synthetic succession",
        ),
    )
    assert response.status_code == 302
    task = PlannedTask.objects.get()
    spec = TaskPlantingStart.objects.get(task_id=task.pk)
    assert (spec.crop_id, spec.variety_id, spec.area_id, spec.label) == (
        garden.crop.pk,
        variety.pk,
        garden.area.pk,
        "Synthetic succession",
    )
    assert not task.links.exists()


def test_parent_areas_are_not_offered_or_accepted_for_planting_starts(client, user, garden):
    parent = create_area(actor=user, name="Synthetic parent").record
    child = create_area(actor=user, name="Synthetic child", parent=parent).record
    client.force_login(user)
    client.cookies["django_language"] = "en"
    url = reverse("planner:task-new", args=[2026, 5])

    page = client.get(url)
    choice_ids = {
        int(str(value))
        for value, _label in page.context["form"].fields["start_area"].choices
        if value
    }
    assert parent.pk not in choice_ids
    assert child.pk in choice_ids
    assert garden.area.pk in choice_ids

    response = client.post(
        url,
        task_payload(
            when_ticked="planting",
            start_crop=str(garden.crop.pk),
            start_area=str(parent.pk),
        ),
    )
    assert response.status_code == 422
    assert b"without child areas" in response.content
    assert not PlannedTask.objects.exists()


def test_ticking_a_planting_start_task_starts_the_planting_and_names_it(client, user, garden):
    client.force_login(user)
    client.cookies["django_language"] = "en"
    created = client.post(
        reverse("planner:task-new", args=[2026, 5]),
        task_payload(
            when_ticked="planting",
            start_crop=str(garden.crop.pk),
            start_label="Synthetic succession",
        ),
    )
    assert created.status_code == 302
    task = PlannedTask.objects.get()
    response = client.post(
        reverse("planner:task-complete", args=[task.pk]),
        {
            "submission_key": str(uuid4()),
            "expected_updated_at": task.updated_at.isoformat(),
            "completed_on": "2026-05-15",
        },
    )
    assert response.status_code == 302
    task.refresh_from_db()
    assert task.completed_on == date(2026, 5, 15)
    planting = task.started_planting
    assert planting is not None
    assert planting.label == "Synthetic succession"
    cycle = PlantingCycle.objects.get(pk=planting.cycle_id)
    assert (cycle.status, cycle.started_on) == (PlantingCycle.Status.ONGOING, date(2026, 5, 15))
    # The tick's report names the planting it started.
    page = client.get(response.url)
    assert "Task done." in page.text
    assert "planting started on May 15, 2026" in page.text
    assert "Synthetic succession" in page.text
    # The opened panel links the started planting for traceability.
    panel = client.get(reverse("planner:month", args=[2026, 5]) + f"?item=task-{task.pk}")
    assert panel.status_code == 200
    assert "Started planting" in panel.text
    assert planting.get_absolute_url() in panel.text
    assert "Synthetic succession" in panel.text


def test_a_task_form_refuses_links_and_a_planting_start_together(client, user, garden):
    client.force_login(user)
    client.cookies["django_language"] = "en"
    response = client.post(
        reverse("planner:task-new", args=[2026, 5]),
        task_payload(
            plantings=[f"planting-{garden.planting.pk}"],
            event_kind="sowing",
            when_ticked="planting",
            start_crop=str(garden.crop.pk),
        ),
    )
    assert response.status_code == 422
    assert b"Choose linked plantings or a planting to start, not both." in response.content
    assert not PlannedTask.objects.exists()


def test_a_repeat_with_an_end_date_and_an_end_count_is_refused(client, user):
    client.force_login(user)
    client.cookies["django_language"] = "en"
    response = client.post(
        reverse("planner:task-new", args=[2026, 5]),
        task_payload(
            repeat_unit="weeks",
            repeat_interval="1",
            repeat_end_date="2026-06-30",
            repeat_end_count="3",
        ),
    )
    assert response.status_code == 422
    assert b"Set an end date or an end count, not both." in response.content
    assert not TaskSeries.objects.exists()
    assert not PlannedTask.objects.exists()


def test_a_one_off_task_cannot_grow_a_repeat_on_edit(client, user):
    task = services.create_task(
        actor=user, planned_date=date(2026, 5, 10), title="Synthetic task"
    ).task
    client.force_login(user)
    client.cookies["django_language"] = "en"
    response = client.post(
        reverse("planner:task-edit", args=[task.pk]),
        task_payload(
            planned_date="2026-05-10",
            repeat_unit="weeks",
            repeat_interval="2",
            expected_updated_at=task.updated_at.isoformat(),
        ),
    )
    assert response.status_code == 422
    assert b"A repeat is set when the task is created." in response.content
    task.refresh_from_db()
    assert task.title == "Synthetic task"
    assert not TaskSeries.objects.exists()


def test_a_planting_start_without_a_crop_is_refused(client, user):
    client.force_login(user)
    client.cookies["django_language"] = "en"
    response = client.post(
        reverse("planner:task-new", args=[2026, 5]),
        task_payload(when_ticked="planting"),
    )
    assert response.status_code == 422
    assert b"Choose a crop for the planting to start." in response.content
    assert not PlannedTask.objects.exists()


def test_the_edit_form_of_an_occurrence_is_prefilled_from_its_series(client, user):
    today = timezone.localdate()
    series = services.create_series(
        actor=user,
        start_date=today - timedelta(days=21),
        title="Synthetic repeat",
        interval=2,
        unit=TaskSeries.Unit.WEEKS,
        today=today,
    ).record
    occurrence = PlannedTask.objects.filter(series=series).order_by("planned_date").first()
    client.force_login(user)
    page = client.get(reverse("planner:task-edit", args=[occurrence.pk]))
    assert page.status_code == 200
    content = page.content.decode()
    assert 'name="repeat_unit"' in content
    assert '<option value="weeks" selected>' in content
    assert 'name="repeat_interval"' in content
    # The form edits the whole repeat: its fields and version token are the series' own.
    form = page.context["form"]
    assert form.initial["repeat_unit"] == "weeks"
    assert form.initial["repeat_interval"] == 2
    assert form.initial["planned_date"] == series.start_date
    assert form.initial["title"] == "Synthetic repeat"
    assert form.initial["expected_updated_at"] == series.updated_at


def test_editing_an_occurrence_rewrites_its_repeat_and_rejects_a_stale_version(client, user):
    today = timezone.localdate()
    start = today - timedelta(days=21)
    series = services.create_series(
        actor=user,
        start_date=start,
        title="Synthetic repeat",
        interval=1,
        unit=TaskSeries.Unit.WEEKS,
        today=today,
    ).record
    # Occurrences beyond the creation horizon exist too, so future rows are guaranteed.
    following = next_month_day(today)
    services.ensure_occurrences(
        actor=user, series=series, through_date=month_bounds(following.year, following.month)[1]
    )
    done = PlannedTask.objects.get(series=series, planned_date=today)
    services.complete_task(
        actor=user, pk=done.pk, completed_on=today, expected_updated_at=done.updated_at
    )
    occurrences = list(PlannedTask.objects.filter(series=series).order_by("planned_date"))
    opened = next(task for task in occurrences if task.planned_date > today)
    series.refresh_from_db()
    version = series.updated_at
    client.force_login(user)
    url = reverse("planner:task-edit", args=[opened.pk])
    payload = {
        "submission_key": str(uuid4()),
        "planned_date": series.start_date.isoformat(),
        "title": "Synthetic reworded repeat",
        "note": "",
        "repeat_unit": "weeks",
        "repeat_interval": "1",
        "when_ticked": "events",
        "expected_updated_at": version.isoformat(),
    }
    response = client.post(url, payload)
    assert response.status_code == 302
    assert response["Location"] == reverse(
        "planner:month", args=[opened.planned_date.year, opened.planned_date.month]
    )
    # A content edit rewrites the future uncompleted occurrences in place; the past
    # occurrences and the finished one keep their snapshots.
    for task in PlannedTask.objects.filter(series=series):
        expected = "Synthetic reworded repeat" if task.planned_date > today else "Synthetic repeat"
        assert task.title == expected
    done.refresh_from_db()
    assert done.completed_on == today
    # The same form sent with the version it was rendered from before the edit conflicts.
    stale = client.post(
        url,
        {
            **payload,
            "submission_key": str(uuid4()),
            "title": "Synthetic stale edit",
            "expected_updated_at": version.isoformat(),
        },
    )
    assert stale.status_code == 409
    series.refresh_from_db()
    assert series.title == "Synthetic reworded repeat"


def test_the_edit_form_prefills_a_tasks_planting_start_spec(client, user, garden):
    variety = create_variety(actor=user, crop=garden.crop, name="Synthetic variety").record
    task = services.create_task(
        actor=user,
        planned_date=date(2026, 5, 10),
        title="Synthetic task",
        crop=garden.crop,
        variety=variety,
        area=garden.area,
        label="Synthetic one-off batch",
    ).task
    client.force_login(user)
    page = client.get(reverse("planner:task-edit", args=[task.pk]))
    assert page.status_code == 200
    content = page.content.decode()
    assert '<option value="planting" selected>' in content
    assert f'<option value="{garden.crop.pk}" selected>' in content
    assert 'value="Synthetic one-off batch"' in content
    form = page.context["form"]
    assert form.initial["when_ticked"] == "planting"
    assert form.initial["start_crop"] == garden.crop.pk
    assert form.initial["start_variety"] == variety.pk
    assert form.initial["start_area"] == garden.area.pk
    assert form.initial["start_label"] == "Synthetic one-off batch"


def test_editing_a_spec_task_keeps_or_clears_its_spec(client, user, garden):
    variety = create_variety(actor=user, crop=garden.crop, name="Synthetic variety").record
    task = services.create_task(
        actor=user,
        planned_date=date(2026, 5, 10),
        title="Synthetic task",
        crop=garden.crop,
        variety=variety,
        area=garden.area,
        label="Synthetic one-off batch",
    ).task
    client.force_login(user)
    url = reverse("planner:task-edit", args=[task.pk])
    # An unrelated edit that returns the same spec values keeps the spec row.
    kept = client.post(
        url,
        {
            "submission_key": str(uuid4()),
            "planned_date": "2026-05-10",
            "title": "Synthetic reworded task",
            "note": "",
            "when_ticked": "planting",
            "start_crop": str(garden.crop.pk),
            "start_variety": str(variety.pk),
            "start_area": str(garden.area.pk),
            "start_label": "Synthetic one-off batch",
            "expected_updated_at": task.updated_at.isoformat(),
        },
    )
    assert kept.status_code == 302
    task.refresh_from_db()
    assert task.title == "Synthetic reworded task"
    spec = TaskPlantingStart.objects.get(task_id=task.pk)
    assert (spec.crop_id, spec.variety_id, spec.area_id, spec.label) == (
        garden.crop.pk,
        variety.pk,
        garden.area.pk,
        "Synthetic one-off batch",
    )
    assert TaskPlantingStart.objects.count() == 1
    # Switching the mode to events with empty start fields clears the spec row.
    cleared = client.post(
        url,
        {
            "submission_key": str(uuid4()),
            "planned_date": "2026-05-10",
            "title": "Synthetic reworded task",
            "note": "",
            "when_ticked": "events",
            "expected_updated_at": task.updated_at.isoformat(),
        },
    )
    assert cleared.status_code == 302
    assert not TaskPlantingStart.objects.filter(task_id=task.pk).exists()


def test_a_month_view_generates_its_occurrences_on_read(client, user):
    today = timezone.localdate()
    anchor = today.replace(day=1)
    series = services.create_series(
        actor=user,
        start_date=anchor,
        title="Synthetic read repeat",
        interval=1,
        unit=TaskSeries.Unit.WEEKS,
        today=today,
    ).record
    following = next_month_day(today)
    following_last = month_bounds(following.year, following.month)[1]
    # Creation generated through this month only; the next month has no rows yet.
    assert not PlannedTask.objects.filter(series=series, planned_date__gte=following).exists()
    client.force_login(user)
    # A month before the anchor generates nothing: the series has not started there.
    previous = anchor - timedelta(days=1)
    before = client.get(reverse("planner:month", args=[previous.year, previous.month]))
    assert before.status_code == 200
    assert not PlannedTask.objects.filter(series=series, planned_date__lt=anchor).exists()
    # Viewing the next month generates exactly its own missing occurrences.
    response = client.get(reverse("planner:month", args=[following.year, following.month]))
    assert response.status_code == 200
    generated = [
        task.planned_date
        for task in PlannedTask.objects.filter(series=series, planned_date__gte=following).order_by(
            "planned_date"
        )
    ]
    assert generated
    assert all(following <= day <= following_last for day in generated)
    assert "Synthetic read repeat" in response.text


def test_a_locked_database_on_a_month_read_offers_a_retry(client, user, monkeypatch):
    def locked(**kwargs):
        raise OperationalError("synthetic locked database")

    monkeypatch.setattr(services, "ensure_month_occurrences", locked)
    client.force_login(user)
    client.cookies["django_language"] = "en"
    response = client.get(reverse("planner:month", args=[2026, 5]))
    assert response.status_code == 503
    assert b"The calendar could not be loaded." in response.content
    assert b"Reload the calendar" in response.content
    assert b'href="/calendar/2026/5/"' in response.content


def test_deleting_an_occurrence_deletes_its_whole_repeat(client, user):
    today = timezone.localdate()
    start = today - timedelta(days=14)
    series = services.create_series(
        actor=user,
        start_date=start,
        title="Synthetic repeat",
        interval=1,
        unit=TaskSeries.Unit.WEEKS,
        today=today,
    ).record
    following = next_month_day(today)
    services.ensure_occurrences(
        actor=user, series=series, through_date=month_bounds(following.year, following.month)[1]
    )
    done = PlannedTask.objects.get(series=series, planned_date=today)
    services.complete_task(
        actor=user, pk=done.pk, completed_on=today, expected_updated_at=done.updated_at
    )
    occurrences = list(PlannedTask.objects.filter(series=series).order_by("planned_date"))
    opened = next(task for task in occurrences if task.planned_date > today)
    series.refresh_from_db()
    client.force_login(user)
    client.cookies["django_language"] = "en"
    url = reverse("planner:task-delete", args=[opened.pk])
    page = client.get(url)
    assert page.status_code == 200
    assert (
        b"This task is part of a repeat. Deleting removes the repeat and its future "
        b"unfinished tasks. Past and finished tasks are kept." in page.content
    )
    response = client.post(
        url, {"expected_updated_at": series.updated_at.isoformat(), "confirm": "on"}
    )
    assert response.status_code == 302
    assert response["Location"] == reverse(
        "planner:month", args=[opened.planned_date.year, opened.planned_date.month]
    )
    assert "Repeat deleted." in client.get(response["Location"]).text
    assert not TaskSeries.objects.filter(pk=series.pk).exists()
    # Future unfinished occurrences are gone; past and finished ones stay as one-offs.
    survivors = list(
        PlannedTask.objects.filter(pk__in=[task.pk for task in occurrences]).order_by(
            "planned_date"
        )
    )
    assert [task.planned_date for task in survivors] == [
        start,
        start + timedelta(days=7),
        today,
    ]
    for task in survivors:
        assert task.series_id is None
    assert survivors[-1].completed_on == today


def test_the_panel_names_the_repeat_an_occurrence_belongs_to(client, user):
    today = timezone.localdate()
    series = services.create_series(
        actor=user,
        start_date=today - timedelta(days=14),
        title="Synthetic repeat",
        interval=2,
        unit=TaskSeries.Unit.WEEKS,
        today=today,
    ).record
    occurrence = PlannedTask.objects.filter(series=series).order_by("planned_date").first()
    client.force_login(user)
    client.cookies["django_language"] = "en"
    page = client.get(
        reverse("planner:month", args=[occurrence.planned_date.year, occurrence.planned_date.month])
        + f"?item=task-{occurrence.pk}"
    )
    assert page.status_code == 200
    assert "Repeats every 2 weeks" in page.text
