from django.shortcuts import render, get_object_or_404, redirect
from django.contrib import messages
from django.views.generic.list import ListView
from django.contrib.auth.decorators import login_required

from billing.models import SubscriptionPlan
from .models import UserProfile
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
        # Log this — it means your DB has no legal documents seeded
        raise Exception(
            "One or more legal documents are missing from the database.")

    if request.method == "POST":
        profile = get_object_or_404(UserProfile, user=request.user)
        user_profile_form = UserProfileForm(request.POST, instance=profile)
        consent_form = ConsentForm(request.POST)

        if user_profile_form.is_valid() and consent_form.is_valid():
            profile = user_profile_form.save(commit=False)
            profile.first_name = profile.first_name.strip()
            profile.last_name = profile.last_name.strip()
            user_profile_form.save()

            # Get IP address — checks for proxy-forwarded IP first
            ip_address = (
                request.META.get('HTTP_X_FORWARDED_FOR',
                                 '').split(',')[0].strip()
                or request.META.get('REMOTE_ADDR')
            )
            user_agent = request.META.get('HTTP_USER_AGENT', '')

            # Create one ConsentRecord per document
            for key, document in documents.items():
                ConsentRecord.objects.create(
                    user_profile=profile,
                    legal_document=document,
                    ip_address=ip_address,
                    user_agent=user_agent,
                )

            return redirect("index")  # TODO: abo plan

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
