import stripe
import json

from django.http import JsonResponse
from django.shortcuts import render, redirect, get_object_or_404
from django.conf import settings
from django.views.decorators.csrf import csrf_exempt

from .models import SubscriptionPlan
from profiles.models import Account

client = stripe.StripeClient(settings.STRIPE_SECRET_KEY)

# Create your views here.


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

        session = client.v1.checkout.sessions.create(params={
            'mode': 'subscription',
            'line_items': [{
                'price': price_id,
                'quantity': 1
            }],

            'ui_mode': 'embedded_page',
            'return_url':  request.build_absolute_uri("/billing/complete/")+"?session_id={CHECKOUT_SESSION_ID}",  # noqa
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
                account.save()
        except Exception as e:
            print(f"Error updating account after checkout: {e}")

    template = "billing/complete.html"
    context = {
        "status": session.status,
        "customer_email": session.customer_details.email if session.customer_details else None,  # noqa
    }
    return render(request, template, context)
