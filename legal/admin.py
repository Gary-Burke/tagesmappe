# legal/admin.py
from django.contrib import admin
from .models import ConsentRecord


@admin.register(ConsentRecord)
class ConsentRecordAdmin(admin.ModelAdmin):

    list_display = (
        "get_first_name",
        "get_last_name",
        "get_email",
        "document_type",
        "consented_at",
    )
    list_filter = ("document_type",)
    search_fields = (
        "user_profile__first_name",
        "user_profile__last_name",
        "user_profile__user__email",
        "document_type",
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
