# pages/views.py
from django.shortcuts import render, redirect
from django.contrib.auth.decorators import login_required
from django.conf import settings

from business.export import SCHEMA_VERSION, get_schema
from .structured_data import home_structured_data

# Create your views here.


def index(request):
    if request.user.is_authenticated:
        return redirect("dashboard")
    else:
        context = {
            "structured_data": home_structured_data(),
        }
        return render(request, "pages/index.html", context)


@login_required
def dashboard(request):
    account = request.user.userprofile.account
    template = "pages/dashboard.html"
    context = {
        "account": account,
    }
    return render(request, template, context)


def help(request):
    template = "pages/help.html"
    context = {
        "locked_period_days": settings.LOCKED_PERIOD_DAYS,
        "trial_days": settings.TRIAL_DAYS,
        "trial_max_seats": settings.TRIAL_MAX_SEATS,
    }
    return render(request, template, context)


def privacy_policy(request):
    return render(request, "pages/privacy_policy.html")


def agb(request):
    return render(request, "pages/agb.html")


def service_description(request):
    return render(request, "pages/service_description.html")


def privacy_supplement(request):
    return render(request, "pages/privacy_supplement.html")


def impressum(request):
    return render(request, "pages/impressum.html")


def avv(request):
    return render(request, "pages/avv.html")


def data_schema(request):
    context = {
        "schema": get_schema(),
        "schema_version": SCHEMA_VERSION,
    }
    return render(request, "pages/data_schema.html", context)
