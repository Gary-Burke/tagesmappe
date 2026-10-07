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
    path("data-schema/", views.data_schema, name="data_schema"),
]
