# business/models.py
from django.db import models
from django.utils.translation import gettext_lazy as _
from django_countries.fields import CountryField
from profiles.models import Account

# Create your models here.


class BusinessDetails(models.Model):

    account = models.OneToOneField(
        Account, on_delete=models.CASCADE, related_name='business_details')
    name = models.CharField(max_length=80)
    local_tax_id = models.CharField(max_length=15, null=True, blank=True)
    country = CountryField(default='DE')

    class Meta:
        verbose_name_plural = _('Business details')
        ordering = ["name"]

    def __str__(self):
        return self.name or f"Unnamed ({self.pk})"
