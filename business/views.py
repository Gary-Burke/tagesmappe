from django.contrib.auth.decorators import login_required
from django.shortcuts import render, redirect
from django.contrib import messages

from .models import BusinessDetails
from .forms import BusinessDetailsEditForm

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
            return redirect("index")
        else:
            messages.error(request, "Es ist ein Fehler aufgetreten")

    else:
        business_form = BusinessDetailsEditForm(instance=business)

    template = "business/business_details.html"
    context = {
        "business_form": business_form,
    }

    return render(request, template, context)


@login_required
def bank_details(request):
    template = "business/bank_details.html"
    return render(request, template)
