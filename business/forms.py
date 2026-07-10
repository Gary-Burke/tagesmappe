# business/forms.py
from django import forms
from django.utils.translation import gettext_lazy as _
from .models import BusinessDetails
from profiles.models import UserProfile
from decimal import Decimal, InvalidOperation

from django_countries.fields import CountryField
from django_countries.widgets import CountrySelectWidget


class CompactDecimalField(forms.DecimalField):
    def prepare_value(self, value):
        value = super().prepare_value(value)

        if value in self.empty_values:
            return value

        try:
            decimal_value = Decimal(str(value))
        except (InvalidOperation, ValueError):
            return value

        return format(decimal_value.normalize(), "f")


class BusinessDetailsOnboardingForm(forms.ModelForm):
    """
    Form used during onbaording
    Profiles app
    """
    country = CountryField(default='DE').formfield(
        widget=CountrySelectWidget(),
        label=_("Land"),
    )

    class Meta:
        model = BusinessDetails
        fields = ("name", 'country',)

        labels = {
            "name": _("Name der Organisation"),
        }


class BusinessDetailsForm(forms.ModelForm):
    """
    Form used to edit and update existing or missing details
    Business app
    """
    country = CountryField(default='DE').formfield(
        widget=CountrySelectWidget(),
        label=_("Land"),
    )

    class Meta:
        model = BusinessDetails
        fields = ("name", "street_address", "house_number", "postal_code",
                  "city", "email", "phone", "country", "rest_leave_expire",)

        labels = {
            "name": _("Name der Organisation"),
            "street_address": _("Anschrift"),
            "house_number": _("Hausnummer"),
            "postal_code": _("Postleitzahl"),
            "city": _("Stadt"),
            "email": _("Email"),
            "phone": _("Telefonnummer"),
            "rest_leave_expire": _("Lezten Tag vor Ablauf des Resturlaubs ggf."),
        }

        widgets = {
            "rest_leave_expire": forms.DateInput(
                attrs={"type": "date", "class": "datepicker"}
            ),
        }


class EmployeeLeaveAgreementForm(forms.ModelForm):
    initial_leave_days = CompactDecimalField(
        max_digits=5,
        decimal_places=2,
        label=_("Urlaubsansatz*"),
    )
    annual_leave_days = CompactDecimalField(
        max_digits=5,
        decimal_places=2,
        label=_("Jährliche Urlaub"),
    )

    class Meta:
        model = UserProfile
        fields = ("initial_leave_days", "annual_leave_days",)

        labels = {
            "initial_leave_days": _("Urlaubsansatz*"),
            "annual_leave_days": _("Jährliche Urlaub"),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        if not self.is_bound:
            for field_name in ("initial_leave_days", "annual_leave_days"):
                value = self.initial.get(field_name)
                if value is not None:
                    self.initial[field_name] = f"{value:g}"
