from django.db import models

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

    class Meta:
        unique_together = ('user_profile', 'workday')

    def __str__(self):
        return (
            f"{self.user_profile} | {self.workday} | "
            f"{self.time_arrived} to {self.time_departed}"
        )
