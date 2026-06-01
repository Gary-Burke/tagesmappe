from django.contrib import admin
from .models import SubscriptionPlan

# Register your models here.


@admin.register(SubscriptionPlan)
class SubscriptionPlanAdmin(admin.ModelAdmin):

    list_display = ("display_name", "price_eur", "max_seats",
                    "max_children", "is_active",)
