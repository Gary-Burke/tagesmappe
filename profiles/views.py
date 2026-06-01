from django.shortcuts import render, get_object_or_404, redirect
from django.contrib import messages
from django.views.generic.list import ListView

from billing.models import SubscriptionPlan
from .models import UserProfile
from .forms import UserProfileForm

# Create your views here.


class PricingListView(ListView):

    model = SubscriptionPlan
    template_name = "profiles/pricing.html"
    context_object_name = "pricing_list"

    def get_queryset(self):
        queryset = SubscriptionPlan.objects.filter(is_active=True)

        return queryset.order_by("price_eur")


def onboarding(request):

    try:
        profile = get_object_or_404(UserProfile, user=request.user)
        user_profile_form = UserProfileForm(instance=profile)
    except UserProfile.DoesNotExist:
        user_profile_form = UserProfileForm()

    if request.method == "POST":
        profile = get_object_or_404(UserProfile, user=request.user)
        user_profile_form = UserProfileForm(request.POST, instance=profile)
        if user_profile_form.is_valid():
            profile = user_profile_form.save(commit=False)
            profile.first_name = profile.first_name.strip()
            profile.last_name = profile.last_name.strip()
            user_profile_form.save()
            messages.success(request, "Profile updated successfully.")
            return redirect("index")
        else:
            messages.error(
                request,
                "Unable to update profile now. Please try again later."
            )

    template = "profiles/onboarding.html"
    context = {
        "user_profile_form": user_profile_form
    }

    return render(request, template, context)
