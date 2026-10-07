# legal/tests.py
from unittest import mock

import requests
import datetime
from io import StringIO

from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from allauth.account.models import EmailAddress
from django.contrib.auth.models import User

from django.conf import settings
from django.core.management import call_command
from django.utils import timezone

from attendance.models import EmployeeLeaveYear, Leave, WorkingHours
from business.models import BusinessDetails

from profiles.management.commands import purge_locked_accounts as purge_module
from profiles.models import Account, Invitation, UserProfile
from profiles.forms import get_subdivision_choices


from . import utils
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


class B2BTests(TestCase):
    def test_b2b_text_is_snapshotted_and_hash_is_stable(self):
        first = utils.b2b_hash()
        second = utils.b2b_hash()
        self.assertEqual(first, second)
        snapshot = LegalTextSnapshot.objects.get(text_hash=first)
        self.assertEqual(snapshot.doc_type, "b2b")
        self.assertIn("B2B", snapshot.text)
        self.assertEqual(LegalTextSnapshot.objects.count(), 1)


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
        self.assertEqual(set(records), {"agb", "gdpr", "avv", "b2b"})
        self.assertEqual(records["agb"].document_hash, expected_hash(AGB_BODY))
        self.assertEqual(
            records["gdpr"].document_hash, expected_hash(GDPR_BODY))
        self.assertEqual(records["avv"].document_hash, utils.avv_hash())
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


LOCKED_DAYS = (
    getattr(settings, "LOCKED_PERIOD_DAYS", None)
    or purge_module.LOCKED_PERIOD_DAYS
)
PURGE_LOGGER = "profiles.management.commands.purge_locked_accounts"
OWNER_DOCS = ("agb", "gdpr", "avv", "b2b")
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
