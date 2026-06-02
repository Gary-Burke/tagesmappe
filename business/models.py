from django.db import models
from django_countries.fields import CountryField

# Create your models here.


class BusinessDetails(models.Model):

    name = models.CharField(max_length=80, null=True, blank=True)
    street_address = models.CharField(max_length=255, null=True, blank=True)
    house_number = models.CharField(max_length=10, null=True, blank=True)
    postal_code = models.CharField(max_length=10, null=True, blank=True)
    city = models.CharField(max_length=80, null=True, blank=True)
    state = models.CharField(max_length=80, null=True, blank=True)
    country = CountryField(null=True, blank=True, default="DE")
    email = models.EmailField(max_length=80, null=True, blank=True)
    phone = models.CharField(max_length=20, null=True, blank=True)
    tax_number = models.CharField(max_length=20, null=True, blank=True)
    phone = models.CharField(max_length=20, null=True, blank=True)

    def __str__(self):
        return self.name
