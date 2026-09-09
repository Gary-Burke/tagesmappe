from django.contrib import admin
from .models import BusinessDetails


@admin.register(BusinessDetails)
class BusinessDetailsAdmin(admin.ModelAdmin):

    list_display = ("account", "name",)
    search_fields = ("account", "name",)
