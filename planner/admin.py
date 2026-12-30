from django.contrib import admin

from core.admin import ReadOnlyAdmin

from .models import PlannedTask, PlannerSubmission, TaskLink, TaskPlantingStart, TaskSeries


@admin.register(PlannedTask)
class PlannedTaskAdmin(ReadOnlyAdmin):
    """Operator inspection only. Calendar tasks change through their validated forms."""

    list_display = ["title", "planned_date", "completed_on", "updated_at"]
    list_filter = ["completed_on"]


@admin.register(TaskLink)
class TaskLinkAdmin(ReadOnlyAdmin):
    list_display = ["task", "area", "crop", "variety", "planting", "event"]
    list_select_related = ["task", "area", "crop", "variety", "planting", "event"]


@admin.register(PlannerSubmission)
class PlannerSubmissionAdmin(ReadOnlyAdmin):
    list_display = ["key", "kind", "author", "task", "created_at"]
    list_select_related = ["author", "task"]


@admin.register(TaskSeries)
class TaskSeriesAdmin(ReadOnlyAdmin):
    """Operator inspection only. Series change through their validated forms."""

    list_display = ["title", "start_date", "interval", "unit", "end_date", "end_count"]
    list_filter = ["unit"]


@admin.register(TaskPlantingStart)
class TaskPlantingStartAdmin(ReadOnlyAdmin):
    list_display = ["task", "crop", "variety", "area", "label"]
    list_select_related = ["task", "crop", "variety", "area"]
