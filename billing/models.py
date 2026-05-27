from django.db import models

# Create your models here.


class SubscriptionPlan(models.Model):
    plan_key = models.CharField(max_length=30)
    display_name = models.CharField(max_length=255)
    price_eur = models.DecimalField(max_digits=5, decimal_places=2)
    max_seat = models.IntegerField()
    max_children = models.IntegerField()
    stripe_price_id = models.CharField(max_length=255)
    is_active = models.BooleanField()
