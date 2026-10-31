"""
URL configuration for tagesmappe project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.0/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.contrib.sitemaps.views import sitemap
from pages.sitemaps import SITEMAPS
from pages.views import indexnow_key, llms_txt
from profiles.views import SignupView, confirm_email_code
from django.urls import path, re_path, include
from django.conf import settings
from django.views.generic import RedirectView, TemplateView
import debug_toolbar

urlpatterns = [
    path("", include("pages.urls"), name="pages_urls"),
    # Before allauth's URLs for the same addresses, see the views
    path("accounts/signup/", SignupView.as_view()),
    path("accounts/confirm-email/", confirm_email_code),
    path("accounts/", include("allauth.urls")),
    # Links from verification emails sent before the switch to codes:
    # allauth drops this URL in code mode. Logging in sends a code.
    re_path(r"^accounts/confirm-email/[-:\w]+/$",
            RedirectView.as_view(pattern_name="account_login")),
    path("admin/", admin.site.urls),
    path("attendance/", include("attendance.urls"), name="attendance_urls"),
    path("billing/", include("billing.urls"), name="billing_urls"),
    path("business/", include("business.urls"), name="business_urls"),
    path("profiles/", include("profiles.urls"), name="profiles_urls"),
    path("sitemap.xml", sitemap, {"sitemaps": SITEMAPS}, name="sitemap"),
    path("robots.txt", TemplateView.as_view(
        template_name="robots.txt", content_type="text/plain"), name="robots"),
    path("llms.txt", llms_txt, name="llms_txt"),
    # IndexNow key file at /<key>.txt (pages/indexnow.py). The pattern
    # needs 8+ characters, so robots.txt and llms.txt never reach it.
    re_path(r"^(?P<key>[A-Za-z0-9-]{8,128})\.txt$", indexnow_key,
            name="indexnow_key"),
]

handler404 = "tagesmappe.views.handler404"
handler500 = "tagesmappe.views.handler500"

if settings.DEBUG:
    urlpatterns = [
        path('__debug__/', include(debug_toolbar.urls))] + urlpatterns
