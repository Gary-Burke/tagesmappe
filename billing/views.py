# billing/views.py
import stripe
import json
import logging
import datetime

from django.http import JsonResponse
from django.shortcuts import render, redirect
from django.conf import settings
from django.db import transaction

from django.contrib import messages
from django.contrib.auth.decorators import login_required

from .models import SubscriptionPlan
from profiles.models import Account

from .utils import get_plan_from_subscription, send_order_confirm_email


logger = logging.getLogger(__name__)

client = stripe.StripeClient(settings.STRIPE_SECRET_KEY)

# Create your views here.


@login_required
def billing(request):
    """
    Create Checkout Session Stripe
    """

    if request.method == "POST":
        try:
            data = json.loads(request.body)
        except json.JSONDecodeError:
            return JsonResponse({"error": "Invalid JSON"}, status=400)

        price_id = data.get("price_id")

        if not price_id:
            return JsonResponse({"error": "Missing price_id"}, status=400)

        # Validate the price_id is actually one of ours
        valid_price_ids = set(
            SubscriptionPlan.objects.filter(is_active=True)
            .values_list("stripe_price_id", flat=True)
        )

        if price_id not in valid_price_ids:
            return JsonResponse({"error": "Invalid plan"}, status=400)

        account = request.user.userprofile.account

        # Create Stripe Customer once per account
        if not account.stripe_customer_id:
            # Lock the row so two concurrent checkout attempts (double
            # click, two open tabs) can't each create a separate Stripe
            # customer and race to save their own ID onto the account.
            # This briefly holds the row lock across one Stripe API call,
            # but it only happens once per account (the very first time
            # they check out), so the trade-off is worth the safety here.
            with transaction.atomic():
                account = Account.objects.select_for_update().get(
                    pk=account.pk)

                if not account.stripe_customer_id:
                    profile = request.user.userprofile
                    business_details = getattr(
                        account, 'business_details', None)

                    customer_params = {
                        "email": request.user.email,
                        "name": f"{profile.first_name} {profile.last_name}",
                        "metadata": {
                            "account_id": account.id,
                            "business_name": business_details.name if business_details else "",  # noqa
                        }
                    }

                    # Add structured address if business details exist
                    if business_details:
                        customer_params["address"] = {
                            "line1": f"{business_details.street_address} {business_details.house_number or ''}".strip(),  # noqa
                            "postal_code": business_details.postal_code or "",
                            "city": business_details.city or "",
                            "state": business_details.state or "",
                            "country": str(business_details.country) if business_details.country else "DE",  # noqa
                        }
                        # Business name goes on the customer as shipping name
                        customer_params["shipping"] = {
                            "name": business_details.name or f"{profile.first_name} {profile.last_name}",  # noqa
                            "address": customer_params["address"],
                        }

                    try:
                        customer = client.v1.customers.create(
                            params=customer_params)
                    except stripe.StripeError as e:
                        logger.error(
                            f"Stripe customer creation failed for account {account.id}: {e}")  # noqa
                        return JsonResponse(
                            {"error": "Payment provider error. Please try again."},  # noqa
                            status=502,
                        )

                    account.stripe_customer_id = customer.id
                    account.save()

        try:
            session = client.v1.checkout.sessions.create(params={
                'customer': account.stripe_customer_id,
                'client_reference_id': str(account.id),
                'mode': 'subscription',
                'line_items': [{
                    'price': price_id,
                    'quantity': 1
                }],
                'ui_mode': 'embedded_page',
                'return_url':  request.build_absolute_uri("/billing/complete/") + "?session_id={CHECKOUT_SESSION_ID}",  # noqa
                # return_url needed for Stripe Embedded Checkout
                },
            )
        except stripe.StripeError as e:
            logger.error(
                f"Stripe checkout session creation failed for account {account.id}: {e}")  # noqa
            return JsonResponse(
                {"error": "Payment provider error. Please try again."},
                status=502,
            )

        return JsonResponse({"clientSecret": session.client_secret})

    subscription_plan = request.GET.get("subscription_plan")

    # Get all plan_keys from model that are Active
    ALLOWED_PLANS = set(
        SubscriptionPlan.objects.filter(is_active=True).values_list(
            "plan_key", flat=True))

    if subscription_plan not in ALLOWED_PLANS:
        return redirect("pricing")

    plan = SubscriptionPlan.objects.filter(
        plan_key=subscription_plan, is_active=True).first()

    if not plan:
        return redirect("pricing")

    template = "billing/checkout.html"
    context = {
        "STRIPE_PUBLIC_KEY": settings.STRIPE_PUBLIC_KEY,
        "price_id": plan.stripe_price_id,
    }
    return render(request, template, context)


@login_required
def complete(request):
    session_id = request.GET.get('session_id')

    if not session_id:
        return redirect('pricing')

    try:
        session = client.v1.checkout.sessions.retrieve(session_id)
    except stripe.StripeError:
        return redirect('pricing')

    if session.status == 'complete':
        should_send_email = False
        account = request.user.userprofile.account

        try:
            with transaction.atomic():
                # Same row lock as handle_checkout_complete() in
                # webhooks.py — whichever of the two gets there first
                # wins, the other sees ACTIVE and skips, so we never
                # double-activate the account or double-send the email.
                account = Account.objects.select_for_update().get(
                    pk=account.pk)

                # Only update if not already active
                # Guards against double processing/booking
                if account.account_status != Account.Status.ACTIVE:

                    # Verify this session belongs to the current user's account
                    if session.client_reference_id != str(account.id):
                        logger.warning(
                            f"Session/account mismatch: user {request.user.id}'s account "  # noqa
                            f"is {account.id}, but session client_reference_id is "  # noqa
                            f"{session.client_reference_id}"
                        )
                        return redirect('pricing')

                    account.stripe_customer_id = session.customer
                    account.stripe_subscription_id = session.subscription
                    account.account_status = Account.Status.ACTIVE
                    account.subscription_start_date = datetime.datetime.fromtimestamp(  # noqa
                        session.created, tz=datetime.timezone.utc
                    )  # Get timestamp directly from the Stripe session

                    plan = get_plan_from_subscription(session.subscription)
                    if plan:
                        account.subscription_plan = plan

                    account.save()
                    should_send_email = True

        except Exception as e:
            logger.error(
                f"Error updating account after checkout for user {request.user.id}: {e}")  # noqa

        if should_send_email:
            try:
                send_order_confirm_email(account)
            except Exception as e:
                logger.error(
                    f"Failed to send confirmation email for account {account.id}: {e}",  # noqa
                    exc_info=True,
                )

    template = "billing/complete.html"
    context = {
        "status": session.status,
        "customer_email": session.customer_details.email if session.customer_details else None,  # noqa
    }
    return render(request, template, context)


@login_required
def cancel_subscription(request):
    """
    Cancels the user's subscription at period end.
    User retains access until the current billing period expires.

    Allowed from ACTIVE or GRACE: in both cases Stripe still has a live
    subscription that can be told to stop renewing. GRACE only means the
    last payment attempt failed — it doesn't mean there's nothing left to
    cancel, so blocking it there just traps the customer.
    """
    if request.method != "POST":
        return redirect("account_settings")

    account = request.user.userprofile.account

    with transaction.atomic():
        # Locks the row against a concurrent customer.subscription.updated
        # webhook (or a second click) touching the same account.
        account = Account.objects.select_for_update().get(pk=account.pk)

        # Guard: only accounts with a subscription still running on
        # Stripe's side can be cancelled
        if account.account_status not in (
            Account.Status.ACTIVE, Account.Status.GRACE
        ):
            messages.error(request, "Kein aktives Abonnement gefunden.")
            return redirect("account_settings")

        if not account.stripe_subscription_id:
            messages.error(request, "Kein Stripe-Abonnement verknüpft.")
            return redirect("account_settings")

        try:
            # Tell Stripe to cancel at period end — not immediately
            subscription = client.v1.subscriptions.update(
                account.stripe_subscription_id,
                params={"cancel_at_period_end": True}
            )

            # current_period_end no longer lives on the subscription
            # itself (removed in the Basil API version) — it's on the
            # subscription item now.
            period_end_ts = subscription.items.data[0].current_period_end
            period_end = datetime.datetime.fromtimestamp(
                period_end_ts, tz=datetime.timezone.utc
            )

            # Update account status immediately in our DB
            account.account_status = Account.Status.CANCELLED
            account.current_period_end = period_end
            account.save()

            messages.success(
                request,
                f"Ihr Abonnement wurde gekündigt. "
                f"Sie haben bis zum {period_end.strftime('%d.%m.%Y')} "
                f"weiterhin Zugang zu Tagesmappe."
            )

        except stripe.StripeError as e:
            logger.error(
                f"Stripe error during cancellation for account {account.id}: {e}")  # noqa
            messages.error(
                request,
                "Bei der Kündigung ist ein Fehler aufgetreten. "
                "Bitte versuchen Sie es erneut oder kontaktieren "
                "Sie den Support."
            )
        except (AttributeError, IndexError):
            # Cancellation succeeded on Stripe's side even if we couldn't
            # read back the period end — don't leave the account stuck
            # in ACTIVE, and don't block the user's cancellation on a
            # display-only field.
            logger.error(
                f"Could not read current_period_end from subscription "
                f"{account.stripe_subscription_id} after cancellation")
            account.account_status = Account.Status.CANCELLED
            account.save()
            messages.success(request, "Ihr Abonnement wurde gekündigt.")

    return redirect("account_settings")
