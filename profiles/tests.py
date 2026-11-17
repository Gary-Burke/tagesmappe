# profiles/tests.py
import gettext
import re
import uuid
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import allauth
from allauth.account.forms import default_token_generator
from allauth.account.internal.flows.email_verification_by_code import (
    EMAIL_VERIFICATION_CODE_SESSION_KEY,
)
from allauth.account.models import EmailAddress
from allauth.account.utils import user_pk_to_url_str
from axes.models import AccessAttempt, AccessFailureLog, AccessLog
from django.conf import settings
from django.contrib import messages as django_messages
from django.contrib.auth import password_validation
from django.contrib.auth.models import AnonymousUser, User
from django.contrib.messages import get_messages
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.middleware import SessionMiddleware
from django.core import mail
from django.core.cache import cache
from django.core.management import CommandError, call_command
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone, translation

from attendance.models import EmployeeLeaveYear, Leave, WorkingHours
from billing.models import FEATURES_IN_EVERY_PLAN, SubscriptionPlan
from business.models import BusinessDetails
from legal.models import ConsentArchive, ConsentRecord
from legal.utils import (
    LOCAL_DOCS, b2b_hash, local_doc_hash, resolve_consent_hashes)

from .forms import UserProfileForm, get_subdivision_choices
from .management.commands.lock_expired_trials import (
    Command as LockExpiredTrialsCommand,
)
from .management.commands.purge_incomplete_signups import (
    Command as PurgeIncompleteSignupsCommand,
)
from .management.commands.purge_locked_accounts import (
    Command as PurgeLockedAccountsCommand,
    consent_archive_cutoff,
)
from .management.commands.send_trial_onboarding_emails import (
    Command as SendTrialOnboardingEmailsCommand,
)
from .middleware import (
    AccountAccessMiddleware,
    DefaultLanguageMiddleware,
    LanguagePreferenceMiddleware,
    MaintenanceModeMiddleware,
    OnboardingMiddleware,
)
from .models import (
    Account,
    Invitation,
    SubdivisionHistory,
    UserProfile,
    WorkWeekendsHistory,
)
from .signals import handle_invite_signup
from .services import join_account, reset_admins
from .utils import get_client_ip
from .views import set_language


FAST_TEST_SETTINGS = override_settings(
    PASSWORD_HASHERS=[
        "django.contrib.auth.hashers.MD5PasswordHasher",
    ],
    SECURE_SSL_REDIRECT=False,
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    DEFAULT_FROM_EMAIL="no-reply@example.com",
    # Always use an isolated in-memory cache so rate-limit counters can be
    # cleared safely and never touch a real Redis instance.
    CACHES={
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        }
    },
)

# Where the client IP comes from on each hosting platform (settings.py)
HEROKU_IP_SETTINGS = override_settings(
    ALLAUTH_TRUSTED_CLIENT_IP_HEADER=None, ALLAUTH_TRUSTED_PROXY_COUNT=1)
SCALINGO_IP_SETTINGS = override_settings(
    ALLAUTH_TRUSTED_CLIENT_IP_HEADER="X-Real-IP",
    ALLAUTH_TRUSTED_PROXY_COUNT=0)


def ok_response(request):
    return Mock(status_code=200)


def call_failing_command(name):
    """
    Runs a management command that should finish its run and then exit
    with an error. Returns its output and the error message.
    """
    out = StringIO()
    try:
        call_command(name, stdout=out)
    except CommandError as e:
        return out.getvalue(), str(e)
    raise AssertionError(f"{name} did not exit with an error")


class ProfilesTestMixin:
    password = "test-password"

    def setUp(self):
        super().setUp()
        # Rate limiters (seat_management) are cache-backed.
        cache.clear()
        # set_language / middleware activate translations on the test thread.
        self.addCleanup(translation.deactivate)

    # ------------------------------------------------------------------
    # Factories
    # ------------------------------------------------------------------
    def make_plan(self, *, plan_key="micro", max_seats=3, price="9.00",
                  max_admins=0):
        return SubscriptionPlan.objects.create(
            plan_key=plan_key,
            display_name=plan_key.title(),
            price_eur=price,
            max_seats=max_seats,
            max_admins=max_admins,
            is_active=True,
        )

    def make_account(
        self,
        *,
        name="Test GmbH",
        country="DE",
        local_tax_id="12/345/67890",
        status=Account.Status.ACTIVE,
        plan=None,
        trial_end_date=None,
        locked_at=None,
    ):
        account = Account.objects.create(
            subscription_plan=plan,
            account_status=status,
            trial_start_date=timezone.now(),
            trial_end_date=trial_end_date,
            locked_at=locked_at,
        )
        BusinessDetails.objects.create(
            account=account,
            name=name,
            local_tax_id=local_tax_id,
            country=country,
        )
        return account

    def make_user_profile(
        self,
        username,
        *,
        email=None,
        account=None,
        role=UserProfile.Role.OWNER,
        first_name="Test",
        last_name="User",
        subdivision="BE",
        work_weekends=False,
        has_consented=True,
        is_active=True,
        preferred_language="de",
    ):
        user = User.objects.create_user(
            username=username,
            email=email or f"{username}@example.com",
            password=self.password,
            first_name=first_name,
            last_name=last_name,
            is_active=is_active,
        )
        profile = user.userprofile
        profile.account = account
        profile.role = role
        profile.first_name = first_name
        profile.last_name = last_name
        profile.subdivision = subdivision
        profile.work_weekends = work_weekends
        profile.has_consented = has_consented
        profile.is_active = is_active
        profile.preferred_language = preferred_language
        profile.save()
        return user, profile

    def make_invitation(
        self,
        *,
        account=None,
        invited_by=None,
        email="invitee@example.com",
        status=Invitation.Status.PENDING,
        expires_at=None,
    ):
        account = account or self.make_account()
        if invited_by is None:
            _, invited_by = self.make_user_profile(
                f"owner-{Invitation.objects.count()}",
                account=account,
                role=UserProfile.Role.OWNER,
            )
        invitation = Invitation.objects.create(
            account=account,
            invited_by=invited_by,
            email=email,
            status=status,
        )
        if expires_at is not None:
            Invitation.objects.filter(pk=invitation.pk).update(
                expires_at=expires_at,
            )
            invitation.refresh_from_db()
        return invitation

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def login(self, user):
        self.client.force_login(user)

    def add_request_messages(self, request):
        SessionMiddleware(lambda req: None).process_request(request)
        request.session.save()
        setattr(request, "_messages", FallbackStorage(request))

    def message_levels(self, response):
        return [m.level for m in get_messages(response.wsgi_request)]

    def local_midday(self, days_from_today):
        """A timezone-aware datetime at 12:00 local time, N days from today."""
        target = timezone.localdate() + timedelta(days=days_from_today)
        return timezone.make_aware(datetime.combine(target, time(12, 0)))


# ======================================================================
# Models
# ======================================================================
@FAST_TEST_SETTINGS
class AccountModelTests(ProfilesTestMixin, TestCase):
    def test_trial_days_left_is_none_without_trial_end_date(self):
        account = self.make_account(status=Account.Status.TRIAL)

        self.assertIsNone(account.trial_days_left)

    def test_trial_days_left_counts_calendar_days(self):
        account = self.make_account(
            status=Account.Status.TRIAL,
            trial_end_date=self.local_midday(5),
        )

        self.assertEqual(account.trial_days_left, 5)

    def test_trial_days_left_is_zero_on_last_day(self):
        account = self.make_account(
            status=Account.Status.TRIAL,
            trial_end_date=self.local_midday(0),
        )

        self.assertEqual(account.trial_days_left, 0)

    def test_trial_days_left_never_goes_negative(self):
        account = self.make_account(
            status=Account.Status.TRIAL,
            trial_end_date=self.local_midday(-3),
        )

        self.assertEqual(account.trial_days_left, 0)

    def test_trial_days_since_start_is_none_without_trial_start_date(self):
        account = self.make_account(status=Account.Status.TRIAL)
        account.trial_start_date = None

        self.assertIsNone(account.trial_days_since_start)

    def test_trial_days_since_start_counts_calendar_days(self):
        account = self.make_account(status=Account.Status.TRIAL)
        account.trial_start_date = self.local_midday(-7)

        self.assertEqual(account.trial_days_since_start, 7)

    def test_trial_days_since_start_is_zero_on_first_day(self):
        account = self.make_account(status=Account.Status.TRIAL)

        self.assertEqual(account.trial_days_since_start, 0)

    def test_max_admins_comes_from_the_plan(self):
        plan = self.make_plan(plan_key="premium", max_seats=50, max_admins=2)
        account = self.make_account(plan=plan)

        self.assertEqual(account.max_admins, 2)

    def test_no_admins_without_a_plan(self):
        # Trial: the Admin role is a feature of the paid plans.
        account = self.make_account(status=Account.Status.TRIAL)

        self.assertEqual(account.max_admins, 0)
        self.assertFalse(account.has_free_admin_slot())

    def test_admins_take_a_seat_and_the_owner_does_not(self):
        plan = self.make_plan(plan_key="plus", max_seats=2, max_admins=1)
        account = self.make_account(plan=plan)
        self.make_user_profile(
            "seat-owner", account=account, role=UserProfile.Role.OWNER)
        self.make_user_profile(
            "seat-staff", account=account, role=UserProfile.Role.STAFF)
        self.make_user_profile(
            "seat-admin", account=account, role=UserProfile.Role.ADMIN)

        self.assertEqual(account.active_staff_count(), 2)
        self.assertFalse(account.has_free_seat())

    def test_inactive_employees_do_not_take_a_seat(self):
        account = self.make_account()
        self.make_user_profile(
            "gone-admin", account=account, role=UserProfile.Role.ADMIN,
            is_active=False)

        self.assertEqual(account.active_staff_count(), 0)
        self.assertEqual(account.active_admin_count(), 0)

    def test_has_free_admin_slot_until_the_plan_limit(self):
        plan = self.make_plan(plan_key="premium", max_seats=50, max_admins=2)
        account = self.make_account(plan=plan)
        self.make_user_profile(
            "admin-1", account=account, role=UserProfile.Role.ADMIN)
        self.assertTrue(account.has_free_admin_slot())

        self.make_user_profile(
            "admin-2", account=account, role=UserProfile.Role.ADMIN)
        self.assertEqual(account.active_admin_count(), 2)
        self.assertFalse(account.has_free_admin_slot())


class UserProfileRoleTests(ProfilesTestMixin, TestCase):
    def test_owner(self):
        _, profile = self.make_user_profile(
            "role-owner", role=UserProfile.Role.OWNER)

        self.assertTrue(profile.is_owner)
        self.assertFalse(profile.is_admin)
        self.assertTrue(profile.is_team_admin)

    def test_admin(self):
        _, profile = self.make_user_profile(
            "role-admin", role=UserProfile.Role.ADMIN)

        self.assertFalse(profile.is_owner)
        self.assertTrue(profile.is_admin)
        self.assertTrue(profile.is_team_admin)

    def test_staff(self):
        _, profile = self.make_user_profile(
            "role-staff", role=UserProfile.Role.STAFF)

        self.assertFalse(profile.is_owner)
        self.assertFalse(profile.is_admin)
        self.assertFalse(profile.is_team_admin)


@FAST_TEST_SETTINGS
class UserProfileSignalAndModelTests(ProfilesTestMixin, TestCase):
    def test_user_delete_cascades_with_deferred_profile_loading(self):
        # The purge relies on user.delete() cascading to everything
        # personal. This raised a RecursionError before the __init__ fix.
        user, profile = self.make_user_profile("gone")
        EmailAddress.objects.create(
            user=user, email=user.email, verified=True, primary=True)

        User.objects.get(pk=user.pk).delete()

        self.assertFalse(User.objects.filter(pk=user.pk).exists())
        self.assertFalse(UserProfile.objects.filter(pk=profile.pk).exists())
        self.assertFalse(
            EmailAddress.objects.filter(email=user.email).exists())

    def test_user_creation_creates_profile_via_signal(self):
        user = User.objects.create_user(
            username="signal-user",
            email="signal@example.com",
            password=self.password,
        )

        self.assertTrue(hasattr(user, "userprofile"))
        self.assertEqual(user.userprofile.role, UserProfile.Role.OWNER)

    def test_saving_existing_user_does_not_create_second_profile(self):
        user, _ = self.make_user_profile("resave-user")

        user.first_name = "Changed"
        user.save()

        self.assertEqual(UserProfile.objects.filter(user=user).count(), 1)

    def test_saving_user_does_not_write_back_a_stale_profile(self):
        # user.userprofile is cached on the User. Logging in saves the
        # User (last_login); that must not overwrite a change another
        # request made to the profile in the meantime.
        user, profile = self.make_user_profile("stale-user")
        UserProfile.objects.filter(pk=profile.pk).update(
            annual_leave_days=Decimal("12.00"))

        self.client.force_login(user)  # saves user.last_login

        profile.refresh_from_db()
        self.assertEqual(profile.annual_leave_days, Decimal("12.00"))

    def test_profile_save_records_subdivision_and_weekend_history(self):
        _, profile = self.make_user_profile(
            "history-user",
            subdivision="BE",
            work_weekends=False,
        )

        profile.subdivision = "BY"
        profile.work_weekends = True
        profile.save()

        self.assertTrue(
            SubdivisionHistory.objects.filter(
                user_profile=profile,
                subdivision="BY",
            ).exists()
        )
        self.assertTrue(
            WorkWeekendsHistory.objects.filter(
                user_profile=profile,
                work_weekends=True,
            ).exists()
        )
        self.assertEqual(profile.get_subdivision_on(
            timezone.localdate()), "BY")
        self.assertTrue(profile.get_work_weekends_on(timezone.localdate()))

    def test_profile_save_without_changes_adds_no_history(self):
        _, profile = self.make_user_profile("no-change-user")
        subdivision_count = SubdivisionHistory.objects.filter(
            user_profile=profile).count()
        weekends_count = WorkWeekendsHistory.objects.filter(
            user_profile=profile).count()

        profile.save()

        self.assertEqual(
            SubdivisionHistory.objects.filter(
                user_profile=profile).count(),
            subdivision_count,
        )
        self.assertEqual(
            WorkWeekendsHistory.objects.filter(
                user_profile=profile).count(),
            weekends_count,
        )

    def test_get_subdivision_on_uses_history_for_past_dates(self):
        _, profile = self.make_user_profile(
            "past-subdivision", subdivision="BE")
        SubdivisionHistory.objects.create(
            user_profile=profile,
            subdivision="BY",
            effective_from=date(2020, 1, 1),
        )

        self.assertEqual(profile.get_subdivision_on(date(2021, 6, 1)), "BY")
        self.assertEqual(
            profile.get_subdivision_on(timezone.localdate()), "BE")

    def test_get_work_weekends_on_uses_history_for_past_dates(self):
        _, profile = self.make_user_profile(
            "past-weekends", work_weekends=False)
        WorkWeekendsHistory.objects.create(
            user_profile=profile,
            work_weekends=True,
            effective_from=date(2020, 1, 1),
        )

        self.assertTrue(profile.get_work_weekends_on(date(2021, 6, 1)))
        self.assertFalse(
            profile.get_work_weekends_on(timezone.localdate()))

    def test_history_lookups_see_a_change_saved_after_a_cached_lookup(self):
        # get_*_on() caches the history per instance; save() must drop
        # that cache, or the same instance keeps returning the old value.
        _, profile = self.make_user_profile(
            "cached-history", subdivision="BE", work_weekends=False)
        today = timezone.localdate()
        self.assertEqual(profile.get_subdivision_on(today), "BE")
        self.assertFalse(profile.get_work_weekends_on(today))

        profile.subdivision = "BY"
        profile.work_weekends = True
        profile.save()

        self.assertEqual(profile.get_subdivision_on(today), "BY")
        self.assertTrue(profile.get_work_weekends_on(today))

    def test_new_profile_logs_weekends_but_not_a_blank_subdivision(self):
        user = User.objects.create_user(
            username="fresh-user",
            email="fresh@example.com",
            password=self.password,
        )

        profile = user.userprofile
        self.assertFalse(profile.subdivision_history.exists())
        self.assertEqual(
            list(profile.work_weekends_history.values_list(
                "work_weekends", flat=True)),
            [False],
        )

    def test_saving_a_partially_loaded_profile_adds_no_history(self):
        # With .only()/.defer() the original values are unknown; save()
        # must not treat that as a change and log a history row.
        _, profile = self.make_user_profile("deferred-user")
        counts = (
            profile.subdivision_history.count(),
            profile.work_weekends_history.count(),
        )

        partial = UserProfile.objects.only(
            "id", "preferred_language").get(pk=profile.pk)
        partial.preferred_language = "en"
        partial.save(update_fields=["preferred_language"])

        self.assertEqual(
            (
                profile.subdivision_history.count(),
                profile.work_weekends_history.count(),
            ),
            counts,
        )

    def test_profile_country_delegates_to_business_details(self):
        account = self.make_account(country="DE")
        _, profile = self.make_user_profile("country-user", account=account)

        self.assertEqual(str(profile.country), "DE")

    def test_profile_country_is_none_without_account(self):
        _, profile = self.make_user_profile("no-account-country")

        self.assertIsNone(profile.country)

    def test_profile_country_is_none_without_business_details(self):
        account = Account.objects.create(
            account_status=Account.Status.TRIAL)
        _, profile = self.make_user_profile(
            "no-business-country", account=account)

        self.assertIsNone(profile.country)
        self.assertEqual(profile.get_holidays(2026), {})

    def test_profile_country_code_returns_the_business_country_code(self):
        account = self.make_account(country="AT")
        _, profile = self.make_user_profile("code-user", account=account)

        self.assertEqual(profile.country_code, "AT")

    def test_profile_country_code_is_none_without_account(self):
        _, profile = self.make_user_profile("no-account-code")

        self.assertIsNone(profile.country_code)

    def test_profile_country_code_is_none_without_business_details(self):
        account = Account.objects.create(
            account_status=Account.Status.TRIAL)
        _, profile = self.make_user_profile(
            "no-business-code", account=account)

        self.assertIsNone(profile.country_code)

    @patch("holidays.country_holidays")
    def test_get_holidays_uses_account_country_and_requested_subdivision(
        self,
        holidays_mock,
    ):
        holidays_mock.return_value = {"holiday": "Holiday"}
        account = self.make_account(country="DE")
        _, profile = self.make_user_profile(
            "holiday-user",
            account=account,
            subdivision="BE",
        )

        result = profile.get_holidays(2026, subdivision="BY")

        self.assertEqual(result, {"holiday": "Holiday"})
        holidays_mock.assert_called_once_with(
            "DE",
            subdiv="BY",
            language="de",
            years=2026,
        )

    @patch("holidays.country_holidays")
    def test_get_holidays_without_subdivision_omits_subdiv(
        self,
        holidays_mock,
    ):
        holidays_mock.return_value = {}
        account = self.make_account(country="DE")
        _, profile = self.make_user_profile(
            "no-subdiv-user",
            account=account,
            subdivision="",
        )

        profile.get_holidays(2026)

        holidays_mock.assert_called_once_with(
            "DE", language="de", years=2026)

    def test_invitation_validity_depends_on_status_and_expiry(self):
        invitation = self.make_invitation()
        self.assertTrue(invitation.is_valid())

        invitation.status = Invitation.Status.REVOKED
        invitation.save()
        self.assertFalse(invitation.is_valid())

        expired = self.make_invitation(
            email="expired@example.com",
            expires_at=timezone.now() - timedelta(days=1),
        )
        self.assertFalse(expired.is_valid())

    def test_invitation_expires_seven_days_after_creation(self):
        invitation = self.make_invitation()

        remaining = invitation.expires_at - timezone.now()

        self.assertGreater(remaining, timedelta(days=6, hours=23))
        self.assertLessEqual(remaining, timedelta(days=7))


# ======================================================================
# Signals
# ======================================================================
@FAST_TEST_SETTINGS
class InviteSignupSignalTests(ProfilesTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.account = self.make_account()
        _, self.owner_profile = self.make_user_profile(
            "invite-owner",
            account=self.account,
        )

    def make_new_user(self, username, email):
        return User.objects.create_user(
            username=username,
            email=email,
            password=self.password,
        )

    def test_invite_signup_links_matching_user_to_invited_account(self):
        invitation = self.make_invitation(
            account=self.account,
            invited_by=self.owner_profile,
            email="new.staff@example.com",
        )
        user = self.make_new_user("new-staff", "NEW.STAFF@example.com")
        request = SimpleNamespace(session={
            "invite_token": str(invitation.token),
            "invite_email": invitation.email,
        })

        handle_invite_signup(sender=None, request=request, user=user)

        user.userprofile.refresh_from_db()
        invitation.refresh_from_db()
        self.assertEqual(user.userprofile.account, self.account)
        self.assertEqual(user.userprofile.role, UserProfile.Role.STAFF)
        self.assertEqual(invitation.status, Invitation.Status.ACCEPTED)
        self.assertNotIn("invite_token", request.session)
        self.assertNotIn("invite_email", request.session)

    def accept_invite_as(self, username, email):
        invitation = self.make_invitation(
            account=self.account,
            invited_by=self.owner_profile,
            email=email,
        )
        user = self.make_new_user(username, email)
        request = SimpleNamespace(session={
            "invite_token": str(invitation.token),
            "invite_email": invitation.email,
        })
        handle_invite_signup(sender=None, request=request, user=user)
        return user

    def test_accepted_invite_emails_owner_with_leave_agreement_link(self):
        user = self.accept_invite_as("joined-staff", "joined@example.com")

        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        html, mimetype = message.alternatives[0]
        leave_agreement_url = settings.SITE_URL + reverse(
            "employee-leave-agreement", args=[user.userprofile.pk])
        self.assertEqual(message.to, [self.owner_profile.user.email])
        self.assertIn("joined@example.com", message.subject)
        self.assertIn("joined@example.com", message.body)
        self.assertIn("Urlaubsvereinbarung", message.body)
        self.assertIn(leave_agreement_url, message.body)
        self.assertEqual(mimetype, "text/html")
        self.assertIn("joined@example.com", html)
        self.assertIn(leave_agreement_url, html)

    def test_plain_text_accepted_invite_email_is_not_html_escaped(self):
        self.owner_profile.first_name = "D'Angelo"
        self.owner_profile.save()

        self.accept_invite_as("joined-apostrophe", "o'neil@example.com")

        message = mail.outbox[0]
        self.assertIn("| o'neil@example.com |", message.subject)
        self.assertTrue(message.body.startswith("Hallo D'Angelo,"))
        self.assertIn("dass o'neil@example.com Ihre Einladung", message.body)

    def test_accepted_invite_email_is_logged_by_profile_not_address(self):
        # INFO lines go to the production logs: no email addresses
        with self.assertLogs("profiles.utils", level="INFO") as logs:
            self.accept_invite_as("joined-log", "joined-log@example.com")

        output = "\n".join(logs.output)
        self.assertIn(
            f"email sent to profile {self.owner_profile.pk}", output)
        self.assertNotIn(self.owner_profile.user.email, output)

    def test_accepted_invite_email_uses_owner_language(self):
        self.owner_profile.preferred_language = "en"
        self.owner_profile.save()

        self.accept_invite_as("joined-en", "joined-en@example.com")

        message = mail.outbox[0]
        self.assertIn("Set leave agreement", message.alternatives[0][0])
        self.assertIn('<html lang="en">', message.alternatives[0][0])
        self.assertIn("Next step: set the leave agreement", message.body)
        self.assertNotIn("Nächster Schritt", message.body)

    def test_accepted_invite_signup_survives_email_failure(self):
        with patch(
            "profiles.signals.send_invite_accepted_email",
            side_effect=RuntimeError("smtp down"),
        ), self.assertLogs("profiles.signals", level="ERROR"):
            user = self.accept_invite_as("mail-down", "mail-down@example.com")

        user.userprofile.refresh_from_db()
        self.assertEqual(user.userprofile.account, self.account)
        self.assertEqual(user.userprofile.role, UserProfile.Role.STAFF)

    def test_no_email_when_invite_is_not_accepted(self):
        invitation = self.make_invitation(
            account=self.account,
            invited_by=self.owner_profile,
            email="invited@example.com",
        )
        user = self.make_new_user("wrong-email-2", "wrong@example.com")
        request = SimpleNamespace(session={
            "invite_token": str(invitation.token),
            "invite_email": invitation.email,
        })

        handle_invite_signup(sender=None, request=request, user=user)

        self.assertEqual(len(mail.outbox), 0)

    def fill_seats(self, count):
        for i in range(count):
            self.make_user_profile(
                f"seat-holder-{i}",
                account=self.account,
                role=UserProfile.Role.STAFF,
            )

    def test_invite_signup_takes_the_last_free_seat(self):
        # The account has no plan, so TRIAL_MAX_SEATS applies.
        self.fill_seats(settings.TRIAL_MAX_SEATS - 1)
        invitation = self.make_invitation(
            account=self.account,
            invited_by=self.owner_profile,
            email="last-seat@example.com",
        )
        user = self.make_new_user("last-seat", "last-seat@example.com")
        request = SimpleNamespace(session={
            "invite_token": str(invitation.token),
            "invite_email": invitation.email,
        })

        handle_invite_signup(sender=None, request=request, user=user)

        user.userprofile.refresh_from_db()
        self.assertEqual(user.userprofile.account, self.account)

    def test_invite_signup_does_not_link_when_no_seat_is_free(self):
        # E.g. the last seat was taken between clicking the link and
        # finishing the signup.
        self.fill_seats(settings.TRIAL_MAX_SEATS)
        invitation = self.make_invitation(
            account=self.account,
            invited_by=self.owner_profile,
            email="no-seat@example.com",
        )
        user = self.make_new_user("no-seat", "no-seat@example.com")
        request = SimpleNamespace(session={
            "invite_token": str(invitation.token),
            "invite_email": invitation.email,
        })

        with self.assertLogs("profiles.signals", level="WARNING"):
            handle_invite_signup(sender=None, request=request, user=user)

        user.userprofile.refresh_from_db()
        invitation.refresh_from_db()
        self.assertIsNone(user.userprofile.account)
        self.assertEqual(user.userprofile.role, UserProfile.Role.OWNER)
        self.assertEqual(invitation.status, Invitation.Status.PENDING)
        self.assertEqual(request.session, {})

    def test_invite_signup_clears_session_when_email_does_not_match(self):
        invitation = self.make_invitation(
            account=self.account,
            invited_by=self.owner_profile,
            email="invited@example.com",
        )
        user = self.make_new_user("wrong-email", "wrong@example.com")
        request = SimpleNamespace(session={
            "invite_token": str(invitation.token),
            "invite_email": invitation.email,
        })

        handle_invite_signup(sender=None, request=request, user=user)

        user.userprofile.refresh_from_db()
        invitation.refresh_from_db()
        self.assertIsNone(user.userprofile.account)
        self.assertEqual(invitation.status, Invitation.Status.PENDING)
        self.assertEqual(request.session, {})

    def test_invite_signup_does_nothing_without_token_in_session(self):
        user = self.make_new_user("no-token", "no-token@example.com")
        request = SimpleNamespace(session={})

        handle_invite_signup(sender=None, request=request, user=user)

        user.userprofile.refresh_from_db()
        self.assertIsNone(user.userprofile.account)
        self.assertEqual(user.userprofile.role, UserProfile.Role.OWNER)

    def test_invite_signup_ignores_unknown_token(self):
        user = self.make_new_user("unknown-token", "unknown@example.com")
        request = SimpleNamespace(
            session={"invite_token": str(uuid.uuid4())})

        handle_invite_signup(sender=None, request=request, user=user)

        user.userprofile.refresh_from_db()
        self.assertIsNone(user.userprofile.account)

    def test_invite_signup_ignores_revoked_invitation(self):
        invitation = self.make_invitation(
            account=self.account,
            invited_by=self.owner_profile,
            email="revoked@example.com",
            status=Invitation.Status.REVOKED,
        )
        user = self.make_new_user("revoked-user", "revoked@example.com")
        request = SimpleNamespace(session={
            "invite_token": str(invitation.token),
            "invite_email": invitation.email,
        })

        handle_invite_signup(sender=None, request=request, user=user)

        user.userprofile.refresh_from_db()
        invitation.refresh_from_db()
        self.assertIsNone(user.userprofile.account)
        self.assertEqual(invitation.status, Invitation.Status.REVOKED)

    def test_invite_signup_rejects_expired_invitation_and_clears_session(
        self,
    ):
        invitation = self.make_invitation(
            account=self.account,
            invited_by=self.owner_profile,
            email="late@example.com",
            expires_at=timezone.now() - timedelta(days=1),
        )
        user = self.make_new_user("late-user", "late@example.com")
        request = SimpleNamespace(session={
            "invite_token": str(invitation.token),
            "invite_email": invitation.email,
        })

        handle_invite_signup(sender=None, request=request, user=user)

        user.userprofile.refresh_from_db()
        invitation.refresh_from_db()
        self.assertIsNone(user.userprofile.account)
        self.assertEqual(invitation.status, Invitation.Status.PENDING)
        self.assertEqual(request.session, {})


# ======================================================================
# Forms
# ======================================================================
@FAST_TEST_SETTINGS
class UserProfileFormTests(ProfilesTestMixin, TestCase):
    def test_subdivision_choices_include_placeholder_and_known_country_regions(self):  # noqa
        choices = get_subdivision_choices()
        self.assertEqual(choices[0][0], "")
        self.assertIn(("BE", "Berlin"), choices)

    def test_profile_form_accepts_valid_profile_data_and_coerces_weekends(self):  # noqa
        form = UserProfileForm(
            data={
                "first_name": "Ada",
                "last_name": "Lovelace",
                "work_weekends": "True",
                "subdivision": "BE",
            },
        )

        self.assertTrue(form.is_valid(), form.errors)
        self.assertTrue(form.cleaned_data["work_weekends"])

    def test_profile_form_coerces_false_weekends(self):
        form = UserProfileForm(
            data={
                "first_name": "Ada",
                "last_name": "Lovelace",
                "work_weekends": "False",
                "subdivision": "BE",
            },
        )

        self.assertTrue(form.is_valid(), form.errors)
        self.assertFalse(form.cleaned_data["work_weekends"])

    def test_profile_form_rejects_subdivision_not_in_country_choices(self):
        form = UserProfileForm(
            data={
                "first_name": "Ada",
                "last_name": "Lovelace",
                "work_weekends": "False",
                "subdivision": "NOT-A-REGION",
            },
        )

        self.assertFalse(form.is_valid())
        self.assertIn("subdivision", form.errors)

    def test_profile_form_requires_subdivision_and_weekends(self):
        form = UserProfileForm(
            data={"first_name": "Ada", "last_name": "Lovelace"})

        self.assertFalse(form.is_valid())
        self.assertIn("subdivision", form.errors)
        self.assertIn("work_weekends", form.errors)


# ======================================================================
# Middleware
# ======================================================================
@FAST_TEST_SETTINGS
class ProfileMiddlewareTests(ProfilesTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.factory = RequestFactory()

    # --- OnboardingMiddleware ------------------------------------------
    def test_onboarding_middleware_redirects_owner_without_account(self):
        user, _ = self.make_user_profile(
            "no-account",
            account=None,
            has_consented=False,
        )
        request = self.factory.get("/dashboard/")
        request.user = user

        response = OnboardingMiddleware(ok_response)(request)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("onboarding"))

    def test_onboarding_middleware_redirects_staff_without_first_name(self):
        account = self.make_account()
        user, _ = self.make_user_profile(
            "needs-onboard",
            account=account,
            role=UserProfile.Role.STAFF,
            first_name="",
        )
        request = self.factory.get("/dashboard/")
        request.user = user

        response = OnboardingMiddleware(ok_response)(request)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("employee_onboard"))

    def test_onboarding_middleware_treats_admin_like_staff(self):
        # Normally impossible (only onboarded staff are promoted), but an
        # admin without a name must not loop between onboarding pages.
        account = self.make_account()
        user, _ = self.make_user_profile(
            "admin-needs-onboard",
            account=account,
            role=UserProfile.Role.ADMIN,
            first_name="",
        )
        request = self.factory.get("/dashboard/")
        request.user = user

        response = OnboardingMiddleware(ok_response)(request)

        self.assertEqual(response.url, reverse("employee_onboard"))
        self.login(user)
        self.assertEqual(
            self.client.get(reverse("employee_onboard")).status_code, 200)

    def test_onboarding_middleware_redirects_staff_with_null_first_name(self):
        account = self.make_account()
        user, profile = self.make_user_profile(
            "null-first-name",
            account=account,
            role=UserProfile.Role.STAFF,
        )
        UserProfile.objects.filter(pk=profile.pk).update(first_name=None)
        user.refresh_from_db()
        request = self.factory.get("/dashboard/")
        request.user = user

        response = OnboardingMiddleware(ok_response)(request)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("employee_onboard"))

    def test_onboarding_middleware_does_not_redirect_staff_without_account(
        self,
    ):
        user, _ = self.make_user_profile(
            "staff-no-account",
            account=None,
            role=UserProfile.Role.STAFF,
            first_name="",
        )
        request = self.factory.get("/dashboard/")
        request.user = user

        response = OnboardingMiddleware(ok_response)(request)

        self.assertEqual(response.status_code, 200)

    def test_onboarding_middleware_does_not_redirect_owner_without_first_name(
        self,
    ):
        account = self.make_account()
        user, _ = self.make_user_profile(
            "owner-no-first-name",
            account=account,
            role=UserProfile.Role.OWNER,
            first_name="",
        )
        request = self.factory.get("/dashboard/")
        request.user = user

        response = OnboardingMiddleware(ok_response)(request)

        self.assertEqual(response.status_code, 200)

    def test_onboarding_middleware_allows_pricing_path_without_account(self):
        user, _ = self.make_user_profile(
            "pricing-no-account",
            account=None,
            role=UserProfile.Role.OWNER,
        )
        request = self.factory.get("/profiles/pricing/")
        request.user = user

        response = OnboardingMiddleware(ok_response)(request)

        self.assertEqual(response.status_code, 200)

    def test_onboarding_middleware_allows_employee_onboard_path(self):
        account = self.make_account()
        user, _ = self.make_user_profile(
            "onboard-path",
            account=account,
            role=UserProfile.Role.STAFF,
            first_name="",
        )
        request = self.factory.get("/profiles/employee-onboard/")
        request.user = user

        response = OnboardingMiddleware(ok_response)(request)

        self.assertEqual(response.status_code, 200)

    def test_onboarding_middleware_allows_other_allowed_paths_without_first_name(  # noqa
        self,
    ):
        account = self.make_account()
        user, _ = self.make_user_profile(
            "allowed-no-name",
            account=account,
            role=UserProfile.Role.STAFF,
            first_name="",
        )
        for path in ("/help/", "/profiles/set-language/", "/accounts/logout/"):
            with self.subTest(path=path):
                request = self.factory.get(path)
                request.user = user

                response = OnboardingMiddleware(ok_response)(request)

                self.assertEqual(response.status_code, 200)

    def test_onboarding_middleware_allows_onboarding_path_without_account(
        self,
    ):
        user, _ = self.make_user_profile(
            "allowed-path", account=None, has_consented=False)
        request = self.factory.get("/profiles/onboarding/")
        request.user = user

        response = OnboardingMiddleware(ok_response)(request)

        self.assertEqual(response.status_code, 200)

    def test_onboarding_middleware_lets_superuser_without_account_through(
        self,
    ):
        user, _ = self.make_user_profile(
            "super-user", account=None, has_consented=False)
        user.is_superuser = True
        user.save()
        request = self.factory.get("/admin/")
        request.user = user

        response = OnboardingMiddleware(ok_response)(request)

        self.assertEqual(response.status_code, 200)

    def test_onboarding_middleware_lets_onboarded_staff_through(self):
        account = self.make_account()
        user, _ = self.make_user_profile(
            "onboarded-staff",
            account=account,
            role=UserProfile.Role.STAFF,
            first_name="Staff",
            has_consented=False,
        )
        request = self.factory.get("/dashboard/")
        request.user = user

        response = OnboardingMiddleware(ok_response)(request)

        self.assertEqual(response.status_code, 200)

    def test_onboarding_middleware_ignores_anonymous_users(self):
        request = self.factory.get("/dashboard/")
        request.user = AnonymousUser()

        response = OnboardingMiddleware(ok_response)(request)

        self.assertEqual(response.status_code, 200)

    # --- AccountAccessMiddleware ---------------------------------------
    def test_account_access_middleware_locked_account_can_read(self):
        account = self.make_account(status=Account.Status.LOCKED)
        user, _ = self.make_user_profile("locked-user", account=account)

        for method in ("get", "head", "options"):
            with self.subTest(method=method):
                request = getattr(self.factory, method)("/dashboard/")
                request.user = user
                self.add_request_messages(request)

                response = AccountAccessMiddleware(ok_response)(request)

                self.assertEqual(response.status_code, 200)
                self.assertTrue(request.account_read_only)

    def test_account_access_middleware_blocks_writes_when_locked(self):
        account = self.make_account(status=Account.Status.LOCKED)
        owner, _ = self.make_user_profile("locked-owner", account=account)
        staff, _ = self.make_user_profile(
            "locked-staff", account=account, role=UserProfile.Role.STAFF)

        for user in (owner, staff):
            for method in ("post", "put", "patch", "delete"):
                with self.subTest(user=user.username, method=method):
                    request = getattr(self.factory, method)(
                        "/attendance/working-hours/")
                    request.user = user
                    self.add_request_messages(request)

                    response = AccountAccessMiddleware(ok_response)(request)

                    self.assertEqual(response.status_code, 302)
                    self.assertEqual(response.url, reverse("dashboard"))
                    self.assertEqual(
                        [m.level for m in get_messages(request)],
                        [django_messages.WARNING])

    def test_account_access_middleware_allows_writes_on_allowed_paths_when_locked(  # noqa
        self,
    ):
        account = self.make_account(status=Account.Status.LOCKED)
        user, _ = self.make_user_profile("locked-pay", account=account)

        for path in ("/billing/", "/billing/change-plan/",
                     "/profiles/set-language/", "/accounts/logout/"):
            with self.subTest(path=path):
                request = self.factory.post(path)
                request.user = user
                self.add_request_messages(request)

                response = AccountAccessMiddleware(ok_response)(request)

                self.assertEqual(response.status_code, 200)

    def test_account_access_middleware_expired_trial_is_read_only(self):
        account = self.make_account(
            status=Account.Status.TRIAL,
            trial_end_date=timezone.now() - timedelta(days=1),
        )
        user, _ = self.make_user_profile("trial-user", account=account)
        request = self.factory.get("/dashboard/")
        request.user = user
        self.add_request_messages(request)

        response = AccountAccessMiddleware(ok_response)(request)

        account.refresh_from_db()
        # Read access continues, but the request does not change the
        # account: lock_expired_trials does the move to LOCKED.
        self.assertEqual(response.status_code, 200)
        self.assertTrue(request.account_read_only)
        self.assertEqual(account.account_status, Account.Status.TRIAL)
        self.assertIsNone(account.locked_at)

    def test_account_access_middleware_blocks_post_on_expired_trial(self):
        account = self.make_account(
            status=Account.Status.TRIAL,
            trial_end_date=timezone.now() - timedelta(days=1),
        )
        user, _ = self.make_user_profile("trial-post", account=account)
        request = self.factory.post("/attendance/working-hours/")
        request.user = user
        self.add_request_messages(request)

        response = AccountAccessMiddleware(ok_response)(request)

        account.refresh_from_db()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("dashboard"))
        self.assertEqual(account.account_status, Account.Status.TRIAL)

    def test_account_access_middleware_does_not_flag_paid_accounts(self):
        account = self.make_account(status=Account.Status.ACTIVE)
        user, _ = self.make_user_profile("paid-flag", account=account)
        request = self.factory.post("/attendance/working-hours/")
        request.user = user
        self.add_request_messages(request)

        response = AccountAccessMiddleware(ok_response)(request)

        self.assertEqual(response.status_code, 200)
        self.assertFalse(getattr(request, "account_read_only", False))

    def test_account_access_middleware_allows_running_trial(self):
        account = self.make_account(
            status=Account.Status.TRIAL,
            trial_end_date=timezone.now() + timedelta(days=5),
        )
        user, _ = self.make_user_profile("running-trial", account=account)
        request = self.factory.get("/dashboard/")
        request.user = user
        self.add_request_messages(request)

        response = AccountAccessMiddleware(ok_response)(request)

        account.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(account.account_status, Account.Status.TRIAL)

    def test_account_access_middleware_leaves_paid_states_untouched(self):
        for status in (
            Account.Status.ACTIVE,
            Account.Status.GRACE,
            Account.Status.CANCELLED,
        ):
            with self.subTest(status=status):
                account = self.make_account(status=status)
                user, _ = self.make_user_profile(
                    f"paid-{status}", account=account)
                request = self.factory.get("/dashboard/")
                request.user = user
                self.add_request_messages(request)

                response = AccountAccessMiddleware(ok_response)(request)

                self.assertEqual(response.status_code, 200)

    def test_account_access_middleware_allows_employee_onboard_when_locked(
        self,
    ):
        account = self.make_account(status=Account.Status.LOCKED)
        user, _ = self.make_user_profile(
            "locked-onboard",
            account=account,
            role=UserProfile.Role.STAFF,
            first_name="",
        )
        request = self.factory.get("/profiles/employee-onboard/")
        request.user = user

        response = AccountAccessMiddleware(ok_response)(request)

        self.assertEqual(response.status_code, 200)

    def test_account_access_middleware_allows_locked_account_on_allowed_path(  # noqa
        self,
    ):
        account = self.make_account(status=Account.Status.LOCKED)
        user, _ = self.make_user_profile("locked-billing", account=account)
        request = self.factory.get("/billing/")
        request.user = user

        response = AccountAccessMiddleware(ok_response)(request)

        self.assertEqual(response.status_code, 200)

    def test_account_access_middleware_does_not_lock_expired_trial_on_allowed_path(  # noqa
        self,
    ):
        account = self.make_account(
            status=Account.Status.TRIAL,
            trial_end_date=timezone.now() - timedelta(days=1),
        )
        user, _ = self.make_user_profile("trial-pricing", account=account)
        request = self.factory.get("/profiles/pricing/")
        request.user = user

        response = AccountAccessMiddleware(ok_response)(request)

        account.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(account.account_status, Account.Status.TRIAL)

    # --- LanguagePreferenceMiddleware ----------------------------------
    def test_language_preference_middleware_sets_cookie_when_missing(self):
        account = self.make_account()
        user, _ = self.make_user_profile(
            "language-user",
            account=account,
            preferred_language="en",
        )
        request = self.factory.get("/dashboard/")
        request.user = user
        request.COOKIES = {}

        response = LanguagePreferenceMiddleware(
            lambda req: Mock(status_code=200, set_cookie=Mock())
        )(request)

        self.assertEqual(request.LANGUAGE_CODE, "en")
        response.set_cookie.assert_called_once_with(
            settings.LANGUAGE_COOKIE_NAME,
            "en",
        )
        translation.deactivate()

    def test_language_preference_middleware_respects_existing_cookie(self):
        account = self.make_account()
        user, _ = self.make_user_profile(
            "cookie-user",
            account=account,
            preferred_language="en",
        )
        request = self.factory.get("/dashboard/")
        request.user = user
        request.COOKIES = {settings.LANGUAGE_COOKIE_NAME: "de"}

        response = LanguagePreferenceMiddleware(
            lambda req: Mock(status_code=200, set_cookie=Mock())
        )(request)

        response.set_cookie.assert_not_called()

    def test_language_preference_middleware_ignores_anonymous_users(self):
        request = self.factory.get("/")
        request.user = AnonymousUser()
        request.COOKIES = {}

        response = LanguagePreferenceMiddleware(
            lambda req: Mock(status_code=200, set_cookie=Mock())
        )(request)

        response.set_cookie.assert_not_called()

    # --- DefaultLanguageMiddleware -------------------------------------
    def test_default_language_middleware_ignores_browser_language(self):
        request = self.factory.get("/", HTTP_ACCEPT_LANGUAGE="en-US,en")

        DefaultLanguageMiddleware(ok_response)(request)

        self.assertNotIn("HTTP_ACCEPT_LANGUAGE", request.META)

    def test_logged_out_visitor_gets_german_despite_english_browser(self):
        response = self.client.get(
            reverse("index"), HTTP_ACCEPT_LANGUAGE="en-US,en;q=0.9")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Content-Language"], "de")
        self.assertContains(response, '<html lang="de">')

    def test_logged_out_visitor_language_cookie_still_wins(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en"

        response = self.client.get(
            reverse("index"), HTTP_ACCEPT_LANGUAGE="de-DE,de")

        self.assertEqual(response.headers["Content-Language"], "en")
        self.assertContains(response, '<html lang="en">')

    # --- MaintenanceModeMiddleware -------------------------------------
    @override_settings(MAINTENANCE_MODE=True)
    def test_maintenance_mode_renders_public_503_but_allows_admin(self):
        public_request = self.factory.get("/dashboard/")
        public_request.user = AnonymousUser()
        public_response = MaintenanceModeMiddleware(ok_response)(
            public_request)
        admin_request = self.factory.get("/admin/")
        admin_request.user = AnonymousUser()
        admin_response = MaintenanceModeMiddleware(ok_response)(
            admin_request)

        self.assertEqual(public_response.status_code, 503)
        self.assertEqual(admin_response.status_code, 200)

    @override_settings(MAINTENANCE_MODE=False)
    def test_maintenance_mode_off_passes_requests_through(self):
        request = self.factory.get("/dashboard/")
        request.user = AnonymousUser()

        response = MaintenanceModeMiddleware(ok_response)(request)

        self.assertEqual(response.status_code, 200)


# ======================================================================
# Language + pricing views
# ======================================================================
@FAST_TEST_SETTINGS
class LanguageAndPricingViewTests(ProfilesTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.factory = RequestFactory()

    def test_set_language_persists_authenticated_user_preference(self):
        account = self.make_account()
        user, profile = self.make_user_profile(
            "set-language",
            account=account,
            preferred_language="de",
        )
        request = self.factory.post(
            reverse("set_language"),
            {
                "language": "en",
                "next": "/dashboard/",
            },
        )
        request.user = user

        response = set_language(request)

        profile.refresh_from_db()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, "/dashboard/")
        self.assertEqual(profile.preferred_language, "en")
        self.assertEqual(response.cookies[settings.LANGUAGE_COOKIE_NAME].value,
                         "en")

    def test_set_language_keeps_query_string_of_next_url(self):
        request = self.factory.post(
            reverse("set_language"),
            {"language": "en", "next": "/billing/?subscription_plan=basic"},
        )
        request.user = AnonymousUser()

        response = set_language(request)

        self.assertEqual(response.url, "/billing/?subscription_plan=basic")

    def test_language_form_next_includes_query_string(self):
        response = self.client.get(reverse("pricing") + "?foo=bar")

        self.assertContains(
            response,
            f'name="next" value="{reverse("pricing")}?foo=bar"',
        )

    @patch("profiles.views.sync_customer_locale")
    def test_set_language_syncs_stripe_locale_on_change(self, sync_locale):
        account = self.make_account()
        user, profile = self.make_user_profile(
            "set-language-sync",
            account=account,
            preferred_language="de",
        )
        request = self.factory.post(
            reverse("set_language"), {"language": "en", "next": "/"})
        request.user = user

        set_language(request)

        sync_locale.assert_called_once_with(profile)
        self.assertEqual(
            sync_locale.call_args.args[0].preferred_language, "en")

    @patch("profiles.views.sync_customer_locale")
    def test_set_language_skips_stripe_sync_when_unchanged(self, sync_locale):
        account = self.make_account()
        user, _profile = self.make_user_profile(
            "set-language-nosync",
            account=account,
            preferred_language="en",
        )
        request = self.factory.post(
            reverse("set_language"), {"language": "en", "next": "/"})
        request.user = user

        set_language(request)

        sync_locale.assert_not_called()

    def test_set_language_ignores_invalid_language(self):
        account = self.make_account()
        user, profile = self.make_user_profile(
            "invalid-language",
            account=account,
            preferred_language="de",
        )
        request = self.factory.post(
            reverse("set_language"),
            {
                "language": "xx",
                "next": "/dashboard/",
            },
        )
        request.user = user

        response = set_language(request)

        profile.refresh_from_db()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(profile.preferred_language, "de")
        self.assertNotIn(settings.LANGUAGE_COOKIE_NAME, response.cookies)

    def test_set_language_works_for_anonymous_users(self):
        response = self.client.post(reverse("set_language"), {
            "language": "en",
            "next": "/help/",
        })

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, "/help/")
        self.assertEqual(
            response.cookies[settings.LANGUAGE_COOKIE_NAME].value, "en")

    def test_set_language_falls_back_to_referer_then_root(self):
        with_referer = self.client.post(
            reverse("set_language"),
            {"language": "en"},
            HTTP_REFERER="/help/",
        )
        without_referer = self.client.post(
            reverse("set_language"), {"language": "en"})

        self.assertEqual(with_referer.url, "/help/")
        self.assertEqual(without_referer.url, "/")

    def test_set_language_rejects_get_requests(self):
        response = self.client.get(reverse("set_language"))

        self.assertEqual(response.status_code, 405)

    def test_pricing_lists_active_plans_ordered_by_price_and_current_plan(self):  # noqa
        current_plan = self.make_plan(plan_key="micro", price="9.00")
        self.make_plan(plan_key="small", price="19.00")
        SubscriptionPlan.objects.create(
            plan_key="inactive",
            display_name="Inactive",
            price_eur="1.00",
            max_seats=1,
            is_active=False,
        )
        account = self.make_account(
            status=Account.Status.ACTIVE,
            plan=current_plan,
        )
        user, _ = self.make_user_profile("pricing-user", account=account)
        self.login(user)

        response = self.client.get(reverse("pricing"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [plan.plan_key for plan in response.context["pricing_list"]],
            ["micro", "small"],
        )
        self.assertTrue(response.context["has_active_subscription"])
        self.assertFalse(response.context["is_cancelled"])
        self.assertEqual(response.context["current_plan_key"], "micro")

    def test_pricing_flags_cancelled_subscription(self):
        plan = self.make_plan(plan_key="micro")
        account = self.make_account(
            status=Account.Status.CANCELLED, plan=plan)
        user, _ = self.make_user_profile("cancelled-user", account=account)
        self.login(user)

        response = self.client.get(reverse("pricing"))

        self.assertTrue(response.context["has_active_subscription"])
        self.assertTrue(response.context["is_cancelled"])
        self.assertEqual(response.context["current_plan_key"], "micro")

    def test_pricing_warns_before_a_switch_to_fewer_admin_places(self):
        self.make_plan(plan_key="small", max_admins=0, price="19.00")
        self.make_plan(plan_key="plus", max_admins=1, price="39.00")
        premium = self.make_plan(
            plan_key="premium", max_seats=50, max_admins=2, price="69.00")
        account = self.make_account(plan=premium)
        user, _ = self.make_user_profile("pricing-owner", account=account)
        self.make_user_profile(
            "pricing-admin", account=account, role=UserProfile.Role.ADMIN)
        self.login(user)

        response = self.client.get(reverse("pricing"))

        self.assertEqual(response.context["admin_count"], 1)
        self.assertEqual(response.context["current_max_admins"], 2)
        # Small and Plus have fewer admin places than Premium
        self.assertContains(response, 'data-resets-admins="true"', count=2)
        self.assertContains(response, 'id="modal-admin-warning"')

    def test_pricing_does_not_warn_without_admins(self):
        self.make_plan(plan_key="small", max_admins=0, price="19.00")
        premium = self.make_plan(
            plan_key="premium", max_seats=50, max_admins=2, price="69.00")
        account = self.make_account(plan=premium)
        user, _ = self.make_user_profile("pricing-owner", account=account)
        self.login(user)

        response = self.client.get(reverse("pricing"))

        self.assertNotContains(response, 'data-resets-admins="true"')

    def test_pricing_for_locked_account_shows_no_active_subscription(self):
        self.make_plan(plan_key="micro")
        account = self.make_account(status=Account.Status.LOCKED)
        user, _ = self.make_user_profile("locked-pricing", account=account)
        self.login(user)

        response = self.client.get(reverse("pricing"))

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["has_active_subscription"])
        self.assertIsNone(response.context["current_plan_key"])

    def test_pricing_is_public_for_anonymous_users(self):
        self.make_plan(plan_key="micro")

        response = self.client.get(reverse("pricing"))

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["has_active_subscription"])
        self.assertFalse(response.context["is_cancelled"])
        self.assertIsNone(response.context["current_plan_key"])

    def test_pricing_highlights_the_recommended_plan_only(self):
        self.make_plan(plan_key="micro", price="12.00")
        self.make_plan(plan_key="small", price="20.00")
        self.make_plan(plan_key="plus", price="35.00")

        response = self.client.get(reverse("pricing"))

        self.assertContains(
            response, '<div class="card card-recommended" id="small">')
        self.assertContains(response, '<div class="card" id="micro">')
        self.assertContains(
            response, "Empfohlen für die meisten Betriebe", count=1)

    def test_pricing_states_the_flat_price_and_the_payment_provider(self):
        self.make_plan(plan_key="micro")

        response = self.client.get(reverse("pricing"))

        self.assertContains(
            response, "Festpreis für das ganze Team – nicht pro Mitarbeiter")
        self.assertContains(
            response,
            "Die Zahlung wickelt der Zahlungsdienstleister Stripe ab.")

    def test_pricing_comparison_table_has_one_column_per_plan(self):
        self.make_plan(plan_key="micro", price="12.00", max_seats=5)
        self.make_plan(
            plan_key="premium", price="90.00", max_seats=50, max_admins=2)

        response = self.client.get(reverse("pricing"))
        table = response.content.decode().split(
            'id="compare-heading"')[1].split("</table>")[0]

        self.assertIn('<th scope="col">Micro</th>', table)
        self.assertIn('<th scope="col">Premium</th>', table)
        self.assertIn("<td>12€</td>", table)
        self.assertIn("<td>bis 50</td>", table)
        self.assertIn("<td>2</td>", table)
        # One tick per plan for every feature of every plan
        self.assertEqual(
            table.count("&#10004;"), 2 * len(FEATURES_IN_EVERY_PLAN))

    def test_pricing_has_no_anchor_or_table_without_plans(self):
        with self.assertLogs("profiles.views", level="ERROR"):
            response = self.client.get(reverse("pricing"))

        self.assertNotContains(response, "Festpreis für das ganze Team")
        self.assertNotContains(response, 'id="compare-heading"')

    def test_pricing_logs_error_when_no_active_plans_exist(self):
        with self.assertLogs("profiles.views", level="ERROR"):
            response = self.client.get(reverse("pricing"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["pricing_list"]), 0)

    def test_set_language_rejects_unsafe_next_urls(self):
        unsafe_urls = (
            "https://evil.example.com/phish",
            "//evil.example.com/phish",
            "javascript:alert(1)",
        )
        for next_url in unsafe_urls:
            with self.subTest(next_url=next_url):
                response = self.client.post(reverse("set_language"), {
                    "language": "en",
                    "next": next_url,
                })

                self.assertEqual(response.status_code, 302)
                self.assertEqual(response.url, "/")
                # The language switch itself still applies
                self.assertEqual(
                    response.cookies[settings.LANGUAGE_COOKIE_NAME].value,
                    "en",
                )

    def test_set_language_allows_same_host_absolute_next_url(self):
        response = self.client.post(reverse("set_language"), {
            "language": "en",
            "next": "http://testserver/help/",
        })

        self.assertEqual(response.url, "http://testserver/help/")

    def test_set_language_rejects_unsafe_referer_fallback(self):
        response = self.client.post(
            reverse("set_language"),
            {"language": "en"},
            HTTP_REFERER="https://evil.example.com/",
        )

        self.assertEqual(response.url, "/")

    def test_set_language_rejects_unsafe_next_even_for_invalid_language(self):
        response = self.client.post(reverse("set_language"), {
            "language": "xx",
            "next": "https://evil.example.com/",
        })

        self.assertEqual(response.url, "/")
        self.assertNotIn(settings.LANGUAGE_COOKIE_NAME, response.cookies)

# ======================================================================
# Onboarding + consent
# ======================================================================


@FAST_TEST_SETTINGS
class OnboardingAndConsentViewTests(ProfilesTestMixin, TestCase):

    def onboarding_payload(self, **overrides):
        data = {
            "agb": "on",
            "datenschutz": "on",
            "av_vertrag": "on",
            "b2b": "on",
            "name": " New Company ",
            "local_tax_id": "12/345/67890",
            "first_name": "Grace",
            "last_name": "Hopper",
            "work_weekends": "False",
            "subdivision": "BE",
        }
        data.update(overrides)
        # Passing None removes the field from the payload.
        return {k: v for k, v in data.items() if v is not None}

    def employee_payload(self, **overrides):
        data = {
            "first_name": "Staff",
            "last_name": "Member",
            "work_weekends": "True",
            "subdivision": "BE",
        }
        data.update(overrides)
        return {k: v for k, v in data.items() if v is not None}

    def test_onboarding_requires_login(self):
        response = self.client.get(reverse("onboarding"))

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(reverse("account_login")))

    def test_onboarding_get_shows_forms_for_owner_without_account(self):
        user, _ = self.make_user_profile(
            "onboarding-get",
            account=None,
            has_consented=False,
        )
        self.login(user)

        response = self.client.get(reverse("onboarding"))

        self.assertEqual(response.status_code, 200)
        self.assertIn("consent_form", response.context)
        self.assertIn("business_details_form", response.context)
        self.assertIn("profile_form", response.context)

    def test_onboarding_post_creates_account_business_and_consent_records(self):  # noqa
        user, profile = self.make_user_profile(
            "onboarding-post",
            account=None,
            has_consented=False,
        )
        self.login(user)

        response = self.client.post(
            reverse("onboarding"), self.onboarding_payload())

        profile.refresh_from_db()
        self.assertRedirects(
            response,
            reverse("index"),
            fetch_redirect_response=False,
        )
        self.assertIsNotNone(profile.account)
        self.assertTrue(profile.has_consented)
        self.assertEqual(profile.first_name, "Grace")
        self.assertEqual(profile.subdivision, "BE")
        self.assertEqual(profile.account.business_details.name, "New Company")
        self.assertEqual(
            profile.account.business_details.local_tax_id, "12/345/67890")
        # agb, gdpr, avv and b2b are all recorded for owners
        self.assertEqual(profile.consent_records.count(), 4)
        hashes = dict(profile.consent_records.values_list(
            "document_type", "document_hash"))
        self.assertEqual(set(hashes), {"agb", "gdpr", "avv", "b2b"})
        for doc_type in LOCAL_DOCS:
            self.assertEqual(hashes[doc_type], local_doc_hash(doc_type))
        self.assertEqual(hashes["b2b"], b2b_hash())

    def test_onboarding_starts_a_trial_ending_on_the_last_second_of_the_day(
        self,
    ):
        user, profile = self.make_user_profile(
            "onboarding-trial", account=None, has_consented=False)
        self.login(user)

        self.client.post(reverse("onboarding"), self.onboarding_payload())

        profile.refresh_from_db()
        account = profile.account
        trial_end = timezone.localtime(account.trial_end_date)
        self.assertEqual(account.account_status, Account.Status.TRIAL)
        self.assertIsNone(account.subscription_plan)
        self.assertIsNotNone(account.trial_start_date)
        self.assertEqual(
            trial_end.date(),
            timezone.localdate() + timedelta(days=settings.TRIAL_DAYS),
        )
        self.assertEqual((trial_end.hour, trial_end.minute), (23, 59))

    def test_onboarding_records_ip_and_user_agent_on_consent(self):
        user, profile = self.make_user_profile(
            "onboarding-ip", account=None, has_consented=False)
        self.login(user)

        self.client.post(
            reverse("onboarding"),
            self.onboarding_payload(),
            HTTP_X_REAL_IP="203.0.113.5",
            HTTP_USER_AGENT="TestAgent/1.0",
        )

        record = profile.consent_records.first()
        self.assertEqual(record.ip_address, "203.0.113.5")
        self.assertEqual(record.user_agent, "TestAgent/1.0")

    @HEROKU_IP_SETTINGS
    def test_onboarding_on_heroku_records_the_forwarded_client_ip(self):
        # Heroku sends no X-Real-IP: REMOTE_ADDR is its router, the
        # client is the last X-Forwarded-For entry.
        user, profile = self.make_user_profile(
            "onboarding-heroku-ip", account=None, has_consented=False)
        self.login(user)

        self.client.post(
            reverse("onboarding"),
            self.onboarding_payload(),
            HTTP_X_FORWARDED_FOR="198.51.100.1, 203.0.113.5",
            REMOTE_ADDR="10.0.0.1",
        )

        record = profile.consent_records.first()
        self.assertEqual(record.ip_address, "203.0.113.5")

    def test_onboarding_requires_b2b_confirmation(self):
        user, profile = self.make_user_profile(
            "onboarding-no-b2b", account=None, has_consented=False)
        self.login(user)

        response = self.client.post(
            reverse("onboarding"), self.onboarding_payload(b2b=None))

        profile.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertIn("b2b", response.context["consent_form"].errors)
        self.assertIsNone(profile.account)
        self.assertFalse(profile.has_consented)
        self.assertEqual(Account.objects.count(), 0)
        self.assertEqual(ConsentRecord.objects.count(), 0)

    def test_onboarding_allows_blank_tax_id(self):
        user, profile = self.make_user_profile(
            "onboarding-no-tax-id", account=None, has_consented=False)
        self.login(user)

        response = self.client.post(
            reverse("onboarding"),
            self.onboarding_payload(local_tax_id=""),
        )

        profile.refresh_from_db()
        self.assertRedirects(
            response, reverse("index"), fetch_redirect_response=False)
        self.assertIsNotNone(profile.account)
        self.assertFalse(profile.account.business_details.local_tax_id)

    def test_onboarding_allows_tax_id_of_20_characters_but_not_21(self):
        user, profile = self.make_user_profile(
            "onboarding-tax-length", account=None, has_consented=False)
        self.login(user)

        too_long = self.client.post(
            reverse("onboarding"),
            self.onboarding_payload(local_tax_id="1" * 21),
        )
        profile.refresh_from_db()
        self.assertEqual(too_long.status_code, 200)
        self.assertIn(
            "local_tax_id",
            too_long.context["business_details_form"].errors,
        )
        self.assertIsNone(profile.account)

        max_length = self.client.post(
            reverse("onboarding"),
            self.onboarding_payload(local_tax_id="1" * 20),
        )
        profile.refresh_from_db()
        self.assertRedirects(
            max_length, reverse("index"), fetch_redirect_response=False)
        self.assertEqual(
            profile.account.business_details.local_tax_id, "1" * 20)

    def test_onboarding_rejects_invalid_subdivision(self):
        user, profile = self.make_user_profile(
            "onboarding-invalid", account=None, has_consented=False)
        self.login(user)

        response = self.client.post(
            reverse("onboarding"),
            self.onboarding_payload(subdivision="NOT-A-REGION"),
        )

        profile.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertIn(
            "subdivision", response.context["profile_form"].errors)
        self.assertIsNone(profile.account)
        self.assertEqual(Account.objects.count(), 0)

    def test_onboarding_redirects_when_profile_already_has_account(self):
        account = self.make_account()
        user, _ = self.make_user_profile("already-onboarded", account=account)
        self.login(user)

        response = self.client.get(reverse("onboarding"))

        self.assertRedirects(response, reverse("dashboard"))

    def test_onboarding_double_submit_creates_only_one_account(self):
        # A double click sends the form twice. Simulate the first request
        # finishing after the second one passed the check at the top of
        # the view, but before it creates an account.
        user, profile = self.make_user_profile(
            "double-submit",
            account=None,
            has_consented=False,
        )
        self.login(user)
        first_account = self.make_account()

        def first_request_finishes(documents):
            UserProfile.objects.filter(pk=profile.pk).update(
                account=first_account, has_consented=True)
            return resolve_consent_hashes(documents)

        with patch("profiles.views.resolve_consent_hashes",
                   side_effect=first_request_finishes):
            response = self.client.post(
                reverse("onboarding"), self.onboarding_payload())

        self.assertRedirects(
            response, reverse("dashboard"), fetch_redirect_response=False)
        profile.refresh_from_db()
        self.assertEqual(profile.account, first_account)
        self.assertEqual(Account.objects.count(), 1)
        self.assertEqual(ConsentRecord.objects.count(), 0)

    def test_employee_onboard_get_shows_profile_form_only(self):
        account = self.make_account()
        user, _ = self.make_user_profile(
            "employee-onboard-get",
            account=account,
            role=UserProfile.Role.STAFF,
            first_name="",
        )
        self.login(user)

        response = self.client.get(reverse("employee_onboard"))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "profiles/employee_onboard.html")
        self.assertIn("profile_form", response.context)
        self.assertNotIn("consent_form", response.context)

    def test_employee_onboard_privacy_note_is_translated(self):
        account = self.make_account()
        user, _ = self.make_user_profile(
            "employee-onboard-en",
            account=account,
            role=UserProfile.Role.STAFF,
            first_name="",
        )
        self.login(user)
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en"

        response = self.client.get(reverse("employee_onboard"))

        self.assertContains(
            response,
            "You can find information on how your data is processed in the "
            f'<a href="{reverse("privacy_policy")}" target="_blank">'
            "Privacy Policy</a>.")

    def test_employee_onboard_post_updates_existing_staff_profile(self):
        account = self.make_account()
        user, profile = self.make_user_profile(
            "employee-onboard",
            account=account,
            role=UserProfile.Role.STAFF,
            first_name="",
            last_name="",
            subdivision="BE",
            work_weekends=False,
        )
        self.login(user)
        profile_count = UserProfile.objects.count()

        response = self.client.post(
            reverse("employee_onboard"),
            self.employee_payload(subdivision="BY"),
        )

        profile.refresh_from_db()
        self.assertRedirects(response, reverse("dashboard"))
        # Regression: the form must update the existing profile, not try
        # to insert a new one without a user (IntegrityError on user_id).
        self.assertEqual(UserProfile.objects.count(), profile_count)
        self.assertEqual(profile.user, user)
        self.assertEqual(profile.account, account)
        self.assertEqual(profile.role, UserProfile.Role.STAFF)
        self.assertEqual(profile.first_name, "Staff")
        self.assertEqual(profile.last_name, "Member")
        self.assertEqual(profile.subdivision, "BY")
        self.assertTrue(profile.work_weekends)
        self.assertEqual(profile.subdivision_history.first().subdivision, "BY")

    def test_employee_onboard_ignores_fields_outside_the_form(self):
        account = self.make_account()
        other_account = self.make_account(name="Other GmbH")
        user, profile = self.make_user_profile(
            "employee-mass-assign",
            account=account,
            role=UserProfile.Role.STAFF,
            first_name="",
        )
        self.login(user)

        self.client.post(reverse("employee_onboard"), self.employee_payload(
            role=UserProfile.Role.OWNER,
            account=other_account.pk,
            annual_leave_days="99",
        ))

        profile.refresh_from_db()
        self.assertEqual(profile.first_name, "Staff")
        self.assertEqual(profile.role, UserProfile.Role.STAFF)
        self.assertEqual(profile.account, account)
        self.assertEqual(profile.annual_leave_days, Decimal("0"))

    def test_employee_onboard_does_not_create_consent_records(self):
        account = self.make_account()
        user, profile = self.make_user_profile(
            "employee-no-consent-records",
            account=account,
            role=UserProfile.Role.STAFF,
            first_name="",
        )
        self.login(user)

        self.client.post(
            reverse("employee_onboard"), self.employee_payload())

        self.assertEqual(profile.consent_records.count(), 0)
        self.assertEqual(ConsentRecord.objects.count(), 0)

    def test_employee_onboard_rejects_invalid_subdivision(self):
        account = self.make_account()
        user, profile = self.make_user_profile(
            "employee-bad-region",
            account=account,
            role=UserProfile.Role.STAFF,
            first_name="",
            subdivision="BE",
        )
        self.login(user)

        response = self.client.post(
            reverse("employee_onboard"),
            self.employee_payload(subdivision="NOT-A-REGION"),
        )

        profile.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertIn("subdivision", response.context["profile_form"].errors)
        self.assertEqual(profile.first_name, "")
        self.assertEqual(profile.subdivision, "BE")

    def test_employee_onboard_requires_names_and_weekend_choice(self):
        account = self.make_account()
        user, profile = self.make_user_profile(
            "employee-missing-fields",
            account=account,
            role=UserProfile.Role.STAFF,
            first_name="",
        )
        self.login(user)

        response = self.client.post(
            reverse("employee_onboard"),
            self.employee_payload(first_name=None, work_weekends=None),
        )

        profile.refresh_from_db()
        errors = response.context["profile_form"].errors
        self.assertEqual(response.status_code, 200)
        self.assertIn("first_name", errors)
        self.assertIn("work_weekends", errors)
        self.assertEqual(profile.first_name, "")

    def test_staff_without_first_name_is_sent_to_employee_onboard(self):
        account = self.make_account()
        user, _ = self.make_user_profile(
            "staff-redirected",
            account=account,
            role=UserProfile.Role.STAFF,
            first_name="",
        )
        self.login(user)

        response = self.client.get(reverse("dashboard"))

        self.assertRedirects(
            response,
            reverse("employee_onboard"),
            fetch_redirect_response=False,
        )

    def test_staff_can_reach_dashboard_after_employee_onboard(self):
        account = self.make_account()
        user, _ = self.make_user_profile(
            "staff-onboard-flow",
            account=account,
            role=UserProfile.Role.STAFF,
            first_name="",
        )
        self.login(user)

        self.client.post(
            reverse("employee_onboard"), self.employee_payload())
        response = self.client.get(reverse("dashboard"))

        self.assertEqual(response.status_code, 200)

    def test_staff_on_locked_account_can_onboard_without_redirect_loop(self):
        account = self.make_account(
            status=Account.Status.LOCKED, locked_at=timezone.now())
        user, profile = self.make_user_profile(
            "staff-locked-onboard",
            account=account,
            role=UserProfile.Role.STAFF,
            first_name="",
        )
        self.login(user)

        # Dashboard -> onboarding first
        response = self.client.get(reverse("dashboard"))
        self.assertRedirects(
            response,
            reverse("employee_onboard"),
            fetch_redirect_response=False,
        )

        # Onboarding page itself is reachable on a locked account
        response = self.client.get(reverse("employee_onboard"))
        self.assertEqual(response.status_code, 200)

        # Completing it works; the locked account is then read-only
        response = self.client.post(
            reverse("employee_onboard"), self.employee_payload())
        self.assertRedirects(
            response, reverse("dashboard"), fetch_redirect_response=False)
        profile.refresh_from_db()
        self.assertEqual(profile.first_name, "Staff")

        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.wsgi_request.account_read_only)

    def test_owner_without_account_is_sent_to_onboarding_not_employee_onboard(
        self,
    ):
        user, _ = self.make_user_profile(
            "owner-flow",
            account=None,
            role=UserProfile.Role.OWNER,
            has_consented=False,
        )
        self.login(user)

        response = self.client.get(reverse("dashboard"))

        self.assertRedirects(
            response, reverse("onboarding"), fetch_redirect_response=False)

    def test_employee_onboard_redirects_owners(self):
        account = self.make_account()
        user, _ = self.make_user_profile(
            "owner-onboard",
            account=account,
            role=UserProfile.Role.OWNER,
        )
        self.login(user)

        response = self.client.get(reverse("employee_onboard"))

        self.assertRedirects(response, reverse("dashboard"))

    def test_employee_onboard_redirects_onboarded_staff(self):
        # Only for finishing the signup; changes go via the profile page.
        account = self.make_account()
        user, profile = self.make_user_profile(
            "staff-onboarded",
            account=account,
            role=UserProfile.Role.STAFF,
            first_name="Anna",
            subdivision="BE",
        )
        self.login(user)

        get_response = self.client.get(reverse("employee_onboard"))
        post_response = self.client.post(
            reverse("employee_onboard"),
            self.employee_payload(subdivision="BY"))

        self.assertRedirects(get_response, reverse("dashboard"))
        self.assertRedirects(post_response, reverse("dashboard"))
        profile.refresh_from_db()
        self.assertEqual(profile.first_name, "Anna")
        self.assertEqual(profile.subdivision, "BE")

    def test_onboarded_staff_cannot_change_profile_on_locked_account(self):
        # employee-onboard stays open on a read-only account so new staff
        # can finish signing up; it must not let anyone else write there.
        account = self.make_account(
            status=Account.Status.LOCKED, locked_at=timezone.now())
        user, profile = self.make_user_profile(
            "staff-locked-onboarded",
            account=account,
            role=UserProfile.Role.STAFF,
            first_name="Anna",
            subdivision="BE",
            work_weekends=False,
        )
        self.login(user)
        history_count = profile.subdivision_history.count()

        response = self.client.post(
            reverse("employee_onboard"),
            self.employee_payload(subdivision="BY", work_weekends="True"))

        self.assertRedirects(
            response, reverse("dashboard"), fetch_redirect_response=False)
        profile.refresh_from_db()
        self.assertEqual(profile.first_name, "Anna")
        self.assertEqual(profile.subdivision, "BE")
        self.assertFalse(profile.work_weekends)
        self.assertEqual(profile.subdivision_history.count(), history_count)


# ======================================================================
# Profile update
# ======================================================================
@FAST_TEST_SETTINGS
class UserProfileUpdateViewTests(ProfilesTestMixin, TestCase):
    def test_profile_update_requires_login(self):
        account = self.make_account()
        _, profile = self.make_user_profile("anon-target", account=account)

        response = self.client.get(reverse("userprofile", args=[profile.pk]))

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(reverse("account_login")))

    def test_profile_update_allows_same_account_active_profile(self):
        account = self.make_account()
        user, profile = self.make_user_profile(
            "profile-owner", account=account)
        self.login(user)

        response = self.client.post(reverse("userprofile", args=[profile.pk]), {   # noqa
            "first_name": "Updated",
            "last_name": "Owner",
            "work_weekends": "True",
            "subdivision": "BE",
        })

        profile.refresh_from_db()
        self.assertRedirects(response, "/dashboard/")
        self.assertEqual(profile.first_name, "Updated")
        self.assertTrue(profile.work_weekends)

    def test_profile_update_records_subdivision_history(self):
        account = self.make_account()
        user, profile = self.make_user_profile(
            "history-owner", account=account, subdivision="BE")
        self.login(user)

        self.client.post(reverse("userprofile", args=[profile.pk]), {
            "first_name": "Test",
            "last_name": "User",
            "work_weekends": "False",
            "subdivision": "BY",
        })

        self.assertTrue(
            SubdivisionHistory.objects.filter(
                user_profile=profile, subdivision="BY").exists()
        )

    def test_profile_update_rejects_invalid_subdivision(self):
        account = self.make_account()
        user, profile = self.make_user_profile(
            "invalid-subdiv-owner", account=account, subdivision="BE")
        self.login(user)

        response = self.client.post(reverse("userprofile", args=[profile.pk]), {   # noqa
            "first_name": "Test",
            "last_name": "User",
            "work_weekends": "False",
            "subdivision": "NOT-A-REGION",
        })

        profile.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(profile.subdivision, "BE")

    def test_profile_update_ignores_fields_outside_the_form(self):
        # Staff must not be able to promote themselves, move to another
        # account or grant themselves leave days by adding POST fields.
        account = self.make_account()
        other_account = self.make_account(name="Other GmbH")
        user, profile = self.make_user_profile(
            "mass-assign-staff",
            account=account,
            role=UserProfile.Role.STAFF,
        )
        self.login(user)

        self.client.post(reverse("userprofile", args=[profile.pk]), {
            "first_name": "Test",
            "last_name": "User",
            "work_weekends": "False",
            "subdivision": "BE",
            "role": UserProfile.Role.OWNER,
            "account": other_account.pk,
            "annual_leave_days": "99",
            "is_active": "False",
        })

        profile.refresh_from_db()
        self.assertEqual(profile.role, UserProfile.Role.STAFF)
        self.assertEqual(profile.account, account)
        self.assertEqual(profile.annual_leave_days, Decimal("0"))
        self.assertTrue(profile.is_active)

    def test_profile_update_blocks_other_account_profile(self):
        account = self.make_account()
        other_account = self.make_account(name="Other GmbH")
        user, _ = self.make_user_profile("profile-owner-2", account=account)
        _, other_profile = self.make_user_profile(
            "other-profile",
            account=other_account,
        )
        self.login(user)

        response = self.client.get(reverse("userprofile", args=[
            other_profile.pk,
        ]))

        self.assertEqual(response.status_code, 404)

    def test_profile_update_blocks_colleague_in_same_account(self):
        account = self.make_account()
        _, owner_profile = self.make_user_profile(
            "colleague-owner", account=account)
        staff_user, _ = self.make_user_profile(
            "colleague-staff",
            account=account,
            role=UserProfile.Role.STAFF,
        )
        self.login(staff_user)

        response = self.client.post(
            reverse("userprofile", args=[owner_profile.pk]),
            {
                "first_name": "Hacked",
                "last_name": "Owner",
                "work_weekends": "False",
                "subdivision": "BE",
            },
        )

        owner_profile.refresh_from_db()
        self.assertEqual(response.status_code, 404)
        self.assertNotEqual(owner_profile.first_name, "Hacked")

    def test_profile_links_to_password_change(self):
        # Also on a read-only account: AccountAccessMiddleware leaves
        # /accounts/ open, so the password can still be changed there.
        for status in (Account.Status.ACTIVE, Account.Status.LOCKED):
            with self.subTest(status=status):
                account = self.make_account(
                    status=status, locked_at=timezone.now()
                    if status == Account.Status.LOCKED else None)
                user, profile = self.make_user_profile(
                    f"password-link-{status}", account=account)
                self.login(user)

                response = self.client.get(
                    reverse("userprofile", args=[profile.pk]))

                self.assertContains(
                    response,
                    f'href="{reverse("account_change_password")}"')
                self.assertEqual(
                    self.client.get(
                        reverse("account_change_password")).status_code,
                    200)


# ======================================================================
# Signup + email verification by code
# ======================================================================
class SignupFlowMixin(ProfilesTestMixin):
    signup_password = "Sonnenblume-Kaffee-2026"

    def post(self, url, data):
        # Outside DEVELOPMENT allauth rejects requests without X-Real-IP.
        return self.client.post(
            url, data, HTTP_X_REAL_IP="203.0.113.7", REMOTE_ADDR="203.0.113.7")

    def sign_up(self, email="new.owner@example.com"):
        return self.post(reverse("account_signup"), {
            "email": email,
            "password1": self.signup_password,
            "password2": self.signup_password,
        })

    def sent_code(self, to="new.owner@example.com"):
        message = [m for m in mail.outbox if m.to == [to]][-1]
        match = re.search(r"^(\d{6})$", message.body, re.MULTILINE)
        self.assertIsNotNone(match, message.body)
        return match.group(1)

    def enter_code(self, code):
        return self.post(
            reverse("account_email_verification_sent"), {"code": code})

    def accept_invite(self, email="new.staff@example.com"):
        self.account = self.make_account(plan=self.make_plan())
        self.invitation = self.make_invitation(
            account=self.account, email=email)
        self.client.get(reverse("accept_invite", args=[self.invitation.token]))

    def message_texts(self, response):
        return [str(m) for m in get_messages(response.wsgi_request)]

    def move_code_clock(self, minutes):
        # As if the first code had been sent this many minutes earlier.
        session = self.client.session
        state = session[EMAIL_VERIFICATION_CODE_SESSION_KEY]
        state["at"] -= minutes * 60
        session[EMAIL_VERIFICATION_CODE_SESSION_KEY] = state
        session.save()

    def resend(self):
        return self.post(reverse("account_email_verification_sent"),
                         {"action": "resend"})


@FAST_TEST_SETTINGS
class SignupEmailVerificationTests(SignupFlowMixin, TestCase):

    def test_signup_emails_a_six_digit_code_without_logging_in(self):
        response = self.sign_up()

        self.assertRedirects(
            response, reverse("account_email_verification_sent"),
            fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.sent_code()

    def test_code_page_uses_site_template_with_resend(self):
        self.sign_up()

        response = self.client.get(reverse("account_email_verification_sent"))

        self.assertTemplateUsed(
            response, "account/confirm_email_verification_code.html")
        self.assertContains(response, "new.owner@example.com")
        self.assertContains(response, 'inputmode="numeric"')
        self.assertContains(response, 'name="action" value="resend"')
        self.assertNotContains(response, 'value="change"')

    def code_page_controls(self, client):
        html = client.get(
            reverse("account_email_verification_sent")).content.decode()
        return {
            "code field": 'name="code"' in html,
            "new code": 'name="action" value="resend"' in html,
            "cancel": 'id="logout-from-stage"' in html,
            "minutes": "Der Code ist noch 15 Minuten gültig." in html,
            "change address": 'value="change"' in html,
        }

    def test_code_page_does_not_reveal_a_registered_address(self):
        # allauth shows a stand-in code page when the address already has
        # an account. Any difference would tell a stranger that it does.
        user, _ = self.make_user_profile("registered-owner")
        EmailAddress.objects.create(
            user=user, email=user.email, verified=True, primary=True)
        stranger = self.client_class(
            HTTP_X_REAL_IP="198.51.100.9", REMOTE_ADDR="198.51.100.9")
        stranger.post(reverse("account_signup"), {
            "email": user.email,
            "password1": self.signup_password,
            "password2": self.signup_password,
        })
        self.sign_up()

        self.assertEqual(
            self.code_page_controls(stranger),
            self.code_page_controls(self.client))
        self.assertEqual(self.code_page_controls(self.client), {
            "code field": True,
            "new code": True,
            "cancel": True,
            "minutes": True,
            "change address": False,
        })

    def test_correct_code_logs_in_and_leads_to_onboarding(self):
        self.sign_up()

        response = self.enter_code(self.sent_code())

        user = User.objects.get(email="new.owner@example.com")
        self.assertEqual(self.client.session["_auth_user_id"], str(user.pk))
        self.assertTrue(EmailAddress.objects.get(user=user).verified)
        self.assertRedirects(
            response, reverse("index"), fetch_redirect_response=False)
        self.assertRedirects(
            self.client.get(reverse("index")), reverse("onboarding"))

    def test_wrong_code_does_not_log_in(self):
        self.sign_up()
        code = self.sent_code()

        response = self.enter_code("000000" if code != "000000" else "111111")

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertFalse(EmailAddress.objects.get(
            email="new.owner@example.com").verified)

    @override_settings(ACCOUNT_RATE_LIMITS=False)
    def test_new_code_replaces_the_old_one(self):
        self.sign_up()
        old_code = self.sent_code()

        self.resend()
        new_code = self.sent_code()

        self.assertEqual(len(mail.outbox), 2)
        if new_code != old_code:
            self.enter_code(old_code)
            self.assertNotIn("_auth_user_id", self.client.session)
        self.enter_code(new_code)
        self.assertIn("_auth_user_id", self.client.session)

    def test_address_cannot_be_changed_on_the_code_page(self):
        # ACCOUNT_EMAIL_VERIFICATION_SUPPORTS_CHANGE is off, see settings
        self.sign_up("new.ownr@example.com")

        self.post(reverse("account_email_verification_sent"), {
            "action": "change",
            "email": "new.owner@example.com",
        })

        self.assertEqual(
            [m.to for m in mail.outbox], [["new.ownr@example.com"]])
        self.assertTrue(User.objects.filter(
            email="new.ownr@example.com").exists())
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_cancel_returns_to_login_and_login_sends_a_new_code(self):
        self.sign_up()
        page = self.client.get(reverse("account_email_verification_sent"))
        self.assertContains(
            page, f'action="{reverse("account_logout")}"')

        response = self.post(reverse("account_logout"), {
            "next": reverse("account_login")})

        self.assertRedirects(
            response, reverse("account_login"),
            fetch_redirect_response=False)
        # The pending signup has ended, so the code page is gone too
        self.assertRedirects(
            self.client.get(reverse("account_email_verification_sent")),
            reverse("account_login"), fetch_redirect_response=False)
        cache.clear()  # one code email per address every 10 seconds
        response = self.post(reverse("account_login"), {
            "login": "new.owner@example.com",
            "password": self.signup_password,
        })
        self.assertRedirects(
            response, reverse("account_email_verification_sent"),
            fetch_redirect_response=False)
        self.enter_code(self.sent_code())
        self.assertIn("_auth_user_id", self.client.session)

    def test_expired_code_leads_to_login_with_explanation(self):
        self.sign_up()
        code = self.sent_code()
        self.move_code_clock(16)

        response = self.enter_code(code)

        self.assertRedirects(
            response, reverse("account_login"),
            fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertEqual(self.message_texts(response), [
            "Der Bestätigungscode ist abgelaufen. Bitte melden Sie sich an, "
            "dann senden wir Ihnen einen neuen Code."])

    def test_login_after_expired_code_sends_a_new_code(self):
        self.sign_up()
        self.move_code_clock(16)
        self.client.get(reverse("account_email_verification_sent"))
        cache.clear()  # one code email per address every 10 seconds

        self.post(reverse("account_login"), {
            "login": "new.owner@example.com",
            "password": self.signup_password,
        })
        self.enter_code(self.sent_code())

        self.assertEqual(len(mail.outbox), 2)
        self.assertIn("_auth_user_id", self.client.session)

    def test_code_page_without_pending_code_leads_to_login_silently(self):
        response = self.client.get(reverse("account_email_verification_sent"))

        self.assertRedirects(
            response, reverse("account_login"),
            fetch_redirect_response=False)
        self.assertEqual(self.message_texts(response), [])

    def test_code_page_after_verification_goes_to_start_page(self):
        # e.g. the browser's back button after entering the code
        self.sign_up()
        self.enter_code(self.sent_code())

        response = self.client.get(reverse("account_email_verification_sent"))

        self.assertRedirects(
            response, reverse("index"), fetch_redirect_response=False)

    def test_english_texts(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en"
        self.sign_up()

        message = mail.outbox[0]
        self.assertIn("Please Confirm Your Email Address", message.subject)
        self.assertIn("Your verification code is below.", message.body)
        self.assertIn("The code is valid for 15 minutes.", message.body)
        page = self.client.get(reverse("account_email_verification_sent"))
        self.assertContains(page, "The code is valid for 15 more minutes.")
        self.assertContains(page, "Request a new code")
        with override_settings(ACCOUNT_RATE_LIMITS=False):
            response = self.resend()
        self.assertEqual(self.message_texts(response), [
            "A new verification code has been sent to "
            "new.owner@example.com."])

    def test_signup_saves_the_signup_language(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en"

        self.sign_up()

        user = User.objects.get(email="new.owner@example.com")
        self.assertEqual(user.userprofile.preferred_language, "en")

    def test_signup_shows_no_code_sent_message(self):
        # The code page itself says where the code was sent.
        response = self.sign_up()

        self.assertEqual(self.message_texts(response), [])

    @override_settings(ACCOUNT_RATE_LIMITS=False)
    def test_new_code_shows_code_sent_message(self):
        self.sign_up()

        response = self.resend()

        self.assertEqual(
            self.message_texts(response),
            ["Ein neuer Bestätigungscode wurde an new.owner@example.com "
             "gesendet."])

    def test_email_says_how_long_the_code_is_valid(self):
        self.sign_up()

        self.assertIn("Der Code ist 15 Minuten gültig.", mail.outbox[0].body)

    def test_code_page_says_how_long_the_code_is_still_valid(self):
        self.sign_up()
        self.move_code_clock(6)

        response = self.client.get(reverse("account_email_verification_sent"))

        self.assertContains(response, "Der Code ist noch 9 Minuten gültig.")

    def test_code_page_last_minute_is_singular(self):
        self.sign_up()
        self.move_code_clock(14.5)

        response = self.client.get(reverse("account_email_verification_sent"))

        self.assertContains(response, "Der Code ist noch 1 Minute gültig.")

    @override_settings(ACCOUNT_RATE_LIMITS=False)
    def test_new_code_has_only_the_rest_of_the_time(self):
        # allauth does not restart the clock for a new code.
        self.sign_up()
        self.move_code_clock(6)

        self.resend()

        self.assertIn("Der Code ist 9 Minuten gültig.", mail.outbox[-1].body)

    @override_settings(ACCOUNT_EMAIL_VERIFICATION_BY_CODE_TIMEOUT=10 * 60)
    def test_validity_follows_the_timeout_setting(self):
        self.sign_up()

        response = self.client.get(reverse("account_email_verification_sent"))

        self.assertIn("Der Code ist 10 Minuten gültig.", mail.outbox[0].body)
        self.assertContains(response, "Der Code ist noch 10 Minuten gültig.")

    def test_signup_page_announces_the_code(self):
        response = self.client.get(reverse("account_signup"))

        self.assertContains(response, "Bestätigungscode")

    def test_unverified_user_gets_a_code_on_login(self):
        # Signed up before the switch to codes, never clicked the link.
        user, _ = self.make_user_profile("old-signup")
        EmailAddress.objects.create(
            user=user, email=user.email, verified=False, primary=True)

        response = self.post(reverse("account_login"), {
            "login": user.email,
            "password": self.password,
        })
        self.assertRedirects(
            response, reverse("account_email_verification_sent"),
            fetch_redirect_response=False)
        self.enter_code(self.sent_code(user.email))

        self.assertEqual(self.client.session["_auth_user_id"], str(user.pk))

    def test_old_confirmation_link_leads_to_login(self):
        response = self.client.get("/accounts/confirm-email/MQ:1vAb:xY-1/")

        self.assertRedirects(
            response, reverse("account_login"), fetch_redirect_response=False)

    def test_invited_employee_signs_up_without_code(self):
        self.accept_invite()

        response = self.sign_up("new.staff@example.com")

        user = User.objects.get(email="new.staff@example.com")
        self.assertEqual(self.client.session["_auth_user_id"], str(user.pk))
        self.assertTrue(EmailAddress.objects.get(user=user).verified)
        self.assertEqual(user.userprofile.account, self.account)
        self.assertEqual(user.userprofile.role, UserProfile.Role.STAFF)
        # Only the owner's "invite accepted" email, no code
        self.assertNotIn(
            ["new.staff@example.com"], [m.to for m in mail.outbox])
        self.assertRedirects(
            response, reverse("index"), fetch_redirect_response=False)
        self.assertRedirects(
            self.client.get(reverse("index")), reverse("employee_onboard"))

    def test_invited_employee_signup_saves_the_signup_language(self):
        self.accept_invite()
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en"

        self.sign_up("new.staff@example.com")

        profile = User.objects.get(email="new.staff@example.com").userprofile
        self.assertEqual(profile.preferred_language, "en")
        self.assertEqual(profile.account, self.account)

    # --- invitee's email field is fixed to the invited address ---------
    def email_input(self, response):
        html = response.content.decode()
        return re.search(r'<input[^>]*name="email"[^>]*>', html).group(0)

    def test_invitee_signup_page_shows_the_invited_address_read_only(self):
        self.accept_invite()

        response = self.client.get(reverse("account_signup"))

        email_input = self.email_input(response)
        self.assertIn('value="new.staff@example.com"', email_input)
        self.assertIn(" disabled", email_input)
        self.assertContains(
            response, "Ihr Arbeitgeber hat Sie mit dieser Adresse eingeladen.")

    def test_owner_signup_page_has_an_editable_email_field(self):
        response = self.client.get(reverse("account_signup"))

        email_input = self.email_input(response)
        self.assertNotIn(" disabled", email_input)
        self.assertNotIn("value=", email_input)
        self.assertNotContains(response, "Ihr Arbeitgeber hat Sie")

    def test_invitee_signs_up_with_password_only(self):
        # Browsers do not send disabled fields
        self.accept_invite()

        self.post(reverse("account_signup"), {
            "password1": self.signup_password,
            "password2": self.signup_password,
        })

        user = User.objects.get(pk=self.client.session["_auth_user_id"])
        self.assertEqual(user.email, "new.staff@example.com")
        self.assertTrue(EmailAddress.objects.get(user=user).verified)
        self.assertEqual(user.userprofile.account, self.account)
        self.assertEqual(user.userprofile.role, UserProfile.Role.STAFF)

    def test_invited_employee_signup_page_does_not_announce_a_code(self):
        self.accept_invite()

        response = self.client.get(reverse("account_signup"))

        self.assertNotContains(response, "Bestätigungscode")

    # --- invitation no longer usable at signup --------------------------
    def assert_invite_error_on_start_page(self, response, error):
        self.assertRedirects(
            response, reverse("index"), fetch_redirect_response=False)
        self.assertEqual(self.message_texts(response), [error])
        self.assertNotIn("invite_token", self.client.session)
        self.assertNotIn("invite_email", self.client.session)
        self.assertFalse(
            User.objects.filter(email="new.staff@example.com").exists())
        self.assertEqual(mail.outbox, [])

    def test_revoked_invitation_at_signup_shows_error_on_start_page(self):
        self.accept_invite()
        self.invitation.status = Invitation.Status.REVOKED
        self.invitation.save()

        response = self.sign_up("new.staff@example.com")

        self.assert_invite_error_on_start_page(
            response, "Diese Einladung wurde widerrufen. Bitte wenden Sie "
            "sich an Ihren Arbeitgeber.")

    def test_expired_invitation_at_signup_shows_error_on_start_page(self):
        self.accept_invite()
        Invitation.objects.filter(pk=self.invitation.pk).update(
            expires_at=timezone.now() - timedelta(minutes=1))

        response = self.sign_up("new.staff@example.com")

        self.assert_invite_error_on_start_page(
            response, "Diese Einladung ist abgelaufen. Bitte wenden Sie "
            "sich an Ihren Arbeitgeber.")

    def test_invitation_without_free_seat_at_signup_shows_error(self):
        self.accept_invite()
        for n in range(self.account.max_seats):
            self.make_user_profile(
                f"seat-taker-{n}", account=self.account,
                role=UserProfile.Role.STAFF)

        response = self.sign_up("new.staff@example.com")

        self.assert_invite_error_on_start_page(
            response, "Für dieses Unternehmen ist derzeit kein "
            "Mitarbeiterplatz frei. Bitte wenden Sie sich an Ihren "
            "Arbeitgeber.")

    def test_invitation_accepted_elsewhere_shows_error_on_start_page(self):
        # e.g. opened on two devices and signed up on the other one
        self.accept_invite()
        self.invitation.status = Invitation.Status.ACCEPTED
        self.invitation.save()

        response = self.sign_up("new.staff@example.com")

        self.assert_invite_error_on_start_page(
            response, "Diese Einladung wurde bereits angenommen.")

    def test_deleted_invitation_at_signup_counts_as_expired(self):
        # Invitations are deleted with their account
        self.accept_invite()
        self.invitation.delete()

        response = self.sign_up("new.staff@example.com")

        self.assert_invite_error_on_start_page(
            response, "Diese Einladung ist abgelaufen. Bitte wenden Sie "
            "sich an Ihren Arbeitgeber.")

    def test_signup_page_with_revoked_invitation_shows_error(self):
        self.accept_invite()
        self.invitation.status = Invitation.Status.REVOKED
        self.invitation.save()

        response = self.client.get(reverse("account_signup"), follow=True)

        self.assertRedirects(response, reverse("index"))
        self.assertContains(response, "Diese Einladung wurde widerrufen.")

    def test_signup_after_invitation_error_is_a_normal_signup(self):
        self.accept_invite()
        self.invitation.status = Invitation.Status.REVOKED
        self.invitation.save()
        self.client.get(reverse("account_signup"))

        response = self.sign_up("new.staff@example.com")

        self.assertRedirects(
            response, reverse("account_email_verification_sent"),
            fetch_redirect_response=False)
        self.sent_code("new.staff@example.com")

    def test_invitee_cannot_sign_up_with_another_address(self):
        # A posted address is ignored, even if the request is altered
        self.accept_invite()

        self.sign_up("private@example.com")

        self.assertFalse(
            User.objects.filter(email="private@example.com").exists())
        user = User.objects.get(pk=self.client.session["_auth_user_id"])
        self.assertEqual(user.email, "new.staff@example.com")
        self.assertEqual(user.userprofile.account, self.account)
        self.assertNotIn(["private@example.com"], [m.to for m in mail.outbox])

    # --- invite link opened while someone is logged in ----------------
    def open_invite_logged_in_as_owner(self):
        self.account = self.make_account(plan=self.make_plan())
        self.invitation = self.make_invitation(
            account=self.account, email="new.staff@example.com")
        self.invite_path = reverse(
            "accept_invite", args=[self.invitation.token])
        self.owner = self.invitation.invited_by.user
        self.login(self.owner)
        return self.client.get(self.invite_path)

    def test_invite_link_while_logged_in_offers_logout_and_return(self):
        # e.g. the owner is logged in on a shared computer
        response = self.open_invite_logged_in_as_owner()

        self.assertTemplateUsed(response, "profiles/invite_logged_in.html")
        self.assertContains(response, self.owner.email)
        self.assertContains(response, f'action="{reverse("account_logout")}"')
        self.assertContains(
            response, f'name="next" value="{self.invite_path}"')
        self.assertContains(response, "Abmelden und Einladung annehmen")
        self.assertNotIn("invite_token", self.client.session)

    def test_logout_from_invite_page_leads_to_read_only_signup(self):
        self.open_invite_logged_in_as_owner()

        response = self.client.post(
            reverse("account_logout"), {"next": self.invite_path},
            follow=True)

        self.assertEqual(response.request["PATH_INFO"],
                         reverse("account_signup"))
        self.assertNotIn("_auth_user_id", self.client.session)
        email_input = self.email_input(response)
        self.assertIn('value="new.staff@example.com"', email_input)
        self.assertIn(" disabled", email_input)

    def test_invalid_invite_link_while_logged_in_shows_why(self):
        self.account = self.make_account(plan=self.make_plan())
        invitation = self.make_invitation(
            account=self.account, email="new.staff@example.com",
            status=Invitation.Status.REVOKED)
        self.login(invitation.invited_by.user)

        response = self.client.get(
            reverse("accept_invite", args=[invitation.token]))

        self.assertTemplateUsed(response, "profiles/invite_invalid.html")
        self.assertContains(response, "Diese Einladung wurde widerrufen.")
        self.assertNotContains(response, "Abmelden und Einladung annehmen")

    # --- invite link opened by an invitee with an unfinished signup -----
    # They signed up on their own (e.g. by mistake) and never set up a
    # business, so the invited address already has a user: signing up
    # again is not possible, they join while logged in instead.
    def unfinished_signup(self, email="new.staff@example.com"):
        return self.make_user_profile(
            "unfinished", email=email, account=None, first_name="",
            last_name="", has_consented=False)

    def invite(self, email="new.staff@example.com"):
        self.account = self.make_account(plan=self.make_plan())
        self.invitation = self.make_invitation(
            account=self.account, email=email)
        self.invite_path = reverse(
            "accept_invite", args=[self.invitation.token])

    def test_invitee_with_unfinished_signup_confirms_and_joins(self):
        user, profile = self.unfinished_signup()
        self.invite(email="New.Staff@example.com")
        self.login(user)

        page = self.client.get(self.invite_path)

        # Opening the link alone changes nothing
        self.assertTemplateUsed(page, "profiles/invite_join.html")
        self.assertContains(page, "<strong>Test GmbH</strong>")
        self.assertContains(page, 'method="post"')
        profile.refresh_from_db()
        self.assertIsNone(profile.account)

        response = self.client.post(self.invite_path)

        self.assertRedirects(response, reverse("employee_onboard"))
        profile.refresh_from_db()
        self.invitation.refresh_from_db()
        self.assertEqual(profile.account, self.account)
        self.assertEqual(profile.role, UserProfile.Role.STAFF)
        self.assertEqual(
            self.invitation.status, Invitation.Status.ACCEPTED)
        self.assertIn("Sie haben die Einladung angenommen.",
                      self.message_texts(response))
        # The owner is told, as after an invited signup
        self.assertEqual(
            mail.outbox[-1].to, [self.invitation.invited_by.user.email])

    def test_invite_for_another_address_still_asks_to_log_out(self):
        user, profile = self.unfinished_signup(email="private@example.com")
        self.invite()
        self.login(user)

        for method in (self.client.get, self.client.post):
            with self.subTest(method=method.__name__):
                response = method(self.invite_path)

                self.assertTemplateUsed(
                    response, "profiles/invite_logged_in.html")
        profile.refresh_from_db()
        self.invitation.refresh_from_db()
        self.assertIsNone(profile.account)
        self.assertEqual(
            self.invitation.status, Invitation.Status.PENDING)

    def test_join_is_refused_when_the_last_seat_went_meanwhile(self):
        user, profile = self.unfinished_signup()
        self.invite()
        self.login(user)
        self.client.get(self.invite_path)
        for i in range(self.account.max_seats):
            self.make_user_profile(
                f"seat-{i}", account=self.account,
                role=UserProfile.Role.STAFF)

        response = self.client.post(self.invite_path)

        self.assertTemplateUsed(response, "profiles/invite_invalid.html")
        self.assertContains(response, "kein Mitarbeiterplatz")
        profile.refresh_from_db()
        self.assertIsNone(profile.account)
        self.assertEqual(profile.role, UserProfile.Role.OWNER)

    def test_join_account_rechecks_the_invitation(self):
        # e.g. a double click: the first request accepted it already
        _, profile = self.unfinished_signup()
        self.invite()
        Invitation.objects.filter(pk=self.invitation.pk).update(
            status=Invitation.Status.ACCEPTED)

        error = join_account(self.invitation, profile)

        self.assertEqual(error, "Diese Einladung wurde bereits angenommen.")
        profile.refresh_from_db()
        self.assertIsNone(profile.account)

    def test_invitee_with_unconfirmed_signup_gets_invitation_after_login(
        self,
    ):
        # Signed up but never entered the code; later the employer
        # invites the same address and the invitee opens the link.
        self.sign_up("new.staff@example.com")
        self.client.logout()
        self.invite()
        self.client.get(self.invite_path)
        # Signing up again only sends "account already exists"
        self.sign_up("new.staff@example.com")
        cache.clear()  # one code email per address every 10 seconds

        self.post(reverse("account_login"), {
            "login": "new.staff@example.com",
            "password": self.signup_password,
        })
        logged_in = self.enter_code(self.sent_code("new.staff@example.com"))
        # The owner onboarding hands over to the invitation
        response = self.client.get(logged_in.url, follow=True)

        self.assertEqual(response.request["PATH_INFO"], self.invite_path)
        self.assertTemplateUsed(response, "profiles/invite_join.html")

        self.client.post(self.invite_path)

        user = User.objects.get(email="new.staff@example.com")
        self.assertEqual(user.userprofile.account, self.account)
        self.assertEqual(user.userprofile.role, UserProfile.Role.STAFF)

    def test_onboarding_hands_over_to_the_invitation_only_once(self):
        user, _ = self.unfinished_signup(email="private@example.com")
        self.invite()
        self.login(user)
        session = self.client.session
        session["invite_token"] = str(self.invitation.token)
        session["invite_email"] = self.invitation.email
        session.save()

        first = self.client.get(reverse("onboarding"))
        second = self.client.get(reverse("onboarding"))

        self.assertRedirects(first, self.invite_path,
                             fetch_redirect_response=False)
        # No loop: the owner onboarding works as usual afterwards
        self.assertEqual(second.status_code, 200)
        self.assertTemplateUsed(second, "profiles/onboarding.html")


@FAST_TEST_SETTINGS
class AllauthGermanTests(SignupFlowMixin, TestCase):
    """
    allauth's German texts say "du"; locale_allauth/de overrides the
    ones this site shows with the formal "Sie".
    """

    def test_every_override_replaces_a_current_allauth_text(self):
        # An allauth update that rewords a source text would otherwise
        # silently bring back its "du" translation.
        overrides = gettext.translation(
            "django", Path(settings.BASE_DIR) / "locale_allauth",
            languages=["de"])._catalog
        allauth_de = gettext.translation(
            "django", Path(allauth.__file__).parent / "locale",
            languages=["de"])._catalog
        msgids = [msgid for msgid in overrides if msgid]
        self.assertTrue(msgids)
        for msgid in msgids:
            with self.subTest(msgid=msgid):
                self.assertIn(msgid, allauth_de)
                with translation.override("de"):
                    self.assertEqual(
                        translation.gettext(msgid), overrides[msgid])

    def test_verification_email_uses_sie(self):
        self.sign_up()

        message = mail.outbox[0]
        self.assertIn(
            "Bitte bestätigen Sie Ihre E-Mail-Adresse", message.subject)
        self.assertIn("Vielen Dank, dass Sie", message.body)

    def test_password_mismatch_error_uses_sie(self):
        response = self.post(reverse("account_signup"), {
            "email": "new.owner@example.com",
            "password1": self.signup_password,
            "password2": self.signup_password + "x",
        })

        self.assertContains(
            response, "Sie müssen zweimal dasselbe Passwort eingeben.")

    def test_too_many_wrong_codes_message_uses_sie(self):
        self.sign_up()
        wrong = "000000" if self.sent_code() != "000000" else "111111"

        for _ in range(2):
            self.enter_code(wrong)
        response = self.enter_code(wrong)

        self.assertRedirects(
            response, reverse("account_login"),
            fetch_redirect_response=False)
        self.assertEqual(self.message_texts(response), [
            "Zu viele fehlgeschlagene Anmeldeversuche. Bitte versuchen Sie "
            "es später erneut."])

    def test_new_code_requested_too_soon_shows_site_429_page(self):
        # allauth allows one code email per address every 10 seconds.
        self.sign_up()

        response = self.resend()

        self.assertEqual(response.status_code, 429)
        self.assertTemplateUsed(response, "429.html")
        self.assertContains(response, "Zu viele Anfragen.", status_code=429)
        self.assertContains(
            response,
            f'href="{reverse("account_email_verification_sent")}"',
            status_code=429)

    def test_confirmed_message_uses_sie(self):
        self.sign_up()

        response = self.enter_code(self.sent_code())

        self.assertIn("Sie haben new.owner@example.com bestätigt.",
                      self.message_texts(response))

    def test_logout_message_uses_sie(self):
        user, _ = self.make_user_profile("leaving-owner")
        self.login(user)

        response = self.post(reverse("account_logout"), {})

        self.assertIn(
            "Sie haben sich abgemeldet.", self.message_texts(response))

    def test_password_reset_email_uses_sie(self):
        user, _ = self.make_user_profile("forgetful-owner")
        EmailAddress.objects.create(
            user=user, email=user.email, verified=True, primary=True)

        self.post(reverse("account_reset_password"), {"email": user.email})

        self.assertIn(
            "Sie erhalten diese E-Mail, weil Sie oder jemand anderes das "
            "Zurücksetzen des Passworts für Ihr Konto angefordert hat.",
            mail.outbox[0].body)

    def test_account_exists_email_uses_sie(self):
        user, _ = self.make_user_profile("existing-owner")
        EmailAddress.objects.create(
            user=user, email=user.email, verified=True, primary=True)

        self.sign_up(user.email)

        self.assertIn(
            "Für diese E-Mail-Adresse gibt es jedoch bereits ein Konto.",
            mail.outbox[0].body)


@FAST_TEST_SETTINGS
class PasswordSetViewTests(SignupFlowMixin, TestCase):
    """
    allauth's set-password page, for a user without a usable password
    (templates/account/password_set.html).
    """

    def setUp(self):
        super().setUp()
        self.user, _ = self.make_user_profile(
            "no-password", account=self.make_account())
        self.user.set_unusable_password()
        self.user.save()
        self.login(self.user)

    def test_form_uses_the_site_layout(self):
        # allauth's own field markup put the help text inside a <p>, which
        # is invalid HTML for a list (see PasswordHelpTextTests).
        response = self.client.get(reverse("account_set_password"))

        self.assertContains(response, 'class="passwordinput form-control')
        self.assertContains(
            response, '<div id="id_password1_helptext" class="form-text">')
        self.assertNotContains(response, '<span class="helptext"')

    def test_sets_the_password(self):
        response = self.post(reverse("account_set_password"), {
            "password1": self.signup_password,
            "password2": self.signup_password,
        })

        self.assertEqual(response.status_code, 302)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(self.signup_password))


@FAST_TEST_SETTINGS
class PasswordChangeRedirectTests(SignupFlowMixin, TestCase):
    """
    After a new password, AccountAdapter.get_password_change_redirect_url
    leads back to Mein Profil, where the password change is linked.
    """

    def test_password_change_returns_to_profile(self):
        user, profile = self.make_user_profile(
            "change-back", account=self.make_account())
        self.login(user)

        response = self.post(reverse("account_change_password"), {
            "oldpassword": self.password,
            "password1": self.signup_password,
            "password2": self.signup_password,
        })

        self.assertRedirects(
            response, reverse("userprofile", args=[profile.pk]))
        self.assertIn(
            "Das Passwort wurde geändert.", self.message_texts(response))
        user.refresh_from_db()
        self.assertTrue(user.check_password(self.signup_password))

    def test_password_set_returns_to_profile(self):
        user, profile = self.make_user_profile(
            "set-back", account=self.make_account())
        user.set_unusable_password()
        user.save()
        self.login(user)

        response = self.post(reverse("account_set_password"), {
            "password1": self.signup_password,
            "password2": self.signup_password,
        })

        self.assertRedirects(
            response, reverse("userprofile", args=[profile.pk]))

    def test_next_parameter_still_wins(self):
        user, _ = self.make_user_profile(
            "change-next", account=self.make_account())
        self.login(user)

        response = self.post(
            reverse("account_change_password") + "?next=/help/", {
                "oldpassword": self.password,
                "password1": self.signup_password,
                "password2": self.signup_password,
            })

        self.assertRedirects(
            response, "/help/", fetch_redirect_response=False)

    def test_without_business_keeps_allauth_default(self):
        # Mein Profil would send this user on to the onboarding
        user, _ = self.make_user_profile("change-no-business", account=None)
        self.login(user)

        response = self.post(reverse("account_change_password"), {
            "oldpassword": self.password,
            "password1": self.signup_password,
            "password2": self.signup_password,
        })

        self.assertRedirects(
            response, reverse("account_change_password"),
            fetch_redirect_response=False)


@FAST_TEST_SETTINGS
class PasswordHelpTextTests(SignupFlowMixin, TestCase):
    """
    The forms with a new password show forms.PASSWORD_HELP_TEXT instead
    of allauth's list of the help texts of every password validator.
    """

    help_texts = {
        "de": "Mindestens 8 Zeichen, nicht nur Ziffern. Bitte kein "
              "gängiges Passwort und nichts, was Ihrem Namen oder Ihrer "
              "E-Mail-Adresse ähnelt.",
        "en": "At least 8 characters, not only numbers. Please avoid "
              "common passwords and anything similar to your name or "
              "email address.",
    }

    def test_validators_are_the_ones_the_help_text_describes(self):
        # A change here needs a new PASSWORD_HELP_TEXT
        validators = password_validation.get_default_password_validators()

        self.assertEqual(
            [type(v).__name__ for v in validators],
            ["UserAttributeSimilarityValidator", "MinimumLengthValidator",
             "CommonPasswordValidator", "NumericPasswordValidator"])
        self.assertEqual(validators[1].min_length, 8)

    def test_each_password_form_shows_the_short_help_text(self):
        account = self.make_account()
        user, _ = self.make_user_profile("help-owner", account=account)
        no_password, _ = self.make_user_profile(
            "help-no-password", account=account)
        no_password.set_unusable_password()
        no_password.save()
        # Never logged in: a login would change the token's last_login
        forgetful, _ = self.make_user_profile(
            "help-forgetful", account=account)
        reset_path = reverse("account_reset_password_from_key", kwargs={
            "uidb36": user_pk_to_url_str(forgetful),
            "key": default_token_generator.make_token(forgetful),
        })
        pages = [
            # (path, logged-in user)
            (reverse("account_signup"), None),
            (reset_path, None),
            (reverse("account_change_password"), user),
            (reverse("account_set_password"), no_password),
        ]

        for language, help_text in self.help_texts.items():
            with translation.override(language):
                validator_texts = (
                    password_validation.password_validators_help_texts())
            for path, login_as in pages:
                # logout() also clears the language cookie
                self.client.logout()
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                if login_as:
                    self.login(login_as)
                with self.subTest(language=language, path=path):
                    # The reset link redirects to its form
                    response = self.client.get(path, follow=True)

                    self.assertIn("password1", response.context["form"].fields)
                    self.assertContains(response, help_text)
                    for text in validator_texts:
                        self.assertNotContains(response, text)

    def test_validators_still_check_the_new_password(self):
        user, _ = self.make_user_profile(
            "help-short", account=self.make_account())
        self.login(user)

        response = self.post(reverse("account_change_password"), {
            "oldpassword": self.password,
            "password1": "12345678",
            "password2": "12345678",
        })

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["form"].errors["password1"])
        user.refresh_from_db()
        self.assertTrue(user.check_password(self.password))


@FAST_TEST_SETTINGS
class AccountPageTitleTests(SignupFlowMixin, TestCase):
    """
    The pages in templates/account fill base.html's title block. They
    used allauth's head_title block, which base.html does not have, so
    every one of them showed the site's default title.
    """

    def title(self, response):
        return re.search(
            r"<title>(.*?)</title>", response.content.decode(), re.S,
        ).group(1).strip()

    def test_each_account_page_has_its_own_title(self):
        account = self.make_account()
        user, _ = self.make_user_profile("title-owner", account=account)
        no_password, _ = self.make_user_profile(
            "title-no-password", account=account)
        no_password.set_unusable_password()
        no_password.save()
        pages = [
            # (path, logged-in user, German title, English title)
            (reverse("account_login"), None,
             "Anmelden: Zeiterfassung und Urlaub",
             "Sign in: time tracking and leave"),
            (reverse("account_signup"), None,
             "Registrieren: neues Konto erstellen",
             "Sign up: create a new account"),
            (reverse("account_reset_password"), None,
             "Passwort zurücksetzen", "Password Reset"),
            (reverse("account_reset_password_done"), None,
             "Passwort zurücksetzen", "Password Reset"),
            (reverse("account_reset_password_from_key",
                     kwargs={"uidb36": "1", "key": "bad-key"}), None,
             "Ungültiges Token", "Bad Token"),
            (reverse("account_reset_password_from_key_done"), None,
             "Passwort ändern", "Change Password"),
            (reverse("account_inactive"), None,
             "Konto inaktiv", "Account inactive"),
            (reverse("account_logout"), user, "Abmelden", "Sign Out"),
            (reverse("account_set_password"), no_password,
             "Passwort festlegen", "Set Password"),
        ]

        for language in ("de", "en"):
            for path, login_as, de_title, en_title in pages:
                # logout() also clears the language cookie
                self.client.logout()
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                if login_as:
                    self.login(login_as)
                expected = de_title if language == "de" else en_title
                with self.subTest(language=language, path=path):
                    response = self.client.get(path)
                    self.assertEqual(
                        self.title(response), f"{expected} - Tagesmappe")

    def test_code_page_has_its_own_title(self):
        for language, expected in (
            ("de", "E-Mail-Adresse bestätigen"),
            ("en", "Confirm Email Address"),
        ):
            self.client.logout()
            self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
            self.sign_up(email=f"title-{language}@example.com")
            with self.subTest(language=language):
                response = self.client.get(
                    reverse("account_email_verification_sent"))
                self.assertEqual(
                    self.title(response), f"{expected} - Tagesmappe")


@FAST_TEST_SETTINGS
class AllauthLayoutTests(ProfilesTestMixin, TestCase):
    """
    templates/allauth/layouts/base.html, the page shell of allauth's own
    pages that the site does not override (e.g. /accounts/email/).
    """

    def test_declares_the_page_language(self):
        user, _ = self.make_user_profile(
            "layout-owner", account=self.make_account())

        for language in ("de", "en"):
            # logout() also clears the language cookie
            self.client.logout()
            self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
            self.login(user)
            with self.subTest(language=language):
                response = self.client.get(reverse("account_email"))
                self.assertTemplateUsed(
                    response, "allauth/layouts/base.html")
                self.assertContains(response, f'<html lang="{language}">')

    def test_pages_use_the_site_layout(self):
        user, _ = self.make_user_profile(
            "layout-pages", account=self.make_account())
        self.login(user)

        for path in (
            reverse("account_email"),
            reverse("account_change_password"),
            reverse("account_reauthenticate"),
        ):
            with self.subTest(path=path):
                response = self.client.get(path)
                # The site's navbar, a title like the other pages and
                # the content in the column of the site's account pages
                self.assertTemplateUsed(response, "base.html")
                self.assertContains(response, 'id="navbar-menu"')
                # allauth's head_title blocks span lines; browsers
                # collapse the whitespace
                title = re.search(
                    r"<title>(.*?)</title>", response.content.decode(), re.S,
                ).group(1)
                self.assertRegex(
                    " ".join(title.split()), r"^\S.* - Tagesmappe$")
                self.assertContains(
                    response, '<div class="container allauth">')

    def test_elements_use_the_site_styles(self):
        # templates/allauth/elements: the email page uses most of them
        user, _ = self.make_user_profile(
            "layout-elements", account=self.make_account())
        EmailAddress.objects.create(
            user=user, email=user.email, verified=True, primary=True)
        EmailAddress.objects.create(
            user=user, email="second@example.com", verified=False)
        self.login(user)

        response = self.client.get(reverse("account_email"))

        for html in (
            '<h1 class="h2 mb-4">',
            'class="form-check-input"',
            'class="badge ms-1 text-bg-success"',
            'class="badge ms-1 text-bg-warning"',
            'class="button button-primary"',
            'class="button button-cancel"',
            'class="button btn btn-outline-danger"',
        ):
            with self.subTest(html=html):
                self.assertContains(response, html)
        # The add-address form goes through crispy forms
        self.assertRegex(
            response.content.decode(),
            r'<input[^>]*class="[^"]*form-control[^"]*"[^>]*id="id_email"')


# ======================================================================
# Invitations + seat management
# ======================================================================
@FAST_TEST_SETTINGS
class InviteAndSeatManagementViewTests(ProfilesTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.plan = self.make_plan(max_seats=2)
        self.account = self.make_account(plan=self.plan)
        self.owner_user, self.owner_profile = self.make_user_profile(
            "seat-owner",
            account=self.account,
            role=UserProfile.Role.OWNER,
        )
        self.staff_user, self.staff_profile = self.make_user_profile(
            "seat-staff",
            email="staff@example.com",
            account=self.account,
            role=UserProfile.Role.STAFF,
        )

    # --- accept_invite -------------------------------------------------
    def test_accept_invite_stores_session_and_redirects_to_signup(self):
        invitation = self.make_invitation(
            account=self.account,
            invited_by=self.owner_profile,
            email="accepted@example.com",
        )

        response = self.client.get(reverse("accept_invite", args=[
            invitation.token,
        ]))

        self.assertEqual(response.status_code, 302)
        # No ?email=: the signup form takes the address from the session
        self.assertEqual(response.url, reverse("account_signup"))
        self.assertEqual(
            self.client.session["invite_token"],
            str(invitation.token),
        )
        self.assertEqual(
            self.client.session["invite_email"],
            "accepted@example.com",
        )

    def test_accept_invite_prefills_an_email_containing_a_plus(self):
        # A "+" once got lost when the address was passed in the URL.
        invitation = self.make_invitation(
            account=self.account,
            invited_by=self.owner_profile,
            email="anna+work@example.com",
        )

        response = self.client.get(
            reverse("accept_invite", args=[invitation.token]), follow=True)

        self.assertEqual(
            response.context["form"].initial.get("email"),
            "anna+work@example.com",
        )

    def test_accept_invite_renders_invalid_when_no_seat_is_free(self):
        # max_seats=2 and both are taken by active staff
        self.make_user_profile(
            "second-staff",
            account=self.account,
            role=UserProfile.Role.STAFF,
        )
        invitation = self.make_invitation(
            account=self.account,
            invited_by=self.owner_profile,
            email="no-seat@example.com",
        )

        response = self.client.get(
            reverse("accept_invite", args=[invitation.token]))

        invitation.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "profiles/invite_invalid.html")
        self.assertContains(response, "kein Mitarbeiterplatz frei")
        self.assertNotIn("invite_token", self.client.session)
        # Stays pending, so the link works once a seat is free again
        self.assertEqual(invitation.status, Invitation.Status.PENDING)

    def test_accept_invite_is_not_blocked_by_other_open_invitations(self):
        # 1 staff of 2 seats; open invitations reserve seats when
        # inviting, but whoever accepts first gets the free seat.
        invitation = self.make_invitation(
            account=self.account,
            invited_by=self.owner_profile,
            email="first-come@example.com",
        )
        self.make_invitation(
            account=self.account,
            invited_by=self.owner_profile,
            email="other-open@example.com",
        )

        response = self.client.get(
            reverse("accept_invite", args=[invitation.token]))

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            self.client.session["invite_token"], str(invitation.token))

    def test_accept_invite_renders_invalid_for_expired_invite(self):
        invitation = self.make_invitation(
            account=self.account,
            invited_by=self.owner_profile,
            email="expired-invite@example.com",
            expires_at=timezone.now() - timedelta(days=1),
        )

        response = self.client.get(reverse("accept_invite", args=[
            invitation.token,
        ]))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "profiles/invite_invalid.html")

    def test_accept_invite_renders_invalid_for_revoked_and_accepted_invites(
        self,
    ):
        for status in (
            Invitation.Status.REVOKED,
            Invitation.Status.ACCEPTED,
        ):
            with self.subTest(status=status):
                invitation = self.make_invitation(
                    account=self.account,
                    invited_by=self.owner_profile,
                    email=f"{status}@example.com",
                    status=status,
                )

                response = self.client.get(reverse("accept_invite", args=[
                    invitation.token,
                ]))

                self.assertEqual(response.status_code, 200)
                self.assertTemplateUsed(
                    response, "profiles/invite_invalid.html")
                self.assertIn("error", response.context)
                self.assertNotIn("invite_token", self.client.session)

    def test_accept_invite_returns_404_for_unknown_token(self):
        response = self.client.get(reverse("accept_invite", args=[
            uuid.uuid4(),
        ]))

        self.assertEqual(response.status_code, 404)

    def test_authenticated_user_cannot_accept_invite(self):
        invitation = self.make_invitation(
            account=self.account,
            invited_by=self.owner_profile,
            email="auth@example.com",
        )
        self.login(self.owner_user)

        response = self.client.get(reverse("accept_invite", args=[
            invitation.token,
        ]))

        # They are asked to log out first; nothing is stored until then
        self.assertTemplateUsed(response, "profiles/invite_logged_in.html")
        self.assertNotIn("invite_token", self.client.session)
        self.assertNotIn("invite_email", self.client.session)

    # --- seat_management: access + listing -----------------------------
    def test_seat_management_requires_login(self):
        response = self.client.get(reverse("seat_management"))

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(reverse("account_login")))

    def test_seat_management_lists_staff_former_staff_and_pending_invites(self):  # noqa
        former_user, former_profile = self.make_user_profile(
            "former-staff",
            email="former@example.com",
            account=self.account,
            role=UserProfile.Role.STAFF,
            is_active=False,
        )
        former_user.is_active = False
        former_user.save()
        pending = self.make_invitation(
            account=self.account,
            invited_by=self.owner_profile,
            email="pending@example.com",
        )
        self.login(self.owner_user)

        response = self.client.get(reverse("seat_management"))

        self.assertEqual(response.status_code, 200)
        self.assertIn(self.staff_profile, response.context["staff"])
        self.assertIn(former_profile, response.context["former_staff"])
        self.assertIn(pending, response.context["pending_invites"])
        # 1 active staff + 1 open invitation; the former staff is free
        self.assertEqual(response.context["staff_count"], 1)
        self.assertEqual(response.context["seats_used"], 2)
        self.assertFalse(response.context["seats_available"])

    def test_seat_management_lists_and_counts_admins_as_employees(self):
        _, admin_profile = self.make_user_profile(
            "seat-admin",
            email="admin@example.com",
            account=self.account,
            role=UserProfile.Role.ADMIN,
        )
        self.login(self.owner_user)

        response = self.client.get(reverse("seat_management"))

        self.assertIn(admin_profile, response.context["staff"])
        # max_seats=2: staff + admin fill the plan, the owner is extra
        self.assertEqual(response.context["staff_count"], 2)
        self.assertFalse(response.context["seats_available"])

    def test_staff_is_redirected_from_seat_management(self):
        self.login(self.staff_user)

        response = self.client.get(reverse("seat_management"))

        self.assertRedirects(response, reverse("dashboard"))

    def test_seat_management_uses_trial_seat_limit_without_plan(self):
        trial_account = self.make_account(
            name="Trial GmbH",
            status=Account.Status.TRIAL,
            trial_end_date=timezone.now() + timedelta(days=5),
        )
        trial_user, _ = self.make_user_profile(
            "trial-owner", account=trial_account)
        self.login(trial_user)

        response = self.client.get(reverse("seat_management"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context["max_seats"], settings.TRIAL_MAX_SEATS)

    # --- seat_management: inviting -------------------------------------
    def test_owner_can_invite_new_staff_when_seat_available(self):
        self.plan.max_seats = 3
        self.plan.save()
        self.login(self.owner_user)

        response = self.client.post(reverse("seat_management"), {
            "email": " New.Staff@Example.com ",
        })

        self.assertRedirects(response, reverse("seat_management"))
        invitation = Invitation.objects.get(email="new.staff@example.com")
        self.assertEqual(invitation.account, self.account)
        self.assertEqual(invitation.invited_by, self.owner_profile)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["new.staff@example.com"])

    def test_invite_email_contains_accept_link_and_business_name(self):
        self.login(self.owner_user)

        self.client.post(reverse("seat_management"), {
            "email": "linked@example.com",
        })

        invitation = Invitation.objects.get(email="linked@example.com")
        accept_url = "http://testserver" + reverse(
            "accept_invite", args=[invitation.token])
        message = mail.outbox[0]
        html, mimetype = message.alternatives[0]
        self.assertIn(accept_url, message.body)
        self.assertIn("Test GmbH", message.body)
        self.assertEqual(mimetype, "text/html")
        self.assertIn(accept_url, html)

    def test_plain_text_invite_email_is_not_html_escaped(self):
        BusinessDetails.objects.filter(account=self.account).update(
            name="Müller & Söhne")
        self.owner_profile.first_name = "D'Angelo"
        self.owner_profile.last_name = "O'Brien"
        self.owner_profile.save()
        self.login(self.owner_user)

        self.client.post(reverse("seat_management"), {
            "email": "escaped@example.com",
        })

        message = mail.outbox[0]
        self.assertEqual(
            message.subject, "Einladung zu Tagesmappe - Müller & Söhne")
        self.assertIn(
            "D'Angelo O'Brien hat Sie eingeladen, Tagesmappe für "
            "Müller & Söhne zu nutzen.", message.body)
        # The HTML version is still escaped
        self.assertIn("Müller &amp; Söhne", message.alternatives[0][0])

    def test_seat_management_post_is_rate_limited(self):
        # 20 POSTs per hour per user, the 21st is refused.
        self.login(self.owner_user)

        for _ in range(20):
            response = self.client.post(
                reverse("seat_management"), {"email": ""})
            self.assertEqual(response.status_code, 302)
        response = self.client.post(
            reverse("seat_management"), {"email": ""})

        self.assertEqual(response.status_code, 403)

    def test_owner_cannot_invite_with_empty_or_invalid_email(self):
        self.plan.max_seats = 3
        self.plan.save()
        self.login(self.owner_user)

        for email in ("", "   ", "not-an-email"):
            with self.subTest(email=email):
                response = self.client.post(
                    reverse("seat_management"), {"email": email})

                self.assertRedirects(
                    response,
                    reverse("seat_management"),
                    fetch_redirect_response=False,
                )
                self.assertIn(
                    django_messages.ERROR, self.message_levels(response))

        self.assertEqual(Invitation.objects.count(), 0)
        self.assertEqual(len(mail.outbox), 0)

    def test_owner_cannot_invite_duplicate_active_staff_email(self):
        self.plan.max_seats = 3
        self.plan.save()
        self.login(self.owner_user)

        response = self.client.post(reverse("seat_management"), {
            "email": "STAFF@example.com",
        })

        self.assertRedirects(response, reverse("seat_management"))
        self.assertFalse(
            Invitation.objects.filter(
                email__iexact="staff@example.com").exists()
        )

    def test_owner_cannot_invite_when_no_seats_available(self):
        self.plan.max_seats = 1
        self.plan.save()
        self.login(self.owner_user)

        response = self.client.post(reverse("seat_management"), {
            "email": "blocked@example.com",
        })

        self.assertRedirects(response, reverse("seat_management"))
        self.assertFalse(
            Invitation.objects.filter(email="blocked@example.com").exists()
        )

    def test_owner_cannot_invite_email_belonging_to_another_account(self):
        self.plan.max_seats = 3
        self.plan.save()
        other_account = self.make_account(name="Other GmbH")
        self.make_user_profile(
            "other-owner",
            email="taken@example.com",
            account=other_account,
        )
        self.login(self.owner_user)

        response = self.client.post(reverse("seat_management"), {
            "email": "taken@example.com",
        })

        self.assertRedirects(response, reverse("seat_management"))
        self.assertFalse(
            Invitation.objects.filter(email="taken@example.com").exists())
        self.assertEqual(len(mail.outbox), 0)

    def test_open_invitation_takes_a_seat(self):
        # max_seats=2: one staff member plus one open invitation is full
        self.make_invitation(
            account=self.account,
            invited_by=self.owner_profile,
            email="first@example.com",
        )
        self.login(self.owner_user)

        response = self.client.post(reverse("seat_management"), {
            "email": "second@example.com",
        })

        self.assertRedirects(response, reverse("seat_management"))
        self.assertFalse(
            Invitation.objects.filter(email="second@example.com").exists())
        self.assertEqual(len(mail.outbox), 0)
        self.assertIn(django_messages.ERROR, self.message_levels(response))

    def test_expired_or_revoked_invitations_do_not_take_a_seat(self):
        self.make_invitation(
            account=self.account,
            invited_by=self.owner_profile,
            email="expired@example.com",
            expires_at=timezone.now() - timedelta(days=1),
        )
        self.make_invitation(
            account=self.account,
            invited_by=self.owner_profile,
            email="revoked@example.com",
            status=Invitation.Status.REVOKED,
        )
        self.login(self.owner_user)

        response = self.client.post(reverse("seat_management"), {
            "email": "new@example.com",
        })

        self.assertRedirects(response, reverse("seat_management"))
        self.assertTrue(
            Invitation.objects.filter(email="new@example.com").exists())

    def test_seat_header_counts_open_invitations(self):
        self.make_invitation(
            account=self.account,
            invited_by=self.owner_profile,
            email="header@example.com",
        )
        self.login(self.owner_user)

        response = self.client.get(reverse("seat_management"))

        self.assertContains(response, "2 / 2 Plätze belegt")

    def test_reinviting_an_open_invitation_warns_even_when_seats_are_full(
        self,
    ):
        self.make_invitation(
            account=self.account,
            invited_by=self.owner_profile,
            email="twice-full@example.com",
        )
        self.login(self.owner_user)

        response = self.client.post(reverse("seat_management"), {
            "email": "twice-full@example.com",
        })

        self.assertEqual(
            self.message_levels(response), [django_messages.WARNING])
        self.assertEqual(Invitation.objects.filter(
            email="twice-full@example.com").count(), 1)

    def test_owner_cannot_send_second_pending_invite_to_same_email(self):
        self.plan.max_seats = 3
        self.plan.save()
        self.make_invitation(
            account=self.account,
            invited_by=self.owner_profile,
            email="twice@example.com",
        )
        self.login(self.owner_user)

        response = self.client.post(reverse("seat_management"), {
            "email": "twice@example.com",
        })

        self.assertRedirects(response, reverse("seat_management"))
        self.assertEqual(
            Invitation.objects.filter(email="twice@example.com").count(), 1)
        self.assertEqual(len(mail.outbox), 0)
        self.assertIn(django_messages.WARNING, self.message_levels(response))

    def test_owner_can_invite_again_after_the_invitation_expired(self):
        # Expired invitations keep status PENDING; they must not block a
        # new invitation to the same address.
        self.plan.max_seats = 3
        self.plan.save()
        expired = self.make_invitation(
            account=self.account,
            invited_by=self.owner_profile,
            email="late@example.com",
            expires_at=timezone.now() - timedelta(days=1),
        )
        self.login(self.owner_user)

        response = self.client.post(reverse("seat_management"), {
            "email": "late@example.com",
        })

        self.assertRedirects(response, reverse("seat_management"))
        invitation = Invitation.objects.exclude(pk=expired.pk).get(
            email="late@example.com")
        self.assertTrue(invitation.is_valid())
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(django_messages.SUCCESS, self.message_levels(response))

    @patch("profiles.views.EmailMultiAlternatives")
    def test_invitation_is_deleted_when_email_fails_to_send(self, email_class):
        email_class.return_value.send.side_effect = Exception("Brevo down")
        self.plan.max_seats = 3
        self.plan.save()
        self.login(self.owner_user)

        with self.assertLogs("profiles.views", level="ERROR"):
            response = self.client.post(reverse("seat_management"), {
                "email": "unsent@example.com",
            })

        self.assertRedirects(response, reverse("seat_management"))
        self.assertFalse(
            Invitation.objects.filter(email="unsent@example.com").exists())
        self.assertIn(django_messages.ERROR, self.message_levels(response))

    @patch("profiles.views.ResetPasswordForm")
    def test_inviting_removed_employee_reactivates_existing_profile(
        self,
        reset_form_class,
    ):
        self.plan.max_seats = 3
        self.plan.save()
        removed_user, removed_profile = self.make_user_profile(
            "removed-staff",
            email="removed@example.com",
            account=self.account,
            role=UserProfile.Role.STAFF,
            has_consented=True,
            is_active=False,
        )
        reset_form = Mock()
        reset_form.is_valid.return_value = True
        reset_form_class.return_value = reset_form
        self.login(self.owner_user)

        response = self.client.post(reverse("seat_management"), {
            "email": "removed@example.com",
        })

        removed_user.refresh_from_db()
        removed_profile.refresh_from_db()
        self.assertRedirects(response, reverse("seat_management"))
        self.assertTrue(removed_user.is_active)
        self.assertTrue(removed_profile.is_active)
        reset_form.save.assert_called_once()
        self.assertFalse(
            Invitation.objects.filter(email="removed@example.com").exists())

    @patch("profiles.views.ResetPasswordForm")
    def test_reactivation_still_succeeds_when_reset_email_fails(
        self,
        reset_form_class,
    ):
        self.plan.max_seats = 3
        self.plan.save()
        removed_user, removed_profile = self.make_user_profile(
            "removed-staff-2",
            email="removed2@example.com",
            account=self.account,
            role=UserProfile.Role.STAFF,
            is_active=False,
        )
        reset_form = Mock()
        reset_form.is_valid.return_value = True
        reset_form.save.side_effect = Exception("mail failure")
        reset_form_class.return_value = reset_form
        self.login(self.owner_user)

        with self.assertLogs("profiles.views", level="ERROR"):
            response = self.client.post(reverse("seat_management"), {
                "email": "removed2@example.com",
            })

        removed_user.refresh_from_db()
        removed_profile.refresh_from_db()
        self.assertRedirects(response, reverse("seat_management"))
        self.assertTrue(removed_user.is_active)
        self.assertTrue(removed_profile.is_active)
        self.assertIn(django_messages.WARNING, self.message_levels(response))

    @patch("profiles.views.ResetPasswordForm")
    def test_reactivation_warns_when_reset_form_is_invalid(
        self,
        reset_form_class,
    ):
        reset_form_class.return_value.is_valid.return_value = False
        removed_user, _ = self.make_user_profile(
            "removed-staff-3",
            email="removed3@example.com",
            account=self.account,
            role=UserProfile.Role.STAFF,
            is_active=False,
        )
        self.login(self.owner_user)

        with self.assertLogs("profiles.views", level="ERROR"):
            response = self.client.post(reverse("seat_management"), {
                "email": "removed3@example.com",
            })

        removed_user.refresh_from_db()
        self.assertTrue(removed_user.is_active)
        reset_form_class.return_value.save.assert_not_called()
        self.assertIn(django_messages.WARNING, self.message_levels(response))

    @patch("profiles.views.ResetPasswordForm")
    def test_removed_employee_is_not_reactivated_without_a_free_seat(
        self,
        reset_form_class,
    ):
        self.plan.max_seats = 1
        self.plan.save()
        removed_user, removed_profile = self.make_user_profile(
            "removed-no-seat",
            email="removed-no-seat@example.com",
            account=self.account,
            role=UserProfile.Role.STAFF,
            is_active=False,
        )
        self.login(self.owner_user)

        response = self.client.post(reverse("seat_management"), {
            "email": "removed-no-seat@example.com",
        })

        removed_user.refresh_from_db()
        removed_profile.refresh_from_db()
        self.assertRedirects(response, reverse("seat_management"))
        self.assertFalse(removed_user.is_active)
        self.assertFalse(removed_profile.is_active)
        reset_form_class.assert_not_called()
        self.assertIn(django_messages.ERROR, self.message_levels(response))

    # --- revoke_invite -------------------------------------------------
    def test_owner_can_revoke_pending_invite(self):
        invitation = self.make_invitation(
            account=self.account,
            invited_by=self.owner_profile,
            email="revoke@example.com",
        )
        self.login(self.owner_user)

        response = self.client.post(reverse("revoke_invite", args=[
            invitation.token,
        ]))

        invitation.refresh_from_db()
        self.assertRedirects(response, reverse("seat_management"))
        self.assertEqual(invitation.status, Invitation.Status.REVOKED)

    def test_revoke_invite_requires_post(self):
        invitation = self.make_invitation(
            account=self.account,
            invited_by=self.owner_profile,
            email="get-revoke@example.com",
        )
        self.login(self.owner_user)

        response = self.client.get(reverse("revoke_invite", args=[
            invitation.token,
        ]))

        invitation.refresh_from_db()
        self.assertRedirects(response, reverse("seat_management"))
        self.assertEqual(invitation.status, Invitation.Status.PENDING)

    def test_owner_cannot_revoke_already_accepted_invite(self):
        invitation = self.make_invitation(
            account=self.account,
            invited_by=self.owner_profile,
            email="accepted-revoke@example.com",
            status=Invitation.Status.ACCEPTED,
        )
        self.login(self.owner_user)

        response = self.client.post(reverse("revoke_invite", args=[
            invitation.token,
        ]))

        invitation.refresh_from_db()
        self.assertRedirects(response, reverse("seat_management"))
        self.assertEqual(invitation.status, Invitation.Status.ACCEPTED)
        self.assertIn(django_messages.WARNING, self.message_levels(response))

    def test_owner_cannot_revoke_other_account_invite(self):
        other_account = self.make_account(name="Other Account")
        invitation = self.make_invitation(
            account=other_account,
            email="other-invite@example.com",
        )
        self.login(self.owner_user)

        response = self.client.post(reverse("revoke_invite", args=[
            invitation.token,
        ]))

        self.assertEqual(response.status_code, 404)

    # --- remove_employee -----------------------------------------------
    def test_remove_employee_deactivates_user_and_denies_pending_leave(self):
        pending_leave = Leave.objects.create(
            user_profile=self.staff_profile,
            category=Leave.Category.ANNUAL,
            date_start=timezone.localdate() + timedelta(days=7),
            date_end=timezone.localdate() + timedelta(days=7),
            status=Leave.Status.PENDING,
        )
        approved_leave = Leave.objects.create(
            user_profile=self.staff_profile,
            category=Leave.Category.ANNUAL,
            date_start=timezone.localdate() + timedelta(days=10),
            date_end=timezone.localdate() + timedelta(days=10),
            status=Leave.Status.APPROVED,
        )
        self.login(self.owner_user)

        response = self.client.post(reverse("remove_employee", args=[
            self.staff_profile.pk,
        ]))

        self.staff_user.refresh_from_db()
        self.staff_profile.refresh_from_db()
        pending_leave.refresh_from_db()
        approved_leave.refresh_from_db()
        self.assertRedirects(response, reverse("seat_management"))
        self.assertFalse(self.staff_user.is_active)
        self.assertFalse(self.staff_profile.is_active)
        self.assertEqual(pending_leave.status, Leave.Status.DENIED)
        self.assertEqual(pending_leave.approved_by, self.owner_profile)
        self.assertEqual(approved_leave.status, Leave.Status.APPROVED)

    def test_remove_employee_requires_post(self):
        self.login(self.owner_user)

        response = self.client.get(reverse("remove_employee", args=[
            self.staff_profile.pk,
        ]))

        self.assertRedirects(response, reverse("seat_management"))
        self.staff_profile.refresh_from_db()
        self.assertTrue(self.staff_profile.is_active)

    def test_remove_employee_from_other_account_returns_404(self):
        other_account = self.make_account(name="Other GmbH")
        other_user, other_profile = self.make_user_profile(
            "other-staff",
            account=other_account,
            role=UserProfile.Role.STAFF,
        )
        self.login(self.owner_user)

        response = self.client.post(reverse("remove_employee", args=[
            other_profile.pk,
        ]))

        other_user.refresh_from_db()
        self.assertEqual(response.status_code, 404)
        self.assertTrue(other_user.is_active)

    def test_owner_cannot_remove_an_owner_profile(self):
        self.login(self.owner_user)

        response = self.client.post(reverse("remove_employee", args=[
            self.owner_profile.pk,
        ]))

        self.owner_user.refresh_from_db()
        self.assertEqual(response.status_code, 404)
        self.assertTrue(self.owner_user.is_active)

    def test_remove_employee_warns_when_already_removed(self):
        self.staff_profile.is_active = False
        self.staff_profile.save()
        self.login(self.owner_user)

        response = self.client.post(reverse("remove_employee", args=[
            self.staff_profile.pk,
        ]))

        self.assertRedirects(response, reverse("seat_management"))
        self.assertIn(django_messages.WARNING, self.message_levels(response))

    def test_staff_cannot_remove_employees(self):
        self.login(self.staff_user)

        response = self.client.post(reverse("remove_employee", args=[
            self.staff_profile.pk,
        ]))

        self.staff_profile.refresh_from_db()
        self.assertRedirects(response, reverse("dashboard"))
        self.assertTrue(self.staff_profile.is_active)


# ======================================================================
# Account settings
# ======================================================================
# ======================================================================
# Admin role: promote, demote, remove
# ======================================================================
@FAST_TEST_SETTINGS
class AdminPromotionTests(ProfilesTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.plan = self.make_plan(
            plan_key="premium", max_seats=10, max_admins=2, price="69.00")
        self.account = self.make_account(plan=self.plan)
        self.owner_user, self.owner_profile = self.make_user_profile(
            "promo-owner", account=self.account, role=UserProfile.Role.OWNER)
        self.staff = [
            self.make_user_profile(
                f"promo-staff-{i}", account=self.account,
                role=UserProfile.Role.STAFF)[1]
            for i in range(3)
        ]
        self.login(self.owner_user)

    def promote(self, profile, confirm=True, **extra):
        data = {"confirm_health_data": "1"} if confirm else {}
        return self.client.post(
            reverse("promote_admin", args=[profile.pk]), data, **extra)

    def role_of(self, profile):
        profile.refresh_from_db()
        return profile.role

    def test_owner_promotes_staff_and_confirmation_is_recorded(self):
        response = self.promote(
            self.staff[0], HTTP_X_REAL_IP="203.0.113.7",
            HTTP_USER_AGENT="Promo-Browser")

        self.assertRedirects(response, reverse("seat_management"))
        self.assertEqual(self.role_of(self.staff[0]), UserProfile.Role.ADMIN)
        self.assertEqual(
            self.message_levels(response), [django_messages.SUCCESS])
        record = ConsentRecord.objects.get(user_profile=self.owner_profile)
        self.assertEqual(record.document_type, "avv")
        self.assertEqual(record.document_hash, local_doc_hash("avv"))
        self.assertEqual(record.ip_address, "203.0.113.7")
        self.assertEqual(record.user_agent, "Promo-Browser")

    def test_promotion_requires_the_health_data_confirmation(self):
        response = self.promote(self.staff[0], confirm=False)

        self.assertRedirects(response, reverse("seat_management"))
        self.assertEqual(self.role_of(self.staff[0]), UserProfile.Role.STAFF)
        self.assertEqual(
            self.message_levels(response), [django_messages.ERROR])
        self.assertFalse(ConsentRecord.objects.exists())

    def test_promotions_stop_at_the_plans_max_admins(self):
        self.promote(self.staff[0])
        self.promote(self.staff[1])

        response = self.promote(self.staff[2])

        self.assertEqual(self.role_of(self.staff[2]), UserProfile.Role.STAFF)
        self.assertEqual(
            self.message_levels(response)[-1], django_messages.ERROR)
        self.assertEqual(self.account.active_admin_count(), 2)

    def test_plan_with_one_admin_allows_one(self):
        self.plan.max_admins = 1
        self.plan.save()

        self.promote(self.staff[0])
        self.promote(self.staff[1])

        self.assertEqual(self.account.active_admin_count(), 1)

    def test_no_promotion_on_a_plan_without_admins(self):
        self.plan.max_admins = 0
        self.plan.save()

        response = self.promote(self.staff[0])

        self.assertEqual(self.role_of(self.staff[0]), UserProfile.Role.STAFF)
        self.assertEqual(
            self.message_levels(response), [django_messages.ERROR])

    def test_no_promotion_during_the_trial(self):
        self.account.subscription_plan = None
        self.account.account_status = Account.Status.TRIAL
        self.account.trial_end_date = timezone.now() + timedelta(days=5)
        self.account.save()

        self.promote(self.staff[0])

        self.assertEqual(self.role_of(self.staff[0]), UserProfile.Role.STAFF)

    def test_staff_who_has_not_finished_onboarding_cannot_be_promoted(self):
        _, newcomer = self.make_user_profile(
            "promo-new", account=self.account, role=UserProfile.Role.STAFF,
            first_name="")

        response = self.promote(newcomer)

        self.assertEqual(self.role_of(newcomer), UserProfile.Role.STAFF)
        self.assertEqual(
            self.message_levels(response), [django_messages.ERROR])

    def test_removed_or_foreign_employees_return_404(self):
        _, removed = self.make_user_profile(
            "promo-removed", account=self.account,
            role=UserProfile.Role.STAFF, is_active=False)
        _, foreign = self.make_user_profile(
            "promo-foreign", account=self.make_account(name="Other GmbH"),
            role=UserProfile.Role.STAFF)

        for profile in (removed, foreign, self.owner_profile):
            with self.subTest(profile=profile.user.username):
                self.assertEqual(self.promote(profile).status_code, 404)

    def test_promote_and_demote_require_post(self):
        for url_name in ("promote_admin", "demote_admin"):
            with self.subTest(url_name=url_name):
                response = self.client.get(
                    reverse(url_name, args=[self.staff[0].pk]))

                self.assertRedirects(response, reverse("seat_management"))
        self.assertEqual(self.role_of(self.staff[0]), UserProfile.Role.STAFF)

    def test_only_the_owner_can_promote_or_demote(self):
        self.promote(self.staff[0])
        admin_user = self.staff[0].user

        for user in (admin_user, self.staff[1].user):
            self.login(user)
            with self.subTest(user=user.username):
                response = self.promote(self.staff[2])
                self.assertRedirects(response, reverse("dashboard"))
                response = self.client.post(
                    reverse("demote_admin", args=[self.staff[0].pk]))
                self.assertRedirects(response, reverse("dashboard"))

        self.assertEqual(self.role_of(self.staff[2]), UserProfile.Role.STAFF)
        self.assertEqual(self.role_of(self.staff[0]), UserProfile.Role.ADMIN)

    def test_owner_demotes_admin_to_staff(self):
        self.promote(self.staff[0])

        response = self.client.post(
            reverse("demote_admin", args=[self.staff[0].pk]))

        self.assertRedirects(response, reverse("seat_management"))
        self.assertEqual(self.role_of(self.staff[0]), UserProfile.Role.STAFF)
        self.assertEqual(
            self.message_levels(response)[-1], django_messages.SUCCESS)

    def test_demoting_staff_shows_an_error(self):
        response = self.client.post(
            reverse("demote_admin", args=[self.staff[0].pk]))

        self.assertEqual(
            self.message_levels(response), [django_messages.ERROR])

    def test_removed_admin_is_demoted_and_comes_back_as_staff(self):
        self.promote(self.staff[0])

        self.client.post(
            reverse("remove_employee", args=[self.staff[0].pk]))

        self.staff[0].refresh_from_db()
        self.assertFalse(self.staff[0].is_active)
        self.assertEqual(self.staff[0].role, UserProfile.Role.STAFF)

        self.client.post(
            reverse("seat_management"), {"email": self.staff[0].user.email})

        self.staff[0].refresh_from_db()
        self.assertTrue(self.staff[0].is_active)
        self.assertEqual(self.staff[0].role, UserProfile.Role.STAFF)

    def test_seat_page_offers_promotion_while_places_are_free(self):
        _, newcomer = self.make_user_profile(
            "promo-new", account=self.account, role=UserProfile.Role.STAFF,
            first_name="")

        response = self.client.get(reverse("seat_management"))

        self.assertEqual(response.context["max_admins"], 2)
        self.assertEqual(response.context["admin_count"], 0)
        self.assertContains(
            response, reverse("promote_admin", args=[self.staff[0].pk]))
        self.assertNotContains(
            response, reverse("promote_admin", args=[newcomer.pk]))
        self.assertContains(response, 'id="promote-modal"')

    def test_seat_page_offers_demotion_and_no_more_promotions_when_full(self):
        self.promote(self.staff[0])
        self.promote(self.staff[1])

        response = self.client.get(reverse("seat_management"))

        self.assertEqual(response.context["admin_count"], 2)
        self.assertFalse(response.context["admin_slots_available"])
        self.assertContains(
            response, reverse("demote_admin", args=[self.staff[0].pk]))
        self.assertNotContains(
            response, reverse("promote_admin", args=[self.staff[2].pk]))

    def test_seat_page_has_no_admin_controls_without_admins_in_plan(self):
        self.plan.max_admins = 0
        self.plan.save()

        response = self.client.get(reverse("seat_management"))

        self.assertNotContains(response, 'id="promote-modal"')
        self.assertNotContains(
            response, reverse("promote_admin", args=[self.staff[0].pk]))

    def test_reset_admins_turns_every_admin_back_into_staff(self):
        self.promote(self.staff[0])
        self.promote(self.staff[1])

        self.assertEqual(reset_admins(self.account), 2)

        self.assertEqual(self.account.active_admin_count(), 0)
        self.assertEqual(self.role_of(self.owner_profile),
                         UserProfile.Role.OWNER)


@FAST_TEST_SETTINGS
class AccountSettingsViewTests(ProfilesTestMixin, TestCase):
    def test_owner_sees_account_settings(self):
        account = self.make_account()
        user, _ = self.make_user_profile(
            "settings-owner",
            account=account,
            role=UserProfile.Role.OWNER,
        )
        self.login(user)

        response = self.client.get(reverse("account_settings"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["account"], account)
        self.assertEqual(
            response.context["free_seats"], settings.TRIAL_MAX_SEATS)

    def test_staff_is_redirected_from_account_settings(self):
        account = self.make_account()
        user, _ = self.make_user_profile(
            "settings-staff",
            account=account,
            role=UserProfile.Role.STAFF,
        )
        self.login(user)

        response = self.client.get(reverse("account_settings"))

        self.assertRedirects(response, reverse("dashboard"))

    def test_account_settings_requires_login(self):
        response = self.client.get(reverse("account_settings"))

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(reverse("account_login")))


# ======================================================================
# Admin
# ======================================================================
@FAST_TEST_SETTINGS
class ProfilesAdminTests(ProfilesTestMixin, TestCase):
    def test_admin_changelists_render(self):
        account = self.make_account()
        self.make_user_profile(
            "admin-owner",
            account=account,
            first_name="Olivia",
            last_name="Owner",
        )
        admin_user = User.objects.create_superuser(
            "admin", "admin@example.com", self.password)
        self.login(admin_user)

        for model in (
            Account, UserProfile, SubdivisionHistory, WorkWeekendsHistory,
        ):
            with self.subTest(model=model.__name__):
                response = self.client.get(reverse(
                    f"admin:profiles_{model._meta.model_name}_changelist"))

                self.assertEqual(response.status_code, 200)

        response = self.client.get(
            reverse("admin:profiles_account_changelist"))
        self.assertContains(response, "Olivia Owner")


# ======================================================================
# purge_locked_accounts management command
# ======================================================================
PURGE_LOGGER = "profiles.management.commands.purge_locked_accounts"
OWNER_DOCS = ("agb", "gdpr", "avv", "b2b")
STAFF_DOCS = ("agb", "gdpr")


class PurgeTestMixin(ProfilesTestMixin):
    def run_command(self):
        out = StringIO()
        call_command("purge_locked_accounts", stdout=out)
        return out.getvalue()

    def make_locked_account(self, *, days_locked, suffix="a"):
        account = self.make_account(
            name=f"Locked GmbH {suffix}",
            status=Account.Status.LOCKED,
            locked_at=timezone.now() - timedelta(days=days_locked),
        )
        owner_user, owner_profile = self.make_user_profile(
            f"purge-owner-{suffix}",
            email=f"owner-{suffix}@example.com",
            account=account,
            first_name="Olivia",
            last_name="Owner",
        )
        return account, owner_user, owner_profile

    def add_personal_data(self, profile):
        Leave.objects.create(
            user_profile=profile,
            category=Leave.Category.ANNUAL,
            date_start=date(2026, 1, 5),
            date_end=date(2026, 1, 6),
        )
        WorkingHours.objects.create(
            user_profile=profile,
            workday=date(2026, 1, 5),
            time_arrived=time(9, 0),
        )
        EmployeeLeaveYear.objects.create(user_profile=profile, year=2026)
        consent = ConsentRecord.objects.create(
            user_profile=profile,
            document_type="agb",
            document_url="www.tagesmappe.de/agb",
        )
        EmailAddress.objects.create(
            user=profile.user,
            email=profile.user.email,
            verified=True,
            primary=True,
        )
        return consent

    def add_consent_records(self, profile, doc_types):
        for doc_type in doc_types:
            ConsentRecord.objects.create(
                user_profile=profile,
                document_type=doc_type,
                document_url=f"www.tagesmappe.de/{doc_type}",
                document_hash="a" * 64,
                ip_address="127.0.0.1",
            )

    def add_staff(self, account, email="staff@example.com"):
        _, profile = self.make_user_profile(
            "purge-staff", email=email, account=account,
            role=UserProfile.Role.STAFF)
        return profile


@FAST_TEST_SETTINGS
class PurgeLockedAccountsCommandTests(PurgeTestMixin, TestCase):

    def test_purges_accounts_locked_longer_than_grace_period(self):
        account, user, profile = self.make_locked_account(
            days_locked=settings.LOCKED_PERIOD_DAYS + 1)
        consent = self.add_personal_data(profile)
        self.make_invitation(
            account=account,
            invited_by=profile,
            email="pending@example.com",
        )

        output = self.run_command()

        self.assertIn("Purged 1 account(s).", output)
        # The account is deleted completely, no placeholder rows remain
        self.assertFalse(Account.objects.filter(pk=account.pk).exists())
        self.assertFalse(
            BusinessDetails.objects.filter(account_id=account.pk).exists())
        self.assertFalse(Invitation.objects.filter(account_id=account.pk)
                         .exists())

        # Profile, user and all attendance data are deleted
        self.assertFalse(UserProfile.objects.filter(pk=profile.pk).exists())
        self.assertFalse(User.objects.filter(pk=user.pk).exists())
        self.assertFalse(
            Leave.objects.filter(user_profile_id=profile.pk).exists())
        self.assertFalse(
            WorkingHours.objects.filter(user_profile_id=profile.pk).exists())
        self.assertFalse(EmployeeLeaveYear.objects.filter(
            user_profile_id=profile.pk).exists())
        self.assertFalse(SubdivisionHistory.objects.filter(
            user_profile_id=profile.pk).exists())
        self.assertFalse(WorkWeekendsHistory.objects.filter(
            user_profile_id=profile.pk).exists())
        self.assertFalse(EmailAddress.objects.filter(user_id=user.pk).exists())

        # Consent proof moves to the archive (no foreign keys)
        self.assertFalse(ConsentRecord.objects.filter(pk=consent.pk).exists())
        archived = ConsentArchive.objects.get()
        self.assertEqual(archived.email, "owner-a@example.com")
        self.assertEqual(archived.document_type, "agb")
        self.assertEqual(archived.account_locked_at, account.locked_at)
        self.assertEqual(archived.consented_at, consent.consented_at)

    def test_consent_records_of_every_member_are_archived(self):
        account, _, owner_profile = self.make_locked_account(
            days_locked=settings.LOCKED_PERIOD_DAYS + 1)
        self.add_consent_records(owner_profile, OWNER_DOCS)
        self.add_consent_records(self.add_staff(account), STAFF_DOCS)

        with self.assertNoLogs(PURGE_LOGGER, level="ERROR"):
            self.run_command()

        archive = ConsentArchive.objects.all()
        self.assertEqual(
            sorted(archive.filter(email="owner-a@example.com")
                   .values_list("document_type", flat=True)),
            sorted(OWNER_DOCS))
        self.assertEqual(
            sorted(archive.filter(email="staff@example.com")
                   .values_list("document_type", flat=True)),
            sorted(STAFF_DOCS))
        self.assertEqual(
            {row.account_locked_at for row in archive}, {account.locked_at})
        self.assertEqual({row.document_hash for row in archive}, {"a" * 64})
        self.assertEqual({row.ip_address for row in archive}, {"127.0.0.1"})
        self.assertFalse(ConsentRecord.objects.exists())

    def test_purges_all_profiles_of_the_account(self):
        account, _, owner_profile = self.make_locked_account(days_locked=90)
        staff_user, staff_profile = self.make_user_profile(
            "purge-staff",
            account=account,
            role=UserProfile.Role.STAFF,
        )

        self.run_command()

        self.assertFalse(
            UserProfile.objects.filter(pk=staff_profile.pk).exists())
        self.assertFalse(User.objects.filter(pk=staff_user.pk).exists())
        self.assertFalse(
            UserProfile.objects.filter(pk=owner_profile.pk).exists())

    def test_skips_accounts_locked_less_than_grace_period(self):
        account, user, profile = self.make_locked_account(
            days_locked=settings.LOCKED_PERIOD_DAYS - 1)
        self.add_personal_data(profile)

        output = self.run_command()

        profile.refresh_from_db()
        user.refresh_from_db()
        self.assertIn("Purged 0 account(s).", output)
        self.assertTrue(Account.objects.filter(pk=account.pk).exists())
        self.assertEqual(profile.first_name, "Olivia")
        self.assertTrue(user.is_active)
        self.assertTrue(Leave.objects.filter(user_profile=profile).exists())
        self.assertTrue(
            ConsentRecord.objects.filter(user_profile=profile).exists())
        self.assertFalse(ConsentArchive.objects.exists())

    def test_skips_accounts_that_are_not_locked(self):
        account = self.make_account(
            status=Account.Status.ACTIVE,
            locked_at=timezone.now() - timedelta(days=90),
        )
        user, profile = self.make_user_profile(
            "purge-active", account=account, first_name="Active")
        self.add_consent_records(profile, OWNER_DOCS)

        output = self.run_command()

        # old locked_at, but the account is active again (new checkout)
        profile.refresh_from_db()
        self.assertIn("Purged 0 account(s).", output)
        self.assertTrue(Account.objects.filter(pk=account.pk).exists())
        self.assertEqual(profile.first_name, "Active")
        self.assertFalse(ConsentArchive.objects.exists())

    def test_deletes_leftovers_of_the_old_anonymising_purge(self):
        # Earlier versions kept the Account with placeholder business
        # details and data_purged_at set. These are removed as well.
        account = self.make_account(
            name="Gelöschtes Unternehmen",
            status=Account.Status.LOCKED,
            locked_at=timezone.now() - timedelta(days=90),
        )
        account.data_purged_at = timezone.now() - timedelta(days=60)
        account.save()

        output = self.run_command()

        self.assertIn("Purged 1 account(s).", output)
        self.assertFalse(Account.objects.filter(pk=account.pk).exists())
        self.assertFalse(BusinessDetails.objects.exists())

    def test_other_accounts_are_untouched_by_a_purge(self):
        _, _, _ = self.make_locked_account(days_locked=90, suffix="gone")
        other = self.make_account(status=Account.Status.ACTIVE)
        _, other_profile = self.make_user_profile(
            "purge-keeper", account=other, first_name="Keeper")

        self.run_command()

        other_profile.refresh_from_db()
        self.assertEqual(other_profile.first_name, "Keeper")
        self.assertTrue(BusinessDetails.objects.filter(
            account_id=other.pk).exists())

    def test_only_purges_eligible_accounts_in_a_mixed_run(self):
        old_account, _, old_profile = self.make_locked_account(
            days_locked=settings.LOCKED_PERIOD_DAYS + 15, suffix="old")
        new_account, _, new_profile = self.make_locked_account(
            days_locked=settings.LOCKED_PERIOD_DAYS - 20, suffix="new")

        output = self.run_command()

        new_profile.refresh_from_db()
        self.assertIn("Purged 1 account(s).", output)
        self.assertFalse(
            UserProfile.objects.filter(pk=old_profile.pk).exists())
        self.assertEqual(new_profile.first_name, "Olivia")

    def test_a_failing_account_does_not_stop_the_others(self):
        failing, _, _ = self.make_locked_account(
            days_locked=90, suffix="fail")
        other, _, _ = self.make_locked_account(days_locked=90, suffix="ok")
        purge = PurgeLockedAccountsCommand._purge_account

        def purge_or_fail(command, account_id):
            if account_id == failing.pk:
                raise RuntimeError("database hiccup")
            return purge(command, account_id)

        with patch.object(
            PurgeLockedAccountsCommand, "_purge_account",
            autospec=True, side_effect=purge_or_fail,
        ), self.assertLogs(PURGE_LOGGER, level="ERROR"):
            output, error = call_failing_command("purge_locked_accounts")

        self.assertIn("Purged 1 account(s).", output)
        self.assertTrue(Account.objects.filter(pk=failing.pk).exists())
        self.assertFalse(Account.objects.filter(pk=other.pk).exists())
        # Exits with an error, so the scheduler shows the run as failed
        self.assertEqual(
            error,
            f"Failed to purge 1 account(s): account IDs [{failing.pk}].")

    def test_a_failing_cleanup_does_not_stop_the_others(self):
        _, _, profile = self.make_locked_account(days_locked=90)
        self.add_consent_records(profile, OWNER_DOCS)

        with patch.object(
            PurgeLockedAccountsCommand, "_cleanup_consent_archive",
            side_effect=RuntimeError("database hiccup"),
        ), self.assertLogs(PURGE_LOGGER, level="ERROR"):
            output, error = call_failing_command("purge_locked_accounts")

        self.assertIn("Purged 1 account(s).", output)
        self.assertIn("Deleted 0 expired login record(s).", output)
        self.assertEqual(error, "Failed to clean up consent archive.")

    def test_every_failed_step_is_named_in_the_error(self):
        failing, _, _ = self.make_locked_account(days_locked=90)
        hiccup = RuntimeError("database hiccup")

        with patch.object(
            PurgeLockedAccountsCommand, "_purge_account", side_effect=hiccup,
        ), patch.object(
            PurgeLockedAccountsCommand, "_cleanup_consent_archive",
            side_effect=hiccup,
        ), patch.object(
            PurgeLockedAccountsCommand, "_cleanup_login_records",
            side_effect=hiccup,
        ), self.assertLogs(PURGE_LOGGER, level="ERROR"):
            output, error = call_failing_command("purge_locked_accounts")

        self.assertIn("Purged 0 account(s).", output)
        self.assertEqual(
            error,
            f"Failed to purge 1 account(s): account IDs [{failing.pk}]; "
            "clean up consent archive; clean up login records.")

    def test_running_twice_does_not_purge_again(self):
        _, _, profile = self.make_locked_account(days_locked=90)
        self.add_consent_records(profile, OWNER_DOCS)

        first = self.run_command()
        with self.assertNoLogs(PURGE_LOGGER, level="ERROR"):
            second = self.run_command()

        self.assertIn("Purged 1 account(s).", first)
        self.assertIn("Purged 0 account(s).", second)
        self.assertEqual(ConsentArchive.objects.count(), len(OWNER_DOCS))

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
                consented_at=now - timedelta(days=days_ago + 1),
                account_locked_at=now - timedelta(days=days_ago),
            )

        output = self.run_command()

        self.assertIn("Deleted 1 expired consent archive row(s).", output)
        self.assertEqual(
            list(ConsentArchive.objects.values_list("email", flat=True)),
            ["user365@example.com"])


@override_settings(CONSENT_ARCHIVE_RETENTION_DAYS=3 * 365)
class ConsentArchiveCutoffTests(TestCase):
    """Retention: 3 years, counted from 1 January of the year after."""

    def cutoff(self, *now):
        return consent_archive_cutoff(timezone.make_aware(datetime(*now)))

    def expired(self, locked, now):
        return locked < self.cutoff(*now)

    def test_cutoff_is_a_1_january_in_local_time(self):
        cutoff = timezone.localtime(self.cutoff(2030, 6, 15, 12, 0))

        self.assertEqual(
            (cutoff.month, cutoff.day, cutoff.hour), (1, 1, 0))
        self.assertEqual(cutoff.year, 2027)

    def test_locked_in_2026_expires_on_1_january_2030(self):
        # clock starts 2027-01-01, three years later it is 2030-01-01
        locked = timezone.make_aware(datetime(2026, 12, 31, 23, 0))

        self.assertFalse(self.expired(locked, (2029, 12, 30, 12, 0)))
        self.assertTrue(self.expired(locked, (2030, 1, 1, 12, 0)))

    def test_locked_in_the_same_year_is_kept_longer(self):
        early = timezone.make_aware(datetime(2026, 1, 2, 8, 0))
        late = timezone.make_aware(datetime(2026, 12, 31, 8, 0))

        for locked in (early, late):
            self.assertFalse(self.expired(locked, (2029, 12, 30, 12, 0)))
            self.assertTrue(self.expired(locked, (2030, 6, 15, 12, 0)))

    def test_locked_in_2027_is_still_kept_in_mid_2030(self):
        locked = timezone.make_aware(datetime(2027, 1, 1, 0, 0))

        self.assertFalse(self.expired(locked, (2030, 6, 15, 12, 0)))


@FAST_TEST_SETTINGS
class PurgeLoginRecordsTests(PurgeTestMixin, TestCase):
    """django-axes rows hold email, IP and user agent and have no FK."""

    def add_login_records(self, username, days_ago=0, ip="203.0.113.7"):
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
        when = timezone.now() - timedelta(days=days_ago)
        for row in rows:
            type(row).objects.filter(pk=row.pk).update(attempt_time=when)

    def login_record_count(self, username=None):
        models = (AccessLog, AccessAttempt, AccessFailureLog)
        if username is None:
            return sum(model.objects.count() for model in models)
        return sum(model.objects.filter(username=username).count()
                   for model in models)

    def make_purgeable_account(self):
        account, _, _ = self.make_locked_account(
            days_locked=settings.LOCKED_PERIOD_DAYS + 1)
        self.add_staff(account)
        return account

    def test_login_records_of_purged_users_are_deleted(self):
        self.make_purgeable_account()
        self.add_login_records("owner-a@example.com")
        self.add_login_records("STAFF@example.com")  # different case
        self.add_login_records("other@example.com")

        with self.assertNoLogs(PURGE_LOGGER, level="ERROR"):
            self.run_command()

        self.assertEqual(self.login_record_count("owner-a@example.com"), 0)
        self.assertEqual(self.login_record_count("STAFF@example.com"), 0)
        # someone else's recent records are not touched
        self.assertEqual(self.login_record_count("other@example.com"), 3)

    def test_username_that_is_not_an_email_is_still_matched(self):
        # make_locked_account() uses "purge-owner-a" as the username
        self.make_purgeable_account()
        self.add_login_records("purge-owner-a")

        self.run_command()

        self.assertEqual(self.login_record_count("purge-owner-a"), 0)

    def test_login_records_of_kept_accounts_are_left_alone(self):
        self.make_locked_account(days_locked=settings.LOCKED_PERIOD_DAYS - 1)
        self.add_login_records("owner-a@example.com")

        self.run_command()

        self.assertEqual(self.login_record_count("owner-a@example.com"), 3)

    @override_settings(LOGIN_LOG_RETENTION_DAYS=30)
    def test_old_login_records_are_deleted_by_age(self):
        self.add_login_records("a@example.com", days_ago=31)
        self.add_login_records("b@example.com", days_ago=29)

        with self.assertNoLogs(PURGE_LOGGER, level="ERROR"):
            self.run_command()

        self.assertEqual(self.login_record_count("a@example.com"), 0)
        self.assertEqual(self.login_record_count("b@example.com"), 3)

    @override_settings(LOGIN_LOG_RETENTION_DAYS=5)
    def test_retention_is_configurable(self):
        self.add_login_records("a@example.com", days_ago=6)
        self.add_login_records("b@example.com", days_ago=4)

        self.run_command()

        self.assertEqual(self.login_record_count("a@example.com"), 0)
        self.assertEqual(self.login_record_count("b@example.com"), 3)

    def test_second_run_changes_nothing(self):
        self.make_purgeable_account()
        self.add_login_records("old@example.com", days_ago=60)
        self.add_login_records("keep@example.com")
        self.run_command()
        remaining = self.login_record_count()

        with self.assertNoLogs(PURGE_LOGGER, level="ERROR"):
            self.run_command()

        self.assertEqual(self.login_record_count(), remaining)
        self.assertEqual(self.login_record_count("keep@example.com"), 3)


# ======================================================================
# purge_incomplete_signups management command
# ======================================================================
INCOMPLETE_SIGNUP_LOGGER = (
    "profiles.management.commands.purge_incomplete_signups")


@FAST_TEST_SETTINGS
class PurgeIncompleteSignupsCommandTests(SignupFlowMixin, TestCase):
    """
    Signups without an account: the email was never confirmed, or
    onboarding was never finished.
    """

    def run_command(self):
        out = StringIO()
        call_command("purge_incomplete_signups", stdout=out)
        return out.getvalue()

    def days_ago(self, days):
        return timezone.now() - timedelta(days=days)

    def make_signup(self, email, *, joined_days_ago,
                    last_login_days_ago=None, verified=False):
        """What allauth's signup leaves behind, back-dated."""
        user = User.objects.create_user(
            username=email.split("@")[0], email=email,
            password=self.password)
        EmailAddress.objects.create(
            user=user, email=email, verified=verified, primary=True)
        User.objects.filter(pk=user.pk).update(
            date_joined=self.days_ago(joined_days_ago),
            last_login=(None if last_login_days_ago is None
                        else self.days_ago(last_login_days_ago)))
        return user

    def old(self):
        return settings.INCOMPLETE_SIGNUP_RETENTION_DAYS + 1

    def assertDeleted(self, user):
        self.assertFalse(User.objects.filter(pk=user.pk).exists())
        self.assertFalse(UserProfile.objects.filter(user_id=user.pk).exists())
        self.assertFalse(EmailAddress.objects.filter(user_id=user.pk).exists())

    def assertKept(self, user):
        self.assertTrue(User.objects.filter(pk=user.pk).exists())
        self.assertTrue(UserProfile.objects.filter(user_id=user.pk).exists())

    def test_retention_is_seven_days(self):
        self.assertEqual(settings.INCOMPLETE_SIGNUP_RETENTION_DAYS, 7)

    def test_unconfirmed_signup_is_deleted(self):
        user = self.make_signup("unconfirmed@example.com",
                                joined_days_ago=self.old())

        with self.assertNoLogs(INCOMPLETE_SIGNUP_LOGGER, level="ERROR"):
            output = self.run_command()

        self.assertDeleted(user)
        self.assertIn("Deleted 1 incomplete signup(s).", output)

    def test_confirmed_signup_without_onboarding_is_deleted(self):
        # Entering the code logs the user in, so last_login is set
        user = self.make_signup(
            "no-onboarding@example.com", joined_days_ago=self.old(),
            last_login_days_ago=self.old(), verified=True)

        self.run_command()

        self.assertDeleted(user)

    def test_abandoned_real_signup_is_deleted(self):
        # The rows allauth's signup really creates, not the factory's
        self.sign_up("abandoned@example.com")
        user = User.objects.get(email="abandoned@example.com")
        User.objects.filter(pk=user.pk).update(
            date_joined=self.days_ago(self.old()))

        self.run_command()

        self.assertDeleted(user)

    def test_recent_signup_is_kept(self):
        user = self.make_signup(
            "recent@example.com",
            joined_days_ago=settings.INCOMPLETE_SIGNUP_RETENTION_DAYS - 1)

        self.run_command()

        self.assertKept(user)

    def test_recent_login_keeps_an_old_signup(self):
        user = self.make_signup(
            "back-again@example.com", joined_days_ago=30,
            last_login_days_ago=1, verified=True)

        self.run_command()

        self.assertKept(user)

    @override_settings(INCOMPLETE_SIGNUP_RETENTION_DAYS=2)
    def test_retention_is_configurable(self):
        old = self.make_signup("old@example.com", joined_days_ago=3)
        new = self.make_signup("new@example.com", joined_days_ago=1)

        self.run_command()

        self.assertDeleted(old)
        self.assertKept(new)

    def test_users_with_an_account_are_kept(self):
        account = self.make_account()
        # The account is what counts, not the consent flag: an invited
        # employee never consents.
        owner, _ = self.make_user_profile(
            "owner", account=account, has_consented=False)
        employee, _ = self.make_user_profile(
            "employee", account=account, role=UserProfile.Role.STAFF,
            has_consented=False)
        User.objects.filter(pk__in=[owner.pk, employee.pk]).update(
            date_joined=self.days_ago(60), last_login=None)

        self.run_command()

        self.assertKept(owner)
        self.assertKept(employee)

    def test_profiles_that_lost_their_account_are_kept(self):
        # Account.delete() (e.g. in the admin) sets the profiles' account
        # to NULL. They are not unfinished signups.
        owner, _ = self.make_user_profile("former-owner", account=None)
        staff, _ = self.make_user_profile(
            "former-staff", account=None, role=UserProfile.Role.STAFF,
            has_consented=False)
        User.objects.filter(pk__in=[owner.pk, staff.pk]).update(
            date_joined=self.days_ago(60), last_login=None)

        self.run_command()

        self.assertKept(owner)
        self.assertKept(staff)

    def test_staff_and_superusers_are_kept(self):
        superuser = User.objects.create_superuser(
            "root", "root@example.com", self.password)
        staff = self.make_signup("staff@example.com",
                                 joined_days_ago=self.old())
        User.objects.filter(pk=staff.pk).update(is_staff=True)
        User.objects.filter(pk=superuser.pk).update(
            date_joined=self.days_ago(60))

        self.run_command()

        self.assertKept(superuser)
        self.assertKept(staff)

    def test_login_records_of_deleted_signups_are_deleted(self):
        self.make_signup("gone@example.com", joined_days_ago=self.old())
        for username in ("GONE@example.com", "gone", "other@example.com"):
            AccessAttempt.objects.create(
                username=username, ip_address="203.0.113.7",
                user_agent="Test Browser", http_accept="text/html",
                path_info="/accounts/login/", get_data="", post_data="",
                failures_since_start=1)

        self.run_command()

        self.assertEqual(
            list(AccessAttempt.objects.values_list("username", flat=True)),
            ["other@example.com"])

    def test_signup_completed_after_the_query_is_kept(self):
        user = self.make_signup(
            "late@example.com", joined_days_ago=self.old(),
            last_login_days_ago=self.old(), verified=True)
        cutoff = self.days_ago(settings.INCOMPLETE_SIGNUP_RETENTION_DAYS)
        # Onboarding finished between the query and the deletion
        profile = user.userprofile
        profile.account = self.make_account()
        profile.has_consented = True
        profile.save()

        deleted = PurgeIncompleteSignupsCommand()._delete_signup(
            profile.pk, cutoff)

        self.assertFalse(deleted)
        self.assertKept(user)

    def test_a_failing_signup_does_not_stop_the_others(self):
        # ConsentRecord.user_profile is PROTECT. No incomplete signup has
        # consent records, but if one ever does, it is logged and skipped.
        blocked = self.make_signup("blocked@example.com",
                                   joined_days_ago=self.old())
        ConsentRecord.objects.create(
            user_profile=blocked.userprofile, document_type="agb",
            document_url="www.tagesmappe.de/agb/")
        other = self.make_signup("other@example.com",
                                 joined_days_ago=self.old())

        with self.assertLogs(INCOMPLETE_SIGNUP_LOGGER, level="ERROR"):
            output, error = call_failing_command("purge_incomplete_signups")

        self.assertKept(blocked)
        self.assertTrue(EmailAddress.objects.filter(
            user_id=blocked.pk).exists())
        self.assertDeleted(other)
        self.assertIn("Deleted 1 incomplete signup(s).", output)
        # Exits with an error, so the scheduler shows the run as failed
        self.assertEqual(
            error,
            "Failed to delete 1 incomplete signup(s): "
            f"profile IDs [{blocked.userprofile.pk}].")

    def test_second_run_changes_nothing(self):
        self.make_signup("gone@example.com", joined_days_ago=self.old())
        kept = self.make_signup("kept@example.com", joined_days_ago=1)
        self.run_command()

        with self.assertNoLogs(INCOMPLETE_SIGNUP_LOGGER, level="ERROR"):
            output = self.run_command()

        self.assertIn("Deleted 0 incomplete signup(s).", output)
        self.assertKept(kept)

    def test_runs_daily_from_cron_json(self):
        cron = Path(settings.BASE_DIR, "cron.json").read_text()
        self.assertIn("python manage.py purge_incomplete_signups", cron)


# ======================================================================
# Read-only phase (account LOCKED), end to end through the middleware
# ======================================================================
@FAST_TEST_SETTINGS
class LockedAccountReadOnlyTests(ProfilesTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.account = self.make_account(status=Account.Status.LOCKED)
        self.account.locked_at = timezone.now()
        self.account.save()
        self.owner_user, self.owner = self.make_user_profile(
            "ro-owner", account=self.account)
        self.staff_user, self.staff = self.make_user_profile(
            "ro-staff", account=self.account, role=UserProfile.Role.STAFF)
        self.hours_url = reverse("working_hours") + "?week=2026-03-02"
        self.hours_payload = {
            "arrived_2026-03-02": "08:00",
            "departed_2026-03-02": "16:00",
            "lunch_2026-03-02": "30",
        }

    def test_everyone_can_view_pages_and_sees_the_banner(self):
        for user in (self.owner_user, self.staff_user):
            self.login(user)
            for name in ("dashboard", "working_hours", "leave_summary"):
                with self.subTest(user=user.username, page=name):
                    response = self.client.get(reverse(name))

                    self.assertEqual(response.status_code, 200)
                    self.assertContains(response, "schreibgeschützt")

    def test_owner_reaches_account_settings_with_export_button(self):
        self.login(self.owner_user)

        response = self.client.get(reverse("account_settings"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse("export_data"))
        self.assertContains(response, reverse("pricing"))

    def test_posting_working_hours_is_blocked_and_saves_nothing(self):
        self.login(self.staff_user)

        response = self.client.post(self.hours_url, self.hours_payload)

        self.assertRedirects(
            response, reverse("dashboard"), fetch_redirect_response=False)
        self.assertEqual(WorkingHours.objects.count(), 0)

    def test_posting_leave_request_is_blocked_and_saves_nothing(self):
        self.login(self.staff_user)

        response = self.client.post(reverse("leave_request"), {
            "category": "annual",
            "date_start": "2026-04-01",
            "date_end": "2026-04-02",
            "leave_type": "full_day",
        })

        self.assertRedirects(
            response, reverse("dashboard"), fetch_redirect_response=False)
        self.assertEqual(Leave.objects.count(), 0)

    def test_owner_cannot_change_business_details_or_invite(self):
        self.login(self.owner_user)

        response = self.client.post(reverse("business_details"), {
            "name": "Changed GmbH"})
        self.assertRedirects(
            response, reverse("dashboard"), fetch_redirect_response=False)
        self.assertFalse(BusinessDetails.objects.filter(
            name="Changed GmbH").exists())

        response = self.client.post(reverse("seat_management"), {
            "email": "new@example.com"})
        self.assertRedirects(
            response, reverse("dashboard"), fetch_redirect_response=False)
        self.assertFalse(Invitation.objects.exists())

    def test_owner_can_still_export_and_open_pricing(self):
        self.login(self.owner_user)

        self.assertEqual(
            self.client.get(reverse("export_data")).status_code, 200)
        self.assertEqual(
            self.client.get(reverse("pricing")).status_code, 200)

    def test_reactivated_account_is_writable_again(self):
        self.account.account_status = Account.Status.ACTIVE
        self.account.save()
        self.login(self.staff_user)

        response = self.client.post(self.hours_url, self.hours_payload)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(WorkingHours.objects.count(), 1)


# ======================================================================
# Read-only phase: action buttons are hidden (templates)
# ======================================================================
@FAST_TEST_SETTINGS
class SideNavActiveLinkTests(ProfilesTestMixin, TestCase):
    def test_only_current_page_link_is_active(self):
        account = self.make_account(status=Account.Status.ACTIVE)
        user, _ = self.make_user_profile("nav-owner", account=account)
        self.login(user)

        response = self.client.get(reverse("dashboard"))

        self.assertContains(
            response,
            '<a href="%s" class="list-group-item border-0 '
            'list-group-item-action active" aria-current="page">'
            'Dashboard</a>' % reverse("dashboard"),
            html=True)
        self.assertContains(
            response,
            '<a href="%s" class="list-group-item border-0 '
            'list-group-item-action">Preise</a>' % reverse("pricing"),
            html=True)
        self.assertContains(
            response,
            '<a class="nav-link active" href="%s" aria-current="page">'
            'Dashboard</a>' % reverse("dashboard"),
            html=True)
        # Once in the side nav and once in the offcanvas burger menu
        self.assertContains(response, 'aria-current="page"', count=2)


@FAST_TEST_SETTINGS
class LockedAccountHidesActionsTests(ProfilesTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.account = self.make_account(status=Account.Status.ACTIVE)
        self.owner_user, self.owner = self.make_user_profile(
            "ui-owner", account=self.account)
        self.staff_user, self.staff = self.make_user_profile(
            "ui-staff", account=self.account, role=UserProfile.Role.STAFF)
        self.leave = Leave.objects.create(
            user_profile=self.staff, category=Leave.Category.ANNUAL,
            date_start=date(2026, 4, 1), date_end=date(2026, 4, 2),
            status=Leave.Status.PENDING)
        self.make_invitation(
            account=self.account, invited_by=self.owner,
            email="pending@example.com")

    def lock(self):
        self.account.account_status = Account.Status.LOCKED
        self.account.locked_at = timezone.now()
        self.account.save()

    def page(self, user, url):
        self.login(user)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200, url)
        return response.content.decode()

    def check(self, user, url, marker):
        """The marker is shown while ACTIVE and gone once LOCKED."""
        self.assertIn(marker, self.page(user, url))
        self.lock()
        self.assertNotIn(marker, self.page(user, url))

    def test_leave_request_tile_is_hidden(self):
        self.check(self.staff_user, reverse("leave_dashboard"),
                   reverse("leave_request"))

    def test_leave_edit_and_withdraw_icons_are_hidden(self):
        self.check(self.staff_user, reverse("leave_summary"), "leave-edit")
        self.assertNotIn("leave-cancel", self.page(
            self.staff_user, reverse("leave_summary")))

    def test_leave_request_form_loses_its_submit_button(self):
        url = reverse("leave_request")
        self.check(self.staff_user, url, 'type="submit"')
        self.assertIn("<fieldset disabled>", self.page(self.staff_user, url))

    def test_working_hours_save_button_is_hidden_and_inputs_disabled(self):
        url = reverse("working_hours")
        self.check(self.staff_user, url, "button-save")
        self.assertIn("<fieldset disabled>", self.page(self.staff_user, url))

    def test_seat_management_buttons_are_hidden(self):
        url = reverse("seat_management")
        self.check(self.owner_user, url, "Einladung senden")
        html = self.page(self.owner_user, url)
        self.assertNotIn("Widerrufen", html)
        self.assertNotIn("remove-user", html)
        self.assertIn("schreibgeschützt", html)

    def test_seat_management_revoke_and_remove_exist_while_active(self):
        html = self.page(self.owner_user, reverse("seat_management"))

        self.assertIn("Widerrufen", html)
        self.assertIn("remove-user", html)

    def test_business_details_and_leave_agreement_forms_are_view_only(self):
        for url in (
            reverse("business_details"),
            reverse("employee-leave-agreement", args=[self.staff.pk]),
        ):
            with self.subTest(url=url):
                self.account.account_status = Account.Status.ACTIVE
                self.account.save()
                self.assertIn('type="submit"', self.page(self.owner_user, url))
                self.lock()
                html = self.page(self.owner_user, url)
                self.assertNotIn('type="submit"', html)
                self.assertIn("<fieldset disabled>", html)

    def test_leave_agreement_edit_pencil_is_hidden(self):
        self.check(self.owner_user, reverse("leave_agreements"),
                   reverse("employee-leave-agreement", args=[self.staff.pk]))

    def test_own_profile_form_is_view_only(self):
        url = reverse("userprofile", args=[self.staff.pk])
        self.check(self.staff_user, url, 'type="submit"')

    def test_team_leave_request_decision_form_is_view_only(self):
        url = reverse("employee_leave_request", args=[self.leave.pk])
        self.check(self.owner_user, url, 'type="submit"')


# ======================================================================
# lock_expired_trials management command
# ======================================================================
@FAST_TEST_SETTINGS
class LockExpiredTrialsCommandTests(ProfilesTestMixin, TestCase):
    def run_command(self, name="lock_expired_trials"):
        out = StringIO()
        call_command(name, stdout=out)
        return out.getvalue()

    def make_trial(self, *, days_ago=None, days_ahead=None,
                   status=Account.Status.TRIAL):
        end = timezone.now() - timedelta(days=days_ago) if days_ago else (
            timezone.now() + timedelta(days=days_ahead))
        return self.make_account(status=status, trial_end_date=end)

    def test_locks_expired_trial_at_the_time_of_locking(self):
        account = self.make_trial(days_ago=3)

        before = timezone.now()
        output = self.run_command()

        account.refresh_from_db()
        self.assertIn("Locked 1 expired trial(s).", output)
        self.assertEqual(account.account_status, Account.Status.LOCKED)
        # locked_at is "now", not the trial end, so the purge clock
        # starts with the lock and no data is lost in the same night
        self.assertGreaterEqual(account.locked_at, before)

    def test_leaves_running_trials_and_other_states_alone(self):
        running = self.make_trial(days_ahead=5)
        active = self.make_trial(days_ago=3, status=Account.Status.ACTIVE)
        cancelled = self.make_trial(
            days_ago=3, status=Account.Status.CANCELLED)
        no_end = self.make_account(
            status=Account.Status.TRIAL, trial_end_date=None)

        output = self.run_command()

        self.assertIn("Locked 0 expired trial(s).", output)
        for account, status in (
            (running, Account.Status.TRIAL),
            (active, Account.Status.ACTIVE),
            (cancelled, Account.Status.CANCELLED),
            (no_end, Account.Status.TRIAL),
        ):
            account.refresh_from_db()
            self.assertEqual(account.account_status, status)
            self.assertIsNone(account.locked_at)

    def test_running_twice_locks_only_once(self):
        account = self.make_trial(days_ago=3)

        self.run_command()
        account.refresh_from_db()
        first_locked_at = account.locked_at
        second = self.run_command()

        account.refresh_from_db()
        self.assertIn("Locked 0 expired trial(s).", second)
        self.assertEqual(account.locked_at, first_locked_at)

    def test_a_trial_paid_for_in_the_meantime_is_not_locked(self):
        # The command lists expired trials first and locks them one by
        # one; a checkout in between must win.
        account = self.make_trial(days_ago=3)
        Account.objects.filter(pk=account.pk).update(
            account_status=Account.Status.ACTIVE)

        locked = LockExpiredTrialsCommand()._lock_account(account.pk)

        account.refresh_from_db()
        self.assertFalse(locked)
        self.assertEqual(account.account_status, Account.Status.ACTIVE)
        self.assertIsNone(account.locked_at)

    def test_a_failing_account_does_not_stop_the_others(self):
        failing = self.make_trial(days_ago=3)
        other = self.make_trial(days_ago=3)
        lock = LockExpiredTrialsCommand._lock_account

        def lock_or_fail(command, account_id):
            if account_id == failing.pk:
                raise RuntimeError("database hiccup")
            return lock(command, account_id)

        with patch.object(
            LockExpiredTrialsCommand, "_lock_account",
            autospec=True, side_effect=lock_or_fail,
        ), self.assertLogs(
            "profiles.management.commands.lock_expired_trials",
            level="ERROR",
        ):
            output, error = call_failing_command("lock_expired_trials")

        failing.refresh_from_db()
        other.refresh_from_db()
        self.assertIn("Locked 1 expired trial(s).", output)
        self.assertEqual(failing.account_status, Account.Status.TRIAL)
        self.assertEqual(other.account_status, Account.Status.LOCKED)
        # Exits with an error, so the scheduler shows the run as failed
        self.assertEqual(
            error,
            f"Failed to lock 1 expired trial(s): account IDs [{failing.pk}].")

    def test_long_expired_trial_is_locked_but_not_purged_the_same_night(self):
        account = self.make_account(
            status=Account.Status.TRIAL,
            trial_end_date=timezone.now() - timedelta(days=200))
        _, profile = self.make_user_profile(
            "old-trial", account=account, first_name="Trial")

        self.run_command()
        output = self.run_command("purge_locked_accounts")

        account.refresh_from_db()
        profile.refresh_from_db()
        self.assertIn("Purged 0 account(s).", output)
        self.assertEqual(account.account_status, Account.Status.LOCKED)
        self.assertEqual(profile.first_name, "Trial")


# ======================================================================
# send_trial_onboarding_emails management command
# ======================================================================
@FAST_TEST_SETTINGS
@override_settings(
    TRIAL_ONBOARDING_EMAIL_DAY=7,
    TRIAL_ONBOARDING_EMAIL_CATCH_UP_DAYS=2,
)
class SendTrialOnboardingEmailsCommandTests(ProfilesTestMixin, TestCase):
    def run_command(self):
        out = StringIO()
        call_command("send_trial_onboarding_emails", stdout=out)
        return out.getvalue()

    def make_trial(self, *, started_days_ago=7, ends_in_days=23,
                   status=Account.Status.TRIAL, owner="owner",
                   preferred_language="de"):
        account = self.make_account(
            status=status,
            trial_end_date=self.local_midday(ends_in_days),
        )
        Account.objects.filter(pk=account.pk).update(
            trial_start_date=self.local_midday(-started_days_ago))
        account.refresh_from_db()
        if owner:
            self.make_user_profile(
                owner, account=account, first_name="Anna",
                preferred_language=preferred_language)
        return account

    def test_sends_on_day_seven_with_days_since_start_and_days_left(self):
        account = self.make_trial()

        before = timezone.now()
        output = self.run_command()

        account.refresh_from_db()
        self.assertIn("Sent 1 trial onboarding email(s).", output)
        self.assertGreaterEqual(account.trial_onboarding_email_sent_at, before)
        self.assertEqual(len(mail.outbox), 1)
        email = mail.outbox[0]
        self.assertEqual(email.to, ["owner@example.com"])
        self.assertIn("Ihre erste Woche mit Tagesmappe", email.subject)
        self.assertIn("Hallo Anna,", email.body)
        self.assertIn("seit 7 Tagen", email.body)
        self.assertIn("Verbleibende Tage der Testphase: 23", email.body)
        self.assertIn(settings.SITE_URL + reverse("pricing"), email.body)
        html, mimetype = email.alternatives[0]
        self.assertEqual(mimetype, "text/html")
        self.assertIn("Jetzt Tarif wählen", html)
        self.assertIn(settings.SITE_URL + reverse("pricing"), html)

    def test_email_is_written_in_the_owners_language(self):
        self.make_trial(preferred_language="en")

        self.run_command()

        email = mail.outbox[0]
        self.assertIn("Your first week with Tagesmappe", email.subject)
        self.assertIn('<html lang="en">', email.alternatives[0][0])
        self.assertIn("for 7 days", email.body)
        self.assertIn("Days left in your trial: 23", email.body)

    def test_plain_text_email_is_not_html_escaped(self):
        account = self.make_trial(owner=None)
        self.make_user_profile(
            "owner", account=account, first_name="D'Angelo")

        self.run_command()

        self.assertIn("Hallo D'Angelo,", mail.outbox[0].body)

    def test_sent_email_is_logged_by_profile_not_address(self):
        # INFO lines go to the production logs: no email addresses
        account = self.make_trial()
        owner = account.user_profiles.get()

        with self.assertLogs("profiles.utils", level="INFO") as logs:
            self.run_command()

        output = "\n".join(logs.output)
        self.assertIn(f"email sent to profile {owner.pk}", output)
        self.assertNotIn(owner.user.email, output)

    def test_sends_only_once(self):
        account = self.make_trial()

        self.run_command()
        account.refresh_from_db()
        first_sent_at = account.trial_onboarding_email_sent_at
        second = self.run_command()

        account.refresh_from_db()
        self.assertIn("Sent 0 trial onboarding email(s).", second)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(
            account.trial_onboarding_email_sent_at, first_sent_at)

    def test_catches_up_missed_runs_within_the_window(self):
        self.make_trial(started_days_ago=9, owner="late")

        self.run_command()

        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("seit 9 Tagen", mail.outbox[0].body)

    def test_skips_trials_outside_the_window_and_other_states(self):
        too_early = self.make_trial(started_days_ago=6, owner="early")
        too_late = self.make_trial(started_days_ago=10, owner="late")
        active = self.make_trial(
            status=Account.Status.ACTIVE, owner="active")
        locked = self.make_trial(
            status=Account.Status.LOCKED, owner="locked")
        expired = self.make_trial(ends_in_days=-1, owner="expired")

        output = self.run_command()

        self.assertIn("Sent 0 trial onboarding email(s).", output)
        self.assertEqual(mail.outbox, [])
        for account in (too_early, too_late, active, locked, expired):
            account.refresh_from_db()
            self.assertIsNone(account.trial_onboarding_email_sent_at)

    def test_a_failed_send_is_retried_on_the_next_run(self):
        account = self.make_trial()

        with patch(
            "profiles.management.commands.send_trial_onboarding_emails."
            "send_trial_onboarding_email",
            side_effect=RuntimeError("brevo down"),
        ), self.assertLogs(
            "profiles.management.commands.send_trial_onboarding_emails",
            level="ERROR",
        ):
            output, error = call_failing_command(
                "send_trial_onboarding_emails")

        account.refresh_from_db()
        self.assertIn("Sent 0 trial onboarding email(s).", output)
        self.assertEqual(
            error,
            "Failed to send 1 trial onboarding email(s): "
            f"account IDs [{account.pk}].")
        self.assertIsNone(account.trial_onboarding_email_sent_at)

        self.run_command()

        account.refresh_from_db()
        self.assertEqual(len(mail.outbox), 1)
        self.assertIsNotNone(account.trial_onboarding_email_sent_at)

    def test_a_failing_account_does_not_stop_the_others(self):
        failing = self.make_trial(owner="failing")
        other = self.make_trial(owner="other")
        send = SendTrialOnboardingEmailsCommand._send

        def send_or_fail(command, account_id):
            if account_id == failing.pk:
                raise RuntimeError("database hiccup")
            return send(command, account_id)

        with patch.object(
            SendTrialOnboardingEmailsCommand, "_send",
            autospec=True, side_effect=send_or_fail,
        ), self.assertLogs(
            "profiles.management.commands.send_trial_onboarding_emails",
            level="ERROR",
        ):
            output, error = call_failing_command(
                "send_trial_onboarding_emails")

        other.refresh_from_db()
        self.assertIn("Sent 1 trial onboarding email(s).", output)
        # Exits with an error, so the scheduler shows the run as failed
        self.assertEqual(
            error,
            "Failed to send 1 trial onboarding email(s): "
            f"account IDs [{failing.pk}].")
        self.assertEqual(mail.outbox[0].to, ["other@example.com"])
        self.assertIsNotNone(other.trial_onboarding_email_sent_at)

    def test_account_without_owner_is_logged_once_and_not_retried(self):
        account = self.make_trial(owner=None)

        with self.assertLogs("profiles.utils", level="ERROR"):
            output = self.run_command()

        account.refresh_from_db()
        self.assertIn("Sent 0 trial onboarding email(s).", output)
        self.assertEqual(mail.outbox, [])
        self.assertIsNotNone(account.trial_onboarding_email_sent_at)

    def test_a_trial_paid_for_in_the_meantime_gets_no_email(self):
        account = self.make_trial()
        Account.objects.filter(pk=account.pk).update(
            account_status=Account.Status.ACTIVE)

        sent = SendTrialOnboardingEmailsCommand()._send(account.pk)

        self.assertFalse(sent)
        self.assertEqual(mail.outbox, [])


@FAST_TEST_SETTINGS
@override_settings(AXES_IP_WHITELIST=None, AXES_NEVER_LOCKOUT_WHITELIST=False)
class LoginRecordTests(ProfilesTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.user = self.make_login_user("login-user")

    def make_login_user(self, username):
        user, _ = self.make_user_profile(username)
        EmailAddress.objects.create(
            user=user, email=user.email, verified=True, primary=True)
        return user

    def log_in(self, password, email=None, ip="203.0.113.7"):
        # Outside DEVELOPMENT the client IP comes from X-Real-IP (and
        # allauth rejects requests without it), in DEVELOPMENT from
        # REMOTE_ADDR.
        return self.client.post(reverse("account_login"), {
            "login": email or self.user.email,
            "password": password,
        }, HTTP_X_REAL_IP=ip, REMOTE_ADDR=ip)

    def lock_out(self, email):
        for _ in range(settings.AXES_FAILURE_LIMIT):
            self.log_in("wrong-password", email=email)

    def test_successful_login_is_not_logged(self):
        self.log_in(self.password)

        self.assertIn("_auth_user_id", self.client.session)
        self.assertFalse(AccessLog.objects.exists())

    def test_failed_login_is_still_counted_for_lockout(self):
        self.log_in("wrong-password")

        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertTrue(AccessAttempt.objects.exists())

    def test_failed_login_is_recorded_under_the_lower_cased_email(self):
        self.log_in("wrong-password", email="Login-User@Example.com")

        self.assertEqual(
            list(AccessAttempt.objects.values_list("username", flat=True)),
            ["login-user@example.com"],
        )

    def test_other_peoples_failed_logins_do_not_lock_anyone_out(self):
        # With username=None on every attempt, the "username" lockout
        # rule matched all failed logins site-wide.
        for n in range(settings.AXES_FAILURE_LIMIT):
            other = self.make_login_user(f"other-{n}")
            self.log_in(
                "wrong-password", email=other.email, ip=f"198.51.100.{n}")

        response = self.log_in(self.password, ip="192.0.2.1")

        self.assertNotEqual(response.status_code, 429)
        self.assertIn("_auth_user_id", self.client.session)

    def test_colleagues_typos_on_the_office_ip_do_not_lock_anyone_out(self):
        for n in range(settings.AXES_FAILURE_LIMIT):
            colleague = self.make_login_user(f"colleague-{n}")
            self.log_in("wrong-password", email=colleague.email)

        response = self.log_in(self.password)

        self.assertNotEqual(response.status_code, 429)
        self.assertIn("_auth_user_id", self.client.session)

    # allauth's own rate limit would also block the 6th attempt; turn it
    # off so this checks axes.
    @override_settings(ACCOUNT_RATE_LIMITS=False)
    def test_locked_out_user_is_blocked_even_with_the_right_password(self):
        self.lock_out(self.user.email.upper())

        response = self.log_in(self.password, ip="192.0.2.1")

        self.assertEqual(response.status_code, 429)
        self.assertNotIn("_auth_user_id", self.client.session)


# ======================================================================
# Client IP behind the hosting platform's router
# ======================================================================
@FAST_TEST_SETTINGS
class ClientIpTests(ProfilesTestMixin, TestCase):
    def request(self, **meta):
        return RequestFactory().get("/", **meta)

    def make_login_user(self, username):
        user, _ = self.make_user_profile(username)
        EmailAddress.objects.create(
            user=user, email=user.email, verified=True, primary=True)
        return user

    def heroku_log_in(self, user, password):
        return self.client.post(reverse("account_login"), {
            "login": user.email,
            "password": password,
        }, HTTP_X_FORWARDED_FOR="198.51.100.1, 203.0.113.7",
            REMOTE_ADDR="10.0.0.1")

    @HEROKU_IP_SETTINGS
    def test_heroku_uses_the_last_forwarded_for_entry(self):
        # Heroku's router appends the IP it saw. Earlier entries come
        # from the client and can be forged.
        request = self.request(
            HTTP_X_FORWARDED_FOR="198.51.100.1, 203.0.113.7",
            REMOTE_ADDR="10.0.0.1")

        self.assertEqual(get_client_ip(request), "203.0.113.7")

    @HEROKU_IP_SETTINGS
    def test_heroku_ignores_a_forged_x_real_ip(self):
        request = self.request(
            HTTP_X_REAL_IP="192.0.2.99",
            HTTP_X_FORWARDED_FOR="203.0.113.7",
            REMOTE_ADDR="10.0.0.1")

        self.assertEqual(get_client_ip(request), "203.0.113.7")

    @SCALINGO_IP_SETTINGS
    def test_scalingo_uses_x_real_ip(self):
        request = self.request(
            HTTP_X_REAL_IP="203.0.113.7",
            HTTP_X_FORWARDED_FOR="198.51.100.1",
            REMOTE_ADDR="10.0.0.1")

        self.assertEqual(get_client_ip(request), "203.0.113.7")

    @SCALINGO_IP_SETTINGS
    def test_missing_header_falls_back_to_remote_addr(self):
        request = self.request(REMOTE_ADDR="10.0.0.1")

        self.assertEqual(get_client_ip(request), "10.0.0.1")

    @HEROKU_IP_SETTINGS
    def test_login_on_heroku_without_x_real_ip_is_not_refused(self):
        # Was a 403: allauth refused every login without X-Real-IP.
        user = self.make_login_user("heroku-login")

        response = self.heroku_log_in(user, self.password)

        self.assertNotEqual(response.status_code, 403)
        self.assertIn("_auth_user_id", self.client.session)

    @HEROKU_IP_SETTINGS
    def test_failed_login_on_heroku_records_the_client_ip(self):
        user = self.make_login_user("heroku-failed-login")

        self.heroku_log_in(user, "wrong-password")

        self.assertEqual(
            list(AccessAttempt.objects.values_list("ip_address", flat=True)),
            ["203.0.113.7"],
        )
