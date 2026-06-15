from django.urls import path
from . import views

urlpatterns = [
    path("working_hours/", views.working_hours, name="working_hours"),
    path("leave_request/", views.leave_request, name="leave_request"),
    path("leave_summary/", views.leave_summary, name="leave_summary"),
]
