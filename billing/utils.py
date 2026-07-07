# billing/utils.py
import stripe
import logging
from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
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


def send_order_confirm_email(account):
    profile = account.user_profiles.filter(role=UserProfile.Role.OWNER).first()

    if not profile:
        logger.error(f"No owner profile found for account {account.id} — confirmation email not sent")  # noqa
        return

    customer_email = profile.user.email

    business_details = getattr(account, 'business_details', None)

    context = {
        "profile": profile,
        "account": account,
        "business_details": business_details,
        "site_url": settings.SITE_URL,  # see note below
    }

    subject = render_to_string(
        "billing/emails/order_confirm_subject.txt", context).strip()
    text_body = render_to_string(
        "billing/emails/order_confirm_body.txt", context)
    html_body = render_to_string(
        "billing/emails/order_confirm_body.html", context)

    email = EmailMultiAlternatives(
        subject, text_body, settings.DEFAULT_FROM_EMAIL, [customer_email])

    email.attach_alternative(html_body, "text/html")
    email.send()

    logger.info(f"Order confirmation email sent to {customer_email}")


def send_payment_failed_email(account):
    profile = account.user_profiles.filter(role=UserProfile.Role.OWNER).first()
    if not profile:
        logger.error(f"No owner profile found for account {account.id} — payment failed email not sent")  # noqa
        return
    customer_email = profile.user.email
    context = {
        "profile": profile,
        "account": account,
        "site_url": settings.SITE_URL,
    }
    subject = render_to_string(
        "billing/emails/payment_failed_subject.txt", context).strip()
    text_body = render_to_string(
        "billing/emails/payment_failed_body.txt", context)
    html_body = render_to_string(
        "billing/emails/payment_failed_body.html", context)
    email = EmailMultiAlternatives(
        subject, text_body, settings.DEFAULT_FROM_EMAIL, [customer_email])
    email.attach_alternative(html_body, "text/html")
    email.send()
    logger.info(f"Payment failed email sent to {customer_email}")


def send_subscription_updated_email(account):
    profile = account.user_profiles.filter(role=UserProfile.Role.OWNER).first()
    if not profile:
        logger.error(f"No owner profile found for account {account.id} — subscription updated email not sent")  # noqa
        return
    customer_email = profile.user.email
    context = {
        "profile": profile,
        "account": account,
        "site_url": settings.SITE_URL,
    }
    subject = render_to_string(
        "billing/emails/subscription_updated_subject.txt", context).strip()
    text_body = render_to_string(
        "billing/emails/subscription_updated_body.txt", context)
    html_body = render_to_string(
        "billing/emails/subscription_updated_body.html", context)
    email = EmailMultiAlternatives(
        subject, text_body, settings.DEFAULT_FROM_EMAIL, [customer_email])
    email.attach_alternative(html_body, "text/html")
    email.send()
    logger.info(f"Subscription updated email sent to {customer_email}")


def send_access_ended_email(account):
    profile = account.user_profiles.filter(role=UserProfile.Role.OWNER).first()
    if not profile:
        logger.error(f"No owner profile found for account {account.id} — access ended email not sent")  # noqa
        return
    customer_email = profile.user.email
    context = {
        "profile": profile,
        "account": account,
        "site_url": settings.SITE_URL,
    }
    subject = render_to_string(
        "billing/emails/access_ended_subject.txt", context).strip()
    text_body = render_to_string(
        "billing/emails/access_ended_body.txt", context)
    html_body = render_to_string(
        "billing/emails/access_ended_body.html", context)
    email = EmailMultiAlternatives(
        subject, text_body, settings.DEFAULT_FROM_EMAIL, [customer_email])
    email.attach_alternative(html_body, "text/html")
    email.send()
    logger.info(f"Access ended email sent to {customer_email}")


def send_subscription_reactivated_email(account):
    profile = account.user_profiles.filter(role=UserProfile.Role.OWNER).first()
    if not profile:
        logger.error(f"No owner profile found for account {account.id} — subscription reactivated email not sent")  # noqa
        return
    customer_email = profile.user.email
    context = {
        "profile": profile,
        "account": account,
        "site_url": settings.SITE_URL,
    }
    subject = render_to_string(
        "billing/emails/subscription_reactivated_subject.txt", context).strip()
    text_body = render_to_string(
        "billing/emails/subscription_reactivated_body.txt", context)
    html_body = render_to_string(
        "billing/emails/subscription_reactivated_body.html", context)
    email = EmailMultiAlternatives(
        subject, text_body, settings.DEFAULT_FROM_EMAIL, [customer_email])
    email.attach_alternative(html_body, "text/html")
    email.send()
    logger.info(f"Subscription reactivated email sent to {customer_email}")


def send_subscription_cancelled_email(account):
    profile = account.user_profiles.filter(role=UserProfile.Role.OWNER).first()
    if not profile:
        logger.error(f"No owner profile found for account {account.id} — subscription cancelled email not sent")  # noqa
        return
    customer_email = profile.user.email
    context = {
        "profile": profile,
        "account": account,
        "site_url": settings.SITE_URL,
    }
    subject = render_to_string(
        "billing/emails/subscription_cancelled_subject.txt", context).strip()
    text_body = render_to_string(
        "billing/emails/subscription_cancelled_body.txt", context)
    html_body = render_to_string(
        "billing/emails/subscription_cancelled_body.html", context)
    email = EmailMultiAlternatives(
        subject, text_body, settings.DEFAULT_FROM_EMAIL, [customer_email])
    email.attach_alternative(html_body, "text/html")
    email.send()
    logger.info(f"Subscription cancelled email sent to {customer_email}")
