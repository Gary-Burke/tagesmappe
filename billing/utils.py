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
    customer_email = profile.user.email

    if not profile:
        logger.error(f"No owner profile found for account {account.id} — confirmation email not sent")  # noqa
        return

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
