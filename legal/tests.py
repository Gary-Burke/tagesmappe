# legal/tests.py
from django.contrib.auth.models import User
from django.db.models import ProtectedError
from django.test import TestCase
from django.utils import timezone

from legal.forms import ConsentForm, EmployeeConsentForm
from legal.models import ConsentRecord
from profiles.models import UserProfile


class ConsentRecordModelTests(TestCase):

    def setUp(self):
        # The post_save signal in profiles/signals.py creates the
        # UserProfile automatically when the User is created.
        self.user = User.objects.create_user(
            username="owner@example.de",
            email="owner@example.de",
            password="testpass123",
        )
        self.profile = self.user.userprofile

    def _create_record(self, **kwargs):
        defaults = {
            "user_profile": self.profile,
            "document_type": "agb",
            "document_url": "www.tagesmappe.de/agb",
        }
        defaults.update(kwargs)
        return ConsentRecord.objects.create(**defaults)

    def test_record_is_created_with_required_fields(self):
        record = self._create_record()
        self.assertEqual(record.user_profile, self.profile)
        self.assertEqual(record.document_type, "agb")
        self.assertEqual(record.document_url, "www.tagesmappe.de/agb")

    def test_consented_at_is_set_automatically(self):
        before = timezone.now()
        record = self._create_record()
        after = timezone.now()
        self.assertIsNotNone(record.consented_at)
        self.assertTrue(before <= record.consented_at <= after)

    def test_ip_address_and_user_agent_are_optional(self):
        record = self._create_record()
        self.assertIsNone(record.ip_address)
        self.assertIsNone(record.user_agent)

    def test_ip_address_and_user_agent_are_stored(self):
        record = self._create_record(
            ip_address="203.0.113.5",
            user_agent="Mozilla/5.0 (Test)",
        )
        record.refresh_from_db()
        self.assertEqual(record.ip_address, "203.0.113.5")
        self.assertEqual(record.user_agent, "Mozilla/5.0 (Test)")

    def test_related_name_consent_records(self):
        self._create_record(document_type="agb")
        self._create_record(document_type="gdpr")
        self.assertEqual(self.profile.consent_records.count(), 2)

    def test_str_contains_document_type(self):
        record = self._create_record(document_type="gdpr")
        self.assertIn("gdpr", str(record))

    def test_deleting_profile_with_consent_records_is_protected(self):
        # on_delete=PROTECT: proof of consent must never be lost.
        self._create_record()
        with self.assertRaises(ProtectedError):
            self.profile.delete()
        self.assertTrue(UserProfile.objects.filter(
            pk=self.profile.pk).exists())
        self.assertEqual(ConsentRecord.objects.count(), 1)


class ConsentFormTests(TestCase):
    REQUIRED_FIELDS = ["agb", "datenschutz", "av_vertrag", "b2b"]

    def _valid_data(self):
        return {field: True for field in self.REQUIRED_FIELDS}

    def test_valid_when_all_boxes_checked(self):
        form = ConsentForm(data=self._valid_data())
        self.assertTrue(form.is_valid(), form.errors)

    def test_invalid_when_no_data(self):
        form = ConsentForm(data={})
        self.assertFalse(form.is_valid())
        for field in self.REQUIRED_FIELDS:
            self.assertIn(field, form.errors)

    def test_each_checkbox_is_required(self):
        for field in self.REQUIRED_FIELDS:
            with self.subTest(missing=field):
                data = self._valid_data()
                data.pop(field)
                form = ConsentForm(data=data)
                self.assertFalse(form.is_valid())
                self.assertEqual(list(form.errors.keys()), [field])

    def test_unchecked_checkbox_is_rejected(self):
        data = self._valid_data()
        data["agb"] = False
        form = ConsentForm(data=data)
        self.assertFalse(form.is_valid())
        self.assertIn("agb", form.errors)

    def test_error_messages_are_german(self):
        form = ConsentForm(data={})
        self.assertEqual(
            form.errors["agb"], ["Sie müssen die AGB akzeptieren."])
        self.assertEqual(
            form.errors["datenschutz"],
            ["Sie müssen die Datenschutzerklärung akzeptieren."])
        self.assertEqual(
            form.errors["av_vertrag"],
            ["Sie müssen den AV-Vertrag akzeptieren."])


class EmployeeConsentFormTests(TestCase):
    REQUIRED_FIELDS = ["agb", "datenschutz"]

    def _valid_data(self):
        return {field: True for field in self.REQUIRED_FIELDS}

    def test_valid_when_both_boxes_checked(self):
        form = EmployeeConsentForm(data=self._valid_data())
        self.assertTrue(form.is_valid(), form.errors)

    def test_invalid_when_no_data(self):
        form = EmployeeConsentForm(data={})
        self.assertFalse(form.is_valid())
        for field in self.REQUIRED_FIELDS:
            self.assertIn(field, form.errors)

    def test_each_checkbox_is_required(self):
        for field in self.REQUIRED_FIELDS:
            with self.subTest(missing=field):
                data = self._valid_data()
                data.pop(field)
                form = EmployeeConsentForm(data=data)
                self.assertFalse(form.is_valid())
                self.assertEqual(list(form.errors.keys()), [field])

    def test_does_not_require_owner_only_fields(self):
        # Staff don't sign the AV-Vertrag or the B2B confirmation.
        form = EmployeeConsentForm(data=self._valid_data())
        self.assertNotIn("av_vertrag", form.fields)
        self.assertNotIn("b2b", form.fields)

    def test_error_messages_are_german(self):
        form = EmployeeConsentForm(data={})
        self.assertEqual(
            form.errors["agb"], ["Sie müssen die AGB akzeptieren."])
        self.assertEqual(
            form.errors["datenschutz"],
            ["Sie müssen die Datenschutzerklärung akzeptieren."])
