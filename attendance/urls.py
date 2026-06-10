from django.urls import path
from . import views

urlpatterns = [
    path("working_hours/", views.working_hours, name="working_hours")
]
