# legal/admin.py
from django.contrib import admin
from .models import (
    ConsentRecord,
    LegalTextSnapshot,
    ConsentArchive,
)


class ReadOnlyAdminMixin:
    """Consent proof: visible in the admin, never added, edited or deleted."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ConsentRecord)
class ConsentRecordAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):

    list_display = (
        "get_first_name",
        "get_last_name",
        "get_email",
        "document_type",
        "document_hash",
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


@admin.register(LegalTextSnapshot)
class LegalTextSnapshotAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):

    list_display = (
        "doc_type",
        "text_hash",
        "first_seen",
    )
    list_filter = ("doc_type",)
    search_fields = ("text_hash",)


@admin.register(ConsentArchive)
class ConsentArchiveAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    list_display = (
        "email",
        "document_type",
        "consented_at",
        "account_locked_at",
        "archived_at",
    )
    list_filter = ("document_type",)
    search_fields = ("email", "document_type", "document_hash")

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser
