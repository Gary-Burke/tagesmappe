# legal/tests.py
import re
from unittest import mock

from django.conf import settings
from django.contrib import admin
from django.contrib.auth.models import User
from django.db.models import ProtectedError
from django.template.loader import get_template, render_to_string
from django.test import (
    RequestFactory, SimpleTestCase, TestCase, override_settings)
from django.urls import reverse
from django.utils import timezone, translation

from attendance.models import Leave
from profiles.forms import get_subdivision_choices

from . import utils
from .admin import ConsentArchiveAdmin
from .forms import ConsentForm
from .models import (
    LegalTextSnapshot,
    ConsentRecord,
    ConsentArchive
)


# Prevents the 301 redirect to https that SECURE_SSL_REDIRECT would cause
# in the test client when DEVELOPMENT is not set.
NO_HTTPS_REDIRECT = override_settings(SECURE_SSL_REDIRECT=False)

# The version line of our legal texts. Only the format is checked, so a
# new version needs no test change.
OWN_VERSION = r"Version \d+\.\d+ - Stand \d{2}\.\d{2}\.\d{4}"


class ExtractTextTests(SimpleTestCase):

    def test_head_content_is_ignored(self):
        text = utils.extract_text(
            "<html><head><title>Titel</title><style>p{color:red}</style>"
            "</head><body><h1>Datenschutz</h1><p>Text</p></body></html>")
        self.assertNotIn("Titel", text)
        self.assertNotIn("color:red", text)

    def test_html_comments_are_ignored(self):
        # The templates explain themselves in HTML comments
        text = utils.extract_text(
            "<!-- Our own text: no template tags --><p>Text</p>"
            "<!-- end -->")
        self.assertEqual(text, "Text")

    def test_line_endings_and_whitespace_do_not_change_hash(self):
        a = utils.extract_text("<p>Ein   Satz</p>\r\n<p>Zweiter</p>")
        b = utils.extract_text("<p>Ein Satz</p>\n\n<p>Zweiter</p>")
        self.assertEqual(utils.sha256_text(a), utils.sha256_text(b))

    def test_changed_text_changes_hash(self):
        a = utils.extract_text("<p>Alt</p>")
        b = utils.extract_text("<p>Neu</p>")
        self.assertNotEqual(utils.sha256_text(a), utils.sha256_text(b))

    def test_known_input_keeps_its_hash(self):
        # Stored ConsentRecord hashes must stay reproducible. If this
        # fails, extraction or normalisation changed and every hash stored
        # so far no longer matches what the code would compute today.
        html = (
            "<html><head><title>T</title><script>var x=1;</script></head>"
            "<body><h1>Überschrift</h1>"
            "<p>Ein&nbsp;<strong>fetter</strong>   Satz.</p>"
            "<ul><li>Eins</li><li>Zwei</li></ul></body></html>"
        )
        text = utils.extract_text(html)
        self.assertEqual(text, "Überschrift\nEin fetter Satz.\nEins\nZwei")
        self.assertEqual(
            utils.sha256_text(text),
            "cc691967c18479e05b849f8df089965b32da473802e2bc8ce753d351ab36eb2a")

    def test_nbsp_and_lone_carriage_return_do_not_change_hash(self):
        a = utils.extract_text("<p>Ein&nbsp;Satz</p>\r<p>Zweiter</p>")
        b = utils.extract_text("<p>Ein Satz</p>\n<p>Zweiter</p>")
        self.assertEqual(a, b)

    def test_blocks_split_lines_inline_tags_do_not(self):
        text = utils.extract_text(
            "<p>Ein <strong>fetter</strong> Satz</p><p>Zwei</p>")
        self.assertEqual(text, "Ein fetter Satz\nZwei")

    def test_script_and_style_in_body_are_ignored(self):
        text = utils.extract_text(
            "<body><p>Text</p><script>alert(1)</script>"
            "<style>p{}</style></body>")
        self.assertEqual(text, "Text")


class SnapshotTests(TestCase):

    def test_new_text_is_stored_and_logged_once(self):
        with self.assertLogs("legal.utils", level="INFO"):
            first = utils.snapshot_text("agb", "Ein Text")
        with self.assertNoLogs("legal.utils", level="INFO"):
            second = utils.snapshot_text("agb", "Ein Text")

        self.assertEqual(first, second)
        snapshot = LegalTextSnapshot.objects.get()
        self.assertEqual(snapshot.text, "Ein Text")
        self.assertEqual(snapshot.text_hash, utils.sha256_text("Ein Text"))


class LocalDocTests(TestCase):
    """agb, gdpr and avv are hashed from our templates."""

    def doc_text(self, doc_type):
        source = get_template(utils.LOCAL_DOCS[doc_type]).template.source
        return utils.extract_text(source)

    def test_every_local_doc_is_snapshotted_with_a_stable_hash(self):
        for doc_type in utils.LOCAL_DOCS:
            with self.subTest(doc_type=doc_type):
                first = utils.local_doc_hash(doc_type)
                second = utils.local_doc_hash(doc_type)
                self.assertEqual(first, second)
                self.assertEqual(len(first), 64)
                snapshot = LegalTextSnapshot.objects.get(text_hash=first)
                self.assertEqual(snapshot.doc_type, doc_type)

    def test_local_docs_have_different_hashes(self):
        hashes = {utils.local_doc_hash(d) for d in utils.LOCAL_DOCS}
        self.assertEqual(len(hashes), len(utils.LOCAL_DOCS))

    def test_every_local_doc_starts_with_title_and_version(self):
        titles = {
            "agb": "Allgemeine Geschäftsbedingungen (AGB)",
            "gdpr": "Datenschutzerklärung",
            "avv": "Vertrag über die Auftragsverarbeitung "
                   "personenbezogener Daten",
        }
        self.assertEqual(set(titles), set(utils.LOCAL_DOCS))
        for doc_type, title in titles.items():
            text = LegalTextSnapshot.objects.get(
                text_hash=utils.local_doc_hash(doc_type)).text
            with self.subTest(doc_type=doc_type):
                first, second = text.split("\n")[:2]
                self.assertEqual(first, title)
                self.assertRegex(second, OWN_VERSION)

    def test_privacy_policy_is_one_document(self):
        # The former "Ergänzende Datenschutzhinweise" are merged into it
        text = self.doc_text("gdpr")
        self.assertNotIn("Ergänzende", text)
        self.assertTrue(text.startswith("Datenschutzerklärung\n"))
        self.assertEqual(len(re.findall(OWN_VERSION, text)), 1)
        self.assertIn("Sentry", text)

    def test_agb_have_the_provider_switching_rules(self):
        # Data Act (EU 2023/2854), Chapter VI: switching is part of the AGB
        text = " ".join(self.doc_text("agb").split())
        self.assertIn("§ 10 Anbieterwechsel und Datenübertragung", text)
        self.assertIn("Verordnung (EU) 2023/2854", text)
        self.assertIn("www.tagesmappe.de/data-schema/", text)

    def test_agb_are_for_businesses_only(self):
        text = " ".join(self.doc_text("agb").split())
        self.assertIn("ausschließlich an Unternehmer im Sinne des § 14 BGB",
                      text)
        # No consumer clauses: no right of withdrawal, no consumer law
        self.assertNotIn("Widerruf", text)
        self.assertNotIn("Verbraucherschlichtung", text)

    def test_resolve_consent_hashes_covers_all_documents(self):
        hashes = utils.resolve_consent_hashes(["agb", "gdpr", "avv", "b2b"])
        for doc_type in utils.LOCAL_DOCS:
            self.assertEqual(hashes[doc_type], utils.local_doc_hash(doc_type))
        self.assertEqual(hashes["b2b"], utils.b2b_hash())

    def test_unknown_doc_type_is_rejected(self):
        # service and gdpr_supplement were consented to separately before
        for doc_type in ("nope", "service", "gdpr_supplement"):
            with self.subTest(doc_type=doc_type):
                with self.assertRaises(utils.LegalTextError):
                    utils.resolve_consent_hashes([doc_type])

    def test_missing_template_is_reported(self):
        with mock.patch.dict(utils.LOCAL_DOCS, {"avv": "legal/missing.html"}):
            with self.assertRaises(utils.LegalTextError):
                utils.local_doc_hash("avv")

    def test_hashed_text_is_the_text_the_page_shows(self):
        # The template source is hashed, not the rendered page. Any
        # template tag, variable or {# #} comment would make them differ.
        # HTML comments are fine: they are not part of the text.
        for doc_type, template_name in utils.LOCAL_DOCS.items():
            with self.subTest(doc_type=doc_type):
                source = get_template(template_name).template.source
                self.assertEqual(
                    utils.extract_text(render_to_string(template_name)),
                    utils.extract_text(source))


class LegalTextsMatchSettingsTests(SimpleTestCase):
    """
    The legal texts are hashed or versioned as written, so numbers cannot
    come from settings. These tests fail when a setting and its legal text
    drift.
    """

    def text(self, template_name):
        source = get_template(template_name).template.source
        return " ".join(utils.extract_text(source).split())

    def test_service_description_matches_trial_and_lock_settings(self):
        text = self.text("legal/service_description_text.html")
        self.assertIn(
            f"{settings.TRIAL_DAYS} Tage lang kostenlos testen, mit dem "
            f"Inhaber und bis zu {settings.TRIAL_MAX_SEATS} Mitarbeitern",
            text)
        self.assertIn(
            f"Der Lesemodus dauert mindestens {settings.LOCKED_PERIOD_DAYS} "
            "Tage", text)
        self.assertIn(
            f"Nach Ablauf der {settings.LOCKED_PERIOD_DAYS} Tage", text)

    def test_service_description_names_both_expiry_deadlines(self):
        text = self.text("legal/service_description_text.html")
        self.assertIn(
            "übertragenen Resturlaub, der bis zum 31. März nicht genommen "
            "wurde, bei einem Hinweis von Januar bis März", text)
        self.assertIn(
            "Urlaub, der bis zum 31. Dezember nicht genommen wurde, bei "
            "einem Hinweis von April bis Dezember", text)
        # The reminder emails were removed: none may be promised
        self.assertNotIn("erinnert Tagesmappe", text)

    def test_service_description_says_who_answers_for_the_notice(self):
        text = self.text("legal/service_description_text.html")
        self.assertIn(
            "zieht Tagesmappe nur ab, wenn der Inhaber oder ein Admin für die "
            "betroffene Person bestätigt hat", text)
        self.assertIn("Der Urlaub des Inhabers selbst verfällt in "
                      "Tagesmappe nicht", text)
        self.assertIn("allein der Kunde verantwortlich", text)

    def test_avv_names_both_expiry_deadlines(self):
        text = self.text(utils.LOCAL_DOCS["avv"])
        self.assertIn(
            "Bestätigung des Hinweises auf den Verfall von Urlaub "
            "(übertragener Resturlaub zum 31. März, Jahresurlaub zum "
            "31. Dezember)", text)
        self.assertIn("Verfallstag 31. März oder 31. Dezember", text)

    def test_privacy_policy_matches_retention_settings(self):
        text = self.text(utils.LOCAL_DOCS["gdpr"])
        self.assertIn(
            f"Mindestens {settings.LOCKED_PERIOD_DAYS} Tage lang können die "
            "Daten eingesehen", text)
        self.assertIn(
            f"frühestens {settings.LOCKED_PERIOD_DAYS} Tage nach Beginn des "
            "Schreibschutzes", text)
        self.assertIn(
            f"länger als {settings.LOCKED_PERIOD_DAYS} Tage schreibgeschützt",
            text)
        self.assertIn(
            f"Protokolle, die älter als {settings.LOGIN_LOG_RETENTION_DAYS} "
            "Tage sind, löschen wir bei der nächsten Bereinigung", text)
        self.assertIn(
            "gegebenenfalls die letzte Anmeldung mehr als "
            f"{settings.INCOMPLETE_SIGNUP_RETENTION_DAYS} Tage zurück", text)
        self.assertEqual(settings.CONSENT_ARCHIVE_RETENTION_DAYS, 3 * 365)
        self.assertIn("drei Jahre nach dem Ende des Kalenderjahres", text)

    def test_privacy_policy_matches_sentry_sample_rate(self):
        text = self.text(utils.LOCAL_DOCS["gdpr"])
        percent = round(settings.SENTRY_TRACES_SAMPLE_RATE * 100)
        self.assertIn(f"etwa {percent} % der Anfragen", text)

    def test_agb_match_the_read_only_period(self):
        text = self.text(utils.LOCAL_DOCS["agb"])
        self.assertIn(
            "wechselt das Konto in einen Lesemodus, der mindestens "
            f"{settings.LOCKED_PERIOD_DAYS} Tage dauert", text)
        # The read-only period is the Data Act retrieval period, which
        # must be at least 30 days (Art. 25(2)(g) of EU 2023/2854)
        self.assertGreaterEqual(settings.LOCKED_PERIOD_DAYS, 30)
        self.assertIn(
            "Die Frist für den Datenabruf beträgt "
            f"{settings.LOCKED_PERIOD_DAYS} Tage", text)

    def test_avv_matches_retention_settings(self):
        text = self.text(utils.LOCAL_DOCS["avv"])
        self.assertIn(
            f"länger als {settings.LOCKED_PERIOD_DAYS} Tage gesperrt", text)
        self.assertIn(
            f"älter als {settings.LOGIN_LOG_RETENTION_DAYS} Tage nach dem "
            "jeweiligen Ereignis", text)

    def test_no_text_promises_a_scheduled_run(self):
        # Nothing is scheduled on Heroku: deletion happens on request or in
        # a clean-up run started by hand ("Bereinigung").
        for name in ("legal/service_description_text.html",
                     *utils.LOCAL_DOCS.values()):
            text = self.text(name)
            for phrase in ("täglichen Löschlauf", "täglichen Routine",
                           "Täglich sperrt", "nächtlichen Lauf",
                           "automatisierten Lauf", "Scalingo",
                           "Frankreichs"):
                with self.subTest(name=name, phrase=phrase):
                    self.assertNotIn(phrase, text)

    def test_privacy_policy_and_avv_name_the_hosting(self):
        for name in (utils.LOCAL_DOCS["gdpr"], utils.LOCAL_DOCS["avv"]):
            text = self.text(name)
            for phrase in ("Heroku", "Salesforce, Inc.", "Neon",
                           "Databricks, Inc.", "Frankfurt am Main",
                           "6 Stunden"):
                with self.subTest(name=name, phrase=phrase):
                    self.assertIn(phrase, text)

    def test_cookie_table_matches_django_defaults(self):
        # gdpr_text.html: sessionid up to 14 days, csrftoken up to 1 year,
        # django_language until the browser is closed.
        self.assertEqual(settings.SESSION_COOKIE_AGE, 14 * 24 * 3600)
        self.assertEqual(settings.CSRF_COOKIE_AGE, 52 * 7 * 24 * 3600)
        self.assertEqual(settings.SESSION_COOKIE_NAME, "sessionid")
        self.assertEqual(settings.CSRF_COOKIE_NAME, "csrftoken")
        self.assertEqual(settings.LANGUAGE_COOKIE_NAME, "django_language")
        self.assertIsNone(settings.LANGUAGE_COOKIE_AGE)

        text = self.text(utils.LOCAL_DOCS["gdpr"])
        self.assertIn(
            "sessionid Hält Sie nach der Anmeldung angemeldet. ", text)
        self.assertIn("oder eine geöffnete Einladung. Längstens 14 Tage", text)
        self.assertIn("csrftoken Schutz vor gefälschten Formularaufrufen. "
                      "Bis zu 1 Jahr", text)
        self.assertIn("django_language", text)
        self.assertIn("Bis zum Schließen des Browsers", text)

    def test_privacy_policy_names_the_portfolio_notice_storage(self):
        script = (settings.BASE_DIR / "static" / "js" / "base.js").read_text()
        key = re.search(
            r'PORTFOLIO_NOTICE_KEY = "([^"]+)"', script).group(1)
        text = self.text(utils.LOCAL_DOCS["gdpr"])
        self.assertIn(
            f"{key} (Sitzungsspeicher des Browsers, kein Cookie)", text)
        self.assertIn("Bis zum Schließen des Browser-Tabs", text)
        # base.js uses sessionStorage, not localStorage or cookies
        self.assertIn("sessionStorage.setItem(PORTFOLIO_NOTICE_KEY", script)
        self.assertNotIn("localStorage", script)
        self.assertNotIn("document.cookie", script)

    def test_avv_no_fee_for_switching(self):
        text = self.text(utils.LOCAL_DOCS["avv"])
        self.assertIn("hierfür wird keine Vergütung berechnet", text)


class AdminRoleLegalTextTests(SimpleTestCase):
    """The legal texts must describe who sees sick leave: owner and admins."""

    def text(self, template_name):
        source = get_template(template_name).template.source
        return " ".join(utils.extract_text(source).split())

    def test_service_description_names_the_admin_rights(self):
        text = self.text("legal/service_description_text.html")
        self.assertIn("Rollen „Inhaber“, „Admin“ und „Mitarbeiter“", text)
        self.assertIn("sehen nur der Inhaber, die Admins und die betroffene "
                      "Person selbst", text)
        self.assertIn("Admins stehen in der Testphase nicht zur Verfügung",
                      text)

    def test_avv_requires_authorisation_for_admins(self):
        text = self.text(utils.LOCAL_DOCS["avv"])
        self.assertIn("Rolle (Inhaber/Admin/Mitarbeiter)", text)
        self.assertIn("vergibt die Rollen „Inhaber“ und „Admin“ nur an "
                      "Personen, die zur Kenntnis von Gesundheitsdaten", text)
        self.assertIn("(Inhaber, Admin, Mitarbeiter)", text)

    def test_privacy_policy_names_the_admins(self):
        text = self.text(utils.LOCAL_DOCS["gdpr"])
        self.assertIn("die vom Inhaber ernannten Admins und die betroffene "
                      "Person selbst", text)


class LeaveCategoryLegalTextTests(SimpleTestCase):
    """
    The legal texts must name every leave category and say that no
    totals are calculated for the absences other than annual leave.
    """

    def text(self, template_name):
        source = get_template(template_name).template.source
        return " ".join(utils.extract_text(source).split())

    def test_every_leave_category_is_named(self):
        with translation.override("de"):
            categories = [str(label) for label in Leave.Category.labels]
        for template_name in (utils.LOCAL_DOCS["avv"],
                              "legal/service_description_text.html"):
            text = self.text(template_name)
            for category in categories:
                with self.subTest(template=template_name, category=category):
                    self.assertIn(category, text)

    def test_no_totals_for_absences_other_than_annual_leave(self):
        for template_name in (utils.LOCAL_DOCS["avv"],
                              utils.LOCAL_DOCS["gdpr"],
                              "legal/service_description_text.html"):
            with self.subTest(template=template_name):
                self.assertIn(
                    "Summen oder Auswertungen", self.text(template_name))


class LegalTemplateMarkupTests(SimpleTestCase):

    TEMPLATES = (
        "legal/agb_text.html",
        "legal/gdpr_text.html",
        "legal/impressum_text.html",
        "legal/avv_text.html",
        "legal/service_description_text.html",
    )

    def test_void_elements_have_no_trailing_slash(self):
        # The HTML checker flags "<br />": write <br> and <img ...>
        # without the slash.
        for template_name in self.TEMPLATES:
            with self.subTest(template=template_name):
                source = get_template(template_name).template.source
                self.assertNotIn("/>", source)


class NoThirdPartyLegalTextTests(SimpleTestCase):
    """
    The legal texts are our own. The IT-Recht Kanzlei subscription was
    cancelled, so neither their text, logo, links nor markup may come back.
    """

    def test_no_it_recht_kanzlei_reference(self):
        for template_name in LegalTemplateMarkupTests.TEMPLATES:
            with self.subTest(template=template_name):
                source = get_template(template_name).template.source.lower()
                for marker in ("it-recht", "itkanzlei", "itrk-"):
                    self.assertNotIn(marker, source)


class B2BTests(TestCase):
    def test_b2b_text_is_snapshotted_and_hash_is_stable(self):
        first = utils.b2b_hash()
        second = utils.b2b_hash()
        self.assertEqual(first, second)
        snapshot = LegalTextSnapshot.objects.get(text_hash=first)
        self.assertEqual(snapshot.doc_type, "b2b")
        self.assertIn("B2B", snapshot.text)
        self.assertEqual(LegalTextSnapshot.objects.count(), 1)

    def test_b2b_text_is_hashed_in_the_active_language(self):
        # Also fails if the msgid drifts from the .po entry: English
        # would then fall back to the German text.
        with translation.override("de"):
            german = utils.b2b_hash()
        with translation.override("en"):
            english = utils.b2b_hash()

        self.assertNotEqual(german, english)
        english_text = LegalTextSnapshot.objects.get(text_hash=english).text
        self.assertTrue(english_text.startswith("I declare"))
        self.assertEqual(LegalTextSnapshot.objects.count(), 2)


class ConsentFormTests(SimpleTestCase):
    FIELDS = ("agb", "datenschutz", "av_vertrag", "b2b")
    ERRORS = {
        "de": {
            "agb": "Sie müssen die AGB akzeptieren.",
            "datenschutz": "Sie müssen die Datenschutzerklärung akzeptieren.",
            "av_vertrag": "Sie müssen den AV-Vertrag akzeptieren.",
            "b2b": "Bitte bestätigen Sie die Nutzung für gewerbliche oder "
                   "selbstständige berufliche Zwecke.",
        },
        "en": {
            "agb": "You must accept the Terms and Conditions.",
            "datenschutz": "You must accept the Privacy Policy.",
            "av_vertrag": "You must accept the Data Processing Agreement.",
            "b2b": "Please confirm that you will use the software for "
                   "commercial or self-employed professional purposes.",
        },
    }

    def test_all_boxes_ticked_is_valid(self):
        form = ConsentForm({field: "on" for field in self.FIELDS})
        self.assertTrue(form.is_valid())

    def test_every_box_is_required_with_a_translated_message(self):
        for language, errors in self.ERRORS.items():
            for missing in self.FIELDS:
                with self.subTest(language=language, missing=missing):
                    data = {f: "on" for f in self.FIELDS if f != missing}
                    with translation.override(language):
                        form = ConsentForm(data)
                        self.assertFalse(form.is_valid())
                        self.assertEqual(
                            form.errors, {missing: [errors[missing]]})


class ConsentRecordProtectionTests(TestCase):

    def test_profile_with_consent_records_cannot_be_deleted(self):
        # The purge archives and deletes consent records explicitly.
        # Anything else deleting a user must not lose the proof silently.
        user = User.objects.create_user(
            username="kept@example.com", email="kept@example.com",
            password="test-pass-123")
        ConsentRecord.objects.create(
            user_profile=user.userprofile, document_type="agb",
            document_url="www.example.test/agb", document_hash="a" * 64)

        with self.assertRaises(ProtectedError):
            user.delete()
        self.assertEqual(ConsentRecord.objects.count(), 1)


class ConsentRecordUserAgentTests(TestCase):
    """
    The User-Agent header is stored as sent by the browser. One longer
    than the column made PostgreSQL raise a DataError (500) at onboarding
    and when promoting an admin; SQLite does not enforce the length.
    """
    LONG_USER_AGENT = "Mozilla/5.0 " + "x" * 600

    def test_long_user_agent_is_cut_to_the_column_length(self):
        user = User.objects.create_user(
            username="ua@example.com", email="ua@example.com",
            password="test-pass-123")

        record = ConsentRecord.objects.create(
            user_profile=user.userprofile, document_type="agb",
            document_url="www.example.test/agb",
            user_agent=self.LONG_USER_AGENT)
        record.refresh_from_db()

        max_length = ConsentRecord._meta.get_field("user_agent").max_length
        self.assertEqual(
            record.user_agent, self.LONG_USER_AGENT[:max_length])

    def test_short_or_missing_user_agent_is_kept(self):
        user = User.objects.create_user(
            username="ua2@example.com", email="ua2@example.com",
            password="test-pass-123")

        for user_agent in ("Mozilla/5.0", "", None):
            with self.subTest(user_agent=user_agent):
                record = ConsentRecord.objects.create(
                    user_profile=user.userprofile, document_type="agb",
                    document_url="www.example.test/agb",
                    user_agent=user_agent)
                record.refresh_from_db()
                self.assertEqual(record.user_agent, user_agent)


@NO_HTTPS_REDIRECT
class LegalAdminTests(TestCase):
    """Consent proof is read-only in the admin, for superusers too."""

    def setUp(self):
        self.superuser = User.objects.create_superuser(
            username="admin@example.com", email="admin@example.com",
            password="test-pass-123")
        now = timezone.now()
        self.rows = {
            ConsentRecord: ConsentRecord.objects.create(
                user_profile=self.superuser.userprofile,
                document_type="agb", document_url="www.example.test/agb",
                document_hash="a" * 64),
            LegalTextSnapshot: LegalTextSnapshot.objects.get(
                text_hash=utils.snapshot_text("agb", "Ein Text")),
            ConsentArchive: ConsentArchive.objects.create(
                email="gone@example.com", document_type="agb",
                document_hash="a" * 64, consented_at=now,
                account_locked_at=now),
        }
        self.client.force_login(self.superuser)

    def admin_url(self, model, action, *args):
        return reverse(
            f"admin:legal_{model._meta.model_name}_{action}", args=args)

    def test_changelists_detail_pages_and_search_load(self):
        for model, row in self.rows.items():
            with self.subTest(model=model.__name__):
                response = self.client.get(
                    self.admin_url(model, "changelist"), {"q": "example"})
                self.assertEqual(response.status_code, 200)
                response = self.client.get(
                    self.admin_url(model, "change", row.pk))
                self.assertEqual(response.status_code, 200)

    def test_rows_cannot_be_added_changed_or_deleted(self):
        request = RequestFactory().get("/")
        request.user = self.superuser
        for model, row in self.rows.items():
            with self.subTest(model=model.__name__):
                model_admin = admin.site._registry[model]
                self.assertFalse(model_admin.has_add_permission(request))
                self.assertFalse(
                    model_admin.has_change_permission(request, row))
                self.assertFalse(
                    model_admin.has_delete_permission(request, row))

                with self.assertLogs("django.request", level="WARNING"):
                    response = self.client.post(
                        self.admin_url(model, "delete", row.pk),
                        {"post": "yes"})
                self.assertEqual(response.status_code, 403)
                self.assertTrue(model.objects.filter(pk=row.pk).exists())

    def test_consent_archive_is_hidden_from_non_superuser_staff(self):
        # Checked on the ModelAdmin: in the browser, OnboardingMiddleware
        # sends a staff user without an account to onboarding first.
        request = RequestFactory().get("/")
        request.user = User.objects.create_user(
            username="staff-admin@example.com", password="test-pass-123",
            is_staff=True)
        model_admin = ConsentArchiveAdmin(ConsentArchive, admin.site)
        self.assertFalse(model_admin.has_view_permission(request))


@NO_HTTPS_REDIRECT
class OnboardingConsentTests(TestCase):

    def setUp(self):
        self.user = User.objects.create_user(
            username="owner@example.com", email="owner@example.com",
            password="test-pass-123")
        self.client.force_login(self.user)
        self.url = reverse("onboarding")

    def form_data(self):
        return {
            "name": "Test GmbH",
            "local_tax_id": "12345/67890",
            "first_name": "Erika",
            "last_name": "Muster",
            "work_weekends": "False",
            "subdivision": get_subdivision_choices()[1][0],
            "agb": "on",
            "av_vertrag": "on",
            "datenschutz": "on",
            "b2b": "on",
        }

    def test_post_stores_document_hash_per_document(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)

        response = self.client.post(self.url, self.form_data())
        self.assertRedirects(
            response, reverse("index"), fetch_redirect_response=False)

        records = {
            r.document_type: r
            for r in ConsentRecord.objects.filter(user_profile__user=self.user)
        }
        self.assertEqual(set(records), {"agb", "gdpr", "avv", "b2b"})
        for doc_type in utils.LOCAL_DOCS:
            with self.subTest(doc_type=doc_type):
                self.assertEqual(
                    records[doc_type].document_hash,
                    utils.local_doc_hash(doc_type))
        self.assertEqual(records["b2b"].document_hash, utils.b2b_hash())

        # every stored hash has its text in the snapshot table
        for record in records.values():
            self.assertEqual(len(record.document_hash), 64)
            self.assertTrue(LegalTextSnapshot.objects.filter(
                text_hash=record.document_hash,
                doc_type=record.document_type).exists())

    def test_long_user_agent_does_not_break_onboarding(self):
        response = self.client.post(
            self.url, self.form_data(),
            HTTP_USER_AGENT="Mozilla/5.0 " + "x" * 600)

        self.assertRedirects(
            response, reverse("index"), fetch_redirect_response=False)
        records = ConsentRecord.objects.filter(user_profile__user=self.user)
        self.assertEqual(records.count(), 4)
        for record in records:
            self.assertEqual(len(record.user_agent), 500)

    def test_consent_labels_are_translated(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en"
        response = self.client.get(self.url)
        self.assertContains(
            response,
            f'I have read and accept the <a href="{reverse("agb")}" '
            'target="_blank">Terms and Conditions</a>.*')
        self.assertContains(
            response,
            "I have read and accept the "
            f'<a href="{reverse("privacy_policy")}" target="_blank">'
            "Privacy Policy</a>.*")

    def test_form_links_only_the_consented_documents(self):
        content = self.client.get(self.url).content.decode()
        form = content.split('id="onboarding-form"')[1].split("</form>")[0]
        for url_name in ("agb", "privacy_policy", "avv"):
            with self.subTest(url_name=url_name):
                self.assertIn(f'href="{reverse(url_name)}"', form)
        # The footer still links the service description, the form doesn't
        self.assertNotIn(reverse("service_description"), form)
        self.assertNotIn(reverse("privacy_supplement"), form)
