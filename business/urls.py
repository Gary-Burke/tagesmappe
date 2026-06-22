from django.urls import path
from . import views
from .views import EmployeeOverview

urlpatterns = [
    path("details/", views.business_details, name="business_details"),
    path("employee-overview/", EmployeeOverview.as_view(),
         name="employee_overview"),
]
