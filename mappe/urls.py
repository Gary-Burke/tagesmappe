from django.urls import path
from . import views

urlpatterns = [
    path("", views.mappe, name="mappe"),
]
