"""Planned tasks and the links between them and the garden."""

from uuid import uuid4

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from core.writes import ValidatedModel
from garden.models import PlantingEvent


class TaskSeries(ValidatedModel):
    """A repeating task; its occurrences are ordinary PlannedTask rows."""

    class Unit(models.TextChoices):
        DAYS = "days", _("Days")
        WEEKS = "weeks", _("Weeks")
        MONTHS = "months", _("Months")

    title = models.CharField(_("Title"), max_length=200, blank=True, default="")
    note = models.TextField(_("Note"), blank=True)
    start_date = models.DateField(_("Start date"))
    interval = models.PositiveIntegerField(_("Interval"), default=1)
    unit = models.CharField(_("Unit"), max_length=8, choices=Unit.choices, default=Unit.WEEKS)
    end_date = models.DateField(_("End date"), null=True, blank=True)
    end_count = models.PositiveIntegerField(_("End count"), null=True, blank=True)
    # The event type a tick records on every templated planting link.
    event_kind = models.CharField(
        _("Event type"),
        max_length=30,
        choices=PlantingEvent.Kind.choices,
        null=True,
        blank=True,
    )
    # The link template: the plantings each generated occurrence links to.
    plantings = models.ManyToManyField("garden.Planting", blank=True, related_name="+")
    # Planting-start template; a null crop means the series starts no planting.
    crop = models.ForeignKey(
        "garden.Crop",
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
        verbose_name=_("Crop"),
    )
    variety = models.ForeignKey(
        "garden.Variety",
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
        verbose_name=_("Variety"),
    )
    area = models.ForeignKey(
        "garden.GrowingArea",
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
        verbose_name=_("Growing area"),
    )
    label = models.CharField(_("Planting label"), max_length=251, blank=True)
    submission_key = models.UUIDField(default=uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["start_date", "id"]
        verbose_name = _("Task series")
        verbose_name_plural = _("Task series")
        constraints = [
            models.CheckConstraint(
                condition=~Q(title="") | ~Q(note=""), name="task_series_title_or_note"
            ),
            models.CheckConstraint(
                condition=Q(interval__gte=1), name="task_series_interval_positive"
            ),
            models.CheckConstraint(
                condition=Q(unit__in=["days", "weeks", "months"]),
                name="task_series_known_unit",
            ),
            models.CheckConstraint(
                condition=Q(end_date__isnull=True) | Q(end_count__isnull=True),
                name="task_series_one_end",
            ),
        ]

    def __str__(self):
        return self.title or self.note.strip().splitlines()[0] or str(self.start_date)

    def clean(self):
        super().clean()
        errors = {}
        if not self.title and not self.note:
            errors["title"] = _("Enter a title or a note.")
        if self.end_date is not None and self.end_count is not None:
            errors["end_count"] = _("Set an end date or an end count, not both.")
        if errors:
            raise ValidationError(errors)


class PlannedTask(ValidatedModel):
    """A task noted ahead of time, placed on the day it was planned or done."""

    title = models.CharField(_("Title"), max_length=200, blank=True, default="")
    note = models.TextField(_("Note"), blank=True)
    planned_date = models.DateField(_("Planned date"), db_index=True)
    completed_on = models.DateField(_("Completed on"), null=True, blank=True, db_index=True)
    # A null series means a one-off task.
    series = models.ForeignKey(
        TaskSeries,
        on_delete=models.SET_NULL,
        related_name="occurrences",
        null=True,
        blank=True,
        verbose_name=_("Task series"),
    )
    # The planting a tick started; SET_NULL so deleting a planting never blocks.
    started_planting = models.ForeignKey(
        "garden.Planting",
        on_delete=models.SET_NULL,
        related_name="+",
        null=True,
        blank=True,
        verbose_name=_("Started planting"),
    )
    submission_key = models.UUIDField(default=uuid4, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["planned_date", "id"]
        verbose_name = _("Planned task")
        verbose_name_plural = _("Planned tasks")
        constraints = [
            models.CheckConstraint(condition=~Q(title="") | ~Q(note=""), name="task_title_or_note"),
            # One row per occurrence date; one-off tasks (null series) are unaffected.
            models.UniqueConstraint(
                fields=["series", "planned_date"],
                condition=Q(series__isnull=False),
                name="task_series_date_unique",
            ),
        ]

    def __str__(self):
        return self.title or self.note.strip().splitlines()[0] or str(self.planned_date)

    def get_absolute_url(self):
        return reverse("planner:task-edit", args=[self.pk])

    @property
    def is_done(self):
        return self.completed_on is not None

    @property
    def display_day(self):
        return self.completed_on or self.planned_date


class TaskLink(ValidatedModel):
    """One explicit connection from a task to exactly one garden record."""

    task = models.ForeignKey(PlannedTask, on_delete=models.CASCADE, related_name="links")
    area = models.ForeignKey(
        "garden.GrowingArea",
        on_delete=models.PROTECT,
        related_name="task_links",
        null=True,
        blank=True,
        verbose_name=_("Growing area"),
    )
    crop = models.ForeignKey(
        "garden.Crop",
        on_delete=models.PROTECT,
        related_name="task_links",
        null=True,
        blank=True,
        verbose_name=_("Crop"),
    )
    variety = models.ForeignKey(
        "garden.Variety",
        on_delete=models.PROTECT,
        related_name="task_links",
        null=True,
        blank=True,
        verbose_name=_("Variety"),
    )
    planting = models.ForeignKey(
        "garden.Planting",
        on_delete=models.PROTECT,
        related_name="task_links",
        null=True,
        blank=True,
        verbose_name=_("Planting"),
    )
    # An event is removed with its planting, so its link goes with it.
    event = models.ForeignKey(
        "garden.PlantingEvent",
        on_delete=models.CASCADE,
        related_name="task_links",
        null=True,
        blank=True,
        verbose_name=_("Planting event"),
    )
    # The event type a tick records on a linked planting. Rows written before this
    # field existed keep a null kind until the backfill migration gives them one.
    event_kind = models.CharField(
        _("Event type"),
        max_length=30,
        choices=PlantingEvent.Kind.choices,
        null=True,
        blank=True,
    )

    class Meta:
        ordering = ["id"]
        verbose_name = _("Task link")
        verbose_name_plural = _("Task links")
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(
                        area__isnull=False,
                        crop__isnull=True,
                        variety__isnull=True,
                        planting__isnull=True,
                        event__isnull=True,
                    )
                    | Q(
                        area__isnull=True,
                        crop__isnull=False,
                        variety__isnull=True,
                        planting__isnull=True,
                        event__isnull=True,
                    )
                    | Q(
                        area__isnull=True,
                        crop__isnull=True,
                        variety__isnull=False,
                        planting__isnull=True,
                        event__isnull=True,
                    )
                    | Q(
                        area__isnull=True,
                        crop__isnull=True,
                        variety__isnull=True,
                        planting__isnull=False,
                        event__isnull=True,
                    )
                    | Q(
                        area__isnull=True,
                        crop__isnull=True,
                        variety__isnull=True,
                        planting__isnull=True,
                        event__isnull=False,
                    )
                ),
                name="task_link_exactly_one_target",
            ),
            models.UniqueConstraint(
                fields=["task", "area"],
                condition=Q(area__isnull=False),
                name="task_link_unique_area",
            ),
            models.UniqueConstraint(
                fields=["task", "crop"],
                condition=Q(crop__isnull=False),
                name="task_link_unique_crop",
            ),
            models.UniqueConstraint(
                fields=["task", "variety"],
                condition=Q(variety__isnull=False),
                name="task_link_unique_variety",
            ),
            models.UniqueConstraint(
                fields=["task", "planting"],
                condition=Q(planting__isnull=False),
                name="task_link_unique_planting",
            ),
            models.UniqueConstraint(
                fields=["task", "event"],
                condition=Q(event__isnull=False),
                name="task_link_unique_event",
            ),
            # An event kind belongs to a planting link. The constraint guards only the
            # direction a new write could get wrong: rows written before the kind existed
            # carry a null kind on their planting link until the backfill migration runs.
            models.CheckConstraint(
                condition=Q(event_kind__isnull=True) | Q(planting__isnull=False),
                name="task_link_event_kind_on_planting",
            ),
        ]

    def clean(self):
        super().clean()
        if self.planting_id is not None and not self.event_kind:
            raise ValidationError(
                {"event_kind": _("Choose an event type for the linked plantings.")}
            )
        if self.planting_id is None and self.event_kind:
            raise ValidationError(
                {"event_kind": _("An event type can only be set on a planting link.")}
            )

    @property
    def target(self):
        return self.area or self.crop or self.variety or self.planting or self.event

    def __str__(self):
        return str(self.target)


class TaskPlantingStart(ValidatedModel):
    """The planting-start spec copied onto an occurrence at generation time."""

    task = models.OneToOneField(
        PlannedTask, on_delete=models.CASCADE, related_name="planting_start"
    )
    crop = models.ForeignKey(
        "garden.Crop", on_delete=models.PROTECT, related_name="+", verbose_name=_("Crop")
    )
    variety = models.ForeignKey(
        "garden.Variety",
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
        verbose_name=_("Variety"),
    )
    area = models.ForeignKey(
        "garden.GrowingArea",
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
        verbose_name=_("Growing area"),
    )
    label = models.CharField(_("Planting label"), max_length=251, blank=True)

    class Meta:
        verbose_name = _("Task planting start")
        verbose_name_plural = _("Task planting starts")

    def __str__(self):
        return str(self.task)


class PlannerSubmission(ValidatedModel):
    """Immutable task receipts, retaining deleted-target tombstones."""

    key = models.UUIDField(primary_key=True, editable=False)
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    payload_sha256 = models.CharField(max_length=64)
    kind = models.CharField(max_length=10)
    task = models.ForeignKey(
        PlannedTask, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    series = models.ForeignKey(
        TaskSeries, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _("Calendar submission")
        verbose_name_plural = _("Calendar submissions")
        constraints = [
            # A tick records the task's completion and the record each of its links
            # names; series create/edit writes share the same receipt machinery.
            models.CheckConstraint(
                condition=Q(kind__in=["task", "tick", "series"]), name="planner_receipt_kind"
            ),
        ]
