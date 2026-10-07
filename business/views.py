# business/views.py
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import render, redirect
from django.contrib import messages
from django.urls import reverse_lazy
from django.utils.translation import gettext as _
from django.utils import timezone

from django.views.generic import ListView, UpdateView

from profiles.models import UserProfile
from attendance.models import EmployeeLeaveYear
from billing.utils import sync_customer_tax_id

from django_ratelimit.decorators import ratelimit

from .export import build_export_zip
from .models import BusinessDetails
from .forms import BusinessDetailsForm, EmployeeLeaveAgreementForm
from .utils import OwnerRequiredMixin, owner_required

# Create your views here.


@login_required
@owner_required
def business_dashboard(request):
    account = request.user.userprofile.account
    template = "business/business_dashboard.html"
    context = {
        "account": account,
    }
    return render(request, template, context)


@login_required
@owner_required
def business_details(request):
    account = request.user.userprofile.account
    business, _created = BusinessDetails.objects.get_or_create(account=account)

    if request.method == "POST":
        business_form = BusinessDetailsForm(
            request.POST, instance=business)
        if business_form.is_valid():
            business_form.save()
            sync_customer_tax_id(account)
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
    }

    return render(request, template, context)


@login_required
@owner_required
@ratelimit(key='user', rate='10/h', method='GET', block=True)
def export_data(request):
    """Owner-only ZIP download (CSV + JSON) of all data of the account."""
    account = request.user.userprofile.account
    if not account:
        return redirect('onboarding')

    content = build_export_zip(account)
    response = HttpResponse(content, content_type="application/zip")
    response["Content-Disposition"] = (
        f'attachment; filename="tagesmappe-export-'
        f'{timezone.localdate():%Y-%m-%d}.zip"'
    )
    response["Cache-Control"] = "no-store"
    return response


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
