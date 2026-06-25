from django.contrib.auth.decorators import login_required
from django.shortcuts import render, redirect
from django.contrib import messages
from django.urls import reverse_lazy
from django.db.models import Prefetch
from django.utils import timezone

from django.views.generic import ListView, UpdateView

from attendance.utils import leave_days_in_period
from attendance.services import get_employee_leave_year_summary

from datetime import date

from attendance.models import Leave, EmployeeLeaveYear

from .models import BusinessDetails
from .forms import BusinessDetailsForm, EmployeeLeaveAgreementForm
from profiles.models import UserProfile

from .utils import OwnerRequiredMixin, owner_required

# Create your views here.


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
        business_form = BusinessDetailsForm(
            request.POST, instance=business)
        if business_form.is_valid():
            business_form.save()
            messages.success(request,
                             "Ihre Daten wurden erfolgreich aktualisiert!")
            return redirect("dashboard")
        else:
            messages.error(request, "Es ist ein Fehler aufgetreten")

    else:
        business_form = BusinessDetailsForm(instance=business)

    template = "business/business.html"
    context = {
        "business_form": business_form,
        "path": "business_details",
    }

    return render(request, template, context)


class EmployeeOverviewList(OwnerRequiredMixin, ListView):
    """
    Displays a list to the owner with an overview of all employee leave.
    Also calculates and siaplys the remaining days of leave per employee.
    Year navigation available in the template to the user.
    Model: attendance/Leave
    Model: profiles/UserProfile
    """
    template_name = "business/business.html"
    context_object_name = "employee_overview"

    def get_selected_year(self):
        this_year = date.today().year

        try:
            year_selected = int(self.request.GET.get("year", this_year))
            if year_selected > this_year + 1:
                year_selected = this_year + 1
            return year_selected
        except ValueError:
            return this_year

    def get_year_range(self):
        year = self.get_selected_year()
        return date(year, 1, 1), date(year, 12, 31)

    def get_queryset(self):
        year_start, year_end = self.get_year_range()

        leave_qs = Leave.objects.filter(
            category__in=[
                Leave.Category.ANNUAL,
                Leave.Category.SPECIAL,
                Leave.Category.SICK,
            ],
            status__in=[
                Leave.Status.APPROVED,
                Leave.Status.COMPLETED,
            ],
            date_start__lte=year_end,
            date_end__gte=year_start,
        )

        return (
            UserProfile.objects
            .filter(account=self.request.user.userprofile.account)
            .prefetch_related(
                Prefetch(
                    "leaves",
                    queryset=leave_qs,
                    to_attr="selected_year_leaves",
                )
            )
            .order_by("first_name", "last_name")
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        this_year = date.today().year
        year = self.get_selected_year()
        year_start, year_end = self.get_year_range()

        for employee in context["employee_overview"]:
            employee.annual_leave_taken = 0
            employee.special_leave_taken = 0
            employee.sick_leave_taken = 0
            employee.leave_year_summary = get_employee_leave_year_summary(
                employee, year)

            for leave in employee.selected_year_leaves:
                days = leave_days_in_period(leave, year_start, year_end)

                if leave.category == Leave.Category.ANNUAL:
                    employee.annual_leave_taken += days
                elif leave.category == Leave.Category.SPECIAL:
                    employee.special_leave_taken += days
                elif leave.category == Leave.Category.SICK:
                    employee.sick_leave_taken += days

        context["path"] = "employee_overview"
        context["this_year"] = this_year
        context["year"] = year
        context["prev_year"] = year - 1
        context["next_year"] = year + 1

        return context


class LeaveAgreementsList(OwnerRequiredMixin, ListView):
    """
    Displays a list to the owner with an overview of all employee leave
    agreements - amount of leave per year allocated to each employee.
    Model: profiles/UserProfile
    """
    template_name = "business/business.html"
    context_object_name = "leave_agreements_list"

    def get_queryset(self):
        qs = UserProfile.objects.filter(
            account=self.request.user.userprofile.account,
            is_active=True,
        )

        return qs.order_by("first_name", "last_name")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        context["path"] = "leave_agreements"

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

        messages.success(self.request, "Die Daten wurden aktualisiert.")
        return response
