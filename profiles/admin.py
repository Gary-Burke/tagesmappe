# profiles/admin.py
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
        "user__email",
        "account__pk",
    )


@admin.register(SubdivisionHistory)
class SubdivisionHistoryAdmin(admin.ModelAdmin):

    list_display = (
        "get_first_name", "get_last_name", "get_email",
        "subdivision", "effective_from", "created_at",
    )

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


@admin.register(WorkWeekendsHistory)
class WorkWeekendsHistoryAdmin(admin.ModelAdmin):

    list_display = (
        "get_first_name", "get_last_name", "get_email",
        "work_weekends", "effective_from", "created_at",
    )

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


@admin.register(Account)
class AccountAdmin(admin.ModelAdmin):

    list_display = ("get_pk", "subscription_plan", "account_status",)
    list_filter = ("account_status", "subscription_plan",)
    search_fields = ("pk",)

    @admin.display(description="ID", ordering="pk")
    def get_pk(self, obj):
        return f"Account {obj.pk}"
