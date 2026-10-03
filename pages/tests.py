# pages/tests.py
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from datetime import timedelta

from profiles.models import Account
from pages.sitemaps import StaticViewSitemap


# Prevents the 301 redirect to https that SECURE_SSL_REDIRECT would cause
# in the test client when DEVELOPMENT is not set.
@override_settings(SECURE_SSL_REDIRECT=False)
class PagesTestBase(TestCase):

    @classmethod
    def setUpTestData(cls):
        # Owner with a completed onboarding (account + consent), so the
        # Onboarding/AccountAccess middleware lets them through.
        cls.user = User.objects.create_user(
            username="owner@example.com",
            email="owner@example.com",
            password="testpass123",
        )
        cls.account = Account.objects.create(
            account_status=Account.Status.TRIAL,
            trial_start_date=timezone.now(),
            trial_end_date=timezone.now() + timedelta(days=30),
        )
        profile = cls.user.userprofile  # created by the post_save signal
        profile.account = cls.account
        profile.has_consented = True
        profile.save()

        # User who has not completed onboarding (no account)
        cls.new_user = User.objects.create_user(
            username="new@example.com",
            email="new@example.com",
            password="testpass123",
        )

    def login(self, user):
        self.client.force_login(
            user, backend="django.contrib.auth.backends.ModelBackend")


class IndexViewTests(PagesTestBase):

    def test_anonymous_sees_landing_page(self):
        response = self.client.get(reverse("index"))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "pages/index.html")

    def test_authenticated_user_redirected_to_dashboard(self):
        self.login(self.user)
        response = self.client.get(reverse("index"))
        self.assertRedirects(
            response, reverse("dashboard"), fetch_redirect_response=False)


class DashboardViewTests(PagesTestBase):

    def test_anonymous_redirected_to_login(self):
        response = self.client.get(reverse("dashboard"))
        self.assertRedirects(
            response,
            f"{reverse('account_login')}?next={reverse('dashboard')}",
            fetch_redirect_response=False,
        )

    def test_user_without_account_redirected_to_onboarding(self):
        # Handled by OnboardingMiddleware
        self.login(self.new_user)
        response = self.client.get(reverse("dashboard"))
        self.assertRedirects(
            response, reverse("onboarding"), fetch_redirect_response=False)

    def test_authenticated_user_sees_dashboard(self):
        self.login(self.user)
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "pages/dashboard.html")

    def test_dashboard_context(self):
        self.login(self.user)
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.context["account"], self.account)
        self.assertTrue(response.context["show_sidebar"])


class HelpViewTests(PagesTestBase):

    def test_help_page_accessible_anonymous(self):
        response = self.client.get(reverse("help"))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "pages/help.html")
        self.assertTrue(response.context["show_sidebar"])

    def test_help_page_accessible_authenticated(self):
        self.login(self.user)
        response = self.client.get(reverse("help"))
        self.assertEqual(response.status_code, 200)


class LegalPagesTests(PagesTestBase):
    PAGES = [
        ("privacy_policy", "pages/privacy_policy.html"),
        ("agb", "pages/agb.html"),
        ("impressum", "pages/impressum.html"),
        ("avv", "pages/avv.html"),
    ]

    def test_legal_pages_accessible_anonymous(self):
        for url_name, template in self.PAGES:
            with self.subTest(page=url_name):
                response = self.client.get(reverse(url_name))
                self.assertEqual(response.status_code, 200)
                self.assertTemplateUsed(response, template)

    def test_legal_pages_accessible_without_onboarding(self):
        # These paths are in OnboardingMiddleware.ALLOWED_PATHS, so a user
        # who hasn't finished onboarding must still be able to read them.
        self.login(self.new_user)
        for url_name, template in self.PAGES:
            with self.subTest(page=url_name):
                response = self.client.get(reverse(url_name))
                self.assertEqual(response.status_code, 200)


class UrlTests(PagesTestBase):

    def test_url_paths(self):
        expected = {
            "index": "/",
            "dashboard": "/dashboard/",
            "help": "/help/",
            "privacy_policy": "/privacy-policy/",
            "agb": "/agb/",
            "impressum": "/impressum/",
            "avv": "/avv/",
        }
        for name, path in expected.items():
            with self.subTest(name=name):
                self.assertEqual(reverse(name), path)


class SitemapTests(PagesTestBase):

    def test_sitemap_items_all_reverse(self):
        sitemap = StaticViewSitemap()
        for item in sitemap.items():
            with self.subTest(item=item):
                self.assertTrue(sitemap.location(item).startswith("/"))

    def test_sitemap_priorities(self):
        sitemap = StaticViewSitemap()
        self.assertEqual(sitemap.priority("index"), 1.0)
        self.assertEqual(sitemap.priority("pricing"), 0.8)
        self.assertEqual(sitemap.priority("help"), 0.3)

    def test_sitemap_xml_served(self):
        response = self.client.get(reverse("sitemap"))
        self.assertEqual(response.status_code, 200)
        self.assertIn("xml", response["Content-Type"])
        content = response.content.decode()
        for path in ["/help/", "/agb/", "/impressum/", "/avv/",
                     "/privacy-policy/", "/profiles/pricing/"]:
            with self.subTest(path=path):
                self.assertIn(path, content)
