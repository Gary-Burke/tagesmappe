from django.shortcuts import render
from django.views.generic.list import ListView

from billing.models import SubscriptionPlan

# Create your views here.


class PricingListView(ListView):

    model = SubscriptionPlan
    template_name = "profiles/pricing.html"
    context_object_name = "pricing_list"

    def get_queryset(self):
        queryset = SubscriptionPlan.objects.filter(is_active=True)

        return queryset.order_by("price_eur")