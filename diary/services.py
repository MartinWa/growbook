"""The only supported diary writer: all photos and the entry commit together."""

from dataclasses import dataclass
from datetime import date as Date

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.utils.translation import gettext as _

from core import receipts
from core.media import media_operation
from core.models import Photo, User
from core.photo_storage import (
    discard_unreferenced_bundles,
    photo_bundles,
    published_uploads,
    staged_uploads,
)
from core.writes import validated_write
from garden.models import Crop, GrowingArea, Planting, Variety
from garden.services import RegisterConflict
from garden.services.events import delete_planting_event, write_event

from .actions import action_payload, execute_action, normalize_action
from .models import (
    DiaryEditSubmission,
    DiaryEntry,
    DiaryEntryEvent,
    DiaryLink,
    DiarySubmission,
)
from .permissions import can_edit_entry
from .search import entry_search_text


class SubmissionConflict(ValidationError):
    pass


class SubmissionDeleted(ValidationError):
    pass


class EntryConflict(ValidationError):
    """The entry changed, disappeared, or was deleted while the form was open."""


@dataclass(frozen=True)
class CaptureResult:
    entry: DiaryEntry
    created: bool


def payload_fingerprint(
    date, body, photos, links=(), *, title="", action=None, show_in_calendar=False
):
    payload = {
        "version": 1,
        "date": date.isoformat(),
        "body": body,
        "photos": [photo.sha256 for photo in photos],
    }
    # Keep existing unlinked receipts byte-for-byte compatible.
    if links:
        payload["links"] = sorted(links)
    # Blank titles preserve receipts issued before titles were supported.
    if title:
        payload["title"] = title
    if action is not None:
        payload["action"] = action
    # Hidden entries preserve receipts issued before calendar visibility existed.
    if show_in_calendar:
        payload["show_in_calendar"] = True
    return receipts.fingerprint(payload, sort_keys=False)


def check_receipt(key, author_id, fingerprint):
    receipt = DiarySubmission.objects.select_related("entry").filter(key=key).first()
    entry = receipts.accepted_target(
        receipt,
        author_id,
        digest=fingerprint,
        target="entry",
        conflict=SubmissionConflict(
            _(
                "This save key belongs to a different submission. "
                "Start a new entry instead; nothing was overwritten."
            )
        ),
        deleted=SubmissionDeleted(_("This entry was already deleted. It was not recreated.")),
    )
    return CaptureResult(entry, created=False) if entry is not None else None


def _normalize_title(title):
    if not isinstance(title, str):
        raise ValidationError({"title": _("Enter a title, or leave it blank.")})
    try:
        return DiaryEntry._meta.get_field("title").clean(title.strip(), None)
    except ValidationError as exc:
        raise ValidationError({"title": exc}) from exc


def _write_entry(
    *,
    author,
    date,
    title,
    body,
    show_in_calendar,
    links,
    action,
    key,
    fingerprint,
    rows,
    planting_rows,
):
    """Share fresh actor/receipt checks and one atomic writer for both media paths."""
    with transaction.atomic(), validated_write():
        if not User.objects.filter(pk=author.pk, is_active=True).exists():
            raise PermissionDenied
        result = check_receipt(key, author.pk, fingerprint)
        if result:
            return result
        resolved_links = _resolve_links(links)
        events = ()
        if action is not None:
            action_result = execute_action(action, planting_rows)
            events = action_result.events
            for planting in action_result.plantings:
                resolved_links[("planting", planting.pk)] = planting
        entry = DiaryEntry(
            date=date,
            title=title,
            body=body,
            search_text=entry_search_text(title, body),
            show_in_calendar=show_in_calendar,
            author=author,
            submission_key=key,
        )
        entry.full_clean()
        entry.save()
        _save_links(entry, resolved_links)
        _save_entry_events(entry, events)
        for position, values in enumerate(rows):
            image = Photo(entry=entry, **values, position=position)
            image.full_clean()
            image.save()
        receipt = DiarySubmission(key=key, author=author, payload_sha256=fingerprint, entry=entry)
        receipt.full_clean()
        receipt.save()
        return CaptureResult(entry, created=True)


def create_entry(
    *,
    author,
    date,
    body,
    uploads,
    submission_key,
    links=(),
    title="",
    action=None,
    planting_uploads=(),
    show_in_calendar=False,
):
    """Process outside atomic; revalidate shared state inside the serialized write."""
    if connection.in_atomic_block:
        raise RuntimeError("Call create_entry outside any existing transaction.")
    if not author.is_authenticated or not author.is_active:
        raise PermissionDenied
    if not isinstance(date, Date):
        raise ValidationError(_("Choose a valid entry date."))
    key = receipts.submission_key(
        submission_key, message=_("The save key is invalid. Reload the capture form.")
    )
    title = _normalize_title(title)
    body = body.strip()
    links = _normalize_links(links)
    uploads = list(uploads)
    action = normalize_action(action, date)
    planting_uploads = list(planting_uploads)
    if planting_uploads and (action is None or action["kind"] != "new"):
        raise ValidationError(_("Planting photos require a new planting."))
    if not body and not uploads:
        raise ValidationError(_("Write a note or add at least one photo."))
    if not uploads and not planting_uploads:
        fingerprint = payload_fingerprint(
            date,
            body,
            (),
            links,
            title=title,
            action=action_payload(action, ()),
            show_in_calendar=show_in_calendar,
        )
        return _write_entry(
            author=author,
            date=date,
            title=title,
            body=body,
            show_in_calendar=show_in_calendar,
            links=links,
            action=action,
            key=key,
            fingerprint=fingerprint,
            rows=(),
            planting_rows=(),
        )
    with (
        media_operation(),
        staged_uploads(uploads) as photos,
        staged_uploads(planting_uploads) as planting_photos,
    ):
        if (
            sum(photo.byte_count for photo in [*photos, *planting_photos])
            > settings.PHOTO_MAX_TOTAL_BYTES
        ):
            raise ValidationError(_("The selected photos exceed the total upload limit."))
        fingerprint = payload_fingerprint(
            date,
            body,
            photos,
            links,
            title=title,
            action=action_payload(action, planting_photos),
            show_in_calendar=show_in_calendar,
        )
        # Match retries before decoding against the receipt, not mutable entry fields.
        with transaction.atomic():
            if not User.objects.filter(pk=author.pk, is_active=True).exists():
                raise PermissionDenied
            result = check_receipt(key, author.pk, fingerprint)
            if result:
                return result
        with published_uploads(photos) as rows, published_uploads(planting_photos) as planting_rows:
            return _write_entry(
                author=author,
                date=date,
                title=title,
                body=body,
                show_in_calendar=show_in_calendar,
                links=links,
                action=action,
                key=key,
                fingerprint=fingerprint,
                rows=rows,
                planting_rows=planting_rows,
            )


LINK_FIELDS = {
    GrowingArea: "area",
    Crop: "crop",
    Variety: "variety",
    Planting: "planting",
}
LINK_MODELS = {field: model for model, field in LINK_FIELDS.items()}
LINK_FORM_FIELDS = {
    "area": "link_areas",
    "crop": "link_crops",
    "variety": "link_varieties",
    "planting": "link_plantings",
}


def _outside_transaction(actor):
    if connection.in_atomic_block:
        raise RuntimeError("Call diary operations outside any existing transaction.")
    if not getattr(actor, "is_authenticated", False) or not getattr(actor, "is_active", False):
        raise PermissionDenied


def _positive_id(value, message=None):
    message = message or _("Choose a valid record.")
    if type(value) is not int or value <= 0:
        raise ValidationError(message)
    return value


def _entry_for_editor(actor, pk):
    try:
        entry = DiaryEntry.objects.select_related("author").get(pk=pk)
    except DiaryEntry.DoesNotExist as exc:
        raise EntryConflict(_("This observation no longer exists. Reload the diary.")) from exc
    if not can_edit_entry(actor, entry):
        raise PermissionDenied
    return entry


def _fresh_editor(actor, entry):
    current = User.objects.filter(pk=actor.pk).first()
    if current is None or not current.is_active or not can_edit_entry(current, entry):
        raise PermissionDenied
    return current


def _normalize_links(links):
    normalized = {}
    for target in links:
        if isinstance(target, tuple) and len(target) == 2:
            field, target_pk = target
            if not isinstance(field, str) or field not in LINK_MODELS:
                raise ValidationError(_("Choose a valid record to link."))
        else:
            field = next(
                (name for model, name in LINK_FIELDS.items() if isinstance(target, model)), None
            )
            target_pk = getattr(target, "pk", None)
        if field is None:
            raise ValidationError(_("Choose a valid record to link."))
        key = (field, _positive_id(target_pk))
        if key in normalized:
            raise ValidationError(_("A record can only be linked once."))
        normalized[key] = target
    return normalized


def _resolve_links(links, previous_links=()):
    resolved = {}
    for field, target_pk in links:
        model = LINK_MODELS[field]
        form_field = LINK_FORM_FIELDS[field]
        try:
            target = model.objects.get(pk=target_pk)
        except model.DoesNotExist as exc:
            raise ValidationError({form_field: _("Choose a valid record.")}) from exc
        if field != "planting" and target.is_archived and (field, target_pk) not in previous_links:
            raise ValidationError({form_field: _("Choose an active record for a new link.")})
        resolved[(field, target_pk)] = target
    return resolved


def _save_links(entry, links):
    for (field, _target_pk), target in links.items():
        link = DiaryLink(entry=entry, **{field: target})
        link.full_clean()
        link.save()


def _save_entry_events(entry, events):
    """One row per recorded event, naming the planting the event already belongs to."""
    for event in events:
        link = DiaryEntryEvent(entry=entry, event=event, planting_id=event.planting_id)
        link.full_clean()
        link.save()


def _normalize_photo_ids(photo_ids):
    normalized = set()
    for value in photo_ids:
        if type(value) is not int or value <= 0:
            raise ValidationError(_("A selected photo is no longer available. Reload the entry."))
        normalized.add(value)
    return normalized


def _link_key(link):
    for field in ("area", "crop", "variety", "planting"):
        value = getattr(link, f"{field}_id")
        if value is not None:
            return field, value
    return None


def _edit_fingerprint(
    pk,
    date,
    body,
    links,
    remove_photo_ids,
    expected_updated_at,
    photos,
    *,
    title="",
    show_in_calendar=False,
    events=None,
):
    payload = {
        "version": 1,
        "pk": pk,
        "date": date.isoformat(),
        "body": body,
        "links": sorted(links),
        "remove_photo_ids": sorted(remove_photo_ids),
        "expected_updated_at": expected_updated_at.isoformat(),
        "photos": [photo.sha256 for photo in photos],
    }
    if title:
        payload["title"] = title
    # Entries edited before event rows were editable preserve their stored receipts.
    if events:
        payload["events"] = events
    # Hidden entries preserve edit receipts issued before calendar visibility existed.
    if show_in_calendar:
        payload["show_in_calendar"] = True
    return receipts.fingerprint(payload)


def _check_edit_receipt(key, actor, fingerprint):
    receipt = DiaryEditSubmission.objects.select_related("entry__author").filter(key=key).first()
    if receipt is None:
        return None
    entry = receipts.accepted_target(
        receipt,
        actor.pk,
        digest=fingerprint,
        target="entry",
        conflict=EntryConflict(
            _("This save key was already used with different content. Nothing was overwritten.")
        ),
        deleted=EntryConflict(_("This entry was already deleted. It was not recreated.")),
    )
    if entry is None:
        return None
    _fresh_editor(actor, entry)
    return entry


def _normalize_event_rows(rows):
    """Validate submitted rows before the receipt lookup; a row left out is only unlinked."""
    normalized = []
    seen = set()
    for row in rows:
        event_id = row.get("event")
        if event_id is not None:
            event_id = _positive_id(event_id, _("Choose a valid event."))
            if event_id in seen:
                raise ValidationError(_("An event can only be listed once."))
            seen.add(event_id)
        planting = row.get("planting")
        planting_id = (
            None
            if planting is None
            else _positive_id(getattr(planting, "pk", planting), _("Choose a valid planting."))
        )
        kind, note = row.get("kind") or "", row.get("note") or ""
        if not isinstance(kind, str) or not isinstance(note, str):
            raise ValidationError(_("Enter text, or leave this field blank."))
        planned_date, actual_date = row.get("planned_date"), row.get("actual_date")
        for field, value in (("planned_date", planned_date), ("actual_date", actual_date)):
            if value is not None and type(value) is not Date:
                raise ValidationError({field: _("Enter a valid date.")})
        remove = bool(row.get("remove"))
        recorded = (planting_id, kind, planned_date, actual_date, note.strip())
        if event_id is None and (remove or not any(recorded)):
            # An untouched extra row records nothing, and a new row cannot be removed.
            continue
        errors = {}
        if not remove:
            if planting_id is None:
                errors["planting"] = _("Choose a planting for the new event.")
            if not kind:
                errors["kind"] = _("Choose an event type.")
            if planned_date is None and actual_date is None:
                errors["actual_date"] = _("Set a planned date, an actual date, or both.")
        if errors:
            raise ValidationError(errors)
        normalized.append(
            {
                "event": event_id,
                "planting_id": planting_id,
                "expected_updated_at": receipts.version_token(row.get("expected_updated_at"))
                if event_id is not None
                else None,
                "kind": kind,
                "planned_date": planned_date,
                "actual_date": actual_date,
                "note": note.strip(),
                "remove": remove,
            }
        )
    return normalized


def _event_rows_payload(rows):
    """What a retried edit must repeat, in form order, to be the same edit."""
    return [
        {
            "event": row["event"],
            "planting": row["planting_id"],
            "kind": row["kind"],
            "planned_date": row["planned_date"].isoformat() if row["planned_date"] else None,
            "actual_date": row["actual_date"].isoformat() if row["actual_date"] else None,
            "note": row["note"],
            "remove": row["remove"],
        }
        for row in rows
    ]


def _resolve_event_rows(entry, rows):
    """Pair each row with an event this entry holds; a new row names its own planting."""
    held = {link.event_id: link for link in entry.events.select_related("planting", "event")}
    resolved = []
    for row in rows:
        if row["event"] is None:
            try:
                planting = Planting.objects.get(pk=row["planting_id"])
            except Planting.DoesNotExist as exc:
                raise ValidationError({"planting": _("Choose a valid record.")}) from exc
            recorded = None
        else:
            link = held.get(row["event"])
            if link is None:
                raise ValidationError(
                    _(
                        "A selected event no longer belongs to this observation. "
                        "Reload it before saving."
                    )
                )
            planting, recorded = link.planting, link.event
        resolved.append({**row, "planting": planting, "recorded": recorded})
    return resolved


def _unlink_event_rows(entry, rows, resolved_links):
    """Add, keep and unlink rows; the events to delete are returned for after the save."""
    # A row that removes an event is refused here, while the edit can still roll back, so a
    # stale version never leaves the entry saved with the removal silently skipped.
    for row in rows:
        if row["remove"] and row["recorded"].updated_at != row["expected_updated_at"]:
            raise RegisterConflict(
                _("This record changed while the form was open. Reload it before saving again.")
            )
    kept = [row for row in rows if not row["remove"]]
    entry.events.exclude(event_id__in=[row["event"] for row in kept if row["event"]]).delete()
    for row in kept:
        values = {
            "planting_id": row["planting"].pk,
            "kind": row["kind"],
            "planned_date": row["planned_date"],
            "actual_date": row["actual_date"],
            "note": row["note"],
        }
        if row["event"] is not None:
            write_event(values, row["event"], row["expected_updated_at"])
            continue
        event = write_event(values)
        _save_entry_events(entry, (event,))
        resolved_links[("planting", row["planting"].pk)] = row["planting"]
    return [(row["event"], row["expected_updated_at"]) for row in rows if row["remove"]]


def _remove_events(actor, removals):
    """Delete removed events once the entry saved; the garden delete runs outside a transaction."""
    for event_id, expected_updated_at in removals:
        delete_planting_event(actor=actor, pk=event_id, expected_updated_at=expected_updated_at)


def _write_entry_edit(
    *,
    actor,
    pk,
    date,
    title,
    body,
    show_in_calendar,
    links,
    remove_photo_ids,
    rows,
    event_rows,
    expected_updated_at,
    folders,
    key,
    fingerprint,
):
    """Write the entry, its links and its event rows; return the events still to delete."""
    with transaction.atomic(), validated_write():
        entry = _entry_for_editor(actor, pk)
        _fresh_editor(actor, entry)
        retry = _check_edit_receipt(key, actor, fingerprint)
        if retry is not None:
            return retry, ()
        if entry.updated_at != expected_updated_at:
            raise EntryConflict(
                _(
                    "This observation changed while the form was open. "
                    "Reload it before saving again."
                )
            )
        previous_links = {_link_key(link) for link in entry.links.all()}
        resolved_links = _resolve_links(links, previous_links)
        resolved_events = None if event_rows is None else _resolve_event_rows(entry, event_rows)

        photos = list(entry.photos.all())
        photo_ids = {photo.pk for photo in photos}
        if not remove_photo_ids <= photo_ids:
            raise ValidationError(
                _("A selected photo no longer belongs to this entry. Reload it before saving.")
            )
        remaining = [photo for photo in photos if photo.pk not in remove_photo_ids]
        if not body and not remaining and not rows:
            raise ValidationError(_("Write a note or keep at least one photo."))
        if len(remaining) + len(rows) > settings.PHOTO_MAX_COUNT:
            raise ValidationError(
                _("An entry can have no more than %(count)s photos."),
                params={"count": settings.PHOTO_MAX_COUNT},
            )

        entry.links.all().delete()
        removals = ()
        if resolved_events is not None:
            removals = tuple(_unlink_event_rows(entry, resolved_events, resolved_links))
        _save_links(entry, resolved_links)

        removed = [photo for photo in photos if photo.pk in remove_photo_ids]
        folders.extend(photo_bundles(removed))
        for photo in removed:
            photo.delete()

        entry.date = date
        entry.title = title
        entry.body = body
        entry.search_text = entry_search_text(title, body)
        entry.show_in_calendar = show_in_calendar
        entry.full_clean()
        entry.save()

        position = max((photo.position for photo in remaining), default=-1) + 1
        for offset, values in enumerate(rows):
            photo = Photo(entry=entry, **values, position=position + offset)
            photo.full_clean()
            photo.save()
        receipt = DiaryEditSubmission(
            key=key, author=actor, payload_sha256=fingerprint, entry=entry
        )
        receipt.full_clean()
        receipt.save()
        return entry, removals


def update_entry(
    *,
    actor,
    pk,
    date,
    body,
    title="",
    links=(),
    uploads=(),
    remove_photo_ids=(),
    expected_updated_at,
    submission_key=None,
    show_in_calendar=False,
    event_rows=None,
):
    """Edit atomically; an identical key/payload/version retry returns the current entry.

    ``event_rows`` is the submitted set of event rows: the entry keeps exactly those, and
    a row marked for removal also deletes its event once the entry itself is saved. A
    caller that does not edit events passes nothing and leaves them untouched.
    """
    _outside_transaction(actor)
    pk = _positive_id(pk)
    if not isinstance(date, Date):
        raise ValidationError(_("Choose a valid entry date."))
    if not isinstance(body, str):
        raise ValidationError(_("Enter text, or leave the note blank."))
    title = _normalize_title(title)
    body = body.strip()
    expected_updated_at = receipts.version_token(expected_updated_at)
    key = receipts.submission_key(submission_key)
    links = _normalize_links(links)
    remove_photo_ids = _normalize_photo_ids(remove_photo_ids)
    event_rows = None if event_rows is None else _normalize_event_rows(event_rows)
    events = None if event_rows is None else _event_rows_payload(event_rows)
    uploads = list(uploads)
    if len(uploads) > settings.PHOTO_MAX_COUNT:
        raise ValidationError(
            _("Select no more than %(count)s photos."), params={"count": settings.PHOTO_MAX_COUNT}
        )
    _entry_for_editor(actor, pk)

    folders = []
    with media_operation():
        try:
            if uploads:
                with staged_uploads(uploads) as staged:
                    fingerprint = _edit_fingerprint(
                        pk,
                        date,
                        body,
                        links,
                        remove_photo_ids,
                        expected_updated_at,
                        staged,
                        title=title,
                        show_in_calendar=show_in_calendar,
                        events=events,
                    )
                    with transaction.atomic():
                        entry = _entry_for_editor(actor, pk)
                        _fresh_editor(actor, entry)
                        retry = _check_edit_receipt(key, actor, fingerprint)
                        if retry is not None:
                            return retry
                    with published_uploads(staged) as rows:
                        entry, removals = _write_entry_edit(
                            actor=actor,
                            pk=pk,
                            date=date,
                            title=title,
                            body=body,
                            show_in_calendar=show_in_calendar,
                            links=links,
                            remove_photo_ids=remove_photo_ids,
                            rows=rows,
                            event_rows=event_rows,
                            expected_updated_at=expected_updated_at,
                            folders=folders,
                            key=key,
                            fingerprint=fingerprint,
                        )
            else:
                fingerprint = _edit_fingerprint(
                    pk,
                    date,
                    body,
                    links,
                    remove_photo_ids,
                    expected_updated_at,
                    (),
                    title=title,
                    show_in_calendar=show_in_calendar,
                    events=events,
                )
                entry, removals = _write_entry_edit(
                    actor=actor,
                    pk=pk,
                    date=date,
                    title=title,
                    body=body,
                    show_in_calendar=show_in_calendar,
                    links=links,
                    remove_photo_ids=remove_photo_ids,
                    rows=[],
                    event_rows=event_rows,
                    expected_updated_at=expected_updated_at,
                    folders=folders,
                    key=key,
                    fingerprint=fingerprint,
                )
        finally:
            discard_unreferenced_bundles(folders)
    _remove_events(actor, removals)
    return entry


def delete_entry(*, actor, pk, expected_updated_at):
    _outside_transaction(actor)
    pk = _positive_id(pk)
    expected_updated_at = receipts.version_token(expected_updated_at)
    _entry_for_editor(actor, pk)
    folders = []
    with media_operation():
        try:
            with transaction.atomic(), validated_write():
                entry = _entry_for_editor(actor, pk)
                _fresh_editor(actor, entry)
                if entry.updated_at != expected_updated_at:
                    raise EntryConflict(
                        _("This observation changed while the form was open. Reload it first.")
                    )
                folders.extend(photo_bundles(entry.photos.all()))
                entry.delete()
        finally:
            discard_unreferenced_bundles(folders)


def _entry_photo(pk):
    photo = Photo.objects.select_related("entry__author").filter(entry__isnull=False, pk=pk).first()
    if photo is None:
        raise PermissionDenied
    return photo


def update_entry_photo(*, actor, pk, caption, position, expected_updated_at):
    _outside_transaction(actor)
    pk = _positive_id(pk)
    expected_updated_at = receipts.version_token(expected_updated_at)
    if not isinstance(caption, str):
        raise ValidationError(_("Enter a caption, or leave it blank."))
    if type(position) is not int or position < 0:
        raise ValidationError(_("Enter a nonnegative whole number for the order."))
    photo = _entry_photo(pk)
    if not can_edit_entry(actor, photo.entry):
        raise PermissionDenied
    with transaction.atomic(), validated_write():
        entry = _entry_for_editor(actor, photo.entry_id)
        _fresh_editor(actor, entry)
        if entry.updated_at != expected_updated_at:
            raise EntryConflict(
                _(
                    "This observation changed while the form was open. "
                    "Reload it before saving again."
                )
            )
        photo = Photo.objects.get(pk=pk, entry=entry)
        photo.caption = caption
        photo.position = position
        photo.full_clean()
        photo.save(update_fields=["caption", "position"])
        entry.save(update_fields=["updated_at"])
    return photo


def delete_entry_photo(*, actor, pk, expected_updated_at):
    _outside_transaction(actor)
    pk = _positive_id(pk)
    expected_updated_at = receipts.version_token(expected_updated_at)
    photo = _entry_photo(pk)
    if not can_edit_entry(actor, photo.entry):
        raise PermissionDenied
    folders = []
    with media_operation():
        try:
            with transaction.atomic(), validated_write():
                entry = _entry_for_editor(actor, photo.entry_id)
                _fresh_editor(actor, entry)
                if entry.updated_at != expected_updated_at:
                    raise EntryConflict(
                        _("This observation changed while the form was open. Reload it first.")
                    )
                photo = Photo.objects.get(pk=pk, entry=entry)
                if not entry.body and entry.photos.count() == 1:
                    raise ValidationError(_("Keep at least one photo when the note is empty."))
                folders.extend(photo_bundles([photo]))
                photo.delete()
                entry.save(update_fields=["updated_at"])
        finally:
            discard_unreferenced_bundles(folders)
