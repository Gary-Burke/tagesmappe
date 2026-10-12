# profiles/utils.py
import logging

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import translation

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
    logger.info("Invite accepted email sent to %s", owner.user.email)
