# profiles/utils.py
import logging
import math
import time

from allauth.account import app_settings as allauth_settings
from allauth.account.adapter import get_adapter
from allauth.account.internal.flows.email_verification_by_code import (
    EMAIL_VERIFICATION_CODE_SESSION_KEY,
)
from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import translation

from .models import UserProfile

logger = logging.getLogger(__name__)


def send_invite_accepted_email(invitation, employee):
    """
    Tells the owner who sent the invitation that the employee has joined
    and that the employee's leave agreement still has to be set.

    The employee has not entered a name yet at this point (that happens in
    the employee onboarding), so the email identifies them by address.
    The email is written in the owner's language.
    """
    owner = invitation.invited_by
    context = {
        "owner": owner,
        "employee": employee,
        "employee_email": employee.user.email,
        "leave_agreement_url": settings.SITE_URL + reverse(
            "employee-leave-agreement", args=[employee.pk]),
        "site_url": settings.SITE_URL,
    }

    with translation.override(owner.preferred_language):
        subject = render_to_string(
            "profiles/emails/invite_accepted_subject.txt",
            context,
        ).strip()
        text_body = render_to_string(
            "profiles/emails/invite_accepted_body.txt",
            context,
        )
        html_body = render_to_string(
            "profiles/emails/invite_accepted_body.html",
            context,
        )

    email = EmailMultiAlternatives(
        subject=subject,
        body=text_body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[owner.user.email],
    )
    email.attach_alternative(html_body, "text/html")
    email.send()
    logger.info("Invite accepted email sent to profile %s", owner.pk)


def send_trial_onboarding_email(account):
    """
    Personal check-in to the account owner a week into the trial:
    welcomes them, says how long the trial has been running and how many
    days are left, and points them to the plans so they can subscribe
    before the trial ends. Written in the owner's language.

    Returns False (and sends nothing) if the account has no owner.
    """
    owner = account.user_profiles.filter(
        role=UserProfile.Role.OWNER,
    ).select_related("user").first()
    if owner is None:
        logger.error("No owner profile found for account %s", account.id)
        return False

    context = {
        "profile": owner,
        "account": account,
        "days_since_start": account.trial_days_since_start,
        "days_left": account.trial_days_left,
        "pricing_url": settings.SITE_URL + reverse("pricing"),
        "site_url": settings.SITE_URL,
    }

    with translation.override(owner.preferred_language):
        subject = render_to_string(
            "profiles/emails/trial_onboarding_subject.txt",
            context,
        ).strip()
        text_body = render_to_string(
            "profiles/emails/trial_onboarding_body.txt",
            context,
        )
        html_body = render_to_string(
            "profiles/emails/trial_onboarding_body.html",
            context,
        )

    email = EmailMultiAlternatives(
        subject=subject,
        body=text_body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[owner.user.email],
    )
    email.attach_alternative(html_body, "text/html")
    email.send()
    logger.info("Trial onboarding email sent to profile %s", owner.pk)
    return True


def get_client_ip(request):
    """
    The client IP, read the way allauth reads it for its rate limits: from
    the header or X-Forwarded-For entry that the ALLAUTH_TRUSTED_*
    settings name for the hosting platform (see settings.py), otherwise
    REMOTE_ADDR. Also AXES_CLIENT_IP_CALLABLE and the IP of consent
    records, so all three store the same address.

    allauth refuses a request without the configured header (403); here
    REMOTE_ADDR is used instead, so recording an IP never fails.
    """
    try:
        return get_adapter(request).get_client_ip(request)
    except PermissionDenied:
        return request.META.get('REMOTE_ADDR')


def get_axes_username(request, credentials=None):
    """
    AXES_USERNAME_CALLABLE: the email address the person logged in with.

    axes looks for a "username" field by default, but allauth
    authenticates with ``email=...`` and its login form posts the address
    as "login". Without this every failed attempt was stored with
    username=None, so the "username" lockout rule counted all failed
    logins site-wide and locked out every user instead of one person.

    Lower-cased so changing the case of the address doesn't start a new
    failure count.
    """
    credentials = credentials or {}
    value = credentials.get("email")
    if not value and request is not None:
        value = request.POST.get("login")
    if not value:
        # user_logged_in/out only pass the user's username
        value = credentials.get("username")
    return value.strip().lower() if value else None


def pending_code_verification(request):
    """
    allauth's state of the email verification by code waiting in this
    session, or None.
    """
    return request.session.get(EMAIL_VERIFICATION_CODE_SESSION_KEY)


def verification_code_seconds_left(state):
    """
    Seconds until the emailed verification code expires, negative once
    it has expired.

    state is allauth's verification process state; "at" is when the
    first code of this signup or login was sent. A new code does not
    restart the clock, so a resent code has only the rest of the time.
    """
    expires_at = (
        state["at"] + allauth_settings.EMAIL_VERIFICATION_BY_CODE_TIMEOUT)
    return expires_at - time.time()


def verification_code_minutes_left(state):
    """Minutes, rounded up, until the emailed verification code expires."""
    return max(1, math.ceil(verification_code_seconds_left(state) / 60))
