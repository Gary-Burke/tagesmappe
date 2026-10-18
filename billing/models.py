# billing/models.py
from django.db import models


class SubscriptionPlan(models.Model):
    class PlanKey(models.TextChoices):
        MICRO = 'micro', 'Mikro'
        SMALL = 'small', 'Klein'
        PLUS = 'plus', 'Plus'
        PREMIUM = 'premium', 'Premium'

    plan_key = models.CharField(
        max_length=30, choices=PlanKey.choices, unique=True)
    display_name = models.CharField(max_length=255)
    price_eur = models.DecimalField(max_digits=5, decimal_places=2)
    max_seats = models.IntegerField()
    # Employees the owner can promote to Admin; 0 = no Admin feature.
    max_admins = models.PositiveSmallIntegerField(default=0)
    stripe_price_id = models.CharField(max_length=255, null=True, blank=True)
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return f"{self.display_name} ({self.plan_key})"
