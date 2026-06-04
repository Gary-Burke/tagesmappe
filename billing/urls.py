from django.urls import path
from . import views
from . import webhooks

urlpatterns = [
    path("", views.billing, name="billing"),
    path("complete/", views.complete, name="complete"),
    path("session_status/", views.session_status, name="session_status"),
    path("webhook/", webhooks.stripe_webhook, name="stripe_webhook"),
    path("cancel/", views.cancel_subscription, name="cancel_subscription"),
]
