# profiles/forms.py

import holidays
import pycountry
from django import forms
from django.utils.translation import gettext_lazy as _
from .models import UserProfile


def get_subdivision_choices():
    """
    Returns a list of (code, human-readable name) tuples for Germany's
    Bundesländer. Falls back to the raw code if pycountry has no entry
    for it.
    """
    codes = holidays.list_supported_countries().get('DE', [])
    choices = [('', _('— Bundesland auswählen —'))]
    for code in codes:
        subdiv = pycountry.subdivisions.get(code=f"DE-{code}")
        name = subdiv.name if subdiv else code
        choices.append((code, name))
    return choices


class UserProfileForm(forms.ModelForm):
    work_weekends = forms.TypedChoiceField(
        choices=((True, _("Ja")), (False, _("Nein"))),
        coerce=lambda x: x == "True",
        label=_("Arbeiten Sie am Wochenende?"),
        widget=forms.RadioSelect
    )

    subdivision = forms.ChoiceField(
        required=True,
        label=_("Ihr Arbeitsort"),
        choices=[],
    )

    class Meta:
        model = UserProfile
        fields = ["first_name", "last_name", "work_weekends", "subdivision"]
        labels = {
            "first_name": _("Ihr Vorname"),
            "last_name": _("Ihr Nachname"),
            "subdivision": _("Ihr Arbeitsort"),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['subdivision'].choices = get_subdivision_choices()

    def clean(self):
        cleaned_data = super().clean()
        subdivision = cleaned_data.get('subdivision')
        valid_codes = [code for code,
                       _name in self.fields['subdivision'].choices if code]
        if subdivision and subdivision not in valid_codes:
            raise forms.ValidationError(
                _("'%(value)s' ist kein gültiges Bundesland / keine "
                  "gültige Region.") % {'value': subdivision}
            )
        return cleaned_data
