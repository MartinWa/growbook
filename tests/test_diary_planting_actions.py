"""Combined captures, immutable replay and cycle-wide evaluation integrity."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date
from threading import Barrier
from uuid import uuid4

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import close_old_connections
from django.urls import reverse
from django.utils import translation

from core.models import Photo
from core.writes import validated_write
from diary.actions import CycleStatusAction, NewPlantingAction, PlantingEventAction
from diary.models import DiaryEntry, DiarySubmission
from diary.services import SubmissionConflict, SubmissionDeleted, create_entry, delete_entry
from garden.models import Planting, PlantingCycle, PlantingEvent
from garden.services import (
    RegisterConflict,
    create_crop,
    create_planting,
    create_variety,
    edit_planting,
)
from garden.services.cycles import edit_cycle, transition_cycle

pytestmark = pytest.mark.django_db(transaction=True)


def capture(user, action=None, **kwargs):
    return create_entry(
        author=user,
        date=kwargs.pop("date", date(2026, 1, 2)),
        body=kwargs.pop("body", "Synthetic observation"),
        uploads=kwargs.pop("uploads", ()),
        submission_key=kwargs.pop("submission_key", uuid4()),
        action=action,
        **kwargs,
    )


@pytest.fixture
def members(user, planting_catalog):
    crop, first, second, area = planting_catalog
    one = create_planting(
        actor=user,
        crop=crop,
        variety=first,
        area=area,
        start_year=2024,
        lifespan="persistent",
        evaluation="First result",
    ).record
    two = create_planting(
        actor=user,
        crop=crop,
        variety=second,
        start_year=2025,
        batch_planting=one,
        evaluation="Second result",
    ).record
    one.refresh_from_db()
    two.refresh_from_db()
    return one, two


@pytest.fixture
def event_plantings(user, planting_catalog):
    return [
        create_planting(actor=user, crop=planting_catalog[0], start_year=2026, label=label).record
        for label in ("Synthetic one", "Synthetic two", "Synthetic three")
    ]


def status_action(members, status="completed", **kwargs):
    one, two = members
    cycle = PlantingCycle.objects.get(pk=one.cycle_id)
    return CycleStatusAction(
        planting=one.pk,
        expected_updated_at=cycle.updated_at,
        status=status,
        started_on=date(2024, 3, 1),
        completed_on=date(2026, 1, 2) if status == "completed" else None,
        evaluations=kwargs.pop("evaluations", {one.pk: "Better", two.pk: ""})
        if status == "completed"
        else None,
        expected_member_versions={p.pk: Planting.objects.get(pk=p.pk).updated_at for p in members}
        if status == "completed"
        else None,
        **kwargs,
    )


@pytest.mark.parametrize("photos", [0, 1, 3])
def test_new_planting_defaults_derivation_and_separate_photos(
    user, planting_catalog, image_upload, photos
):
    crop, variety, _other, area = planting_catalog
    result = capture(
        user,
        NewPlantingAction(variety=variety.pk, area=area.pk),
        body="" if photos else "New sowing",
        uploads=[image_upload() for _ in range(photos)],
        planting_uploads=[image_upload(format="PNG")],
    )
    planting = Planting.objects.get()
    assert (
        planting.crop_id,
        planting.start_year,
        planting.cycle.status,
        planting.cycle.started_on,
    ) == (crop.pk, 2026, "ongoing", date(2026, 1, 2))
    assert result.entry.links.get().planting_id == planting.pk
    assert result.entry.photos.count() == photos
    assert planting.photos.count() == 1
    assert all(
        sum(
            getattr(photo, field) is not None
            for field in ("entry_id", "planting_id", "area_id", "variety_id", "category_id")
        )
        == 1
        for photo in Photo.objects.all()
    )


@pytest.mark.parametrize("status", PlantingCycle.Status.values)
@pytest.mark.parametrize("kind", ["sowing", "replanting"])
def test_repeated_events_all_statuses_independent_dates_and_deduplicated_tag(
    user, planting_catalog, status, kind
):
    crop = planting_catalog[0]
    planting = create_planting(
        actor=user,
        crop=crop,
        start_year=2025,
        status=status,
        started_on=date(2025, 3, 1) if status == "ongoing" else None,
        completed_on=date(2025, 9, 1) if status == "completed" else None,
    ).record
    action = PlantingEventAction(
        plantings=(planting.pk,), kind=kind, planned_date=date(2025, 12, 31)
    )
    for _ in range(2):
        entry = capture(user, action, links=[planting]).entry
        assert entry.links.count() == 1
    planting.cycle.refresh_from_db()
    assert planting.cycle.status == status
    assert planting.events.count() == 2
    event = planting.events.first()
    assert event.kind == kind
    assert (event.planned_date, event.actual_date) == (date(2025, 12, 31), date(2026, 1, 2))


@pytest.mark.parametrize("target", PlantingCycle.Status.values)
@pytest.mark.parametrize("source", PlantingCycle.Status.values)
def test_all_cycle_status_corrections_preserve_years_and_associations(
    user, members, source, target
):
    one, two = members
    cycle = one.cycle
    edit_cycle(
        actor=user,
        pk=cycle.pk,
        status=source,
        started_on=date(2024, 3, 1) if source != "planned" else None,
        completed_on=date(2025, 9, 1) if source == "completed" else None,
        expected_updated_at=cycle.updated_at,
    )
    before = list(
        Planting.objects.values_list("id", "crop_id", "variety_id", "area_id", "start_year")
    )
    action = status_action(members, target)
    if target == "planned":
        action = replace(action, started_on=None)
    capture(user, action)
    assert (
        list(Planting.objects.values_list("id", "crop_id", "variety_id", "area_id", "start_year"))
        == before
    )
    one.refresh_from_db()
    two.refresh_from_db()
    assert one.cycle.status == target
    assert one.end_year == (2026 if target == "completed" else None)
    assert two.end_year is None


def test_completion_evaluations_omission_clearing_and_replay_after_later_edits(user, members):
    one, two = members
    key = uuid4()
    action = status_action(members, evaluations={one.pk: ""})
    entry = capture(user, action, submission_key=key).entry
    one.refresh_from_db()
    two.refresh_from_db()
    assert one.evaluation == "" and two.evaluation == "Second result"
    edit_planting(
        actor=user,
        pk=one.pk,
        crop=one.crop_id,
        variety=one.variety_id,
        area=one.area_id,
        start_year=one.start_year,
        lifespan=one.lifespan,
        end_year=one.end_year,
        evaluation="Later result",
        expected_updated_at=one.updated_at,
    )
    replay = capture(user, action, submission_key=key)
    assert replay.entry.pk == entry.pk and not replay.created
    one.refresh_from_db()
    assert one.evaluation == "Later result"
    with pytest.raises(SubmissionConflict):
        capture(user, replace(action, evaluations={one.pk: "Changed retry"}), submission_key=key)
    delete_entry(actor=user, pk=entry.pk, expected_updated_at=entry.updated_at)
    with pytest.raises(SubmissionDeleted):
        capture(user, action, submission_key=key)
    one.cycle.refresh_from_db()
    assert one.cycle.status == "completed"


@pytest.mark.parametrize("fault", ["evaluation", "membership", "date", "member_year"])
def test_entire_capture_rolls_back_for_stale_or_invalid_cycle(user, members, image_upload, fault):
    one, two = members
    action = status_action(members)
    if fault == "evaluation":
        with validated_write():
            two.evaluation = "Concurrent result"
            two.save()
    elif fault == "membership":
        with validated_write():
            two.delete()
    elif fault == "date":
        action = replace(action, completed_on=date(2023, 1, 1))
    else:
        action = replace(action, started_on=date(2023, 1, 1), completed_on=date(2023, 2, 1))
    with pytest.raises((RegisterConflict, ValidationError)):
        capture(user, action, uploads=[image_upload()])
    assert (
        not DiaryEntry.objects.exists()
        and not DiarySubmission.objects.exists()
        and not Photo.objects.exists()
    )
    one.cycle.refresh_from_db()
    assert one.cycle.status == "planned"


@pytest.mark.parametrize(
    "field,value", [("crop", None), ("crop", 999999), ("variety", 999999), ("area", 999999)]
)
def test_invalid_new_associations_roll_back(user, planting_catalog, field, value):
    action = replace(NewPlantingAction(crop=planting_catalog[0].pk), **{field: value})
    with pytest.raises(ValidationError):
        capture(user, action)
    assert (
        not Planting.objects.exists()
        and not PlantingCycle.objects.exists()
        and not DiaryEntry.objects.exists()
    )


def test_same_key_concurrent_capture_executes_action_once(user, planting_catalog):
    barrier = Barrier(2)
    key = uuid4()
    action = NewPlantingAction(crop=planting_catalog[0].pk)

    def write():
        close_old_connections()
        try:
            barrier.wait(timeout=10)
            return capture(user, action, submission_key=key).created
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: write(), range(2)))
    assert sorted(results) == [False, True]
    assert (
        Planting.objects.count()
        == DiaryEntry.objects.count()
        == DiarySubmission.objects.count()
        == 1
    )


@pytest.mark.parametrize("kind", ["none", "new", "event", "cycle"])
def test_text_capture_and_action_retries_succeed_while_media_is_locked(
    user,
    other_user,
    planting_catalog,
    settings,
    kind,
):
    from core.media import media_operation

    settings.MEDIA_LOCK_TIMEOUT = 0.01
    crop = planting_catalog[0]
    action = None
    if kind == "new":
        action = NewPlantingAction(crop=crop.pk)
    elif kind in {"event", "cycle"}:
        member = create_planting(actor=user, crop=crop, start_year=2026).record
        action = (
            PlantingEventAction(plantings=(member.pk,), kind="sowing")
            if kind == "event"
            else CycleStatusAction(
                planting=member.pk,
                expected_updated_at=member.cycle.updated_at,
                status="ongoing",
                started_on=date(2026, 1, 2),
            )
        )
    key = uuid4()
    with media_operation():
        saved = capture(user, action, submission_key=key)
        retry = capture(user, action, submission_key=key)
        assert saved.created and not retry.created and retry.entry.pk == saved.entry.pk
        with pytest.raises(SubmissionConflict):
            capture(user, action, submission_key=key, body="Changed retry")
        with pytest.raises(SubmissionConflict):
            capture(other_user, action, submission_key=key)
        # A stale in-memory actor must not bypass the fresh check, including on replay.
        type(user).objects.filter(pk=user.pk).update(is_active=False)
        with pytest.raises(PermissionDenied):
            capture(user, action, submission_key=key)
    assert DiaryEntry.objects.count() == DiarySubmission.objects.count() == 1
    assert not Photo.objects.exists() and not (settings.MEDIA_ROOT / ".staging").exists()
    assert saved.entry.links.count() == (0 if kind == "none" else 1)
    assert Planting.objects.count() == (0 if kind == "none" else 1)
    assert PlantingEvent.objects.count() == (1 if kind == "event" else 0)
    if kind in {"new", "cycle"}:
        assert PlantingCycle.objects.get().status == "ongoing"


def test_standalone_completion_evaluations_and_original_receipt_replay(user, members):
    one, two = members
    cycle = one.cycle
    cycle = transition_cycle(
        actor=user,
        pk=cycle.pk,
        action="start",
        date=date(2024, 3, 1),
        expected_updated_at=cycle.updated_at,
    ).record
    args = dict(
        actor=user,
        pk=cycle.pk,
        action="complete",
        date=date(2026, 1, 2),
        expected_updated_at=cycle.updated_at,
        evaluations={one.pk: "One", two.pk: "Two"},
        expected_member_versions={p.pk: p.updated_at for p in members},
        submission_key=uuid4(),
    )
    transition_cycle(**args)
    assert transition_cycle(**args).replayed
    assert list(Planting.objects.order_by("id").values_list("evaluation", flat=True)) == [
        "One",
        "Two",
    ]


def test_http_new_event_cycle_and_native_choice_updates(client, user, members, planting_catalog):
    client.force_login(user)
    url = reverse("diary:capture")
    base = {
        "submission_key": str(uuid4()),
        "date": "2026-01-02",
        "body": "Native draft",
        "capture_mode": "quick",
    }
    response = client.post(
        url,
        {
            **base,
            "planting_action": "new",
            "planting-crop": planting_catalog[0].pk,
            "planting-start_year": 2026,
            "planting-status": "ongoing",
            "planting-started_on": "2026-01-02",
            "planting-lifespan": "annual",
        },
    )
    assert response.status_code == 302
    response = client.post(
        url,
        {
            **base,
            "submission_key": str(uuid4()),
            "planting_action": "event",
            "action_plantings": [members[0].pk],
            "event-kind": "sowing",
            "event-actual_date": "2026-01-02",
        },
    )
    assert response.status_code == 302
    loaded = client.post(
        url,
        {
            **base,
            "planting_action": "cycle",
            "action_planting": members[0].pk,
            "choose_action": "1",
        },
    )
    assert loaded.status_code == 200
    subform = loaded.context["capture_form"].cycle_form
    values = {
        field.html_name: field.value() or "" for field in subform if field.name != "category_ids"
    }
    response = client.post(
        url,
        {
            **base,
            "submission_key": str(uuid4()),
            "planting_action": "cycle",
            "action_planting": members[0].pk,
            **values,
            "cycle-status": "completed",
            "cycle-completed_on": "2026-01-02",
        },
    )
    assert response.status_code == 302
    assert DiaryEntry.objects.count() == 3


@pytest.mark.parametrize("refresh", ["failed_save", "load_details"])
@pytest.mark.parametrize("selection", ["blank", "active", "unavailable"])
def test_native_refresh_keeps_all_active_varieties_and_submitted_selection(
    client, user, members, planting_catalog, refresh, selection
):
    crop, first, second, _area = planting_catalog
    other_crop = create_crop(actor=user, name="Pepper").record
    other_variety = create_variety(actor=user, crop=other_crop, name="Amber").record
    selected = "" if selection == "blank" else first.pk if selection == "active" else 2**62
    values = {
        "submission_key": str(uuid4()),
        "date": "2026-01-02",
        "body": "",
        "capture_mode": "quick",
        "planting_action": "new",
        "planting-crop": "" if selection == "blank" else crop.pk,
        "planting-variety": selected,
        "planting-start_year": 2026,
        "planting-status": "ongoing",
        "planting-started_on": "2026-01-02",
        "planting-lifespan": "annual",
    }
    if refresh == "load_details":
        values.update(planting_action="cycle", action_planting=members[0].pk, choose_action="1")
    client.force_login(user)
    response = client.post(reverse("diary:capture"), values)
    assert response.status_code == (200 if refresh == "load_details" else 422)
    form = response.context["capture_form"].planting_form
    ids = {str(value) for value, _label in form.fields["variety"].choices}
    assert {str(first.pk), str(second.pk), str(other_variety.pk)} <= ids
    rendered = str(form["variety"])
    assert f'data-crop="{other_crop.pk}"' in rendered
    assert 'data-record-name="Amber"' in rendered
    if selected:
        assert f'value="{selected}" selected' in rendered
    assert not DiaryEntry.objects.exists()
    assert Planting.objects.count() == len(members)


def test_deactivated_actor_and_anonymous_actions_rejected(client, user, planting_catalog):
    action = NewPlantingAction(crop=planting_catalog[0].pk)
    user.is_active = False
    user.save()
    user.is_active = True
    with pytest.raises(PermissionDenied):
        capture(user, action)
    assert client.post(reverse("diary:capture"), {"planting_action": "new"}).status_code == 302
    assert not DiaryEntry.objects.exists()


@pytest.mark.parametrize("failure", ["processing", "publication", "receipt"])
def test_combined_photo_failures_are_atomic_and_identical_retry_succeeds(
    user, planting_catalog, image_upload, monkeypatch, failure
):
    from core import photo_storage

    crop = planting_catalog[0]
    key = uuid4()
    action = NewPlantingAction(crop=crop.pk)
    target, name = (
        (photo_storage, "process_staged")
        if failure == "processing"
        else (photo_storage, "publish_staged")
        if failure == "publication"
        else (DiarySubmission, "save")
    )
    original = getattr(target, name)
    calls = 0

    def fail(*args, **kwargs):
        nonlocal calls
        calls += 1
        if failure == "receipt" or calls == 2:
            raise OSError("Synthetic combined save failure")
        return original(*args, **kwargs)

    monkeypatch.setattr(target, name, fail)
    with pytest.raises(OSError):
        capture(
            user,
            action,
            uploads=[image_upload()],
            planting_uploads=[image_upload(format="PNG")],
            submission_key=key,
        )
    assert (
        not DiaryEntry.objects.exists()
        and not Planting.objects.exists()
        and not Photo.objects.exists()
    )
    monkeypatch.setattr(target, name, original)
    saved = capture(
        user,
        action,
        uploads=[image_upload()],
        planting_uploads=[image_upload(format="PNG")],
        submission_key=key,
    )
    assert not capture(
        user,
        action,
        uploads=[image_upload()],
        planting_uploads=[image_upload(format="PNG")],
        submission_key=key,
    ).created
    assert saved.entry.photos.count() == 1 and Photo.objects.count() == 2


def test_competing_cycle_captures_accept_one_original_version(user, members):
    barrier = Barrier(2)
    actions = [status_action(members), status_action(members, "ongoing")]

    def write(action):
        close_old_connections()
        try:
            barrier.wait(timeout=10)
            try:
                capture(user, action)
                return "saved"
            except RegisterConflict:
                return "conflict"
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(write, actions)) == ["conflict", "saved"]
    assert DiaryEntry.objects.count() == DiarySubmission.objects.count() == 1


def test_photo_limits_apply_per_owner_with_shared_byte_budget(
    user, planting_catalog, image_upload, settings, client
):
    action = NewPlantingAction(crop=planting_catalog[0].pk)
    settings.PHOTO_MAX_COUNT = 2
    with pytest.raises(ValidationError):
        capture(user, action, planting_uploads=[image_upload() for _ in range(3)])
    settings.PHOTO_MAX_TOTAL_BYTES = image_upload().size + 1
    with pytest.raises(ValidationError):
        capture(user, action, uploads=[image_upload()], planting_uploads=[image_upload()])
    settings.PHOTO_MAX_TOTAL_BYTES = 80 * 1024 * 1024
    client.force_login(user)
    response = client.post(
        reverse("diary:capture"),
        {
            "submission_key": uuid4(),
            "date": "2026-01-02",
            "body": "",
            "capture_mode": "quick",
            "planting_action": "new",
            "planting-crop": action.crop,
            "planting-start_year": 2026,
            "planting-status": "ongoing",
            "planting-started_on": "2026-01-02",
            "planting-lifespan": "annual",
            "library": [image_upload(), image_upload()],
            "planting-photos": [image_upload(), image_upload()],
        },
    )
    assert response.status_code == 302
    assert Photo.objects.count() == 4


@pytest.mark.parametrize("hx", [False, True])
@pytest.mark.parametrize(
    "observation_count,planting_count,excess_bytes",
    [(6, 6, False), (10, 10, False), (11, 10, False), (10, 11, False), (6, 6, True)],
)
def test_combined_http_upload_boundaries(
    client,
    user,
    planting_catalog,
    image_upload,
    settings,
    hx,
    observation_count,
    planting_count,
    excess_bytes,
):
    if excess_bytes:
        # Either owner's files fit separately; their combined upload exceeds the budget.
        settings.PHOTO_MAX_TOTAL_BYTES = (
            max(observation_count, planting_count) * image_upload().size
        )
    key = uuid4()
    client.force_login(user)
    client.cookies["django_language"] = "en"
    response = client.post(
        reverse("diary:capture"),
        {
            "submission_key": key,
            "date": "2026-01-02",
            "body": "Combined upload boundary",
            "capture_mode": "quick",
            "planting_action": "new",
            "planting-crop": planting_catalog[0].pk,
            "planting-start_year": 2026,
            "planting-status": "ongoing",
            "planting-started_on": "2026-01-02",
            "planting-lifespan": "annual",
            "library": [image_upload() for _ in range(observation_count)],
            "planting-photos": [image_upload() for _ in range(planting_count)],
        },
        **({"HTTP_HX_REQUEST": "true"} if hx else {}),
    )
    valid = max(observation_count, planting_count) <= settings.PHOTO_MAX_COUNT and not excess_bytes
    if valid:
        assert response.status_code == (200 if hx else 302)
        assert DiaryEntry.objects.get().photos.count() == observation_count
        assert Planting.objects.get().photos.count() == planting_count
        assert DiarySubmission.objects.get().key == key
        assert DiaryEntry.objects.get().links.get().planting_id == Planting.objects.get().pk
    else:
        assert response.status_code == 422
        message = "total upload limit" if excess_bytes else "Too many photos"
        assert message in response.text and "Nothing was saved." in response.text
        form = response.context["form" if hx else "capture_form"]
        assert str(form["submission_key"].value()) == str(key)
        assert not any(
            model.objects.exists()
            for model in (DiaryEntry, DiarySubmission, Planting, PlantingCycle, Photo)
        )


def test_legacy_unknown_dates_remain_unknown_without_a_status_change(user, members):
    one = members[0]
    with validated_write():
        cycle = PlantingCycle.objects.get(pk=one.cycle_id)
        cycle.status = "ongoing"
        cycle.started_on = None
        cycle.save()
    capture(
        user,
        CycleStatusAction(
            planting=one.pk, expected_updated_at=cycle.updated_at, status="ongoing", started_on=None
        ),
    )
    cycle.refresh_from_db()
    assert cycle.started_on is None


def test_standalone_completion_http_member_versions_and_clearing(client, user, members):
    one, two = members
    cycle = one.cycle
    cycle = transition_cycle(
        actor=user,
        pk=cycle.pk,
        action="start",
        date=date(2024, 3, 1),
        expected_updated_at=cycle.updated_at,
    ).record
    client.force_login(user)
    url = reverse("garden:cycle-complete", args=[cycle.pk])
    page = client.get(url)
    form = page.context["form"]
    values = {field.html_name: field.value() or "" for field in form}
    response = client.post(
        url,
        {
            **values,
            "date": "2026-01-02",
            f"evaluation_{one.pk}": "",
            f"evaluation_{two.pk}": "New result",
        },
    )
    assert response.status_code == 302
    one.refresh_from_db()
    two.refresh_from_db()
    assert (one.evaluation, two.evaluation) == ("", "New result")


def test_combined_pages_media_and_original_download_authorization(
    client, user, other_user, planting_catalog, image_upload
):
    entry = capture(
        user,
        NewPlantingAction(crop=planting_catalog[0].pk),
        uploads=[image_upload()],
        planting_uploads=[image_upload(format="PNG")],
    ).entry
    planting = entry.links.get().planting
    photos = list(Photo.objects.all())
    urls = [entry.get_absolute_url(), planting.get_absolute_url()]
    urls += [
        url
        for photo in photos
        for url in (
            photo.get_absolute_url(),
            photo.original_url,
            photo.display_url,
            photo.thumbnail_url,
        )
    ]
    for url in urls:
        assert client.get(url).status_code == 302
    client.force_login(other_user)
    for url in urls:
        assert client.get(url).status_code == 200
    response = client.get(photos[0].original_url)
    assert response["Content-Disposition"].startswith("attachment;")


def test_cycle_action_preserves_categories_and_entry_edits_do_not_repeat_events(user, members):
    from diary.services import update_entry
    from garden.services.cycles import create_planting_category

    one = members[0]
    category = create_planting_category(actor=user, name="Trial").record
    cycle = PlantingCycle.objects.get(pk=one.cycle_id)
    edit_cycle(
        actor=user,
        pk=cycle.pk,
        status="planned",
        category_ids=[category.pk],
        expected_updated_at=cycle.updated_at,
    )
    entry = capture(user, PlantingEventAction(plantings=(one.pk,), kind="sowing")).entry
    update_entry(
        actor=user,
        pk=entry.pk,
        date=entry.date,
        body="Edited observation",
        links=(),
        expected_updated_at=entry.updated_at,
    )
    assert PlantingEvent.objects.count() == 1
    capture(user, status_action(members))
    cycle.refresh_from_db()
    assert list(cycle.categories.values_list("pk", flat=True)) == [category.pk]


@pytest.mark.parametrize("action", ["new", "event"])
@pytest.mark.parametrize("override", [False, True])
def test_native_date_defaults_follow_backdated_diary_date(
    client, user, members, planting_catalog, action, override
):
    client.force_login(user)
    values = {
        "submission_key": uuid4(),
        "date": "2025-12-31",
        "default_date": "2026-01-10",
        "body": "Backdated native observation",
        "capture_mode": "quick",
        "planting_action": action,
    }
    actual = "2025-12-15" if override else "2026-01-10"
    if action == "new":
        values.update(
            {
                "planting-crop": planting_catalog[0].pk,
                "planting-status": "ongoing",
                "planting-start_year": "2026",
                "planting-started_on": actual,
                "planting-lifespan": "annual",
            }
        )
    else:
        values.update(
            {
                "action_plantings": [members[0].pk],
                "event-kind": "sowing",
                "event-actual_date": actual,
            }
        )
    response = client.post(reverse("diary:capture"), values)
    assert response.status_code == 302
    expected = date(2025, 12, 15) if override else date(2025, 12, 31)
    if action == "new":
        planting = DiaryEntry.objects.get().links.get().planting
        assert planting.start_year == 2025 and planting.cycle.started_on == expected
    else:
        assert PlantingEvent.objects.get().actual_date == expected


def test_a_new_planting_can_carry_its_first_event(user, planting_catalog):
    crop = planting_catalog[0]
    action = NewPlantingAction(
        crop=crop.pk, event_kind="sowing", event_note="Synthetic first event"
    )
    result = capture(user, action)
    planting = Planting.objects.get()
    event = planting.events.get()
    assert (event.kind, event.actual_date, event.note) == (
        "sowing",
        date(2026, 1, 2),
        "Synthetic first event",
    )
    assert result.entry.events.get().event_id == event.pk


def test_a_retried_first_event_is_neither_duplicated_nor_relinked(user, planting_catalog):
    crop = planting_catalog[0]
    action = NewPlantingAction(
        crop=crop.pk, event_kind="sowing", event_planned_date=date(2026, 1, 5)
    )
    key = uuid4()
    first = capture(user, action, submission_key=key)
    replay = capture(user, action, submission_key=key)
    assert first.created is True and replay.created is False
    assert replay.entry.pk == first.entry.pk
    assert Planting.objects.count() == PlantingEvent.objects.count() == 1
    assert DiaryEntry.objects.get().events.get().event_id == PlantingEvent.objects.get().pk


def test_a_first_event_keeps_the_older_action_fingerprint_when_absent(user, planting_catalog):
    from diary.actions import action_payload, normalize_action

    crop = planting_catalog[0]
    without = normalize_action(NewPlantingAction(crop=crop.pk), date(2026, 1, 2))
    assert "event" not in action_payload(without, ())
    with_event = normalize_action(
        NewPlantingAction(crop=crop.pk, event_kind="sowing"), date(2026, 1, 2)
    )
    assert action_payload(with_event, ())["event"]["kind"] == "sowing"


def test_capture_accepts_a_first_event_for_a_new_planting(client, user, planting_catalog):
    client.force_login(user)
    response = client.post(
        reverse("diary:capture"),
        {
            "submission_key": str(uuid4()),
            "date": "2026-01-02",
            "body": "Synthetic first sowing",
            "capture_mode": "quick",
            "planting_action": "new",
            "planting-crop": planting_catalog[0].pk,
            "planting-start_year": 2026,
            "planting-status": "ongoing",
            "planting-started_on": "2026-01-02",
            "planting-lifespan": "annual",
            "first_event-kind": "sowing",
            "first_event-note": "Synthetic first event",
        },
    )
    assert response.status_code == 302
    event = PlantingEvent.objects.get()
    assert event.note == "Synthetic first event"
    assert DiaryEntry.objects.get().events.get().event_id == event.pk


@pytest.mark.parametrize("override", [False, True])
def test_a_first_event_follows_the_backdated_diary_date(client, user, planting_catalog, override):
    client.force_login(user)
    actual = "2025-12-15" if override else "2026-01-10"
    response = client.post(
        reverse("diary:capture"),
        {
            "submission_key": uuid4(),
            "date": "2025-12-31",
            "default_date": "2026-01-10",
            "body": "Backdated sowing",
            "capture_mode": "quick",
            "planting_action": "new",
            "planting-crop": planting_catalog[0].pk,
            "planting-status": "ongoing",
            "planting-start_year": "2026",
            "planting-started_on": "2026-01-10",
            "planting-lifespan": "annual",
            "first_event-kind": "sowing",
            "first_event-actual_date": actual,
        },
    )
    assert response.status_code == 302
    expected = date(2025, 12, 15) if override else date(2025, 12, 31)
    assert PlantingEvent.objects.get().actual_date == expected


def test_an_invalid_first_event_names_the_field_in_the_summary(client, user, planting_catalog):
    client.force_login(user)
    response = client.post(
        reverse("diary:capture"),
        {
            "submission_key": str(uuid4()),
            "date": "2026-01-02",
            "body": "Synthetic first sowing",
            "capture_mode": "quick",
            "planting_action": "new",
            "planting-crop": planting_catalog[0].pk,
            "planting-start_year": 2026,
            "planting-status": "ongoing",
            "planting-started_on": "2026-01-02",
            "planting-lifespan": "annual",
            "first_event-kind": "sowing",
            "first_event-actual_date": "not-a-date",
        },
        HTTP_HX_REQUEST="true",
    )
    assert response.status_code == 422
    assert b'data-field-errors="first_event-actual_date"' in response.content
    assert Planting.objects.count() == 0


def test_one_event_action_records_the_same_event_for_every_selected_planting(user, event_plantings):
    note = "Synthetic shared note"
    result = capture(
        user,
        PlantingEventAction(
            plantings=tuple(planting.pk for planting in event_plantings),
            kind="harvest_start",
            planned_date=date(2026, 1, 5),
            note=note,
        ),
    )
    events = list(PlantingEvent.objects.order_by("pk"))
    assert len(events) == 3
    assert {
        (event.kind, event.note, event.planned_date, event.actual_date) for event in events
    } == {("harvest_start", note, date(2026, 1, 5), date(2026, 1, 2))}
    assert {event.planting_id for event in events} == {planting.pk for planting in event_plantings}
    assert set(result.entry.events.values_list("event_id", "planting_id")) == {
        (event.pk, event.planting_id) for event in events
    }
    assert result.entry.events.count() == 3
    assert set(result.entry.links.values_list("planting_id", flat=True)) == {
        planting.pk for planting in event_plantings
    }
    assert result.entry.links.count() == 3


def test_a_duplicate_planting_in_an_event_action_is_rejected_before_writing(user, event_plantings):
    one, two, _other = event_plantings
    with pytest.raises(ValidationError):
        capture(
            user,
            PlantingEventAction(plantings=(one.pk, one.pk, two.pk), kind="sowing"),
        )
    assert not DiaryEntry.objects.exists() and not DiarySubmission.objects.exists()
    assert not PlantingEvent.objects.exists()


def test_an_event_action_without_plantings_is_rejected_before_writing(user):
    with pytest.raises(ValidationError):
        capture(user, PlantingEventAction(plantings=(), kind="sowing"))
    assert not DiaryEntry.objects.exists() and not DiarySubmission.objects.exists()
    assert not PlantingEvent.objects.exists()


def capture_actions(user, actions, **kwargs):
    """Save several typed actions in one capture through the multi-action call shape."""
    return create_entry(
        author=user,
        date=kwargs.pop("date", date(2026, 1, 2)),
        body=kwargs.pop("body", "Synthetic observation"),
        uploads=kwargs.pop("uploads", ()),
        submission_key=kwargs.pop("submission_key", uuid4()),
        actions=actions,
        action_uploads=kwargs.pop("action_uploads", None),
        **kwargs,
    )


def test_two_event_actions_in_one_save_link_both_plantings(user, event_plantings):
    one, two, _other = event_plantings
    result = capture_actions(
        user,
        [
            PlantingEventAction(plantings=(one.pk,), kind="sowing"),
            PlantingEventAction(plantings=(two.pk,), kind="replanting"),
        ],
    )
    assert result.created
    events = list(PlantingEvent.objects.order_by("pk"))
    assert len(events) == 2
    assert {event.planting_id for event in events} == {one.pk, two.pk}
    assert {event.kind for event in events} == {"sowing", "replanting"}
    entry = result.entry
    assert set(entry.links.values_list("planting_id", flat=True)) == {one.pk, two.pk}
    assert set(entry.events.values_list("planting_id", flat=True)) == {one.pk, two.pk}


def test_a_new_planting_and_an_event_action_in_one_save(user, planting_catalog, event_plantings):
    crop = planting_catalog[0]
    existing = event_plantings[0]
    before = Planting.objects.count()
    result = capture_actions(
        user,
        [
            NewPlantingAction(crop=crop.pk),
            PlantingEventAction(plantings=(existing.pk,), kind="sowing"),
        ],
    )
    assert Planting.objects.count() == before + 1
    created = Planting.objects.order_by("-pk").first()
    assert created.crop_id == crop.pk
    entry = result.entry
    assert set(entry.links.values_list("planting_id", flat=True)) == {created.pk, existing.pk}
    event = PlantingEvent.objects.get()
    assert event.planting_id == existing.pk
    assert entry.events.get().event_id == event.pk


def test_a_new_planting_block_keeps_its_own_photos_in_a_combined_save(
    user, planting_catalog, event_plantings, image_upload
):
    crop = planting_catalog[0]
    existing = event_plantings[0]
    result = capture_actions(
        user,
        [
            NewPlantingAction(crop=crop.pk),
            PlantingEventAction(plantings=(existing.pk,), kind="sowing"),
        ],
        uploads=[image_upload()],
        action_uploads=[[image_upload(format="PNG")], []],
    )
    created = Planting.objects.order_by("-pk").first()
    assert created.photos.count() == 1
    assert result.entry.photos.count() == 1
    assert Photo.objects.count() == 2
    assert all(
        sum(
            getattr(photo, field) is not None
            for field in ("entry_id", "planting_id", "area_id", "variety_id", "category_id")
        )
        == 1
        for photo in Photo.objects.all()
    )


def test_a_failing_second_action_rolls_back_everything_and_an_identical_retry_succeeds(
    user, planting_catalog, event_plantings, monkeypatch
):
    from diary import services

    crop = planting_catalog[0]
    one, _two, _other = event_plantings
    key = uuid4()
    actions = [
        NewPlantingAction(crop=crop.pk),
        PlantingEventAction(plantings=(one.pk,), kind="sowing"),
    ]
    original = services.execute_action
    calls = 0

    def fail_second(action, rows):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("Synthetic second action failure")
        return original(action, rows)

    monkeypatch.setattr(services, "execute_action", fail_second)
    with pytest.raises(OSError):
        capture_actions(user, actions, submission_key=key)
    assert (
        not DiaryEntry.objects.exists()
        and not DiarySubmission.objects.exists()
        and not PlantingEvent.objects.exists()
        and not Photo.objects.exists()
    )
    assert Planting.objects.count() == 3
    monkeypatch.setattr(services, "execute_action", original)
    saved = capture_actions(user, actions, submission_key=key)
    assert saved.created
    assert saved.entry.links.count() == 2
    replay = capture_actions(user, actions, submission_key=key)
    assert not replay.created and replay.entry.pk == saved.entry.pk
    assert Planting.objects.count() == 4
    assert PlantingEvent.objects.count() == 1
    assert DiaryEntry.objects.count() == 1


def test_several_actions_replay_and_a_changed_payload_conflicts(user, event_plantings):
    one, two, _other = event_plantings
    key = uuid4()
    actions = [
        PlantingEventAction(plantings=(one.pk,), kind="sowing"),
        PlantingEventAction(plantings=(two.pk,), kind="replanting"),
    ]
    first = capture_actions(user, actions, submission_key=key)
    replay = capture_actions(user, actions, submission_key=key)
    assert first.created and not replay.created
    assert replay.entry.pk == first.entry.pk
    assert DiaryEntry.objects.count() == 1
    assert PlantingEvent.objects.count() == 2
    with pytest.raises(SubmissionConflict):
        capture_actions(
            user,
            [actions[0], PlantingEventAction(plantings=(two.pk,), kind="sowing")],
            submission_key=key,
        )
    assert DiaryEntry.objects.count() == 1
    assert PlantingEvent.objects.count() == 2


def test_the_same_planting_in_two_actions_is_rejected(user, event_plantings):
    one, two, _other = event_plantings
    # Pin the language: the message text is translated once catalogued.
    with translation.override("en"), pytest.raises(ValidationError, match="one action block"):
        capture_actions(
            user,
            [
                PlantingEventAction(plantings=(one.pk,), kind="sowing"),
                PlantingEventAction(plantings=(one.pk, two.pk), kind="replanting"),
            ],
        )
    assert not DiaryEntry.objects.exists() and not DiarySubmission.objects.exists()
    assert not PlantingEvent.objects.exists()


def test_several_actions_are_fingerprinted_as_an_actions_list(user, event_plantings):
    from diary.actions import action_payload, normalize_action
    from diary.services import payload_fingerprint

    one, two, _other = event_plantings
    day = date(2026, 1, 2)
    actions = [
        PlantingEventAction(plantings=(one.pk,), kind="sowing"),
        PlantingEventAction(plantings=(two.pk,), kind="replanting"),
    ]
    result = capture_actions(user, actions, date=day, body="Synthetic fingerprint")
    payloads = [action_payload(normalize_action(action, day), ()) for action in actions]
    expected = payload_fingerprint(day, "Synthetic fingerprint", (), (), actions=payloads)
    receipt = DiarySubmission.objects.get(entry=result.entry)
    assert receipt.payload_sha256 == expected
    # The single-action key is not used, so the shapes never collide.
    single = payload_fingerprint(day, "Synthetic fingerprint", (), (), action=payloads[0])
    assert receipt.payload_sha256 != single


def test_a_single_action_keeps_the_legacy_fingerprint_through_the_actions_call(
    user, planting_catalog
):
    crop = planting_catalog[0]
    action = NewPlantingAction(crop=crop.pk)
    day = date(2026, 1, 2)
    legacy = capture(user, action, date=day)
    listed = capture_actions(user, [action], date=day)
    legacy_hash = DiarySubmission.objects.get(entry=legacy.entry).payload_sha256
    listed_hash = DiarySubmission.objects.get(entry=listed.entry).payload_sha256
    assert legacy_hash == listed_hash


def test_http_two_event_blocks_save_and_replay_together(client, user, event_plantings):
    one, two, _other = event_plantings
    client.force_login(user)
    data = {
        "submission_key": str(uuid4()),
        "date": "2026-01-02",
        "body": "Synthetic two blocks",
        "planting_action": "event",
        "action_plantings": [one.pk],
        "event-kind": "sowing",
        "event-actual_date": "2026-01-02",
        "block1-planting_action": "event",
        "block1-action_plantings": [two.pk],
        "block1-event-kind": "replanting",
        "block1-event-actual_date": "2026-01-02",
    }
    response = client.post(reverse("diary:capture"), data)
    assert response.status_code == 302
    entry = DiaryEntry.objects.get()
    assert set(entry.links.values_list("planting_id", flat=True)) == {one.pk, two.pk}
    assert PlantingEvent.objects.count() == 2
    assert entry.events.count() == 2
    replay = client.post(reverse("diary:capture"), data)
    assert replay.status_code == 302
    assert DiaryEntry.objects.count() == 1
    assert PlantingEvent.objects.count() == 2
    changed = client.post(reverse("diary:capture"), {**data, "block1-event-kind": "sowing"})
    assert changed.status_code == 409
    assert DiaryEntry.objects.count() == 1
    assert PlantingEvent.objects.count() == 2


def test_http_a_new_planting_block_and_an_event_block_save_together(
    client, user, planting_catalog, event_plantings
):
    crop = planting_catalog[0]
    existing = event_plantings[0]
    client.force_login(user)
    before = Planting.objects.count()
    response = client.post(
        reverse("diary:capture"),
        {
            "submission_key": str(uuid4()),
            "date": "2026-01-02",
            "body": "Synthetic new plus event",
            "planting_action": "new",
            "planting-crop": crop.pk,
            "planting-start_year": 2026,
            "planting-status": "ongoing",
            "planting-started_on": "2026-01-02",
            "planting-lifespan": "annual",
            "block1-planting_action": "event",
            "block1-action_plantings": [existing.pk],
            "block1-event-kind": "sowing",
            "block1-event-actual_date": "2026-01-02",
        },
    )
    assert response.status_code == 302
    assert Planting.objects.count() == before + 1
    created = Planting.objects.order_by("-pk").first()
    entry = DiaryEntry.objects.get()
    assert set(entry.links.values_list("planting_id", flat=True)) == {created.pk, existing.pk}
    assert PlantingEvent.objects.get().planting_id == existing.pk


def test_http_the_same_planting_in_two_blocks_is_rejected(client, user, event_plantings):
    one, _two, _other = event_plantings
    client.force_login(user)
    response = client.post(
        reverse("diary:capture"),
        {
            "submission_key": str(uuid4()),
            "date": "2026-01-02",
            "body": "Synthetic duplicate planting",
            "planting_action": "event",
            "action_plantings": [one.pk],
            "event-kind": "sowing",
            "event-actual_date": "2026-01-02",
            "block1-planting_action": "event",
            "block1-action_plantings": [one.pk],
            "block1-event-kind": "replanting",
            "block1-event-actual_date": "2026-01-02",
        },
    )
    assert response.status_code == 422
    form = response.context["capture_form"]
    assert form.errors["block1-action_plantings"]
    assert not DiaryEntry.objects.exists()
    assert not PlantingEvent.objects.exists()


def test_http_an_event_block_and_a_cycle_block_on_the_same_planting_are_rejected(
    client, user, event_plantings
):
    one, _two, _other = event_plantings
    cycle = PlantingCycle.objects.get(pk=one.cycle_id)
    client.force_login(user)
    response = client.post(
        reverse("diary:capture"),
        {
            "submission_key": str(uuid4()),
            "date": "2026-01-02",
            "body": "Synthetic mixed duplicate planting",
            "planting_action": "event",
            "action_plantings": [one.pk],
            "event-kind": "sowing",
            "event-actual_date": "2026-01-02",
            "block1-planting_action": "cycle",
            "block1-action_planting": one.pk,
            "block1-cycle-status": "ongoing",
            "block1-cycle-started_on": "2026-01-02",
            "block1-cycle-expected_updated_at": cycle.updated_at.isoformat(),
        },
    )
    assert response.status_code == 422
    form = response.context["capture_form"]
    # The duplicate is named on the offending block, not as a form-wide message.
    assert form.errors["block1-action_planting"]
    assert not form.non_field_errors()
    assert not DiaryEntry.objects.exists()
    assert not DiarySubmission.objects.exists()
    assert not PlantingEvent.objects.exists()


def test_http_a_legacy_event_block_and_an_event_block_on_the_same_planting_are_rejected(
    client, user, event_plantings
):
    one, two, _other = event_plantings
    client.force_login(user)
    response = client.post(
        reverse("diary:capture"),
        {
            "submission_key": str(uuid4()),
            "date": "2026-01-02",
            "body": "Synthetic legacy duplicate planting",
            # A page loaded before one save could record several plantings submits this field.
            "planting_action": "event",
            "action_planting": one.pk,
            "event-kind": "sowing",
            "event-actual_date": "2026-01-02",
            "block1-planting_action": "event",
            "block1-action_plantings": [one.pk, two.pk],
            "block1-event-kind": "replanting",
            "block1-event-actual_date": "2026-01-02",
        },
    )
    assert response.status_code == 422
    form = response.context["capture_form"]
    assert form.errors["block1-action_plantings"]
    assert not form.non_field_errors()
    assert not DiaryEntry.objects.exists()
    assert not PlantingEvent.objects.exists()


def test_http_a_cycle_conflict_is_routed_to_the_offending_block(client, user, members):
    one, two = members
    client.force_login(user)
    response = client.post(
        reverse("diary:capture"),
        {
            "submission_key": str(uuid4()),
            "date": "2026-01-02",
            "body": "Synthetic conflict routing",
            "planting_action": "event",
            "action_plantings": [one.pk],
            "event-kind": "sowing",
            "event-actual_date": "2026-01-02",
            "block1-planting_action": "cycle",
            "block1-action_planting": two.pk,
            "block1-cycle-status": "ongoing",
            "block1-cycle-started_on": "2026-01-02",
            # A stale version conflicts only when the block executes, after the form validated.
            "block1-cycle-expected_updated_at": "2020-01-01T00:00:00+00:00",
        },
    )
    assert response.status_code == 409
    form = response.context["capture_form"]
    assert form.errors["block1-action_planting"]
    assert not form.non_field_errors()
    assert not DiaryEntry.objects.exists()
    assert not DiarySubmission.objects.exists()
    assert not PlantingEvent.objects.exists()


def test_http_a_failing_second_block_rolls_back_the_first(client, user, members):
    one, two = members
    client.force_login(user)
    response = client.post(
        reverse("diary:capture"),
        {
            "submission_key": str(uuid4()),
            "date": "2026-01-02",
            "body": "Synthetic rollback",
            "planting_action": "event",
            "action_plantings": [one.pk],
            "event-kind": "sowing",
            "event-actual_date": "2026-01-02",
            "block1-planting_action": "cycle",
            "block1-action_planting": two.pk,
            "block1-cycle-status": "ongoing",
            "block1-cycle-started_on": "2026-01-02",
            "block1-cycle-expected_updated_at": "2020-01-01T00:00:00+00:00",
        },
    )
    assert response.status_code == 409
    assert not DiaryEntry.objects.exists()
    assert not DiarySubmission.objects.exists()
    assert not PlantingEvent.objects.exists()


def test_http_a_failed_post_exposes_every_submitted_block(client, user, event_plantings):
    one, two, _other = event_plantings
    client.force_login(user)
    response = client.post(
        reverse("diary:capture"),
        {
            "submission_key": str(uuid4()),
            "date": "2026-01-02",
            "body": "Synthetic exposed blocks",
            "planting_action": "event",
            "action_plantings": [one.pk],
            "event-kind": "sowing",
            "event-actual_date": "2026-01-02",
            "block1-planting_action": "event",
            "block1-action_plantings": [two.pk],
            "block1-event-kind": "not-a-kind",
            "block1-event-actual_date": "2026-01-02",
        },
    )
    assert response.status_code == 422
    form = response.context["capture_form"]
    assert [block.index for block in form.action_blocks] == [0, 1]
    assert form.action_blocks[0].prefix == ""
    assert form.action_blocks[1].prefix == "block1-"
    assert form.action_blocks[1].event_form.errors["kind"]
    assert not DiaryEntry.objects.exists()
    assert not PlantingEvent.objects.exists()


def test_http_load_details_fill_an_additional_blocks_cycle_fields(client, user, members):
    one, two = members
    client.force_login(user)
    response = client.post(
        reverse("diary:capture"),
        {
            "submission_key": str(uuid4()),
            "date": "2026-01-02",
            "body": "Synthetic load details",
            "planting_action": "event",
            "action_plantings": [one.pk],
            "event-kind": "sowing",
            "event-actual_date": "2026-01-02",
            "block1-planting_action": "cycle",
            "block1-action_planting": two.pk,
            "choose_action": "1",
            "choose_action_block": "1",
        },
        HTTP_HX_REQUEST="true",
    )
    assert response.status_code == 200
    cycle_form = response.context["form"]
    assert cycle_form.prefix == "block1-cycle"
    cycle = PlantingCycle.objects.get(pk=two.cycle_id)
    assert cycle_form["status"].value() == cycle.status
    assert cycle_form["expected_updated_at"].value() == cycle.updated_at.isoformat()
    assert not DiaryEntry.objects.exists()


def new_planting_block(prefix, crop, photos=(), label=""):
    """POST fields for one "start a new planting" action block; block 0 is unprefixed."""
    data = {
        f"{prefix}planting_action": "new",
        f"{prefix}planting-crop": crop.pk,
        f"{prefix}planting-start_year": 2026,
        f"{prefix}planting-status": "ongoing",
        f"{prefix}planting-started_on": "2026-01-02",
        f"{prefix}planting-lifespan": "annual",
    }
    if label:
        data[f"{prefix}planting-label"] = label
    if photos:
        data[f"{prefix}planting-photos"] = photos
    return data


def test_http_two_new_planting_blocks_each_with_photos_up_to_the_owner_limit_save(
    client, user, planting_catalog, image_upload, settings
):
    settings.PHOTO_MAX_COUNT = 2
    crop = planting_catalog[0]
    client.force_login(user)
    client.cookies["django_language"] = "en"
    response = client.post(
        reverse("diary:capture"),
        {
            "submission_key": str(uuid4()),
            "date": "2026-01-02",
            "body": "Synthetic two plantings with photos",
            **new_planting_block(
                "", crop, [image_upload(), image_upload()], label="Synthetic first planting"
            ),
            **new_planting_block(
                "block1-",
                crop,
                [image_upload(), image_upload()],
                label="Synthetic second planting",
            ),
        },
    )
    assert response.status_code == 302
    plantings = list(Planting.objects.order_by("pk"))
    assert len(plantings) == 2
    assert [planting.photos.count() for planting in plantings] == [2, 2]
    assert Photo.objects.count() == 4
    entry = DiaryEntry.objects.get()
    assert set(entry.links.values_list("planting_id", flat=True)) == {
        planting.pk for planting in plantings
    }
    assert entry.photos.count() == 0


def test_http_exceeding_one_blocks_photo_count_is_refused_without_saving(
    client, user, planting_catalog, image_upload, settings
):
    settings.PHOTO_MAX_COUNT = 2
    crop = planting_catalog[0]
    client.force_login(user)
    client.cookies["django_language"] = "en"
    response = client.post(
        reverse("diary:capture"),
        {
            "submission_key": str(uuid4()),
            "date": "2026-01-02",
            "body": "Synthetic too many block photos",
            **new_planting_block("", crop, [image_upload(), image_upload()]),
            **new_planting_block("block1-", crop, [image_upload() for _ in range(3)]),
        },
    )
    assert response.status_code == 422
    assert "Too many photos were selected. Nothing was saved." in response.text
    assert not DiaryEntry.objects.exists()
    assert not DiarySubmission.objects.exists()
    assert not Planting.objects.exists()
    assert not Photo.objects.exists()


def test_http_the_shared_byte_budget_spans_all_blocks(
    client, user, planting_catalog, image_upload, settings
):
    crop = planting_catalog[0]
    settings.PHOTO_MAX_TOTAL_BYTES = image_upload().size + 1
    client.force_login(user)
    client.cookies["django_language"] = "en"
    response = client.post(
        reverse("diary:capture"),
        {
            "submission_key": str(uuid4()),
            "date": "2026-01-02",
            "body": "Synthetic shared budget across blocks",
            **new_planting_block("", crop, [image_upload()]),
            **new_planting_block("block1-", crop, [image_upload()]),
        },
    )
    assert response.status_code == 422
    assert "The photos exceed the total upload limit. Nothing was saved." in response.text
    assert not DiaryEntry.objects.exists()
    assert not Planting.objects.exists()
    assert not Photo.objects.exists()


def test_the_shared_byte_budget_spans_action_blocks(user, planting_catalog, image_upload, settings):
    crop = planting_catalog[0]
    settings.PHOTO_MAX_TOTAL_BYTES = image_upload().size + 1
    # Pin the language: the limit message is translated, and HTTP tests with a
    # language cookie leak their activation into this thread.
    with translation.override("en"), pytest.raises(ValidationError, match="total upload limit"):
        capture_actions(
            user,
            [NewPlantingAction(crop=crop.pk), NewPlantingAction(crop=crop.pk)],
            action_uploads=[[image_upload()], [image_upload()]],
        )
    assert not DiaryEntry.objects.exists()
    assert not DiarySubmission.objects.exists()
    assert not Planting.objects.exists()
    assert not Photo.objects.exists()


def test_http_block_zero_photo_buckets_are_unchanged(
    client, user, planting_catalog, image_upload, settings
):
    settings.PHOTO_MAX_COUNT = 2
    crop = planting_catalog[0]
    client.force_login(user)
    client.cookies["django_language"] = "en"
    data = {
        "submission_key": str(uuid4()),
        "date": "2026-01-02",
        "body": "",
        **new_planting_block("", crop, [image_upload(), image_upload()]),
        "library": [image_upload(), image_upload()],
    }
    # Entry photos and block 0's planting photos keep their separate buckets.
    response = client.post(reverse("diary:capture"), data)
    assert response.status_code == 302
    assert Photo.objects.count() == 4
    # A third entry photo overflows the entry bucket although the planting bucket has room.
    data["submission_key"] = str(uuid4())
    data["library"] = [image_upload() for _ in range(3)]
    data["planting-photos"] = [image_upload()]
    response = client.post(reverse("diary:capture"), data)
    assert response.status_code == 422
    assert "Too many photos were selected. Nothing was saved." in response.text
    assert DiaryEntry.objects.count() == 1
    assert Photo.objects.count() == 4


def test_http_more_blocks_than_the_cap_is_refused_without_saving(
    client, user, planting_catalog, settings
):
    settings.DIARY_MAX_ACTION_BLOCKS = 2
    crop = planting_catalog[0]
    client.force_login(user)
    client.cookies["django_language"] = "en"
    data = {
        "submission_key": str(uuid4()),
        "date": "2026-01-02",
        "body": "Synthetic too many action blocks",
        **new_planting_block("", crop, label="Synthetic block zero"),
    }
    for index in (1, 2):
        data.update(new_planting_block(f"block{index}-", crop, label=f"Synthetic block {index}"))
    response = client.post(reverse("diary:capture"), data)
    assert response.status_code == 422
    assert b"planting actions fit in one save" in response.content
    assert not DiaryEntry.objects.exists()
    assert not Planting.objects.exists()
