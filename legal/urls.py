from django.urls import path
from . import views

urlpatterns = [
    path("document/", views.legal_document, name="legal_document"),
    path("consent-record/", views.consent_record, name="consent_record"),
]
