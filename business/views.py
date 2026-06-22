from django.contrib.auth.decorators import login_required
from django.shortcuts import render, redirect
from django.contrib import messages
from functools import wraps
from attendance.utils import leave_days_in_period

from django.contrib.auth.mixins import LoginRequiredMixin
from django.views.generic.list import ListView

from datetime import date
from django.db.models import Prefetch

from attendance.models import Leave

from .models import BusinessDetails
from .forms import BusinessDetailsForm
from profiles.models import UserProfile

# Create your views here.


# Decorator to check owner status of user
def owner_required(view_func):
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        profile = request.user.userprofile

        if profile.role != UserProfile.Role.OWNER:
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


class EmployeeOverview(LoginRequiredMixin, ListView):
    template_name = "business/business.html"
    context_object_name = "employee_overview"

    def get(self, request, *args, **kwargs):
        if request.user.userprofile.role != UserProfile.Role.OWNER:
            messages.error(
                request,
                "These rights are only reserved for Admins!")
            return redirect('dashboard')
        return super().get(request, *args, **kwargs)

    def get_selected_year(self):
        this_year = date.today().year

        try:
            return int(self.request.GET.get("year", this_year))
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
            .order_by("last_name", "first_name")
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
