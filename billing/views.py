import stripe
import json
import logging
import datetime

from django.http import JsonResponse
from django.shortcuts import render, redirect, get_object_or_404
from django.conf import settings
from django.views.decorators.csrf import csrf_exempt

from django.contrib import messages
from django.contrib.auth.decorators import login_required

from .models import SubscriptionPlan
from profiles.models import Account

logger = logging.getLogger(__name__)

client = stripe.StripeClient(settings.STRIPE_SECRET_KEY)

# Create your views here.

# billing/views.py


def get_plan_from_subscription(stripe_subscription_id):
    subscription = client.v1.subscriptions.retrieve(stripe_subscription_id)
    price_id = subscription['items']['data'][0]['price']['id']
    return SubscriptionPlan.objects.filter(stripe_price_id=price_id).first()


@csrf_exempt
def billing(request):
    """
    Create Checkout Session Stripe
    """

    if not request.user.is_authenticated:
        return redirect("account_signup")

    if request.method == "POST":
        data = json.loads(request.body)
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

    try:
        plan = get_object_or_404(SubscriptionPlan, plan_key=subscription_plan)
    except SubscriptionPlan.DoesNotExist:
        return redirect("pricing")

    template = "billing/checkout.html"
    context = {
        "STRIPE_PUBLIC_KEY": settings.STRIPE_PUBLIC_KEY,
        "price_id": plan.stripe_price_id,
    }
    return render(request, template, context)


def session_status(request):
    session = client.v1.checkout.sessions.retrieve(
        request.GET.get('session_id'))

    print("session.customer_details.email:", session.customer_details.email)

    return JsonResponse({
        "status": session.status,
        "customer_email": session.customer_details.email,
        "return_url": session.return_url,
    })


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
            print(f"Error updating account after checkout: {e}")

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
        import datetime
        period_end = datetime.datetime.fromtimestamp(
            subscription.current_period_end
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
