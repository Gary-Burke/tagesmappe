# legal/admin.py
from django.contrib import admin
from .models import ConsentRecord


@admin.register(ConsentRecord)
class ConsentRecordAdmin(admin.ModelAdmin):

    list_display = ("user_profile", "document_type", "consented_at",)
    list_filter = ("user_profile", "document_type",
                   "consented_at", "ip_address", "user_agent",)
    search_fields = ("user_profile", "document_type",)
