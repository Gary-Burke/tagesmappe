from django.urls import path
from . import views

urlpatterns = [    
    path("details/", views.business_details, name="business_details"),
]
