from django.db import models
from django_countries.fields import CountryField

from profiles.models import Account

# Create your models here.


class BusinessDetails(models.Model):

    account = models.OneToOneField(
        Account, on_delete=models.CASCADE, related_name='business_details')
    name = models.CharField(max_length=80, null=True, blank=True)
    street_address = models.CharField(max_length=255, null=True, blank=True)
    house_number = models.CharField(max_length=10, null=True, blank=True)
    postal_code = models.CharField(max_length=10, null=True, blank=True)
    city = models.CharField(max_length=80, null=True, blank=True)
    state = models.CharField(max_length=80, null=True, blank=True)
    country = CountryField(null=True, blank=True,
                           default="DE", blank_label="Land")
    email = models.EmailField(max_length=80, null=True, blank=True)
    phone = models.CharField(max_length=20, null=True, blank=True)
    tax_number = models.CharField(max_length=20, null=True, blank=True)

    class Meta:
        verbose_name_plural = 'Business details'
        ordering = ["name"]

    def __str__(self):
        return self.name or f"Unnamed ({self.pk})"
