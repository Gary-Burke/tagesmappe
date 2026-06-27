# forms.py
from django import forms
from .models import UserProfile


class UserProfileForm(forms.ModelForm):
    class Meta:
        model = UserProfile
        fields = ["first_name", "last_name", "work_weekends",]
        labels = {
            "first_name": "Name",
            "last_name": "Nachname",
            "work_weekends": "am Wochenende arbeiten",
        }
