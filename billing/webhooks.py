# billing/webhooks.py
import stripe
import logging
import datetime

from django.http import HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.conf import settings
from profiles.models import Account

from .utils import get_plan_from_subscription, send_order_confirm_email

logger = logging.getLogger(__name__)


@csrf_exempt
def stripe_webhook(request):
    payload = request.body
    sig_header = request.META.get('HTTP_STRIPE_SIGNATURE')

    # Verify the event came from Stripe, not a malicious third party
    try:
        event = stripe.Webhook.construct_event(
            payload, sig_header, settings.STRIPE_WH_SECRET
        )
    except ValueError:
        # Invalid payload
        return HttpResponse(status=400)
    except stripe.SignatureVerificationError:
        # Invalid signature
        return HttpResponse(status=400)

    event_type = event['type']
    data = event['data']['object']

    try:
        if event_type == 'checkout.session.completed':
            handle_checkout_complete(data)
        elif event_type == 'invoice.paid':
            handle_invoice_paid(data)
        elif event_type == 'invoice.payment_failed':
            handle_payment_failed(data)
        elif event_type == 'customer.subscription.deleted':
            handle_subscription_deleted(data)
    except Exception as e:
        logger.error(f"Unhandled exception in webhook handler for {event_type}: {e}", exc_info=True)  # noqa
        # Still return 200 — the error is ours, not Stripe's
        # Remove this return 200 if you WANT Stripe to retry on errors
        return HttpResponse(status=200)

    return HttpResponse(status=200)


def handle_checkout_complete(session):
    """
    Fired when a user completes the Stripe checkout form and payment succeeds.
    Activates the account and stores the Stripe IDs.
    """
    stripe_customer_id = session.get('customer')
    stripe_subscription_id = session.get('subscription')

    if not stripe_customer_id or not stripe_subscription_id:
        logger.error(
            "checkout.session.completed missing customer or subscription ID")
        return

    try:
        account = Account.objects.get(stripe_customer_id=stripe_customer_id)
    except Account.DoesNotExist:
        logger.error(
            f"No account found for stripe_customer_id: {stripe_customer_id}")
        return

    # Idempotency guard — don't reprocess if already active
    if account.account_status == Account.Status.ACTIVE:
        return

    plan = get_plan_from_subscription(stripe_subscription_id)
    if plan:
        account.subscription_plan = plan

    account.stripe_subscription_id = stripe_subscription_id
    account.account_status = Account.Status.ACTIVE
    account.subscription_start_date = datetime.datetime.fromtimestamp(
        session.get('created'), tz=datetime.timezone.utc
    )  # Get timestamp directly from the Stripe session
    account.save()

    send_order_confirm_email(account)

    logger.info(
        f"Account {account.id} activated via checkout.session.completed")


def handle_invoice_paid(invoice):
    stripe_customer_id = invoice.get('customer')

    try:
        account = Account.objects.get(stripe_customer_id=stripe_customer_id)
    except Account.DoesNotExist:
        logger.error(
            f"No account found for stripe_customer_id: {stripe_customer_id}")
        return

    # Update period end from the invoice's line item period
    period_end = invoice.get('lines', {}).get('data', [{}])[
        0].get('period', {}).get('end')
    if period_end:
        account.current_period_end = datetime.datetime.fromtimestamp(
            period_end, tz=datetime.timezone.utc
        )

    if account.account_status != Account.Status.ACTIVE:
        account.account_status = Account.Status.ACTIVE

    account.save()


def handle_payment_failed(invoice):
    """
    Fired when a renewal payment fails (expired card, insufficient funds etc.)
    Moves account to grace period — user retains access temporarily.
    Send an email here prompting them to update their payment details.
    """
    stripe_customer_id = invoice.get('customer')

    try:
        account = Account.objects.get(stripe_customer_id=stripe_customer_id)
    except Account.DoesNotExist:
        logger.error(
            f"No account found for stripe_customer_id: {stripe_customer_id}")
        return

    account.account_status = Account.Status.GRACE
    account.save()
    logger.warning(
        f"Account {account.id} moved to grace via invoice.payment_failed")
    # TODO: send payment failed email via Brevo


def handle_subscription_deleted(subscription):
    """
    Fired when a subscription fully ends — either after cancel_at_period_end
    reaches the period end, or an immediate cancellation.
    Locks the account.
    """
    stripe_subscription_id = subscription.get('id')

    try:
        account = Account.objects.get(
            stripe_subscription_id=stripe_subscription_id)
    except Account.DoesNotExist:
        logger.error(
            f"No account found for stripe_subscription_id: {stripe_subscription_id}")  # noqa
        return

    account.account_status = Account.Status.LOCKED
    account.stripe_subscription_id = None
    account.save()
    logger.info(
        f"Account {account.id} locked via customer.subscription.deleted")
    # TODO: send access ended email via Brevo
