from django.urls import path
from . import views

urlpatterns = [
    path("", views.subscription_plan, name="subscription_plan")
]
