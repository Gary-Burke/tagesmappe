# forms.py
from django import forms
from .models import UserProfile


class UserProfileForm(forms.ModelForm):
    class Meta:
        model = UserProfile
        fields = ["first_name", "last_name", "default_start_time",
                  "default_end_time", "lunch_duration_minutes", ]

        widgets = {
            "default_start_time": forms.TimeInput(
                attrs={"class": "timepicker"}
            ),
            "default_end_time": forms.TimeInput(
                attrs={"class": "timepicker"}
            ),
        }
