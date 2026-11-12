# pages/tests.py
import io
import json
import re
import zipfile
from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.staticfiles import finders
from django.core.management import call_command
from django.http import HttpResponse
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.formats import date_format
from datetime import datetime, timedelta
from decimal import Decimal
from html import unescape
from types import SimpleNamespace
from unittest.mock import patch

import requests

from attendance.models import Leave
from billing.models import SubscriptionPlan
from business.export import (
    CATEGORIES, SCHEMA_VERSION, build_export_zip, get_schema)
from profiles.models import Account, Invitation, UserProfile
from pages.founder import get_founder
from pages.guides import GUIDES, get_guide
from pages.middleware import CanonicalHostMiddleware
from pages import indexnow
from pages.models import IndexNowSubmission
from pages.sitemaps import PAGE_MODIFIED, GuideSitemap, StaticViewSitemap
from pages.social_proof import ReviewRating, Testimonial
from pages.structured_data import faq_structured_data, render_json_ld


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

        # Staff member of the same account, onboarding completed
        cls.staff = User.objects.create_user(
            username="staff@example.com",
            email="staff@example.com",
            password="testpass123",
        )
        staff_profile = cls.staff.userprofile
        staff_profile.account = cls.account
        staff_profile.role = UserProfile.Role.STAFF
        staff_profile.first_name = "Erika"
        staff_profile.has_consented = True
        staff_profile.save()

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

    def test_hero_states_the_flat_price_from_the_active_plans(self):
        for key, price, seats in [("micro", "12.00", 5),
                                  ("small", "20.00", 10),
                                  ("premium", "90.00", 50)]:
            SubscriptionPlan.objects.create(
                plan_key=key, display_name=key.title(), price_eur=price,
                max_seats=seats)

        response = self.client.get(reverse("index"))

        self.assertContains(
            response,
            "Festpreis pro Team statt pro Mitarbeiter – ab 12 € im Monat "
            "für bis zu 5 Mitarbeiter, Pläne für bis zu 50 Mitarbeiter "
            "(zzgl. USt.).", html=False)

    def test_hero_flat_price_without_figures_when_no_plan_is_active(self):
        response = self.client.get(reverse("index"))
        self.assertContains(
            response, "Festpreis pro Team statt pro Mitarbeiter.")
        self.assertNotContains(response, "€ im Monat")

    def test_hero_names_the_category_and_the_audience(self):
        html = self.client.get(reverse("index")).content.decode()
        h1 = re.search(r"<h1.*?</h1>", html, re.S).group(0)
        self.assertIn("Arbeitszeit", h1)
        self.assertIn("Urlaub", h1)
        self.assertIn("kleine Unternehmen", html)

    def test_only_the_first_carousel_image_loads_with_the_page(self):
        html = self.client.get(reverse("index")).content.decode()
        carousel = html.split('class="carousel-inner"')[1].split(
            "carousel-control-prev")[0]
        images = re.findall(r"<img[^>]*>", carousel)
        self.assertEqual(len(images), 7)
        self.assertIn('fetchpriority="high"', images[0])
        self.assertNotIn('loading="lazy"', images[0])
        for image in images[1:]:
            self.assertIn('loading="lazy"', image)

    def test_authenticated_user_redirected_to_dashboard(self):
        self.login(self.user)
        response = self.client.get(reverse("index"))
        self.assertRedirects(
            response, reverse("dashboard"), fetch_redirect_response=False)


SAMPLE_TESTIMONIALS = [
    Testimonial(quote="Seit dem Wechsel keine Stundenzettel mehr.",
                name="Anna K.", business="Malerbetrieb, Köln"),
]
SAMPLE_RATINGS = [
    ReviewRating(portal="OMR Reviews", url="https://example.com/reviews",
                 rating=Decimal("4.8"), count=12,
                 as_of=datetime(2026, 11, 1).date()),
]


class SocialProofTests(PagesTestBase):
    """Proof is only shown once it is real: nothing renders while empty."""

    @patch("pages.social_proof.REVIEW_RATINGS", [])
    @patch("pages.social_proof.CUSTOMER_COUNT", None)
    @patch("pages.social_proof.TESTIMONIALS", [])
    def test_nothing_is_shown_while_empty(self):
        SubscriptionPlan.objects.create(
            plan_key="micro", display_name="Mikro", price_eur="1.00",
            max_seats=3)
        self.assertNotContains(self.client.get(reverse("index")),
                               'id="proof-heading"')
        self.assertNotContains(self.client.get(reverse("pricing")),
                               "review-ratings")

    @patch("pages.social_proof.REVIEW_RATINGS", SAMPLE_RATINGS)
    @patch("pages.social_proof.CUSTOMER_COUNT", 40)
    @patch("pages.social_proof.TESTIMONIALS", SAMPLE_TESTIMONIALS)
    def test_homepage_shows_testimonials_count_and_dated_ratings(self):
        response = self.client.get(reverse("index"))
        self.assertContains(response, 'id="proof-heading"')
        self.assertContains(
            response, "„Seit dem Wechsel keine Stundenzettel mehr.“")
        self.assertContains(response, "Malerbetrieb, Köln")
        self.assertContains(response, ">AK</span>")
        self.assertContains(
            response, "40 Betriebe erfassen ihre Arbeitszeit mit Tagesmappe.")
        self.assertContains(
            response, "4,8 von 5 auf OMR Reviews (12 Bewertungen, Stand: "
                      "November 2026)")
        # Ratings never go into the structured data
        self.assertNotContains(response, "aggregateRating")

    @patch("pages.social_proof.REVIEW_RATINGS", SAMPLE_RATINGS)
    def test_pricing_page_shows_the_ratings_near_the_plans(self):
        SubscriptionPlan.objects.create(
            plan_key="micro", display_name="Mikro", price_eur="1.00",
            max_seats=3)
        response = self.client.get(reverse("pricing"))
        self.assertContains(response, 'href="https://example.com/reviews"')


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

    def test_owner_sees_the_owner_tiles(self):
        self.login(self.user)
        response = self.client.get(reverse("dashboard"))
        for url_name in ("owner_hours_dashboard", "leave_dashboard",
                         "business_dashboard", "account_settings"):
            with self.subTest(url_name=url_name):
                self.assertContains(response, f'href="{reverse(url_name)}"')
        self.assertNotContains(response, f'href="{reverse("working_hours")}"')
        # No first name on the owner profile: greeted by username
        self.assertContains(response, "Hallo owner@example.com")

    def test_staff_does_not_see_the_owner_tiles(self):
        self.login(self.staff)
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'href="{reverse("working_hours")}"')
        self.assertContains(response, f'href="{reverse("leave_dashboard")}"')
        for url_name in ("owner_hours_dashboard", "business_dashboard",
                         "account_settings"):
            with self.subTest(url_name=url_name):
                self.assertNotContains(
                    response, f'href="{reverse(url_name)}"')
        self.assertContains(response, "Hallo Erika")

    def test_reachable_when_account_is_read_only(self):
        # AccountAccessMiddleware redirects blocked writes to the
        # dashboard, so it must stay readable or the user is stuck.
        expired_trial = {
            "account_status": Account.Status.TRIAL,
            "trial_end_date": timezone.now() - timedelta(days=1),
        }
        locked = {"account_status": Account.Status.LOCKED}
        for state in (expired_trial, locked):
            with self.subTest(state=state["account_status"]):
                Account.objects.filter(pk=self.account.pk).update(**state)
                for user in (self.user, self.staff):
                    self.login(user)
                    response = self.client.get(reverse("dashboard"))
                    self.assertEqual(response.status_code, 200)

    def test_rendered_in_english(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en"
        self.login(self.user)
        response = self.client.get(reverse("dashboard"))
        self.assertContains(response, '<html lang="en">')
        self.assertContains(response, "Absence")
        self.assertNotContains(response, "Abwesenheit")


class BaseTemplateAccessibilityTests(PagesTestBase):

    def test_icon_controls_have_labels(self):
        response = self.client.get(reverse("index"))
        self.assertContains(response, 'aria-label="Menü"')
        self.assertContains(response, 'aria-label="Schließen"')
        self.assertContains(
            response, '<button type="button" id="scroll-top" '
            'aria-label="Nach oben">')

    def test_icon_control_labels_translated(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en"
        response = self.client.get(reverse("index"))
        self.assertContains(response, 'aria-label="Menu"')
        self.assertContains(response, 'aria-label="Close"')
        self.assertContains(response, 'aria-label="Back to top"')

    def test_apostrophe_in_english_alt_text_keeps_the_markup_intact(self):
        # {% trans %} output is not escaped, so the apostrophe ended a
        # single-quoted alt='...' early and broke the <img> tag.
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en"
        for url_name in ("index", "leave_management"):
            with self.subTest(page=url_name):
                response = self.client.get(reverse(url_name))
                self.assertContains(
                    response, 'alt="An employee\'s absence history with '
                    'leave, sick leave and remaining leave days"')

    def test_translated_attributes_use_double_quotes(self):
        # English texts may contain apostrophes; see the test above.
        single_quoted = re.compile(r"=\s*'\{%\s*(trans|translate|blocktrans)")
        base = Path(settings.BASE_DIR)
        templates = [*base.glob("templates/**/*.html"),
                     *base.glob("*/templates/**/*.html")]
        self.assertTrue(templates)
        for path in templates:
            with self.subTest(template=str(path)):
                self.assertIsNone(
                    single_quoted.search(path.read_text(encoding="utf-8")))


class ProfileLinkAndFooterTests(PagesTestBase):
    """
    "Mein Profil" is a real link: it used to be href="#" with the address
    built by JavaScript, so it failed without JavaScript or in a new tab.
    """

    def profile_href(self, user):
        url = reverse("userprofile", args=[user.userprofile.pk])
        return f'href="{url}"'

    def test_navigation_and_dashboard_link_to_own_profile(self):
        self.login(self.user)

        response = self.client.get(reverse("dashboard"))

        # Burger menu, side navigation and the dashboard tile
        self.assertContains(response, self.profile_href(self.user), count=3)
        self.assertNotContains(response, "data-user-id")

    def test_help_answers_link_to_own_profile(self):
        self.login(self.staff)

        response = self.client.get(reverse("help"))

        # Burger menu, side navigation and two answers
        self.assertContains(response, self.profile_href(self.staff), count=4)
        self.assertNotContains(response, "data-user-id")

    def test_help_profile_link_is_translated(self):
        self.login(self.staff)
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en"

        response = self.client.get(reverse("help"))

        self.assertContains(
            response,
            f'On the <a {self.profile_href(self.staff)}>My Profile</a> page',
            count=2)

    def test_footer_shows_the_current_year(self):
        # Not the year the footer was written in
        with patch("django.template.defaulttags.datetime") as clock:
            clock.now.return_value = datetime(2030, 6, 1)
            response = self.client.get(reverse("index"))

        self.assertContains(response, "&copy; 2030 Tagesmappe")


class HelpViewTests(PagesTestBase):

    def test_help_page_accessible_anonymous(self):
        response = self.client.get(reverse("help"))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "pages/help.html")
        self.assertEqual(
            response.context["trial_days"], settings.TRIAL_DAYS)
        self.assertEqual(
            response.context["trial_max_seats"], settings.TRIAL_MAX_SEATS)
        self.assertEqual(
            response.context["locked_period_days"],
            settings.LOCKED_PERIOD_DAYS)

    def test_help_page_accessible_authenticated(self):
        self.login(self.user)
        response = self.client.get(reverse("help"))
        self.assertEqual(response.status_code, 200)

    def test_carryover_answer_links_to_the_legal_guide(self):
        # Carryover only expires in the app once the employer confirmed
        # the notice; the law only lets it expire after that notice. The
        # help must say both, and that the app neither sends nor checks it.
        self.login(self.user)
        response = self.client.get(reverse("help"))
        self.assertContains(
            response,
            "zieht Tagesmappe nur ab, wenn Ihr Arbeitgeber in Tagesmappe "
            "bestätigt hat")
        self.assertContains(
            response,
            "Tagesmappe verschickt diesen Hinweis nicht und prüft ihn nicht.")
        self.assertNotContains(response, "als abgelaufen an")
        self.assertContains(
            response, reverse("guide_detail", args=["resturlaub"]))
        self.assertNotContains(response, "danach verfällt der Rest")

    def test_owner_answers_link_to_the_owner_pages(self):
        # The {% url ... as %} tags must sit inside a block, or the
        # links render as href="".
        self.login(self.user)
        response = self.client.get(reverse("help"))
        for url_name in ("seat_management", "business_details",
                         "leave_agreements", "team_leave_requests",
                         "account_settings", "pricing"):
            with self.subTest(url_name=url_name):
                self.assertContains(response, f'href="{reverse(url_name)}"')
        self.assertNotContains(response, 'href=""')


class AdminTemplateTests(PagesTestBase):
    """What an admin sees: the team pages, not the owner's business pages."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.admin = User.objects.create_user(
            username="admin@example.com",
            email="admin@example.com",
            password="testpass123",
        )
        admin_profile = cls.admin.userprofile
        admin_profile.account = cls.account
        admin_profile.role = UserProfile.Role.ADMIN
        admin_profile.first_name = "Alex"
        admin_profile.save()

    def test_dashboard_and_nav_link_the_team_pages_only(self):
        self.login(self.admin)

        response = self.client.get(reverse("dashboard"))

        self.assertContains(
            response, f'href="{reverse("owner_hours_dashboard")}"')
        for url_name in ("business_dashboard", "account_settings"):
            with self.subTest(url_name=url_name):
                self.assertNotContains(
                    response, f'href="{reverse(url_name)}"')

    def test_leave_dashboard_shows_team_tiles_and_leave_agreements(self):
        self.login(self.admin)

        response = self.client.get(reverse("leave_dashboard"))

        for url_name in ("team_leave_requests", "employee_overview",
                         "team_calendar", "leave_agreements"):
            with self.subTest(url_name=url_name):
                self.assertContains(response, f'href="{reverse(url_name)}"')

    def test_owner_finds_leave_agreements_under_business_not_leave(self):
        self.login(self.user)

        response = self.client.get(reverse("leave_dashboard"))

        self.assertContains(
            response, f'href="{reverse("team_leave_requests")}"')
        self.assertNotContains(
            response, f'href="{reverse("leave_agreements")}"')

    def test_staff_leave_dashboard_has_no_team_tiles(self):
        self.login(self.staff)

        response = self.client.get(reverse("leave_dashboard"))

        self.assertNotContains(
            response, f'href="{reverse("team_leave_requests")}"')

    def test_help_shows_the_admin_section_to_admins_only(self):
        self.login(self.admin)
        response = self.client.get(reverse("help"))
        self.assertContains(response, "Für Admins")
        self.assertNotContains(response, "Für Inhaber")
        self.assertNotContains(response, 'href=""')

        self.login(self.user)
        response = self.client.get(reverse("help"))
        self.assertNotContains(response, "Für Admins")
        self.assertContains(response, "Wie ernenne ich einen Admin?")

    def test_help_explains_the_notice_page_to_owners_and_admins(self):
        for user, question in (
                (self.user, "Wann zieht Tagesmappe nicht genommenen Urlaub "
                            "ab?"),
                (self.admin, "Wie bestätige ich den Hinweis auf den "
                             "Urlaubsverfall?")):
            with self.subTest(user=user.username):
                self.login(user)

                response = self.client.get(reverse("help"))

                self.assertContains(response, question)
                self.assertContains(
                    response, f'href="{reverse("leave_expiry_notices")}"')
                # Both periods, and no reminder emails (they were removed)
                self.assertContains(response, "Q1 (Januar bis März):")
                self.assertContains(response, "Q2–Q4 (April bis Dezember):")
                self.assertContains(
                    response, "Nach dem Verfallstag können Sie die "
                    "Bestätigungen nicht mehr ändern.")
                self.assertNotContains(response, "erinnert Tagesmappe")

    def test_pricing_lists_the_admin_seats_of_a_plan(self):
        SubscriptionPlan.objects.create(
            plan_key="plus", display_name="Plus", price_eur="39.00",
            max_seats=25, max_admins=1)
        SubscriptionPlan.objects.create(
            plan_key="premium", display_name="Premium", price_eur="69.00",
            max_seats=50, max_admins=2)

        response = self.client.get(reverse("pricing"))
        self.assertContains(response, "1 Admin-Platz")
        self.assertContains(response, "2 Admin-Plätze")

        response = self.client.get(
            reverse("pricing"), HTTP_COOKIE="django_language=en")
        self.assertContains(response, "2 admin seats")


class PortfolioNoticeTests(PagesTestBase):
    """Site-wide notice that Tagesmappe is a portfolio project."""

    TEXTS = {
        "de": ("Dies ist ein Portfolio-Projekt. Verwenden Sie keine echten "
               "Daten.",
               "Die Datenschutzerklärung gilt für alle tatsächlich "
               "verarbeiteten Daten.",
               "Die Daten werden in der EU gespeichert."),
        "en": ("This is a portfolio project. Do not use real data.",
               "The privacy policy applies to all data actually processed.",
               "Data is stored in the EU."),
    }

    def test_every_public_page_has_the_notice(self):
        for name, path in public_page_paths().items():
            with self.subTest(page=name):
                html = self.client.get(path).content.decode()
                self.assertEqual(html.count('id="portfolio-notice"'), 1)
                # Kept out of search result snippets
                self.assertIn('aria-hidden="true" data-nosnippet>', html)

    def test_notice_is_translated_and_links_the_privacy_policy(self):
        for language, texts in self.TEXTS.items():
            with self.subTest(language=language):
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                response = self.client.get(reverse("index"))
                for text in texts:
                    self.assertContains(response, text)
                notice = response.content.decode().split(
                    'id="portfolio-notice"')[1].split(
                        '<div class="modal-footer">')[0]
                self.assertIn(f'href="{reverse("privacy_policy")}"', notice)

    def test_notice_title_is_not_a_second_h1(self):
        html = self.client.get(reverse("index")).content.decode()
        notice = html.split('id="portfolio-notice"')[1]
        self.assertIn(
            '<h2 class="modal-title h5" id="portfolio-notice-title">', notice)


class LegalPagesTests(PagesTestBase):
    PAGES = [
        ("privacy_policy", "pages/privacy_policy.html"),
        ("agb", "pages/agb.html"),
        ("impressum", "pages/impressum.html"),
        ("avv", "pages/avv.html"),
        ("service_description", "pages/service_description.html"),
    ]

    def test_legal_pages_accessible_anonymous(self):
        for url_name, template in self.PAGES:
            with self.subTest(page=url_name):
                response = self.client.get(reverse(url_name))
                self.assertEqual(response.status_code, 200)
                self.assertTemplateUsed(response, template)


class OwnLegalDocumentPagesTests(PagesTestBase):

    def test_service_description_shows_version_and_terms(self):
        response = self.client.get(reverse("service_description"))
        self.assertContains(response, "Leistungsbeschreibung")
        # Only the format: a new version needs no test change
        self.assertRegex(
            response.content.decode(),
            r"Version \d+\.\d+ - Stand \d{2}\.\d{2}\.\d{4}")
        self.assertContains(response, "Die Nutzung ist kostenlos")
        self.assertContains(response, "nicht-kommerziellen Portfolio-Projekt")
        self.assertNotContains(response, "/privacy-supplement/")

    def test_privacy_policy_shows_the_cookie_table(self):
        response = self.client.get(reverse("privacy_policy"))
        for cookie in ("sessionid", "csrftoken", "django_language"):
            self.assertContains(response, cookie)

    def test_documents_use_the_shared_styles(self):
        for url_name in ("agb", "privacy_policy", "impressum", "avv",
                         "service_description"):
            with self.subTest(page=url_name):
                response = self.client.get(reverse(url_name))
                self.assertContains(
                    response, "legal/css/legal.css")
                self.assertContains(response, '<article class="avv"')
                # no inline <style> in the body (invalid HTML)
                self.assertNotContains(response, ".avv {")

    def test_no_page_shows_licensed_it_recht_material(self):
        # The IT-Recht Kanzlei subscription ended: their texts, copyright
        # logo and script must not come back.
        for url_name in ("agb", "privacy_policy", "impressum", "avv",
                         "service_description"):
            with self.subTest(page=url_name):
                response = self.client.get(reverse(url_name))
                self.assertNotContains(response, "itkanzlei")
                self.assertNotContains(response, "it-recht-kanzlei.de")
                self.assertNotContains(response, "itrk-legaltext")

    def test_impressum_shows_the_provider_details(self):
        response = self.client.get(reverse("impressum"))
        for detail in ("Gary Lewis Burke", "20459 Hamburg",
                       "E-Mail: info@tagesmappe.de", "DE465281938",
                       "nicht-kommerzielles Portfolio-Projekt",
                       "§ 18 Abs. 2 MStV"):
            with self.subTest(detail=detail):
                self.assertContains(response, detail)

    def test_impressum_in_english(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en"

        response = self.client.get(reverse("impressum"))

        for text in ("Legal Notice & Contact", "Germany",
                     "Phone: +49 177 6558018", "Email: info@tagesmappe.de",
                     "VAT identification number: DE465281938",
                     "Section 18(2) MStV",
                     "non-commercial portfolio project",
                     "not obliged to do so",
                     "provided for legal matters",
                     "For general enquiries, please contact "
                     "info@tagesmappe.de"):
            with self.subTest(text=text):
                self.assertContains(response, text)
        for german in ("Umsatzsteuer", "Verbraucherschlichtungsstelle",
                       "Portfolio-Projekt", "Telefonnummer"):
            with self.subTest(german=german):
                self.assertNotContains(response, german)

    def test_privacy_policy_is_a_single_document(self):
        # The former supplement is merged in: one title, one version line
        content = self.client.get(reverse("privacy_policy")).content.decode()
        self.assertIn(
            '<h1 class="avv-title">Datenschutzerklärung</h1>', content)
        self.assertEqual(content.count("<h1"), 1)
        self.assertEqual(content.count("Version 2.0 - Stand"), 1)
        self.assertNotIn("ergaenzende-datenschutzhinweise", content)
        self.assertNotIn("Ergänzende Datenschutzhinweise", content)

    def test_privacy_supplement_redirects_to_the_privacy_policy(self):
        response = self.client.get("/privacy-supplement/")
        self.assertRedirects(
            response, reverse("privacy_policy"), status_code=301)

    def test_agb_page_links_to_the_service_description(self):
        response = self.client.get(reverse("agb"))
        self.assertContains(response, reverse("service_description"))

    def test_footer_links_to_the_service_description(self):
        response = self.client.get(reverse("index"))
        self.assertContains(response, reverse("service_description"))
        self.assertContains(response, "Leistungsbeschreibung")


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

    def test_sitemap_priorities(self):
        sitemap = StaticViewSitemap()
        self.assertEqual(sitemap.priority("index"), 1.0)
        self.assertEqual(sitemap.priority("pricing"), 0.8)
        self.assertEqual(sitemap.priority("time_tracking"), 0.8)
        self.assertEqual(sitemap.priority("leave_management"), 0.8)
        self.assertEqual(sitemap.priority("guide_index"), 0.5)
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


class DataSchemaPageTests(PagesTestBase):

    def test_reachable_when_logged_out(self):
        response = self.client.get(reverse("data_schema"))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "pages/data_schema.html")
        self.assertContains(response, "Datenexport – Schema")
        self.assertContains(response, SCHEMA_VERSION)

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


# ---------------------------------------------------------------- SEO

CANONICAL_SITE_URL = "https://www.tagesmappe.de"

# Public, indexable pages without URL arguments (all in the sitemap)
PUBLIC_PAGES = [
    "index", "pricing", "help", "privacy_policy", "agb", "impressum", "avv",
    "data_schema", "service_description",
    "time_tracking", "leave_management", "guide_index", "about", "author",
]


def public_page_paths() -> dict[str, str]:
    """URL name (or guide slug) -> path of every public page."""
    paths = {name: reverse(name) for name in PUBLIC_PAGES}
    for guide in GUIDES:
        paths[guide.slug] = reverse("guide_detail", args=[guide.slug])
    return paths


def json_ld_blocks(response) -> list[dict]:
    """All JSON-LD blocks of a response, parsed."""
    html = response.content.decode()
    return [
        json.loads(block) for block in re.findall(
            r'<script type="application/ld\+json">(.*?)</script>', html, re.S)
    ]


@override_settings(SITE_URL=CANONICAL_SITE_URL)
class RobotsTxtTests(PagesTestBase):

    def test_served_as_plain_text(self):
        response = self.client.get("/robots.txt")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/plain")

    def test_blocks_private_areas_and_links_the_sitemap(self):
        content = self.client.get("/robots.txt").content.decode()
        self.assertIn("Disallow: /admin/", content)
        self.assertIn("Disallow: /dashboard/", content)
        self.assertNotIn("Disallow: /profiles/pricing/", content)
        self.assertIn(
            f"Sitemap: {CANONICAL_SITE_URL}/sitemap.xml", content)


@override_settings(SITE_URL=CANONICAL_SITE_URL)
class LlmsTxtTests(PagesTestBase):

    def test_served_as_plain_text(self):
        response = self.client.get("/llms.txt")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response["Content-Type"], "text/plain; charset=utf-8")
        self.assertTrue(response.content.decode().startswith("# Tagesmappe"))

    def test_lists_the_active_plans_and_the_main_pages(self):
        SubscriptionPlan.objects.create(
            plan_key="micro", display_name="Mikro", price_eur="12.00",
            max_seats=5)
        SubscriptionPlan.objects.create(
            plan_key="premium", display_name="Premium", price_eur="90.00",
            max_seats=50, max_admins=2)
        SubscriptionPlan.objects.create(
            plan_key="plus", display_name="Alt", price_eur="1.00",
            max_seats=1, is_active=False)

        content = self.client.get("/llms.txt").content.decode()

        self.assertIn("- Mikro: 12 € pro Monat, bis zu 5 Mitarbeiter\n",
                      content)
        self.assertIn("- Premium: 90 € pro Monat, bis zu 50 Mitarbeiter, "
                      "Admin-Plätze: 2\n", content)
        self.assertNotIn("Alt:", content)
        for name in ["pricing", "time_tracking", "leave_management",
                     "about"]:
            with self.subTest(page=name):
                self.assertIn(
                    f"]({CANONICAL_SITE_URL}{reverse(name)})", content)
        for guide in GUIDES:
            with self.subTest(guide=guide.slug):
                self.assertIn(f"[{guide.title}]", content)

    def test_german_even_for_an_english_visitor(self):
        SubscriptionPlan.objects.create(
            plan_key="small", display_name="Klein", price_eur="20.50",
            max_seats=10)
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en"
        content = self.client.get("/llms.txt").content.decode()
        self.assertIn("- Klein: 20,50 € pro Monat", content)


class TwitterCardTests(PagesTestBase):

    def test_twitter_tags_mirror_the_open_graph_tags(self):
        SubscriptionPlan.objects.create(
            plan_key="micro", display_name="Mikro", price_eur="1.00",
            max_seats=3)
        for name in ["index", "pricing", "about"]:
            with self.subTest(page=name):
                html = self.client.get(reverse(name)).content.decode()
                self.assertIn(
                    '<meta name="twitter:card" content="summary_large_image">',
                    html)
                for field in ["title", "description", "image"]:
                    og = re.search(
                        rf'<meta property="og:{field}" content="(.*?)">',
                        html).group(1)
                    twitter = re.search(
                        rf'<meta name="twitter:{field}" content="(.*?)">',
                        html).group(1)
                    self.assertTrue(og)
                    self.assertEqual(og, twitter)

    def test_page_specific_title_reaches_both_tags(self):
        html = self.client.get(reverse("about")).content.decode()
        self.assertIn(
            '<meta name="twitter:title" '
            'content="Über uns: Gründer, Idee und Kontakt - Tagesmappe">',
            html)


@override_settings(SITE_URL=CANONICAL_SITE_URL)
class SitemapDomainTests(PagesTestBase):

    def test_urls_use_site_url_not_the_sites_framework(self):
        # The Site record in the test database is "example.com"
        content = self.client.get(reverse("sitemap")).content.decode()
        self.assertIn(f"<loc>{CANONICAL_SITE_URL}/</loc>", content)
        self.assertIn(
            f"<loc>{CANONICAL_SITE_URL}{reverse('pricing')}</loc>", content)
        self.assertNotIn("example.com", content)


@override_settings(SITE_URL=CANONICAL_SITE_URL)
class CanonicalUrlTests(PagesTestBase):

    def test_canonical_url_ignores_query_string_and_request_host(self):
        response = self.client.get(
            reverse("help") + "?utm_source=newsletter",
            HTTP_HOST="localhost")
        canonical = f"{CANONICAL_SITE_URL}{reverse('help')}"
        self.assertContains(
            response, f'<link rel="canonical" href="{canonical}">')
        self.assertContains(
            response, f'<meta property="og:url" content="{canonical}">')
        # No page-wide check for "utm_source": the language switcher's
        # hidden "next" field keeps the query string on purpose.

    def test_og_image_is_on_the_canonical_host(self):
        response = self.client.get(reverse("index"), HTTP_HOST="localhost")
        self.assertContains(
            response, f'content="{CANONICAL_SITE_URL}/static/images/')


@override_settings(SITE_URL=CANONICAL_SITE_URL)
class CanonicalHostMiddlewareTests(PagesTestBase):

    def test_bare_domain_redirects_to_www(self):
        response = self.client.get(
            reverse("help") + "?a=1", HTTP_HOST="tagesmappe.de")
        self.assertEqual(response.status_code, 301)
        self.assertEqual(
            response["Location"], f"{CANONICAL_SITE_URL}/help/?a=1")

    def test_head_request_is_redirected(self):
        response = self.client.head("/", HTTP_HOST="tagesmappe.de")
        self.assertEqual(response.status_code, 301)

    def test_post_is_not_redirected(self):
        # A redirected POST loses its body; webhooks don't follow redirects
        response = self.client.post(reverse("help"), HTTP_HOST="tagesmappe.de")
        self.assertNotEqual(response.status_code, 301)

    def test_canonical_host_is_not_redirected(self):
        response = self.client.get(
            reverse("help"), HTTP_HOST="www.tagesmappe.de")
        self.assertEqual(response.status_code, 200)

    def test_host_match_is_case_insensitive(self):
        response = self.client.get(reverse("help"), HTTP_HOST="TagesMappe.de")
        self.assertEqual(response.status_code, 301)
        self.assertEqual(
            response["Location"], f"{CANONICAL_SITE_URL}/help/")

    def test_other_hosts_are_not_redirected(self):
        response = self.client.get(reverse("help"), HTTP_HOST="localhost")
        self.assertEqual(response.status_code, 200)

    @override_settings(SITE_URL="https://tagesmappe.de")
    def test_www_redirects_to_bare_domain_when_that_is_canonical(self):
        middleware = CanonicalHostMiddleware(
            lambda request: HttpResponse("page"))
        request = RequestFactory().get(
            "/help/?a=1", HTTP_HOST="www.tagesmappe.de")
        response = middleware(request)
        self.assertEqual(response.status_code, 301)
        self.assertEqual(
            response["Location"], "https://tagesmappe.de/help/?a=1")


class PageTitleAndHeadingTests(PagesTestBase):

    def test_each_public_page_has_exactly_one_h1(self):
        SubscriptionPlan.objects.create(
            plan_key="micro", display_name="Mikro", price_eur="1.00",
            max_seats=3)
        for name, path in public_page_paths().items():
            with self.subTest(page=name):
                html = self.client.get(path).content.decode()
                self.assertEqual(len(re.findall(r"<h1[\s>]", html)), 1)

    def test_public_pages_have_unique_titles_and_descriptions(self):
        titles, descriptions = {}, {}
        for name, path in public_page_paths().items():
            html = self.client.get(path).content.decode()
            titles[name] = re.search(
                r"<title>(.*?)</title>", html, re.S).group(1).strip()
            descriptions[name] = " ".join(re.search(
                r'<meta name="description"\s+content="(.*?)">',
                html, re.S).group(1).split())
        self.assertEqual(len(set(titles.values())), len(titles), titles)
        self.assertEqual(
            len(set(descriptions.values())), len(descriptions), descriptions)

    def test_titles_and_descriptions_fit_search_results(self):
        # Search results cut titles after about 60 characters and
        # descriptions after about 160; much shorter ones say too little.
        # German only: crawlers get the default language.
        paths = {**public_page_paths(),
                 "login": reverse("account_login"),
                 "signup": reverse("account_signup")}
        for name, path in paths.items():
            with self.subTest(page=name):
                html = self.client.get(path).content.decode()
                title = unescape(" ".join(re.search(
                    r"<title>(.*?)</title>", html, re.S).group(1).split()))
                description = unescape(" ".join(re.search(
                    r'<meta name="description"\s+content="(.*?)">',
                    html, re.S).group(1).split()))
                self.assertTrue(30 <= len(title) <= 60, title)
                self.assertTrue(110 <= len(description) <= 160, description)

    def test_images_declare_their_size_and_are_webp(self):
        # Width and height let the browser reserve the space (no layout
        # shift); WebP is a third to a half the size of PNG or JPEG.
        for name, path in public_page_paths().items():
            html = self.client.get(path).content.decode()
            for img in re.findall(r"<img\b[^>]*>", html):
                with self.subTest(page=name, img=img):
                    self.assertRegex(img, r'\swidth="\d+"')
                    self.assertRegex(img, r'\sheight="\d+"')
                    self.assertRegex(img, r'src="[^"]+\.(webp|avif)"')

    def test_public_pages_have_no_empty_links(self):
        for name, path in public_page_paths().items():
            with self.subTest(page=name):
                self.assertNotContains(self.client.get(path), 'href=""')

    def test_pricing_page_plans_are_h2(self):
        SubscriptionPlan.objects.create(
            plan_key="micro", display_name="Mikro", price_eur="1.00",
            max_seats=3)
        response = self.client.get(reverse("pricing"))
        self.assertContains(response, '<h2 class="card-title mb-3">Mikro</h2>')


class AppPageTitleTests(PagesTestBase):
    """
    Every page of the app has its own title instead of base.html's
    default. No employee names: a shared office computer keeps titles
    in its browser history.
    """

    def get_title(self, path, user, language):
        # logout() also clears the language cookie
        self.client.logout()
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
        if user:
            self.login(user)
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        return re.search(
            r"<title>(.*?)</title>", response.content.decode(), re.S,
        ).group(1).strip()

    def test_each_app_page_has_its_own_title(self):
        owner, staff = self.user, self.staff
        staff_profile = staff.userprofile
        today = timezone.localdate()
        leave = Leave.objects.create(
            user_profile=staff_profile, category=Leave.Category.ANNUAL,
            date_start=today + timedelta(days=10),
            date_end=today + timedelta(days=11))
        SubscriptionPlan.objects.create(
            plan_key="micro", display_name="Mikro", price_eur="1.00",
            max_seats=3, stripe_price_id="price_micro")
        invited = User.objects.create_user(
            username="invited@example.com", email="invited@example.com")
        invited.userprofile.account = self.account
        invited.userprofile.role = UserProfile.Role.STAFF
        invited.userprofile.save()
        expired = Invitation.objects.create(
            account=self.account, invited_by=owner.userprofile,
            email="late@example.com")
        Invitation.objects.filter(pk=expired.pk).update(
            expires_at=timezone.now() - timedelta(days=1))
        for_new_user = Invitation.objects.create(
            account=self.account, invited_by=owner.userprofile,
            email=self.new_user.email)

        def t(title):
            return f"{title} - Tagesmappe"

        welcome = ("Willkommen bei Tagesmappe", "Welcome to Tagesmappe")
        pages = [
            # (path, user, German title, English title)
            (reverse("dashboard"), owner, t("Dashboard"), t("Dashboard")),
            (reverse("owner_hours_dashboard"), owner,
             t("Arbeitszeit"), t("Working hours")),
            (reverse("working_hours"), staff,
             t("Meine Arbeitszeit"), t("My Working Hours")),
            (reverse("team_hours_overview"), owner,
             t("Arbeitszeit im Team"), t("Team Working Hours")),
            (reverse("working_hours_detail", args=[staff_profile.pk]), owner,
             t("Arbeitszeit des Mitarbeiters"), t("Employee Working Hours")),
            (reverse("leave_dashboard"), staff,
             t("Abwesenheit"), t("Absence")),
            (reverse("leave_request"), staff,
             t("Abwesenheitsantrag"), t("Absence request")),
            (reverse("leave_summary"), staff,
             t("Mein Abwesenheitsverlauf"), t("My Absence History")),
            (reverse("team_leave_requests"), owner,
             t("Abwesenheitsanträge"), t("Absence requests")),
            (reverse("employee_leave_request", args=[leave.pk]), owner,
             t("Abwesenheitsantrag prüfen"), t("Review Absence Request")),
            (reverse("employee_overview"), owner,
             t("Abwesenheit im Team"), t("Team Absences")),
            (reverse("team_calendar"), owner,
             t("Teamkalender"), t("Team Calendar")),
            (reverse("business_dashboard"), owner,
             t("Unternehmen"), t("Company")),
            (reverse("business_details"), owner,
             t("Unternehmensdetails"), t("Business details")),
            (reverse("leave_agreements"), owner,
             t("Urlaubsvereinbarungen"), t("Leave agreements")),
            (reverse("employee-leave-agreement", args=[staff_profile.pk]),
             owner, t("Urlaubsvereinbarung"), t("Leave agreement")),
            (reverse("seat_management"), owner,
             t("Mitarbeiterverwaltung"), t("Seat management")),
            (reverse("account_settings"), owner,
             t("Mein Konto"), t("My Account")),
            (reverse("userprofile", args=[staff_profile.pk]), staff,
             t("Mein Profil"), t("My Profile")),
            (reverse("billing") + "?subscription_plan=micro", owner,
             t("Zahlungsdetails"), t("Payment Details")),
            (reverse("onboarding"), self.new_user, *welcome),
            (reverse("employee_onboard"), invited, *welcome),
            (reverse("accept_invite", args=[expired.token]), None,
             t("Einladung ungültig"), t("Invalid invitation")),
            (reverse("accept_invite", args=[for_new_user.token]),
             self.new_user,
             t("Einladung annehmen"), t("Accept invitation")),
            (reverse("accept_invite", args=[for_new_user.token]), staff,
             t("Einladung annehmen"), t("Accept invitation")),
        ]

        for language in ("de", "en"):
            for path, user, de_title, en_title in pages:
                with self.subTest(language=language, path=path):
                    self.assertEqual(
                        self.get_title(path, user, language),
                        de_title if language == "de" else en_title)

    def test_checkout_complete_page_title_follows_the_payment_status(self):
        session = SimpleNamespace(
            status="open", client_reference_id=str(self.account.pk),
            customer_details=None)
        path = reverse("complete") + "?session_id=cs_test"

        with patch("billing.views.client.v1.checkout.sessions.retrieve",
                   return_value=session):
            title = self.get_title(path, self.user, "de")

        self.assertEqual(title, "Zahlung nicht abgeschlossen - Tagesmappe")


class PublicPageAccessTests(PagesTestBase):
    """
    One check over every public page, so a new page cannot be forgotten
    in the sitemap or in the OnboardingMiddleware allow-list.
    """

    def test_public_pages_match_the_sitemaps(self):
        self.assertEqual(set(PUBLIC_PAGES), set(StaticViewSitemap().items()))
        self.assertEqual(GuideSitemap().items(), GUIDES)

    def test_public_pages_reachable_anonymous(self):
        for name, path in public_page_paths().items():
            with self.subTest(page=name):
                self.assertEqual(self.client.get(path).status_code, 200)

    def test_public_pages_reachable_during_onboarding(self):
        # Owner without an account, and staff without a first name, are
        # redirected to onboarding everywhere except the allow-list.
        staff = User.objects.create_user(
            username="new.staff@example.com", password="testpass123")
        staff.userprofile.account = self.account
        staff.userprofile.role = UserProfile.Role.STAFF
        staff.userprofile.save()
        for user in (self.new_user, staff):
            self.login(user)
            for name, path in public_page_paths().items():
                if name == "index":  # redirects logged-in users
                    continue
                with self.subTest(user=user.username, page=name):
                    self.assertEqual(self.client.get(path).status_code, 200)


class StructuredDataTests(PagesTestBase):

    def graph_node(self, response, schema_type):
        for block in json_ld_blocks(response):
            for node in block.get("@graph", []):
                if node["@type"] == schema_type:
                    return node
        self.fail(f"No {schema_type} in the JSON-LD")

    def blocks_of_type(self, response, schema_type):
        return [b for b in json_ld_blocks(response)
                if b.get("@type") == schema_type]

    @override_settings(SITE_URL=CANONICAL_SITE_URL)
    def test_index_has_organization_website_and_software(self):
        response = self.client.get(reverse("index"))
        organization = self.graph_node(response, "Organization")
        self.assertEqual(organization["url"], f"{CANONICAL_SITE_URL}/")
        self.assertTrue(organization["logo"].startswith(CANONICAL_SITE_URL))
        self.assertEqual(self.graph_node(response, "WebSite")["name"],
                         "Tagesmappe")
        software = self.graph_node(response, "SoftwareApplication")
        self.assertEqual(software["applicationCategory"],
                         "BusinessApplication")
        # Ratings must never be made up
        self.assertNotIn("aggregateRating", software)

    def test_offers_use_the_active_plans_net_monthly_price(self):
        SubscriptionPlan.objects.create(
            plan_key="small", display_name="Klein", price_eur="20.50",
            max_seats=10)
        SubscriptionPlan.objects.create(
            plan_key="micro", display_name="Mikro", price_eur="9.00",
            max_seats=3)
        SubscriptionPlan.objects.create(
            plan_key="plus", display_name="Plus", price_eur="99.00",
            max_seats=25, is_active=False)

        response = self.client.get(reverse("index"))
        offers = self.graph_node(response, "SoftwareApplication")["offers"]

        self.assertEqual([o["name"] for o in offers], ["Mikro", "Klein"])
        self.assertEqual([o["price"] for o in offers], ["9.00", "20.50"])
        self.assertEqual(offers[0]["priceCurrency"], "EUR")
        self.assertFalse(
            offers[0]["priceSpecification"]["valueAddedTaxIncluded"])
        self.assertEqual(offers[0]["priceSpecification"]["unitCode"], "MON")

    def test_no_offers_without_active_plans(self):
        response = self.client.get(reverse("index"))
        software = self.graph_node(response, "SoftwareApplication")
        self.assertNotIn("offers", software)

    def test_index_faq_matches_the_visible_accordion(self):
        response = self.client.get(reverse("index"))
        html = response.content.decode()
        [faq] = self.blocks_of_type(response, "FAQPage")
        questions = [q["name"] for q in faq["mainEntity"]]
        self.assertEqual(len(questions), html.count('class="accordion-button'))
        self.assertIn(
            "Für welche Unternehmen eignet sich Tagesmappe?", questions)
        for question in faq["mainEntity"]:
            self.assertTrue(question["acceptedAnswer"]["text"])

    def test_help_faq_only_has_the_public_questions(self):
        response = self.client.get(reverse("help"))
        [faq] = self.blocks_of_type(response, "FAQPage")
        questions = [q["name"] for q in faq["mainEntity"]]
        self.assertIn("Was ist Tagesmappe?", questions)
        self.assertIn(
            "Wie werden Elternzeit oder Kinderkrankheitstage registriert?",
            questions)
        self.assertEqual(len(questions), 5)

    @override_settings(SITE_URL=CANONICAL_SITE_URL)
    def test_subpages_have_breadcrumbs(self):
        for url_name in PUBLIC_PAGES:
            if url_name == "index":
                continue
            with self.subTest(page=url_name):
                response = self.client.get(reverse(url_name))
                [breadcrumbs] = self.blocks_of_type(response, "BreadcrumbList")
                home, page = breadcrumbs["itemListElement"]
                self.assertEqual(home["item"], f"{CANONICAL_SITE_URL}/")
                self.assertEqual(
                    page["item"], f"{CANONICAL_SITE_URL}{reverse(url_name)}")
                self.assertEqual(page["position"], 2)

    def top_level_types(self, response):
        types = []
        for block in json_ld_blocks(response):
            nodes = block.get("@graph", [block])
            types += [node["@type"] for node in nodes]
        return types

    @override_settings(SITE_URL=CANONICAL_SITE_URL)
    def test_every_public_page_says_what_it_is(self):
        # Without a page or entity type, search cannot tell an article
        # from a product page from an app.
        page_types = {"WebPage", "Article", "Organization", "ProfilePage"}
        for name, path in public_page_paths().items():
            with self.subTest(page=name):
                types = self.top_level_types(self.client.get(path))
                self.assertTrue(page_types & set(types), types)
                # One page node per page, never two
                self.assertLessEqual(types.count("WebPage"), 1)

    @override_settings(SITE_URL=CANONICAL_SITE_URL)
    def test_webpage_is_built_from_the_title_and_canonical_url(self):
        response = self.client.get(reverse("pricing"))
        [page] = self.blocks_of_type(response, "WebPage")
        html = response.content.decode()
        title = re.search(r"<title>(.*?)</title>", html, re.S).group(1)
        self.assertEqual(page["headline"], unescape(title.strip()))
        url = f"{CANONICAL_SITE_URL}{reverse('pricing')}"
        self.assertEqual(page["url"], url)
        self.assertEqual(page["mainEntityOfPage"], url)
        self.assertEqual(page["inLanguage"], "de")

    def test_pages_with_their_own_type_have_no_extra_webpage(self):
        for path in [reverse("index"), reverse("about"), reverse("author"),
                     reverse("guide_detail", args=[GUIDES[0].slug])]:
            with self.subTest(path=path):
                self.assertNotIn(
                    "WebPage", self.top_level_types(self.client.get(path)))

    def test_error_pages_have_no_webpage(self):
        response = self.client.get("/does-not-exist/")
        self.assertEqual(response.status_code, 404)
        self.assertNotIn("WebPage", self.top_level_types(response))

    @override_settings(MAINTENANCE_MODE=True)
    def test_no_structured_data_in_maintenance_mode(self):
        response = self.client.get(reverse("index"))
        self.assertNotContains(
            response, "application/ld+json", status_code=503)


class StructuredDataHelperTests(TestCase):

    def test_json_ld_cannot_close_the_script_tag(self):
        html = render_json_ld({"name": "</script><script>alert(1)"})
        self.assertEqual(html.count("</script>"), 1)
        self.assertIn("\\u003C/script\\u003E", html)

    def test_json_ld_escapes_ampersand_and_greater_than(self):
        html = render_json_ld({"name": "A & B > C"})
        self.assertIn("A \\u0026 B \\u003E C", html)

    def test_json_ld_renders_nothing_without_data(self):
        self.assertEqual(render_json_ld(None), "")

    def test_faq_text_from_nested_html(self):
        html = """
            <button class="accordion-button">Frage &amp; Antwort?</button>
            <div class="accordion-body">
                <p>Erster <strong>Absatz</strong> (<a href="#">Az. 1
                <i class="fa-solid"></i></a>).</p><p>Zweiter<br>Absatz</p>
                <img src="x.png" alt="">
            </div>
            <button class="accordion-button">Ohne Antwort?</button>
        """
        faq = faq_structured_data(html)
        [question] = faq["mainEntity"]
        self.assertEqual(question["name"], "Frage & Antwort?")
        self.assertEqual(
            question["acceptedAnswer"]["text"],
            "Erster Absatz (Az. 1). Zweiter Absatz")

    def test_no_faq_without_questions(self):
        self.assertIsNone(faq_structured_data("<p>Kein FAQ</p>"))


class StaticReferenceTests(TestCase):
    """
    In production a {% static %} reference to a missing file raises an
    error (500) instead of a broken image, because of the hashed static
    file storage. Every reference must point to an existing file.
    """

    # Overrides of allauth templates for allauth apps that are not in
    # INSTALLED_APPS are never rendered.
    ALLAUTH_APP_TEMPLATE_DIRS = {"idp", "mfa", "usersessions"}

    def is_rendered(self, template: Path) -> bool:
        parts = template.relative_to(settings.BASE_DIR).parts
        if (parts[0] == "templates"
                and parts[1] in self.ALLAUTH_APP_TEMPLATE_DIRS):
            return apps.is_installed(f"allauth.{parts[1]}")
        return True

    def test_every_static_reference_exists(self):
        base_dir = Path(settings.BASE_DIR)
        templates = [
            path for path in base_dir.rglob("*.html")
            if ".venv" not in path.parts and "staticfiles" not in path.parts
            and self.is_rendered(path)
        ]
        self.assertTrue(templates)
        for template in templates:
            text = template.read_text(encoding="utf-8")
            for name in re.findall(r"""{% static ['"]([^'"]+)['"] %}""", text):
                with self.subTest(template=str(template), static=name):
                    self.assertIsNotNone(finders.find(name))


# ------------------------------------------------- Content pages (SEO)

class ContentPageTests(PagesTestBase):
    PRODUCT_PAGES = [
        ("time_tracking", "pages/arbeitszeiterfassung.html"),
        ("leave_management", "pages/urlaubsverwaltung.html"),
    ]

    def test_url_paths(self):
        self.assertEqual(reverse("time_tracking"), "/arbeitszeiterfassung/")
        self.assertEqual(reverse("leave_management"), "/urlaubsverwaltung/")
        self.assertEqual(reverse("guide_index"), "/ratgeber/")
        self.assertEqual(
            reverse("guide_detail", args=["resturlaub"]),
            "/ratgeber/resturlaub/")

    def test_product_pages_accessible_anonymous(self):
        for url_name, template in self.PRODUCT_PAGES:
            with self.subTest(page=url_name):
                response = self.client.get(reverse(url_name))
                self.assertEqual(response.status_code, 200)
                self.assertTemplateUsed(response, template)

    def test_product_pages_have_a_faq_matching_the_accordion(self):
        for url_name, _template in self.PRODUCT_PAGES:
            with self.subTest(page=url_name):
                response = self.client.get(reverse(url_name))
                [faq] = [b for b in json_ld_blocks(response)
                         if b.get("@type") == "FAQPage"]
                self.assertEqual(
                    len(faq["mainEntity"]),
                    response.content.decode().count(
                        'class="accordion-button'))

    def test_product_pages_link_to_each_other_and_to_guides(self):
        time_tracking = self.client.get(reverse("time_tracking"))
        self.assertContains(time_tracking, reverse("leave_management"))
        self.assertContains(time_tracking, reverse(
            "guide_detail", args=["arbeitszeiterfassung-pflicht"]))
        leave_management = self.client.get(reverse("leave_management"))
        self.assertContains(leave_management, reverse("time_tracking"))
        self.assertContains(leave_management, reverse(
            "guide_detail", args=["resturlaub"]))

    def test_leave_pages_describe_both_expiry_deadlines(self):
        # Q1 notice: carried-over leave expires after 31 March; Q2-Q4
        # notice: the leave left expires on 31 December. The reminder
        # emails were removed, so no page may promise them.
        for url in (reverse("leave_management"),
                    reverse("guide_detail", args=["resturlaub"]),
                    reverse("guide_detail", args=["urlaubsverfall-hinweis"])):
            with self.subTest(url=url):
                response = self.client.get(url)

                self.assertContains(response, "von April bis Dezember")
                self.assertContains(response, "bis zum 31. Dezember nicht "
                                    "genommen wurde")
                self.assertNotContains(response, "erinnert Tagesmappe")

    def test_time_tracking_explains_the_handoff_to_the_steuerberater(self):
        response = self.client.get(reverse("time_tracking"))
        self.assertContains(response, 'id="daten-fuer-steuerberater"')
        self.assertContains(response, "Daten für Ihren Steuerberater")
        # The files named on the page are the ones the export writes
        for name in ["working_hours", "leave", "profiles"]:
            with self.subTest(file=name):
                self.assertContains(response, f"{name}.csv")
                self.assertIn(name, [c.key for c in CATEGORIES])
        self.assertContains(response, f'href="{reverse("data_schema")}"')

    def test_index_payroll_answer_links_to_the_handoff(self):
        response = self.client.get(reverse("index"))
        self.assertContains(
            response,
            f'href="{reverse("time_tracking")}#daten-fuer-steuerberater"')

    def test_index_links_to_the_new_pages(self):
        response = self.client.get(reverse("index"))
        self.assertContains(response, f'href="{reverse("time_tracking")}"')
        self.assertContains(
            response, f'href="{reverse("leave_management")}"')
        self.assertContains(response, reverse(
            "guide_detail", args=["arbeitszeiterfassung-pflicht"]))

    def test_footer_links_to_the_new_pages(self):
        response = self.client.get(reverse("help"))
        footer = response.content.decode().split("<footer")[1]
        for url_name in ["time_tracking", "leave_management", "guide_index"]:
            with self.subTest(page=url_name):
                self.assertIn(f'href="{reverse(url_name)}"', footer)

    def test_sitemap_lists_content_pages_and_guides_with_lastmod(self):
        content = self.client.get(reverse("sitemap")).content.decode()
        for url_name in ["time_tracking", "leave_management", "guide_index"]:
            with self.subTest(page=url_name):
                self.assertIn(f"{reverse(url_name)}</loc>", content)
        for guide in GUIDES:
            with self.subTest(guide=guide.slug):
                path = reverse("guide_detail", args=[guide.slug])
                self.assertIn(
                    f"{path}</loc><lastmod>{guide.modified.isoformat()}"
                    "</lastmod>", content)

    def test_every_sitemap_url_has_a_lastmod(self):
        # Without <lastmod>, crawlers re-read old pages and find changed
        # ones late. Every page in the sitemap needs a date in
        # PAGE_MODIFIED (or in pages/guides.py).
        self.assertEqual(
            set(StaticViewSitemap().items()), set(PAGE_MODIFIED))
        content = self.client.get(reverse("sitemap")).content.decode()
        urls = re.findall(r"<url>(.*?)</url>", content, re.S)
        self.assertEqual(len(urls), len(PAGE_MODIFIED) + len(GUIDES))
        today = timezone.localdate()
        for url in urls:
            with self.subTest(url=url):
                lastmod = re.search(r"<lastmod>(.*?)</lastmod>", url)
                self.assertIsNotNone(lastmod)
                # A real change date, never one in the future
                self.assertLessEqual(
                    datetime.strptime(lastmod.group(1), "%Y-%m-%d").date(),
                    today)

    def test_pages_listing_the_guides_change_with_them(self):
        # The Ratgeber overview and the author page list every guide
        newest = max(guide.modified for guide in GUIDES)
        for item in ["guide_index", "author"]:
            with self.subTest(page=item):
                self.assertGreaterEqual(
                    StaticViewSitemap().lastmod(item), newest)


@override_settings(SITE_URL=CANONICAL_SITE_URL,
                   INDEXNOW_KEY="test-key-1234")
class IndexNowTests(PagesTestBase):

    def ping(self, *args):
        out, err = io.StringIO(), io.StringIO()
        call_command("indexnow_ping", *args, stdout=out, stderr=err)
        return out.getvalue(), err.getvalue()

    def all_urls(self):
        return list(indexnow.sitemap_lastmods())

    def test_key_file_is_served_at_the_root(self):
        response = self.client.get("/test-key-1234.txt")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content.decode(), "test-key-1234")
        self.assertTrue(response["Content-Type"].startswith("text/plain"))

    def test_other_keys_are_not_found(self):
        self.assertEqual(
            self.client.get("/wrong-key-1234.txt").status_code, 404)

    @override_settings(INDEXNOW_KEY="")
    def test_no_key_file_and_no_report_without_a_key(self):
        self.assertEqual(
            self.client.get("/test-key-1234.txt").status_code, 404)
        with patch("pages.indexnow.requests.post") as post:
            out, _err = self.ping()
        post.assert_not_called()
        self.assertIn("INDEXNOW_KEY is not set", out)

    def test_robots_and_llms_txt_still_work(self):
        self.assertEqual(self.client.get("/robots.txt").status_code, 200)
        self.assertEqual(self.client.get("/llms.txt").status_code, 200)

    @override_settings(SITE_URL="http://localhost:8000")
    def test_nothing_is_reported_from_a_development_site(self):
        with patch("pages.indexnow.requests.post") as post:
            self.ping()
        post.assert_not_called()

    def test_first_run_reports_every_page_in_one_post(self):
        with patch("pages.indexnow.requests.post") as post:
            post.return_value.status_code = 200
            out, _err = self.ping()
        post.assert_called_once()
        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["host"], "www.tagesmappe.de")
        self.assertEqual(payload["key"], "test-key-1234")
        self.assertEqual(payload["keyLocation"],
                         f"{CANONICAL_SITE_URL}/test-key-1234.txt")
        self.assertEqual(sorted(payload["urlList"]), sorted(self.all_urls()))
        self.assertIn(f"{CANONICAL_SITE_URL}/ratgeber/resturlaub/",
                      payload["urlList"])
        self.assertIn("Reported", out)

    def test_unchanged_pages_are_not_reported_again(self):
        with patch("pages.indexnow.requests.post") as post:
            post.return_value.status_code = 202
            self.ping()
            post.reset_mock()
            out, _err = self.ping()
        post.assert_not_called()
        self.assertIn("No page changed", out)

    def test_only_the_changed_page_is_reported(self):
        with patch("pages.indexnow.requests.post") as post:
            post.return_value.status_code = 200
            self.ping()
            post.reset_mock()
            changed = dict(PAGE_MODIFIED, help=timezone.localdate()
                           + timedelta(days=1))
            with patch.dict("pages.sitemaps.PAGE_MODIFIED", changed):
                self.ping()
        self.assertEqual(post.call_args.kwargs["json"]["urlList"],
                         [f"{CANONICAL_SITE_URL}{reverse('help')}"])

    def test_failed_report_is_retried_on_the_next_run(self):
        with patch("pages.indexnow.requests.post") as post:
            post.side_effect = requests.ConnectionError("offline")
            _out, err = self.ping()  # must not raise
            self.assertIn("not reachable", err)
            post.side_effect = None
            post.return_value.status_code = 429
            self.ping()
            self.assertFalse(IndexNowSubmission.objects.exists())
            post.return_value.status_code = 200
            self.ping()
        self.assertEqual(IndexNowSubmission.objects.count(),
                         len(self.all_urls()))

    def test_dry_run_lists_pages_without_reporting(self):
        with patch("pages.indexnow.requests.post") as post:
            out, _err = self.ping("--dry-run")
        post.assert_not_called()
        self.assertIn(f"{CANONICAL_SITE_URL}/", out)
        self.assertFalse(IndexNowSubmission.objects.exists())


class GuideTests(PagesTestBase):

    def get(self, guide, **kwargs):
        return self.client.get(
            reverse("guide_detail", args=[guide.slug]), **kwargs)

    def test_slugs_are_unique_and_every_guide_has_a_template(self):
        slugs = [guide.slug for guide in GUIDES]
        self.assertEqual(len(slugs), len(set(slugs)))
        for guide in GUIDES:
            with self.subTest(guide=guide.slug):
                response = self.get(guide)
                self.assertEqual(response.status_code, 200)
                self.assertTemplateUsed(response, guide.template)

    def test_unknown_guide_is_404(self):
        self.assertIsNone(get_guide("gibt-es-nicht"))
        response = self.client.get(
            reverse("guide_detail", args=["gibt-es-nicht"]))
        self.assertEqual(response.status_code, 404)

    def test_index_lists_every_guide(self):
        response = self.client.get(reverse("guide_index"))
        for guide in GUIDES:
            with self.subTest(guide=guide.slug):
                self.assertContains(
                    response, reverse("guide_detail", args=[guide.slug]))
                self.assertContains(response, guide.title)

    def test_guide_layout(self):
        for guide in GUIDES:
            with self.subTest(guide=guide.slug):
                response = self.get(guide)
                self.assertContains(response, 'lang="de"')
                self.assertContains(response, f"<h1>{guide.title}</h1>",
                                    html=False)
                self.assertContains(response, 'class="guide-summary"')
                self.assertContains(
                    response,
                    f'<time datetime="{guide.modified.isoformat()}">')
                self.assertContains(response, "ersetzt keine Rechtsberatung")
                self.assertRegex(
                    response.content.decode(),
                    r"https://www\.(gesetze-im-internet|bundesarbeitsgericht)"
                    r"\.de/")
                for other in GUIDES:
                    if other != guide:
                        self.assertContains(
                            response,
                            reverse("guide_detail", args=[other.slug]))

    def test_answer_comes_first(self):
        # Search engines and AI assistants quote the top of the page. The
        # first paragraph after the H1 is the short answer, 40-60 words;
        # the byline and the context come after it.
        for guide in GUIDES:
            with self.subTest(guide=guide.slug):
                html = self.get(guide).content.decode()
                after_h1 = html.split("</h1>", 1)[1]
                first = re.match(
                    r'\s*<div class="guide-summary">\s*<p[^>]*>(.*?)</p>',
                    after_h1, re.S)
                self.assertIsNotNone(first)
                text = re.sub(r"<[^>]+>", " ", first.group(1))
                self.assertGreaterEqual(len(text.split()), 40)
                self.assertLessEqual(len(text.split()), 60)
                self.assertLess(after_h1.index('class="guide-summary"'),
                                after_h1.index('class="small guide-date"'))

    def test_guides_are_not_thin(self):
        # A guide under 800 words usually answers only part of the
        # question: extend it with examples, numbers and edge cases.
        for guide in GUIDES:
            with self.subTest(guide=guide.slug):
                html = self.get(guide).content.decode()
                article = re.search(
                    r"<article.*?</article>", html, re.S).group(0)
                text = re.sub(r"<[^>]+>", " ", article)
                self.assertGreaterEqual(
                    len(re.findall(r"\w[\w-]*", text)), 800)

    def test_long_questions_get_a_shorter_page_title(self):
        guide = get_guide("arbeitszeit-pausen")
        html = self.get(guide).content.decode()
        self.assertIn(f"<title>{guide.page_title} - Tagesmappe</title>", html)
        self.assertNotEqual(guide.page_title, guide.title)
        # The H1 and the Article headline keep the full question
        self.assertIn(f"<h1>{guide.title}</h1>", html)

    def test_guides_stay_german_for_english_users(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en"
        response = self.get(GUIDES[0])
        self.assertContains(response, "Rechtsgrundlagen")
        with translation.override("de"):
            german_date = date_format(GUIDES[0].modified, "j. F Y")
        self.assertContains(response, german_date)

    @override_settings(SITE_URL=CANONICAL_SITE_URL)
    def test_article_and_breadcrumb_structured_data(self):
        guide = GUIDES[0]
        path = reverse("guide_detail", args=[guide.slug])
        blocks = json_ld_blocks(self.get(guide))
        [article] = [b for b in blocks if b["@type"] == "Article"]
        self.assertEqual(article["headline"], guide.title)
        self.assertEqual(article["inLanguage"], "de")
        self.assertEqual(article["url"], f"{CANONICAL_SITE_URL}{path}")
        self.assertEqual(article["dateModified"], guide.modified.isoformat())
        self.assertEqual(
            article["datePublished"], guide.published.isoformat())
        [breadcrumbs] = [b for b in blocks if b["@type"] == "BreadcrumbList"]
        self.assertEqual(
            [(item["position"], item["name"], item["item"])
             for item in breadcrumbs["itemListElement"]],
            [(1, "Startseite", f"{CANONICAL_SITE_URL}/"),
             (2, "Ratgeber", f"{CANONICAL_SITE_URL}/ratgeber/"),
             (3, guide.title, f"{CANONICAL_SITE_URL}{path}")])


# ------------------------------------------------- Trust: about page

EXAMPLE_FOUNDER_PROFILES = [
    ("LinkedIn", "https://www.linkedin.com/in/example"),
    ("GitHub", "https://github.com/example-person"),
]


def founder_node(response) -> dict:
    """The founder Person of the Organization in a page's JSON-LD graph."""
    [graph] = [b for b in json_ld_blocks(response) if "@graph" in b]
    [organization] = [n for n in graph["@graph"]
                      if n["@type"] == "Organization"]
    return organization["founder"]


class AboutPageTests(PagesTestBase):

    def get_parts(self):
        """The about page as (visible content above the footer, footer)."""
        response = self.client.get(reverse("about"))
        html = re.sub(r"<script.*?</script>", "",
                      response.content.decode(), flags=re.S)
        content, footer = html.split("<footer", 1)
        return response, content, footer

    def test_url_and_template(self):
        self.assertEqual(reverse("about"), "/ueber-uns/")
        response = self.client.get(reverse("about"))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "pages/ueber_uns.html")

    def test_names_the_founder_and_contacts(self):
        # On the page itself, not only in the JSON-LD or the footer
        _response, content, _footer = self.get_parts()
        self.assertIn(get_founder().name, content)
        self.assertIn("mailto:info@tagesmappe.de", content)
        self.assertIn("mailto:support@tagesmappe.de", content)

    def test_linked_in_the_footer(self):
        footer = self.client.get(
            reverse("help")).content.decode().split("<footer")[1]
        self.assertIn(f'href="{reverse("about")}"', footer)

    @override_settings(SITE_URL=CANONICAL_SITE_URL)
    def test_structured_data_names_the_founder(self):
        response = self.client.get(reverse("about"))
        [graph] = [b for b in json_ld_blocks(response) if "@graph" in b]
        nodes = {node["@type"]: node for node in graph["@graph"]}
        organization, about = nodes["Organization"], nodes["AboutPage"]
        self.assertEqual(about["url"], f"{CANONICAL_SITE_URL}/ueber-uns/")
        # A top-level Organization, not only one nested in the AboutPage
        self.assertEqual(
            organization["@id"], f"{CANONICAL_SITE_URL}/#organization")
        self.assertEqual(about["mainEntity"], {"@id": organization["@id"]})
        self.assertTrue(organization["email"])
        self.assertEqual(organization["founder"]["@type"], "Person")
        self.assertEqual(organization["founder"]["name"], get_founder().name)

    def test_home_organization_names_the_founder(self):
        founder = founder_node(self.client.get(reverse("index")))
        self.assertEqual(founder["name"], get_founder().name)

    @patch("pages.founder.FOUNDER_PROFILES", [])
    @patch("pages.founder.FOUNDER_PHOTO", "")
    def test_no_photo_or_profile_links_until_they_exist(self):
        response, content, footer = self.get_parts()
        self.assertNotIn("founder-photo", content)
        self.assertNotIn('rel="noopener me"', content)
        # The footer links the name to the about page instead
        self.assertRegex(
            footer,
            rf'href="{reverse("about")}"\s*>{re.escape(get_founder().name)}'
            '</a>')
        founder = founder_node(response)
        self.assertNotIn("image", founder)
        self.assertNotIn("sameAs", founder)

    @override_settings(SITE_URL=CANONICAL_SITE_URL)
    @patch("pages.founder.FOUNDER_PROFILES", EXAMPLE_FOUNDER_PROFILES)
    @patch("pages.founder.FOUNDER_PHOTO", "images/logo.webp")
    def test_photo_and_profile_links_once_set(self):
        response, content, footer = self.get_parts()
        self.assertIn('class="founder-photo', content)
        self.assertIn(f'alt="{get_founder().name}"', content)
        urls = [url for _label, url in EXAMPLE_FOUNDER_PROFILES]
        for url in urls:
            with self.subTest(url=url):
                self.assertIn(f'href="{url}"', content)
        # The footer links the name to the main (first) profile
        self.assertIn(f'href="{urls[0]}"', footer)
        founder = founder_node(response)
        self.assertEqual(founder["sameAs"], urls)
        self.assertTrue(founder["image"].startswith(CANONICAL_SITE_URL))

    def test_founder_photo_file_exists_when_set(self):
        # A missing static file is a 500 error in production
        from pages.founder import FOUNDER_PHOTO
        if FOUNDER_PHOTO:
            self.assertIsNotNone(finders.find(FOUNDER_PHOTO))


# ------------------------------------------- Authorship: the guides' author

class AuthorPageTests(PagesTestBase):
    """
    The guides name a person as their author (audit a_author_schema) and
    link to that person's page on this site (audit a_author_page).
    """

    def test_url_and_template(self):
        self.assertEqual(reverse("author"), "/autor/gary-burke/")
        response = self.client.get(reverse("author"))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "pages/autor.html")

    def test_names_the_author_and_lists_every_guide(self):
        founder = get_founder()
        html = self.client.get(reverse("author")).content.decode()
        content = html.split("<footer")[0]
        h1 = re.search(r"<h1.*?</h1>", content, re.S).group(0)
        self.assertIn(founder.name, h1)
        for profile in founder.profiles:
            with self.subTest(profile=profile.label):
                self.assertIn(f'href="{profile.url}"', content)
        for guide in GUIDES:
            with self.subTest(guide=guide.slug):
                self.assertIn(
                    f'href="{reverse("guide_detail", args=[guide.slug])}"',
                    content)
        self.assertIn(f'href="{reverse("about")}"', content)

    def test_stays_german_for_english_users(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en"
        html = self.client.get(reverse("author")).content.decode()
        self.assertRegex(html, r'<section[^>]*\slang="de"')
        with translation.override("de"):
            german_date = date_format(GUIDES[0].modified, "j. F Y")
        self.assertIn(german_date, html)

    def test_every_guide_has_a_byline_linking_the_author_page(self):
        founder = get_founder()
        byline = (rf'<a href="{re.escape(reverse("author"))}" rel="author"'
                  rf'[^>]*>{re.escape(founder.name)}</a>')
        for guide in GUIDES:
            with self.subTest(guide=guide.slug):
                html = self.client.get(reverse(
                    "guide_detail", args=[guide.slug])).content.decode()
                self.assertRegex(html, byline)
                self.assertIn(
                    f'<meta name="author" content="{founder.name}">', html)

    def test_other_pages_keep_the_company_as_meta_author(self):
        response = self.client.get(reverse("about"))
        self.assertContains(
            response, '<meta name="author" content="Tagesmappe">')

    @override_settings(SITE_URL=CANONICAL_SITE_URL)
    def test_article_author_is_the_person_of_the_author_page(self):
        founder = get_founder()
        author_url = f"{CANONICAL_SITE_URL}{reverse('author')}"
        [profile_page] = [
            b for b in json_ld_blocks(self.client.get(reverse("author")))
            if b["@type"] == "ProfilePage"]
        self.assertEqual(profile_page["url"], author_url)
        person = profile_page["mainEntity"]
        self.assertEqual(person["@type"], "Person")
        self.assertEqual(person["@id"], f"{author_url}#person")
        self.assertEqual(person["name"], founder.name)
        self.assertEqual(person["url"], author_url)
        self.assertTrue(person["jobTitle"])
        self.assertEqual(
            person["worksFor"]["@id"], f"{CANONICAL_SITE_URL}/#organization")
        self.assertEqual(
            person.get("sameAs", []), [p.url for p in founder.profiles])
        for guide in GUIDES:
            with self.subTest(guide=guide.slug):
                [article] = [
                    b for b in json_ld_blocks(self.client.get(
                        reverse("guide_detail", args=[guide.slug])))
                    if b["@type"] == "Article"]
                # The same person, not the company
                self.assertEqual(article["author"], person)
                self.assertEqual(
                    article["publisher"]["@type"], "Organization")


# ----------------------------------------- Authorship: company profiles

COMPANY_PROFILES = [
    ("LinkedIn", "https://www.linkedin.com/company/example"),
    ("GitHub", "https://github.com/example"),
    ("X", "https://x.com/example"),
]


def organizations_in(response) -> list[dict]:
    """Every Organization node of a page's JSON-LD, nested ones too."""
    found = []

    def walk(value):
        if isinstance(value, dict):
            if value.get("@type") == "Organization":
                found.append(value)
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(json_ld_blocks(response))
    return found


class CompanyProfileTests(PagesTestBase):

    def pages_with_an_organization(self):
        guide = GUIDES[0]
        return [reverse("index"), reverse("about"), reverse("author"),
                reverse("guide_detail", args=[guide.slug])]

    @patch("pages.company.COMPANY_PROFILES", [])
    def test_no_same_as_until_profiles_exist(self):
        for path in self.pages_with_an_organization():
            with self.subTest(path=path):
                organizations = organizations_in(self.client.get(path))
                self.assertTrue(organizations)
                for organization in organizations:
                    self.assertNotIn("sameAs", organization)

    @patch("pages.company.COMPANY_PROFILES", COMPANY_PROFILES)
    def test_every_organization_lists_the_company_profiles(self):
        urls = [url for _label, url in COMPANY_PROFILES]
        for path in self.pages_with_an_organization():
            with self.subTest(path=path):
                for organization in organizations_in(self.client.get(path)):
                    self.assertEqual(organization["sameAs"], urls)

    @patch("pages.company.COMPANY_PROFILES", COMPANY_PROFILES)
    def test_footer_links_the_same_profiles(self):
        # sameAs only says what the page shows
        footer = self.client.get(
            reverse("help")).content.decode().split("<footer")[1]
        for label, url in COMPANY_PROFILES:
            with self.subTest(profile=label):
                self.assertRegex(
                    footer,
                    rf'<a href="{re.escape(url)}"[^>]*>{re.escape(label)}</a>')

    def test_footer_shows_generic_social_links_without_same_as(self):
        # Portfolio project: no company profiles, so the footer shows
        # generic home pages (not rel="me") and nothing goes into sameAs.
        # The founder's LinkedIn stays.
        response = self.client.get(reverse("help"))
        footer = response.content.decode().split("<footer")[1]
        for label, url in (("YouTube", "https://www.youtube.com/"),
                           ("Facebook", "https://www.facebook.com/"),
                           ("Instagram", "https://www.instagram.com/")):
            with self.subTest(link=label):
                self.assertIn(
                    f'<a href="{url}" target="_blank" rel="noopener">'
                    f'{label}</a>', footer)
        self.assertIn(get_founder().profile_url, footer)
        self.assertTrue(
            get_founder().profile_url.startswith("https://www.linkedin.com/"))
        for organization in organizations_in(response):
            self.assertNotIn("sameAs", organization)

    def test_company_profiles_are_not_the_founders(self):
        from pages.company import COMPANY_PROFILES as profiles
        founder_urls = {p.url for p in get_founder().profiles}
        for _label, url in profiles:
            with self.subTest(url=url):
                self.assertNotIn(url, founder_urls)
                self.assertTrue(url.startswith("https://"))


class ErrorPageTests(PagesTestBase):

    def get_server_error(self):
        # A view that raises: Django answers with handler500
        self.client.raise_request_exception = False
        with patch("pages.views.render", side_effect=RuntimeError), \
                self.assertLogs("django.request", level="ERROR"):
            return self.client.get(reverse("help"))

    def test_rendered_in_german(self):
        not_found = self.client.get("/does-not-exist/")
        server_error = self.get_server_error()

        for response, status, alt in (
            (not_found, 404, "Eine Hand schaltet einen goldenen Wecker aus"),
            (server_error, 500, "Drei Server-Tower in blauem Licht"),
        ):
            with self.subTest(status=status):
                self.assertContains(
                    response, ">Startseite</a>", status_code=status)
                self.assertContains(
                    response, f'alt="{alt}"', status_code=status)

    def test_rendered_in_english(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en"
        not_found = self.client.get("/does-not-exist/")
        server_error = self.get_server_error()

        for response, status, alt in (
            (not_found, 404, "A hand switching off a gold alarm clock"),
            (server_error, 500, "Three tower servers in blue light"),
        ):
            with self.subTest(status=status):
                self.assertContains(response, ">Home</a>", status_code=status)
                self.assertContains(
                    response, f'alt="{alt}"', status_code=status)
                self.assertNotContains(
                    response, "Startseite", status_code=status)
        self.assertContains(
            server_error, 'h4">The requested page cannot be displayed',
            status_code=500)
