from django.contrib import admin
from .models import BusinessDetails


@admin.register(BusinessDetails)
class BusinessDetailsAdmin(admin.ModelAdmin):

    list_display = ("account", "name", "email", "phone", "city",)
    list_filter = ("city",)
    search_fields = ("account", "name", "email", "phone",)
