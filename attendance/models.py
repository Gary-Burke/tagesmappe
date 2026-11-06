# attendance/models.py
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from datetime import date, datetime, timedelta
from profiles.models import UserProfile


class LeaveQuerySet(models.QuerySet):
    def decidable_by(self, profile):
        """
        Leave of the profile's account that the profile may approve or
        deny: the owner decides on everyone's, an admin on everyone's
        except their own and the owner's. Staff decide on none.
        """
        if not profile.account_id or not profile.is_team_admin:
            return self.none()
        leaves = self.filter(user_profile__account_id=profile.account_id)
        if profile.is_admin:
            leaves = leaves.exclude(user_profile=profile).exclude(
                user_profile__role=UserProfile.Role.OWNER)
        return leaves


class Leave(models.Model):

    objects = LeaveQuerySet.as_manager()

    class Status(models.TextChoices):
        PENDING = 'pending',   _('Ausstehend')
        APPROVED = 'approved',  _('Genehmigt')
        DENIED = 'denied',    _('Abgelehnt')
        COMPLETED = 'completed', _('Abgeschlossen')
        WITHDRAWN = 'withdrawn', _('Zurückgezogen')

    class Category(models.TextChoices):
        ANNUAL = 'annual',  _('Jahresurlaub')
        SICK = 'sick',    _('Krankmeldung')
        CHILD = 'child',    _('Kindkrankmeldung')
        PARENTAL = 'parental',    _('Elternzeit')
        SPECIAL = 'special', _('Sonderurlaub')

    class LeaveType(models.TextChoices):
        FULL_DAY = 'full_day', _('Ganztägig')
        HALF_DAY = 'half_day', _('Halbtägig')

    user_profile = models.ForeignKey(
        UserProfile, on_delete=models.CASCADE, related_name="leaves")
    category = models.CharField(
        max_length=30, choices=Category.choices)
    date_start = models.DateField()
    date_end = models.DateField()
    status = models.CharField(
        max_length=30, choices=Status.choices, default=Status.PENDING)
    leave_type = models.CharField(
        max_length=30, choices=LeaveType.choices, default=LeaveType.FULL_DAY)
    approved_by = models.ForeignKey(
        UserProfile, null=True, blank=True,
        on_delete=models.SET_NULL,
        related_name="approved_leaves")
    approved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name_plural = _('Leave')
        ordering = ["status", "-date_start"]

    def __str__(self):
        return (
            f"{self.user_profile} | {self.category} | "
            f"{self.date_start} to {self.date_end} | {self.status}"
        )

    def can_be_changed(self):
        """
        Whether the employee may still edit or withdraw this leave:
        pending leave always, approved leave until its last day.
        The end date is checked too because approved leave only becomes
        COMPLETED when the employee opens the leave summary. Without it,
        leave already taken could be withdrawn to get the days back.
        """
        if self.status == self.Status.PENDING:
            return True
        return (self.status == self.Status.APPROVED
                and self.date_end >= date.today())

    def snapshot(self):
        """
        What the employee asked for, as one string. The decision page
        sends it back, so a request changed by the employee after the
        approver opened the page is not decided on unseen.
        """
        return (f"{self.category}|{self.leave_type}|"
                f"{self.date_start}|{self.date_end}")


class EmployeeLeaveYear(models.Model):
    user_profile = models.ForeignKey(
        UserProfile, on_delete=models.CASCADE, related_name="leave_years")
    year = models.PositiveIntegerField()
    entitlement_days = models.DecimalField(
        max_digits=6, decimal_places=2, default=0)
    carried_over_days = models.DecimalField(
        max_digits=6, decimal_places=2, default=0)
    carryover_used_days = models.DecimalField(
        max_digits=6, decimal_places=2, default=0)
    carryover_expired_days = models.DecimalField(
        max_digits=6, decimal_places=2, default=0)
    # Leave left at the end of the year that expired on 31 December
    # (only with a confirmed year-end LeaveExpiryNotice)
    year_end_expired_days = models.DecimalField(
        max_digits=6, decimal_places=2, default=0)
    annual_leave_taken_days = models.DecimalField(
        max_digits=6, decimal_places=2, default=0)
    current_year_used_days = models.DecimalField(
        max_digits=6, decimal_places=2, default=0)
    remaining_days = models.DecimalField(
        max_digits=6, decimal_places=2, default=0)
    calculated_at = models.DateTimeField(default=timezone.now)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("user_profile", "year")
        ordering = ["-year", "user_profile__first_name",
                    "user_profile__last_name"]
        verbose_name = _("Employee leave year")
        verbose_name_plural = _("Employee leave years")

    @property
    def available_days(self):
        return self.entitlement_days + self.carried_over_days

    def __str__(self):
        return f"{self.user_profile} | {self.year}"


class LeaveExpiryNoticeQuerySet(models.QuerySet):
    def active(self):
        """Confirmations that have not been withdrawn."""
        return self.filter(withdrawn_at__isnull=True)


class LeaveExpiryNotice(models.Model):
    """
    The owner's or an admin's confirmation that an employee was asked to
    take their leave and told that it otherwise expires on `deadline`:
    - 31 March: carried-over leave, notice given in Q1 (January-March)
    - 31 December: the leave left at the end of the year, notice given
      in Q2-Q4 (April-December)
    Tagesmappe neither sends nor checks that notice: leave only expires
    on a deadline for which the employee has an active confirmation
    (services.leave_expires).

    A withdrawn confirmation is kept, with who withdrew it and when, so
    the history of what was confirmed stays visible.
    """
    user_profile = models.ForeignKey(
        UserProfile, on_delete=models.CASCADE,
        related_name="leave_expiry_notices")
    deadline = models.DateField()
    # The day the employee was informed, as entered by the owner or admin
    informed_on = models.DateField()
    confirmed_by = models.ForeignKey(
        UserProfile, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="+")
    confirmed_at = models.DateTimeField(default=timezone.now)
    withdrawn_by = models.ForeignKey(
        UserProfile, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="+")
    withdrawn_at = models.DateTimeField(null=True, blank=True)

    objects = LeaveExpiryNoticeQuerySet.as_manager()

    class Meta:
        constraints = [
            # One active confirmation per employee and deadline; withdrawn
            # ones don't count, so a deadline can be confirmed again.
            models.UniqueConstraint(
                fields=["user_profile", "deadline"],
                condition=models.Q(withdrawn_at__isnull=True),
                name="unique_active_leave_expiry_notice",
            ),
        ]
        ordering = ["-deadline", "-confirmed_at"]
        verbose_name = _("Hinweis auf Urlaubsverfall")
        verbose_name_plural = _("Hinweise auf Urlaubsverfall")

    @property
    def is_active(self):
        return self.withdrawn_at is None

    def __str__(self):
        return f"{self.user_profile} | {self.deadline}"


class LeaveExpiryReminder(models.Model):
    """
    A reminder email sent to the owner or an admin to warn their
    employees that carried-over leave expires on `deadline`, and to
    confirm it in Tagesmappe (send_leave_expiry_reminders). One per
    recipient and reminder window, which starts on `reminder_date`: the
    row is saved before sending, so two runs can't both send it.
    """
    user_profile = models.ForeignKey(
        UserProfile, on_delete=models.CASCADE,
        related_name="leave_expiry_reminders")
    reminder_date = models.DateField()
    deadline = models.DateField()
    # False if nobody was left to confirm, so no email was needed
    email_sent = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user_profile", "reminder_date"],
                name="unique_leave_expiry_reminder",
            ),
        ]
        verbose_name = _("Erinnerung an Urlaubsverfall")
        verbose_name_plural = _("Erinnerungen an Urlaubsverfall")

    def __str__(self):
        return f"{self.user_profile} | {self.reminder_date}"


class WorkingHours(models.Model):

    user_profile = models.ForeignKey(
        UserProfile, on_delete=models.CASCADE, related_name="working_hours")
    workday = models.DateField()
    time_arrived = models.TimeField()
    time_departed = models.TimeField(null=True, blank=True)
    lunch_duration_minutes = models.PositiveIntegerField(null=True, blank=True)
    # No longer used: is_locked() decides whether a day can be changed.
    # Remove the column in a later release; while this one is deployed,
    # the previous version still writes it.
    submitted = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    def is_locked(self, today=None):
        """
        A day is locked once its month is over and both start and end
        were recorded. Until then it can be changed, for the current and
        future months. A day of a past month without an end time stays
        open, so it can still be completed.
        """
        if self.time_departed is None:
            return False
        today = today or timezone.localdate()
        return self.workday < today.replace(day=1)

    @property
    def locked(self):
        return self.is_locked()

    def starts_at(self):
        return datetime.combine(self.workday, self.time_arrived)

    def ends_at(self):
        """
        When the shift ends, or None if the end is not recorded yet.
        A nightshift (end earlier than start) ends on the next day.
        """
        if self.time_departed is None:
            return None
        ends = datetime.combine(self.workday, self.time_departed)
        if self.time_departed < self.time_arrived:
            ends += timedelta(days=1)
        return ends

    def total_hours(self):
        """
        Returns total working hours as a timedelta.
        Returns None if departure time is not yet recorded.
        Handles nightshifts where departure time is earlier than arrival.
        """
        if self.time_departed is None:
            return None

        arrived = timedelta(
            hours=self.time_arrived.hour,
            minutes=self.time_arrived.minute
        )
        departed = timedelta(
            hours=self.time_departed.hour,
            minutes=self.time_departed.minute
        )

        # Nightshift: departure is on the next calendar day
        if departed < arrived:
            worked = timedelta(hours=24) + (departed - arrived)
        else:
            worked = departed - arrived

        if self.lunch_duration_minutes:
            worked -= timedelta(minutes=self.lunch_duration_minutes)

        return worked

    def total_hours_display(self):
        """
        Returns total hours as a readable string e.g. '7H 30M'.
        Returns '---' if departure time is not yet recorded.
        """
        total = self.total_hours()
        if total is None:
            return '---'
        total_minutes = int(total.total_seconds() // 60)
        hours, minutes = divmod(total_minutes, 60)
        return f"{hours}H {minutes:02d}M"

    class Meta:
        unique_together = ('user_profile', 'workday')
        verbose_name_plural = _('Working hours')

    def __str__(self):
        return (
            f"{self.user_profile} | {self.workday} | "
            f"{self.time_arrived} to {self.time_departed}"
        )

    def total_minutes(self):
        total = self.total_hours()
        if total is None:
            return 0

        return int(total.total_seconds() // 60)
