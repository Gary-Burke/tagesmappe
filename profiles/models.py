from django.db import models
from django.contrib.auth.models import User
from django.db.models.signals import post_save
from django.dispatch import receiver
from billing.models import SubscriptionPlan

# Create your models here.


class Account(models.Model):
    subscription_plan_id = models.ForeignKey(
        SubscriptionPlan, null=True, blank=True, on_delete=models.SET_NULL)
    account_status = models.CharField(max_length=30)
    trial_start_date = models.DateTimeField(null=True, blank=True)
    trial_end_date = models.DateTimeField(null=True, blank=True)
    stripe_customer_id = models.CharField(
        max_length=255, null=True, blank=True)
    stripe_subscription_id = models.CharField(
        max_length=255, null=True, blank=True)
    created_at = models.DateTimeField(auto_now=True)


class UserProfile(models.Model):

    user_id = models.OneToOneField(
        User, null=True, blank=True, on_delete=models.SET_NULL)
    account_id = models.ForeignKey(
        Account, null=True, blank=True, on_delete=models.SET_NULL)
    first_name = models.CharField(max_length=255)
    last_name = models.CharField(max_length=255)
    role = models.CharField(max_length=30)
    is_active = models.BooleanField()
    date_joined = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Last Name:{self.last_name} | First Name:{self.first_name}"


@receiver(post_save, sender=User)
def create_or_update_user_profile(sender, instance, created, **kwargs):
    """
    Create or update the user profile
    """
    if created:
        UserProfile.objects.create(user=instance)
    # Existing users: just save the profile
    instance.userprofile.save()
