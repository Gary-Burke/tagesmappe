from django import forms
from .models import UserProfile


class UserProfileForm(forms.ModelForm):

    first_name = forms.CharField(max_length=80, required=True, label="Name")
    last_name = forms.CharField(max_length=80, required=True, label="Nachname")

    class Meta:
        model = UserProfile
        fields = ("first_name", "last_name")
