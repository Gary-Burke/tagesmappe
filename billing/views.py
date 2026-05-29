import stripe
from django.http import JsonResponse
from django.shortcuts import render, redirect
from django.conf import settings
from django.views.decorators.csrf import csrf_exempt

client = stripe.StripeClient(settings.STRIPE_SECRET_KEY)

# Create your views here.


@csrf_exempt
def billing(request):

    if not request.user.is_authenticated:
        return redirect("account_signup")

    subscription_plan = request.GET.get("subscription_plan")
    print(subscription_plan)
    ALLOWED_PLANS = ("trial", "individual")

    if subscription_plan not in ALLOWED_PLANS:
        subscription_plan = "trial"

    if request.method == "POST":
        session = client.v1.checkout.sessions.create(
            params={
                'line_items': [{
                    'price_data': {
                        'currency': 'usd',
                        'product_data': {
                            'name': 'T-shirt',
                        },
                        'unit_amount': 2000,
                    },
                    'quantity': 1,
                }],
                'mode': 'payment',
                'ui_mode': 'embedded_page',
                'return_url':  request.build_absolute_uri("/billing/complete")+"?session_id={CHECKOUT_SESSION_ID}",  # noqa
            },
        )

        return JsonResponse({
            "clientSecret": session.client_secret
        })

    template = "billing/checkout.html"
    context = {
        "STRIPE_PUBLIC_KEY": settings.STRIPE_PUBLIC_KEY
    }
    return render(request, template, context)


def session_status(request):
    session = client.v1.checkout.sessions.retrieve(
        request.args.get('session_id'))

    return JsonResponse({
        "status": session.status,
        "customer_email": session.customer_details.email,
        "return_url": session.return_url,
    })


def complete(request):
    return render(request, "billing/complete.html")
