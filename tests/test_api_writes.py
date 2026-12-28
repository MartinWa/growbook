"""Write operations of the version 1 API.

Every write goes through the same validated service operations the interface uses,
with If-Match optimistic locking on updates and deletes.
"""

from datetime import date
from uuid import uuid4

import pytest
from django.utils.translation import gettext

from core.api_tokens import issue_token
from diary.models import DiaryEntry
from diary.services import create_entry
from garden.models import Crop, GrowingArea, Planting, PlantingEvent, Variety

pytestmark = pytest.mark.django_db(transaction=True)

API = "/api/v1"


@pytest.fixture
def token(user):
    _, secret = issue_token(actor=user, name="Synthetic writer")
    return secret


@pytest.fixture
def crop(user):
    from garden.services.registers import create_crop

    return create_crop(actor=user, name="Synthetic tomato").record


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def write(client, token, method, path, payload=None, if_match=None, headers=None):
    sent = bearer(token)
    if if_match is not None:
        sent["If-Match"] = if_match
    sent.update(headers or {})
    return getattr(client, method)(
        path,
        payload if payload is not None else {},
        content_type="application/json",
        headers=sent,
    )


def version_of(client, token, path):
    response = client.get(path, headers=bearer(token))
    assert response.status_code == 200
    return response.json()["updated_at"]


# Crops: the smallest full create/update/delete cycle


def test_create_read_update_delete_a_crop(client, token):
    created = write(client, token, "post", f"{API}/crops/", {"name": "Synthetic API crop"})
    assert created.status_code == 201
    body = created.json()
    assert body["name"] == "Synthetic API crop"
    assert body["archived"] is False
    pk = body["id"]

    detail = f"{API}/crops/{pk}/"
    assert client.get(detail, headers=bearer(token)).json()["name"] == "Synthetic API crop"

    updated = write(
        client,
        token,
        "patch",
        detail,
        {"notes": "edited via API"},
        if_match=version_of(client, token, detail),
    )
    assert updated.status_code == 200
    assert updated.json()["notes"] == "edited via API"
    assert updated.json()["name"] == "Synthetic API crop"

    archived = write(
        client,
        token,
        "patch",
        detail,
        {"archived": True},
        if_match=version_of(client, token, detail),
    )
    assert archived.status_code == 200
    assert archived.json()["archived"] is True
    assert Crop.objects.get(pk=pk).is_archived is True

    deleted = write(client, token, "delete", detail, if_match=version_of(client, token, detail))
    assert deleted.status_code == 204
    assert not Crop.objects.filter(pk=pk).exists()
    assert client.get(detail, headers=bearer(token)).status_code == 404


def test_update_and_delete_require_if_match(client, token):
    write(client, token, "post", f"{API}/crops/", {"name": "Synthetic versioned crop"})
    detail = f"{API}/crops/{Crop.objects.get(name='Synthetic versioned crop').pk}/"

    for method in ("put", "patch", "delete"):
        response = write(client, token, method, detail, {"name": "x"})
        assert response.status_code == 428, method
        assert response.json()["detail"]

    stale = write(
        client, token, "patch", detail, {"notes": "x"}, if_match="2020-01-01T00:00:00+01:00"
    )
    assert stale.status_code == 409
    assert stale.json()["detail"]

    malformed = write(client, token, "patch", detail, {"notes": "x"}, if_match="not-a-date")
    assert malformed.status_code == 400


def test_write_to_an_unknown_record_is_a_json_404(client, token):
    for method in ("put", "patch", "delete"):
        response = write(
            client,
            token,
            method,
            f"{API}/crops/999999/",
            {"name": "x"},
            if_match="2026-01-01T00:00:00+01:00",
        )
        assert response.status_code == 404, method
        assert response.json()["detail"]


def test_invalid_and_duplicate_payloads_are_400_with_field_errors(client, crop, token):
    missing = write(client, token, "post", f"{API}/crops/", {})
    assert missing.status_code == 400
    assert "name" in missing.json()

    duplicate = write(client, token, "post", f"{API}/crops/", {"name": crop.name})
    assert duplicate.status_code == 400
    assert duplicate.json()["name"]


def test_writes_need_a_credential(client, crop):

    detail = f"{API}/crops/{crop.pk}/"
    assert write(client, None, "post", f"{API}/crops/", {"name": "Anonymous"}).status_code == 401
    for method in ("put", "patch", "delete"):
        response = getattr(client, method)(detail, {}, content_type="application/json")
        assert response.status_code == 401, method
    assert Crop.objects.filter(name="Anonymous").count() == 0


# The other writable collections


def test_variety_area_planting_event_and_observation_roundtrip(client, token, crop):

    variety = write(
        client,
        token,
        "post",
        f"{API}/varieties/",
        {"crop": crop.pk, "name": "Synthetic API variety"},
    )
    assert variety.status_code == 201
    variety_pk = variety.json()["id"]

    area = write(
        client, token, "post", f"{API}/areas/", {"name": "Synthetic API bed", "area_type": "bed"}
    )
    assert area.status_code == 201
    area_pk = area.json()["id"]

    planting = write(
        client,
        token,
        "post",
        f"{API}/plantings/",
        {
            "crop": crop.pk,
            "start_year": 2026,
            "variety": variety_pk,
            "area": area_pk,
            "quantity": 3,
        },
    )
    assert planting.status_code == 201
    planting_pk = planting.json()["id"]
    assert planting.json()["quantity"] == 3

    event = write(
        client,
        token,
        "post",
        f"{API}/events/",
        {
            "planting": planting_pk,
            "kind": "sowing",
            "planned_date": "2026-03-01",
            "note": "indoors",
        },
    )
    assert event.status_code == 201
    event_pk = event.json()["id"]

    observation = write(
        client,
        token,
        "post",
        f"{API}/observations/",
        {
            "date": "2026-11-27",
            "body": "Sown indoors.",
            "title": "Sowing",
            "links": [{"type": "crop", "id": crop.pk}, {"type": "planting", "id": planting_pk}],
        },
    )
    assert observation.status_code == 201
    observation_pk = observation.json()["id"]
    assert observation.json()["links"] == [
        {"type": "crop", "id": crop.pk},
        {"type": "planting", "id": planting_pk},
    ]

    # Each detail can be patched with its current version and then deleted, in
    # reverse dependency order: a still-referenced record is refused with 400.
    for collection, pk, model, patch in (
        ("observations", observation_pk, DiaryEntry, {"body": "Sown and covered."}),
        ("events", event_pk, PlantingEvent, {"note": "Done"}),
        ("plantings", planting_pk, Planting, {"notes": "Thinned"}),
        ("varieties", variety_pk, Variety, {"source": "Saved seed"}),
        ("areas", area_pk, GrowingArea, {"notes": "Covered"}),
    ):
        detail = f"{API}/{collection}/{pk}/"
        updated = write(
            client, token, "patch", detail, patch, if_match=version_of(client, token, detail)
        )
        assert updated.status_code == 200, collection
        assert list(patch.values())[0] in str(updated.json())
        deleted = write(client, token, "delete", detail, if_match=version_of(client, token, detail))
        assert deleted.status_code == 204, collection
        assert not model.objects.filter(pk=pk).exists(), collection


def test_an_event_kind_of_planting_out_is_accepted(client, token, crop):
    """Every kind the garden models know is writable, planting_out included."""
    planting = write(
        client, token, "post", f"{API}/plantings/", {"crop": crop.pk, "start_year": 2026}
    )
    assert planting.status_code == 201
    event = write(
        client,
        token,
        "post",
        f"{API}/events/",
        {
            "planting": planting.json()["id"],
            "kind": "planting_out",
            "actual_date": "2026-05-15",
        },
    )
    assert event.status_code == 201
    assert event.json()["kind"] == "planting_out"
    assert PlantingEvent.objects.get(pk=event.json()["id"]).kind == "planting_out"


def test_evaluations_are_read_only(client, token):
    response = write(client, token, "post", f"{API}/evaluations/", {})
    assert response.status_code == 405
    assert response.json()["detail"]


# The archived flag is part of the validated write


def test_archiving_by_patch_changes_the_record_and_its_version(client, crop, token):
    detail = f"{API}/crops/{crop.pk}/"
    before = version_of(client, token, detail)

    archived = write(client, token, "patch", detail, {"archived": True}, if_match=before)

    assert archived.status_code == 200, archived.content
    assert archived.json()["archived"] is True
    assert archived.json()["updated_at"] != before
    assert Crop.objects.get(pk=crop.pk).is_archived is True


def test_a_refused_archive_write_leaves_the_stored_record_current(client, crop, token):
    taken = write(client, token, "post", f"{API}/crops/", {"name": "Synthetic taken name"})
    assert taken.status_code == 201, taken.content
    detail = f"{API}/crops/{crop.pk}/"
    before = version_of(client, token, detail)

    refused = write(
        client,
        token,
        "patch",
        detail,
        {"name": "Synthetic taken name", "archived": True},
        if_match=before,
    )

    assert refused.status_code == 400, refused.content
    assert refused.json()["name"]
    assert Crop.objects.get(pk=crop.pk).is_archived is False
    assert version_of(client, token, detail) == before


@pytest.mark.parametrize(
    ("collection", "model", "payload"),
    (
        ("crops", Crop, lambda crop: {"name": "Synthetic arch crop", "archived": True}),
        (
            "varieties",
            Variety,
            lambda crop: {"crop": crop.pk, "name": "Synthetic arch variety", "archived": True},
        ),
        ("areas", GrowingArea, lambda crop: {"name": "Synthetic arch area", "archived": True}),
    ),
    ids=("crops", "varieties", "areas"),
)
def test_creating_an_archived_record_writes_the_flag_with_the_insert(
    client, crop, token, collection, model, payload
):
    created = write(client, token, "post", f"{API}/{collection}/", payload(crop))

    assert created.status_code == 201, created.content
    assert created.json()["archived"] is True
    assert model.objects.get(pk=created.json()["id"]).is_archived is True


# If-Match


@pytest.mark.parametrize("method", ("put", "patch", "delete"))
def test_if_match_without_a_time_zone_is_a_400(client, crop, token, method):
    detail = f"{API}/crops/{crop.pk}/"

    response = write(
        client, token, method, detail, {"name": "Synthetic sent"}, if_match="2026-01-01T00:00:00"
    )

    assert response.status_code == 400, response.content
    assert "time zone" in response.json()["detail"]
    assert Crop.objects.get(pk=crop.pk).name == crop.name


def test_a_quoted_if_match_is_still_accepted(client, crop, token):
    response = write(
        client,
        token,
        "patch",
        f"{API}/crops/{crop.pk}/",
        {"notes": "Quoted version"},
        if_match='"2020-01-01T00:00:00+01:00"',
    )

    assert response.status_code == 409, response.content
    assert response.json()["detail"]


# Idempotent creates


def test_a_create_retried_with_the_same_key_creates_one_record(client, token):
    key = str(uuid4())
    payload = {"name": "Synthetic retried crop"}

    first = write(client, token, "post", f"{API}/crops/", payload, headers={"Idempotency-Key": key})
    second = write(
        client, token, "post", f"{API}/crops/", payload, headers={"Idempotency-Key": key}
    )

    assert first.status_code == 201, first.content
    assert second.status_code == 201, second.content
    assert second.json()["id"] == first.json()["id"]
    assert Crop.objects.filter(name="Synthetic retried crop").count() == 1

    other = write(
        client,
        token,
        "post",
        f"{API}/crops/",
        {"name": "Synthetic other crop"},
        headers={"Idempotency-Key": str(uuid4())},
    )

    assert other.status_code == 201, other.content
    assert other.json()["id"] != first.json()["id"]
    assert Crop.objects.count() == 2


def test_a_create_retried_with_the_same_key_creates_one_observation(client, token):
    key = str(uuid4())
    payload = {"date": "2026-04-02", "body": "Synthetic retried note"}
    path = f"{API}/observations/"

    first = write(client, token, "post", path, payload, headers={"Idempotency-Key": key})
    second = write(client, token, "post", path, payload, headers={"Idempotency-Key": key})

    assert first.status_code == 201, first.content
    assert second.status_code == 201, second.content
    assert second.json()["id"] == first.json()["id"]
    assert DiaryEntry.objects.filter(body="Synthetic retried note").count() == 1


@pytest.mark.parametrize(
    ("collection", "model", "payload"),
    (
        ("crops", Crop, {"name": "Synthetic bad key crop"}),
        ("observations", DiaryEntry, {"date": "2026-04-03", "body": "Synthetic bad key note"}),
    ),
)
def test_a_malformed_idempotency_key_is_a_400(client, token, collection, model, payload):
    response = write(
        client, token, "post", f"{API}/{collection}/", payload, headers={"Idempotency-Key": "bad"}
    )

    assert response.status_code == 400, response.content
    assert response.json()["detail"]
    assert model.objects.count() == 0


# Photo-only observations


def test_an_observation_with_a_photo_keeps_an_empty_note(client, user, token, image_upload):
    entry = create_entry(
        author=user,
        date=date(2026, 5, 9),
        body="",
        uploads=[image_upload()],
        submission_key=uuid4(),
    ).entry
    detail = f"{API}/observations/{entry.pk}/"

    replaced = write(
        client,
        token,
        "put",
        detail,
        {"date": "2026-05-09", "body": ""},
        if_match=version_of(client, token, detail),
    )
    assert replaced.status_code == 200, replaced.content
    assert replaced.json()["body"] == ""

    cleared = write(
        client,
        token,
        "patch",
        detail,
        {"body": ""},
        if_match=version_of(client, token, detail),
    )

    assert cleared.status_code == 200, cleared.content
    assert cleared.json()["body"] == ""
    assert DiaryEntry.objects.get(pk=entry.pk).photos.count() == 1


def test_an_observation_without_a_photo_still_needs_a_note(client, token):
    created = write(
        client,
        token,
        "post",
        f"{API}/observations/",
        {"date": "2026-05-10", "body": "Synthetic note"},
    )
    assert created.status_code == 201, created.content
    detail = f"{API}/observations/{created.json()['id']}/"

    cleared = write(
        client, token, "patch", detail, {"body": ""}, if_match=version_of(client, token, detail)
    )

    assert cleared.status_code == 400, cleared.content
    assert cleared.json()["detail"] == gettext("Write a note or keep at least one photo.")


# The document describes the writes


def test_document_describes_every_write_operation():
    import json

    from api.schema import WRITABLE, render_document

    document = json.loads(render_document())
    for name in WRITABLE:
        list_path = document["paths"][f"/{name}/"]
        assert "post" in list_path
        assert list_path["post"]["requestBody"]["content"]["application/json"]["schema"] == {
            "$ref": f"#/components/schemas/{name}Write"
        }
        assert f"{name}Write" in document["components"]["schemas"]
        detail_path = document["paths"][f"/{name}/{{pk}}/"]
        assert list(detail_path) == ["get", "put", "patch", "delete"]
        for method in ("put", "patch", "delete"):
            parameters = detail_path[method]["parameters"]
            assert any(p["name"] == "If-Match" and p["required"] for p in parameters)
    assert list(document["paths"]["/evaluations/"]) == ["get"]
