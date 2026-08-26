# billing/models.py
from django.db import models


class SubscriptionPlan(models.Model):
    class PlanKey(models.TextChoices):
        MICRO = 'micro', 'Mikro'
        SMALL = 'standard', 'Standard'
        PLUS = 'plus', 'Plus'

    plan_key = models.CharField(
        max_length=30, choices=PlanKey.choices, unique=True)
    display_name = models.CharField(max_length=255)
    description = models.CharField(max_length=255)
    price_eur = models.DecimalField(max_digits=5, decimal_places=2)
    max_seats = models.IntegerField()
    stripe_price_id = models.CharField(max_length=255, null=True, blank=True)
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return f"{self.display_name} ({self.plan_key})"
