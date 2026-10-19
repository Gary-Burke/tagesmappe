# profiles/urls.py
from django.urls import path
from . import views

urlpatterns = [
    path("pricing/", views.PricingListView.as_view(), name="pricing"),
    path("onboarding/", views.onboarding, name="onboarding"),
    path('employee-onboard/', views.employee_onboard, name='employee_onboard'),
    path("account-settings/", views.account_settings, name="account_settings"),
    path('seats/', views.seat_management, name='seat_management'),
    path('set-language/', views.set_language, name='set_language'),

    path("userprofile/<int:pk>/",
         views.UserProfileUpdateView.as_view(), name="userprofile"),
    path('seats/remove/<int:profile_id>/',
         views.remove_employee, name='remove_employee'),
    path('seats/promote/<int:profile_id>/',
         views.promote_admin, name='promote_admin'),
    path('seats/demote/<int:profile_id>/',
         views.demote_admin, name='demote_admin'),

    path('seats/revoke/<uuid:token>/', views.revoke_invite,
         name='revoke_invite'),
    path('accept-invite/<uuid:token>/',
         views.accept_invite, name='accept_invite'),
]
