from django.shortcuts import render, get_object_or_404, redirect
from django.views.generic.list import ListView
from django.views.generic.edit import UpdateView
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.conf import settings
from django.utils import timezone
from django.db import transaction

from .models import UserProfile, Account

from billing.models import SubscriptionPlan

from legal.models import LegalDocument, ConsentRecord
from legal.forms import ConsentForm

from business.forms import BusinessDetailsForm


# Create your views here.


class PricingListView(ListView):
    """
    Generic ListView to display all the instances of
    model: SubscriptionPlan
    """
    model = SubscriptionPlan
    template_name = "profiles/pricing.html"
    context_object_name = "pricing_list"

    def get_queryset(self):
        queryset = SubscriptionPlan.objects.filter(is_active=True)

        return queryset.order_by("price_eur")


@login_required
def onboarding(request):
    """
    app: profiles
    models: UserProfile, Account

    app: billing
    models: SubscriptionPlan

    app: legal
    models: LegalDocument, ConsentRecord
    forms: ConsentForm

    app: business
    forms: BusinessDetailsForm

    Get all current legal documents from LegalDocument model.
    Get logged in UserProfile from request.user
    Create ConsentRecord for each LegalDocument by using ConsentForm and
    link it to this UserProfile.
    Create BusinessDetails by using BusinessDetailsForm form and
    link it to this Account.

    """
    # Fetch current version of each legal document
    documents = {
        'agb': LegalDocument.get_current('agb'),
        'datenschutz': LegalDocument.get_current('datenschutz'),
        'av_vertrag': LegalDocument.get_current('av_vertrag'),
    }

    # Guard: if any document is missing, you have a data problem
    if not all(documents.values()):
        raise Exception(
            "One or more legal documents are missing from the database.")

    if request.method == "POST":
        profile = get_object_or_404(UserProfile, user=request.user)
        consent_form = ConsentForm(request.POST)
        business_details_form = BusinessDetailsForm(request.POST)

        # Check if both form are valid (no empty fields etc.)
        if consent_form.is_valid() and business_details_form.is_valid():

            with transaction.atomic():
                """
                Best practice when writing to multiple tables in one operation.
                If the database fails halfway through, transaction.atomic()
                rolls everything back to the state before the block started,
                leaving no orphaned or partial records.
                """

                ip_address = (
                    request.META.get('HTTP_X_FORWARDED_FOR',
                                     '').split(',')[0].strip()
                    or request.META.get('REMOTE_ADDR')
                )
                user_agent = request.META.get('HTTP_USER_AGENT', '')

                # Create ConsentRecord for this UserProfile for each document
                for document in documents.values():
                    ConsentRecord.objects.create(
                        user_profile=profile,
                        legal_document=document,
                        ip_address=ip_address,
                        user_agent=user_agent,
                    )

                # Create the Account for this UserProfile
                account = Account.objects.create(
                    subscription_plan=None,
                    account_status=Account.Status.TRIAL,
                    trial_start_date=timezone.now(),
                    trial_end_date=timezone.now() + timezone.timedelta(
                        days=settings.TRIAL_DAYS),
                )

                # Link this UserProfile to Account created
                profile.account = account
                profile.save()

                # Create business details and link to Account
                business = business_details_form.save(commit=False)
                business.account = account
                business.name = business.name.strip()
                business.street_address = business.street_address.strip()
                business.house_number = business.house_number.strip()
                business.postal_code = business.postal_code.strip()
                business.city = business.city.strip()
                business.save()

                # send confirmation email TODO:

            # Redirect outside the transaction — only reached if no exception
            return redirect("index")

    else:
        consent_form = ConsentForm()
        business_details_form = BusinessDetailsForm()

    template = "profiles/onboarding.html"
    context = {
        "consent_form": consent_form,
        "business_details_form": business_details_form,
        "documents": documents,
    }
    return render(request, template, context)


@login_required
def account_settings(request):
    account = request.user.userprofile.account
    template = "profiles/account_settings.html"
    context = {
        "account": account,
    }
    return render(request, template, context)


class UserProfileUpdateView(LoginRequiredMixin, UpdateView):

    model = UserProfile
    fields = ["first_name", "last_name", "default_start_time",
              "default_end_time", "lunch_duration_minutes", ]
    template_name = "profiles/userprofile.html"
    
