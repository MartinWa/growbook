"""Validated calendar writes: planned tasks, their series, links and a tick."""

import calendar
from dataclasses import dataclass
from datetime import date, timedelta
from uuid import uuid5

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext as _

from core import receipts
from core.models import User
from core.writes import validated_write
from garden import services as garden_services
from garden.models import Crop, GrowingArea, Planting, PlantingCycle, PlantingEvent, Variety
from garden.services import events as garden_events
from garden.services.cycles import write_cycle_transition
from garden.services.plantings import validate_area_assignment

from . import queries
from .models import PlannedTask, PlannerSubmission, TaskLink, TaskPlantingStart, TaskSeries


class PlannerConflict(ValidationError):
    """A task changed, disappeared, or was deleted while the form was open."""


@dataclass(frozen=True)
class TaskResult:
    task: PlannedTask
    replayed: bool = False


@dataclass(frozen=True)
class SeriesResult:
    record: TaskSeries
    replayed: bool = False


@dataclass(frozen=True)
class TickOutcome:
    """One linked record's share of a tick: what was written, or why nothing was."""

    label: str
    written: bool = False
    failed: bool = False
    message: str = ""


@dataclass(frozen=True)
class TickResult:
    """The completed task and one outcome per link, in the order they were applied."""

    task: PlannedTask
    replayed: bool = False
    outcomes: tuple = ()


LINK_FIELDS = {
    GrowingArea: "area",
    Crop: "crop",
    Variety: "variety",
    Planting: "planting",
    PlantingEvent: "event",
}
LINK_MODELS = {field: model for model, field in LINK_FIELDS.items()}
# Only the registers archive a record; a planting and an event are deleted instead.
ARCHIVED_LINKS = ("area", "crop", "variety")


def _outside_transaction(actor):
    if connection.in_atomic_block:
        raise RuntimeError("Call calendar operations outside any existing transaction.")
    if not getattr(actor, "is_authenticated", False) or not getattr(actor, "is_active", False):
        raise PermissionDenied


def _active_actor(actor):
    if not User.objects.filter(pk=actor.pk, is_active=True).exists():
        raise PermissionDenied


def _positive_id(value, message=None):
    if type(value) is not int or value <= 0:
        raise ValidationError(message or _("Choose a valid record."))
    return value


def _date_value(value, field):
    if not isinstance(value, date) or type(value) is not date:
        raise ValidationError({field: _("Enter a valid date.")})
    if not queries.year_is_valid(value.year):
        raise ValidationError({field: _("Choose a date in the calendar's year range.")})
    return value


def _current(model, pk, expected_updated_at, *, missing, changed):
    try:
        record = model.objects.get(pk=pk)
    except model.DoesNotExist as exc:
        raise PlannerConflict(missing) from exc
    if expected_updated_at is not None and record.updated_at != expected_updated_at:
        raise PlannerConflict(changed)
    return record


def _fingerprint(kind, action, pk, expected_updated_at, values, links=None):
    """This app's receipt payload; the digest itself comes from ``core.receipts``."""
    return receipts.fingerprint(
        {
            "version": 1,
            "kind": kind,
            "action": action,
            "pk": pk,
            "expected_updated_at": expected_updated_at.isoformat() if expected_updated_at else None,
            "values": receipts.canonical(values),
            # The link is part of what was saved, so a changed retry is a conflict. A link
            # without an event kind keeps the digest shape older receipts were stored with.
            "links": sorted(
                f"{field}:{pk}" + (f":{kind}" if kind else "")
                for (field, pk), kind in (links or {}).items()
            ),
        }
    )


def _receipt(key, actor, kind, fingerprint):
    """The task a replay of this key returns; both kinds read the same column."""
    receipt = PlannerSubmission.objects.filter(key=key).first()
    return receipts.accepted_target(
        receipt,
        actor.pk,
        digest=fingerprint,
        kind=kind,
        target="task",
        conflict=PlannerConflict(
            _("This save key was already used with different content. Nothing was overwritten.")
        ),
        deleted=PlannerConflict(_("This record was deleted. It was not recreated.")),
    )


def _normalize_links(links):
    """Map each link to its ``(field, pk)`` key and the event kind it carries, if any.

    A planting link may be a three-tuple ``("planting", pk, kind)``; a two-tuple or a
    model instance carries no kind, which keeps receipts stored before event kinds
    existed replayable. The kind is validated here — it must sit on a planting link and
    name a known event type — while the record itself, and a planting's cycle state,
    are checked on write, so a retried submission still reaches its receipt.
    """
    normalized = {}
    for target in links:
        kind = None
        if isinstance(target, tuple) and len(target) == 3:
            field, target_pk, kind = target
            kind = kind or None
        elif isinstance(target, tuple) and len(target) == 2:
            field, target_pk = target
        else:
            field = next(
                (name for model, name in LINK_FIELDS.items() if isinstance(target, model)), None
            )
            target_pk = getattr(target, "pk", None)
        if not isinstance(field, str) or field not in LINK_MODELS:
            raise ValidationError(_("Choose a valid record to link."))
        if kind is not None:
            if field != "planting":
                raise ValidationError(_("Choose a valid record to link."))
            if kind not in PlantingEvent.Kind.values:
                raise ValidationError(_("Choose a valid event type."))
        key = (field, _positive_id(target_pk, _("Choose a valid record to link.")))
        if key in normalized:
            raise ValidationError(_("A record can only be linked once."))
        normalized[key] = kind
    return normalized


def _resolve_links(links, previous_links=()):
    resolved = {}
    for (field, target_pk), kind in links.items():
        model = LINK_MODELS[field]
        # A planting's cycle state is checked below, so read it with the planting.
        records = model.objects.select_related("cycle") if field == "planting" else model.objects
        try:
            target = records.get(pk=target_pk)
        except model.DoesNotExist as exc:
            raise ValidationError({"link": _("Choose a valid record.")}) from exc
        if (
            field in ARCHIVED_LINKS
            and target.is_archived
            and (field, target_pk) not in previous_links
        ):
            raise ValidationError({"link": _("Choose an active record for a new link.")})
        if (
            field == "planting"
            and target.cycle.status
            not in (PlantingCycle.Status.PLANNED, PlantingCycle.Status.ONGOING)
            and (field, target_pk) not in previous_links
        ):
            raise ValidationError(
                {"plantings": _("Choose a planting on a planned or ongoing cycle.")}
            )
        resolved[(field, target_pk)] = (target, kind)
    return resolved


def _link_key(link):
    for field in LINK_MODELS:
        value = getattr(link, f"{field}_id")
        if value is not None:
            return field, value
    return None


def _write_links(task, resolved):
    """Replace the task's links with the resolved ones.

    The form offers plantings only, so a save drops any area, crop, variety or event
    link an older task carries; planting links are rewritten from the submission.
    """
    task.links.all().delete()
    for (field, _target_pk), (target, kind) in resolved.items():
        values = {field: target}
        if field == "planting":
            values["event_kind"] = kind
        link = TaskLink(task=task, **values)
        link.full_clean()
        link.save()


def _task_spec(spec, normalized_links):
    """Normalize a submitted planting-start spec; links and a spec never combine.

    Record existence and archive state are checked on write, inside the transaction, so
    a retried submission still reaches its receipt; the rest is checked here.
    """
    label = spec["label"]
    if not isinstance(label, str):
        raise ValidationError(_("Enter text, or leave this field blank."))
    try:
        label = TaskPlantingStart._meta.get_field("label").clean(label.strip(), None)
    except ValidationError as exc:
        raise ValidationError({"label": exc}) from exc
    normalized = {
        "crop_id": _spec_pk(spec["crop"], "crop"),
        "variety_id": _spec_pk(spec["variety"], "variety"),
        "area_id": _spec_pk(spec["area"], "area"),
        "label": label,
    }
    if normalized_links and normalized["crop_id"] is not None:
        raise ValidationError(_("Choose linked plantings or a planting to start, not both."))
    if normalized["variety_id"] is not None and normalized["crop_id"] is None:
        raise ValidationError(
            {"variety": _("Choose a variety of the selected crop, or leave it blank.")}
        )
    return normalized


def _task_spec_ids(task):
    """The spec ids a task already carries, or all None; for the archived-association check."""
    row = TaskPlantingStart.objects.filter(task_id=task.pk).first()
    if row is None:
        return {"crop_id": None, "variety_id": None, "area_id": None}
    return {"crop_id": row.crop_id, "variety_id": row.variety_id, "area_id": row.area_id}


def _write_spec(task, spec, previous):
    """Replace the task's planting-start spec; a null crop removes it.

    Mirrors _write_links: the submission replaces whatever the task carried, and an
    association it already had may stay archived.
    """
    _check_spec(spec["crop_id"], spec["variety_id"], spec["area_id"], previous)
    TaskPlantingStart.objects.filter(task_id=task.pk).delete()
    if spec["crop_id"] is not None:
        row = TaskPlantingStart(
            task=task,
            crop_id=spec["crop_id"],
            variety_id=spec["variety_id"],
            area_id=spec["area_id"],
            label=spec["label"],
        )
        row.full_clean()
        row.save()


def _task_values(planned_date, title, note):
    if not isinstance(title, str) or not isinstance(note, str):
        raise ValidationError(_("Enter text, or leave this field blank."))
    title = title.strip()
    note = note.strip()
    if not title and not note:
        raise ValidationError(_("Enter a title or a note for this task."))
    try:
        title = PlannedTask._meta.get_field("title").clean(title, None)
    except ValidationError as exc:
        raise ValidationError({"title": exc}) from exc
    return {
        "planned_date": _date_value(planned_date, "planned_date"),
        "title": title,
        "note": note,
    }


def _save_task(*, actor, action, pk, values, links, submission_key, expected_updated_at, spec=None):
    """One receipted writer for create, edit, complete and reopen.

    A submitted spec (create and edit) replaces the task's planting-start row inside
    this same transaction; complete and reopen submit none and leave it untouched.
    """
    _outside_transaction(actor)
    if pk is not None:
        pk = _positive_id(pk)
        receipts.version_token(expected_updated_at)
    normalized_links = _normalize_links(links) if links is not None else None
    spec = _task_spec(spec, normalized_links) if spec is not None else None
    key = receipts.submission_key(submission_key)
    # Spec-less tasks keep the pre-planting-start digest so old retries still replay.
    fingerprint_spec = spec if spec and any(spec.values()) else {}
    fingerprint = _fingerprint(
        "task", action, pk, expected_updated_at, {**values, **fingerprint_spec}, normalized_links
    )
    with transaction.atomic(), validated_write():
        _active_actor(actor)
        retry = _receipt(key, actor, "task", fingerprint)
        if retry is not None:
            return TaskResult(retry, replayed=True)
        task = (
            _current(
                PlannedTask,
                pk,
                expected_updated_at,
                missing=_("This task no longer exists. Reload the calendar."),
                changed=_(
                    "This task changed while the form was open. Reload it before saving again."
                ),
            )
            if pk is not None
            else PlannedTask(submission_key=key)
        )
        previous_links = {_link_key(link) for link in task.links.all()} if pk is not None else set()
        for field, value in values.items():
            setattr(task, field, value)
        task.full_clean()
        task.save()
        if normalized_links is not None:
            _write_links(task, _resolve_links(normalized_links, previous_links))
        if spec is not None:
            _write_spec(task, spec, _task_spec_ids(task))
        receipt = PlannerSubmission(
            key=key,
            author=actor,
            kind="task",
            payload_sha256=fingerprint,
            task=task,
        )
        receipt.full_clean()
        receipt.save()
        return TaskResult(task)


def create_task(
    *,
    actor,
    planned_date,
    title="",
    note="",
    links=(),
    submission_key=None,
    crop=None,
    variety=None,
    area=None,
    label="",
):
    values = _task_values(planned_date, title, note)
    return _save_task(
        actor=actor,
        action="create",
        pk=None,
        values=values,
        links=links,
        spec={"crop": crop, "variety": variety, "area": area, "label": label},
        submission_key=submission_key,
        expected_updated_at=None,
    )


def edit_task(
    *,
    actor,
    pk,
    planned_date,
    title="",
    note="",
    links=(),
    submission_key=None,
    expected_updated_at,
    crop=None,
    variety=None,
    area=None,
    label="",
):
    values = _task_values(planned_date, title, note)
    return _save_task(
        actor=actor,
        action="edit",
        pk=pk,
        values=values,
        links=links,
        spec={"crop": crop, "variety": variety, "area": area, "label": label},
        submission_key=submission_key,
        expected_updated_at=expected_updated_at,
    )


def complete_task(*, actor, pk, completed_on=None, submission_key=None, expected_updated_at):
    """Tick a task off; the completion day is the date it then appears on."""
    values = {"completed_on": _date_value(completed_on or timezone.localdate(), "completed_on")}
    return _save_task(
        actor=actor,
        action="complete",
        pk=pk,
        values=values,
        links=None,
        submission_key=submission_key,
        expected_updated_at=expected_updated_at,
    )


def reopen_task(*, actor, pk, submission_key=None, expected_updated_at):
    """Undo a completion, returning the task to its planned day."""
    values = {"completed_on": None}
    return _save_task(
        actor=actor,
        action="reopen",
        pk=pk,
        values=values,
        links=None,
        submission_key=submission_key,
        expected_updated_at=expected_updated_at,
    )


def _day_text(day):
    return date_format(day, "DATE_FORMAT")


def _tick_event(actor, event, day, key, label):
    """Date one linked event at the completion day, keeping a date it already has.

    Two tasks may link one event, and a task copied into this year may carry a link to an
    event that is already recorded, so a tick never replaces a recorded date.
    """
    if event.actual_date is not None:
        return TickOutcome(
            label,
            message=_("%(label)s: already recorded on %(date)s, so its date was kept.")
            % {"label": label, "date": _day_text(event.actual_date)},
        )
    area_id = event.planting.area_id
    garden_events.edit_planting_event(
        actor=actor,
        pk=event.pk,
        planting=event.planting_id,
        kind=event.kind,
        planned_date=event.planned_date,
        actual_date=day,
        note=event.note,
        submission_key=uuid5(key, f"event-{event.pk}"),
        expected_updated_at=event.updated_at,
    )
    if event.area_id is not None and event.area_id != area_id:
        # Dating a planned event is what realises the area that event recorded.
        return TickOutcome(
            label,
            written=True,
            message=_("%(label)s: event dated %(date)s, and the planting moved to %(area)s.")
            % {"label": label, "date": _day_text(day), "area": event.area.name},
        )
    return TickOutcome(
        label,
        written=True,
        message=_("%(label)s: event dated %(date)s.") % {"label": label, "date": _day_text(day)},
    )


def _tick_planting(actor, planting, day, label):
    """Start the planting's cycle at the completion day, for a link without an event kind.

    Only rows written before event kinds existed reach this; every link the form writes
    carries a kind and records an event instead. The cycle writer is receipt-free and
    expects its caller's transaction, and it starts only a planned cycle, so a cycle that
    already started is reported, not raised.
    """
    with transaction.atomic(), validated_write():
        _active_actor(actor)
        cycle = PlantingCycle.objects.get(pk=planting.cycle_id)
        if cycle.status != PlantingCycle.Status.PLANNED:
            if cycle.started_on == day:
                return TickOutcome(
                    label,
                    message=_("%(label)s: the cycle already records %(date)s.")
                    % {"label": label, "date": _day_text(day)},
                )
            return TickOutcome(
                label,
                message=_("%(label)s: the cycle is already %(status)s, so nothing was recorded.")
                % {"label": label, "status": cycle.get_status_display()},
            )
        write_cycle_transition(cycle.pk, cycle.updated_at, "start", day)
    return TickOutcome(
        label,
        written=True,
        message=_("%(label)s: cycle started on %(date)s.")
        % {"label": label, "date": _day_text(day)},
    )


def _tick_planting_event(actor, link, day, key, label):
    """Record the link's event type on its planting at the completion day.

    The event writer keeps its own receipt under a key derived from this tick, so a
    retried or resumed tick replays the event it already created instead of writing a
    second one. Unlike the cycle start above, this write manages its own transaction.
    """
    garden_events.create_planting_event(
        actor=actor,
        planting=link.planting_id,
        kind=link.event_kind,
        actual_date=day,
        submission_key=uuid5(key, f"planting-event-{link.planting_id}"),
    )
    return TickOutcome(
        label,
        written=True,
        message=_("%(label)s: event recorded on %(date)s.")
        % {"label": label, "date": _day_text(day)},
    )


def _tick_link(*, actor, link, day, key, started_now, records_day, written):
    """One link's share of a tick: the record that defines its completion, or why none."""
    label = queries.link_label(link)
    try:
        if link.event_id is not None:
            cycle_id = link.event.planting.cycle_id
            if cycle_id in started_now:
                # The cycle is the record that defines this completion, and a batch shares
                # one, so an event on any planting of it is left to the cycle as well.
                return TickOutcome(
                    label,
                    message=_(
                        "%(label)s: left as it is, because this tick starts the cycle "
                        "that records it."
                    )
                    % {"label": label},
                )
            if cycle_id in records_day:
                return TickOutcome(
                    label,
                    message=_(
                        "%(label)s: left as it is, because its cycle already records this day."
                    )
                    % {"label": label},
                )
            outcome = _tick_event(actor, link.event, day, key, label)
        elif link.planting_id is not None:
            if link.event_kind:
                outcome = _tick_planting_event(actor, link, day, key, label)
            else:
                # A link written before event kinds existed still starts the cycle.
                outcome = _tick_planting(actor, link.planting, day, label)
        else:
            return TickOutcome(
                label,
                message=_("%(label)s: context only, so this record is unchanged.")
                % {"label": label},
            )
    except ValidationError as exc:
        outcome = TickOutcome(
            label,
            failed=True,
            message=_("%(label)s not recorded. %(error)s")
            % {"label": label, "error": " ".join(exc.messages)},
        )
    if outcome.failed and written:
        # A retry has to know which links of this tick already reached their record.
        outcome = TickOutcome(
            label,
            failed=True,
            message=f"{outcome.message} "
            + _("Recorded before this: %(links)s.") % {"links": ", ".join(written)},
        )
    return outcome


def _tick_planting_start(*, actor, task, day):
    """Start the occurrence's spec planting at the completion day, or say why not.

    Returns None when the occurrence carries no spec, so the caller's link processing
    runs unchanged; a spec runs instead of the links, never alongside them. The garden
    writer keeps its own receipt under a key derived from the task's stable submission
    key, so an interrupted start can be recovered without creating a duplicate. Changed
    content, including a different start day, still conflicts. The created planting is
    then recorded on the occurrence, and an occurrence that already records one reports
    it instead of starting another.
    """
    try:
        spec = task.planting_start
    except TaskPlantingStart.DoesNotExist:
        return None
    if task.started_planting_id is not None:
        planting = task.started_planting
        return TickOutcome(
            str(planting),
            message=_(
                "%(label)s: a planting was already started on %(date)s, so nothing was recorded."
            )
            % {"label": str(planting), "date": _day_text(planting.cycle.started_on)},
        )
    label = spec.label
    if not label:
        # The label create_planting would generate for this spec.
        label = spec.crop.name
        if spec.variety_id is not None:
            label += "-" + spec.variety.name
    try:
        result = garden_services.create_planting(
            actor=actor,
            crop=spec.crop_id,
            start_year=day.year,
            variety=spec.variety_id,
            area=spec.area_id,
            label=spec.label,
            status=PlantingCycle.Status.ONGOING,
            started_on=day,
            submission_key=uuid5(task.submission_key, "planting-start"),
        )
    except ValidationError as exc:
        return TickOutcome(
            label,
            failed=True,
            message=_("%(label)s not recorded. %(error)s")
            % {"label": label, "error": " ".join(exc.messages)},
        )
    planting = result.record
    with transaction.atomic(), validated_write():
        _active_actor(actor)
        # Save only the FK column. A plain save() would bump updated_at past the
        # completion receipt's created_at, and _tick_read refuses a resumed tick whose
        # task changed after its completion; this system write must not spend that
        # version, so a resumed tick still reaches the "already started" report above.
        current = PlannedTask.objects.get(pk=task.pk)
        current.started_planting = planting
        current.full_clean()
        current.save(update_fields=["started_planting"])
    return TickOutcome(
        planting.label,
        written=True,
        message=_("%(label)s: planting started on %(date)s.")
        % {"label": planting.label, "date": _day_text(day)},
    )


def _completed_by_this_submission(actor, key, task_id, version, day):
    """The receipt of this submission's own task completion, or None.

    The receipt is matched by its own payload, so a key reused for another task or another
    completion day is a conflict rather than a resumption.
    """
    completion = _fingerprint("task", "complete", task_id, version, {"completed_on": day})
    return PlannerSubmission.objects.filter(
        key=uuid5(key, "task"),
        author=actor,
        kind="task",
        task_id=task_id,
        payload_sha256=completion,
    ).first()


def _tick_read(task_id, version, resumption):
    """The task this tick works on, together with the links it was saved to write.

    The version and the links are read in one transaction, so an edit that commits while
    this request is reading cannot hand the links of a later form to this submission. A
    resumed tick is bound to the links it had when it completed the task.
    """
    with transaction.atomic():
        if resumption is None:
            task = _current(
                PlannedTask,
                task_id,
                version,
                missing=_("This task no longer exists. Reload the calendar."),
                changed=_(
                    "This task changed while the form was open. Reload it before saving again."
                ),
            )
        else:
            task = PlannedTask.objects.filter(pk=task_id).first()
            if task is None:
                raise PlannerConflict(_("This record was deleted. It was not recreated."))
            if task.updated_at > resumption.created_at:
                # The links may have been edited since, and this submission's completion day
                # would then fall on records it never named.
                raise PlannerConflict(
                    _(
                        "This task changed after it was completed. Reload the calendar and tick "
                        "it again."
                    )
                )
        links = list(
            task.links.select_related("area", "crop", "variety", "planting", "event__planting")
        )
    return task, links


def tick_task(*, actor, pk, completed_on=None, submission_key=None, expected_updated_at):
    """Tick a task off and write the record that defines its completion.

    The tick is its own receipt kind, apart from the create, edit, complete and reopen
    writes. Every linked record is written through its own writer with a key derived from
    this one, so a retried tick replays what it already wrote; those writers cannot share
    one transaction, so the links are applied one at a time and each reports its own
    outcome. An occurrence that carries a planting-start spec starts that planting
    instead of applying its links, and records the planting on the occurrence. That
    receipt is written only once every link reached its record, so a submission that
    left one unrecorded can be sent again and writes the rest.
    """
    _outside_transaction(actor)
    version = receipts.version_token(expected_updated_at)
    task_id = _positive_id(pk, _("Choose a valid task."))
    day = _date_value(completed_on or timezone.localdate(), "completed_on")
    key = receipts.submission_key(submission_key)
    fingerprint = _fingerprint("tick", "tick", task_id, version, {"completed_on": day})
    retry = _receipt(key, actor, "tick", fingerprint)
    if retry is not None:
        return TickResult(retry, replayed=True)
    resumption = _completed_by_this_submission(actor, key, task_id, version, day)
    try:
        task, links = _tick_read(task_id, version, resumption)
    except PlannerConflict:
        # The other copy of this submission may have completed the task just after the check
        # above, which makes this request a resumption rather than a stale form.
        resumption = _completed_by_this_submission(actor, key, task_id, version, day)
        if resumption is None:
            raise
        task, links = _tick_read(task_id, version, resumption)
    if resumption is not None:
        # An interrupted tick resumes from the task it already completed: the version it sent
        # is spent, and the links it never reached are still applied and reported.
        completed = TaskResult(task, replayed=True)
    else:
        # The task first: it checks the version again, so a form left open writes no other
        # record, and it is the only write a stale version can reach.
        completed = complete_task(
            actor=actor,
            pk=task_id,
            completed_on=day,
            submission_key=uuid5(key, "task"),
            expected_updated_at=version,
        )
    # An occurrence carries one "when ticked" behavior: a planting-start spec runs
    # instead of link processing, never alongside it.
    spec_outcome = _tick_planting_start(actor=actor, task=task, day=day)
    # A link that carries an event kind records its own event and never touches the
    # cycle; only a link written before event kinds existed starts one, and only that
    # start can answer an event link. A cycle reached through an event alone says
    # nothing about the day, so that event is dated here instead of skipped.
    started_now, records_day, written, outcomes = set(), set(), [], {}
    if spec_outcome is None:
        # Cycles first: an event is answered by a cycle only after that cycle's start is known.
        for link in sorted(links, key=lambda link: link.event_id is not None):
            outcome = _tick_link(
                actor=actor,
                link=link,
                day=day,
                key=key,
                started_now=started_now,
                records_day=records_day,
                written=tuple(written),
            )
            outcomes[link.pk] = outcome
            if outcome.written:
                written.append(outcome.label)
            if link.planting_id is not None and not link.event_kind:
                # Read the cycle again: a concurrent tick may have started it between this
                # request's own attempt and now, and that start is what records this day.
                cycle = PlantingCycle.objects.get(pk=link.planting.cycle_id)
                if cycle.started_on == day:
                    records_day.add(cycle.pk)
                    if outcome.written:
                        started_now.add(cycle.pk)
    # The spec's outcome is the whole tick; no link was applied.
    applied = [spec_outcome] if spec_outcome is not None else [outcomes[link.pk] for link in links]
    failed = any(outcome.failed for outcome in applied)
    replayed = True
    if failed:
        # A tick that left a link unrecorded keeps no receipt, so the same submission still
        # reaches the record the first attempt missed. The task's own completion receipt is
        # what tells a resumption from a first attempt.
        replayed = resumption is not None
    else:
        with transaction.atomic(), validated_write():
            _active_actor(actor)
            if _receipt(key, actor, "tick", fingerprint) is None:
                replayed = False
                try:
                    with transaction.atomic():
                        receipt = PlannerSubmission(
                            key=key,
                            author=actor,
                            kind="tick",
                            payload_sha256=fingerprint,
                            task_id=task_id,
                        )
                        receipt.full_clean()
                        receipt.save()
                except IntegrityError:
                    # A concurrent request with this key claimed it first; its writes replay here.
                    replayed = True
    return TickResult(completed.task, replayed=replayed, outcomes=tuple(applied))


def delete_task(*, actor, pk, expected_updated_at):
    _outside_transaction(actor)
    version = receipts.version_token(expected_updated_at)
    with transaction.atomic(), validated_write():
        _active_actor(actor)
        task = _current(
            PlannedTask,
            _positive_id(pk, _("Choose a valid task.")),
            version,
            missing=_("This task no longer exists. Reload the calendar."),
            changed=_("This task changed while the form was open. Reload it before saving again."),
        )
        task.delete()


def occurrence_dates(series, through_date):
    """The dates this series occurs on, anchored on its start date; pure, no writes.

    Monthly occurrences keep the anchor's day, clamped to the last day of a shorter
    month, so a Jan 31 anchor runs Feb 28 (29 in a leap year) and back to Mar 31. The
    anchor is occurrence 1 for a count-based end, and an end date is inclusive.
    """
    if type(series.interval) is not int or series.interval < 1:
        raise ValidationError({"interval": _("Enter a whole number of at least 1.")})
    anchor = series.start_date
    dates = []
    n = 0
    while series.end_count is None or n < series.end_count:
        if series.unit == TaskSeries.Unit.MONTHS:
            month_index = anchor.month - 1 + n * series.interval
            year = anchor.year + month_index // 12
            if year > 9999:
                break
            month = month_index % 12 + 1
            current = date(year, month, min(anchor.day, calendar.monthrange(year, month)[1]))
        else:
            step = series.interval * (7 if series.unit == TaskSeries.Unit.WEEKS else 1)
            if n * step > (through_date - anchor).days:
                # Comparing day counts first also keeps the arithmetic inside year 9999.
                break
            current = anchor + timedelta(days=n * step)
        if current > through_date:
            break
        if series.end_date is not None and current > series.end_date:
            break
        dates.append(current)
        n += 1
    return dates


def ensure_occurrences(*, actor, series, through_date):
    """Create one series' missing occurrence rows up through ``through_date``.

    Each occurrence is an ordinary task carrying the series' title, note, link template
    and planting-start spec. Generation is idempotent: a date that already has a row is
    skipped, and a concurrent generation that wins the (series, planned_date) race is
    treated as already generated. This function is itself the explicit write operation,
    so it validates and saves directly inside short transactions rather than calling the
    receipted task writers, which refuse to run inside any transaction.
    """
    _outside_transaction(actor)
    plantings = list(series.plantings.all())
    created = 0
    for day in occurrence_dates(series, through_date):
        with transaction.atomic(), validated_write():
            _active_actor(actor)
            if PlannedTask.objects.filter(series_id=series.pk, planned_date=day).exists():
                continue
            try:
                with transaction.atomic():
                    task = PlannedTask(
                        series=series, planned_date=day, title=series.title, note=series.note
                    )
                    task.full_clean()
                    task.save()
                    for planting in plantings:
                        link = TaskLink(task=task, planting=planting, event_kind=series.event_kind)
                        link.full_clean()
                        link.save()
                    if series.crop_id is not None:
                        spec = TaskPlantingStart(
                            task=task,
                            crop_id=series.crop_id,
                            variety_id=series.variety_id,
                            area_id=series.area_id,
                            label=series.label,
                        )
                        spec.full_clean()
                        spec.save()
            except IntegrityError as exc:
                # SQLite reports this partial unique constraint by its columns, not its name.
                if str(exc) != (
                    "UNIQUE constraint failed: planner_plannedtask.series_id, "
                    "planner_plannedtask.planned_date"
                ):
                    raise
                # A concurrent generation created this occurrence first; skip it.
                continue
            created += 1
    return created


def ensure_month_occurrences(*, actor, year, month):
    """Create the occurrences a calendar month view needs, one series at a time.

    Each series is generated through its own short transactions; a locked database
    raises OperationalError, which the view turns into a retryable response.
    """
    _outside_transaction(actor)
    first, last = queries.month_bounds(year, month)
    series_list = TaskSeries.objects.filter(start_date__lte=last).filter(
        Q(end_date__isnull=True) | Q(end_date__gte=first)
    )
    for series in series_list:
        ensure_occurrences(actor=actor, series=series, through_date=last)


def _series_horizon(series, today):
    """Generation runs through the end of the month of the start date or of today."""
    today = today or timezone.localdate()
    anchor = max(series.start_date, today)
    return queries.month_bounds(anchor.year, anchor.month)[1]


def _series_values(*, start_date, title, note, interval, unit, end_date, end_count, label):
    """The series fields as they are validated and hashed, before any record is read."""
    if not all(isinstance(text, str) for text in (title, note, label)):
        raise ValidationError(_("Enter text, or leave this field blank."))
    title = title.strip()
    note = note.strip()
    label = label.strip()
    if not title and not note:
        raise ValidationError(_("Enter a title or a note for this task."))
    if type(interval) is not int or interval < 1:
        raise ValidationError({"interval": _("Enter a whole number of at least 1.")})
    if unit not in TaskSeries.Unit.values:
        raise ValidationError({"unit": _("Choose a valid unit.")})
    start = _date_value(start_date, "start_date")
    end = _date_value(end_date, "end_date") if end_date is not None else None
    if end is not None and end < start:
        raise ValidationError({"end_date": _("Choose an end date on or after the start date.")})
    if end_count is not None and (type(end_count) is not int or end_count < 1):
        raise ValidationError({"end_count": _("Enter a whole number of at least 1.")})
    if end is not None and end_count is not None:
        raise ValidationError({"end_count": _("Set an end date or an end count, not both.")})
    cleaned = {}
    for field, value in (("title", title), ("label", label)):
        try:
            cleaned[field] = TaskSeries._meta.get_field(field).clean(value, None)
        except ValidationError as exc:
            raise ValidationError({field: exc}) from exc
    return {
        "start_date": start,
        "title": cleaned["title"],
        "note": note,
        "interval": interval,
        "unit": unit,
        "end_date": end,
        "end_count": end_count,
        "label": cleaned["label"],
    }


def _spec_pk(value, field):
    """A spec record as a pk; the form sends an instance, a caller may send a pk."""
    if value is None:
        return None
    return _positive_id(getattr(value, "pk", value), {field: _("Choose a valid record.")})


def _series_submission(
    *,
    start_date,
    title,
    note,
    interval,
    unit,
    end_date,
    end_count,
    links,
    crop,
    variety,
    area,
    label,
):
    """Validate a series submission into the values and link template it hashes.

    Record existence, cycle state and archive state are checked on write, inside the
    transaction, so a retried submission still reaches its receipt; the rest is checked
    here. A series links plantings under one shared event kind, or starts a planting —
    never both.
    """
    values = _series_values(
        start_date=start_date,
        title=title,
        note=note,
        interval=interval,
        unit=unit,
        end_date=end_date,
        end_count=end_count,
        label=label,
    )
    normalized = _normalize_links(links)
    for field, _target_pk in normalized:
        if field != "planting":
            raise ValidationError({"link": _("A series can only link plantings.")})
    kinds = set(normalized.values())
    if None in kinds:
        raise ValidationError({"link": _("Choose an event type for the linked plantings.")})
    if len(kinds) > 1:
        raise ValidationError({"link": _("Choose one event type for all linked plantings.")})
    values["event_kind"] = kinds.pop() if kinds else None
    for field, value in (("crop", crop), ("variety", variety), ("area", area)):
        values[f"{field}_id"] = _spec_pk(value, field)
    if normalized and values["crop_id"] is not None:
        raise ValidationError(_("Choose linked plantings or a planting to start, not both."))
    if values["variety_id"] is not None and values["crop_id"] is None:
        raise ValidationError(
            {"variety": _("Choose a variety of the selected crop, or leave it blank.")}
        )
    return values, normalized


def _validate_spec(series, previous):
    """Validate a series' spec records against the associations it already had."""
    _check_spec(series.crop_id, series.variety_id, series.area_id, previous)


def _check_spec(crop_id, variety_id, area_id, previous):
    """The spec's records must exist, belong to the crop, and not be newly archived.

    Mirrors _resolve_links: an association the record already had may stay archived.
    Runs inside the write, after the receipt check, so a retry still reaches its receipt.
    """
    errors = {}
    crop = None
    if crop_id is not None:
        try:
            crop = Crop.objects.get(pk=crop_id)
        except Crop.DoesNotExist:
            errors["crop"] = _("Choose a valid record.")
        else:
            if crop.is_archived and previous["crop_id"] != crop_id:
                errors["crop"] = _("Choose an active crop for a new association.")
    if variety_id is not None:
        try:
            variety = Variety.objects.get(pk=variety_id)
        except Variety.DoesNotExist:
            errors["variety"] = _("Choose a valid record.")
        else:
            changed = previous["variety_id"] != variety_id
            if crop is None or variety.crop_id != crop_id:
                errors["variety"] = _("Choose a variety of the selected crop, or leave it blank.")
            elif changed and (variety.is_archived or crop.is_archived):
                errors["variety"] = _("Choose an active variety for a new association.")
    if area_id is not None:
        try:
            validate_area_assignment(area_id, previous["area_id"])
        except ValidationError as exc:
            errors.update(exc.error_dict)
    if errors:
        raise ValidationError(errors)


def _series_receipt(key, actor, fingerprint):
    """The series a replay of this key returns; series receipts read the series column."""
    receipt = PlannerSubmission.objects.filter(key=key).first()
    return receipts.accepted_target(
        receipt,
        actor.pk,
        digest=fingerprint,
        kind="series",
        target="series",
        conflict=PlannerConflict(
            _("This save key was already used with different content. Nothing was overwritten.")
        ),
        deleted=PlannerConflict(_("This record was deleted. It was not recreated.")),
    )


def _rewrite_occurrences(series, resolved, today, rule_changed):
    """Apply an edited series to its future uncompleted occurrences.

    Past and completed occurrences always keep their snapshot. A changed recurrence
    rule deletes the future uncompleted occurrences — their links and spec cascade —
    so ensure_occurrences can re-place them; a content change rewrites those
    occurrences in place, keeping their planned dates.
    """
    occurrences = PlannedTask.objects.filter(
        series_id=series.pk, planned_date__gte=today, completed_on__isnull=True
    )
    if rule_changed:
        occurrences.delete()
        return
    plantings = [target for target, _kind in resolved.values()]
    for task in occurrences:
        task.title = series.title
        task.note = series.note
        task.full_clean()
        task.save()
        task.links.all().delete()
        for planting in plantings:
            link = TaskLink(task=task, planting=planting, event_kind=series.event_kind)
            link.full_clean()
            link.save()
        # The spec follows the series' mode: replaced, or removed when the series now
        # links plantings instead of starting one.
        TaskPlantingStart.objects.filter(task_id=task.pk).delete()
        if series.crop_id is not None:
            spec = TaskPlantingStart(
                task=task,
                crop_id=series.crop_id,
                variety_id=series.variety_id,
                area_id=series.area_id,
                label=series.label,
            )
            spec.full_clean()
            spec.save()


def _save_series(
    *, actor, action, pk, values, links, submission_key, expected_updated_at, today=None
):
    """One receipted writer for series create and edit, mirroring _save_task.

    An edit also rewrites the series' future uncompleted occurrences inside this same
    transaction, so a replay never repeats the rewrite and a crash cannot leave half an
    edit behind; only the generation of new dates runs after the commit, in
    ensure_occurrences, which the receipted writers must not wrap.
    """
    _outside_transaction(actor)
    if pk is not None:
        pk = _positive_id(pk)
        receipts.version_token(expected_updated_at)
    key = receipts.submission_key(submission_key)
    fingerprint = _fingerprint("series", action, pk, expected_updated_at, values, links)
    with transaction.atomic(), validated_write():
        _active_actor(actor)
        retry = _series_receipt(key, actor, fingerprint)
        if retry is not None:
            return SeriesResult(retry, replayed=True)
        series = (
            _current(
                TaskSeries,
                pk,
                expected_updated_at,
                missing=_("This series no longer exists. Reload the calendar."),
                changed=_(
                    "This series changed while the form was open. Reload it before saving again."
                ),
            )
            if pk is not None
            else TaskSeries(submission_key=key)
        )
        previous = {field: getattr(series, field) for field in ("crop_id", "variety_id", "area_id")}
        if pk is not None:
            previous_links = {
                ("planting", planting_pk)
                for planting_pk in series.plantings.values_list("pk", flat=True)
            }
            rule_changed = any(
                getattr(series, field) != values[field]
                for field in ("start_date", "interval", "unit", "end_date", "end_count")
            )
        else:
            previous_links = set()
            rule_changed = False
        for field, value in values.items():
            setattr(series, field, value)
        _validate_spec(series, previous)
        resolved = _resolve_links(links, previous_links)
        series.full_clean()
        series.save()
        series.plantings.set([target for target, _kind in resolved.values()])
        if pk is not None:
            _rewrite_occurrences(series, resolved, today or timezone.localdate(), rule_changed)
        receipt = PlannerSubmission(
            key=key,
            author=actor,
            kind="series",
            payload_sha256=fingerprint,
            series=series,
        )
        receipt.full_clean()
        receipt.save()
        return SeriesResult(series)


def create_series(
    *,
    actor,
    start_date,
    title="",
    note="",
    interval=1,
    unit=TaskSeries.Unit.WEEKS,
    end_date=None,
    end_count=None,
    links=(),
    crop=None,
    variety=None,
    area=None,
    label="",
    submission_key=None,
    today=None,
):
    """Write a recurring task and generate its occurrences through this month."""
    values, normalized = _series_submission(
        start_date=start_date,
        title=title,
        note=note,
        interval=interval,
        unit=unit,
        end_date=end_date,
        end_count=end_count,
        links=links,
        crop=crop,
        variety=variety,
        area=area,
        label=label,
    )
    result = _save_series(
        actor=actor,
        action="create",
        pk=None,
        values=values,
        links=normalized,
        submission_key=submission_key,
        expected_updated_at=None,
    )
    # Generation runs after the write committed; on a replay it heals a generation the
    # first attempt was interrupted before, and it is idempotent either way.
    ensure_occurrences(
        actor=actor, series=result.record, through_date=_series_horizon(result.record, today)
    )
    return result


def edit_series(
    *,
    actor,
    pk,
    start_date,
    title="",
    note="",
    interval=1,
    unit=TaskSeries.Unit.WEEKS,
    end_date=None,
    end_count=None,
    links=(),
    crop=None,
    variety=None,
    area=None,
    label="",
    submission_key=None,
    expected_updated_at,
    today=None,
):
    """Edit a series; its future uncompleted occurrences follow, the rest keep their snapshot."""
    values, normalized = _series_submission(
        start_date=start_date,
        title=title,
        note=note,
        interval=interval,
        unit=unit,
        end_date=end_date,
        end_count=end_count,
        links=links,
        crop=crop,
        variety=variety,
        area=area,
        label=label,
    )
    result = _save_series(
        actor=actor,
        action="edit",
        pk=pk,
        values=values,
        links=normalized,
        submission_key=submission_key,
        expected_updated_at=expected_updated_at,
        today=today,
    )
    ensure_occurrences(
        actor=actor, series=result.record, through_date=_series_horizon(result.record, today)
    )
    return result


def delete_series(*, actor, pk, expected_updated_at, today=None):
    """Delete a series: future uncompleted occurrences go, the rest become one-off tasks."""
    _outside_transaction(actor)
    version = receipts.version_token(expected_updated_at)
    today = today or timezone.localdate()
    with transaction.atomic(), validated_write():
        _active_actor(actor)
        series = _current(
            TaskSeries,
            _positive_id(pk, _("Choose a valid series.")),
            version,
            missing=_("This series no longer exists. Reload the calendar."),
            changed=_(
                "This series changed while the form was open. Reload it before saving again."
            ),
        )
        # Future uncompleted occurrences are deleted with their links and spec.
        PlannedTask.objects.filter(
            series_id=series.pk, planned_date__gte=today, completed_on__isnull=True
        ).delete()
        # Past and completed occurrences keep their snapshots as standalone one-off tasks.
        PlannedTask.objects.filter(series_id=series.pk).update(series=None)
        series.delete()
