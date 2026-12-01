"""Calendar task writes over HTTP: forms, receipts and permissions."""

import re
from datetime import date
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import pytest
from django.db import OperationalError
from django.urls import reverse
from django.utils import timezone

from core import receipts
from diary.services import create_entry
from garden.models import PlantingEvent
from garden.services import (
    create_area,
    create_crop,
    create_planting,
    create_planting_event,
    create_variety,
    edit_planting_event,
)
from planner import services
from planner.models import PlannedTask
from planner.queries import month_items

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


def test_a_new_task_is_created_and_opened_in_its_month(client, user):
    client.force_login(user)
    url = reverse("planner:task-new", args=[2026, 5])
    response = client.post(url, task_payload())
    task = PlannedTask.objects.get()
    assert response.status_code == 302
    assert response["Location"] == f"/calendar/2026/5/?item=task-{task.pk}"
    page = client.get(response["Location"])
    assert page.status_code == 200
    assert b"Synthetic task" in page.content


def test_a_retried_new_task_returns_the_same_task(client, user):
    client.force_login(user)
    url = reverse("planner:task-new", args=[2026, 5])
    payload = task_payload()
    first = client.post(url, payload)
    second = client.post(url, payload)
    assert first.status_code == second.status_code == 302
    assert first["Location"] == second["Location"]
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
        assert response["HX-Redirect"] == f"/calendar/2026/5/?item=task-{task.pk}"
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


@pytest.mark.parametrize("kind", ["area", "crop", "variety", "planting"])
def test_copying_an_observations_single_link_keeps_the_task_in_its_filter(
    client, user, garden, kind
):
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
    url = reverse("planner:task-new", args=[2026, 5])
    page = client.get(url, {"from": f"entry-{entry.pk}"})
    assert page.status_code == 200
    form = page.context["form"]
    assert form["link"].value() == [f"{kind}-{target.pk}"]
    assert form.initial["planned_date"] == date(2026, 5, 4)
    response = client.post(
        url,
        task_payload(
            planned_date="2026-05-04",
            title=form["title"].value(),
            note=form["note"].value(),
            link=form["link"].value(),
        ),
    )
    assert response.status_code == 302
    task = PlannedTask.objects.get()
    assert getattr(task.links.get(), f"{kind}_id") == target.pk
    assert [item.task.pk for item in month_items(2026, 5, **{kind: target})] == [task.pk]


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
    assert not page.context["form"]["link"].value()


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


def test_the_edit_form_preselects_the_current_link(client, user, garden):
    task = services.create_task(
        actor=user,
        planned_date=date(2026, 5, 10),
        title="Synthetic task",
        links=(garden.planting,),
    ).task
    client.force_login(user)
    page = client.get(reverse("planner:task-edit", args=[task.pk]))
    assert page.status_code == 200
    assert f'value="planting-{garden.planting.pk}" selected'.encode() in page.content


def test_a_retry_survives_archiving_the_linked_record(client, user, garden):
    from garden.services import archive_area

    client.force_login(user)
    payload = {
        "submission_key": str(uuid4()),
        "planned_date": "2026-05-12",
        "title": "Synthetic task",
        "note": "",
        "link": f"area-{garden.area.pk}",
    }
    url = reverse("planner:task-new", args=[2026, 5])
    first = client.post(url, payload)
    assert first.status_code == 302
    archive_area(actor=user, pk=garden.area.pk)
    retry = client.post(url, payload)
    assert retry.status_code == 302
    assert retry["Location"] == first["Location"]
    assert PlannedTask.objects.count() == 1
    assert PlannedTask.objects.get().links.get().area_id == garden.area.pk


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
        task_payload(link="area-²"),
    )
    assert response.status_code == 422
    assert PlannedTask.objects.count() == 0


def todo_panel(response):
    """The side-column to-do list, which must be the only thing open in its details."""
    pattern = r'<details class="calendar-todo">(.*?)</details>'
    return re.search(pattern, response.text, re.S).group(1)


def test_a_task_saves_several_links_from_one_submit(client, user, garden):
    event = create_planting_event(
        actor=user, planting=garden.planting, kind="sowing", planned_date=date(2026, 5, 12)
    ).record
    client.force_login(user)
    response = client.post(
        reverse("planner:task-new", args=[2026, 5]),
        task_payload(
            link=[
                f"area-{garden.area.pk}",
                f"planting-{garden.planting.pk}",
                f"event-{event.pk}",
            ]
        ),
    )
    assert response.status_code == 302
    task = PlannedTask.objects.get()
    assert task.links.count() == 3
    assert set(task.links.values_list("event_id", flat=True)) == {None, event.pk}


def test_the_task_form_offers_an_outstanding_event_and_keeps_a_dated_one_selectable(
    client, user, garden
):
    outstanding = create_planting_event(
        actor=user, planting=garden.planting, kind="sowing", planned_date=date(2026, 5, 12)
    ).record
    dated = create_planting_event(
        actor=user, planting=garden.planting, kind="harvest_start", actual_date=date(2026, 5, 3)
    ).record
    task = services.create_task(
        actor=user,
        planned_date=date(2026, 5, 10),
        title="Synthetic task",
        links=(("event", dated.pk),),
    ).task
    client.force_login(user)
    new = client.get(reverse("planner:task-new", args=[2026, 5]))
    assert f'value="event-{outstanding.pk}"' in new.content.decode()
    assert f'value="event-{dated.pk}"' not in new.content.decode()
    # The task's own dated link stays in the picker, so saving the form keeps it.
    edit = client.get(reverse("planner:task-edit", args=[task.pk]))
    assert f'value="event-{dated.pk}" selected' in edit.content.decode()


def test_the_to_do_panel_lists_planned_work_with_a_tick(client, user, garden):
    event = create_planting_event(
        actor=user, planting=garden.planting, kind="sowing", planned_date=date(2026, 5, 12)
    ).record
    planned = services.create_task(
        actor=user,
        planned_date=date(2026, 5, 10),
        title="Synthetic planned work",
        links=(("planting", garden.planting.pk), ("event", event.pk)),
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
    # Several links are named one by one rather than collapsed into a count.
    assert "Synthetic batch" in panel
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
        links=(("planting", planting.pk),),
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


def test_the_tick_reports_a_link_that_was_left_alone(client, user, garden):
    event = create_planting_event(
        actor=user, planting=garden.planting, kind="sowing", planned_date=date(2026, 5, 12)
    ).record
    task = services.create_task(
        actor=user,
        planned_date=date(2026, 5, 10),
        title="Synthetic ticked work",
        links=(("planting", garden.planting.pk), ("event", event.pk)),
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
    assert "cycle started on" in page.text
    assert "left as it is" in page.text


def test_copying_a_previous_year_task_keeps_only_an_outstanding_event(client, user, garden):
    recorded = create_planting_event(
        actor=user, planting=garden.planting, kind="sowing", actual_date=date(2025, 5, 4)
    ).record
    outstanding = create_planting_event(
        actor=user, planting=garden.planting, kind="transplant", planned_date=date(2025, 5, 6)
    ).record
    client.force_login(user)
    for event, expected in ((recorded, []), (outstanding, [f"event-{outstanding.pk}"])):
        task = services.create_task(
            actor=user,
            planned_date=date(2025, 5, 4),
            title="Synthetic copying",
            links=(("event", event.pk),),
        ).task
        page = client.get(reverse("planner:task-new", args=[2026, 5]), {"from": f"task-{task.pk}"})
        assert page.status_code == 200
        # A recorded event belongs to the year that recorded it; an outstanding one is still
        # the work the copy is for.
        assert (page.context["form"]["link"].value() or []) == expected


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
