# business/views.py
from django.http import HttpResponse
from django.shortcuts import render, redirect
from django.contrib import messages
from django.urls import reverse_lazy
from django.utils.translation import gettext as _
from django.utils import timezone

from django.views.generic import ListView, UpdateView

from profiles.models import UserProfile
from attendance.services import apply_leave_agreement_change
from billing.utils import sync_customer_tax_id

from django_ratelimit.decorators import ratelimit

from .export import build_export_zip
from .models import BusinessDetails
from .forms import BusinessDetailsForm, EmployeeLeaveAgreementForm
from .utils import TeamAdminRequiredMixin, owner_required

# Create your views here.


@owner_required
def business_dashboard(request):
    account = request.user.userprofile.account
    template = "business/business_dashboard.html"
    context = {
        "account": account,
    }
    return render(request, template, context)


@owner_required
def business_details(request):
    account = request.user.userprofile.account
    if not account:
        # e.g. a superuser: nothing to attach the business details to.
        return redirect('onboarding')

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


@owner_required
# HEAD runs the view too (the ZIP is built, only the body is dropped),
# so it counts towards the limit as well.
@ratelimit(key='user', rate='10/h', method=['GET', 'HEAD'], block=True)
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


class LeaveAgreementsList(TeamAdminRequiredMixin, ListView):
    """
    Displays a list to the owner or an admin with an overview of all
    employee leave agreements - amount of leave per year allocated to each
    employee. Edit links only for the agreements they may change (an
    admin: staff only).
    Model: profiles/UserProfile
    """
    template_name = "business/leave_agreements.html"
    context_object_name = "leave_agreements_list"

    def get_queryset(self):
        account = self.request.user.userprofile.account
        if not account:
            # filter(account=None) would match every profile without an
            # account, across all businesses.
            return UserProfile.objects.none()

        qs = UserProfile.objects.filter(
            account=account,
            is_active=True,
        )

        return qs.order_by("first_name", "last_name")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["editable_ids"] = set(
            self.request.user.userprofile.editable_leave_agreements()
            .values_list("pk", flat=True)
        )
        return context


class EmployeeLeaveAgreementUpdate(TeamAdminRequiredMixin, UpdateView):
    """
    Allows the owner or an admin to update amount of leave the employee is
    entitled to per year. An admin only for staff, any other profile
    returns 404 (see UserProfile.editable_leave_agreements).
    Model: profiles/UserProfile
    Form: business/EmployeeLeaveAgreementForm
    """
    model = UserProfile
    form_class = EmployeeLeaveAgreementForm
    template_name = "business/employee_leave_agreement.html"
    success_url = reverse_lazy("leave_agreements")

    def get_queryset(self):
        return self.request.user.userprofile.editable_leave_agreements()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        return context

    def form_valid(self, form):
        # The form has already copied the new values onto self.object,
        # so the agreement in force until now is read from the database.
        previous_profile = UserProfile.objects.get(pk=self.object.pk)

        response = super().form_valid(form)

        # The change applies from the current year on; past years keep
        # the previous agreement.
        apply_leave_agreement_change(previous_profile, self.object)

        messages.success(self.request, _("Die Daten wurden aktualisiert."))
        return response
