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

    list_display = ("get_pk", "get_owner", "get_owner_email",
                    "subscription_plan", "account_status",)
    list_filter = ("account_status", "subscription_plan",)
    search_fields = ("pk", "user_profiles__user__email",)

    @admin.display(description="ID", ordering="pk")
    def get_pk(self, obj):
        return f"Account {obj.pk}"

    def _get_owner_profile(self, obj):
        if not hasattr(obj, '_owner_cache'):
            obj._owner_cache = obj.user_profiles.filter(
                role=UserProfile.Role.OWNER).first()
        return obj._owner_cache

    @admin.display(description="Owner")
    def get_owner(self, obj):
        owner = self._get_owner_profile(obj)
        if owner:
            return f"{owner.first_name} {owner.last_name}".strip() or owner.user.email  # noqa
        return "—"

    @admin.display(description="Owner Email")
    def get_owner_email(self, obj):
        owner = self._get_owner_profile(obj)
        return owner.user.email if owner else "—"
