from django.contrib import admin
from .models import BusinessDetails, BankDetails


@admin.register(BusinessDetails)
class BusinessDetailsAdmin(admin.ModelAdmin):

    list_display = ("account", "name", "email", "phone", "state", "city",)
    list_filter = ("state", "city",)
    search_fields = ("account", "name", "email", "phone",)


admin.site.register(BankDetails)
