# profiles/signals.py
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.contrib.auth.models import User

from allauth.account.signals import user_signed_up

from .models import UserProfile, Invitation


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

    profile = user.userprofile
    profile.account = invitation.account
    profile.role = UserProfile.Role.STAFF
    profile.save()

    invitation.status = Invitation.Status.ACCEPTED
    invitation.save()

    request.session.pop('invite_token', None)
    request.session.pop('invite_email', None)
