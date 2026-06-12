from django.contrib.auth.decorators import login_required
from django.shortcuts import render, redirect
from django.contrib import messages
from functools import wraps


from .models import BusinessDetails
from .forms import BusinessDetailsEditForm

# Create your views here.


# Decorator to check owner status of user
def owner_required(view_func):
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        profile = request.user.userprofile

        if profile.role != "owner":
            return redirect('dashboard')
        return view_func(request, *args, **kwargs)
    return wrapper


@login_required
@owner_required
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
