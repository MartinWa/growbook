from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.urls import reverse

from core.media import private_path
from diary.actions import PlantingEventAction
from diary.models import DiaryEditSubmission, DiaryEntry, DiarySubmission
from diary.services import create_entry, update_entry, update_entry_photo
from garden.models import PlantingEvent
from garden.services import (
    create_area,
    create_crop,
    create_planting,
    create_variety,
    edit_planting_event,
    edit_register_photo,
)

pytestmark = pytest.mark.django_db(transaction=True)


def make_entry(user, *, body="Synthetic observation", uploads=(), links=()):
    record = create_entry(
        author=user,
        date=date(2026, 5, 9),
        body=body,
        uploads=uploads,
        submission_key=uuid4(),
    ).entry
    if links:
        record = update_entry(
            actor=user,
            pk=record.pk,
            date=record.date,
            body=record.body,
            links=links,
            expected_updated_at=record.updated_at,
        )
    return record


@pytest.fixture
def garden_records(user):
    crop = create_crop(actor=user, name="Synthetic tomato").record
    variety = create_variety(actor=user, crop=crop, name="Synthetic Ferline").record
    parent = create_area(actor=user, name="Synthetic greenhouse").record
    child = create_area(actor=user, name="Synthetic bed", parent=parent).record
    planting = create_planting(
        actor=user,
        crop=crop,
        start_year=2026,
        variety=variety,
        area=child,
        label="Synthetic batch",
    ).record
    return SimpleNamespace(
        crop=crop, variety=variety, parent=parent, child=child, planting=planting
    )


def edit_data(record, **overrides):
    data = {
        "submission_key": str(uuid4()),
        "expected_updated_at": record.updated_at.isoformat(),
        "date": record.date.isoformat(),
        "title": record.title,
        "body": record.body,
    }
    data.update(overrides)
    return data


def test_author_can_open_edit_and_other_member_cannot(client, user, other_user):
    record = make_entry(user)
    client.force_login(user)
    client.cookies["django_language"] = "en"
    response = client.get(reverse("diary:list"))
    assert f'href="{reverse("diary:edit", args=[record.pk])}">Edit' in response.text
    response = client.get(reverse("diary:edit", args=[record.pk]))
    assert response.status_code == 200
    assert reverse("diary:edit", args=[record.pk]) in response.text
    client.cookies["django_language"] = "en"
    detail = client.get(record.get_absolute_url())
    assert "Add garden links" not in detail.text
    assert f'href="{reverse("diary:edit", args=[record.pk])}">Edit' in detail.text
    client.force_login(other_user)
    response = client.get(reverse("diary:list"))
    assert f'href="{reverse("diary:edit", args=[record.pk])}"' not in response.text
    response = client.get(reverse("diary:edit", args=[record.pk]))
    assert response.status_code == 403
    response = client.get(reverse("diary:delete", args=[record.pk]))
    assert response.status_code == 403


def test_staff_administrator_can_open_edit(client, user, staff_user):
    record = make_entry(user)
    client.force_login(staff_user)
    assert client.get(reverse("diary:edit", args=[record.pk])).status_code == 200
    assert client.get(reverse("diary:delete", args=[record.pk])).status_code == 200


def test_edit_post_updates_title_note_and_links(client, user, garden_records):
    record = make_entry(user)
    client.force_login(user)
    response = client.post(
        reverse("diary:edit", args=[record.pk]),
        edit_data(
            record,
            title="Edited title",
            body="Edited note",
            date="2026-06-01",
            link_areas=[garden_records.parent.pk],
            link_crops=[garden_records.crop.pk],
            link_varieties=[garden_records.variety.pk],
            link_plantings=[garden_records.planting.pk],
        ),
    )
    assert response.status_code == 302
    assert response.url == record.get_absolute_url()
    record.refresh_from_db()
    assert (record.title, record.body, record.date) == (
        "Edited title",
        "Edited note",
        date(2026, 6, 1),
    )
    assert record.links.count() == 4


def test_capture_post_links_several_plantings_in_one_save(client, user, garden_records):
    second = create_planting(
        actor=user, crop=garden_records.crop, start_year=2026, label="Synthetic second"
    ).record
    third = create_planting(
        actor=user, crop=garden_records.crop, start_year=2026, label="Synthetic third"
    ).record
    client.force_login(user)
    response = client.post(
        reverse("diary:capture"),
        {
            "submission_key": str(uuid4()),
            "date": "2026-05-09",
            "body": "Synthetic observation",
            "link_plantings": [garden_records.planting.pk, second.pk, third.pk],
        },
    )
    assert response.status_code == 302
    entry = DiaryEntry.objects.get()
    assert response.url == entry.get_absolute_url()
    assert set(entry.links.values_list("planting_id", flat=True)) == {
        garden_records.planting.pk,
        second.pk,
        third.pk,
    }


def test_edit_post_htmx_redirects_without_rendering_the_form(client, user):
    record = make_entry(user)
    client.force_login(user)
    response = client.post(
        reverse("diary:edit", args=[record.pk]),
        edit_data(record, body="HTMX edit"),
        HTTP_HX_REQUEST="true",
    )
    assert response.status_code == 204
    assert response["HX-Redirect"] == record.get_absolute_url()


@pytest.mark.parametrize("editing", [False, True])
@pytest.mark.parametrize("htmx", [False, True])
def test_apple_hdr_library_upload_succeeds_in_capture_and_edit(
    client, user, apple_hdr_upload, editing, htmx
):
    client.force_login(user)
    upload = apple_hdr_upload()
    original_bytes = upload.read()
    upload.seek(0)
    if editing:
        record = make_entry(user)
        path = reverse("diary:edit", args=[record.pk])
        data = edit_data(record, photos=upload)
    else:
        path = reverse("diary:capture")
        data = {"submission_key": uuid4(), "date": "2026-05-09", "body": "", "library": upload}
    response = client.post(path, data, **({"HTTP_HX_REQUEST": "true"} if htmx else {}))
    assert response.status_code == (204 if htmx else 302)
    record = DiaryEntry.objects.get()
    assert response["HX-Redirect" if htmx else "Location"] == record.get_absolute_url()
    photo = record.photos.get()
    assert photo.original_format == "JPEG" and (photo.width, photo.height) == (80, 60)
    assert private_path(photo.original.name).read_bytes() == original_bytes


@pytest.mark.parametrize("editing", [False, True])
@pytest.mark.parametrize("htmx", [False, True])
def test_corrupt_apple_hdr_header_returns_validation_feedback_and_allows_retry(
    client, user, apple_hdr_upload, corrupt_apple_hdr_upload, image_upload, editing, htmx
):
    client.force_login(user)
    client.cookies["django_language"] = "en"
    uploads = [image_upload(), corrupt_apple_hdr_upload()]
    if editing:
        record = make_entry(user, uploads=[image_upload()])
        original_updated_at = record.updated_at
        original_photos = list(record.photos.values_list("pk", flat=True))
        path = reverse("diary:edit", args=[record.pk])
        data = edit_data(record, body="Synthetic edited note", photos=uploads)
        photo_field = "photos"
    else:
        path = reverse("diary:capture")
        data = {
            "submission_key": uuid4(),
            "date": "2026-05-09",
            "body": "Synthetic new note",
            "library": uploads,
        }
        photo_field = "library"
    headers = {"HTTP_HX_REQUEST": "true"} if htmx else {}
    response = client.post(path, data, **headers)
    assert response.status_code == 422
    assert "A photo could not be decoded safely. Nothing was saved." in response.text
    if editing:
        record.refresh_from_db()
        assert record.body == "Synthetic observation"
        assert record.updated_at == original_updated_at
        assert list(record.photos.values_list("pk", flat=True)) == original_photos
    else:
        assert not DiaryEntry.objects.exists()
        assert not DiarySubmission.objects.exists()
    data[photo_field] = apple_hdr_upload()
    retry = client.post(path, data, **headers)
    assert retry.status_code == (204 if htmx else 302)
    record = DiaryEntry.objects.get()
    assert retry["HX-Redirect" if htmx else "Location"] == record.get_absolute_url()
    assert record.body == data["body"]
    assert record.photos.count() == (2 if editing else 1)


def test_stale_edit_returns_409_and_keeps_saved_value(client, user):
    record = make_entry(user)
    original = record.updated_at
    record = update_entry(
        actor=user,
        pk=record.pk,
        date=record.date,
        body="First save",
        expected_updated_at=original,
    )
    client.force_login(user)
    client.cookies["django_language"] = "en"
    response = client.post(
        reverse("diary:edit", args=[record.pk]),
        {
            "submission_key": str(uuid4()),
            "expected_updated_at": original.isoformat(),
            "date": record.date.isoformat(),
            "body": "Stale save",
        },
    )
    assert response.status_code == 409
    assert "changed while the form was open" in response.text
    record.refresh_from_db()
    assert record.body == "First save"


@pytest.mark.parametrize("htmx", [False, True])
def test_edit_retry_after_removals_and_later_changes_acknowledges_saved_submission(
    client, user, image_upload, htmx
):
    record = make_entry(user, uploads=[image_upload()])
    removed = record.photos.get()
    crop = create_crop(actor=user, name="Synthetic retry crop").record
    data = edit_data(record, remove_photos=[str(removed.pk)], link_crops=[str(crop.pk)])
    path = reverse("diary:edit", args=[record.pk])
    headers = {"HTTP_HX_REQUEST": "true"} if htmx else {}
    client.force_login(user)
    first = client.post(path, {**data, "photos": image_upload()}, **headers)
    assert first.status_code == (204 if htmx else 302)
    record.refresh_from_db()
    latest = update_entry(
        actor=user,
        pk=record.pk,
        date=record.date,
        body="Later correction",
        links=(),
        expected_updated_at=record.updated_at,
    )
    from garden.services import delete_crop

    delete_crop(actor=user, pk=crop.pk, expected_updated_at=crop.updated_at)
    photos = list(latest.photos.values_list("pk", "original"))
    retry = client.post(path, {**data, "photos": image_upload()}, **headers)
    assert retry.status_code == (204 if htmx else 302)
    record.refresh_from_db()
    assert record.body == "Later correction" and record.updated_at == latest.updated_at
    assert not record.links.exists()
    assert list(record.photos.values_list("pk", "original")) == photos
    changed = client.post(
        path, {**data, "body": "Changed retry", "photos": image_upload()}, **headers
    )
    assert changed.status_code == 409
    fresh = client.post(
        path, {**data, "submission_key": str(uuid4()), "photos": image_upload()}, **headers
    )
    assert fresh.status_code == 409


def test_edit_form_requires_key_and_preserves_unavailable_removals_on_failure(
    client, user, image_upload
):
    record = make_entry(user, uploads=[image_upload()])
    removed = record.photos.get()
    path = reverse("diary:edit", args=[record.pk])
    client.force_login(user)
    form = client.get(path).context["form"]
    data = edit_data(
        record, submission_key=str(form["submission_key"].value()), remove_photos=[str(removed.pk)]
    )
    assert client.post(path, data).status_code == 302
    response = client.post(path, {**data, "body": "Changed retry"})
    assert response.status_code == 409
    assert response.context["form"]["submission_key"].value() == data["submission_key"]
    assert f'name="remove_photos" value="{removed.pk}"' in response.text
    # The returned form retains the original receipt payload for a corrected retry.
    assert client.post(path, data).status_code == 302
    data.pop("submission_key")
    assert client.post(path, data).status_code == 422
    assert DiaryEditSubmission.objects.count() == 1


def test_edit_post_by_other_member_is_forbidden_without_changes(client, user, other_user):
    record = make_entry(user)
    client.force_login(other_user)
    response = client.post(
        reverse("diary:edit", args=[record.pk]),
        edit_data(record, body="Intruder edit"),
    )
    assert response.status_code == 403
    record.refresh_from_db()
    assert record.body == "Synthetic observation"


def test_edit_rejects_an_unexpected_file_field(client, user, image_upload):
    record = make_entry(user)
    client.force_login(user)
    client.cookies["django_language"] = "en"
    response = client.post(
        reverse("diary:edit", args=[record.pk]),
        edit_data(record, unexpected=image_upload()),
    )
    assert response.status_code == 422
    assert "unexpected photo field" in response.text


def test_edit_with_empty_note_and_removed_photo_keeps_the_form_open(client, user, image_upload):
    record = make_entry(user, body="", uploads=[image_upload()])
    photo = record.photos.get()
    client.force_login(user)
    client.cookies["django_language"] = "en"
    response = client.post(
        reverse("diary:edit", args=[record.pk]),
        edit_data(record, body="", remove_photos=[photo.pk]),
    )
    assert response.status_code == 422
    assert "Write a note or keep at least one photo." in response.text
    assert record.photos.filter(pk=photo.pk).exists()


@pytest.mark.parametrize(("body", "replace_photo"), [("Note", False), ("Note", True), ("", True)])
def test_edit_removes_a_photo_and_can_replace_it_atomically(
    client, user, image_upload, body, replace_photo
):
    record = make_entry(user, body=body, uploads=[image_upload()])
    photo = record.photos.get()
    bundle = private_path(photo.original.name).parent
    original_version = record.updated_at
    data = edit_data(record, remove_photos=[str(photo.pk)])
    if replace_photo:
        data["photos"] = image_upload()
    client.force_login(user)

    response = client.post(reverse("diary:edit", args=[record.pk]), data)

    assert response.status_code == 302
    assert response.url == record.get_absolute_url()
    record.refresh_from_db()
    assert record.body == body
    assert record.updated_at != original_version
    assert not record.photos.filter(pk=photo.pk).exists()
    assert not bundle.exists()
    assert record.photos.count() == int(replace_photo)
    for remaining in record.photos.all():
        assert private_path(remaining.original.name).exists()


def test_delete_requires_confirmation_and_removes_the_entry(client, user):
    record = make_entry(user)
    client.force_login(user)
    assert client.get(reverse("diary:delete", args=[record.pk])).status_code == 200
    response = client.post(
        reverse("diary:delete", args=[record.pk]),
        {"expected_updated_at": record.updated_at.isoformat()},
    )
    assert response.status_code == 422
    assert DiaryEntry.objects.filter(pk=record.pk).exists()
    response = client.post(
        reverse("diary:delete", args=[record.pk]),
        {"expected_updated_at": record.updated_at.isoformat(), "confirm": "on"},
    )
    assert response.status_code == 302
    assert response.url == reverse("diary:list")
    assert not DiaryEntry.objects.filter(pk=record.pk).exists()
    assert DiarySubmission.objects.get(key=record.submission_key).entry_id is None


def test_staff_deletes_another_authors_entry(client, user, staff_user):
    record = make_entry(user)
    client.force_login(staff_user)
    response = client.post(
        reverse("diary:delete", args=[record.pk]),
        {"expected_updated_at": record.updated_at.isoformat(), "confirm": "on"},
    )
    assert response.status_code == 302
    assert not DiaryEntry.objects.filter(pk=record.pk).exists()


def test_list_search_and_all_five_filters(client, user, garden_records):
    crop_only = make_entry(user, body="Ångström crop", links=[garden_records.crop])
    planting = make_entry(user, body="Planting observation", links=[garden_records.planting])
    area_only = make_entry(user, body="Greenhouse observation", links=[garden_records.parent])
    client.force_login(user)

    response = client.get(reverse("diary:list"), {"q": "ÅNGSTRÖM"})
    assert response.status_code == 200
    assert list(response.context["page_obj"].object_list) == [crop_only]

    response = client.get(reverse("diary:list"), {"crop": garden_records.crop.pk})
    assert set(response.context["page_obj"].object_list) == {crop_only, planting}

    response = client.get(reverse("diary:list"), {"variety": garden_records.variety.pk})
    assert set(response.context["page_obj"].object_list) == {planting}

    response = client.get(reverse("diary:list"), {"area": garden_records.parent.pk})
    assert set(response.context["page_obj"].object_list) == {planting, area_only}

    response = client.get(reverse("diary:list"), {"planting": garden_records.planting.pk})
    assert set(response.context["page_obj"].object_list) == {planting}

    response = client.get(reverse("diary:list"), {"year": 2026})
    assert set(response.context["page_obj"].object_list) == {crop_only, planting, area_only}


def test_pagination_preserves_the_active_filter(client, user, garden_records):
    for number in range(21):
        make_entry(user, body=f"Observation {number}", links=[garden_records.crop])
    client.force_login(user)
    response = client.get(reverse("diary:list"), {"crop": garden_records.crop.pk})
    assert response.status_code == 200
    assert "page=2" in response.text
    assert f"crop={garden_records.crop.pk}" in response.text


def test_invalid_filter_is_rejected_without_breaking_the_page(client, user):
    make_entry(user)
    client.force_login(user)
    response = client.get(reverse("diary:list"), {"year": "not-a-year"})
    assert response.status_code == 422
    assert response.context["form"].errors


def test_record_pages_show_linked_observations(client, user, garden_records):
    record = make_entry(
        user,
        body="Related observation",
        links=[
            garden_records.crop,
            garden_records.variety,
            garden_records.parent,
            garden_records.planting,
        ],
    )
    client.force_login(user)
    for name, pk in (
        ("garden:crop-detail", garden_records.crop.pk),
        ("garden:variety-detail", garden_records.variety.pk),
        ("garden:area-detail", garden_records.parent.pk),
        ("garden:planting-detail", garden_records.planting.pk),
        ("garden:crop-history", garden_records.crop.pk),
        ("garden:variety-history", garden_records.variety.pk),
        ("garden:area-history", garden_records.parent.pk),
    ):
        response = client.get(reverse(name, args=[pk]))
        assert response.status_code == 200
        assert "Related observation" in response.text
        assert response.context["observation_count"] >= 1
    assert record.get_absolute_url() in response.text


def test_photo_page_shows_edit_actions_only_to_editors(
    client, user, other_user, staff_user, image_upload
):
    record = make_entry(user, body="Note", uploads=[image_upload()])
    photo = record.photos.get()
    edit_url = reverse("diary:photo-edit", args=[photo.pk])
    delete_url = reverse("diary:photo-delete", args=[photo.pk])
    for editor in (user, staff_user):
        client.force_login(editor)
        response = client.get(reverse("photos:detail", args=[photo.pk]))
        assert edit_url in response.text
        assert delete_url in response.text
        assert photo.original_url in response.text
    client.force_login(other_user)
    response = client.get(reverse("photos:detail", args=[photo.pk]))
    assert edit_url not in response.text
    assert delete_url not in response.text
    assert photo.original_url in response.text


def test_detail_prefers_own_photos_over_linked_fallback(client, user, garden_records, image_upload):
    planting = create_planting(
        actor=user, crop=garden_records.crop, start_year=2026, uploads=[image_upload()]
    ).record
    entry = make_entry(user, uploads=[image_upload()], links=[("planting", planting.pk)])
    own = entry.photos.get()
    linked = planting.photos.get()
    client.force_login(user)
    client.cookies["django_language"] = "en"
    response = client.get(entry.get_absolute_url())
    assert response.status_code == 200
    assert 'alt="Observation photo 1"' in response.text
    assert own.thumbnail_url in response.text
    assert linked.thumbnail_url not in response.text
    assert reverse("diary:photo-edit", args=[own.pk]) in response.text
    assert reverse("diary:photo-delete", args=[own.pk]) in response.text


def test_detail_falls_back_to_linked_photos_without_edit_links(
    client, user, garden_records, image_upload
):
    variety = create_variety(
        actor=user,
        crop=garden_records.crop,
        name="Synthetic fallback",
        uploads=[image_upload()],
    ).record
    planting = create_planting(
        actor=user,
        crop=garden_records.crop,
        start_year=2026,
        variety=variety,
        uploads=[image_upload()],
    ).record
    entry = make_entry(user, links=[("planting", planting.pk)])
    planting_photo = planting.photos.get()
    variety_photo = variety.photos.get()
    edit_register_photo(
        actor=user,
        pk=variety_photo.pk,
        caption="Synthetic borrowed caption",
        position=0,
        expected_updated_at=variety.updated_at,
    )
    client.force_login(user)
    client.cookies["django_language"] = "en"
    response = client.get(entry.get_absolute_url())
    assert response.status_code == 200
    assert planting_photo.thumbnail_url in response.text
    assert variety_photo.thumbnail_url in response.text
    # Borrowed photos are numbered like own photos, and a caption keeps its provenance label.
    assert 'alt="Photo from a linked record 1"' in response.text
    assert 'alt="Synthetic borrowed caption · Photo from a linked record 2"' in response.text
    for photo in (planting_photo, variety_photo):
        assert reverse("diary:photo-edit", args=[photo.pk]) not in response.text
        assert reverse("diary:photo-delete", args=[photo.pk]) not in response.text


def test_detail_merges_and_deduplicates_fallback_photos(client, user, garden_records, image_upload):
    shared = create_variety(
        actor=user, crop=garden_records.crop, name="Synthetic shared", uploads=[image_upload()]
    ).record
    other = create_variety(
        actor=user, crop=garden_records.crop, name="Synthetic other", uploads=[image_upload()]
    ).record
    first = create_planting(
        actor=user,
        crop=garden_records.crop,
        start_year=2026,
        variety=shared,
        uploads=[image_upload()],
    ).record
    second = create_planting(
        actor=user, crop=garden_records.crop, start_year=2026, variety=shared
    ).record
    entry = make_entry(
        user,
        links=[
            ("planting", first.pk),
            ("planting", second.pk),
            ("variety", shared.pk),
            ("variety", other.pk),
        ],
    )
    first_photo = first.photos.get()
    shared_photo = shared.photos.get()
    other_photo = other.photos.get()
    client.force_login(user)
    response = client.get(entry.get_absolute_url())
    assert response.status_code == 200
    for photo in (first_photo, shared_photo, other_photo):
        assert photo.thumbnail_url in response.text
    # The shared variety photo arrives via both plantings and the direct link, shown once.
    assert response.text.count(f'src="{shared_photo.thumbnail_url}"') == 1


def test_detail_without_own_or_linked_photos_renders_no_photo_grid(client, user, garden_records):
    entry = make_entry(user, links=[("planting", garden_records.planting.pk)])
    client.force_login(user)
    response = client.get(entry.get_absolute_url())
    assert response.status_code == 200
    assert 'class="photo-grid entry-photos"' not in response.text


def event_section(response):
    """The entry-events block of a detail page, without the rest of the HTML."""
    return response.text.split('<section class="entry-events">')[1].split("</section>")[0]


def test_detail_renders_the_planting_events_section(client, user, garden_records):
    entry = create_entry(
        author=user,
        date=date(2026, 5, 9),
        body="Synthetic observation",
        uploads=[],
        submission_key=uuid4(),
        action=PlantingEventAction(
            plantings=(garden_records.planting.pk,),
            kind="sowing",
            actual_date=date(2026, 5, 9),
            note="Synthetic event note",
        ),
    ).entry
    link = entry.events.select_related("event").get()
    client.force_login(user)
    client.cookies["django_language"] = "en"
    response = client.get(entry.get_absolute_url())
    assert response.status_code == 200
    section = event_section(response)
    assert "Planting events" in section
    assert "Sowing" in section
    assert f'datetime="{link.event.actual_date.isoformat()}"' in section
    assert f'href="{garden_records.planting.get_absolute_url()}"' in section
    assert "Synthetic batch" in section
    assert "Synthetic event note" in section


def test_detail_without_events_renders_no_planting_events_section(client, user):
    entry = make_entry(user)
    client.force_login(user)
    client.cookies["django_language"] = "en"
    response = client.get(entry.get_absolute_url())
    assert response.status_code == 200
    assert '<section class="entry-events">' not in response.text
    assert "Planting events" not in response.text


def test_detail_renders_multiple_events_in_link_order(client, user, garden_records):
    second = create_planting(
        actor=user, crop=garden_records.crop, start_year=2026, label="Synthetic second"
    ).record
    entry = create_entry(
        author=user,
        date=date(2026, 5, 9),
        body="Synthetic observation",
        uploads=[],
        submission_key=uuid4(),
        actions=[
            PlantingEventAction(
                plantings=(garden_records.planting.pk,),
                kind="sowing",
                actual_date=date(2026, 5, 9),
            ),
            PlantingEventAction(
                plantings=(second.pk,), kind="harvest_start", actual_date=date(2026, 5, 10)
            ),
        ],
    ).entry
    assert entry.events.count() == 2
    client.force_login(user)
    client.cookies["django_language"] = "en"
    response = client.get(entry.get_absolute_url())
    assert response.status_code == 200
    section = event_section(response)
    # The links render in their id order: the first action's event, then the second's.
    assert section.index("Sowing") < section.index("Harvest start")
    assert section.index('datetime="2026-05-09"') < section.index('datetime="2026-05-10"')
    assert section.index(garden_records.planting.get_absolute_url()) < section.index(
        second.get_absolute_url()
    )


def test_list_cards_prefer_own_photos_over_linked_fallback(
    client, user, garden_records, image_upload
):
    planting = create_planting(
        actor=user, crop=garden_records.crop, start_year=2026, uploads=[image_upload()]
    ).record
    entry = make_entry(user, uploads=[image_upload()], links=[("planting", planting.pk)])
    own = entry.photos.get()
    linked = planting.photos.get()
    client.force_login(user)
    response = client.get(reverse("diary:list"))
    assert response.status_code == 200
    assert own.display_url in response.text
    assert linked.display_url not in response.text


def test_list_cards_show_merged_deduplicated_fallback_photos(
    client, user, garden_records, image_upload
):
    shared = create_variety(
        actor=user, crop=garden_records.crop, name="Synthetic shared", uploads=[image_upload()]
    ).record
    first = create_planting(
        actor=user,
        crop=garden_records.crop,
        start_year=2026,
        variety=shared,
        uploads=[image_upload()],
    ).record
    second = create_planting(
        actor=user, crop=garden_records.crop, start_year=2026, variety=shared
    ).record
    make_entry(
        user,
        links=[("planting", first.pk), ("planting", second.pk), ("variety", shared.pk)],
    )
    first_photo = first.photos.get()
    shared_photo = shared.photos.get()
    client.force_login(user)
    client.cookies["django_language"] = "en"
    response = client.get(reverse("diary:list"))
    assert response.status_code == 200
    assert first_photo.display_url in response.text
    assert 'alt="Photo from a linked record 1"' in response.text
    assert 'alt="Photo from a linked record 2"' in response.text
    # The shared variety photo arrives via both plantings and the direct link, shown once.
    assert response.text.count(f'src="{shared_photo.display_url}"') == 1
    assert reverse("diary:photo-edit", args=[shared_photo.pk]) not in response.text
    assert reverse("diary:photo-delete", args=[shared_photo.pk]) not in response.text


def test_list_card_without_own_or_linked_photos_renders_no_photo_grid(client, user, garden_records):
    make_entry(user, links=[("planting", garden_records.planting.pk)])
    client.force_login(user)
    response = client.get(reverse("diary:list"))
    assert response.status_code == 200
    assert 'class="photo-grid diary-photos"' not in response.text


def test_captioned_own_photo_alt_is_the_caption_alone_on_detail_and_cards(
    client, user, image_upload
):
    entry = make_entry(user, uploads=[image_upload()])
    photo = entry.photos.get()
    update_entry_photo(
        actor=user,
        pk=photo.pk,
        caption="Synthetic own caption",
        position=0,
        expected_updated_at=entry.updated_at,
    )
    client.force_login(user)
    client.cookies["django_language"] = "en"
    for url in (entry.get_absolute_url(), reverse("diary:list")):
        response = client.get(url)
        assert response.status_code == 200
        assert 'alt="Synthetic own caption"' in response.text
        assert "Photo from a linked record" not in response.text
        assert "Observation photo" not in response.text


def test_list_results_query_count_is_fixed(
    client, user, garden_records, image_upload, django_assert_num_queries
):
    variety = create_variety(
        actor=user,
        crop=garden_records.crop,
        name="Synthetic counted variety",
        uploads=[image_upload()],
    ).record
    planting = create_planting(
        actor=user,
        crop=garden_records.crop,
        start_year=2026,
        variety=variety,
        uploads=[image_upload()],
    ).record
    make_entry(
        user,
        uploads=[image_upload()],
        links=[
            ("area", garden_records.parent.pk),
            ("crop", garden_records.crop.pk),
            ("variety", variety.pk),
            ("planting", planting.pk),
        ],
    )
    create_entry(
        author=user,
        date=date(2026, 5, 10),
        body="Synthetic counted fallback",
        uploads=[],
        submission_key=uuid4(),
        links=[("variety", variety.pk)],
        action=PlantingEventAction(
            plantings=(planting.pk,), kind="sowing", actual_date=date(2026, 5, 10)
        ),
    )
    client.force_login(user)
    client.cookies["django_language"] = "en"
    # Session, user, the year choices, the filter form's area list, the page count and the
    # page itself, one query per prefetched relation path (own photos, links, and each
    # linked area, crop, variety and planting with its crop, variety and photos, plus the
    # event rows with their event and planting), and the any-entries check. Merging borrowed
    # photos reads only those prefetched caches, so the count is fixed per page, not per
    # entry.
    with django_assert_num_queries(23):
        response = client.get(
            reverse("diary:list"),
            HTTP_HX_REQUEST="true",
            HTTP_HX_TARGET="diary-results",
        )
    assert response.status_code == 200
    assert response.text.count('<article class="panel diary-card"') == 2
    # The entry without own photos borrowed both linked photos inside the counted render.
    assert planting.photos.get().display_url in response.text
    assert variety.photos.get().display_url in response.text


def test_photo_edit_and_delete_http_paths(client, user, image_upload):
    record = make_entry(user, body="Note", uploads=[image_upload()])
    photo = record.photos.get()
    client.force_login(user)
    response = client.post(
        reverse("diary:photo-edit", args=[photo.pk]),
        {
            "expected_updated_at": record.updated_at.isoformat(),
            "caption": "Synthetic caption",
            "position": 2,
        },
    )
    assert response.status_code == 302
    photo.refresh_from_db()
    assert (photo.caption, photo.position) == ("Synthetic caption", 2)

    record.refresh_from_db()
    response = client.post(
        reverse("diary:photo-delete", args=[photo.pk]),
        {"expected_updated_at": record.updated_at.isoformat(), "confirm": "on"},
    )
    assert response.status_code == 302
    assert not record.photos.filter(pk=photo.pk).exists()


def test_anonymous_edit_and_delete_redirect_to_login(client):
    for name in ("diary:edit", "diary:delete", "diary:photo-edit", "diary:photo-delete"):
        response = client.get(reverse(name, args=[1]))
        assert response.status_code == 302
        assert "login" in response.url


def event_rows(count, initial):
    """The management form the edit page renders around its event rows."""
    return {
        "event-row-TOTAL_FORMS": str(count),
        "event-row-INITIAL_FORMS": str(initial),
        "event-row-MIN_NUM_FORMS": "0",
        "event-row-MAX_NUM_FORMS": "1000",
    }


def recorded_row(link, index=0):
    event = link.event
    return {
        f"event-row-{index}-event": link.event_id,
        f"event-row-{index}-expected_updated_at": event.updated_at.isoformat(),
        f"event-row-{index}-kind": event.kind,
        f"event-row-{index}-planned_date": "",
        f"event-row-{index}-actual_date": (event.actual_date or "").isoformat()
        if event.actual_date
        else "",
        f"event-row-{index}-note": event.note,
    }


def test_a_removed_event_row_replays_the_same_post_without_conflict(client, user, garden_records):
    entry = create_entry(
        author=user,
        date=date(2026, 5, 9),
        body="Synthetic observation",
        uploads=[],
        submission_key=uuid4(),
        action=PlantingEventAction(
            plantings=(garden_records.planting.pk,), kind="sowing", actual_date=date(2026, 5, 9)
        ),
    ).entry
    link = entry.events.select_related("event").get()
    data = edit_data(
        entry,
        **event_rows(2, 1),
        **recorded_row(link),
        **{"event-row-0-remove": "on"},
    )
    client.force_login(user)
    first = client.post(reverse("diary:edit", args=[entry.pk]), data)
    assert first.status_code == 302
    assert not PlantingEvent.objects.filter(pk=link.event_id).exists()

    # The same submission again answers with the saved observation instead of a conflict.
    second = client.post(reverse("diary:edit", args=[entry.pk]), data)
    assert second.status_code == 302
    assert second.url == entry.get_absolute_url()
    assert DiaryEditSubmission.objects.count() == 1
    assert not PlantingEvent.objects.exists()


def test_an_added_event_row_error_reaches_the_htmx_error_response(client, user):
    entry = make_entry(user)
    client.force_login(user)
    response = client.post(
        reverse("diary:edit", args=[entry.pk]),
        edit_data(
            entry,
            **event_rows(1, 0),
            **{"event-row-0-kind": "sowing", "event-row-0-note": "Synthetic added"},
        ),
        HTTP_HX_REQUEST="true",
    )
    assert response.status_code == 422
    # The row error itself is listed, not only the general prompt to check the rows.
    assert b'data-field-errors="event-row-0-actual_date"' in response.content
    assert not PlantingEvent.objects.exists()


def test_an_identical_retry_binds_each_row_to_the_event_it_posts(client, user, garden_records):
    crop = garden_records.crop
    second = create_planting(actor=user, crop=crop, start_year=2026, label="Synthetic second")
    third = create_planting(actor=user, crop=crop, start_year=2026, label="Synthetic third")
    entry = create_entry(
        author=user,
        date=date(2026, 5, 9),
        body="Synthetic observation",
        uploads=[],
        submission_key=uuid4(),
        action=PlantingEventAction(
            plantings=(garden_records.planting.pk,), kind="sowing", actual_date=date(2026, 5, 9)
        ),
    ).entry
    link = entry.events.select_related("event").get()
    data = edit_data(
        entry,
        **event_rows(2, 1),
        **recorded_row(link),
        **{
            "event-row-1-kind": "other",
            "event-row-1-actual_date": "2026-05-09",
            "event-row-1-planting": second.record.pk,
            "event-row-1-note": "Synthetic added",
        },
    )
    client.force_login(user)
    assert client.post(reverse("diary:edit", args=[entry.pk]), data).status_code == 302
    added = PlantingEvent.objects.get(planting=second.record)

    # A later edit replaces the added event with one on another planting, so the retry's
    # second row no longer matches the row at that position.
    entry.refresh_from_db()
    link.refresh_from_db()
    update_entry(
        actor=user,
        pk=entry.pk,
        date=entry.date,
        body=entry.body,
        links=[("planting", garden_records.planting.pk), ("planting", third.record.pk)],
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
                "event": added.pk,
                "planting": None,
                "expected_updated_at": added.updated_at,
                "kind": added.kind,
                "planned_date": added.planned_date,
                "actual_date": added.actual_date,
                "note": added.note,
                "remove": True,
            },
            {
                "event": None,
                "planting": third.record.pk,
                "expected_updated_at": None,
                "kind": "replanting",
                "planned_date": None,
                "actual_date": date(2026, 5, 9),
                "note": "Synthetic replaced",
                "remove": False,
            },
        ],
        expected_updated_at=entry.updated_at,
        submission_key=uuid4(),
    )
    assert not PlantingEvent.objects.filter(pk=added.pk).exists()
    receipts = DiaryEditSubmission.objects.count()

    retry = client.post(reverse("diary:edit", args=[entry.pk]), data)
    assert retry.status_code == 302
    assert retry.url == entry.get_absolute_url()
    assert DiaryEditSubmission.objects.count() == receipts


def test_the_edit_page_renders_a_changed_event(client, user, garden_records):
    entry = create_entry(
        author=user,
        date=date(2026, 5, 9),
        body="Synthetic observation",
        uploads=[],
        submission_key=uuid4(),
        action=PlantingEventAction(
            plantings=(garden_records.planting.pk,), kind="sowing", actual_date=date(2026, 5, 9)
        ),
    ).entry
    link = entry.events.select_related("event").get()
    edit_planting_event(
        actor=user,
        pk=link.event_id,
        planting=garden_records.planting,
        kind="sowing",
        actual_date=date(2026, 5, 9),
        note="Changed elsewhere",
        expected_updated_at=link.event.updated_at,
    )
    client.force_login(user)
    page = client.get(reverse("diary:edit", args=[entry.pk]))
    row = page.context["form"].event_formset.forms[0]
    assert row.initial["note"] == "Changed elsewhere"
    assert row.initial["expected_updated_at"] > link.event.updated_at
