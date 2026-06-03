from django.contrib.auth.decorators import login_required
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib import messages

from .models import BusinessDetails
from .forms import BusinessDetailsEditForm

# Create your views here.


@login_required
def business_details(request):

    account = request.user.userprofile.account
    business, created = BusinessDetails.objects.get_or_create(account=account)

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

    template = "business/business.html"
    context = {
        "business_form": business_form,
    }

    return render(request, template, context)
