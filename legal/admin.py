from django.contrib import admin
from .models import LegalDocument, ConsentRecord


@admin.register(LegalDocument)
class LegalDocumentAdmin(admin.ModelAdmin):

    list_display = ("document_type", "version", "effective_date",)
    list_filter = ("document_type", "is_material_change",)
    search_fields = ("effective_date",)


@admin.register(ConsentRecord)
class ConsentRecordAdmin(admin.ModelAdmin):

    list_display = ("user_profile", "legal_document", "consented_at",)
    list_filter = ("user_profile", "legal_document",
                   "consented_at", "ip_address", "user_agent",)
    search_fields = ("user_profile", "legal_document",)
