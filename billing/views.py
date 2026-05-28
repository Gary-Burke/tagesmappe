from django.shortcuts import render, redirect

# Create your views here.


def subscription_plan(request):

    template = "billing/subscription_plan.html"
    print(request.GET)

    if not request.user.is_authenticated:
        return redirect("account_signup")

    return render(request, template)
