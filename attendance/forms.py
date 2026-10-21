# attendance/forms.py
from django import forms
from django.utils.translation import gettext_lazy as _
from .models import Leave

# Format hint shown in the date fields. It is a data attribute because
# "placeholder" is not valid on type="date" inputs; the flatpickr init
# scripts copy it to the visible input (onReady).
DATE_PLACEHOLDER = _("TT.MM.JJJJ")

# <input type="date"> and flatpickr (dateFormat "Y-m-d") both need ISO
# values; Django would otherwise render the locale format (dd.mm.yyyy).
ISO_DATE = "%Y-%m-%d"


class LeaveRequestForm(forms.ModelForm):
    class Meta:
        model = Leave
        fields = [
            "category",
            "date_start",
            "date_end",
            "leave_type",
        ]
        labels = {
            "category": _("Kategorie"),
            "date_start": _("Startdatum"),
            "date_end": _("Enddatum"),
            "leave_type": _("Art"),
        }
        widgets = {
            "date_start": forms.DateInput(
                format=ISO_DATE,
                attrs={"type": "date", "class": "datepicker",
                       "data-placeholder": DATE_PLACEHOLDER}
            ),
            "date_end": forms.DateInput(
                format=ISO_DATE,
                attrs={"type": "date", "class": "datepicker",
                       "data-placeholder": DATE_PLACEHOLDER}
            ),
            "category": forms.Select(
                attrs={"class": "category"}
            ),
            "leave_type": forms.Select(
                attrs={"class": "leave_type"}
            ),
        }


class LeaveSummaryForm(forms.Form):
    category = forms.ChoiceField(
        choices=[('', '---------')] + Leave.Category.choices,
        required=False,
        label=_("Kategorie"),
        widget=forms.Select(attrs={"class": "category"})
    )
    leave_type = forms.ChoiceField(
        choices=[('', '---------')] + Leave.LeaveType.choices,
        required=False,
        label=_("Art"),
        widget=forms.Select(attrs={"class": "leave_type"})
    )
    status = forms.ChoiceField(
        choices=[('', '---------')] + Leave.Status.choices,
        required=False,
        label=_("Status"),
        widget=forms.Select(attrs={"class": "status"})
    )
    date_start = forms.DateField(
        required=False,
        label=_("Startdatum"),
        widget=forms.DateInput(
            format=ISO_DATE,
            attrs={"type": "date", "class": "datepicker",
                   "data-placeholder": DATE_PLACEHOLDER}
        )
    )
    date_end = forms.DateField(
        required=False,
        label=_("Enddatum"),
        widget=forms.DateInput(
            format=ISO_DATE,
            attrs={"type": "date", "class": "datepicker",
                   "data-placeholder": DATE_PLACEHOLDER}
        )
    )


class EmployeeLeaveRequestUpdateForm(forms.ModelForm):
    # The request as the approver saw it (Leave.snapshot()). The view
    # compares it with the saved request before deciding.
    snapshot = forms.CharField(widget=forms.HiddenInput, required=False)

    class Meta:
        model = Leave
        fields = ("status",)
        widgets = {
            "status": forms.Select(attrs={"class": "status"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["status"].choices = [
            (Leave.Status.APPROVED, _("Genehmigt")),
            (Leave.Status.DENIED, _("Abgelehnt")),
        ]
        self.fields["snapshot"].initial = self.instance.snapshot()
