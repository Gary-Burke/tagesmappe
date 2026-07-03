from django.contrib import admin
from .models import EmployeeLeaveYear, WorkingHours, Leave

# Register your models here.


@admin.register(EmployeeLeaveYear)
class EmployeeLeaveYearAdmin(admin.ModelAdmin):

    list_display = ("user_profile", "year", "entitlement_days",)
    list_filter = ("user_profile", "year",)
    search_fields = ("user_profile",)


admin.site.register(WorkingHours)
admin.site.register(Leave)
