"""Planting overviews, scoped histories, details and maintenance forms."""

import logging
from urllib.parse import urlencode
from uuid import uuid4

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import OperationalError
from django.db.models import prefetch_related_objects
from django.db.models.functions import Coalesce
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_GET, require_http_methods

from core.forms import DeleteForm, form_error, valid_post
from core.media import MediaBusy
from diary.queries import observation_count, observations_for

from ..forms import PlantingFilterForm, PlantingForm, clean_record_id
from ..models import Crop, GrowingArea, Planting, PlantingCategory, PlantingCycle
from ..queries import (
    area_paths,
    cycle_groups,
    planting_history,
    planting_rows,
)
from ..services import RegisterConflict
from ..services import plantings as services
from ._shared import REGISTERS, deletion_return_url, return_url

logger = logging.getLogger(__name__)


@require_GET
def planting_list(request, history=False, kind=None, pk=None, status=None, category_pk=None):
    """The year overview and scoped histories share one explicit, deduplicated query."""
    scope = get_object_or_404(REGISTERS[kind][0], pk=pk) if kind else None
    data = request.GET.copy()
    history = history or data.get("all_years") == "1"
    if status is not None and status not in PlantingCycle.Status.values:
        raise Http404
    category = (
        get_object_or_404(PlantingCategory.objects.prefetch_related("photos"), pk=category_pk)
        if category_pk
        else None
    )
    category_overview = kind is None and status is None and category is None
    if not history and not data.get("year"):
        data["year"] = str(timezone.localdate().year)
    locked = set()
    if scope:
        data[kind] = str(scope.pk)
        locked.add(kind)
        if kind == "variety":
            data["crop"] = str(scope.crop_id)
            locked.add("crop")
    if not data.get("area"):
        data.pop("area_only", None)
    form = PlantingFilterForm(data)
    records, year = [], None
    valid = form.is_valid()
    if valid:
        filters = form.cleaned_data
        year = filters["year"]
        matching = planting_history(**filters)
        if status is not None:
            matching = matching.filter(cycle__status=status)
        elif category is not None:
            matching = matching.filter(cycle__categories=category)
        records = list(matching) if category_overview else planting_rows(matching)
    cards, groups = [], []
    cycles = list({record.cycle_id: record.cycle for record in records}.values())
    navigation_data = data.copy()
    if history:
        navigation_data["all_years"] = "1"
    query = "?" + navigation_data.urlencode() if navigation_data else ""
    if category_overview:
        prefetch_related_objects(cycles, "categories")
        for value in (
            PlantingCycle.Status.PLANNED,
            PlantingCycle.Status.ONGOING,
            PlantingCycle.Status.COMPLETED,
        ):
            cards.append(
                {
                    "name": value.label,
                    "url": reverse("garden:planting-status", args=[value]) + query,
                    "illustration": f"images/registers/{value}.webp",
                    "count": sum(cycle.status == value for cycle in cycles),
                }
            )
        for custom in PlantingCategory.objects.prefetch_related("photos"):
            cards.append(
                {
                    "name": custom.name,
                    "url": custom.get_absolute_url() + query,
                    "count": sum(
                        any(item.pk == custom.pk for item in cycle.categories.all())
                        for cycle in cycles
                    ),
                    "category": custom,
                    "image": custom.photos.first(),
                    "illustration": "images/registers/plantings.webp",
                }
            )
    elif records:
        groups = cycle_groups(records)
    active_filters = []
    for name, field in form.fields.items():
        if name == "area_only":
            continue
        value = form.cleaned_data.get(name, data.get(name))
        if not value:
            continue
        display = field.label_from_instance(value) if hasattr(value, "pk") else value
        if name in ("unassigned", "unknown_variety"):
            display = _("Yes")
        remaining = data.copy()
        remaining.pop(name, None)
        if name == "area":
            remaining.pop("area_only", None)
        # The overview defaults to the current year; its year stays visible while
        # All years provides the explicit route to an unbounded history.
        removable = name not in locked and (name != "year" or history)
        active_filters.append(
            {
                "label": field.label,
                "value": display,
                "url": request.path + ("?" + remaining.urlencode() if remaining else "")
                if removable
                else "",
            }
        )
    previous_url = next_url = None
    if year is not None:
        if year > 1:
            previous = data.copy()
            previous["year"] = str(year - 1)
            previous_url = request.path + "?" + previous.urlencode()
        if year < 9999:
            following = data.copy()
            following["year"] = str(year + 1)
            next_url = request.path + "?" + following.urlencode()
    create = {}
    create["next"] = request.get_full_path()
    if status:
        create["status"] = status
    if category:
        create["category"] = category.pk
    if year:
        create["year"] = year
    for field in ("crop", "variety", "area"):
        if valid and form.cleaned_data[field] is not None:
            selected = form.cleaned_data[field]
            if field == "area" and (selected.is_archived or selected.children.exists()):
                continue
            create[field] = selected.pk
    create_url = reverse("garden:planting-create") + ("?" + urlencode(create) if create else "")
    empty = {}
    if not records:
        empty = {
            "empty_heading": _("No plantings yet"),
            "empty_description": _(
                "Start a planting with a crop and growing year; add details later."
            ),
            "empty_action_url": create_url,
            "empty_action_label": _("New planting"),
        }
        scope_filters = {kind: scope} if scope else {}
        if valid and filters["area_only"] and filters["area"] is not None:
            scope_filters.update(area=filters["area"], area_only=True)
        history_path = request.path if history else reverse("garden:planting-history")
        existing = planting_history(**scope_filters)
        if status is not None:
            existing = existing.filter(cycle__status=status)
        elif category is not None:
            existing = existing.filter(cycle__categories=category)
        if status is not None or category is not None:
            history_path = request.path + "?all_years=1"
        if not valid:
            empty.update(
                empty_heading=_("Check the filters"),
                empty_description=_("Choose a valid value, or clear the filters and try again."),
                empty_action_url=history_path,
                empty_action_label=_("Clear filters"),
                empty_filter_link=True,
            )
        elif existing.exists():
            adjustable_filters = any(
                filters[field]
                for field in ("crop", "variety", "area", "unassigned", "unknown_variety")
                if field not in locked
            )
            empty.update(
                empty_heading=_("No plantings match these filters.")
                if adjustable_filters
                else _("No plantings in this growing year"),
                empty_description=_("Clear the filters to see the planting history.")
                if adjustable_filters
                else _("See all years to find earlier plans and ongoing plantings."),
                empty_action_url=history_path,
                empty_action_label=_("Clear filters") if adjustable_filters else _("All years"),
                empty_filter_link=True,
            )
        elif not Crop.objects.filter(is_archived=False).exists():
            empty.update(
                empty_description=_("Add a crop first, then plan where and when to grow it."),
                empty_action_url=reverse("garden:crop-create"),
                empty_action_label=_("New crop"),
            )
    all_years_data = data.copy()
    all_years_data.pop("year", None)
    all_years_data["all_years"] = "1"
    overview_data = data.copy()
    overview_data.pop("all_years", None)
    overview_data["year"] = str(year or timezone.localdate().year)
    observations = []
    observation_total = 0
    observations_url = ""
    if scope:
        observations = observations_for(kind, scope)
        observation_total = observation_count(kind, scope)
        observations_url = reverse("diary:list") + "?" + urlencode({kind: scope.pk})
    partial = (
        request.headers.get("HX-Request") == "true"
        and request.headers.get("HX-Target") == "planting-results"
    )
    return render(
        request,
        "garden/planting_results.html" if partial else "garden/planting_list.html",
        {
            "heading": category.name
            if category
            else PlantingCycle.Status(status).label
            if status
            else _("Planting history")
            if history
            else _("Plantings"),
            "planting_illustration": f"images/registers/{status}.webp"
            if status
            else "images/registers/plantings.webp",
            "form": form,
            "records": records,
            "cycle_count": len(cycles),
            "cycle_groups": groups,
            "show_cycle_status": scope is not None or status is None,
            "show_cycle_years": scope is not None or year is None,
            "category_cards": cards,
            "category_overview": category_overview,
            "category": category,
            "category_image": category.photos.first() if category else None,
            "category_overview_url": reverse("garden:planting-list") + query,
            "year": year,
            "area_only": bool(form.cleaned_data.get("area_only") and form.cleaned_data.get("area")),
            "scope": scope,
            "kind": kind or "planting",
            "locked_filters": locked,
            "active_filters": active_filters,
            "history": history,
            "observations": observations,
            "observation_count": observation_total,
            "observations_url": observations_url,
            "create_url": create_url,
            "previous_url": previous_url,
            "next_url": next_url,
            "overview_url": request.path + "?" + overview_data.urlencode(),
            "all_years_url": request.path
            + ("?" + all_years_data.urlencode() if all_years_data else ""),
            **empty,
        },
        status=200 if valid else 422,
    )


def _planting_context(pk):
    record = get_object_or_404(
        Planting.objects.select_related("crop", "variety", "area", "cycle").prefetch_related(
            "photos", "variety__photos", "cycle__categories"
        ),
        pk=pk,
    )
    paths = area_paths(list(GrowingArea.objects.all()))
    record.area_path = paths.get(record.area_id, "")
    record.display_label = record.label or _("Planting %(number)s") % {"number": record.pk}
    # Planting photos lead; the variety's first image stands in only when the planting has none.
    record.gallery_photos = list(record.photos.all()) or (
        list(record.variety.photos.all())[:1] if record.variety_id is not None else []
    )
    events = list(
        record.events.annotate(event_date=Coalesce("actual_date", "planned_date")).order_by(
            "event_date", "id"
        )
    )
    members = planting_rows(
        Planting.objects.filter(cycle_id=record.cycle_id).select_related("crop", "variety", "area"),
    )
    return {
        "kind": "planting",
        "record": record,
        "cycle": record.cycle,
        "members": members,
        "events": events,
        "event_count": len(events),
        "cycle_status_key": uuid4(),
        "observations": observations_for("planting", record),
        "observation_count": observation_count("planting", record),
        "observations_url": reverse("diary:list") + "?" + urlencode({"planting": record.pk}),
        "batch_members": members,
        "can_add_variety": not record.crop.is_archived,
        "add_variety_url": reverse("garden:planting-create")
        + "?"
        + urlencode({"batch_planting": record.pk, "next": record.get_absolute_url()}),
    }


@require_GET
def planting_detail(request, pk):
    context = _planting_context(pk)
    context["destination"] = return_url(request)
    context["inline"] = request.headers.get("HX-Request") == "true"
    try:
        year = int(request.GET.get("year", ""))
    except ValueError:
        year = None
    context["year"] = year if year is not None and 1 <= year <= 9999 else None
    template = (
        "garden/planting_details.html" if context["inline"] else "garden/planting_detail.html"
    )
    return render(request, template, context)


@require_http_methods(["GET", "POST"])
def planting_form(request, pk=None):
    record = (
        get_object_or_404(Planting.objects.prefetch_related("photos"), pk=pk)
        if pk is not None
        else None
    )
    destination = return_url(request)
    batch_member = None
    initial = {}
    if record:
        initial = {
            field: getattr(record, field)
            for field in PlantingForm.base_fields
            if field in {f.name for f in Planting._meta.fields}
        }
        initial["expected_updated_at"] = record.updated_at
    else:
        initial = {field: request.GET.get(field) for field in ("crop", "variety", "area")}
        try:
            year = int(request.GET.get("year", ""))
        except ValueError:
            year = timezone.localdate().year
        initial["start_year"] = year if 1 <= year <= 9999 else timezone.localdate().year
        initial["status"] = request.GET.get("status", PlantingCycle.Status.PLANNED)
        if request.GET.get("category"):
            initial["category_ids"] = [request.GET["category"]]
        raw_batch = (
            request.POST.get("batch_planting")
            if request.method == "POST"
            else request.GET.get("batch_planting")
        )
        if raw_batch:
            try:
                batch_id = clean_record_id(raw_batch)
            except ValidationError:
                batch_id = None
            if batch_id is not None:
                batch_member = Planting.objects.filter(pk=batch_id).select_related("crop").first()
                initial["batch_planting"] = batch_id
            if batch_member is not None:
                for field in ("crop_id", "area_id", "start_year", "lifespan", "end_year"):
                    initial[field.removesuffix("_id")] = getattr(batch_member, field)
    form = PlantingForm(
        request.POST if request.method == "POST" else None,
        request.FILES if request.method == "POST" else None,
        record=record,
        batch_member=batch_member,
        initial=initial,
    )
    form.fields["crop"].widget.attrs.update(
        {
            "hx-get": reverse("garden:planting-varieties"),
            "hx-trigger": "change",
            "hx-target": "#id_variety",
            "hx-swap": "outerHTML",
            "hx-include": "#id_variety, #planting-context"
            if record
            else "#id_variety, #id_batch_planting",
            "hx-sync": "this:replace",
        }
    )
    context = {
        "kind": "planting",
        "form": form,
        "record": record,
        "title": _("Edit planting")
        if record
        else _("Add variety to batch")
        if batch_member
        else _("New planting"),
        "has_photos": True,
        "action": request.path,
        "list_url": reverse("garden:planting-list"),
        "cancel_url": destination,
        "return_url": destination,
        "batch_member": batch_member,
        "photo_destination": reverse(
            "garden:planting-edit",
            args=[record.pk],
            query={"next": destination} if destination else None,
        )
        if record
        else "",
    }
    if request.method == "POST":
        if request.POST.get("choose_crop") == "1":
            context["failed"] = bool(request.FILES) or bool(
                getattr(request, "photo_upload_error", None)
            )
            return render(request, "garden/form.html", context)
        valid = valid_post(request, form, photo_fields={"photos"})
        if record is not None and not form.cleaned_data.get("expected_updated_at"):
            form.add_error(None, _("Reload the edit form before saving."))
            valid = False
        status = 422
        if valid:
            values = {**form.cleaned_data, "actor": request.user}
            values["uploads"] = values.pop("photos")
            generated_label = values.pop("generated_label")
            if pk is None:
                values.pop("expected_updated_at")
                if "status" not in request.POST:
                    for field in ("status", "started_on", "completed_on", "category_ids"):
                        values.pop(field, None)
                if values["label"] == generated_label:
                    values["label"] = ""
            else:
                values["pk"] = pk
                values.pop("batch_planting")
            writer = services.edit_planting if pk is not None else services.create_planting
            try:
                result = writer(**values)
            except RegisterConflict as exc:
                form_error(form, exc)
                status = 409
            except ValidationError as exc:
                form_error(form, exc)
            except MediaBusy, OperationalError, OSError:
                logger.exception("Planting save failed; keep the original form/key for retries.")
                form.add_error(
                    None,
                    _(
                        "The save could not be completed. "
                        "Keep this form open and retry the same submission."
                    ),
                )
                status = 503
            else:
                messages.success(
                    request, _("Record already saved.") if result.replayed else _("Record saved.")
                )
                if request.headers.get("HX-Request") == "true":
                    response = HttpResponse(status=204)
                    response["HX-Redirect"] = destination or result.record.get_absolute_url()
                    response["X-Growbook-Saved-Key"] = str(form.cleaned_data["submission_key"])
                    return response
                return redirect(destination or result.record.get_absolute_url())
        if request.headers.get("HX-Request") == "true":
            return render(request, "garden/form_errors.html", {"form": form}, status=status)
        context["failed"] = True
        return render(request, "garden/form.html", context, status=status)
    return render(request, "garden/form.html", context)


@require_GET
def planting_varieties(request):
    try:
        crop_id = clean_record_id(request.GET.get("crop"))
    except ValidationError:
        crop_id = None
    record = None
    if request.GET.get("planting"):
        try:
            planting_id = clean_record_id(request.GET["planting"], required=True)
        except ValidationError:
            return HttpResponse(status=400)
        record = get_object_or_404(Planting, pk=planting_id)
    batch_member = None
    if request.GET.get("batch_planting"):
        try:
            batch_id = clean_record_id(request.GET["batch_planting"], required=True)
        except ValidationError:
            return HttpResponse(status=400)
        batch_member = Planting.objects.filter(pk=batch_id).first()
    form = PlantingForm(record=record, batch_member=batch_member, initial={"crop": crop_id})
    try:
        current_id = clean_record_id(request.GET.get("variety"))
    except ValidationError:
        current_id = None
    if form.fields["variety"].queryset.filter(pk=current_id).exists():
        form.initial["variety"] = current_id
    return render(request, "garden/variety_options.html", {"field": form["variety"]})


@require_http_methods(["GET", "POST"])
def planting_delete(request, pk):
    context = _planting_context(pk)
    record = context["record"]
    destination = deletion_return_url(request, "planting", pk) or reverse("garden:planting-list")
    context["destination"] = destination
    form = DeleteForm(
        request.POST if request.method == "POST" else None,
        initial={"expected_updated_at": record.updated_at},
    )
    context["form"] = form
    if request.method == "POST":
        if valid_post(request, form):
            try:
                services.delete_planting(
                    actor=request.user,
                    pk=pk,
                    expected_updated_at=form.cleaned_data["expected_updated_at"],
                )
            except ValidationError as exc:
                form_error(form, exc)
            except MediaBusy, OperationalError, OSError:
                form.add_error(
                    None, _("Deletion could not be confirmed. Reload the register before retrying.")
                )
                return render(request, "garden/planting_delete.html", context, status=503)
            else:
                messages.success(request, _("Record deleted."))
                return redirect(destination)
        return render(request, "garden/planting_delete.html", context, status=422)
    return render(request, "garden/planting_delete.html", context)
