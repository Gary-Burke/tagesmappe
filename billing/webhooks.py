# billing/webhooks.py
import stripe
import logging
import datetime
from django.utils import timezone

from django.http import HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.conf import settings
from django.views.decorators.http import require_POST
from django.db import transaction

from .models import SubscriptionPlan
from .utils import (
    get_plan_from_subscription,
    send_order_confirm_email,
    send_payment_failed_email,
    send_subscription_updated_email,
    send_access_ended_email,
    send_subscription_reactivated_email,
    send_subscription_cancelled_email,
    is_eu_address,
    reject_non_eu_checkout,
    remove_unverified_vat_id,
    subscription_has_ended,
)

from profiles.models import Account
from profiles.services import reset_admins

logger = logging.getLogger(__name__)


@csrf_exempt
@require_POST
def stripe_webhook(request):
    payload = request.body
    sig_header = request.META.get('HTTP_STRIPE_SIGNATURE')

    # With an empty secret, construct_event() accepts an event signed
    # with an empty key, so anyone could forge one. 500: Stripe retries
    # once the secret is set.
    if not settings.STRIPE_WH_SECRET:
        logger.error("STRIPE_WH_SECRET is not set; Stripe webhook rejected")
        return HttpResponse(status=500)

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

    # Only present on *.updated events — tells us which fields changed
    previous_attributes = getattr(event['data'], 'previous_attributes', {})

    try:
        if event_type == 'checkout.session.completed':
            handle_checkout_complete(data)
        elif event_type == 'invoice.paid':
            handle_invoice_paid(data)
        elif event_type == 'invoice.payment_failed':
            handle_payment_failed(data)
        elif event_type == 'customer.subscription.updated':
            handle_subscription_updated(data, previous_attributes)
        elif event_type == 'customer.subscription.deleted':
            handle_subscription_deleted(data)
        elif event_type == 'customer.tax_id.updated':
            handle_tax_id_updated(data)
    except Exception as e:
        logger.error(f"Unhandled exception in webhook handler for {event_type}: {e}", exc_info=True)  # noqa
        # Return 500 so Stripe retries. The handlers below are written to
        # be safe to re-run (select_for_update + idempotency checks), so a
        # retry after a transient error (DB blip, network hiccup) is the
        # correct behaviour instead of silently dropping the event.
        return HttpResponse(status=500)

    return HttpResponse(status=200)


def handle_checkout_complete(session):
    """
    Fired when a user completes the Stripe checkout form and payment succeeds.
    Activates the account and stores the Stripe IDs.
    """
    stripe_customer_id = session.customer
    stripe_subscription_id = session.subscription

    if not stripe_customer_id or not stripe_subscription_id:
        logger.error(
            "checkout.session.completed missing customer or subscription ID")
        return

    with transaction.atomic():
        try:
            # select_for_update() locks this account row for the rest of
            # the transaction. If views.complete() is processing the same
            # checkout at (almost) the same time via the return_url, it
            # will block here until we commit, then see ACTIVE and skip —
            # closing the race that could otherwise send two confirmation
            # emails or double-activate the account.
            account = Account.objects.select_for_update().get(
                stripe_customer_id=stripe_customer_id)
        except Account.DoesNotExist:
            logger.error(
                f"No account found for stripe_customer_id: {stripe_customer_id}")  # noqa
            return

        # Idempotency guard — only TRIAL and LOCKED accounts can check out
        # (see billing()). ACTIVE with this subscription: views.complete()
        # or an earlier delivery of this event got here first. LOCKED is
        # not skipped, it may be subscribing again; a retried non-EU
        # rejection is a no-op in reject_non_eu_checkout().
        if account.account_status not in (
            Account.Status.TRIAL, Account.Status.LOCKED,
        ):
            if account.stripe_subscription_id != stripe_subscription_id:
                # E.g. a second Checkout tab was paid as well. Stripe
                # bills this subscription, but the account doesn't
                # track it.
                logger.error(
                    f"Checkout started subscription {stripe_subscription_id}"
                    f" for account {account.id}, which already has "
                    f"{account.stripe_subscription_id} "
                    f"({account.account_status}); cancel and refund the "
                    f"new subscription in Stripe"
                )
            return

        if not is_eu_address(session):
            logger.warning(
                f"Rejected non-EU checkout for account {account.id}"
            )
            account.account_status = Account.Status.LOCKED
            account.locked_at = timezone.now()
            account.save()
            # Under the row lock, same reasoning as views.complete().
            reject_non_eu_checkout(session, account)
            return
        elif subscription_has_ended(stripe_subscription_id):
            # A late retry of this event after the subscription ended
            logger.warning(
                f"Checkout for account {account.id} not activated: "
                f"subscription {stripe_subscription_id} has ended"
            )
            return
        else:
            plan = get_plan_from_subscription(stripe_subscription_id)
            if plan:
                account.subscription_plan = plan
            else:
                logger.warning(
                    f"Could not resolve plan for subscription {stripe_subscription_id}"  # noqa
                    f" on account {account.id}"
                )

            account.stripe_subscription_id = stripe_subscription_id
            account.account_status = Account.Status.ACTIVE
            account.locked_at = None  # reactivated: no longer locked
            account.subscription_start_date = datetime.datetime.fromtimestamp(
                session.created, tz=datetime.timezone.utc
            )  # Get timestamp directly from the Stripe session
            account.save()

    logger.info(
        f"Account {account.id} activated via checkout.session.completed")

    try:
        send_order_confirm_email(account)
    except Exception as e:
        logger.error(
            f"Failed to send confirmation email for account {account.id}: {e}",
            exc_info=True
        )


def handle_invoice_paid(invoice):
    stripe_customer_id = invoice.customer

    with transaction.atomic():
        try:
            account = Account.objects.select_for_update().get(
                stripe_customer_id=stripe_customer_id)
        except Account.DoesNotExist:
            logger.error(
                f"No account found for stripe_customer_id: {stripe_customer_id}")  # noqa
            return

        # Update period end from the invoice's line item period
        try:
            period_end = invoice.lines.data[0].period.end
        except (AttributeError, IndexError):
            period_end = None

        if period_end:
            account.current_period_end = datetime.datetime.fromtimestamp(
                period_end, tz=datetime.timezone.utc
            )

        if account.account_status == Account.Status.GRACE:
            account.account_status = Account.Status.ACTIVE

        # invoice.paid for the very first invoice can arrive before
        # checkout.session.completed has been processed (Stripe doesn't
        # guarantee delivery order), so stripe_subscription_id may still
        # be empty here — skip the plan lookup rather than call the API
        # with None.
        if account.stripe_subscription_id:
            plan = get_plan_from_subscription(account.stripe_subscription_id)
            if plan:
                account.subscription_plan = plan

        account.save()

    logger.info(
        f"Account {account.id} renewed via invoice.paid — "
        f"period ends {account.current_period_end}"
    )


def handle_payment_failed(invoice):
    """
    Fired when a renewal payment fails (expired card, insufficient funds etc.)
    Moves account to grace period — user retains access temporarily.
    Send an email here prompting them to update their payment details.
    """
    stripe_customer_id = invoice.customer

    with transaction.atomic():
        try:
            account = Account.objects.select_for_update().get(
                stripe_customer_id=stripe_customer_id)
        except Account.DoesNotExist:
            logger.error(
                f"No account found for stripe_customer_id: {stripe_customer_id}")  # noqa
            return

        # Only a running, paid-up subscription moves to grace. GRACE: a
        # retry failed again, already handled. CANCELLED: the owner has
        # cancelled and got the cancellation email; moving to GRACE would
        # forget that, and a later successful retry would then show the
        # account as ACTIVE although Stripe still ends the subscription.
        # LOCKED/TRIAL: grace would unlock full access.
        if account.account_status != Account.Status.ACTIVE:
            logger.info(
                f"invoice.payment_failed ignored for account {account.id} "
                f"with status {account.account_status}")
            return

        account.account_status = Account.Status.GRACE
        account.save()

    logger.warning(
        f"Account {account.id} moved to grace via invoice.payment_failed")

    try:
        send_payment_failed_email(account)
    except Exception as e:
        logger.error(
            f"Failed to send payment failed email for account {account.id}: {e}",  # noqa
            exc_info=True
        )


def handle_subscription_updated(subscription, previous_attributes):
    """
    Fired on any change to a subscription: plan upgrade/downgrade,
    cancel_at_period_end being toggled on (cancel) or off (resume) —
    including changes made directly from the Stripe Dashboard rather
    than through our own views — pauses, etc.

    previous_attributes contains only the fields that changed, so we can
    tell *what kind* of update this was instead of reacting to every
    single one.
    """
    stripe_subscription_id = subscription.id

    should_send_plan_updated_email = False
    should_send_cancelled_email = False
    should_send_reactivated_email = False

    with transaction.atomic():
        try:
            account = Account.objects.select_for_update().get(
                stripe_subscription_id=stripe_subscription_id)
        except Account.DoesNotExist:
            logger.error(
                f"No account found for stripe_subscription_id: {stripe_subscription_id}")  # noqa
            return

        # --- Plan change (upgrade/downgrade) ---
        try:
            price_id = subscription.items.data[0].price.id
        except (AttributeError, IndexError):
            price_id = None

        if price_id and (
            not account.subscription_plan
            or account.subscription_plan.stripe_price_id != price_id
        ):
            plan = SubscriptionPlan.objects.filter(
                stripe_price_id=price_id).first()

            # Change account plan
            if plan:
                # Fewer admin places (a downgrade): every admin goes back
                # to staff, the owner can promote again within the new
                # limit. Done here rather than in change_plan so a change
                # made in the Stripe Dashboard is covered too.
                if plan.max_admins < account.max_admins:
                    reset = reset_admins(account)
                    logger.info(
                        f"Reset {reset} admin(s) to staff on account "
                        f"{account.id} after plan change")
                account.subscription_plan = plan
                should_send_plan_updated_email = True
            else:
                logger.warning(
                    f"Could not resolve plan for price {price_id} "
                    f"on account {account.id}"
                )

        # --- Cancellation toggled (e.g. from the Stripe Dashboard) ---
        if 'cancel_at_period_end' in previous_attributes:

            # Cancel the account — guarded so a retried/duplicate webhook
            # delivery for the same event can't send the email twice.
            if (
                subscription.cancel_at_period_end
                and account.account_status != Account.Status.CANCELLED
            ):
                account.account_status = Account.Status.CANCELLED
                should_send_cancelled_email = True

            # Reactivate account
            elif (
                not subscription.cancel_at_period_end
                and account.account_status == Account.Status.CANCELLED
            ):
                account.account_status = Account.Status.ACTIVE

                if not should_send_plan_updated_email:
                    should_send_reactivated_email = True

        # --- Keep the next billing date current ---
        try:
            period_end = subscription.items.data[0].current_period_end
            account.current_period_end = datetime.datetime.fromtimestamp(
                period_end, tz=datetime.timezone.utc
            )
        except (AttributeError, IndexError):
            pass

        account.save()

    logger.info(
        f"Account {account.id} updated via customer.subscription.updated")

    if should_send_cancelled_email:
        try:
            send_subscription_cancelled_email(account)
        except Exception as e:
            logger.error(
                f"Failed to send subscription cancelled email for account {account.id}: {e}",  # noqa
                exc_info=True
            )

    if should_send_plan_updated_email and not should_send_reactivated_email:
        try:
            send_subscription_updated_email(account)
        except Exception as e:
            logger.error(
                f"Failed to send subscription updated email for account {account.id}: {e}",  # noqa
                exc_info=True
            )

    if should_send_reactivated_email:
        try:
            send_subscription_reactivated_email(account)
        except Exception as e:
            logger.error(
                f"Failed to send subscription reactivated email for account {account.id}: {e}",  # noqa
                exc_info=True
            )


def handle_subscription_deleted(subscription):
    """
    Fired when a subscription fully ends — either after cancel_at_period_end
    reaches the period end, or an immediate cancellation.
    Locks the account.
    """
    stripe_subscription_id = subscription.id

    with transaction.atomic():
        try:
            account = Account.objects.select_for_update().get(
                stripe_subscription_id=stripe_subscription_id)
        except Account.DoesNotExist:
            logger.error(
                f"No account found for stripe_subscription_id: {stripe_subscription_id}")  # noqa
            return

        # Without a plan there are no admin places; a new subscription
        # starts with staff only.
        reset_admins(account)

        account.account_status = Account.Status.LOCKED
        account.stripe_subscription_id = None
        account.subscription_plan = None
        account.current_period_end = None
        account.locked_at = timezone.now()
        account.save()

    logger.info(
        f"Account {account.id} locked via customer.subscription.deleted")

    try:
        send_access_ended_email(account)
    except Exception as e:
        logger.error(
            f"Failed to send access ended email for account {account.id}: {e}",
            exc_info=True
        )


def handle_tax_id_updated(tax_id):
    """
    Fired when Stripe finishes the asynchronous VIES check on a tax ID.
    Stripe Tax applies reverse charge whenever an EU VAT ID is present,
    whatever its verification status, so an ID that VIES rejects is
    removed here: from the next invoice on, the customer pays VAT
    (German VAT, or local VAT via OSS) instead of being reverse charged.
    """
    verification = getattr(tax_id, "verification", None)
    if (
        tax_id.type == "eu_vat"
        and verification
        and verification.status == "unverified"
    ):
        remove_unverified_vat_id(tax_id)
