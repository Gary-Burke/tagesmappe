# profiles/signals.py
import logging

from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.contrib.auth.models import User

from allauth.account.signals import user_signed_up

from .models import Account, Invitation, UserProfile
from .utils import send_invite_accepted_email

logger = logging.getLogger(__name__)


@receiver(post_save, sender=User)
def create_user_profile(sender, instance, created, **kwargs):
    # Only on creation. Saving the profile on every User save (e.g. the
    # last_login update at each login) wrote the cached, possibly stale
    # profile back to the database and could undo a change made to the
    # profile in the meantime. Code that changes a profile saves it.
    if created:
        UserProfile.objects.create(user=instance)


@receiver(user_signed_up)
def handle_invite_signup(sender, request, user, **kwargs):
    """
    Fires after AllAuth completes signup.
    If an invite token is in the session, patch the new UserProfile
    to link it to the inviting account as STAFF.
    """
    token = request.session.get('invite_token')
    if not token:
        return

    try:
        invitation = Invitation.objects.get(
            token=token,
            status=Invitation.Status.PENDING
        )
    except Invitation.DoesNotExist:
        return

    # Email must match — prevents someone signing up with a different email
    # and accidentally inheriting another account's invite
    if user.email.lower() != invitation.email.lower():
        request.session.pop('invite_token', None)
        request.session.pop('invite_email', None)
        return

    if not invitation.is_valid():
        request.session.pop('invite_token', None)
        request.session.pop('invite_email', None)
        return

    with transaction.atomic():
        # Lock the account so two invitees signing up at the same time
        # cannot both take the last free seat. accept_invite already
        # checked the seat, this covers the time until signup.
        account = Account.objects.select_for_update().get(
            pk=invitation.account_id)
        if not account.has_free_seat():
            logger.warning(
                "Invite %s not linked: account %s has no free seat",
                invitation.pk, account.pk)
            request.session.pop('invite_token', None)
            request.session.pop('invite_email', None)
            return

        profile = user.userprofile
        profile.account = account
        profile.role = UserProfile.Role.STAFF
        profile.save()

        invitation.status = Invitation.Status.ACCEPTED
        invitation.save()

    request.session.pop('invite_token', None)
    request.session.pop('invite_email', None)

    # The invitation is accepted exactly once (only PENDING ones get here),
    # so the owner is told exactly once. A mail failure must not break the
    # employee's signup.
    try:
        send_invite_accepted_email(invitation, profile)
    except Exception:
        logger.exception(
            "Failed to send invite accepted email for invite %s",
            invitation.pk)
