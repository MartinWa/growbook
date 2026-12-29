"""Month reads with one placement rule for every calendar source."""

import calendar
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta

from django.db.models import Prefetch, Q
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext as _

from diary.models import DiaryEntry, DiaryEntryEvent, DiaryLink
from garden.models import GrowingArea, PlantingEvent
from garden.queries import descendant_ids

from .models import PlannedTask, TaskLink

FIRST_YEAR = 2000
EXCERPT_LENGTH = 80
# Only planting links can pair an entry with an event; prefetch nothing else.
ENTRY_LINKS = Prefetch("links", queryset=DiaryLink.objects.filter(planting__isnull=False))
TASK_LINKS = Prefetch(
    "links",
    queryset=TaskLink.objects.select_related(
        "area", "crop", "variety__crop", "planting__crop", "event__planting"
    ),
)


def year_range(today=None):
    today = today or timezone.localdate()
    return FIRST_YEAR, today.year + 1


def year_is_valid(year, today=None):
    first, last = year_range(today)
    return first <= year <= last


def month_is_valid(month):
    return type(month) is int and 1 <= month <= 12


def month_bounds(year, month):
    return date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])


def task_label(task):
    """Title, then the first note line, then the planned date for a text-only task."""
    if task.title:
        return task.title
    lines = task.note.strip().splitlines()
    excerpt = lines[0].strip() if lines else ""
    if not excerpt:
        return date_format(task.planned_date, "DATE_FORMAT")
    if len(excerpt) > EXCERPT_LENGTH:
        return excerpt[: EXCERPT_LENGTH - 1].rstrip() + "…"
    return excerpt


def entry_label(entry):
    """Title, then the first note line, then the localized date for a photo-only entry."""
    if entry.title:
        return entry.title
    lines = entry.body.strip().splitlines()
    excerpt = lines[0].strip() if lines else ""
    if not excerpt:
        return date_format(entry.date, "DATE_FORMAT")
    if len(excerpt) > EXCERPT_LENGTH:
        return excerpt[: EXCERPT_LENGTH - 1].rstrip() + "…"
    return excerpt


def link_label(link):
    """One line naming a task's linked record; an event names its kind and its day."""
    if link.event_id is not None:
        event = link.event
        day = event.actual_date or event.planned_date
        return f"{event.get_kind_display()} · {date_format(day, 'DATE_FORMAT')}"
    if link.planting_id is not None and link.event_kind:
        return f"{link.get_event_kind_display()} · {link.planting}"
    return str(link.target)


def _label_without_repeats(label, parts):
    """What a planting label adds beyond the crop chain, which a cell has already said.

    Real labels restate their crop and variety, in either order and joined by a space or a
    hyphen, and one cell stub has room only for what is left: on a Tomato / Sungold F1
    planting, "Tomato Sungold F1 2026" and "Sungold F1 2026" both add just "2026". The
    longest name goes first and each name once, so "Pepper Red" is not eaten by its own
    "Pepper" prefix, and "Red-hot" survives a "Red" variety.
    """
    unused = sorted(parts, key=len, reverse=True)
    while True:
        for part in unused:
            head, rest = label[: len(part)], label[len(part) :]
            boundary = not rest or rest[:1] in (" ", "-")
            if part and boundary and head.casefold() == part.casefold():
                break
        else:
            return label
        label = rest.lstrip(" -")
        unused.remove(part)


ITEM_SEPARATOR = "-"
ITEM_KINDS = ("event", "entry", "task")
# The side column's lists read the unfiltered month, so an opened row keeps their labels.
SIDE_COLUMNS = ("overview", "todo")
CELL_LIMIT = 3
# A day is at most two digits and a signed 64-bit primary key at most nineteen; eighteen
# keeps every real address short, and Python's own int() rejects more than 4,300 digits.
MAX_ADDRESS_DIGITS = 18


def _positive_int(value):
    """Parse ASCII digits only; ``int()`` alone accepts signs, spaces and underscores."""
    if not isinstance(value, str) or not value.isascii() or not value.isdigit():
        return None
    if len(value) > MAX_ADDRESS_DIGITS:
        return None
    number = int(value)
    return number if number > 0 else None


def parse_item(value):
    """Return ``(kind, pk)`` for an ``item=`` address, or None when it is not one."""
    if not isinstance(value, str):
        return None
    kind, separator, number = value.partition(ITEM_SEPARATOR)
    if not separator or kind not in ITEM_KINDS:
        return None
    pk = _positive_int(number)
    return (kind, pk) if pk is not None else None


def parse_day(value, year, month):
    """Return the day of the month named by ``day=``, or None when it is not one."""
    number = _positive_int(value)
    if number is None or number > calendar.monthrange(year, month)[1]:
        return None
    return date(year, month, number)


@dataclass(frozen=True)
class CalendarItem:
    """One rendered label: a task, an event, an entry, or the pair a save created together."""

    day: date
    event: PlantingEvent | None = None
    entry: DiaryEntry | None = None
    task: PlannedTask | None = None

    @property
    def pk(self):
        for record in (self.task, self.event, self.entry):
            if record is not None:
                return record.pk
        raise ValueError("A calendar item needs one record.")

    @property
    def kind(self):
        if self.task is not None:
            return "task"
        if self.event is not None and self.entry is not None:
            return "combined"
        return "event" if self.event is not None else "entry"

    @property
    def planned(self):
        if self.task is not None:
            return self.task.completed_on is None
        return self.event is not None and self.event.actual_date is None

    @property
    def state_label(self):
        if self.task is None and self.event is None:
            return ""
        return _("Planned") if self.planned else _("Done")

    @property
    def title(self):
        if self.task is not None:
            return task_label(self.task)
        if self.entry is not None:
            return entry_label(self.entry)
        # The cell names an event by its crop; the type is a hidden label and the panel's meta.
        planting = self.event.planting
        parts = [str(planting.crop)]
        if planting.variety_id:
            parts.append(planting.variety.name)
        label = _label_without_repeats(planting.label, parts)
        if label:
            parts.append(label)
        return " · ".join(parts)

    @property
    def kind_labels(self):
        """The item's kind as text: a cell has no badge left to name it to a screen reader."""
        if self.task is not None:
            return (_("Task"),)
        if self.entry is not None:
            labels = [_("Diary")]
            if self.event is not None:
                labels.append(str(self.event.get_kind_display()))
            return tuple(labels)
        return (str(self.event.get_kind_display()),)

    @property
    def kind_icons(self):
        """The sprite symbols a month cell shows for this item, in reading order."""
        if self.task is not None:
            return ("icon-list-todo",)
        if self.entry is not None and self.event is not None:
            return ("icon-notebook-pen", "icon-sprout")
        return ("icon-notebook-pen",) if self.entry is not None else ("icon-sprout",)

    @property
    def context_parts(self):
        """Where the record sits, kept apart: an area's own name may contain " · "."""
        if self.task is not None:
            # A task names each of its links, so every linked planting and its event
            # type stay visible where only one line of context fits.
            return tuple(link_label(link) for link in self.task.links.all())
        if self.event is None:
            return ()
        planting = self.event.planting
        parts = [planting.label or str(planting.crop)]
        if planting.area_id:
            parts.append(planting.area.name)
        return tuple(parts)

    @property
    def context(self):
        return " · ".join(self.context_parts)

    @property
    def meta(self):
        """State, kind and context as text, never colour alone.

        A stand-alone event's title already is its planting's crop chain, so only that part is
        left out here; the growing area is kept whole, because its own name may contain " · "
        and says what the title cannot. Every other kind keeps all of its context.
        """
        context = list(self.context_parts)
        if self.event is not None and self.entry is None:
            context = context[1:]
        parts = [self.state_label, *self.kind_labels, *context]
        return " · ".join(part for part in parts if part)

    @property
    def entry_url(self):
        return self.entry.get_absolute_url() if self.entry is not None else ""

    @property
    def event_url(self):
        return self.event.get_absolute_url() if self.event is not None else ""

    @property
    def task_url(self):
        return self.task.get_absolute_url() if self.task is not None else ""

    @property
    def primary_url(self):
        return self.entry_url or self.event_url or self.task_url

    @property
    def item_param(self):
        """The ``?item=`` address of this label; a combined item is led by its entry."""
        if self.task is not None:
            return f"task{ITEM_SEPARATOR}{self.task.pk}"
        if self.entry is not None:
            return f"entry{ITEM_SEPARATOR}{self.entry.pk}"
        return f"event{ITEM_SEPARATOR}{self.event.pk}"

    @property
    def element_id(self):
        return f"calendar-item-{self.item_param}"

    @property
    def overview_element_id(self):
        """The overview row's own id, so one label can be linked from two places."""
        return f"calendar-overview-item-{self.item_param}"

    @property
    def todo_element_id(self):
        """The to-do row's own id, for the second side-column list."""
        return f"calendar-todo-item-{self.item_param}"

    @property
    def entry_note(self):
        return self.entry.body.strip() if self.entry is not None else ""

    @property
    def event_note(self):
        return self.event.note.strip() if self.event is not None else ""

    @property
    def task_note(self):
        return self.task.note.strip() if self.task is not None else ""

    @property
    def task_planned_date(self):
        return self.task.planned_date if self.task is not None else None

    @property
    def sort_key(self):
        kinds = {"combined": 0, "event": 1, "entry": 2, "task": 3}
        return (self.day, not self.planned, kinds[self.kind], self.title.casefold(), self.pk)


@dataclass(frozen=True)
class CalendarDay:
    day: date
    in_month: bool
    is_today: bool
    items: list = field(default_factory=list)

    @property
    def hidden_count(self):
        """How many labels the truncated cell leaves to the day panel."""
        return max(len(self.items) - CELL_LIMIT, 0)


def _area_ids(area):
    return descendant_ids(list(GrowingArea.objects.all()), area.pk)


def event_queryset(*, area=None, crop=None, variety=None, planting=None):
    """Planting events filtered the way their planting is recorded."""
    events = PlantingEvent.objects.select_related(
        "planting__crop", "planting__variety", "planting__area", "planting__cycle"
    )
    if area is not None:
        events = events.filter(planting__area_id__in=_area_ids(area))
    if crop is not None:
        events = events.filter(planting__crop_id=crop.pk)
    if variety is not None:
        events = events.filter(planting__variety_id=variety.pk)
    if planting is not None:
        events = events.filter(planting_id=planting.pk)
    return events


def entry_queryset(*, area=None, crop=None, variety=None, planting=None):
    """Entries filtered through their links, including child areas and linked plantings."""
    entries = DiaryEntry.objects
    if area is not None:
        area_ids = _area_ids(area)
        entries = entries.filter(
            Q(links__area_id__in=area_ids) | Q(links__planting__area_id__in=area_ids)
        )
    if crop is not None:
        entries = entries.filter(
            Q(links__crop_id=crop.pk)
            | Q(links__variety__crop_id=crop.pk)
            | Q(links__planting__crop_id=crop.pk)
        )
    if variety is not None:
        entries = entries.filter(
            Q(links__variety_id=variety.pk) | Q(links__planting__variety_id=variety.pk)
        )
    if planting is not None:
        entries = entries.filter(links__planting_id=planting.pk)
    return entries.distinct()


def task_queryset(*, area=None, crop=None, variety=None, planting=None):
    """Tasks filtered through their links, like diary entries."""
    tasks = PlannedTask.objects.all()
    if area is not None:
        area_ids = _area_ids(area)
        tasks = tasks.filter(
            Q(links__area_id__in=area_ids)
            | Q(links__planting__area_id__in=area_ids)
            | Q(links__event__planting__area_id__in=area_ids)
        )
    if crop is not None:
        tasks = tasks.filter(
            Q(links__crop_id=crop.pk)
            | Q(links__variety__crop_id=crop.pk)
            | Q(links__planting__crop_id=crop.pk)
            | Q(links__event__planting__crop_id=crop.pk)
        )
    if variety is not None:
        tasks = tasks.filter(
            Q(links__variety_id=variety.pk)
            | Q(links__planting__variety_id=variety.pk)
            | Q(links__event__planting__variety_id=variety.pk)
        )
    if planting is not None:
        tasks = tasks.filter(
            Q(links__planting_id=planting.pk) | Q(links__event__planting_id=planting.pk)
        )
    return tasks.distinct()


def _pair(items, event_item, entry, show_events):
    """One label for one save: the entry leads and the event keeps its link."""
    event = event_item.event
    items.pop(("event", event.pk), None)
    if show_events:
        items[("event", event.pk)] = CalendarItem(day=event_item.day, event=event, entry=entry)
    else:
        items[("entry", entry.pk)] = CalendarItem(day=event_item.day, entry=entry)


def _inferred_event(entry, by_planting, claimed):
    """The one event an unlinked entry belongs with, or None when that is a guess.

    Entries written before the link existed, and events recorded on the plantings
    page, are paired read-only. Between two plantings and between two events on the
    same day the pairing would be a guess, so those records stay separate.
    """
    planting_ids = {link.planting_id for link in entry.links.all() if link.planting_id is not None}
    if len(planting_ids) != 1:
        return None
    candidates = by_planting.get((planting_ids.pop(), entry.date), ())
    if len(candidates) != 1:
        return None
    event = candidates[0]
    return None if event.pk in claimed else event


def month_items(year, month, *, area=None, crop=None, variety=None, planting=None, kinds=None):
    """Every label for one month, with an entry and its event rendered once."""
    start, end = month_bounds(year, month)
    filters = {"area": area, "crop": crop, "variety": variety, "planting": planting}
    show_events = kinds is None or "event" in kinds
    show_entries = kinds is None or "entry" in kinds
    show_tasks = kinds is None or "task" in kinds
    if not (show_events or show_entries or show_tasks):
        return []
    events = event_queryset(**filters).filter(
        Q(actual_date__range=(start, end))
        | Q(actual_date__isnull=True, planned_date__range=(start, end))
    )
    by_event = {}
    by_planting = defaultdict(list)
    for event in events:
        day = event.actual_date or event.planned_date
        by_event[event.pk] = CalendarItem(day=day, event=event)
        by_planting[(event.planting_id, day)].append(event)
    items = {("event", pk): item for pk, item in by_event.items()} if show_events else {}
    if show_entries:
        entries = list(
            entry_queryset(**filters)
            .filter(show_in_calendar=True, date__range=(start, end))
            .prefetch_related(ENTRY_LINKS)
            .order_by("date", "created_at", "pk")
        )
        shown = {entry.pk for entry in entries}
        # Every recorded event in the month is reserved, including the events of an observation
        # that is not shown, so an inference can never take an event from the save that made it.
        # Each shown observation keeps all of its rows in order, whatever month they fall in,
        # so its first recorded event stays the one it is paired with.
        recorded = defaultdict(list)
        claimed = set()
        for entry_id, event_id in (
            DiaryEntryEvent.objects.filter(Q(entry_id__in=shown) | Q(event_id__in=by_event.keys()))
            .order_by("id")
            .values_list("entry_id", "event_id")
        ):
            if entry_id in shown:
                recorded[entry_id].append(event_id)
            if event_id in by_event:
                claimed.add(event_id)
        inferred = []
        # Recorded links first, so an inference can never take an event from its own save.
        for entry in entries:
            event_ids = recorded.get(entry.pk, [])
            if not event_ids:
                inferred.append(entry)
                continue
            item = by_event.get(event_ids[0])
            if item is None:
                # The event is outside the month or filtered out: the entry keeps its date.
                items[("entry", entry.pk)] = CalendarItem(day=entry.date, entry=entry)
            else:
                _pair(items, item, entry, show_events)
        for entry in inferred:
            event = _inferred_event(entry, by_planting, claimed)
            if event is None:
                items[("entry", entry.pk)] = CalendarItem(day=entry.date, entry=entry)
                continue
            claimed.add(event.pk)
            _pair(items, by_event[event.pk], entry, show_events)
    if show_tasks:
        # A completed task moves to the day it was done and does not appear twice.
        for task in (
            task_queryset(**filters)
            .filter(
                Q(completed_on__range=(start, end))
                | Q(completed_on__isnull=True, planned_date__range=(start, end))
            )
            .prefetch_related(TASK_LINKS)
        ):
            items[("task", task.pk)] = CalendarItem(day=task.display_day, task=task)
    return sorted(items.values(), key=lambda item: item.sort_key)


def find_item(items, kind, pk):
    """The month label an ``item=`` address names within one set of labels."""
    for item in items:
        if kind == "entry" and item.entry is not None and item.entry.pk == pk:
            return item
        if kind == "event" and item.event is not None and item.event.pk == pk:
            return item
        if kind == "task" and item.task is not None and item.task.pk == pk:
            return item
    return None


def previous_year_items(year, month, **filters):
    """The same month one year earlier, bounded like month navigation."""
    previous = year - 1
    if previous < FIRST_YEAR:
        return []
    return month_items(previous, month, **filters)


def _shift(year, month, delta):
    index = year * 12 + (month - 1) + delta
    shifted_year, shifted_month = divmod(index, 12)
    return shifted_year, shifted_month + 1


def _navigation(year, month, today=None):
    first_year, last_year = year_range(today)
    if not first_year <= year <= last_year:
        return None
    return {
        "year": year,
        "month": month,
        "label": date_format(date(year, month, 1), "F Y"),
        "url": reverse("planner:month", args=[year, month]),
    }


def weekday_names(week_start=0):
    base = date(2024, 1, 1) + timedelta(days=week_start)
    return [date_format(base + timedelta(days=offset), "D") for offset in range(7)]


def _return_focus(item, address_from):
    """The row that opened the panel, so closing it returns there."""
    if address_from == "overview":
        return item.overview_element_id
    if address_from == "todo":
        return item.todo_element_id
    return item.element_id


def _panel(items, unfiltered, address=None, day=None, address_from=None):
    """One opened item outranks one opened day, and both are rendered server-side.

    A link names the labels of the surface it was read on: a side-column row lists the
    unfiltered month, so it resolves there even when the filters would have shown that
    record differently or not at all, while the grid's own link resolves against the
    filtered labels first. Both fall back to the other list rather than appearing to
    show nothing.
    """
    if address is not None:
        from_side_column = address_from in SIDE_COLUMNS
        sources = (unfiltered, items) if from_side_column else (items, unfiltered)
        item = None
        for source in sources:
            item = find_item(source, *address)
            if item is not None:
                break
        if item is None:
            return None
        return {
            "kind": "item",
            "item": item,
            "date_value": item.day,
            "date_label": date_format(item.day, "l j F Y"),
            "return_focus": _return_focus(item, address_from),
            "overview_open": address_from == "overview",
            "todo_open": address_from == "todo",
        }
    if day is not None:
        return {
            "kind": "day",
            "day": day,
            "date_value": day,
            "items": [value for value in items if value.day == day],
            "date_label": date_format(day, "l j F Y"),
            "return_focus": f"calendar-more-{day.day}",
        }
    return None


def month_context(
    year,
    month,
    *,
    today=None,
    filters=None,
    address=None,
    day=None,
    address_from=None,
    week_start=0,
):
    today = today or timezone.localdate()
    filters = filters or {}
    start, _ = month_bounds(year, month)
    items = month_items(year, month, **filters)
    # One unfiltered build serves the side column and the panel's fallback, and an
    # unfiltered month is the same list twice, so it is never built twice.
    unfiltered = items if not any(filters.values()) else month_items(year, month)
    by_day = defaultdict(list)
    for value in items:
        by_day[value.day].append(value)
    weeks = [
        [
            CalendarDay(
                day=date_value,
                in_month=date_value.year == year and date_value.month == month,
                is_today=date_value == today,
                items=by_day.get(date_value, []),
            )
            for date_value in week
        ]
        for week in calendar.Calendar(week_start).monthdatescalendar(year, month)
    ]
    previous = _shift(year, month, -1)
    following = _shift(year, month, 1)
    return {
        "year": year,
        "month": month,
        "month_label": date_format(start, "F Y"),
        "weekdays": weekday_names(week_start),
        "weeks": weeks,
        "items": items,
        "has_items": bool(items),
        "cell_limit": CELL_LIMIT,
        "previous": _navigation(*previous, today=today),
        "following": _navigation(*following, today=today),
        "previous_year_items": previous_year_items(year, month, **filters),
        "previous_year_label": date_format(date(year - 1, month, 1), "F Y")
        if year - 1 >= FIRST_YEAR
        else "",
        # The side column reads the same labels unfiltered: one placement rule, so a day
        # cell and the overview never disagree about what happened.
        "overview_items": unfiltered,
        "vignette": f"images/calendar/{calendar.month_name[month].lower()}.webp",
        # The header's srcset offers the half-size file to standard-density screens.
        "vignette_half": f"images/calendar/{calendar.month_name[month].lower()}-600.webp",
        "new_task_date": today if (today.year, today.month) == (year, month) else start,
        "panel": _panel(items, unfiltered, address, day, address_from),
    }
