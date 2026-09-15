# billing/urls.py
from django.urls import path
from . import views
from . import webhooks

urlpatterns = [
    path("", views.billing, name="billing"),
    path("complete/", views.complete, name="complete"),
    path("webhook/", webhooks.stripe_webhook, name="stripe_webhook"),
    path("cancel/", views.cancel_subscription, name="cancel_subscription"),
    path("change-plan/", views.change_plan, name="change_plan"),
    path("portal/", views.billing_portal, name="billing_portal"),
]
