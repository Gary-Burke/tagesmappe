from django.db import models
from django.contrib.auth.models import User
from billing.models import SubscriptionPlan


class Account(models.Model):
    class Status(models.TextChoices):
        TRIAL = 'trial',     'Trial'
        ACTIVE = 'active',    'Active'
        GRACE = 'grace',     'Grace Period'
        LOCKED = 'locked',    'Locked'
        CANCELLED = 'cancelled', 'Cancelled'

    subscription_plan = models.ForeignKey(
        SubscriptionPlan, null=True, blank=True, on_delete=models.SET_NULL)
    account_status = models.CharField(
        max_length=30, choices=Status.choices, default=Status.TRIAL)
    trial_start_date = models.DateTimeField(null=True, blank=True)
    trial_end_date = models.DateTimeField(null=True, blank=True)
    subscription_start_date = models.DateTimeField(null=True, blank=True)
    stripe_customer_id = models.CharField(
        max_length=255, null=True, blank=True)
    stripe_subscription_id = models.CharField(
        max_length=255, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Account {self.id} | {self.account_status}"


class UserProfile(models.Model):
    class Role(models.TextChoices):
        OWNER = 'owner', 'Owner'
        STAFF = 'staff', 'Staff'

    user = models.OneToOneField(
        User, on_delete=models.CASCADE)
    account = models.ForeignKey(
        Account, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="user_profiles")
    first_name = models.CharField(max_length=255, blank=True)
    last_name = models.CharField(max_length=255, blank=True)
    role = models.CharField(
        max_length=30, choices=Role.choices, default=Role.OWNER)
    is_active = models.BooleanField(default=True)
    default_start_time = models.TimeField(null=True, blank=True)
    default_end_time = models.TimeField(null=True, blank=True)
    lunch_duration_minutes = models.PositiveIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.user.username} | {self.user.email}"
