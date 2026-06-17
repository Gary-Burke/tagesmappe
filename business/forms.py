from django import forms
from .models import BusinessDetails


class BusinessDetailsOnboardingForm(forms.ModelForm):
    """
    Form used during onbaording
    Profiles app
    """
    class Meta:
        model = BusinessDetails
        fields = ("name", )

        labels = {
            "name": "Name der Organisation",
        }


class BusinessDetailsForm(forms.ModelForm):
    """
    Form used to edit and update existing or missing details
    Business app
    """
    class Meta:
        model = BusinessDetails
        fields = ("name", "street_address", "house_number", "postal_code",
                  "city", "state", "country", "email", "phone", "tax_number",)

        labels = {
            "name": "Name der Organisation",
            "street_address": "Anschrift",
            "house_number": "Hausnummer",
            "postal_code": "Postleitzahl",
            "city": "Stadt",
            "state": "Bundesland",
            "country": "Land",
            "email": "Email",
            "phone": "Telefonnummer",
            "tax_number": "Steuernummer",
        }
