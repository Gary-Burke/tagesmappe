from django.urls import path
from . import views
from .views import EmployeeOverview, LeaveAgreementsListView

urlpatterns = [
    path("details/", views.business_details, name="business_details"),
    path("employee-overview/", EmployeeOverview.as_view(),
         name="employee_overview"),
    path("leave-agreements/", LeaveAgreementsListView.as_view(),
         name="leave_agreements"),
]
