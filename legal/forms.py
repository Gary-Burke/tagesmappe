from django import forms
from django.utils.translation import gettext_lazy as _


class ConsentForm(forms.Form):
    agb = forms.BooleanField(
        required=True,
        error_messages={'required': _('Sie müssen die AGB akzeptieren.')}
    )
    datenschutz = forms.BooleanField(
        required=True,
        error_messages={
            'required': _('Sie müssen die Datenschutzerklärung akzeptieren.')}
    )
    av_vertrag = forms.BooleanField(
        required=True,
        error_messages={
            'required': _('Sie müssen den AV-Vertrag akzeptieren.')}
    )
    b2b = forms.BooleanField(
            required=True,
            error_messages={'required': _('Bitte bestätigen Sie die Nutzung für gewerbliche oder selbstständige berufliche Zwecke.')}  # noqa
        )
