# forms.py
from django import forms
from .models import UserProfile


class UserProfileForm(forms.ModelForm):
    work_weekends = forms.TypedChoiceField(
        choices=((True, "Ja"), (False, "Nein")),
        coerce=lambda x: x == "True",
        label="Arbeiten Sie am Wochenende",
        widget=forms.RadioSelect
    )

    class Meta:
        model = UserProfile
        fields = ["first_name", "last_name", "work_weekends",]
        labels = {
            "first_name": "Name",
            "last_name": "Nachname",
        }
