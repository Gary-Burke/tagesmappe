# business/forms.py
from django import forms
from django.utils.functional import lazy
from django.utils.html import format_html
from django.utils.safestring import SafeString
from django.utils.translation import gettext_lazy as _
from .models import BusinessDetails
from profiles.models import UserProfile
from decimal import Decimal, InvalidOperation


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


def validate_half_days(value):
    """Leave is booked in whole or half days, so only x.0 and x.5."""
    if value % Decimal("0.5") != 0:
        raise forms.ValidationError(
            _("Bitte geben Sie ganze oder halbe Tage ein "
              "(z. B. 12 oder 12,5)."),
            code="half_days",
        )


format_html_lazy = lazy(format_html, SafeString)


class BusinessDetailsForm(forms.ModelForm):
    class Meta:
        model = BusinessDetails
        fields = ("name", "local_tax_id",)
        labels = {
            "name": _("Name des Unternehmens"),
            "local_tax_id": format_html_lazy(
                '{} <br><small class="text-secondary">({})</small>',
                _("Steuernummer auf der Rechnung"),
                _("optional - falls keine USt.-ID vorhanden ist"),
            ),
        }


class EmployeeLeaveAgreementForm(forms.ModelForm):
    initial_leave_days = CompactDecimalField(
        max_digits=4,
        decimal_places=1,
        min_value=0,
        validators=[validate_half_days],
        label=_("Urlaubsansatz*"),
    )
    annual_leave_days = CompactDecimalField(
        max_digits=4,
        decimal_places=1,
        min_value=0,
        validators=[validate_half_days],
        label=_("Jahresurlaub Anspruch"),
    )

    class Meta:
        model = UserProfile
        fields = ("initial_leave_days", "annual_leave_days",)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.fields["initial_leave_days"].widget.attrs['step'] = '0.5'
        self.fields["annual_leave_days"].widget.attrs['step'] = '0.5'

        if not self.is_bound:
            for field_name in ("initial_leave_days", "annual_leave_days"):
                value = self.initial.get(field_name)
                if value is not None:
                    self.initial[field_name] = self.fields[
                        field_name].prepare_value(value)
