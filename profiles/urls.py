from django.urls import path
from . import views

urlpatterns = [
    path("employee-overview/", views.EmployeeOverview.as_view(),
         name="employee_overview"),
    path("userprofile/<int:pk>/",
         views.UserProfileUpdateView.as_view(), name="userprofile"),
    path("pricing/", views.PricingListView.as_view(), name="pricing"),
    path("onboarding/", views.onboarding, name="onboarding"),
    path("account-settings/", views.account_settings, name="account_settings"),
    path('seats/', views.seat_management, name='seat_management'),
    path('seats/revoke/<uuid:token>/', views.revoke_invite,
         name='revoke_invite'),
    path('accept-invite/<uuid:token>/',
         views.accept_invite, name='accept_invite'),
    path('employee-consent/', views.employee_consent, name='employee_consent'),
    path('seats/remove/<int:profile_id>/',
         views.remove_employee, name='remove_employee'),
]
