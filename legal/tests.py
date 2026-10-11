# legal/tests.py
from unittest import mock

import requests
import datetime
from io import StringIO

from django.contrib import admin
from django.core import signing
from django.db.models import ProtectedError
from django.template.loader import get_template, render_to_string
from django.test import (
    RequestFactory, SimpleTestCase, TestCase, override_settings)
from django.urls import reverse
from django.utils import translation

from allauth.account.models import EmailAddress
from django.contrib.auth.models import User

from django.conf import settings
from django.core.management import call_command
from django.utils import timezone

from axes.models import AccessAttempt, AccessFailureLog, AccessLog

from attendance.models import EmployeeLeaveYear, Leave, WorkingHours
from business.models import BusinessDetails

from profiles.management.commands import purge_locked_accounts as purge_module
from profiles.models import Account, Invitation, UserProfile
from profiles.forms import get_subdivision_choices


from . import utils
from .admin import ConsentArchiveAdmin
from .forms import ConsentForm
from .models import (
    LegalTextSnapshot,
    ConsentRecord,
    ConsentArchive
)

BODY = "<p>" + ("Dies ist ein Rechtstext. " * 40) + "</p>"


def page(stand="06.10.2026, 06:16:05", body=BODY):
    return (
        "<html><head><title>Titel</title><style>p{color:red}</style></head>"
        f"<body><h1>Datenschutz</h1>{body}"
        f"<p>Stand: {stand}</p></body></html>"
    )


def fake_response(html):
    return mock.Mock(text=html)


def real_response(body, status=200, content_type="text/html"):
    """A real requests.Response, so raise_for_status/encoding behave."""
    response = requests.Response()
    response.status_code = status
    response.url = "https://example.test/agb"
    response.headers["Content-Type"] = content_type
    response._content = body.encode("utf-8")
    return response


class ExtractTextTests(SimpleTestCase):

    def test_stand_line_is_stripped_only_when_asked(self):
        self.assertNotIn("Stand:", utils.extract_text(page(), True))
        self.assertIn("Stand:", utils.extract_text(page(), False))

    def test_head_content_is_ignored(self):
        text = utils.extract_text(page())
        self.assertNotIn("Titel", text)
        self.assertNotIn("color:red", text)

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
            "<ul><li>Eins</li><li>Zwei</li></ul>"
            "<p>Stand: 06.10.2026, 06:16:05</p></body></html>"
        )
        text = utils.extract_text(html, strip_stand=True)
        self.assertEqual(text, "Überschrift\nEin fetter Satz.\nEins\nZwei")
        self.assertEqual(
            utils.sha256_text(text),
            "cc691967c18479e05b849f8df089965b32da473802e2bc8ce753d351ab36eb2a")

    def test_stand_line_variants_are_stripped(self):
        for stand in ("06.10.2026, 06:16:05", "06.10.2026 06:16",
                      "06.10.2026,06:16"):
            with self.subTest(stand=stand):
                self.assertNotIn(
                    "Stand:", utils.extract_text(page(stand), True))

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


@override_settings(LEGAL_TEXT_URLS={
    "agb": "https://example.test/agb", "gdpr": "https://example.test/gdpr"})
class FetchTests(TestCase):

    @mock.patch("legal.utils.requests.get")
    def test_stand_difference_gives_same_hash_and_one_snapshot(self, get):
        get.return_value = fake_response(page("06.10.2026, 06:16:05"))
        first = utils.fetch_current_hashes()
        get.return_value = fake_response(page("07.10.2026, 09:00:00"))
        second = utils.fetch_current_hashes()
        self.assertEqual(first, second)
        # agb and gdpr return the same text in this test -> one row
        self.assertEqual(LegalTextSnapshot.objects.count(), 1)

    @mock.patch("legal.utils.requests.get")
    def test_too_short_text_is_rejected(self, get):
        get.return_value = fake_response("<p>Fehler</p>")
        with self.assertRaises(utils.LegalTextError):
            utils.fetch_current_hashes()
        self.assertEqual(LegalTextSnapshot.objects.count(), 0)

    @mock.patch("legal.utils.requests.get",
                side_effect=requests.ConnectionError)
    def test_network_error_is_rejected(self, _get):
        with self.assertRaises(utils.LegalTextError):
            utils.fetch_current_hashes()

    @mock.patch("legal.utils.requests.get",
                side_effect=requests.Timeout)
    def test_timeout_is_rejected(self, _get):
        with self.assertRaises(utils.LegalTextError):
            utils.fetch_current_hashes()

    @mock.patch("legal.utils.requests.get")
    def test_request_uses_the_configured_url_and_timeout(self, get):
        get.return_value = fake_response(page())
        utils.fetch_legal_text("agb")
        get.assert_called_once_with(
            "https://example.test/agb", timeout=utils.FETCH_TIMEOUT)

    @mock.patch("legal.utils.requests.get")
    def test_http_error_page_is_rejected(self, get):
        # A long error page must not be hashed as if it were the AGB
        get.return_value = real_response(page(), status=500)
        with self.assertRaises(utils.LegalTextError):
            utils.fetch_current_hashes()
        self.assertEqual(LegalTextSnapshot.objects.count(), 0)

    @mock.patch("legal.utils.requests.get")
    def test_umlauts_survive_a_missing_charset(self, get):
        # Without a charset, requests would guess ISO-8859-1 for text/html
        body = "<p>" + ("Datenschutzerklärung für Ihre Daten. " * 20) + "</p>"
        get.return_value = real_response(page(body=body))

        text_hash = utils.snapshot_text("agb", utils.fetch_legal_text("agb"))

        snapshot = LegalTextSnapshot.objects.get(text_hash=text_hash)
        self.assertIn("Datenschutzerklärung für", snapshot.text)
        self.assertEqual(text_hash, expected_hash(body))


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


class TokenTests(SimpleTestCase):
    hashes = {"agb": "a" * 64, "gdpr": "b" * 64}

    def test_roundtrip(self):
        token = utils.make_legal_token(self.hashes)
        self.assertEqual(
            utils.resolve_consent_hashes(token, ["agb", "gdpr"]), self.hashes)

    def test_tampered_token_is_rejected(self):
        token = utils.make_legal_token(self.hashes)
        with self.assertRaises(utils.LegalTextError):
            utils.read_legal_token(token + "x")

    def test_empty_token_is_rejected(self):
        with self.assertRaises(utils.LegalTextError):
            utils.read_legal_token("")

    def test_expired_token_is_rejected(self):
        token = utils.make_legal_token(self.hashes)
        later = signing.time.time() + utils.TOKEN_MAX_AGE + 1
        with mock.patch("django.core.signing.time.time", return_value=later):
            with self.assertRaises(utils.LegalTextError):
                utils.read_legal_token(token)

    def test_token_signed_for_another_purpose_is_rejected(self):
        # Same SECRET_KEY, different salt (e.g. another signed value)
        token = signing.dumps(self.hashes)
        with self.assertRaises(utils.LegalTextError):
            utils.read_legal_token(token)

    def test_token_with_unexpected_content_is_rejected(self):
        for content in ({"agb": "a" * 64}, ["agb", "gdpr"], "agb"):
            with self.subTest(content=content):
                token = utils.make_legal_token(content)
                with self.assertRaises(utils.LegalTextError):
                    utils.read_legal_token(token)


class LocalDocTests(TestCase):
    """avv, service and gdpr_supplement are hashed from our templates."""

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

    def test_all_local_docs_are_version_1_0(self):
        for doc_type in utils.LOCAL_DOCS:
            with self.subTest(doc_type=doc_type):
                text = LegalTextSnapshot.objects.get(
                    text_hash=utils.local_doc_hash(doc_type)).text
                self.assertIn("Version 1.0 - Stand 08.10.2026", text)

    def test_resolve_consent_hashes_covers_local_docs(self):
        token = utils.make_legal_token({"agb": "a" * 64, "gdpr": "b" * 64})
        hashes = utils.resolve_consent_hashes(
            token, ["service", "gdpr_supplement", "avv"])
        self.assertEqual(hashes["service"], utils.local_doc_hash("service"))
        self.assertEqual(
            hashes["gdpr_supplement"],
            utils.local_doc_hash("gdpr_supplement"))
        self.assertEqual(hashes["avv"], utils.avv_hash())

    def test_unknown_doc_type_is_rejected(self):
        token = utils.make_legal_token({"agb": "a" * 64, "gdpr": "b" * 64})
        with self.assertRaises(utils.LegalTextError):
            utils.resolve_consent_hashes(token, ["nope"])

    def test_missing_template_is_reported(self):
        with mock.patch.dict(utils.LOCAL_DOCS, {"avv": "legal/missing.html"}):
            with self.assertRaises(utils.LegalTextError):
                utils.local_doc_hash("avv")

    def test_hashed_text_is_the_text_the_page_shows(self):
        # The template source is hashed, not the rendered page. Any
        # template tag, variable or comment would make them differ.
        for doc_type, template_name in utils.LOCAL_DOCS.items():
            with self.subTest(doc_type=doc_type):
                source = get_template(template_name).template.source
                self.assertEqual(
                    utils.extract_text(render_to_string(template_name)),
                    utils.extract_text(source))

    # Changing the wording of a document changes its hash. When this test
    # fails: bump the version line in the template (and the "Version 1.0"
    # tests here and in pages/tests.py), then update the hash below.
    PINNED_HASHES = {
        "avv":
            "a1114cd1c71ad4115c750c50ede3952eee9ee18067780ede1759c2768b8067ef",
        "service":
            "9b0a3bf949d6dfad91b0985d95bf85c95cda7616906128c0dafbf077ce524ba4",
        "gdpr_supplement":
            "57f3ef08b1f71ab22b40e4cd88da1ada13facc1302971c58cce13c76abb4e4cc",
    }

    def test_local_doc_hashes_only_change_on_purpose(self):
        self.assertEqual(set(self.PINNED_HASHES), set(utils.LOCAL_DOCS))
        for doc_type, pinned in self.PINNED_HASHES.items():
            with self.subTest(doc_type=doc_type):
                self.assertEqual(
                    utils.local_doc_hash(doc_type), pinned,
                    f"The text of {doc_type} changed. Bump its version, "
                    "then update PINNED_HASHES.")


class LegalTextsMatchSettingsTests(TestCase):
    """
    The legal texts are hashed as written, so numbers cannot come from
    settings. These tests fail when a setting and its legal text drift.
    """

    def text(self, doc_type):
        snapshot = LegalTextSnapshot.objects.get(
            text_hash=utils.local_doc_hash(doc_type))
        return " ".join(snapshot.text.split())

    def test_service_description_matches_trial_and_lock_settings(self):
        text = self.text("service")
        self.assertIn(
            f"{settings.TRIAL_DAYS} Tage lang kostenlos testen, mit dem "
            f"Inhaber und bis zu {settings.TRIAL_MAX_SEATS} Mitarbeitern",
            text)
        self.assertIn(
            f"Der Lesemodus dauert {settings.LOCKED_PERIOD_DAYS} Tage", text)
        self.assertIn(
            f"Nach Ablauf der {settings.LOCKED_PERIOD_DAYS} Tage", text)

    def test_privacy_supplement_matches_retention_settings(self):
        text = self.text("gdpr_supplement")
        self.assertIn(
            f"für {settings.LOCKED_PERIOD_DAYS} Tage schreibgeschützt", text)
        self.assertIn(
            f"nach {settings.LOGIN_LOG_RETENTION_DAYS} Tagen gelöscht", text)
        self.assertEqual(settings.CONSENT_ARCHIVE_RETENTION_DAYS, 3 * 365)
        self.assertIn("drei Jahre nach dem Ende des Kalenderjahres", text)

    def test_avv_matches_retention_settings(self):
        text = self.text("avv")
        self.assertIn(
            f"länger als {settings.LOCKED_PERIOD_DAYS} Tage gesperrt", text)
        self.assertIn(
            f"spätestens {settings.LOGIN_LOG_RETENTION_DAYS} Tage nach dem "
            "jeweiligen Ereignis", text)

    def test_cookie_table_matches_django_defaults(self):
        # privacy_supplement_text.html: sessionid up to 14 days, csrftoken
        # up to 1 year, django_language until the browser is closed.
        self.assertEqual(settings.SESSION_COOKIE_AGE, 14 * 24 * 3600)
        self.assertEqual(settings.CSRF_COOKIE_AGE, 52 * 7 * 24 * 3600)
        self.assertEqual(settings.SESSION_COOKIE_NAME, "sessionid")
        self.assertEqual(settings.CSRF_COOKIE_NAME, "csrftoken")
        self.assertEqual(settings.LANGUAGE_COOKIE_NAME, "django_language")
        self.assertIsNone(settings.LANGUAGE_COOKIE_AGE)

        text = self.text("gdpr_supplement")
        self.assertIn("sessionid Hält Sie nach der Anmeldung angemeldet. "
                      "Längstens 14 Tage", text)
        self.assertIn("csrftoken Schutz vor gefälschten Formularaufrufen. "
                      "Bis zu 1 Jahr", text)
        self.assertIn("django_language", text)
        self.assertIn("Bis zum Schließen des Browsers", text)

    def test_avv_no_fee_for_switching(self):
        text = self.text("avv")
        self.assertIn("hierfür wird keine Vergütung berechnet", text)
        self.assertIn("Version 1.0", text)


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

    def test_all_boxes_ticked_is_valid(self):
        form = ConsentForm({field: "on" for field in self.FIELDS})
        self.assertTrue(form.is_valid())

    def test_every_box_is_required(self):
        for missing in self.FIELDS:
            with self.subTest(missing=missing):
                data = {f: "on" for f in self.FIELDS if f != missing}
                form = ConsentForm(data)
                self.assertFalse(form.is_valid())
                self.assertEqual(list(form.errors), [missing])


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


class LegalAdminTests(TestCase):

    def setUp(self):
        self.superuser = User.objects.create_superuser(
            username="admin@example.com", email="admin@example.com",
            password="test-pass-123")
        self.archive_row = ConsentArchive.objects.create(
            email="gone@example.com", document_type="agb",
            document_hash="a" * 64, consented_at=timezone.now(),
            account_locked_at=timezone.now())

    def test_changelists_and_search_load(self):
        self.client.force_login(self.superuser)
        for model in ("consentrecord", "legaltextsnapshot", "consentarchive"):
            with self.subTest(model=model):
                url = reverse(f"admin:legal_{model}_changelist")
                response = self.client.get(url, {"q": "example"})
                self.assertEqual(response.status_code, 200)

    def test_consent_archive_cannot_be_added_changed_or_deleted(self):
        request = RequestFactory().get("/")
        request.user = self.superuser
        model_admin = ConsentArchiveAdmin(ConsentArchive, admin.site)

        self.assertFalse(model_admin.has_add_permission(request))
        self.assertFalse(
            model_admin.has_change_permission(request, self.archive_row))
        self.assertFalse(
            model_admin.has_delete_permission(request, self.archive_row))

        self.client.force_login(self.superuser)
        delete_url = reverse(
            "admin:legal_consentarchive_delete", args=[self.archive_row.pk])
        with self.assertLogs("django.request", level="WARNING"):
            response = self.client.post(delete_url)
        self.assertEqual(response.status_code, 403)
        self.assertTrue(ConsentArchive.objects.exists())

    def test_consent_archive_is_hidden_from_non_superuser_staff(self):
        # Checked on the ModelAdmin: in the browser, OnboardingMiddleware
        # sends a staff user without an account to onboarding first.
        request = RequestFactory().get("/")
        request.user = User.objects.create_user(
            username="staff-admin@example.com", password="test-pass-123",
            is_staff=True)
        model_admin = ConsentArchiveAdmin(ConsentArchive, admin.site)
        self.assertFalse(model_admin.has_view_permission(request))


AGB_BODY = "<p>" + ("Dies sind die AGB. " * 40) + "</p>"
GDPR_BODY = "<p>" + ("Dies ist die Datenschutzerklärung. " * 40) + "</p>"


def fake_get(url, timeout=None):
    body = AGB_BODY if "agb" in url else GDPR_BODY
    return fake_response(page(body=body))


def expected_hash(body):
    return utils.sha256_text(
        utils.extract_text(page(body=body), strip_stand=True))


@override_settings(LEGAL_TEXT_URLS={
    "agb": "https://example.test/agb", "gdpr": "https://example.test/gdpr"})
class OnboardingConsentTests(TestCase):

    def setUp(self):
        self.user = User.objects.create_user(
            username="owner@example.com", email="owner@example.com",
            password="test-pass-123")
        self.client.force_login(self.user)
        self.url = reverse("onboarding")

    def form_data(self, token):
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
            "legal_token": token,
        }

    @mock.patch("legal.utils.requests.get", side_effect=fake_get)
    def test_post_stores_document_hash_per_document(self, _get):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        token = response.context["legal_token"]
        self.assertTrue(token)

        response = self.client.post(self.url, self.form_data(token))
        self.assertRedirects(
            response, reverse("index"), fetch_redirect_response=False)

        records = {
            r.document_type: r
            for r in ConsentRecord.objects.filter(user_profile__user=self.user)
        }
        self.assertEqual(
            set(records),
            {"agb", "service", "gdpr", "gdpr_supplement", "avv", "b2b"})
        self.assertEqual(records["agb"].document_hash, expected_hash(AGB_BODY))
        self.assertEqual(
            records["gdpr"].document_hash, expected_hash(GDPR_BODY))
        self.assertEqual(records["avv"].document_hash, utils.avv_hash())
        self.assertEqual(
            records["service"].document_hash, utils.local_doc_hash("service"))
        self.assertEqual(
            records["gdpr_supplement"].document_hash,
            utils.local_doc_hash("gdpr_supplement"))
        self.assertEqual(records["b2b"].document_hash, utils.b2b_hash())

        # every stored hash has its text in the snapshot table
        for record in records.values():
            self.assertEqual(len(record.document_hash), 64)
            self.assertTrue(LegalTextSnapshot.objects.filter(
                text_hash=record.document_hash,
                doc_type=record.document_type).exists())

    @mock.patch("legal.utils.requests.get", side_effect=fake_get)
    def test_post_without_token_saves_nothing(self, _get):
        with self.assertLogs("profiles.views", level="ERROR"):
            response = self.client.post(self.url, self.form_data(token=""))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(ConsentRecord.objects.count(), 0)
        self.assertEqual(Account.objects.count(), 0)


class UserDeleteCascadeTests(TestCase):
    """The purge relies on user.delete() cascading to everything personal."""

    def test_user_delete_cascades_with_deferred_profile_loading(self):
        user = User.objects.create_user(
            username="gone@example.com", email="gone@example.com",
            password="test-pass-123")
        EmailAddress.objects.create(
            user=user, email=user.email, verified=True, primary=True)
        profile_pk = user.userprofile.pk

        user.delete()  # RecursionError before the __init__ fix

        self.assertFalse(User.objects.filter(pk=user.pk).exists())
        self.assertFalse(UserProfile.objects.filter(pk=profile_pk).exists())
        self.assertFalse(
            EmailAddress.objects.filter(email="gone@example.com").exists())


LOCKED_DAYS = settings.LOCKED_PERIOD_DAYS
PURGE_LOGGER = "profiles.management.commands.purge_locked_accounts"
OWNER_DOCS = ("agb", "service", "gdpr", "gdpr_supplement", "avv", "b2b")
STAFF_DOCS = ("agb", "gdpr")


def make_member(account, email, role, doc_types):
    user = User.objects.create_user(
        username=email, email=email, password="test-pass-123")
    profile = user.userprofile
    profile.account = account
    profile.role = role
    profile.save()
    EmailAddress.objects.create(
        user=user, email=email, verified=True, primary=True)
    for doc_type in doc_types:
        ConsentRecord.objects.create(
            user_profile=profile,
            document_type=doc_type,
            document_url=f"www.example.test/{doc_type}",
            document_hash="a" * 64,
            ip_address="127.0.0.1",
        )
    Leave.objects.create(
        user_profile=profile, category=Leave.Category.ANNUAL,
        date_start=datetime.date(2026, 1, 5),
        date_end=datetime.date(2026, 1, 6))
    WorkingHours.objects.create(
        user_profile=profile, workday=datetime.date(2026, 1, 5),
        time_arrived=datetime.time(8, 0))
    EmployeeLeaveYear.objects.create(user_profile=profile, year=2026)
    return profile


def make_account(status, locked_days_ago):
    account = Account.objects.create(
        account_status=status,
        locked_at=timezone.now() - datetime.timedelta(days=locked_days_ago),
    )
    BusinessDetails.objects.create(
        account=account, name="Test GmbH", local_tax_id="12345/67890")
    owner = make_member(
        account, "owner@example.com", UserProfile.Role.OWNER, OWNER_DOCS)
    make_member(
        account, "staff@example.com", UserProfile.Role.STAFF, STAFF_DOCS)
    Invitation.objects.create(
        account=account, invited_by=owner, email="new@example.com")
    return account


def run_purge():
    call_command("purge_locked_accounts", stdout=StringIO())


class PurgeLockedAccountsTests(TestCase):

    def test_old_locked_account_is_archived_and_purged(self):
        account = make_account(Account.Status.LOCKED, LOCKED_DAYS + 1)
        account.refresh_from_db()

        with self.assertNoLogs(PURGE_LOGGER, level="ERROR"):
            run_purge()

        # consent proof survived, tied to the real emails, no FKs
        archive = ConsentArchive.objects.all()
        self.assertEqual(archive.count(), len(OWNER_DOCS) + len(STAFF_DOCS))
        self.assertEqual(
            archive.filter(email="owner@example.com").count(),
            len(OWNER_DOCS))
        self.assertEqual(
            archive.filter(email="staff@example.com").count(),
            len(STAFF_DOCS))
        self.assertEqual(
            {row.account_locked_at for row in archive}, {account.locked_at})
        self.assertEqual({row.document_hash for row in archive}, {"a" * 64})
        self.assertEqual(
            {row.ip_address for row in archive}, {"127.0.0.1"})

        # personal data is gone
        self.assertEqual(ConsentRecord.objects.count(), 0)
        self.assertEqual(User.objects.count(), 0)
        self.assertEqual(UserProfile.objects.count(), 0)
        self.assertEqual(EmailAddress.objects.count(), 0)
        self.assertEqual(Leave.objects.count(), 0)
        self.assertEqual(WorkingHours.objects.count(), 0)
        self.assertEqual(EmployeeLeaveYear.objects.count(), 0)
        self.assertEqual(Invitation.objects.count(), 0)

        # the account itself is deleted too, nothing is anonymized
        self.assertFalse(Account.objects.filter(pk=account.pk).exists())
        self.assertEqual(BusinessDetails.objects.count(), 0)

    def test_second_run_changes_nothing(self):
        make_account(Account.Status.LOCKED, LOCKED_DAYS + 1)
        run_purge()
        count = ConsentArchive.objects.count()

        with self.assertNoLogs(PURGE_LOGGER, level="ERROR"):
            run_purge()

        self.assertEqual(ConsentArchive.objects.count(), count)

    def test_recently_locked_account_is_left_alone(self):
        account = make_account(Account.Status.LOCKED, LOCKED_DAYS - 1)

        run_purge()

        self.assertEqual(ConsentArchive.objects.count(), 0)
        self.assertEqual(User.objects.count(), 2)
        self.assertTrue(Account.objects.filter(pk=account.pk).exists())

    def test_reactivated_account_is_left_alone(self):
        # old locked_at, but the account is active again (new checkout)
        account = make_account(Account.Status.ACTIVE, LOCKED_DAYS + 1)

        run_purge()

        self.assertEqual(ConsentArchive.objects.count(), 0)
        self.assertEqual(User.objects.count(), 2)
        self.assertTrue(Account.objects.filter(pk=account.pk).exists())

    @override_settings(CONSENT_ARCHIVE_RETENTION_DAYS=3 * 365)
    def test_expired_archive_rows_are_deleted(self):
        # The clock starts on 1 January after the lock, so a row locked
        # more than 4 years ago is expired, one locked a year ago is not.
        now = timezone.now()
        for days_ago in (4 * 366, 365):
            ConsentArchive.objects.create(
                email=f"user{days_ago}@example.com",
                document_type="agb",
                document_hash="b" * 64,
                consented_at=now - datetime.timedelta(days=days_ago + 1),
                account_locked_at=now - datetime.timedelta(days=days_ago),
            )

        run_purge()

        self.assertEqual(
            list(ConsentArchive.objects.values_list("email", flat=True)),
            ["user365@example.com"])


def add_login_records(username, days_ago=0, ip="203.0.113.7"):
    """One django-axes row of each kind for the username."""
    common = dict(
        username=username, ip_address=ip, user_agent="Test Browser",
        http_accept="text/html", path_info="/accounts/login/")
    rows = [
        AccessLog.objects.create(**common),
        AccessAttempt.objects.create(
            get_data="", post_data="", failures_since_start=1, **common),
        AccessFailureLog.objects.create(**common),
    ]
    # attempt_time is auto_now_add, so back-date it afterwards
    when = timezone.now() - datetime.timedelta(days=days_ago)
    for row in rows:
        type(row).objects.filter(pk=row.pk).update(attempt_time=when)
    return rows


def login_record_count(username=None):
    models = (AccessLog, AccessAttempt, AccessFailureLog)
    if username is None:
        return sum(model.objects.count() for model in models)
    return sum(
        model.objects.filter(username=username).count() for model in models)


class PurgeLoginRecordsTests(TestCase):
    """django-axes rows hold email, IP and user agent and have no FK."""

    def test_login_records_of_purged_users_are_deleted(self):
        make_account(Account.Status.LOCKED, LOCKED_DAYS + 1)
        add_login_records("owner@example.com")
        add_login_records("STAFF@example.com")  # different case
        add_login_records("other@example.com")

        with self.assertNoLogs(PURGE_LOGGER, level="ERROR"):
            run_purge()

        self.assertEqual(login_record_count("owner@example.com"), 0)
        self.assertEqual(login_record_count("STAFF@example.com"), 0)
        # someone else's recent records are not touched
        self.assertEqual(login_record_count("other@example.com"), 3)

    def test_login_records_of_kept_accounts_are_left_alone(self):
        make_account(Account.Status.LOCKED, LOCKED_DAYS - 1)
        add_login_records("owner@example.com")

        run_purge()

        self.assertEqual(login_record_count("owner@example.com"), 3)

    @override_settings(LOGIN_LOG_RETENTION_DAYS=30)
    def test_old_login_records_are_deleted_by_age(self):
        add_login_records("a@example.com", days_ago=31)
        add_login_records("b@example.com", days_ago=29)

        with self.assertNoLogs(PURGE_LOGGER, level="ERROR"):
            run_purge()

        self.assertEqual(login_record_count("a@example.com"), 0)
        self.assertEqual(login_record_count("b@example.com"), 3)

    @override_settings(LOGIN_LOG_RETENTION_DAYS=5)
    def test_retention_is_configurable(self):
        add_login_records("a@example.com", days_ago=6)
        add_login_records("b@example.com", days_ago=4)

        run_purge()

        self.assertEqual(login_record_count("a@example.com"), 0)
        self.assertEqual(login_record_count("b@example.com"), 3)

    def test_second_run_changes_nothing(self):
        make_account(Account.Status.LOCKED, LOCKED_DAYS + 1)
        add_login_records("old@example.com", days_ago=60)
        add_login_records("keep@example.com")
        run_purge()
        remaining = login_record_count()

        with self.assertNoLogs(PURGE_LOGGER, level="ERROR"):
            run_purge()

        self.assertEqual(login_record_count(), remaining)
        self.assertEqual(login_record_count("keep@example.com"), 3)

    def test_username_that_is_not_an_email_is_still_matched(self):
        # make_member() uses the email as username as well
        make_account(Account.Status.LOCKED, LOCKED_DAYS + 1)
        user = User.objects.get(email="owner@example.com")
        user.username = "owner-login"
        user.save()
        add_login_records("owner-login")

        run_purge()

        self.assertEqual(login_record_count("owner-login"), 0)


@override_settings(CONSENT_ARCHIVE_RETENTION_DAYS=3 * 365)
class ConsentArchiveCutoffTests(TestCase):
    """Retention: 3 years, counted from 1 January of the year after."""

    def cutoff(self, *now):
        return purge_module.consent_archive_cutoff(
            timezone.make_aware(datetime.datetime(*now)))

    def expired(self, locked, now):
        return locked < self.cutoff(*now)

    def test_cutoff_is_a_1_january_in_local_time(self):
        cutoff = timezone.localtime(self.cutoff(2030, 6, 15, 12, 0))

        self.assertEqual(
            (cutoff.month, cutoff.day, cutoff.hour), (1, 1, 0))
        self.assertEqual(cutoff.year, 2027)

    def test_locked_in_2026_expires_on_1_january_2030(self):
        # clock starts 2027-01-01, three years later it is 2030-01-01
        locked = timezone.make_aware(datetime.datetime(2026, 12, 31, 23, 0))

        self.assertFalse(self.expired(locked, (2029, 12, 30, 12, 0)))
        self.assertTrue(self.expired(locked, (2030, 1, 1, 12, 0)))

    def test_locked_in_the_same_year_is_kept_longer(self):
        early = timezone.make_aware(datetime.datetime(2026, 1, 2, 8, 0))
        late = timezone.make_aware(datetime.datetime(2026, 12, 31, 8, 0))

        for locked in (early, late):
            self.assertFalse(self.expired(locked, (2029, 12, 30, 12, 0)))
            self.assertTrue(self.expired(locked, (2030, 6, 15, 12, 0)))

    def test_locked_in_2027_is_still_kept_in_mid_2030(self):
        locked = timezone.make_aware(datetime.datetime(2027, 1, 1, 0, 0))

        self.assertFalse(self.expired(locked, (2030, 6, 15, 12, 0)))
