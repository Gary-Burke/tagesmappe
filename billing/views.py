import stripe
from django.shortcuts import render, redirect
from django.conf import settings

stripe.api_key = settings.STRIPE_SECRET_KEY

# Create your views here.


def checkout(request):

    template = "billing/checkout.html"

    if not request.user.is_authenticated:
        return redirect("account_signup")

    subscription_plan = request.GET.get("subscription_plan")
    ALLOWED_PLANS = ("trial", "individual")

    if subscription_plan not in ALLOWED_PLANS:
        print("Nope")
        return

    return render(request, template)
