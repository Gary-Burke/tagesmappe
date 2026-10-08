# pages/tests.py
import io
import json
import zipfile

from django.conf import settings
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from datetime import timedelta

from business.export import SCHEMA_VERSION, build_export_zip, get_schema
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


class HelpViewTests(PagesTestBase):

    def test_help_page_accessible_anonymous(self):
        response = self.client.get(reverse("help"))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "pages/help.html")
        self.assertEqual(
            response.context["trial_days"], settings.TRIAL_DAYS)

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
        ("service_description", "pages/service_description.html"),
        ("privacy_supplement", "pages/privacy_supplement.html"),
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


class OwnLegalDocumentPagesTests(PagesTestBase):

    def test_service_description_shows_version_and_terms(self):
        response = self.client.get(reverse("service_description"))
        self.assertContains(response, "Leistungsbeschreibung")
        self.assertContains(response, "Version 1.0 - Stand 08.10.2026")
        self.assertContains(response, "zuzüglich der gesetzlichen")
        self.assertContains(response, "ausschließlich an Unternehmer")

    def test_privacy_supplement_shows_version_and_cookie_table(self):
        response = self.client.get(reverse("privacy_supplement"))
        self.assertContains(response, "Ergänzende Datenschutzhinweise")
        self.assertContains(response, "Version 1.0 - Stand 08.10.2026")
        for cookie in ("sessionid", "csrftoken", "django_language"):
            self.assertContains(response, cookie)

    def test_avv_is_version_1_0(self):
        response = self.client.get(reverse("avv"))
        self.assertContains(response, "Version 1.0 - Stand 08.10.2026")

    def test_documents_use_the_shared_styles(self):
        for url_name in ("avv", "service_description", "privacy_supplement"):
            with self.subTest(page=url_name):
                response = self.client.get(reverse(url_name))
                self.assertTemplateUsed(
                    response, "legal/_document_styles.html")

    def test_privacy_policy_page_links_to_the_supplement(self):
        response = self.client.get(reverse("privacy_policy"))
        self.assertContains(response, reverse("privacy_supplement"))
        # the IT-Recht text stays first, our link comes after it
        content = response.content.decode()
        self.assertLess(
            content.index("itrk-legaltext\""),
            content.index(reverse("privacy_supplement")))

    def test_agb_page_links_to_the_service_description(self):
        response = self.client.get(reverse("agb"))
        self.assertContains(response, reverse("service_description"))

    def test_footer_links_to_the_service_description(self):
        response = self.client.get(reverse("index"))
        self.assertContains(response, reverse("service_description"))
        self.assertContains(response, "Leistungsbeschreibung")

    def test_new_pages_are_in_the_sitemap(self):
        items = StaticViewSitemap().items()
        self.assertIn("service_description", items)
        self.assertIn("privacy_supplement", items)
        response = self.client.get(reverse("sitemap"))
        self.assertContains(response, "/service-description/")
        self.assertContains(response, "/privacy-supplement/")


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
            "service_description": "/service-description/",
            "privacy_supplement": "/privacy-supplement/",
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


@override_settings(SECURE_SSL_REDIRECT=False)
class DataSchemaPageTests(PagesTestBase):

    def test_reachable_when_logged_out(self):
        response = self.client.get(reverse("data_schema"))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "pages/data_schema.html")
        self.assertContains(response, "Datenexport – Schema")
        self.assertContains(response, SCHEMA_VERSION)

    def test_reachable_for_owner_without_account(self):
        # OnboardingMiddleware would otherwise redirect to onboarding.
        self.login(self.new_user)

        response = self.client.get(reverse("data_schema"))

        self.assertEqual(response.status_code, 200)

    def test_reachable_when_account_is_locked(self):
        Account.objects.filter(pk=self.account.pk).update(
            account_status=Account.Status.LOCKED)
        self.login(self.user)

        response = self.client.get(reverse("data_schema"))

        self.assertEqual(response.status_code, 200)

    def test_lists_the_same_fields_as_schema_json(self):
        response = self.client.get(reverse("data_schema"))
        html = response.content.decode()

        for category in get_schema():
            self.assertIn(f'id="{category["key"]}"', html)
            self.assertIn(f'<h2 class="h4">{category["filename"]}</h2>', html)
            for field in category["fields"]:
                self.assertIn(f'<code>{field["name"]}</code>', html)
            self.assertEqual(
                html.count(f'id="{category["key"]}"'), 1)
        self.assertEqual(
            response.context["schema"],
            json.loads(zipfile.ZipFile(io.BytesIO(
                build_export_zip(self.account))).read("schema.json")
            )["files"],
        )

    def test_is_in_sitemap(self):
        self.assertIn("data_schema", StaticViewSitemap().items())
        response = self.client.get(reverse("sitemap"))
        self.assertContains(response, reverse("data_schema"))
