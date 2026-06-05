from django.db import models
from django_countries.fields import CountryField

from profiles.models import Account

# Create your models here.


class BusinessDetails(models.Model):

    account = models.ForeignKey(
        Account, null=True, blank=True, on_delete=models.SET_NULL)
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
        return self.name


class BankDetails(models.Model):

    account = models.ForeignKey(
        Account, null=True, blank=True, on_delete=models.SET_NULL)
    account_holder = models.CharField(max_length=80, null=True, blank=True)
    bank_name = models.CharField(max_length=255, null=True, blank=True)
    iban = models.CharField(max_length=50, null=True, blank=True)
    bic = models.CharField(max_length=50, null=True, blank=True)

    class Meta:
        verbose_name_plural = 'Bank details'
        ordering = ["account_holder"]

    def __str__(self):
        return self.account_holder
