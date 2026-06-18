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
