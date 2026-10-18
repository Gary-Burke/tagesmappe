# profiles/models.py
import uuid
from django.conf import settings
from django.db import models
from django.contrib.auth.models import User
from django.core.validators import MinValueValidator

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
    locked_at = models.DateTimeField(null=True, blank=True)
    # Set by send_trial_onboarding_emails, so the email goes out only once
    trial_onboarding_email_sent_at = models.DateTimeField(
        null=True, blank=True)
    data_purged_at = models.DateTimeField(null=True, blank=True)

    @property
    def trial_days_left(self):
        """
        Whole calendar days until the trial ends (0 on the last day).
        Returns None if there is no trial_end_date.
        """
        if not self.trial_end_date:
            return None
        delta = timezone.localtime(
            self.trial_end_date).date() - timezone.localdate()
        return max(delta.days, 0)

    @property
    def trial_days_since_start(self):
        """
        Whole calendar days since the trial started (0 on the first day).
        Returns None if there is no trial_start_date.
        """
        if not self.trial_start_date:
            return None
        delta = timezone.localdate() - timezone.localtime(
            self.trial_start_date).date()
        return max(delta.days, 0)

    @property
    def max_seats(self):
        """
        Staff seats the account may use: the plan's limit, or
        settings.TRIAL_MAX_SEATS while there is no plan (trial).
        The owner does not take a seat.
        """
        if self.subscription_plan:
            return self.subscription_plan.max_seats
        return settings.TRIAL_MAX_SEATS

    @property
    def max_admins(self):
        """
        Employees the owner may promote to Admin: the plan's limit, or
        none while there is no plan (trial).
        """
        if self.subscription_plan:
            return self.subscription_plan.max_admins
        return 0

    def active_staff_count(self):
        """Active employees (staff and admins); each takes a seat."""
        return self.user_profiles.filter(
            role__in=UserProfile.EMPLOYEE_ROLES, is_active=True).count()

    def active_admin_count(self):
        return self.user_profiles.filter(
            role=UserProfile.Role.ADMIN, is_active=True).count()

    def has_free_seat(self):
        """
        Whether one more staff member can join now. Only active staff
        count here, not open invitations: an invitation's own seat is
        already reserved, and of several open invitations the first ones
        accepted get the free seats.
        """
        return self.active_staff_count() < self.max_seats

    def has_free_admin_slot(self):
        return self.active_admin_count() < self.max_admins

    def open_invitation_count(self):
        """
        Pending invitations that have not expired; each one reserves a
        seat. Expired invitations keep status PENDING (nothing sets
        EXPIRED), so they are filtered by date.
        """
        return self.invitations.filter(
            status=Invitation.Status.PENDING,
            expires_at__gt=timezone.now(),
        ).count()

    def __str__(self):
        return f"Account {self.id} | {self.account_status}"


class UserProfile(models.Model):
    class Role(models.TextChoices):
        OWNER = 'owner', 'Owner'
        ADMIN = 'admin', 'Admin'
        STAFF = 'staff', 'Staff'

    # Employees of the account: each takes a seat, the owner does not.
    # An admin is an employee the owner has promoted.
    EMPLOYEE_ROLES = (Role.STAFF, Role.ADMIN)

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
        max_digits=5, decimal_places=2, default=0, blank=True,
        validators=[MinValueValidator(0)])
    annual_leave_days = models.DecimalField(
        max_digits=5, decimal_places=2, default=0, blank=True,
        validators=[MinValueValidator(0)])
    created_at = models.DateTimeField(auto_now_add=True)

    @property
    def is_owner(self):
        return self.role == self.Role.OWNER

    @property
    def is_admin(self):
        return self.role == self.Role.ADMIN

    @property
    def is_team_admin(self):
        """
        Owner or admin: may see the whole team and decide on leave
        requests. Business details, billing and seats stay with the owner.
        """
        return self.role in (self.Role.OWNER, self.Role.ADMIN)

    def editable_leave_agreements(self):
        """
        Active profiles whose leave agreement this profile may change:
        the owner everyone's in the account, an admin only staff — not
        their own, not the other admin's and not the owner's, so nobody
        can raise their own leave entitlement.
        """
        if not self.account_id:
            return UserProfile.objects.none()
        profiles = UserProfile.objects.filter(
            account_id=self.account_id, is_active=True)
        if self.is_owner:
            return profiles
        if self.is_admin:
            return profiles.filter(role=self.Role.STAFF)
        return profiles.none()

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

    @property
    def country_code(self):
        """
        ISO country code (e.g. "DE") of the linked business, or None when
        the profile has no account or the account has no business details
        (e.g. a superuser created via createsuperuser).
        """
        country = self.country
        return country.code if country else None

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
        # Read from __dict__, not via attribute access: with .only()/.defer()
        # (e.g. Django's delete collector) these fields are deferred, and
        # reading them here triggers refresh_from_db -> __init__ -> endless
        # recursion. None = "not loaded"; save() then skips the change check.
        self._original_subdivision = self.__dict__.get("subdivision")
        self._original_work_weekends = self.__dict__.get("work_weekends")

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

    def get_work_weekends_on(self, as_of_date):
        """
        Returns the work_weekends setting in effect for this profile on
        the given date. Falls back to the current value if no history
        row exists yet (e.g. not-yet-backfilled data).
        """
        if not hasattr(self, '_work_weekends_history_cache'):
            self._work_weekends_history_cache = list(
                self.work_weekends_history.order_by(
                    '-effective_from', '-created_at')
            )

        for record in self._work_weekends_history_cache:
            if record.effective_from <= as_of_date:
                return record.work_weekends
        return self.work_weekends

    def save(self, *args, **kwargs):
        is_new = self.pk is None
        subdivision_changed = (
            not is_new
            and self._original_subdivision is not None
            and self.subdivision != self._original_subdivision
        )
        work_weekends_changed = (
            not is_new
            and self._original_work_weekends is not None
            and self.work_weekends != self._original_work_weekends
        )
        super().save(*args, **kwargs)

        if self.subdivision and (is_new or subdivision_changed):
            SubdivisionHistory.objects.create(
                user_profile=self,
                subdivision=self.subdivision,
                effective_from=timezone.localdate(),
            )
            if hasattr(self, '_subdivision_history_cache'):
                del self._subdivision_history_cache

        # No blank/not-set state for a BooleanField (unlike subdivision's
        # ''), so log unconditionally on creation, not just on change.
        if is_new or work_weekends_changed:
            WorkWeekendsHistory.objects.create(
                user_profile=self,
                work_weekends=self.work_weekends,
                effective_from=timezone.localdate(),
            )
            if hasattr(self, '_work_weekends_history_cache'):
                del self._work_weekends_history_cache

        self._original_subdivision = self.subdivision
        self._original_work_weekends = self.work_weekends

    def __str__(self):
        return f"{self.user.username} | {self.user.email} | {self.created_at}"


class WorkWeekendsHistory(models.Model):
    """
    Tracks when a profile's work_weekends setting changed, so historical
    calculations (leave days, working hours) can look up which setting
    was actually in effect on a given date, instead of always using the
    profile's current value.
    """
    user_profile = models.ForeignKey(
        UserProfile, on_delete=models.CASCADE,
        related_name="work_weekends_history")
    work_weekends = models.BooleanField()
    effective_from = models.DateField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-effective_from", "-created_at"]
        indexes = [
            models.Index(fields=["user_profile", "-effective_from"]),
        ]
        verbose_name = "Work weekends history"
        verbose_name_plural = "Work weekends history"

    def __str__(self):
        return f"{self.user_profile} | {self.work_weekends} | from {self.effective_from}"  # noqa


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
