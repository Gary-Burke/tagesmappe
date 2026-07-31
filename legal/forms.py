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
