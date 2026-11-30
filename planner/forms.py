"""Calendar filters and task forms."""

from uuid import uuid4

from django import forms
from django.db.models import Q
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext_lazy as _

from core.forms import AreaPathChoiceField, VersionField, describe_fields
from diary.forms import PlantingFilterField
from garden.forms import clean_record_id
from garden.models import Crop, GrowingArea, Planting, PlantingEvent, Variety
from garden.queries import area_paths

TYPE_CHOICES = (
    ("event", _("Planting events")),
    ("entry", _("Diary observations")),
    ("task", _("Planned tasks")),
)

LINK_GROUPS = (
    ("area", _("Growing areas")),
    ("crop", _("Crops")),
    ("variety", _("Varieties")),
    ("planting", _("Plantings")),
    ("event", _("Planned planting events")),
)


def link_choices(current=()):
    """Grouped optional link targets, keeping a current link selectable."""
    current_keys = set(current)
    areas = list(GrowingArea.objects.all())
    paths = area_paths(areas)
    crops = Crop.objects.all()
    varieties = Variety.objects.select_related("crop")
    plantings = Planting.objects.select_related("crop", "variety", "area")
    # A dated event has nothing left to tick, so only an outstanding one is offered —
    # and one this task already links, whatever its date, so editing keeps the link.
    linked_events = [pk for field, pk in current_keys if field == "event"]
    events = (
        PlantingEvent.objects.filter(Q(actual_date__isnull=True) | Q(pk__in=linked_events))
        .select_related("planting__crop", "planting__variety", "planting__area")
        .order_by("planned_date", "id")
    )

    def kept(field, record):
        return not record.is_archived or (field, record.pk) in current_keys

    def area_label(area):
        return paths.get(area.pk, area.name)

    def event_label(event):
        day = event.planned_date or event.actual_date
        return " · ".join(
            [
                str(event.get_kind_display()),
                date_format(day, "DATE_FORMAT"),
                planting_label(event.planting),
            ]
        )

    def planting_label(planting):
        parts = [str(planting.crop)]
        if planting.variety_id:
            parts.append(planting.variety.name)
        if planting.area_id:
            parts.append(paths.get(planting.area_id, planting.area.name))
        parts.append(str(planting.start_year))
        parts.append(planting.label or _("Planting %(number)s") % {"number": planting.pk})
        return " · ".join(parts)

    rows = {
        "area": [(f"area-{area.pk}", area_label(area)) for area in areas if kept("area", area)],
        "crop": [(f"crop-{crop.pk}", crop.name) for crop in crops if kept("crop", crop)],
        "variety": [
            (f"variety-{variety.pk}", f"{variety.crop.name} · {variety.name}")
            for variety in varieties
            if kept("variety", variety)
        ],
        "planting": [
            (f"planting-{planting.pk}", planting_label(planting)) for planting in plantings
        ],
        "event": [(f"event-{event.pk}", event_label(event)) for event in events],
    }
    return [(label, rows[field]) for field, label in LINK_GROUPS]


def parse_link(value):
    """``area-12`` in the form, ``("area", 12)`` in the service."""
    if not value:
        return ()
    field, _separator, number = value.partition("-")
    if field not in {name for name, _label in LINK_GROUPS}:
        raise forms.ValidationError(_("Choose a valid record to link."))
    try:
        return (field, clean_record_id(number))
    except forms.ValidationError as exc:
        raise forms.ValidationError(_("Choose a valid record to link.")) from exc


class ChoiceToggleField(forms.MultipleChoiceField):
    """Blank query values mean no toggle; only real choices count as selections."""

    def clean(self, value):
        return super().clean([item for item in (value or []) if item])


class CalendarFilterForm(forms.Form):
    type = ChoiceToggleField(
        label=_("Item type"),
        choices=TYPE_CHOICES,
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )
    area = AreaPathChoiceField(
        label=_("Growing area"),
        queryset=GrowingArea.objects.all(),
        required=False,
        empty_label=_("All areas"),
    )
    crop = forms.ModelChoiceField(
        label=_("Crop"),
        queryset=Crop.objects.all(),
        required=False,
        empty_label=_("All crops"),
    )
    variety = forms.ModelChoiceField(
        label=_("Variety"),
        queryset=Variety.objects.select_related("crop"),
        required=False,
        empty_label=_("All varieties"),
    )
    planting = PlantingFilterField(
        label=_("Planting"),
        queryset=Planting.objects.select_related("crop", "variety", "area"),
        required=False,
        empty_label=_("All plantings"),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        paths = area_paths(list(GrowingArea.objects.all()))
        self.fields["area"].paths = paths
        self.fields["planting"].paths = paths
        self.fields["planting"].queryset = Planting.objects.select_related(
            "crop", "variety", "area"
        ).order_by("-start_year", "crop__name_key", "variety__name_key", "id")
        describe_fields(self)

    @property
    def values(self):
        """Cleaned values in the shape the month query takes, after ``is_valid()``."""
        kinds = frozenset(self.cleaned_data.get("type") or ())
        return {
            "area": self.cleaned_data.get("area"),
            "crop": self.cleaned_data.get("crop"),
            "variety": self.cleaned_data.get("variety"),
            "planting": self.cleaned_data.get("planting"),
            "kinds": kinds or None,
        }


class TaskLinkField(forms.MultipleChoiceField):
    """Accept well-formed addresses; the service checks the task's current state.

    A retry must reach its receipt even when a linked record was archived after
    the first save, so the choices only guide the picker.
    """

    def validate(self, value):
        forms.Field.validate(self, value)
        for address in value or ():
            parse_link(address)


class TaskForm(forms.Form):
    """One planned task with optional text and any number of linked records."""

    submission_key = forms.UUIDField(widget=forms.HiddenInput, initial=uuid4)
    expected_updated_at = VersionField(required=False)
    planned_date = forms.DateField(
        label=_("Planned date"),
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
    )
    title = forms.CharField(
        label=_("Title"),
        max_length=200,
        required=False,
        help_text=_("A short heading. Leave it blank and write a note instead."),
    )
    note = forms.CharField(
        label=_("Note"),
        required=False,
        widget=forms.Textarea(attrs={"rows": 3}),
    )
    link = TaskLinkField(
        label=_("Linked records"),
        required=False,
        choices=(),
        help_text=_("Choose several records by selecting them together."),
    )

    def __init__(self, *args, current_links=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.current_links = {link for link in current_links if link}
        if not self.is_bound and self.current_links:
            self.initial["link"] = [f"{field}-{pk}" for field, pk in sorted(self.current_links)]
        self.fields["link"].choices = link_choices(self.current_links)
        describe_fields(self)

    def clean(self):
        cleaned = super().clean()
        if not (cleaned.get("title") or "").strip() and not (cleaned.get("note") or "").strip():
            raise forms.ValidationError(_("Enter a title or a note for this task."))
        return cleaned

    @property
    def links(self):
        return tuple(
            parse_link(address) for address in self.cleaned_data.get("link") or () if address
        )


class TaskActionForm(forms.Form):
    """Tick a task off or reopen it, with a keepable completion date."""

    submission_key = forms.UUIDField(widget=forms.HiddenInput, initial=uuid4)
    expected_updated_at = VersionField()
    completed_on = forms.DateField(
        label=_("Done on"),
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        initial=timezone.localdate,
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        describe_fields(self)
