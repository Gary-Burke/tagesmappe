from django.contrib import admin
from .models import (
    UserProfile,
    Account,
    SubdivisionHistory,
    WorkWeekendsHistory
)


@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):

    list_display = ("user", "account", "first_name",
                    "last_name", "role", "is_active",)
    list_filter = ("account", "is_active",)
    search_fields = (
        "first_name",
        "last_name",
        "account__pk",
        )


admin.site.register(Account)
admin.site.register(SubdivisionHistory)
admin.site.register(WorkWeekendsHistory)
