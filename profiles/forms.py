# profiles/forms.py

import holidays
import pycountry
from allauth.account.forms import (
    ChangePasswordForm as BaseChangePasswordForm,
    ConfirmEmailVerificationCodeForm as BaseConfirmEmailVerificationCodeForm,
    ResetPasswordKeyForm as BaseResetPasswordKeyForm,
    SetPasswordForm as BaseSetPasswordForm,
    SignupForm as BaseSignupForm,
)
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
        # ChoiceField validates on the server that the posted value is
        # one of these choices, so a value added by editing the form in
        # the browser is rejected; the empty placeholder fails required.
        self.fields['subdivision'].choices = get_subdivision_choices()


class ConfirmEmailVerificationCodeForm(BaseConfirmEmailVerificationCodeForm):
    """
    The emailed signup code is six digits (settings), so phones show
    the number pad. Set in ACCOUNT_FORMS.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['code'].label = _("Bestätigungscode")
        self.fields['code'].widget.attrs['inputmode'] = 'numeric'


# The rules of settings.AUTH_PASSWORD_VALIDATORS in one sentence. allauth
# would list each validator's own help text; update this on any change.
PASSWORD_HELP_TEXT = _(
    "Mindestens 8 Zeichen, nicht nur Ziffern. Bitte kein gängiges Passwort "
    "und nichts, was Ihrem Namen oder Ihrer E-Mail-Adresse ähnelt."
)


class PasswordHelpTextMixin:
    """
    Shows PASSWORD_HELP_TEXT under the new password of an allauth form.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if 'password1' in self.fields:
            self.fields['password1'].help_text = PASSWORD_HELP_TEXT


class ChangePasswordForm(PasswordHelpTextMixin, BaseChangePasswordForm):
    """allauth's password change form (ACCOUNT_FORMS)."""


class SetPasswordForm(PasswordHelpTextMixin, BaseSetPasswordForm):
    """allauth's form for a user without a password (ACCOUNT_FORMS)."""


class ResetPasswordKeyForm(PasswordHelpTextMixin, BaseResetPasswordKeyForm):
    """allauth's new password after a reset link (ACCOUNT_FORMS)."""


class SignupForm(PasswordHelpTextMixin, BaseSignupForm):
    """
    allauth's signup form (ACCOUNT_FORMS). For an invited employee
    (profiles.views.SignupView passes invite_email) the email field is
    fixed to the invited address, so the owner decides which address
    joins the business and the invitee only sets a password. A disabled
    field ignores whatever is posted and always uses its initial value,
    so this also holds for an altered request.
    """

    def __init__(self, *args, invite_email=None, **kwargs):
        super().__init__(*args, **kwargs)
        if invite_email:
            self.initial['email'] = invite_email
            self.fields['email'].disabled = True
            self.fields['email'].help_text = _(
                "Ihr Arbeitgeber hat Sie mit dieser Adresse eingeladen.")
