"""Calendar filters and task forms."""

from uuid import uuid4

from django import forms
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from core.forms import AreaPathChoiceField, VersionField, describe_fields
from diary.forms import PlantingFilterField
from garden.forms import clean_record_id
from garden.models import Crop, GrowingArea, Planting, PlantingCycle, PlantingEvent, Variety
from garden.queries import area_paths

TYPE_CHOICES = (
    ("event", _("Planting events")),
    ("entry", _("Diary observations")),
    ("task", _("Planned tasks")),
)

# The link addresses a task form may carry; the picker itself offers plantings only.
LINK_FIELDS = ("area", "crop", "variety", "planting", "event")


def parse_link(value):
    """``planting-12`` in the form, ``("planting", 12)`` in the service."""
    if not value:
        return ()
    field, _separator, number = value.partition("-")
    if field not in LINK_FIELDS:
        raise forms.ValidationError(_("Choose a valid record to link."))
    try:
        return (field, clean_record_id(number))
    except forms.ValidationError as exc:
        raise forms.ValidationError(_("Choose a valid record to link.")) from exc


def planting_label(planting, paths):
    """The picker's row text: crop · variety · area path · start year · label."""
    parts = [str(planting.crop)]
    if planting.variety_id:
        parts.append(planting.variety.name)
    if planting.area_id:
        parts.append(paths.get(planting.area_id, planting.area.name))
    parts.append(str(planting.start_year))
    parts.append(planting.label or _("Planting %(number)s") % {"number": planting.pk})
    return " · ".join(parts)


def planting_choices(current=()):
    """Plantings on a planned or ongoing cycle, plus any the task already links.

    The choices only guide the picker: the service checks the cycle's state on save, so
    a retry still reaches its receipt when a cycle completed after the form was rendered,
    and an edit keeps a linked planting whose cycle has since finished selectable.
    """
    paths = area_paths(list(GrowingArea.objects.all()))
    plantings = (
        Planting.objects.filter(
            Q(cycle__status__in=[PlantingCycle.Status.PLANNED, PlantingCycle.Status.ONGOING])
            | Q(pk__in=current)
        )
        .select_related("crop", "variety", "area")
        .order_by("-start_year", "crop__name_key", "variety__name_key", "id")
    )
    return [(f"planting-{planting.pk}", planting_label(planting, paths)) for planting in plantings]


def _submitted_planting_pks(data, name):
    """The planting addresses a bound form carries, ignoring malformed values."""
    selected = set()
    for value in data.getlist(name):
        try:
            parsed = parse_link(value)
        except forms.ValidationError:
            continue
        if parsed and parsed[0] == "planting":
            selected.add(parsed[1])
    return selected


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


class PlantingPickerField(forms.MultipleChoiceField):
    """Accept well-formed planting addresses; the service checks the cycle's state.

    A retry must reach its receipt even when the cycle completed after the first save,
    so the choices only guide the picker.
    """

    def validate(self, value):
        forms.Field.validate(self, value)
        for address in value or ():
            parsed = parse_link(address)
            if not parsed or parsed[0] != "planting":
                raise forms.ValidationError(_("Choose a valid record to link."))


class TaskForm(forms.Form):
    """One planned task with optional text and any number of linked plantings."""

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
    plantings = PlantingPickerField(
        label=_("Plantings"),
        required=False,
        choices=(),
        widget=forms.CheckboxSelectMultiple,
        help_text=_("Choose several plantings by selecting them together."),
    )
    event_kind = forms.ChoiceField(
        label=_("Event type"),
        required=False,
        choices=[("", "---------"), *PlantingEvent.Kind.choices],
        help_text=_("Ticking the task records this event on each linked planting."),
    )

    def __init__(self, *args, current_links=(), **kwargs):
        super().__init__(*args, **kwargs)
        selected = {link[1] for link in current_links if link and link[0] == "planting"}
        if self.is_bound:
            selected |= _submitted_planting_pks(self.data, self.add_prefix("plantings"))
        if not self.is_bound and selected:
            self.initial["plantings"] = [f"planting-{pk}" for pk in sorted(selected)]
        self.fields["plantings"].choices = planting_choices(selected)
        describe_fields(self)

    def clean(self):
        cleaned = super().clean()
        if not (cleaned.get("title") or "").strip() and not (cleaned.get("note") or "").strip():
            raise forms.ValidationError(_("Enter a title or a note for this task."))
        if cleaned.get("plantings") and not cleaned.get("event_kind"):
            self.add_error("event_kind", _("Choose an event type for the linked plantings."))
        if cleaned.get("event_kind") and not cleaned.get("plantings"):
            self.add_error(
                "event_kind",
                _("Choose at least one planting for the event type, or clear the event type."),
            )
        return cleaned

    @property
    def links(self):
        """The service's link tuples: one per selected planting, carrying the event kind."""
        kind = self.cleaned_data.get("event_kind") or None
        links = []
        for address in self.cleaned_data.get("plantings") or ():
            field, pk = parse_link(address)
            links.append((field, pk, kind))
        return tuple(links)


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
