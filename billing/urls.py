from django.urls import path
from . import views

urlpatterns = [
    path("", views.billing, name="billing"),
    path("complete/", views.complete, name="complete"),
    path("session_status/", views.session_status, name="session_status")
]
