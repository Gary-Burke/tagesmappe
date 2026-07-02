# profiles/models.py
import uuid
from django.db import models
from django.contrib.auth.models import User

from django.utils import timezone
from datetime import timedelta
from django_countries.fields import CountryField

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
    current_period_end = models.DateTimeField(null=True, blank=True)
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
    first_name = models.CharField(max_length=255, null=True)
    last_name = models.CharField(max_length=255, null=True)
    work_weekends = models.BooleanField(default=False)    
    subdivision = models.CharField(max_length=30, blank=True, default='')
    role = models.CharField(
        max_length=30, choices=Role.choices, default=Role.OWNER)
    has_consented = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    initial_leave_days = models.DecimalField(
        max_digits=5, decimal_places=2, default=0, blank=True)
    annual_leave_days = models.DecimalField(
        max_digits=5, decimal_places=2, default=0, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    @property
    def country(self):
        """
        Convenience property so that existing code using profile.country
        or profile.country.code does not need to change anywhere.
        Delegates to the linked business details.
        """
        try:
            return self.account.business_details.country
        except AttributeError:
            return None

    def get_holidays(self, year):
        """
        Country comes from the linked business; subdivision from this profile.
        Returns an empty dict if the account or business details are not set up yet.
        """
        import holidays
        try:
            country_code = str(self.account.business_details.country)
        except AttributeError:
            # Account not linked yet, or business details not created yet
            return {}

        # Note: language="de" only works for countries that have German
        # translations in the holidays package. It may fall back silently
        # or raise an error for unsupported countries — worth testing if
        # you expand beyond DE/AT/CH.
        if self.subdivision:
            return holidays.country_holidays(
                country_code,
                subdiv=self.subdivision,
                language="de",
                years=year,
            )
        return holidays.country_holidays(country_code, language="de", years=year)

    def __str__(self):
        return f"{self.user.username} | {self.user.email} | {self.created_at}"


class Invitation(models.Model):

    class Status(models.TextChoices):
        PENDING = 'pending',  'Ausstehend'
        ACCEPTED = 'accepted', 'Angenommen'
        EXPIRED = 'expired',  'Abgelaufen'
        REVOKED = 'revoked',  'Widerrufen'

    account = models.ForeignKey(
        Account, on_delete=models.CASCADE, related_name='invitations')
    invited_by = models.ForeignKey(
        UserProfile, on_delete=models.CASCADE, related_name='sent_invitations')
    email = models.EmailField()
    token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    status = models.CharField(
        max_length=30, choices=Status.choices, default=Status.PENDING)
    expires_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    def is_valid(self):
        return self.status == self.Status.PENDING and self.expires_at > timezone.now()  # noqa

    def save(self, *args, **kwargs):
        if not self.pk:
            self.expires_at = timezone.now() + timedelta(days=7)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.email} → Account {self.account_id} | {self.status}"
