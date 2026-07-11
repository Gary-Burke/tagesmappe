from django.urls import path
from . import views
from .views import LeaveAgreementsList, EmployeeLeaveAgreementUpdate

urlpatterns = [
    path("details/", views.business_details, name="business_details"),
    path("leave-agreements/", LeaveAgreementsList.as_view(),
         name="leave_agreements"),

    path("employee-leave-agreement/<int:pk>/",
         EmployeeLeaveAgreementUpdate.as_view(),
         name="employee-leave-agreement")
]
