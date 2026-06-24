# attendance/forms.py
from django import forms
from .models import Leave


class LeaveRequestForm(forms.ModelForm):

    class Meta:
        model = Leave
        fields = [
            "category",
            "date_start",
            "date_end",
            "leave_type",
            "notes",
        ]

        labels = {
            "category": "Kategorie",
            "date_start": "Startdatum",
            "date_end": "Enddatum",
            "leave_type": "Art",
            "notes": "Anmerkungen",
        }

        widgets = {
            "date_start": forms.DateInput(
                attrs={"type": "date", "class": "datepicker"}
            ),
            "date_end": forms.DateInput(
                attrs={"type": "date", "class": "datepicker"}
            ),
            "category": forms.Select(
                attrs={"class": "category"}
            ),
            "leave_type": forms.Select(
                attrs={"class": "leave_type"}
            ),
            "notes": forms.Textarea(
                attrs={"rows": 3}
            ),
        }


class LeaveSummaryForm(forms.Form):
    category = forms.ChoiceField(
        choices=[('', '---------')] + Leave.Category.choices,
        required=False,
        label="Kategorie",
        widget=forms.Select(attrs={"class": "category"})
    )
    leave_type = forms.ChoiceField(
        choices=[('', '---------')] + Leave.LeaveType.choices,
        required=False,
        label="Art",
        widget=forms.Select(attrs={"class": "leave_type"})
    )
    status = forms.ChoiceField(
        choices=[('', '---------')] + Leave.Status.choices,
        required=False,
        label="Status",
        widget=forms.Select(attrs={"class": "status"})
    )
    date_start = forms.DateField(
        required=False,
        label="Startdatum",
        widget=forms.DateInput(attrs={"type": "date"})
    )
    date_end = forms.DateField(
        required=False,
        label="Enddatum",
        widget=forms.DateInput(attrs={"type": "date"})
    )


class EmployeeLeaveRequestUpdateForm(forms.ModelForm):
    class Meta:
        model = Leave
        fields = ("status",)
        widgets = {
            "status": forms.Select(attrs={"class": "status"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["status"].choices = [
            (Leave.Status.APPROVED, "Genehmigt"),
            (Leave.Status.DENIED, "Abgelehnt"),
        ]
