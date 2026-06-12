import stripe
import json
import logging
import datetime

from django.http import JsonResponse
from django.shortcuts import render, redirect
from django.conf import settings

from django.contrib import messages
from django.contrib.auth.decorators import login_required

from .models import SubscriptionPlan
from profiles.models import Account

logger = logging.getLogger(__name__)

client = stripe.StripeClient(settings.STRIPE_SECRET_KEY)

# Create your views here.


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


@login_required
def billing(request):
    """
    Create Checkout Session Stripe
    """

    if not request.user.is_authenticated:
        return redirect("account_signup")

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
            profile = request.user.userprofile
            customer = client.v1.customers.create(params={
                "email": request.user.email,
                "name": f"{profile.first_name} {profile.last_name}",
                "metadata": {"account_id": account.id}
            })
            account.stripe_customer_id = customer.id
            account.save()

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
            # success_url=Stripe-hosted Checkout / return_url=Embedded Checkout
            },
        )

        return JsonResponse({"clientSecret": session.client_secret})

    subscription_plan = request.GET.get("subscription_plan")

    # Get all plan_keys from model that are Active
    ALLOWED_PLANS = set(
        SubscriptionPlan.objects.filter(is_active=True)
        .values_list("plan_key", flat=True)
    )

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
        try:
            account = request.user.userprofile.account

            # Only update if not already active
            # Guards against double processing/booking
            if account.account_status != Account.Status.ACTIVE:

                # Verify this session belongs to the logged-in user's account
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
        except Exception as e:
            logger.error(
                f"Error updating account after checkout for user {request.user.id}: {e}")  # noqa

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
    """
    if request.method != "POST":
        return redirect("account_settings")

    account = request.user.userprofile.account

    # Guard: only active subscriptions can be cancelled
    if account.account_status != Account.Status.ACTIVE:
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

        # Store the period end date so we can show the user
        # when their access actually ends
        period_end = datetime.datetime.fromtimestamp(
            subscription.current_period_end, tz=datetime.timezone.utc
        )

        # Update account status immediately in our DB
        account.account_status = Account.Status.CANCELLED
        account.save()

        messages.success(
            request,
            f"Ihr Abonnement wurde gekündigt. "
            f"Sie haben bis zum {period_end.strftime('%d.%m.%Y')} "
            f"weiterhin Zugang zu Tagesmappe."
        )

    except stripe.StripeError as e:
        logger.error(
            f"Stripe error during cancellation for account {account.id}: {e}")
        messages.error(
            request,
            "Bei der Kündigung ist ein Fehler aufgetreten. "
            "Bitte versuchen Sie es erneut oder kontaktieren Sie den Support."
        )

    return redirect("account_settings")
