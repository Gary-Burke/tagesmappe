# business/views.py
from django.contrib.auth.decorators import login_required
from django.shortcuts import render, redirect
from django.contrib import messages
from django.urls import reverse_lazy
from django.utils.translation import gettext as _

from django.utils import timezone

from django.views.generic import ListView, UpdateView

from attendance.models import EmployeeLeaveYear

from .models import BusinessDetails
from .forms import BusinessDetailsForm, EmployeeLeaveAgreementForm
from profiles.models import UserProfile

from .utils import OwnerRequiredMixin, owner_required

# Create your views here.


@login_required
@owner_required
def business_dashboard(request):
    account = request.user.userprofile.account
    template = "business/business_dashboard.html"
    context = {
        "account": account,
        "show_sidebar": True,
    }
    return render(request, template, context)


@login_required
@owner_required
def business_details(request):
    """
    Lets owner set/update the business details
    Get instance of BusinessDetails to prepopulate the form with GET.
    Model: business/BusinessDetails
    Form: business/BusinessDetailsForm
    """

    account = request.user.userprofile.account
    business, _created = BusinessDetails.objects.get_or_create(account=account)
    """
    'get_or_create' always returns a tuple of two values,
    so you need two variables to unpack it, e.g.:
    business — the object itself, either fetched or newly created
    created — a boolean, True if it was just created, False if it existed
    In this view 'created' is never actually used, so the standard convention
    is to use an underscore instead, e.g.  'business, _'
    NOTE: renamed to '_created' here because '_' is now imported as the
    gettext translation function in this file — reusing '_' as a throwaway
    variable would shadow it and break translation calls below.
    """

    if request.method == "POST":
        business_form = BusinessDetailsForm(
            request.POST, instance=business)
        if business_form.is_valid():
            business_form.save()
            messages.success(request,
                             _("Ihre Daten wurden erfolgreich aktualisiert!"))
            return redirect("dashboard")
        else:
            messages.error(request, _("Es ist ein Fehler aufgetreten"))

    else:
        business_form = BusinessDetailsForm(instance=business)

    template = "business/business_details.html"
    context = {
        "business_form": business_form,
        "show_sidebar": True,
    }

    return render(request, template, context)


class LeaveAgreementsList(OwnerRequiredMixin, ListView):
    """
    Displays a list to the owner with an overview of all employee leave
    agreements - amount of leave per year allocated to each employee.
    Model: profiles/UserProfile
    """
    template_name = "business/leave_agreements.html"
    context_object_name = "leave_agreements_list"

    def get_queryset(self):
        qs = UserProfile.objects.filter(
            account=self.request.user.userprofile.account,
            is_active=True,
        )

        return qs.order_by("first_name", "last_name")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["show_sidebar"] = True
        return context


class EmployeeLeaveAgreementUpdate(OwnerRequiredMixin, UpdateView):
    """
    Allows owner to update amount of leave the employee is entitled to per year
    agreements - amount of leave per year allocated to each employee.
    Model: profiles/UserProfile
    Form: business/EmployeeLeaveAgreementForm
    """
    model = UserProfile
    form_class = EmployeeLeaveAgreementForm
    template_name = "business/employee_leave_agreement.html"
    success_url = reverse_lazy("leave_agreements")

    def get_queryset(self):
        return UserProfile.objects.filter(
            account=self.request.user.userprofile.account,
            is_active=True,
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["show_sidebar"] = True
        return context

    def form_valid(self, form):
        # Let super() save the UserProfile — self.object is set after this
        response = super().form_valid(form)
        profile = self.object

        first_year = timezone.localtime(profile.created_at).year

        # Only update EmployeeLeaveYear rows that already exist
        leave_years = EmployeeLeaveYear.objects.filter(user_profile=profile)

        # entitlement_days is employee agreement of annual amount of leave days
        # first_year means pro rata amount (not full year) or when user joined
        # Tagesmappe - amount of leave left at that time.
        for leave_year in leave_years:
            if leave_year.year == first_year:
                leave_year.entitlement_days = profile.initial_leave_days
            else:
                leave_year.entitlement_days = profile.annual_leave_days
            leave_year.save(update_fields=["entitlement_days"])

        messages.success(self.request, _("Die Daten wurden aktualisiert."))
        return response
