# billing/utils.py
import stripe
import logging
from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.utils import translation

from .models import SubscriptionPlan
from profiles.models import UserProfile

logger = logging.getLogger(__name__)
client = stripe.StripeClient(settings.STRIPE_SECRET_KEY)


def get_plan_from_subscription(stripe_subscription_id):
    try:
        subscription = client.v1.subscriptions.retrieve(stripe_subscription_id)
        price_id = subscription['items']['data'][0]['price']['id']
        return SubscriptionPlan.objects.filter(
            stripe_price_id=price_id).first()
    except (stripe.StripeError, KeyError, IndexError) as e:
        logger.error(
            f"Failed to retrieve plan for subscription {stripe_subscription_id}: {e}")  # noqa
        return None


def _get_owner_profile(account):
    profile = account.user_profiles.filter(
        role=UserProfile.Role.OWNER
    ).select_related("user").first()

    if profile is None:
        logger.error(
            "No owner profile found for account %s",
            account.id,
        )

    return profile


def _send_account_email(account, template_name, log_label, **extra_context):
    profile = _get_owner_profile(account)
    if profile is None:
        return
    context = {
        "profile": profile,
        "account": account,
        "site_url": settings.SITE_URL,
        **extra_context,
    }

    # translation.override() restores whatever language was active
    # before this call on exit (including "none active"), unlike
    # activate()/deactivate() — deactivate() resets to LANGUAGE_CODE,
    # which would clobber the requesting user's own active language if
    # this is called mid-request (e.g. complete() sends this email
    # before rendering its own template in the customer's language).
    with translation.override(profile.preferred_language):
        subject = render_to_string(
            f"billing/emails/{template_name}_subject.txt",
            context,
        ).strip()
        text_body = render_to_string(
            f"billing/emails/{template_name}_body.txt",
            context,
        )
        html_body = render_to_string(
            f"billing/emails/{template_name}_body.html",
            context,
        )

    email = EmailMultiAlternatives(
        subject=subject,
        body=text_body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[profile.user.email],
    )
    email.attach_alternative(html_body, "text/html")
    email.send()
    logger.info("%s email sent to %s", log_label, profile.user.email)


def send_order_confirm_email(account):
    _send_account_email(
        account,
        template_name="order_confirm",
        log_label="Order confirmation",
        business_details=getattr(account, "business_details", None),
    )


def send_payment_failed_email(account):
    _send_account_email(
        account,
        template_name="payment_failed",
        log_label="Payment failed",
    )


def send_subscription_updated_email(account):
    _send_account_email(
        account,
        template_name="subscription_updated",
        log_label="Subscription updated",
    )


def send_access_ended_email(account):
    _send_account_email(
        account,
        template_name="access_ended",
        log_label="Access ended",
    )


def send_subscription_reactivated_email(account):
    _send_account_email(
        account,
        template_name="subscription_reactivated",
        log_label="Subscription reactivated",
    )


def send_subscription_cancelled_email(account):
    _send_account_email(
        account,
        template_name="subscription_cancelled",
        log_label="Subscription cancelled",
    )
