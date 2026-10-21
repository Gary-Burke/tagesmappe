from django.contrib import admin
from .models import BusinessDetails


@admin.register(BusinessDetails)
class BusinessDetailsAdmin(admin.ModelAdmin):

    list_display = ("account", "name",)
    # account is a relation: text search on it raises a FieldError, so
    # it is matched by exact id instead.
    search_fields = ("name", "=account__id",)
