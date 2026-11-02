# attendance/urls.py
from django.urls import path
from . import views
from .views import (
    LeaveList,
    LeaveYearSummaryPartial,
    LeaveRequestsList,
    EmployeeLeaveRequestUpdate,
    EmployeeLeaveOverviewList,
    TeamCalendar,
    )

urlpatterns = [
    # 1. STATIC PATHS
    path("working-hours/", views.working_hours, name="working_hours"),
    path("leave-dashboard/", views.leave_dashboard, name="leave_dashboard"),
    path("leave-request/", views.leave_request, name="leave_request"),
    path("team-leave-requests/", LeaveRequestsList.as_view(),
         name="team_leave_requests"),
    path("leave-summary/", LeaveList.as_view(), name="leave_summary"),
    path("leave-summary/year/", LeaveYearSummaryPartial.as_view(),
         name="leave_year_summary"),
    path("employee-overview/", EmployeeLeaveOverviewList.as_view(),
         name="employee_overview"),
    path("team-hours-overview/", views.team_hours_overview,
         name="team_hours_overview"),
    path("owner-hours-dashboard/", views.owner_hours_dashboard,
         name="owner_hours_dashboard"),
    path("team-calendar/", TeamCalendar.as_view(),
         name="team_calendar"),
    path("leave-expiry-notices/", views.leave_expiry_notices,
         name="leave_expiry_notices"),

    # 2. SPECIFIC DYNAMIC PATHS
    path("leave-withdraw/<int:pk>/", views.leave_withdraw,
         name="leave_withdraw"),
    path("leave-edit/<int:pk>/", views.leave_edit, name="leave_edit"),
    path("leave-expiry-notice-withdraw/<int:pk>/",
         views.leave_expiry_notice_withdraw,
         name="leave_expiry_notice_withdraw"),
    path("employee-leave-request/<int:pk>/",
         EmployeeLeaveRequestUpdate.as_view(), name="employee_leave_request"),
    path("working-hours-detail/<int:pk>/", views.working_hours_detail,
         name="working_hours_detail"),
]
