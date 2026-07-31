# pages/views.py
from django.shortcuts import render, redirect
from django.contrib.auth.decorators import login_required

# Create your views here.


def index(request):
    if request.user.is_authenticated:
        return redirect("dashboard")
    else:
        return render(request, "pages/index.html")


@login_required
def dashboard(request):
    account = request.user.userprofile.account
    template = "pages/dashboard.html"
    context = {
        "account": account,
        "show_sidebar": True,
    }
    return render(request, template, context)


def help(request):
    template = "pages/help.html"
    context = {
        "show_sidebar": True,
    }
    return render(request, template, context)


def privacy_policy(request):
    return render(request, "pages/privacy_policy.html")


def agb(request):
    return render(request, "pages/agb.html")


def impressum(request):
    return render(request, "pages/impressum.html")


def avv(request):
    return render(request, "pages/avv.html")
