from django.urls import path
from . import views

urlpatterns = [
    path("preise/", views.pricing, name="pricing"),
]
