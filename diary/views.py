import logging
from uuid import uuid4

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import OperationalError
from django.http import HttpResponse, QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.http import require_GET, require_http_methods

from core.forms import DeleteForm, PhotoDetailsForm, form_error, valid_post
from core.media import MediaBusy
from core.models import Photo
from garden.models import Planting
from garden.services import RegisterConflict

from .forms import CaptureForm, DiaryFilterForm, EntryEditForm, submitted_block_indexes
from .models import DiaryEntry
from .permissions import can_edit_entry
from .queries import diary_years, filter_entries
from .services import (
    EntryConflict,
    SubmissionConflict,
    SubmissionDeleted,
    create_entry,
    delete_entry,
    delete_entry_photo,
    update_entry,
    update_entry_photo,
)

logger = logging.getLogger(__name__)

ENTRY_RELATIONS = (
    "photos",
    "links__area",
    "links__crop",
    "links__variety__crop",
    "links__variety__photos",
    "links__planting__crop",
    "links__planting__photos",
    "links__planting__variety__photos",
    "events__event",
    "events__planting__crop",
)

# Edit and delete read only the entry's own photos, never photos borrowed from linked
# records, so they skip the linked photo paths the list and detail pages prefetch.
EDIT_ENTRY_RELATIONS = (
    "photos",
    "links__area",
    "links__crop",
    "links__variety__crop",
    "links__planting__crop",
    "events__event",
    "events__planting__crop",
)


def _editable_entry(request, pk):
    entry = get_object_or_404(
        DiaryEntry.objects.select_related("author").prefetch_related(*EDIT_ENTRY_RELATIONS),
        pk=pk,
    )
    if not can_edit_entry(request.user, entry):
        raise PermissionDenied
    return entry


def _filter_query(value):
    data = QueryDict(value).copy()
    data.pop("page", None)
    return data.urlencode()


def _display_photos(entry):
    """Own photos win; without any, merge linked plantings'/varieties' photos by pk."""
    own = list(entry.photos.all())
    if own:
        return own, False
    seen = set()
    merged = []
    for link in entry.links.all():
        candidates = []
        if link.planting_id is not None:
            candidates.extend(link.planting.photos.all())
            if link.planting.variety_id is not None:
                candidates.extend(link.planting.variety.photos.all())
        if link.variety_id is not None:
            candidates.extend(link.variety.photos.all())
        for photo in candidates:
            if photo.pk not in seen:
                seen.add(photo.pk)
                merged.append(photo)
    return merged, bool(merged)


def _list_context(request, *, data=None):
    data = request.GET.copy() if data is None else data.copy()
    form = DiaryFilterForm(data, years=diary_years())
    valid = form.is_valid()
    page_obj = None
    if valid:
        entries = (
            filter_entries(**form.cleaned_data)
            .select_related("author")
            .prefetch_related(*ENTRY_RELATIONS)
        )
        page_obj = Paginator(entries, 20).get_page(data.get("page"))
    else:
        page_obj = Paginator(DiaryEntry.objects.none(), 20).get_page(1)
    query = data.copy()
    query.pop("page", None)
    for entry in page_obj.object_list:
        entry.can_edit = can_edit_entry(request.user, entry)
        entry.display_photos, entry.photos_are_fallback = _display_photos(entry)
    active_filters = []
    for name, field in form.fields.items():
        value = data.get(name)
        if not value:
            continue
        selected = form.cleaned_data.get(name, value)
        display = field.label_from_instance(selected) if hasattr(selected, "pk") else selected
        remaining = query.copy()
        remaining.pop(name, None)
        active_filters.append(
            {
                "label": field.label,
                "value": display,
                "url": reverse("diary:list") + ("?" + remaining.urlencode() if remaining else ""),
            }
        )
    return {
        "form": form,
        "page_obj": page_obj,
        "querystring": query.urlencode(),
        "filter_query": query.urlencode(),
        "valid_filter": valid,
        "active_filters": active_filters,
        "diary_has_entries": DiaryEntry.objects.exists(),
    }


@require_GET
def entry_list(request):
    partial = (
        request.headers.get("HX-Request") == "true"
        and request.headers.get("HX-Target") == "diary-results"
    )
    context = _list_context(request)
    if not partial:
        context["capture_form"] = CaptureForm(quick=True)
    return render(
        request,
        "diary/_results.html" if partial else "diary/list.html",
        context,
        status=200 if context["valid_filter"] else 422,
    )


@require_GET
def entry_detail(request, pk):
    entry = get_object_or_404(
        DiaryEntry.objects.select_related("author").prefetch_related(*ENTRY_RELATIONS), pk=pk
    )
    entry.display_photos, entry.photos_are_fallback = _display_photos(entry)
    return render(
        request,
        "diary/detail.html",
        {"entry": entry, "can_edit": can_edit_entry(request.user, entry)},
    )


@require_http_methods(["GET", "POST"])
def entry_edit(request, pk):
    entry = _editable_entry(request, pk)
    links = entry.links.all()
    initial = {
        "expected_updated_at": entry.updated_at,
        "date": entry.date,
        "title": entry.title,
        "body": entry.body,
        "show_in_calendar": entry.show_in_calendar,
        "link_areas": [link.area_id for link in links if link.area_id],
        "link_crops": [link.crop_id for link in links if link.crop_id],
        "link_varieties": [link.variety_id for link in links if link.variety_id],
        "link_plantings": [link.planting_id for link in links if link.planting_id],
    }
    form = EntryEditForm(
        request.POST if request.method == "POST" else None,
        request.FILES if request.method == "POST" else None,
        entry=entry,
        initial=initial,
    )
    context = {
        "entry": entry,
        "form": form,
        "title": _("Edit observation"),
        "action": request.path,
    }
    if request.method == "POST":
        valid = valid_post(request, form, photo_fields={"photos"})
        status = 422
        if valid:
            values = form.cleaned_data
            try:
                update_entry(
                    actor=request.user,
                    pk=entry.pk,
                    date=values["date"],
                    title=values["title"],
                    body=values["body"],
                    show_in_calendar=values["show_in_calendar"],
                    links=form.selected_links,
                    uploads=values["photos"],
                    remove_photo_ids=values["remove_photos"],
                    event_rows=form.selected_event_rows,
                    expected_updated_at=values["expected_updated_at"],
                    submission_key=values["submission_key"],
                )
            except EntryConflict as exc:
                form_error(form, exc)
                status = 409
            except ValidationError as exc:
                form_error(form, exc)
            except MediaBusy, OperationalError, OSError:
                logger.exception("Entry edit failed; keep the form open for a retry.")
                form.add_error(
                    None,
                    _(
                        "The save could not be completed. Keep this form open and retry; "
                        "your note and selections are preserved."
                    ),
                )
                status = 503
            else:
                messages.success(request, _("Observation saved."))
                if request.headers.get("HX-Request") == "true":
                    response = HttpResponse(status=204)
                    response["HX-Redirect"] = entry.get_absolute_url()
                    response["X-Growbook-Saved-Key"] = str(values["submission_key"])
                    return response
                return redirect(entry)
        if request.headers.get("HX-Request") == "true":
            return render(request, "diary/form_errors.html", {"form": form}, status=status)
        context["failed"] = True
        return render(request, "diary/edit.html", context, status=status)
    return render(request, "diary/edit.html", context)


@require_http_methods(["GET", "POST"])
def entry_delete(request, pk):
    entry = _editable_entry(request, pk)
    form = DeleteForm(
        request.POST if request.method == "POST" else None,
        initial={"expected_updated_at": entry.updated_at},
    )
    context = {"entry": entry, "form": form}
    if request.method == "POST":
        if form.is_valid():
            try:
                delete_entry(
                    actor=request.user,
                    pk=entry.pk,
                    expected_updated_at=form.cleaned_data["expected_updated_at"],
                )
            except EntryConflict as exc:
                form_error(form, exc)
            except ValidationError as exc:
                form_error(form, exc)
            except MediaBusy, OperationalError, OSError:
                form.add_error(
                    None, _("Deletion could not be confirmed. Reload the entry before retrying.")
                )
                return render(request, "diary/delete.html", context, status=503)
            else:
                messages.success(request, _("Observation deleted."))
                return redirect("diary:list")
        return render(request, "diary/delete.html", context, status=422)
    return render(request, "diary/delete.html", context)


def _editable_photo(request, pk):
    photo = get_object_or_404(Photo.objects.select_related("entry__author"), pk=pk)
    if photo.entry_id is None or not can_edit_entry(request.user, photo.entry):
        raise PermissionDenied
    return photo


@require_http_methods(["GET", "POST"])
def photo_edit(request, pk):
    photo = _editable_photo(request, pk)
    form = PhotoDetailsForm(
        request.POST if request.method == "POST" else None,
        initial={
            "expected_updated_at": photo.entry.updated_at,
            "caption": photo.caption,
            "position": photo.position,
        },
    )
    context = {"photo": photo, "entry": photo.entry, "form": form}
    if request.method == "POST":
        if form.is_valid():
            try:
                update_entry_photo(
                    actor=request.user,
                    pk=photo.pk,
                    caption=form.cleaned_data["caption"],
                    position=form.cleaned_data["position"],
                    expected_updated_at=form.cleaned_data["expected_updated_at"],
                )
            except EntryConflict as exc:
                form_error(form, exc)
            except ValidationError as exc:
                form_error(form, exc)
            except OperationalError:
                form.add_error(
                    None, _("The action could not be confirmed. Reload the entry before retrying.")
                )
                return render(request, "diary/photo_edit.html", context, status=503)
            else:
                messages.success(request, _("Photo details saved."))
                return redirect(photo.entry)
        return render(request, "diary/photo_edit.html", context, status=422)
    return render(request, "diary/photo_edit.html", context)


@require_http_methods(["GET", "POST"])
def photo_delete(request, pk):
    photo = _editable_photo(request, pk)
    form = DeleteForm(
        request.POST if request.method == "POST" else None,
        initial={"expected_updated_at": photo.entry.updated_at},
    )
    context = {"photo": photo, "entry": photo.entry, "form": form}
    if request.method == "POST":
        if form.is_valid():
            try:
                delete_entry_photo(
                    actor=request.user,
                    pk=photo.pk,
                    expected_updated_at=form.cleaned_data["expected_updated_at"],
                )
            except EntryConflict as exc:
                form_error(form, exc)
            except ValidationError as exc:
                form_error(form, exc)
            except MediaBusy, OperationalError, OSError:
                form.add_error(
                    None, _("Deletion could not be confirmed. Reload the entry before retrying.")
                )
                return render(request, "diary/photo_delete.html", context, status=503)
            else:
                messages.success(request, _("Photo deleted."))
                return redirect(photo.entry)
        return render(request, "diary/photo_delete.html", context, status=422)
    return render(request, "diary/photo_delete.html", context)


@require_http_methods(["GET", "POST"])
def capture(request):
    if request.method == "GET":
        return redirect(reverse("diary:list") + "#id_body")
    quick = request.method == "POST" and request.POST.get("capture_mode") == "quick"
    if request.POST.get("choose_action") == "1":
        data = request.POST.copy()
        try:
            block_index = int(request.POST.get("choose_action_block", "0"))
        except ValueError, TypeError:
            block_index = 0
        prefix = f"block{block_index}-" if block_index > 0 else ""
        if prefix and prefix + "action_planting" not in data:
            # Name the targeted block so the re-rendered form builds its subforms.
            data[prefix + "action_planting"] = ""
        try:
            selected = int(data.get(prefix + "action_planting", ""))
        except ValueError, TypeError:
            selected = None
        planting = Planting.objects.select_related("cycle").filter(pk=selected).first()
        if planting:
            cycle = planting.cycle
            for name in list(data):
                if name.startswith(prefix + "cycle-"):
                    data.pop(name)
            data.update(
                {
                    prefix + "cycle-status": cycle.status,
                    prefix + "cycle-started_on": cycle.started_on.isoformat()
                    if cycle.started_on
                    else "",
                    prefix + "cycle-completed_on": cycle.completed_on.isoformat()
                    if cycle.completed_on
                    else "",
                    prefix + "cycle-expected_updated_at": cycle.updated_at.isoformat(),
                }
            )
            data.setlist(
                prefix + "cycle-category_ids",
                [str(pk) for pk in cycle.categories.values_list("pk", flat=True)],
            )
            for member in cycle.members.all():
                data[f"{prefix}cycle-evaluation_{member.pk}"] = member.evaluation
                data[f"{prefix}cycle-member_version_{member.pk}"] = member.updated_at.isoformat()
        form = CaptureForm(data, quick=quick)
        from django.forms.utils import ErrorDict

        for choice_form in (
            form,
            *(subform for block in form.action_blocks for subform in block.action_forms.values()),
        ):
            choice_form._errors = ErrorDict()
        if request.headers.get("HX-Request") == "true":
            block = next(
                (item for item in form.action_blocks if item.index == block_index),
                form.action_blocks[0],
            )
            return render(request, "diary/_cycle_action_fields.html", {"form": block.cycle_form})
        context = _list_context(request, data=QueryDict(data.get("filter_query", "")))
        context["capture_form"] = form
        context["failed"] = bool(request.FILES)
        return render(request, "diary/list.html", context)
    form = CaptureForm(
        request.POST if request.method == "POST" else None,
        request.FILES if request.method == "POST" else None,
        quick=quick,
    )
    status = 422
    if request.method == "POST":
        valid = valid_post(
            request,
            form,
            photo_fields={"camera", "library", "planting-photos"}
            | {
                f"block{index}-planting-photos"
                for index in submitted_block_indexes(request.POST, request.FILES)
            },
            unexpected_photo_message=_(
                "An unexpected photo field was submitted. No entry was saved."
            ),
        )
        if valid:
            values = form.cleaned_data
            actions = values["actions"]
            # One action or none keeps the original call shape and receipt bytes.
            write_actions = (
                {"actions": actions, "action_uploads": values["action_uploads"]}
                if len(actions) > 1
                else {"action": values["action"], "planting_uploads": values["planting_uploads"]}
            )
            try:
                result = create_entry(
                    author=request.user,
                    date=values["date"],
                    title=values["title"],
                    body=values["body"],
                    show_in_calendar=values["show_in_calendar"],
                    uploads=values["camera"] + values["library"],
                    submission_key=values["submission_key"],
                    links=form.selected_links,
                    **write_actions,
                )
            except (SubmissionConflict, SubmissionDeleted) as exc:
                form.add_error(None, exc)
                status = 409
            except RegisterConflict as exc:
                form.add_error(None, exc)
                status = 409
            except ValidationError as exc:
                form.action_error(exc)
            except MediaBusy, OperationalError, OSError:
                logger.exception("Capture failed; a stable submission key makes retries safe.")
                form.add_error(
                    None,
                    _(
                        "The save could not be completed. Keep this form open and retry; "
                        "the same submission will not create a duplicate."
                    ),
                )
                status = 503
            else:
                if quick and request.headers.get("HX-Request") == "true":
                    response = render(
                        request,
                        "diary/_quick_saved.html",
                        {
                            "entry": result.entry,
                            "created": result.created,
                            "next_key": uuid4(),
                        },
                    )
                    response["HX-Retarget"] = "#quick-receipt"
                    response["HX-Reswap"] = "innerHTML"
                    response["X-Growbook-Saved-Key"] = str(form.cleaned_data["submission_key"])
                    return response
                messages.success(
                    request,
                    _("Observation saved.") if result.created else _("Observation already saved."),
                )
                if request.headers.get("HX-Request") == "true":
                    response = HttpResponse(status=204)
                    response["HX-Redirect"] = result.entry.get_absolute_url()
                    response["X-Growbook-Saved-Key"] = str(form.cleaned_data["submission_key"])
                    return response
                if quick:
                    query = _filter_query(request.POST.get("filter_query", ""))
                    destination = reverse("diary:list") + ("?" + query if query else "")
                    return redirect(f"{destination}#entry-{result.entry.pk}")
                return redirect(result.entry)
        if request.headers.get("HX-Request") == "true":
            return render(request, "diary/capture_errors.html", {"form": form}, status=status)
        context = _list_context(
            request,
            data=QueryDict(request.POST.get("filter_query", "")),
        )
        context["capture_form"] = form
        context["failed"] = True
        return render(request, "diary/list.html", context, status=status)
