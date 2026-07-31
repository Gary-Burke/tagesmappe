# profiles/forms.py

import holidays
import pycountry
from django import forms
from django.utils.translation import gettext_lazy as _
from .models import UserProfile


def get_subdivision_choices(country_code):
    """
    Returns a list of (code, human-readable name) tuples for a given country.
    Falls back to the raw code if pycountry has no entry for it.
    """
    supported = holidays.list_supported_countries()
    codes = supported.get(country_code.upper(), [])
    choices = [('', _('— Bundesland / Region auswählen —'))]
    for code in codes:
        full_code = f"{country_code.upper()}-{code}"
        subdiv = pycountry.subdivisions.get(code=full_code)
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
    # country removed — no longer on UserProfile
    subdivision = forms.ChoiceField(
        required=True,
        label=_("Ihr Arbeitsort"),
        choices=[('', _('— Land zuerst auswählen —'))],
    )

    class Meta:
        model = UserProfile
        fields = ["first_name", "last_name", "work_weekends", "subdivision"]
        labels = {
            "first_name": _("Vorname"),
            "last_name": _("Nachname"),
            "subdivision": _("Ihr Arbeitsort"),
        }

    def __init__(self, *args, country_code='DE', **kwargs):
        super().__init__(*args, **kwargs)
        # country_code is always passed explicitly by the view now —
        # business's saved country (update)
        self.fields['subdivision'].choices = get_subdivision_choices(
            country_code)

    def clean(self):
        cleaned_data = super().clean()
        subdivision = cleaned_data.get('subdivision')
        # country_code was used to build choices, so we validate against those
        valid_codes = [code for code,
                       _name in self.fields['subdivision'].choices if code]
        if subdivision and subdivision not in valid_codes:
            raise forms.ValidationError(
                _("'%(value)s' ist kein gültiges Bundesland / keine "
                  "gültige Region.") % {'value': subdivision}
            )
        return cleaned_data
