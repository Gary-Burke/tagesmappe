from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.conf import settings
from django.contrib.auth.models import AnonymousUser, User
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.middleware import SessionMiddleware
from django.core import mail
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone, translation

from attendance.models import Leave
from billing.models import SubscriptionPlan
from business.models import BusinessDetails

from .forms import UserProfileForm, get_subdivision_choices
from .middleware import (
    AccountAccessMiddleware,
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
from .views import set_language


FAST_TEST_SETTINGS = override_settings(
    PASSWORD_HASHERS=[
        "django.contrib.auth.hashers.MD5PasswordHasher",
    ],
    SECURE_SSL_REDIRECT=False,
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    DEFAULT_FROM_EMAIL="no-reply@example.com",
)


class ProfilesTestMixin:
    password = "test-password"

    def make_plan(self, *, plan_key="micro", max_seats=3, price="9.00"):
        return SubscriptionPlan.objects.create(
            plan_key=plan_key,
            display_name=plan_key.title(),
            description="Plan",
            price_eur=price,
            max_seats=max_seats,
            is_active=True,
        )

    def make_account(
        self,
        *,
        name="Test GmbH",
        country="DE",
        status=Account.Status.ACTIVE,
        plan=None,
        trial_end_date=None,
    ):
        account = Account.objects.create(
            subscription_plan=plan,
            account_status=status,
            trial_start_date=timezone.now(),
            trial_end_date=trial_end_date,
        )
        BusinessDetails.objects.create(
            account=account,
            name=name,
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

    def login(self, user):
        self.client.force_login(user)

    def add_request_messages(self, request):
        SessionMiddleware(lambda req: None).process_request(request)
        request.session.save()
        setattr(request, "_messages", FallbackStorage(request))


@FAST_TEST_SETTINGS
class UserProfileSignalAndModelTests(ProfilesTestMixin, TestCase):
    def test_user_creation_creates_profile_via_signal(self):
        user = User.objects.create_user(
            username="signal-user",
            email="signal@example.com",
            password=self.password,
        )

        self.assertTrue(hasattr(user, "userprofile"))
        self.assertEqual(user.userprofile.role, UserProfile.Role.OWNER)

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

    def test_profile_country_delegates_to_business_details(self):
        account = self.make_account(country="DE")
        _, profile = self.make_user_profile("country-user", account=account)

        self.assertEqual(str(profile.country), "DE")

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


@FAST_TEST_SETTINGS
class InviteSignupSignalTests(ProfilesTestMixin, TestCase):
    def setUp(self):
        self.account = self.make_account()
        _, self.owner_profile = self.make_user_profile(
            "invite-owner",
            account=self.account,
        )

    def test_invite_signup_links_matching_user_to_invited_account(self):
        invitation = self.make_invitation(
            account=self.account,
            invited_by=self.owner_profile,
            email="new.staff@example.com",
        )
        user = User.objects.create_user(
            username="new-staff",
            email="NEW.STAFF@example.com",
            password=self.password,
        )
        request = SimpleNamespace(session={
            "invite_token": invitation.token,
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

    def test_invite_signup_clears_session_when_email_does_not_match(self):
        invitation = self.make_invitation(
            account=self.account,
            invited_by=self.owner_profile,
            email="invited@example.com",
        )
        user = User.objects.create_user(
            username="wrong-email",
            email="wrong@example.com",
            password=self.password,
        )
        request = SimpleNamespace(session={
            "invite_token": invitation.token,
            "invite_email": invitation.email,
        })

        handle_invite_signup(sender=None, request=request, user=user)

        user.userprofile.refresh_from_db()
        invitation.refresh_from_db()
        self.assertIsNone(user.userprofile.account)
        self.assertEqual(invitation.status, Invitation.Status.PENDING)
        self.assertEqual(request.session, {})


@FAST_TEST_SETTINGS
class UserProfileFormTests(ProfilesTestMixin, TestCase):
    def test_subdivision_choices_include_placeholder_and_known_country_regions(self):  # noqa
        choices = get_subdivision_choices("DE")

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
            country_code="DE",
        )

        self.assertTrue(form.is_valid(), form.errors)
        self.assertTrue(form.cleaned_data["work_weekends"])

    def test_profile_form_rejects_subdivision_not_in_country_choices(self):
        form = UserProfileForm(
            data={
                "first_name": "Ada",
                "last_name": "Lovelace",
                "work_weekends": "False",
                "subdivision": "NOT-A-REGION",
            },
            country_code="DE",
        )

        self.assertFalse(form.is_valid())
        self.assertIn("subdivision", form.errors)


@FAST_TEST_SETTINGS
class ProfileMiddlewareTests(ProfilesTestMixin, TestCase):
    def setUp(self):
        self.factory = RequestFactory()

    def test_onboarding_middleware_redirects_owner_without_account(self):
        user, _ = self.make_user_profile(
            "no-account",
            account=None,
            has_consented=False,
        )
        request = self.factory.get("/dashboard/")
        request.user = user

        response = OnboardingMiddleware(lambda req: Mock(status_code=200))(
            request)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("onboarding"))

    def test_onboarding_middleware_redirects_staff_without_consent(self):
        account = self.make_account()
        user, _ = self.make_user_profile(
            "needs-consent",
            account=account,
            role=UserProfile.Role.STAFF,
            has_consented=False,
        )
        request = self.factory.get("/dashboard/")
        request.user = user

        response = OnboardingMiddleware(lambda req: Mock(status_code=200))(
            request)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("employee_consent"))

    def test_account_access_middleware_redirects_locked_account(self):
        account = self.make_account(status=Account.Status.LOCKED)
        user, _ = self.make_user_profile("locked-user", account=account)
        request = self.factory.get("/dashboard/")
        request.user = user
        self.add_request_messages(request)

        response = AccountAccessMiddleware(lambda req: Mock(status_code=200))(
            request)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("pricing"))

    def test_account_access_middleware_locks_expired_trial(self):
        account = self.make_account(
            status=Account.Status.TRIAL,
            trial_end_date=timezone.now() - timedelta(days=1),
        )
        user, _ = self.make_user_profile("trial-user", account=account)
        request = self.factory.get("/dashboard/")
        request.user = user
        self.add_request_messages(request)

        response = AccountAccessMiddleware(lambda req: Mock(status_code=200))(
            request)

        account.refresh_from_db()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(account.account_status, Account.Status.LOCKED)
        self.assertIsNotNone(account.locked_at)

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

    @override_settings(MAINTENANCE_MODE=True)
    def test_maintenance_mode_renders_public_503_but_allows_admin(self):
        public_request = self.factory.get("/dashboard/")
        public_request.user = AnonymousUser()
        public_response = MaintenanceModeMiddleware(
            lambda req: Mock(status_code=200)
        )(public_request)
        admin_request = self.factory.get("/admin/")
        admin_request.user = AnonymousUser()
        admin_response = MaintenanceModeMiddleware(
            lambda req: Mock(status_code=200)
        )(admin_request)

        self.assertEqual(public_response.status_code, 503)
        self.assertEqual(admin_response.status_code, 200)


@FAST_TEST_SETTINGS
class LanguageAndPricingViewTests(ProfilesTestMixin, TestCase):
    def setUp(self):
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

    def test_pricing_lists_active_plans_ordered_by_price_and_current_plan(self):  # noqa
        current_plan = self.make_plan(plan_key="micro", price="9.00")
        self.make_plan(plan_key="small", price="19.00")
        SubscriptionPlan.objects.create(
            plan_key="inactive",
            display_name="Inactive",
            description="Inactive",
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
        self.assertEqual(response.context["current_plan_key"], "micro")


@FAST_TEST_SETTINGS
class OnboardingAndConsentViewTests(ProfilesTestMixin, TestCase):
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

        response = self.client.post(reverse("onboarding"), {
            "agb": "on",
            "datenschutz": "on",
            "av_vertrag": "on",
            "name": " New Company ",
            "country": "DE",
            "first_name": "Grace",
            "last_name": "Hopper",
            "work_weekends": "False",
            "subdivision": "BE",
        })

        profile.refresh_from_db()
        self.assertRedirects(
            response,
            reverse("index"),
            fetch_redirect_response=False,
        )
        self.assertIsNotNone(profile.account)
        self.assertTrue(profile.has_consented)
        self.assertEqual(profile.first_name, "Grace")
        self.assertEqual(profile.account.business_details.name, "New Company")
        self.assertEqual(profile.consent_records.count(), 3)

    def test_onboarding_redirects_when_profile_already_has_account(self):
        account = self.make_account()
        user, _ = self.make_user_profile("already-onboarded", account=account)
        self.login(user)

        response = self.client.get(reverse("onboarding"))

        self.assertRedirects(response, reverse("dashboard"))

    def test_employee_consent_post_updates_staff_and_records_consent(self):
        account = self.make_account()
        user, profile = self.make_user_profile(
            "employee-consent",
            account=account,
            role=UserProfile.Role.STAFF,
            has_consented=False,
        )
        self.login(user)

        response = self.client.post(reverse("employee_consent"), {
            "agb": "on",
            "datenschutz": "on",
            "av_vertrag": "on",
            "first_name": "Staff",
            "last_name": "Member",
            "work_weekends": "True",
            "subdivision": "BE",
        })

        profile.refresh_from_db()
        self.assertRedirects(response, reverse("dashboard"))
        self.assertTrue(profile.has_consented)
        self.assertEqual(profile.first_name, "Staff")
        self.assertEqual(profile.consent_records.count(), 3)

    def test_employee_consent_redirects_owners(self):
        account = self.make_account()
        user, _ = self.make_user_profile(
            "owner-consent",
            account=account,
            role=UserProfile.Role.OWNER,
        )
        self.login(user)

        response = self.client.get(reverse("employee_consent"))

        self.assertRedirects(response, reverse("dashboard"))


@FAST_TEST_SETTINGS
class UserProfileUpdateViewTests(ProfilesTestMixin, TestCase):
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


@FAST_TEST_SETTINGS
class InviteAndSeatManagementViewTests(ProfilesTestMixin, TestCase):
    def setUp(self):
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
        self.assertEqual(
            response.url,
            "/accounts/signup/?email=accepted@example.com",
        )
        self.assertEqual(
            self.client.session["invite_token"],
            str(invitation.token),
        )
        self.assertEqual(
            self.client.session["invite_email"],
            "accepted@example.com",
        )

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

        self.assertRedirects(response, reverse("dashboard"))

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
        self.assertTrue(response.context["seats_available"])

    def test_staff_is_redirected_from_seat_management(self):
        self.login(self.staff_user)

        response = self.client.get(reverse("seat_management"))

        self.assertRedirects(response, reverse("dashboard"))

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
        self.assertFalse(removed_profile.has_consented)
        reset_form.save.assert_called_once()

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
