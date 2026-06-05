from django.contrib.auth.decorators import login_required
from django.shortcuts import render, redirect
from django.contrib import messages

from .models import BusinessDetails, BankDetails
from .forms import BusinessDetailsEditForm, BankDetailsForm

# Create your views here.


@login_required
def business_details(request):
    """
    Get instance of BusinessDetails to prepopulate the form with GET.
    Update instance with POST
    """

    account = request.user.userprofile.account
    business, _ = BusinessDetails.objects.get_or_create(account=account)
    """
    'get_or_create' always returns a tuple of two values,
    so you need two variables to unpack it, e.g.:
    business — the object itself, either fetched or newly created
    created — a boolean, True if it was just created, False if it existed
    In this view 'created' is never actually used, so the standard convention
    is to use an underscore instead, e.g.  'business, _'
    """

    if request.method == "POST":
        business_form = BusinessDetailsEditForm(
            request.POST, instance=business)
        if business_form.is_valid():
            business_form.save()
            messages.success(request,
                             "Ihre Daten wurden erfolgreich aktualisiert!")
            return redirect("dashboard")
        else:
            messages.error(request, "Es ist ein Fehler aufgetreten")

    else:
        business_form = BusinessDetailsEditForm(instance=business)

    if not request.GET.get("path"):
        path = "business_details"
    else:
        path = request.GET.get("path")

    template = "business/business.html"
    context = {
        "business_form": business_form,
        "current_path": path,
    }

    return render(request, template, context)


@login_required
def bank_details(request):
    """
    Get instance of BusinessDetails to prepopulate the form with GET.
    Update instance with POST
    """

    account = request.user.userprofile.account
    bank, _ = BankDetails.objects.get_or_create(account=account)
    """
    'get_or_create' always returns a tuple of two values,
    so you need two variables to unpack it, e.g.:
    business — the object itself, either fetched or newly created
    created — a boolean, True if it was just created, False if it existed
    In this view 'created' is never actually used, so the standard convention
    is to use an underscore instead, e.g.  'business, _'
    """

    if request.method == "POST":
        bank_form = BankDetailsForm(
            request.POST, instance=bank)
        if bank_form.is_valid():
            bank_form.save()
            messages.success(request,
                             "Ihre Daten wurden erfolgreich aktualisiert!")
            return redirect("dashboard")
        else:
            messages.error(request, "Es ist ein Fehler aufgetreten")

    else:
        bank_form = BankDetailsForm(instance=bank)

    if not request.GET.get("path"):
        path = "bank_details"
    else:
        path = request.GET.get("path")

    template = "business/business.html"
    context = {
        "bank_form": bank_form,
        "current_path": path,
    }

    return render(request, template, context)
