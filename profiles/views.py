from django.shortcuts import render, get_object_or_404, redirect
from django.views.generic.list import ListView
from django.contrib.auth.decorators import login_required
from django.conf import settings
from django.utils import timezone
from django.db import transaction

from billing.models import SubscriptionPlan
from .models import UserProfile, Account
from .forms import UserProfileForm

from legal.models import LegalDocument, ConsentRecord
from legal.forms import ConsentForm

# Create your views here.


class PricingListView(ListView):

    model = SubscriptionPlan
    template_name = "profiles/pricing.html"
    context_object_name = "pricing_list"

    def get_queryset(self):
        queryset = SubscriptionPlan.objects.filter(is_active=True)

        return queryset.order_by("price_eur")


@login_required
def onboarding(request):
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
        user_profile_form = UserProfileForm(request.POST, instance=profile)
        consent_form = ConsentForm(request.POST)

        # Check both forms are valid (no empty fields etc.)
        if user_profile_form.is_valid() and consent_form.is_valid():

            with transaction.atomic():
                """
                Best practice when writing to multiple tables in one operation.
                If the database fails halfway through, transaction.atomic()
                rolls everything back to the state before the block started,
                leaving no orphaned or partial records.
                """

                # Update UserProfile
                profile = user_profile_form.save(commit=False)
                profile.first_name = profile.first_name.strip()
                profile.last_name = profile.last_name.strip()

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

            # Redirect outside the transaction — only reached if no exception
            return redirect("pricing")

    else:
        user_profile_form = UserProfileForm()
        consent_form = ConsentForm()

    template = "profiles/onboarding.html"
    context = {
        "user_profile_form": user_profile_form,
        "consent_form": consent_form,
        "documents": documents,
    }
    return render(request, template, context)
