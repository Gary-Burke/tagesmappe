from django.contrib import admin
from .models import BusinessDetails


@admin.register(BusinessDetails)
class BusinessDetailsAdmin(admin.ModelAdmin):

    list_display = ("account", "name", "email", "phone", "state", "city",)
    list_filter = ("state", "city",)
    search_fields = ("account", "name", "email", "phone",)
    prepopulated_fields = {"slug": ("name",)}
