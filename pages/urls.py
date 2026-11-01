# pages/urls.py
from django.urls import path
from . import views

urlpatterns = [
    path("", views.index, name="index"),
    path("dashboard/", views.dashboard, name="dashboard"),
    path("help/", views.help, name="help"),
    path("privacy-policy/", views.privacy_policy, name="privacy_policy"),
    path("agb/", views.agb, name="agb"),
    path("impressum/", views.impressum, name="impressum"),
    path("avv/", views.avv, name="avv"),
    path("service-description/", views.service_description,
         name="service_description"),
    path("privacy-supplement/", views.privacy_supplement,
         name="privacy_supplement"),
    path("data-schema/", views.data_schema, name="data_schema"),
    path("arbeitszeiterfassung/", views.time_tracking, name="time_tracking"),
    path("urlaubsverwaltung/", views.leave_management,
         name="leave_management"),
    path("ratgeber/", views.guide_index, name="guide_index"),
    path("ratgeber/<slug:slug>/", views.guide_detail, name="guide_detail"),
    path("ueber-uns/", views.about, name="about"),
    path("autor/gary-burke/", views.author, name="author"),
]
