# profiles/adapters.py
from allauth.account import app_settings
from allauth.account.adapter import DefaultAccountAdapter
from django.urls import reverse

from .utils import verification_code_minutes_left

CODE_SENT_MESSAGE = "account/messages/email_confirmation_sent.txt"


class AccountAdapter(DefaultAccountAdapter):

    def is_email_verified(self, request, email):
        """
        An invited employee who signs up with the invited address needs
        no verification code: the invite link was sent to that address,
        so following it already proves access to the mailbox.
        accept_invite stores the address only for a valid invitation.
        A different address is verified by code as usual.
        """
        invite_email = request.session.get('invite_email')
        if invite_email and invite_email.lower() == email.lower():
            return True
        return super().is_email_verified(request, email)

    def get_password_change_redirect_url(self, request):
        """
        Back to Mein Profil, which links to the password change, after a
        new password (change or set; the reset link has its own page).
        allauth would show the empty form again. Without a business,
        Mein Profil is not open yet (OnboardingMiddleware), so allauth's
        default stays.
        """
        profile = getattr(request.user, 'userprofile', None)
        if profile and profile.account_id and profile.is_active:
            return reverse('userprofile', args=[profile.pk])
        return super().get_password_change_redirect_url(request)

    def add_message(self, request, level, message_template=None,
                    *args, **kwargs):
        """
        The code page already names the address the code was sent to,
        so the "code sent" message only appears after "Neuen Code
        anfordern", where the page would otherwise look unchanged.
        """
        if (message_template == CODE_SENT_MESSAGE
                and request.POST.get('action') != 'resend'):
            return
        super().add_message(
            request, level, message_template, *args, **kwargs)

    def send_confirmation_mail(self, request, emailconfirmation, signup):
        """
        allauth's code email, plus how many minutes the code is valid.
        With verification by code, emailconfirmation is allauth's
        verification process.
        """
        if not app_settings.EMAIL_VERIFICATION_BY_CODE_ENABLED:
            return super().send_confirmation_mail(
                request, emailconfirmation, signup)
        if signup:
            template_prefix = "account/email/email_confirmation_signup"
        else:
            template_prefix = "account/email/email_confirmation"
        address = emailconfirmation.email_address
        self.send_mail(template_prefix, address.email, {
            "user": address.user,
            "code": emailconfirmation.key,
            "code_minutes_left": verification_code_minutes_left(
                emailconfirmation.state),
        })
