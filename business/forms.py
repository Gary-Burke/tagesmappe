from django import forms
from .models import BusinessDetails


class BusinessDetailsForm(forms.ModelForm):

    name = forms.CharField(
        max_length=80, label="Name der Tagespfleger/Organisation",
        required=True)
    street_address = forms.CharField(max_length=255, label="Anschrift")
    house_number = forms.CharField(max_length=10, label="Hausnummer")
    postal_code = forms.CharField(max_length=10, label="Postleitzahl")
    city = forms.CharField(max_length=80, label="Stadt")

    class Meta:
        model = BusinessDetails
        fields = ("name", "street_address", "house_number",
                  "postal_code", "city")
