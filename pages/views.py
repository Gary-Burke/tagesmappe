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
    }
    return render(request, template, context)


def help(request):
    return render(request, "pages/help.html")
