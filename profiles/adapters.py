# profiles/adapters.py
from allauth.account.adapter import DefaultAccountAdapter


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
