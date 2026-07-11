# profiles/models.py
import uuid
from django.db import models
from django.contrib.auth.models import User

from django.utils import timezone
from datetime import timedelta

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
        max_length=255, null=True, blank=True, unique=True)
    stripe_subscription_id = models.CharField(
        max_length=255, null=True, blank=True, unique=True)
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
    subdivision = models.CharField(max_length=30)
    role = models.CharField(
        max_length=30, choices=Role.choices, default=Role.OWNER)
    preferred_language = models.CharField(
        max_length=10,
        choices=[('de', 'Deutsch'), ('en', 'English')],
        default='de',
    )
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

    def get_holidays(self, year, subdivision=None):
        """
        Country comes from the linked business; subdivision defaults to
        this profile's current value, but can be overridden — used when
        calculating holidays for a past date where the employee may have
        been in a different subdivision at the time.
        """
        import holidays
        try:
            country_code = str(self.account.business_details.country)
        except AttributeError:
            return {}

        subdivision = subdivision if subdivision is not None else self.subdivision  # noqa

        if subdivision:
            return holidays.country_holidays(
                country_code,
                subdiv=subdivision,
                language="de",
                years=year,
            )
        return holidays.country_holidays(
            country_code, language="de", years=year)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._original_subdivision = self.subdivision

    def get_subdivision_on(self, as_of_date):
        """
        Returns the subdivision in effect for this profile on the given
        date. Falls back to the current subdivision if no history row
        exists for that date yet.

        The full history is loaded once per instance and cached, since
        this is frequently called once per day inside date-range loops
        (leave calculations, holiday aggregation) — querying per call
        would mean one DB hit per day instead of one per profile.
        """
        if not hasattr(self, '_subdivision_history_cache'):
            self._subdivision_history_cache = list(
                self.subdivision_history.order_by(
                    '-effective_from', '-created_at')
            )

        for record in self._subdivision_history_cache:
            if record.effective_from <= as_of_date:
                return record.subdivision
        return self.subdivision

    def save(self, *args, **kwargs):
        is_new = self.pk is None
        subdivision_changed = (
            not is_new and self.subdivision != self._original_subdivision
        )
        super().save(*args, **kwargs)

        # Log a history row the first time a subdivision is set, and every
        # time it changes afterwards. Skipped while subdivision is still
        # blank (e.g. the moment a bare UserProfile row is auto-created by
        # the signal, before onboarding has run).
        if self.subdivision and (is_new or subdivision_changed):
            SubdivisionHistory.objects.create(
                user_profile=self,
                subdivision=self.subdivision,
                effective_from=timezone.localdate(),
            )
            # Invalidate the cache above: if get_subdivision_on() was
            # already called earlier in this same request, a stale
            # history list would otherwise linger for the rest of it.
            if hasattr(self, '_subdivision_history_cache'):
                del self._subdivision_history_cache

        self._original_subdivision = self.subdivision

    def __str__(self):
        return f"{self.user.username} | {self.user.email} | {self.created_at}"


class SubdivisionHistory(models.Model):
    """
    Tracks when a profile's subdivision changed, so historical
    calculations (leave days, holiday counts) can look up which
    subdivision was actually in effect on a given date, instead of
    always using the profile's current value.
    """
    user_profile = models.ForeignKey(
        UserProfile, on_delete=models.CASCADE,
        related_name="subdivision_history")
    subdivision = models.CharField(max_length=30, blank=True, default='')
    effective_from = models.DateField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-effective_from", "-created_at"]
        indexes = [
            models.Index(fields=["user_profile", "-effective_from"]),
        ]
        verbose_name = "Subdivision history"
        verbose_name_plural = "Subdivision history"

    def __str__(self):
        return f"{self.user_profile} | {self.subdivision or '—'} | from {self.effective_from}"  # noqa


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
