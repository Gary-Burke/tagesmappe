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


def subscription_has_ended(stripe_subscription_id):
    """
    Whether Stripe has ended this subscription: cancelled, or its first
    payment never went through. A Checkout Session stays 'complete'
    after that, so an old return URL opened again (browser history, a
    restored tab) or a late webhook retry must not activate the account
    with it. StripeError is not caught: the webhook then returns 500 and
    Stripe retries.
    """
    subscription = client.v1.subscriptions.retrieve(stripe_subscription_id)
    return subscription.status in ("canceled", "incomplete_expired")


def is_eu_address(session):
    """
    Returns True if the billing address collected at checkout is in
    the EU. Requires billing_address_collection='required' on the
    Checkout Session so customer_details.address is always populated.
    """
    EU_COUNTRIES = [
        "AT", "BE", "BG", "CY", "CZ", "DE", "DK", "EE", "ES",
        "FI", "FR", "GR", "HR", "HU", "IE", "IT", "LT", "LU",
        "LV", "MT", "NL", "PL", "PT", "RO", "SE", "SI", "SK"
    ]

    customer_details = getattr(session, "customer_details", None)
    address = (
        getattr(customer_details, "address", None)
        if customer_details else None
    )
    return bool(address and getattr(address, "country", None) in EU_COUNTRIES)


def reject_non_eu_checkout(session, account):
    """
    Cancels the subscription created by this Checkout Session immediately
    and refunds its first payment, then notifies the account owner.
    Called when the billing address collected at checkout is outside
    the EU — Tagesmappe is currently restricted to EU businesses.
    """
    subscription_id = session.subscription
    try:
        subscription = client.v1.subscriptions.retrieve(subscription_id)
        if subscription.status == "canceled":
            logger.info(
                f"Non-EU subscription {subscription_id} on account "
                f"{account.id} was already rejected; skipping."
            )
            return
        latest_invoice_id = subscription.latest_invoice
        client.v1.subscriptions.cancel(subscription_id)

        if latest_invoice_id:
            invoice = client.v1.invoices.retrieve(
                latest_invoice_id,
                params={"expand": ["payments.data.payment.payment_intent"]},
            )
            payment_intent_id = None
            for invoice_payment in invoice.payments.data:
                payment = invoice_payment.payment
                if payment.type == "payment_intent" and payment.payment_intent:
                    payment_intent_id = payment.payment_intent.id
                    break

            if payment_intent_id:
                client.v1.refunds.create(
                    params={"payment_intent": payment_intent_id}
                )
    except stripe.StripeError as e:
        logger.error(
            f"Failed to cancel/refund non-EU subscription "
            f"{subscription_id} on account {account.id}: {e}",
            exc_info=True,
        )

    try:
        send_non_eu_billing_rejected_email(account)
    except Exception as e:
        logger.error(
            f"Failed to send non-EU billing rejected email for "
            f"account {account.id}: {e}",
            exc_info=True,
        )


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
        "locked_period_days": settings.LOCKED_PERIOD_DAYS,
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
    logger.info("%s email sent to profile %s", log_label, profile.pk)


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


def send_non_eu_billing_rejected_email(account):
    _send_account_email(
        account,
        template_name="non_eu_billing_rejected",
        log_label="Non-EU billing rejected",
    )


def sync_customer_tax_id(account):
    """
    Pushes the account's current local_tax_id (from BusinessDetails) to
    Stripe as an invoice custom field, so invoices reflect any change
    made after the Stripe Customer was first created at checkout.

    The customer's name is not pushed: Stripe collects the business
    name at checkout, and the customer manages it from there.

    No-op if the account has no Stripe customer yet — nothing to push
    to until they check out for the first time, at which point
    billing()'s customer.create() call picks up the current value.
    """
    if not account.stripe_customer_id:
        return

    business_details = getattr(account, 'business_details', None)

    local_tax_id = (
        business_details.local_tax_id.strip()
        if business_details and business_details.local_tax_id else None
    )
    custom_fields = (
        [{"name": "Steuernummer", "value": local_tax_id}]
        if local_tax_id else []
    )

    try:
        client.v1.customers.update(
            account.stripe_customer_id,
            params={
                "invoice_settings": {"custom_fields": custom_fields},
            },
        )
    except stripe.StripeError as e:
        logger.error(
            f"Stripe customer sync failed for account {account.id}: {e}")  # noqa


def sync_customer_locale(profile):
    """
    Pushes the owner's preferred_language to Stripe as the customer's
    preferred_locales, so Stripe invoices and invoice emails use it.

    Only the owner's language counts — the Stripe Customer belongs to
    the account, and the owner is who receives the invoices. No-op if
    the account has no Stripe customer yet; billing() sets the locale
    when it creates one.
    """
    if profile.role != UserProfile.Role.OWNER:
        return
    account = profile.account
    if not account or not account.stripe_customer_id:
        return

    try:
        client.v1.customers.update(
            account.stripe_customer_id,
            params={"preferred_locales": [profile.preferred_language]},
        )
    except stripe.StripeError as e:
        logger.error(
            f"Stripe customer locale sync failed for account {account.id}: {e}")  # noqa


def remove_unverified_vat_id(tax_id):
    """
    Deletes an EU VAT ID that VIES reported as invalid from the Stripe
    Customer, so Stripe Tax stops applying reverse charge to it.
    Invoices already finalized with reverse charge (usually the first
    one, created at checkout before the VIES check came back) are not
    changed and must be corrected by hand with a credit note.
    """
    try:
        client.v1.customers.tax_ids.delete(tax_id.customer, tax_id.id)
    except stripe.StripeError as e:
        logger.error(
            f"Failed to remove unverified VAT ID {tax_id.id} from "
            f"customer {tax_id.customer}: {e}",
            exc_info=True,
        )
        raise
    logger.warning(
        f"Removed unverified VAT ID {tax_id.id} from customer "
        f"{tax_id.customer}; check earlier reverse-charge invoices."
    )
