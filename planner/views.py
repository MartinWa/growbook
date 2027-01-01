"""Calendar views: the read-only month and planned tasks."""

from datetime import date
from uuid import UUID

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import OperationalError
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.http import urlencode
from django.utils.translation import gettext as _
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from core.culture import resolve_culture, week_start_for
from core.forms import DeleteForm, form_error, valid_post
from diary.models import DiaryLink
from garden.models import Planting, PlantingCycle

from . import queries, services
from .forms import CalendarFilterForm, TaskActionForm, TaskForm, parse_link
from .models import PlannedTask, TaskPlantingStart

RESULTS_ID = "calendar-results"
FILTER_FIELDS = ("type", "area", "crop", "variety", "planting")
CHIP_LIMIT = 40
RETRY_FIELDS = ("retry", "retry_task", "retry_version", "retry_date")


def _trim(value):
    text = " ".join(str(value).split())
    return text if len(text) <= CHIP_LIMIT else text[: CHIP_LIMIT - 1] + "…"


def _active_filters(request, form, year, month):
    """One removable chip per chosen filter, keeping the other choices."""
    base = reverse("planner:month", args=[year, month])
    chips = []
    for name in FILTER_FIELDS:
        # An empty select still submits its name when a form is sent without JavaScript.
        chosen = [value for value in request.GET.getlist(name) if value]
        if not chosen:
            continue
        field = form.fields[name]
        if name == "type":
            display = ", ".join(str(dict(field.choices).get(value, value)) for value in chosen)
        else:
            selected = form.cleaned_data.get(name)
            display = field.label_from_instance(selected) if selected is not None else chosen[0]
        remaining = request.GET.copy()
        for key in (name, "item", "day", "from"):
            remaining.pop(key, None)
        query = remaining.urlencode()
        chips.append(
            {
                "label": field.label,
                "value": _trim(display),
                "url": f"{base}?{query}" if query else base,
            }
        )
    return chips


def _retry_form(request, task):
    """The unfinished tick of the task shown, so it can be finished as it began.

    A tick that stops partway must resume with the submission key and record version it
    started with, and with the day it was given, rather than with a fresh key or today. The
    offer names its own task: the address may open another one, and that task's panel keeps
    its ordinary actions.
    """
    if task is None or request.GET.get("retry_task") != str(task.pk):
        return None
    try:
        key = UUID(request.GET["retry"])
        version = parse_datetime(request.GET["retry_version"])
        day = date.fromisoformat(request.GET["retry_date"])
    except AttributeError, KeyError, TypeError, ValueError:
        return None
    if version is None:
        return None
    return TaskActionForm(
        initial={"submission_key": key, "expected_updated_at": version, "completed_on": day}
    )


def _offer_tick_retry(request, task, form, day):
    """Send the reader to the panel that finishes this tick where it began.

    A tick that wrote some links and not others keeps no receipt, so the panel offers the
    same submission again, with the key, version and day it started from.
    """
    messages.error(
        request,
        _(
            "The tick did not finish, so a linked record may still be missing. Finish it "
            "below to keep the day it began with."
        ),
    )
    query = urlencode(
        {
            "retry": form.cleaned_data["submission_key"],
            "retry_task": task.pk,
            "retry_version": form.cleaned_data["expected_updated_at"].isoformat(),
            "retry_date": day.isoformat(),
        }
    )
    return redirect(f"{_task_url(task)}&{query}")


def _calendar_query(query):
    """The month's own address, without the parameters of one unfinished tick.

    The retry parameters describe a single submission. Leaving them in the address would
    carry them into the close link, the month navigation and every item link, where they
    would offer another task's tick to whoever opened it.
    """
    clean = query.copy()
    for key in RETRY_FIELDS:
        clean.pop(key, None)
    return clean


def _month_url(day):
    return reverse("planner:month", args=[day.year, day.month])


def _task_url(task):
    """The month the task is shown in, with the task opened."""
    return f"{_month_url(task.display_day)}?item=task-{task.pk}"


def _todo_items(items):
    """The month's planned tasks as the to-do panel's rows.

    The rows come from the labels the month already loaded, so the panel costs no query
    of its own; a completed task is left out, as a tick is the one thing it asked for.
    """
    rows = []
    for item in items:
        task = item.task
        if task is None or task.is_done:
            continue
        rows.append(
            {
                "item": item,
                "form": TaskActionForm(initial={"expected_updated_at": task.updated_at}),
                "links": [queries.link_label(link) for link in task.links.all()],
            }
        )
    return rows


def _month_page(request, year, month):
    """The month page and its HTMX partial share this one context."""
    today = timezone.localdate()
    if not queries.year_is_valid(year, today) or not queries.month_is_valid(month):
        raise Http404
    form = CalendarFilterForm(request.GET)
    if not form.is_valid():
        raise Http404
    address = None
    if request.GET.get("item"):
        address = queries.parse_item(request.GET["item"])
        if address is None:
            raise Http404
    day = None
    if request.GET.get("day"):
        day = queries.parse_day(request.GET["day"], year, month)
        if day is None:
            raise Http404
    # Generation on a month read is a settled, maintainer-agreed exception to the
    # POST-only write convention: the month query reads occurrence rows, so they must
    # exist before it runs. It is idempotent, runs once per request, and covers the
    # viewed month only — never the previous-year build inside month_context.
    try:
        services.ensure_month_occurrences(actor=request.user, year=year, month=month)
    except OperationalError:
        return render(
            request,
            "planner/month_retry.html",
            {"retry_url": request.get_full_path()},
            status=503,
        )
    context = queries.month_context(
        year,
        month,
        today=today,
        filters=form.values,
        address=address,
        day=day,
        # A side-column row names the surface it was read on, so its link resolves
        # against the labels that row listed rather than the filtered grid's.
        address_from=(
            request.GET.get("from") if request.GET.get("from") in queries.SIDE_COLUMNS else None
        ),
        week_start=week_start_for(resolve_culture(request)),
    )
    if address is not None and context["panel"] is None:
        raise Http404
    panel_item = (context["panel"] or {}).get("item")
    retry_form = _retry_form(request, panel_item.task if panel_item is not None else None)
    # Read the tick before dropping it from the address, so no link the page renders
    # carries it to another task or to the next month.
    request.GET = _calendar_query(request.GET)
    close_query = request.GET.copy()
    for key in ("item", "day", "from"):
        close_query.pop(key, None)
    close_url = reverse("planner:month", args=[year, month])
    if close_query:
        close_url = f"{close_url}?{close_query.urlencode()}"
    if context["panel"] is not None:
        context["panel"] = {**context["panel"], "close_url": close_url, "open": True}
        item = context["panel"].get("item")
        if item is not None and item.task is not None:
            context["panel"]["action_form"] = TaskActionForm(
                initial={
                    "expected_updated_at": item.task.updated_at,
                    "completed_on": today,
                }
            )
    context.update(
        {
            "form": form,
            "results_id": RESULTS_ID,
            "clear_filters_url": reverse("planner:month", args=[year, month]),
            "active_filters": _active_filters(request, form, year, month),
            "retry_form": retry_form,
            "todo_items": _todo_items(context["overview_items"]),
            "new_task_url": (
                f"{reverse('planner:task-new', args=[year, month])}"
                f"?date={context['new_task_date'].isoformat()}"
            ),
        }
    )
    partial = (
        request.headers.get("HX-Request") == "true"
        and request.headers.get("HX-Target") == RESULTS_ID
    )
    return render(
        request,
        "planner/_month_results.html" if partial else "planner/month.html",
        context,
    )


@require_GET
def current_month(request):
    today = timezone.localdate()
    url = reverse("planner:month", args=[today.year, today.month])
    query = _calendar_query(request.GET)
    for key in ("item", "day", "from"):
        query.pop(key, None)
    if query:
        url = f"{url}?{query.urlencode()}"
    return redirect(url)


@require_GET
def month_view(request, year, month):
    return _month_page(request, year, month)


def _valid_month(year, month):
    if not queries.year_is_valid(year) or not queries.month_is_valid(month):
        raise Http404


def _task_initial(record=None, *, planned_date=None, title="", note="", event_kind=""):
    initial = {
        "planned_date": planned_date,
        "title": title,
        "note": note,
        "event_kind": event_kind,
    }
    if record is not None:
        initial.update(
            {
                "planned_date": record.planned_date,
                "title": record.title,
                "note": record.note,
                "expected_updated_at": record.updated_at,
            }
        )
    return initial


def _link_address(link):
    """A task or diary link in the task form's address format, or nothing when it has none."""
    if link is None:
        return ()
    return next(
        (
            (field, getattr(link, f"{field}_id"))
            for field in ("area", "crop", "variety", "planting", "event")
            if getattr(link, f"{field}_id", None) is not None
        ),
        (),
    )


def _source_task_values(item, year, month):
    """Prefill a new task from a previous-year item, always asking for a date.

    The form offers plantings and one event type only, so older link shapes are mapped
    onto those: a planting link keeps its planting and kind, an outstanding event link
    becomes its planting with the event's kind, and area, crop, variety and recorded
    event links have no counterpart and are left out. Only plantings on a planned or
    ongoing cycle are copied, because the save refuses any other: a planting whose cycle
    has since finished is left out rather than preselected and then refused.
    """
    day = min(item.day.day, queries.month_bounds(year, month)[1].day)
    candidates = []
    if item.task is not None:
        title = item.task.title
        note = item.task.note
        for link in item.task.links.all():
            if link.planting_id is not None:
                candidates.append((link.planting_id, link.event_kind))
            elif link.event_id is not None and link.event.actual_date is None:
                # A recorded event belongs to the year that recorded it, so a copy does
                # not carry that link forward; an outstanding one may still be the work
                # this task is for.
                candidates.append((link.event.planting_id, link.event.kind))
    elif item.event is not None:
        planting = item.event.planting
        title = f"{item.event.get_kind_display()}: {planting.label or planting.crop}"
        note = item.event.note
        candidates.append((planting.pk, item.event.kind))
    else:
        title = item.entry.title
        note = item.entry.body.strip()
        # The calendar prefetches planting links only, and that cached queryset is
        # what ``entry.links`` returns, so ask the table for every link kind.
        entry_links = list(DiaryLink.objects.filter(entry=item.entry))
        candidates.extend(
            (link.planting_id, None) for link in entry_links if link.planting_id is not None
        )
    open_pks = set(
        Planting.objects.filter(
            pk__in={pk for pk, _kind in candidates},
            cycle__status__in=[PlantingCycle.Status.PLANNED, PlantingCycle.Status.ONGOING],
        ).values_list("pk", flat=True)
    )
    kept = [(pk, kind) for pk, kind in candidates if pk in open_pks]
    kinds = {kind for _pk, kind in kept}
    kind = kinds.pop() if len(kinds) == 1 else None
    initial = _task_initial(
        planned_date=date(year, month, day),
        title=title,
        note=note,
        event_kind=kind or "",
    )
    initial["plantings"] = [f"planting-{pk}" for pk in dict.fromkeys(pk for pk, _kind in kept)]
    return initial


def _requested_date(request, year, month):
    """A ``date`` query value inside the shown month, or its first day."""
    first, last = queries.month_bounds(year, month)
    value = request.GET.get("date")
    if value:
        try:
            chosen = date.fromisoformat(value)
        except ValueError:
            chosen = None
        if chosen is not None and first <= chosen <= last:
            return chosen
    return first


@require_http_methods(["GET", "POST"])
def task_new(request, year, month):
    _valid_month(year, month)
    planned_date = _requested_date(request, year, month)
    initial = {"planned_date": planned_date}
    current_links = ()
    if request.method != "POST" and request.GET.get("from"):
        address = queries.parse_item(request.GET["from"])
        if address is None:
            raise Http404
        item = queries.find_item(queries.previous_year_items(year, month), *address)
        if item is None:
            raise Http404
        initial = _source_task_values(item, year, month)
        current_links = tuple(parse_link(value) for value in initial.get("plantings") or ())
    form = TaskForm(
        request.POST if request.method == "POST" else None,
        initial=initial,
        current_links=current_links,
    )
    context = {
        "title": _("New task"),
        "form": form,
        "record": None,
        "action": request.path,
        "cancel_url": _month_url(planned_date),
    }
    return _task_write(request, form, context, record=None)


def _save_series(request, form, series_id):
    """Create the repeat this form carries, or edit the one it was prefilled from."""
    values = {
        "actor": request.user,
        "start_date": form.cleaned_data["planned_date"],
        "title": form.cleaned_data["title"],
        "note": form.cleaned_data["note"],
        "interval": form.cleaned_data["repeat_interval"],
        "unit": form.cleaned_data["repeat_unit"],
        "end_date": form.cleaned_data.get("repeat_end_date"),
        "end_count": form.cleaned_data.get("repeat_end_count"),
        "links": form.links,
        "crop": form.cleaned_data.get("start_crop"),
        "variety": form.cleaned_data.get("start_variety"),
        "area": form.cleaned_data.get("start_area"),
        "label": form.cleaned_data.get("start_label") or "",
        "submission_key": form.cleaned_data["submission_key"],
    }
    if series_id is not None:
        return services.edit_series(
            pk=series_id,
            expected_updated_at=form.cleaned_data.get("expected_updated_at"),
            **values,
        )
    return services.create_series(**values)


def _task_write(request, form, context, *, record):
    if request.method != "POST":
        return render(request, "planner/task_form.html", context)
    status = 422
    if valid_post(request, form):
        values = {
            "actor": request.user,
            "planned_date": form.cleaned_data["planned_date"],
            "title": form.cleaned_data["title"],
            "note": form.cleaned_data["note"],
            "links": form.links,
            # The spec travels with every one-off save: the form's clean() leaves it
            # empty in events mode, so no spec is written, and an events-mode edit of
            # a task that carried one clears it — the intended mode switch.
            "crop": form.cleaned_data.get("start_crop"),
            "variety": form.cleaned_data.get("start_variety"),
            "area": form.cleaned_data.get("start_area"),
            "label": form.cleaned_data.get("start_label") or "",
            "submission_key": form.cleaned_data["submission_key"],
        }
        series_id = record.series_id if record is not None else None
        repeat_unit = form.cleaned_data.get("repeat_unit")
        if repeat_unit and record is not None and series_id is None:
            # A one-off task never grows a repeat after the fact; say so rather than
            # silently ignoring the repeat the reader just chose.
            form.add_error("repeat_unit", _("A repeat is set when the task is created."))
        elif not repeat_unit and series_id is not None:
            # The form edits the whole repeat; clearing the repeat here would convert
            # it silently, and no write operation offers that.
            form.add_error("repeat_unit", _("To stop the repeat, delete the task instead."))
        else:
            try:
                if repeat_unit:
                    result = _save_series(request, form, series_id)
                    saved = _("Repeat already saved.") if result.replayed else _("Repeat saved.")
                    if series_id is None:
                        # A new repeat returns to the month of its anchor date.
                        target = _month_url(form.cleaned_data["planned_date"])
                    else:
                        # An edit returns to the month the occurrence was opened from. A
                        # changed rule may have re-placed that occurrence under a new key,
                        # so the landing opens no item.
                        target = _month_url(record.display_day)
                elif record is None:
                    result = services.create_task(**values)
                    saved = _("Task already saved.") if result.replayed else _("Task saved.")
                    # A new task returns to the plain month the form was opened from,
                    # with no item opened.
                    target = context["cancel_url"]
                else:
                    result = services.edit_task(
                        pk=record.pk,
                        expected_updated_at=form.cleaned_data.get("expected_updated_at"),
                        **values,
                    )
                    saved = _("Task already saved.") if result.replayed else _("Task saved.")
                    # An edit keeps the highlighted landing on the task itself.
                    target = _task_url(result.task)
            except services.PlannerConflict as exc:
                form_error(form, exc)
                status = 409
            except ValidationError as exc:
                form_error(form, exc)
            except OperationalError:
                form.add_error(
                    None,
                    _(
                        "The save could not be completed. "
                        "Keep this form open and retry the same submission."
                    ),
                )
                status = 503
            else:
                messages.success(request, saved)
                if request.headers.get("HX-Request") == "true":
                    response = HttpResponse(status=204)
                    response["HX-Redirect"] = target
                    response["X-Growbook-Saved-Key"] = str(values["submission_key"])
                    return response
                return redirect(target)
    if request.headers.get("HX-Request") == "true":
        return render(request, "planner/form_errors.html", {"form": form}, status=status)
    return render(request, "planner/task_form.html", context, status=status)


@require_http_methods(["GET", "POST"])
def task_edit(request, pk):
    record = get_object_or_404(PlannedTask, pk=pk)
    if record.series_id is not None:
        # The form edits the whole repeat, so it is prefilled from the series rather
        # than from this occurrence, and its version token is the series' own.
        form = TaskForm(
            request.POST if request.method == "POST" else None,
            series=record.series,
        )
    else:
        links = list(record.links.all())
        if request.method == "GET" and any(link.planting_id is None for link in links):
            # The form offers plantings only, so a save drops the older link shapes; say so
            # when the form is opened rather than after the reader has saved.
            messages.warning(
                request,
                _(
                    "Saving this task drops its links to growing areas, crops, varieties and "
                    "planting events, which this form no longer offers; planting links are kept."
                ),
            )
        current_links = tuple(_link_address(link) for link in links)
        # The form carries one event type for all of a task's plantings; preselect it when
        # the linked rows agree, and let the reader choose when they do not.
        kinds = {link.event_kind for link in links if link.planting_id is not None}
        kind = kinds.pop() if len(kinds) == 1 else None
        spec = None
        if request.method == "GET":
            # A one-off task that starts a planting keeps its spec across unrelated
            # edits, so the form prefills it and a save never clears it silently. A
            # bound form renders the submitted values, so only a GET needs the row.
            spec = TaskPlantingStart.objects.filter(task_id=record.pk).first()
        form = TaskForm(
            request.POST if request.method == "POST" else None,
            initial=_task_initial(record, event_kind=kind or ""),
            current_links=current_links,
            spec=spec,
        )
    context = {
        "title": _("Edit task"),
        "form": form,
        "record": record,
        "action": request.path,
        "cancel_url": _month_url(record.display_day),
    }
    return _task_write(request, form, context, record=record)


def _action(request, pk, *, complete):
    """Tick a task off or reopen it, then return to the month it is shown in."""
    record = get_object_or_404(PlannedTask, pk=pk)
    form = TaskActionForm(request.POST)
    if not valid_post(request, form):
        messages.error(request, _("The task was not changed. Reload the calendar and try again."))
        return redirect(_month_url(record.display_day))
    # The day this submission was given, so a retry can keep it instead of defaulting to today.
    day = form.cleaned_data.get("completed_on") or timezone.localdate()
    try:
        if complete:
            result = services.tick_task(
                actor=request.user,
                pk=record.pk,
                completed_on=day,
                submission_key=form.cleaned_data["submission_key"],
                expected_updated_at=form.cleaned_data["expected_updated_at"],
            )
            messages.success(
                request, _("Task already done.") if result.replayed else _("Task done.")
            )
            for outcome in result.outcomes:
                if outcome.failed:
                    messages.warning(request, outcome.message)
                elif outcome.written:
                    messages.success(request, outcome.message)
                else:
                    messages.info(request, outcome.message)
            if any(outcome.failed for outcome in result.outcomes):
                # The task now stands completed, so its own month is where the offer is read.
                return _offer_tick_retry(request, result.task, form, day)
        else:
            result = services.reopen_task(
                actor=request.user,
                pk=record.pk,
                submission_key=form.cleaned_data["submission_key"],
                expected_updated_at=form.cleaned_data["expected_updated_at"],
            )
            messages.success(
                request, _("Task already reopened.") if result.replayed else _("Task reopened.")
            )
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect(_month_url(record.display_day))
    except OperationalError:
        fresh = PlannedTask.objects.filter(pk=record.pk).first() or record
        if complete:
            # The tick stopped partway, and a record reached before the stop is kept.
            return _offer_tick_retry(request, fresh, form, day)
        messages.error(
            request,
            _("The change could not be completed. Reload the calendar and try again."),
        )
        return redirect(_month_url(fresh.display_day))
    return redirect(_task_url(result.task))


@require_POST
def task_complete(request, pk):
    return _action(request, pk, complete=True)


@require_POST
def task_reopen(request, pk):
    return _action(request, pk, complete=False)


@require_http_methods(["GET", "POST"])
def task_delete(request, pk):
    record = get_object_or_404(PlannedTask, pk=pk)
    series = record.series if record.series_id is not None else None
    form = DeleteForm(
        request.POST if request.method == "POST" else None,
        # The version token of a repeat-bound task is the series' own: the POST
        # deletes the series, not just this occurrence.
        initial={"expected_updated_at": (series or record).updated_at},
    )
    context = {
        "task": record,
        "form": form,
        "cancel_url": _month_url(record.display_day),
        "repeat": series is not None,
    }
    if request.method == "POST":
        status = 422
        if valid_post(request, form):
            try:
                if series is not None:
                    services.delete_series(
                        actor=request.user,
                        pk=series.pk,
                        expected_updated_at=form.cleaned_data["expected_updated_at"],
                    )
                else:
                    services.delete_task(
                        actor=request.user,
                        pk=record.pk,
                        expected_updated_at=form.cleaned_data["expected_updated_at"],
                    )
            except ValidationError as exc:
                form_error(form, exc)
                status = 409
            except OperationalError:
                form.add_error(
                    None, _("Deletion could not be confirmed. Reload the calendar before retrying.")
                )
                status = 503
            else:
                messages.success(
                    request,
                    _("Repeat deleted.") if series is not None else _("Task deleted."),
                )
                return redirect(_month_url(record.display_day))
        return render(request, "planner/task_delete.html", context, status=status)
    return render(request, "planner/task_delete.html", context)
