from django.contrib import admin
from .models import (
    EmployeeLeaveYear,
    Leave,
    LeaveExpiryNotice,
    LeaveExpiryReminder,
    WorkingHours,
)

# Register your models here.


@admin.register(EmployeeLeaveYear)
class EmployeeLeaveYearAdmin(admin.ModelAdmin):

    list_display = (
        "get_first_name",
        "get_last_name",
        "get_email",
        "year",
        "entitlement_days",)
    list_filter = ("year",)
    search_fields = (
        "user_profile__first_name",
        "user_profile__last_name",
        "user_profile__user__email",
    )

    @admin.display(description="First name",
                   ordering="user_profile__first_name")
    def get_first_name(self, obj):
        return obj.user_profile.first_name

    @admin.display(description="Last name", ordering="user_profile__last_name")
    def get_last_name(self, obj):
        return obj.user_profile.last_name

    @admin.display(description="Email", ordering="user_profile__user__email")
    def get_email(self, obj):
        return obj.user_profile.user.email


@admin.register(WorkingHours)
class WorkingHoursAdmin(admin.ModelAdmin):

    list_display = (
        "get_first_name",
        "get_last_name",
        "get_email",
        "workday",
        "time_arrived",
        "time_departed"
    )
    list_filter = ("workday",)
    search_fields = (
        "user_profile__first_name",
        "user_profile__last_name",
        "user_profile__user__email",
    )

    @admin.display(description="First name",
                   ordering="user_profile__first_name")
    def get_first_name(self, obj):
        return obj.user_profile.first_name

    @admin.display(description="Last name", ordering="user_profile__last_name")
    def get_last_name(self, obj):
        return obj.user_profile.last_name

    @admin.display(description="Email", ordering="user_profile__user__email")
    def get_email(self, obj):
        return obj.user_profile.user.email


@admin.register(Leave)
class LeaveAdmin(admin.ModelAdmin):

    list_display = (
        "get_first_name",
        "get_last_name",
        "get_email",
        "category",
        "leave_type",
        "date_start",
        "date_end",
        "status",)
    list_filter = ("category", "leave_type", "status",)
    search_fields = (
        "user_profile__first_name",
        "user_profile__last_name",
        "user_profile__user__email",
    )

    @admin.display(description="First name",
                   ordering="user_profile__first_name")
    def get_first_name(self, obj):
        return obj.user_profile.first_name

    @admin.display(description="Last name", ordering="user_profile__last_name")
    def get_last_name(self, obj):
        return obj.user_profile.last_name

    @admin.display(description="Email", ordering="user_profile__user__email")
    def get_email(self, obj):
        return obj.user_profile.user.email


@admin.register(LeaveExpiryNotice)
class LeaveExpiryNoticeAdmin(admin.ModelAdmin):

    list_display = (
        "user_profile",
        "deadline",
        "informed_on",
        "confirmed_at",
        "withdrawn_at",
    )
    list_filter = ("deadline",)
    search_fields = (
        "user_profile__first_name",
        "user_profile__last_name",
        "user_profile__user__email",
    )
    raw_id_fields = ("user_profile", "confirmed_by", "withdrawn_by")


@admin.register(LeaveExpiryReminder)
class LeaveExpiryReminderAdmin(admin.ModelAdmin):

    list_display = (
        "user_profile",
        "reminder_date",
        "deadline",
        "email_sent",
        "created_at",
    )
    list_filter = ("reminder_date", "email_sent")
    search_fields = (
        "user_profile__first_name",
        "user_profile__last_name",
        "user_profile__user__email",
    )
    raw_id_fields = ("user_profile",)
