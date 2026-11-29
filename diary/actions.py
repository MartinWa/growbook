"""Typed capture actions, normalized before receipts and executed only on creation."""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal

from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _

from core.receipts import version_token
from garden.models import Planting, PlantingCycle, PlantingEvent, Variety
from garden.services._shared import _current, _identifier
from garden.services.cycles import (
    evaluation_payload,
    normalize_category_ids,
    normalize_evaluations,
    write_cycle_edit,
)
from garden.services.events import write_event
from garden.services.plantings import _planting_values, write_planting


@dataclass(frozen=True, kw_only=True)
class NewPlantingAction:
    crop: int | None = None
    variety: int | None = None
    area: int | None = None
    start_year: int | None = None
    lifespan: str = Planting.Lifespan.ANNUAL
    end_year: int | None = None
    label: str = ""
    quantity: int | None = None
    notes: str = ""
    evaluation: str = ""
    status: str = PlantingCycle.Status.ONGOING
    started_on: date | None | Literal["diary"] = "diary"
    completed_on: date | None = None
    category_ids: tuple[int, ...] = ()
    # The optional first event recorded with the new planting; no kind means none.
    event_kind: str | None = None
    event_planned_date: date | None = None
    event_actual_date: date | None = None
    event_note: str = ""


@dataclass(frozen=True, kw_only=True)
class PlantingEventAction:
    """The same event recorded once for each selected planting."""

    plantings: tuple[int, ...]
    kind: str
    planned_date: date | None = None
    actual_date: date | None | Literal["diary"] = "diary"
    note: str = ""


@dataclass(frozen=True, kw_only=True)
class CycleStatusAction:
    planting: int
    expected_updated_at: datetime
    status: str
    started_on: date | None = None
    completed_on: date | None = None
    category_ids: tuple[int, ...] | None = None
    evaluations: dict[int, str] | None = None
    expected_member_versions: dict[int, datetime] | None = None


CaptureAction = NewPlantingAction | PlantingEventAction | CycleStatusAction


@dataclass(frozen=True)
class ActionResult:
    """What one capture action created, in the order the diary save links it."""

    plantings: tuple[Planting, ...]
    events: tuple[PlantingEvent, ...] = ()


def normalize_action(action, observed):
    """Use submitted IDs and versions, without mutable-state checks before receipt replay."""
    if action is None:
        return None
    if isinstance(action, NewPlantingAction):
        values = _planting_values(
            action.crop if action.crop is not None else 1,
            action.start_year if action.start_year is not None else observed.year,
            action.variety,
            action.area,
            action.lifespan,
            action.end_year,
            action.label,
            action.quantity,
            action.notes,
            action.evaluation,
        )
        if action.crop is None:
            values["crop_id"] = None
        started_on = action.started_on
        if started_on == "diary":
            started_on = observed if action.status != PlantingCycle.Status.PLANNED else None
        values.update(
            status=action.status,
            started_on=started_on,
            completed_on=action.completed_on,
            category_ids=normalize_category_ids(action.category_ids),
        )
        normalized = {"kind": "new", "values": values}
        if action.event_kind:
            if not isinstance(action.event_note, str):
                raise ValidationError(_("Enter text, or leave this field blank."))
            normalized["event"] = {
                "kind": action.event_kind,
                "planned_date": action.event_planned_date,
                "actual_date": action.event_actual_date or observed,
                "note": action.event_note.strip(),
            }
        return normalized
    if isinstance(action, PlantingEventAction):
        if not isinstance(action.kind, str) or not isinstance(action.note, str):
            raise ValidationError(_("Enter text, or leave this field blank."))
        plantings = sorted(
            _identifier(planting, "planting", model=Planting) for planting in action.plantings
        )
        if not plantings:
            raise ValidationError(_("Choose at least one planting."))
        if len(set(plantings)) != len(plantings):
            raise ValidationError(_("A planting can only be selected once."))
        return {
            "kind": "event",
            # The first planting keeps the values single-planting receipts already carry.
            "values": {
                "planting_id": plantings[0],
                "kind": action.kind,
                "planned_date": action.planned_date,
                "actual_date": observed if action.actual_date == "diary" else action.actual_date,
                "note": action.note.strip(),
            },
            "plantings": plantings[1:],
        }
    if isinstance(action, CycleStatusAction):
        version_token(action.expected_updated_at)
        evaluations, versions = normalize_evaluations(
            action.evaluations, action.expected_member_versions
        )
        return {
            "kind": "cycle",
            "values": {
                "planting_id": _identifier(action.planting, "planting", model=Planting),
                "expected_updated_at": action.expected_updated_at,
                "status": action.status,
                "started_on": action.started_on,
                "completed_on": action.completed_on,
                "category_ids": None
                if action.category_ids is None
                else normalize_category_ids(action.category_ids),
                **evaluation_payload(evaluations, versions),
            },
            "evaluations": evaluations,
            "versions": versions,
        }
    raise ValidationError(_("Choose a valid planting action."))


def action_payload(action, photos):
    if action is None:
        return None
    values = {
        key: value.isoformat() if isinstance(value, (date, datetime)) else value
        for key, value in action["values"].items()
    }
    payload = {
        "kind": action["kind"],
        "values": values,
        "photos": [photo.sha256 for photo in photos],
    }
    # Only a new planting can carry a first event; its absence keeps older receipts valid.
    if action.get("event") is not None:
        payload["event"] = {
            key: value.isoformat() if isinstance(value, (date, datetime)) else value
            for key, value in action["event"].items()
        }
    # One planting is the event itself; the rest keep single-planting receipts byte-for-byte
    # compatible and are only listed when a shared save selects several.
    if action.get("plantings"):
        payload["plantings"] = action["plantings"]
    return payload


def execute_action(action, rows):
    """Caller owns the transaction, active-actor check, diary receipt and any media."""
    values = action["values"].copy()
    for field in ("started_on", "completed_on", "planned_date", "actual_date"):
        value = values.get(field)
        if value is not None and type(value) is not date:
            raise ValidationError({field: _("Enter a valid date.")})
    if action["kind"] == "new":
        if values["crop_id"] is None:
            variety = _current(Variety, values["variety_id"]) if values["variety_id"] else None
            if variety is None:
                raise ValidationError({"crop": _("Choose a crop or a variety.")})
            values["crop_id"] = variety.crop_id
        planting = write_planting(None, values, rows)
        events = ()
        if action.get("event") is not None:
            event_values = action["event"].copy()
            for field in ("planned_date", "actual_date"):
                value = event_values.get(field)
                if value is not None and type(value) is not date:
                    raise ValidationError({field: _("Enter a valid date.")})
            events = (write_event({"planting_id": planting.pk, **event_values}),)
        return ActionResult(plantings=(planting,), events=events)
    if action["kind"] == "event":
        plantings = tuple(
            _current(Planting, pk) for pk in (values["planting_id"], *action["plantings"])
        )
        event_values = {key: value for key, value in values.items() if key != "planting_id"}
        events = tuple(
            write_event({"planting_id": planting.pk, **event_values}) for planting in plantings
        )
        return ActionResult(plantings=plantings, events=events)
    planting = _current(Planting, values.pop("planting_id"))
    write_cycle_edit(
        planting.cycle_id,
        values["expected_updated_at"],
        values["status"],
        values["started_on"],
        values["completed_on"],
        values["category_ids"],
        evaluations=action["evaluations"],
        versions=action["versions"],
    )
    return ActionResult(plantings=(planting,))
