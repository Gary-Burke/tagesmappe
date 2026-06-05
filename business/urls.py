from django.urls import path
from . import views

urlpatterns = [
    path("details/", views.business_details, name="business_details"),
    path("bank/", views.bank_details, name="bank_details"),
]

