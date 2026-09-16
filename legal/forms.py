# legal/forms.py
from django import forms


class ConsentForm(forms.Form):
    agb = forms.BooleanField(
        required=True,
        error_messages={'required': 'Sie müssen die AGB akzeptieren.'}
    )
    datenschutz = forms.BooleanField(
        required=True,
        error_messages={
            'required': 'Sie müssen die Datenschutzerklärung akzeptieren.'}
    )
    av_vertrag = forms.BooleanField(
        required=True,
        error_messages={'required': 'Sie müssen den AV-Vertrag akzeptieren.'}
    )
    b2b = forms.BooleanField(
            required=True,
            error_messages={'required': 'Bitte bestätigen Sie die Nutzung für gewerbliche oder selbstständige berufliche Zwecke.'}  # noqa
        )


class EmployeeConsentForm(forms.Form):
    agb = forms.BooleanField(
        required=True,
        error_messages={'required': 'Sie müssen die AGB akzeptieren.'}
    )
    datenschutz = forms.BooleanField(
        required=True,
        error_messages={
            'required': 'Sie müssen die Datenschutzerklärung akzeptieren.'}
    )
