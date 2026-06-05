from django import forms
from .models import BusinessDetails, BankDetails


class BusinessDetailsForm(forms.ModelForm):
    """
    Form used during onbaording
    Profiles app
    """
    name = forms.CharField(
        max_length=80, label="Name der Organisation",
        required=True)
    street_address = forms.CharField(max_length=255, label="Anschrift")
    house_number = forms.CharField(max_length=10, label="Hausnummer")
    postal_code = forms.CharField(max_length=10, label="Postleitzahl")
    city = forms.CharField(max_length=80, label="Stadt")

    class Meta:
        model = BusinessDetails
        fields = ("name", "street_address", "house_number",
                  "postal_code", "city")


class BusinessDetailsEditForm(forms.ModelForm):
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


class BankDetailsForm(forms.ModelForm):

    class Meta:
        model = BankDetails
        exclude = ("account",)

        labels = {
            "account_holder": "Name des Kontoinhabers",
            "bank_name": "Name der Bank",
            "iban": "IBAN",
            "bic": "BIC",
        }
