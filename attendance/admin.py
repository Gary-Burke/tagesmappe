from django.contrib import admin
from .models import EmployeeLeaveYear, WorkingHours, Leave

# Register your models here.


@admin.register(EmployeeLeaveYear)
class EmployeeLeaveYearAdmin(admin.ModelAdmin):

    list_display = ("user_profile", "year", "entitlement_days",)
    list_filter = ("year",)
    search_fields = (
        "user_profile__first_name",
        "user_profile__last_name",
        "user_profile__user__email",
    )


@admin.register(WorkingHours)
class WorkingHoursAdmin(admin.ModelAdmin):

    list_display = ("user_profile", "workday", "time_arrived", "time_departed")
    list_filter = ("workday",)
    search_fields = (
        "user_profile__first_name",
        "user_profile__last_name",
        "user_profile__user__email",
    )


@admin.register(Leave)
class LeaveAdmin(admin.ModelAdmin):

    list_display = ("user_profile", "category", "leave_type",
                    "date_start", "date_end", "status")
    list_filter = ("category", "leave_type", "status",)
    search_fields = (
        "user_profile__first_name",
        "user_profile__last_name",
        "user_profile__user__email",
    )
