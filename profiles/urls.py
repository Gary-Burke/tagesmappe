from django.urls import path
from . import views

urlpatterns = [
    path("pricing/", views.PricingListView.as_view(), name="pricing"),
    path("onboarding/", views.onboarding, name="onboarding")
]
