import holidays
import pycountry
from django import forms
from django_countries.fields import CountryField
from django_countries.widgets import CountrySelectWidget
from .models import UserProfile


def get_subdivision_choices(country_code):
    """
    Returns a list of (code, human-readable name) tuples for a given country.
    Falls back to the raw code if pycountry has no entry for it.
    """
    supported = holidays.list_supported_countries()
    codes = supported.get(country_code.upper(), [])
    choices = [('', '— Bundesland / Region auswählen —')]
    for code in codes:
        full_code = f"{country_code.upper()}-{code}"
        subdiv = pycountry.subdivisions.get(code=full_code)
        name = subdiv.name if subdiv else code
        choices.append((code, name))
    return choices


class UserProfileForm(forms.ModelForm):
    work_weekends = forms.TypedChoiceField(
        choices=((True, "Ja"), (False, "Nein")),
        coerce=lambda x: x == "True",
        label="Arbeiten Sie am Wochenende",
        widget=forms.RadioSelect
    )
    country = CountryField().formfield(
        widget=CountrySelectWidget()
    )
    # FIX 3: ChoiceField instead of CharField — enables server-side validation
    # and lets Django pre-render the correct options on re-render after errors
    subdivision = forms.ChoiceField(
        required=False,
        label="Bundesland / Region",
        choices=[('', '— Land zuerst auswählen —')],
    )

    class Meta:
        model = UserProfile
        fields = ["first_name", "last_name",
                  "work_weekends", "country", "subdivision"]
        labels = {
            "first_name": "Vorname",
            "last_name": "Nachname",
            "country": "Land",
            "subdivision": "Bundesland / Region",  # FIX 2: was "state"
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Determine the right country to pre-populate subdivision choices.
        # Priority: submitted POST data > saved instance value > default 'DE'
        country_code = (
            self.data.get('country')
            or (
                str(self.instance.country)
                if self.instance and self.instance.pk and self.instance.country
                else ''
            )
            or 'DE'
        )
        self.fields['subdivision'].choices = get_subdivision_choices(
            country_code)

    # FIX 1: clean() is now at the form class level, NOT inside Meta
    def clean(self):
        cleaned_data = super().clean()
        country = cleaned_data.get('country')
        subdivision = cleaned_data.get('subdivision')

        if country and subdivision:
            supported = holidays.list_supported_countries()
            country_code = str(country)
            valid_subdivisions = supported.get(country_code, [])
            if subdivision not in valid_subdivisions:
                raise forms.ValidationError(
                    f"'{subdivision}' ist kein gültiges Bundesland / "
                    f"keine gültige Region für {country_code}."
                )
        return cleaned_data
