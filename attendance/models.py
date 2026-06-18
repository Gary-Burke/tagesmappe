# attendance/models.py
from django.db import models
from datetime import timedelta
from profiles.models import UserProfile


class Leave(models.Model):

    class Status(models.TextChoices):
        PENDING = 'pending',   'Ausstehend'
        APPROVED = 'approved',  'Genehmigt'
        DENIED = 'denied',    'Abgelehnt'
        COMPLETED = 'completed', 'Abgeschlossen'
        WITHDRAWN = 'withdrawn', 'Abgesagt'

    class Category(models.TextChoices):
        ANNUAL = 'annual',  'Jahresurlaub'
        SPECIAL = 'special', 'Sonderurlaub'
        SICK = 'sick',    'Krankenstand'

    class LeaveType(models.TextChoices):
        FULL_DAY = 'full_day', 'Ganztägig'
        HALF_DAY = 'half_day', 'Halbtägig'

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
    notes = models.TextField(blank=True, null=True)
    approved_by = models.ForeignKey(
        UserProfile, null=True, blank=True,
        on_delete=models.SET_NULL,
        related_name="approved_leaves")
    approved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name_plural = 'Leave'
        ordering = ["status", "-date_start"]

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
    
    def total_minutes(self):
        total = self.total_hours()
        if total is None:
            return 0

        return int(total.total_seconds() // 60)
