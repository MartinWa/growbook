"""Validated calendar writes: planned tasks, their links and a tick."""

from dataclasses import dataclass
from datetime import date
from uuid import uuid5

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connection, transaction
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext as _

from core import receipts
from core.models import User
from core.writes import validated_write
from garden.models import Crop, GrowingArea, Planting, PlantingCycle, PlantingEvent, Variety
from garden.services import events as garden_events
from garden.services.cycles import write_cycle_transition

from . import queries
from .models import PlannedTask, PlannerSubmission, TaskLink


class PlannerConflict(ValidationError):
    """A task changed, disappeared, or was deleted while the form was open."""


@dataclass(frozen=True)
class TaskResult:
    task: PlannedTask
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


def _save_task(*, actor, action, pk, values, links, submission_key, expected_updated_at):
    """One receipted writer for create, edit, complete and reopen."""
    _outside_transaction(actor)
    if pk is not None:
        pk = _positive_id(pk)
        receipts.version_token(expected_updated_at)
    normalized_links = _normalize_links(links) if links is not None else None
    key = receipts.submission_key(submission_key)
    fingerprint = _fingerprint("task", action, pk, expected_updated_at, values, normalized_links)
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


def create_task(*, actor, planned_date, title="", note="", links=(), submission_key=None):
    values = _task_values(planned_date, title, note)
    return _save_task(
        actor=actor,
        action="create",
        pk=None,
        values=values,
        links=links,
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
):
    values = _task_values(planned_date, title, note)
    return _save_task(
        actor=actor,
        action="edit",
        pk=pk,
        values=values,
        links=links,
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
    outcome. That receipt is written only once every link reached its record, so a
    submission that left one unrecorded can be sent again and writes the rest.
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
    # A link that carries an event kind records its own event and never touches the
    # cycle; only a link written before event kinds existed starts one, and only that
    # start can answer an event link. A cycle reached through an event alone says
    # nothing about the day, so that event is dated here instead of skipped.
    started_now, records_day, written, outcomes = set(), set(), [], {}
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
    failed = any(outcome.failed for outcome in outcomes.values())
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
    return TickResult(
        completed.task, replayed=replayed, outcomes=tuple(outcomes[link.pk] for link in links)
    )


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
