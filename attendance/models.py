from django.db import models
from datetime import timedelta

from profiles.models import UserProfile

# Create your models here.


class Leave(models.Model):
    class Status(models.TextChoices):
        PENDING = 'pending',   'Pending'
        APPROVED = 'approved',  'Approved'
        COMPLETED = 'completed', 'Completed'

    class Category(models.TextChoices):
        ANNUAL = 'annual',  'Annual Leave'
        SPECIAL = 'special', 'Special Leave'
        SICK = 'sick',    'Sick Leave'

    class LeaveType(models.TextChoices):
        FULL_PAID = 'full_paid',   'Full Day Paid'
        HALF_PAID = 'half_paid',   'Half Day Paid'
        FULL_UNPAID = 'full_unpaid', 'Full Day Unpaid'
        HALF_UNPAID = 'half_unpaid', 'Half Day Unpaid'

    user_profile = models.ForeignKey(
        UserProfile, on_delete=models.CASCADE, related_name="leaves")
    category = models.CharField(
        max_length=30, choices=Category.choices)
    date_start = models.DateField()
    date_end = models.DateField()
    status = models.CharField(
        max_length=30, choices=Status.choices, default=Status.PENDING)
    leave_type = models.CharField(
        max_length=30, choices=LeaveType.choices, default=LeaveType.FULL_PAID)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return (
            f"{self.user_profile} | {self.category} | "
            f"{self.date_start} to {self.date_end} | {self.status}"
        )


class WorkingHours(models.Model):
    user_profile = models.ForeignKey(
        UserProfile, on_delete=models.CASCADE, related_name="working_hours")
    workday = models.DateField()
    time_arrived = models.TimeField()
    time_departed = models.TimeField(null=True, blank=True)
    lunch_duration_minutes = models.PositiveIntegerField(null=True, blank=True)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def total_hours(self):
        """
        Returns total working hours as a timedelta.
        Returns None if departure time is not yet recorded.
        """
        if not self.time_departed:
            return None

        # Convert TimeField values to timedelta for arithmetic
        arrived = timedelta(
            hours=self.time_arrived.hour,
            minutes=self.time_arrived.minute
        )
        departed = timedelta(
            hours=self.time_departed.hour,
            minutes=self.time_departed.minute
        )
        worked = departed - arrived

        # Subtract lunch break if recorded
        if self.lunch_duration_minutes:
            worked -= timedelta(minutes=self.lunch_duration_minutes)

        return worked

    def total_hours_display(self):
        """
        Returns total hours as a readable string e.g. '7h 30m'.
        Returns '---' if departure time is not yet recorded.
        """
        total = self.total_hours()
        if total is None:
            return '---'

        total_minutes = int(total.total_seconds() // 60)
        hours, minutes = divmod(total_minutes, 60)
        return f"{hours}h {minutes:02d}m"

    class Meta:
        unique_together = ('user_profile', 'workday')
        verbose_name_plural = 'Working hours'

    def __str__(self):
        return (
            f"{self.user_profile} | {self.workday} | "
            f"{self.time_arrived} to {self.time_departed}"
        )
