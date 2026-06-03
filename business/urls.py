from django.urls import path
from . import views

urlpatterns = [
    path("<slug:slug>/<int:pk>/",
         views.BusinessDetailUpdateView.as_view(), name="business"),
]
