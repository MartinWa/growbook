"""Validated planting-event writes and immutable save receipts."""

from datetime import date

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.translation import gettext as _

from core import receipts
from core.writes import validated_write

from ..models import GrowingArea, Planting, PlantingEvent, PlantingSubmission
from ._shared import (
    PlantingResult,
    RegisterConflict,
    _active_actor,
    _current,
    _identifier,
    _outside_transaction,
    _planting_fingerprint,
    _planting_receipt,
)
from .plantings import validate_area_assignment

UNSPECIFIED = object()


def write_event(values, pk=None, expected_updated_at=None, planting_expected_updated_at=None):
    """Validate and save within the caller's serialized transaction; no receipt."""
    owner = _current(Planting, values["planting_id"])
    record = _current(PlantingEvent, pk, expected_updated_at) if pk is not None else PlantingEvent()
    if pk is not None and record.planting_id != values["planting_id"]:
        raise ValidationError({"planting": _("Choose a valid record.")})
    previous_area_id = record.area_id
    previous_actual_date = record.actual_date
    for field, value in values.items():
        setattr(record, field, value)
    # The planting follows an event's area once that event is recorded as done: the save that
    # supplies the actual date, or records the area beside it, realises the area. Editing an
    # older event keeps the planting where it is now.
    records_area = "area_id" in values and record.area_id != previous_area_id
    if records_area:
        validate_area_assignment(record.area_id, previous_area_id)
    realises_area = records_area or previous_actual_date is None
    moves_planting = (
        realises_area
        and record.actual_date is not None
        and record.area_id is not None
        and record.area_id != owner.area_id
    )
    if moves_planting:
        # The destination was eligible when it was planned, and the planting moves only if it
        # still is: the area may have been archived or gained child areas since, exactly as a
        # planting edit would refuse.
        validate_area_assignment(record.area_id, owner.area_id)
        # A caller that names the planting version is always checked against it, and one that
        # chooses an area in the same save as the actual date must name it: that save is a
        # change to the planting, and a token left over from an older form must not overwrite
        # it. A save that only realises an area the event already recorded may omit it, since
        # the event's own version covers that write and a tick cannot read the planting first.
        if planting_expected_updated_at is not None:
            _current(Planting, owner.pk, planting_expected_updated_at)
        elif records_area:
            raise ValidationError(
                {"planting_expected_updated_at": _("Reload the planting before changing its area.")}
            )
    record.full_clean()
    record.save()
    if moves_planting:
        owner.area_id = record.area_id
        owner.save(update_fields=["area", "updated_at"])
    else:
        owner.save(update_fields=["updated_at"])
    return record


def _save_event(
    actor,
    planting,
    pk,
    kind,
    planned_date,
    actual_date,
    note,
    submission_key,
    expected_updated_at,
    area=UNSPECIFIED,
    planting_expected_updated_at=None,
):
    _outside_transaction(actor)
    planting_id = _identifier(planting, "planting", model=Planting)
    if pk is not None:
        receipts.version_token(expected_updated_at)
        pk = _identifier(pk, "id")
    if planting_expected_updated_at is not None:
        receipts.version_token(planting_expected_updated_at)
    for field, value in (("planned_date", planned_date), ("actual_date", actual_date)):
        if value is not None and type(value) is not date:
            raise ValidationError({field: _("Choose a valid event date.")})
    if not isinstance(kind, str) or not isinstance(note, str):
        raise ValidationError(_("Enter text, or leave this field blank."))
    values = {
        "planting_id": planting_id,
        "kind": kind,
        "planned_date": planned_date,
        "actual_date": actual_date,
        "note": note.strip(),
    }
    if area is not UNSPECIFIED:
        values["area_id"] = _identifier(area, "area", optional=True, model=GrowingArea)
    key = receipts.submission_key(submission_key)
    fingerprint = _planting_fingerprint("event", pk, expected_updated_at, values)
    # Receipts issued before events recorded an area carry no area key. A submission that
    # leaves the area unset is the same payload without it, so accept that digest too.
    legacy_fingerprint = (
        _planting_fingerprint(
            "event", pk, expected_updated_at, {k: v for k, v in values.items() if k != "area_id"}
        )
        if values.get("area_id") is None and "area_id" in values
        else None
    )
    with transaction.atomic(), validated_write():
        _active_actor(actor)
        try:
            retry = _planting_receipt(key, actor, "event", fingerprint)
        except RegisterConflict:
            if legacy_fingerprint is None:
                raise
            retry = _planting_receipt(key, actor, "event", legacy_fingerprint)
        if retry is not None:
            return retry
        record = write_event(values, pk, expected_updated_at, planting_expected_updated_at)
        receipt = PlantingSubmission(
            key=key, author=actor, kind="event", payload_sha256=fingerprint, event=record
        )
        receipt.full_clean()
        receipt.save()
        return PlantingResult(record)


def create_planting_event(
    *,
    actor,
    planting,
    kind,
    planned_date=None,
    actual_date=None,
    note="",
    area=UNSPECIFIED,
    submission_key=None,
    planting_expected_updated_at=None,
):
    return _save_event(
        actor,
        planting,
        None,
        kind,
        planned_date,
        actual_date,
        note,
        submission_key,
        None,
        area,
        planting_expected_updated_at,
    )


def edit_planting_event(
    *,
    actor,
    pk,
    planting,
    kind,
    planned_date=None,
    actual_date=None,
    note="",
    area=UNSPECIFIED,
    submission_key=None,
    planting_expected_updated_at=None,
    expected_updated_at,
):
    return _save_event(
        actor,
        planting,
        _identifier(pk, "id"),
        kind,
        planned_date,
        actual_date,
        note,
        submission_key,
        expected_updated_at,
        area,
        planting_expected_updated_at,
    )


def delete_event_within_transaction(pk, expected_updated_at):
    """Delete within the caller's serialized transaction; no receipt."""
    event = _current(PlantingEvent, _identifier(pk, "id"), expected_updated_at)
    owner = _current(Planting, event.planting_id)
    event.delete()
    owner.save(update_fields=["updated_at"])


def delete_planting_event(*, actor, pk, expected_updated_at):
    _outside_transaction(actor)
    receipts.version_token(expected_updated_at)
    with transaction.atomic(), validated_write():
        _active_actor(actor)
        delete_event_within_transaction(pk, expected_updated_at)
