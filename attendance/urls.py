# attendance/urls.py
from django.urls import path
from . import views
from .views import LeaveList, LeaveRequestsList, EmployeeLeaveRequestUpdate, EmployeeLeaveOverviewList, TeamHoursOverviewList  # noqa

urlpatterns = [
    path("working_hours/", views.working_hours, name="working_hours"),
    path("leave_dashboard/", views.leave_dashboard, name="leave_dashboard"),
    path("leave_request/", views.leave_request, name="leave_request"),
    path("team-leave-requests/", LeaveRequestsList.as_view(), name="team_leave_requests"),
    path("leave_summary/", LeaveList.as_view(), name="leave_summary"),
    path("employee-overview/", EmployeeOverviewList.as_view(), name="employee_overview"),
    
    path("leave_withdraw/<int:pk>/", views.leave_withdraw, name="leave_withdraw"),
    path("leave_edit/<int:pk>/", views.leave_edit, name="leave_edit"),
    path("employee-leave-request/<int:pk>/", EmployeeLeaveRequestUpdate.as_view(), name="employee_leave_request"),    
]
