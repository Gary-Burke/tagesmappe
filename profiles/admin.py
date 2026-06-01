from django.contrib import admin
from .models import UserProfile, Account


@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):

    list_display = ("user", "account", "first_name",
                    "last_name", "role", "is_active",)
    list_filter = ("account", "is_active",)
    search_fields = ("account",)


@admin.register(Account)
class AccountAdmin(admin.ModelAdmin):

    list_display = ("subscription_plan", "account_status",
                    "trial_start_date", "trial_end_date",)
