# business/tests.py
import datetime as dt
import io
import json
import zipfile
from datetime import datetime
from decimal import Decimal
from unittest.mock import patch

from django.contrib import messages
from django.contrib.auth.models import AnonymousUser, User
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone, translation
from django.views import View

from attendance.models import (
    EmployeeLeaveYear,
    Leave,
    LeaveExpiryNotice,
    WorkingHours,
)
from billing.models import SubscriptionPlan
from legal.models import ConsentRecord
from profiles.models import Account, Invitation, UserProfile

from .forms import (
    BusinessDetailsForm,
    CompactDecimalField,
    EmployeeLeaveAgreementForm,
)
from .export import (
    CATEGORIES,
    SCHEMA_VERSION,
    _csv_cell,
    _get,
    get_schema,
)
from .models import BusinessDetails
from .utils import (
    OwnerRequiredMixin,
    TeamAdminRequiredMixin,
    owner_required,
    team_admin_required,
)


FAST_TEST_SETTINGS = override_settings(
    PASSWORD_HASHERS=[
        "django.contrib.auth.hashers.MD5PasswordHasher",
    ],
    SECURE_SSL_REDIRECT=False,
)


class BusinessTestMixin:
    password = "test-password"

    def make_account(self, *, name="Test GmbH", country="DE",
                     local_tax_id="12/345/67890"):
        account = Account.objects.create(
            subscription_plan=None,
            account_status=Account.Status.ACTIVE,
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
        account=None,
        role=UserProfile.Role.OWNER,
        first_name="Ada",
        last_name="Lovelace",
        is_active=True,
        initial_leave_days=Decimal("20.00"),
        annual_leave_days=Decimal("30.00"),
        created_at=None,
    ):
        user = User.objects.create_user(
            username=username,
            email=f"{username}@example.com",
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
        profile.subdivision = "BE"
        profile.has_consented = True
        profile.is_active = is_active
        profile.initial_leave_days = initial_leave_days
        profile.annual_leave_days = annual_leave_days
        profile.save()
        if created_at is not None:
            UserProfile.objects.filter(pk=profile.pk).update(
                created_at=created_at,
            )
            profile.refresh_from_db()
        return user, profile

    def login(self, user):
        self.client.force_login(user)

    def message_levels(self, response):
        return [m.level for m in get_messages(response.wsgi_request)]


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------

@FAST_TEST_SETTINGS
class BusinessDetailsModelTests(BusinessTestMixin, TestCase):
    def test_business_details_string_uses_name(self):
        account = Account.objects.create(account_status=Account.Status.ACTIVE)
        business = BusinessDetails.objects.create(
            account=account,
            name="Example Company",
        )

        self.assertEqual(str(business), "Example Company")

    def test_business_details_string_falls_back_when_name_empty(self):
        account = Account.objects.create(account_status=Account.Status.ACTIVE)
        business = BusinessDetails.objects.create(account=account, name="")

        self.assertEqual(str(business), f"Unnamed ({business.pk})")

    def test_business_details_are_ordered_by_name(self):
        first_account = Account.objects.create(
            account_status=Account.Status.ACTIVE)
        second_account = Account.objects.create(
            account_status=Account.Status.ACTIVE)
        zeta = BusinessDetails.objects.create(
            account=first_account,
            name="Zeta GmbH",
        )
        alpha = BusinessDetails.objects.create(
            account=second_account,
            name="Alpha GmbH",
        )

        self.assertEqual(list(BusinessDetails.objects.all()), [alpha, zeta])

    def test_country_defaults_to_germany(self):
        account = Account.objects.create(account_status=Account.Status.ACTIVE)
        business = BusinessDetails.objects.create(
            account=account, name="Default Country GmbH")

        self.assertEqual(business.country.code, "DE")

    def test_account_can_only_have_one_business_details(self):
        account = self.make_account()

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                BusinessDetails.objects.create(account=account, name="Second")

    def test_business_details_reachable_from_account(self):
        account = self.make_account(name="Related GmbH")

        self.assertEqual(account.business_details.name, "Related GmbH")

    def test_deleting_account_deletes_business_details(self):
        account = self.make_account()

        account.delete()

        self.assertEqual(BusinessDetails.objects.count(), 0)

    def test_local_tax_id_longer_than_20_characters_fails_validation(self):
        account = Account.objects.create(account_status=Account.Status.ACTIVE)
        business = BusinessDetails(
            account=account, name="Long Tax GmbH", local_tax_id="1" * 21)

        with self.assertRaises(ValidationError) as ctx:
            business.full_clean()

        self.assertIn("local_tax_id", ctx.exception.message_dict)

    def test_name_longer_than_80_characters_fails_validation(self):
        account = Account.objects.create(account_status=Account.Status.ACTIVE)
        business = BusinessDetails(
            account=account, name="N" * 81, local_tax_id="123")

        with self.assertRaises(ValidationError) as ctx:
            business.full_clean()

        self.assertIn("name", ctx.exception.message_dict)


# ---------------------------------------------------------------------------
# Admin
# ---------------------------------------------------------------------------

@FAST_TEST_SETTINGS
class BusinessDetailsAdminTests(BusinessTestMixin, TestCase):
    def setUp(self):
        self.alpha_account = self.make_account(name="Alpha GmbH")
        self.make_account(name="Beta AG")
        self.superuser = User.objects.create_superuser(
            "admin-root", "root@example.com", self.password)
        self.url = reverse("admin:business_businessdetails_changelist")

    def search(self, query):
        self.login(self.superuser)
        response = self.client.get(self.url, {"q": query})
        self.assertEqual(response.status_code, 200)
        return [
            business.name for business in response.context["cl"].result_list
        ]

    def test_search_by_name(self):
        self.assertEqual(self.search("alpha"), ["Alpha GmbH"])

    def test_search_by_account_id(self):
        self.assertEqual(
            self.search(str(self.alpha_account.pk)), ["Alpha GmbH"])


# ---------------------------------------------------------------------------
# Forms
# ---------------------------------------------------------------------------

@FAST_TEST_SETTINGS
class CompactDecimalFieldTests(TestCase):
    def test_prepare_value_removes_trailing_zeroes(self):
        field = CompactDecimalField(max_digits=5, decimal_places=2)

        self.assertEqual(field.prepare_value(Decimal("30.00")), "30")
        self.assertEqual(field.prepare_value(Decimal("12.50")), "12.5")
        self.assertEqual(field.prepare_value(Decimal("0.00")), "0")
        self.assertEqual(field.prepare_value(Decimal("100")), "100")

    def test_prepare_value_returns_invalid_input_unchanged(self):
        field = CompactDecimalField(max_digits=5, decimal_places=2)

        self.assertEqual(field.prepare_value("not-a-decimal"), "not-a-decimal")

    def test_prepare_value_returns_empty_values_unchanged(self):
        field = CompactDecimalField(max_digits=5, decimal_places=2)

        self.assertEqual(field.prepare_value(""), "")
        self.assertIsNone(field.prepare_value(None))


@FAST_TEST_SETTINGS
class BusinessDetailsFormTests(BusinessTestMixin, TestCase):
    def test_form_only_exposes_name_and_tax_id(self):
        form = BusinessDetailsForm()

        self.assertEqual(list(form.fields), ["name", "local_tax_id"])

    def test_form_accepts_valid_data(self):
        form = BusinessDetailsForm(data={
            "name": "Updated GmbH",
            "local_tax_id": "12/345/67890",
        })

        self.assertTrue(form.is_valid(), form.errors)

    def test_form_requires_name(self):
        form = BusinessDetailsForm(data={"name": "", "local_tax_id": "123"})

        self.assertFalse(form.is_valid())
        self.assertIn("name", form.errors)

    def test_form_allows_empty_local_tax_id(self):
        form = BusinessDetailsForm(data={"name": "GmbH", "local_tax_id": ""})

        self.assertTrue(form.is_valid(), form.errors)

    def test_form_rejects_whitespace_only_name(self):
        form = BusinessDetailsForm(data={
            "name": "   ", "local_tax_id": "123"})

        self.assertFalse(form.is_valid())
        self.assertIn("name", form.errors)

    def test_form_rejects_tax_id_longer_than_20_characters(self):
        form = BusinessDetailsForm(data={
            "name": "GmbH", "local_tax_id": "1" * 21})

        self.assertFalse(form.is_valid())
        self.assertIn("local_tax_id", form.errors)

    def test_form_rejects_name_longer_than_80_characters(self):
        form = BusinessDetailsForm(data={
            "name": "N" * 81, "local_tax_id": "123"})

        self.assertFalse(form.is_valid())
        self.assertIn("name", form.errors)

    def test_form_strips_surrounding_whitespace(self):
        form = BusinessDetailsForm(data={
            "name": "  Spacey GmbH  ", "local_tax_id": "  123  "})

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["name"], "Spacey GmbH")
        self.assertEqual(form.cleaned_data["local_tax_id"], "123")


@FAST_TEST_SETTINGS
class EmployeeLeaveAgreementFormTests(BusinessTestMixin, TestCase):
    def test_form_accepts_decimal_values(self):
        form = EmployeeLeaveAgreementForm(data={
            "initial_leave_days": "12.5",
            "annual_leave_days": "30",
        })

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(
            form.cleaned_data["initial_leave_days"], Decimal("12.50"))
        self.assertEqual(
            form.cleaned_data["annual_leave_days"], Decimal("30.00"))

    def test_form_accepts_zero(self):
        form = EmployeeLeaveAgreementForm(data={
            "initial_leave_days": "0",
            "annual_leave_days": "0",
        })

        self.assertTrue(form.is_valid(), form.errors)

    def test_form_rejects_negative_values(self):
        form = EmployeeLeaveAgreementForm(data={
            "initial_leave_days": "-1",
            "annual_leave_days": "-0.5",
        })

        self.assertFalse(form.is_valid())
        self.assertIn("initial_leave_days", form.errors)
        self.assertIn("annual_leave_days", form.errors)

    def test_form_rejects_non_numeric_values(self):
        form = EmployeeLeaveAgreementForm(data={
            "initial_leave_days": "abc",
            "annual_leave_days": "30",
        })

        self.assertFalse(form.is_valid())
        self.assertIn("initial_leave_days", form.errors)

    def test_form_accepts_only_whole_or_half_days(self):
        for value in ("12", "12.0", "12.5", "0.5"):
            with self.subTest(value=value):
                form = EmployeeLeaveAgreementForm(data={
                    "initial_leave_days": value,
                    "annual_leave_days": value,
                })
                self.assertTrue(form.is_valid(), form.errors)
        for value in ("12.3", "12.1", "0.9"):
            with self.subTest(value=value):
                form = EmployeeLeaveAgreementForm(data={
                    "initial_leave_days": value,
                    "annual_leave_days": value,
                })
                self.assertFalse(form.is_valid())
                for field in ("initial_leave_days", "annual_leave_days"):
                    self.assertEqual(
                        form.errors.as_data()[field][0].code, "half_days")

    def test_half_day_error_is_translated(self):
        with translation.override("en"):
            form = EmployeeLeaveAgreementForm(data={
                "initial_leave_days": "12.3",
                "annual_leave_days": "30",
            })
            self.assertEqual(
                form.errors["initial_leave_days"],
                ["Please enter whole or half days (e.g. 12 or 12.5)."],
            )

    def test_view_rejects_a_value_that_is_not_a_half_day(self):
        account = self.make_account()
        owner_user, _ = self.make_user_profile("half-owner", account=account)
        _, staff = self.make_user_profile(
            "half-staff", account=account, role=UserProfile.Role.STAFF)
        self.login(owner_user)

        response = self.client.post(
            reverse("employee-leave-agreement", args=[staff.pk]),
            {"initial_leave_days": "12.3", "annual_leave_days": "30"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("initial_leave_days", response.context["form"].errors)
        staff.refresh_from_db()
        self.assertEqual(staff.initial_leave_days, Decimal("20.00"))

    def test_form_rejects_more_than_one_decimal_place(self):
        form = EmployeeLeaveAgreementForm(data={
            "initial_leave_days": "12.25",
            "annual_leave_days": "30",
        })

        self.assertFalse(form.is_valid())
        self.assertIn("initial_leave_days", form.errors)

    def test_form_rejects_more_than_four_digits(self):
        form = EmployeeLeaveAgreementForm(data={
            "initial_leave_days": "1000.0",
            "annual_leave_days": "999.5",
        })

        self.assertFalse(form.is_valid())
        self.assertIn("initial_leave_days", form.errors)
        self.assertNotIn("annual_leave_days", form.errors)

    def test_form_requires_both_fields(self):
        form = EmployeeLeaveAgreementForm(data={})

        self.assertFalse(form.is_valid())
        self.assertIn("initial_leave_days", form.errors)
        self.assertIn("annual_leave_days", form.errors)

    def test_widgets_use_half_day_step(self):
        form = EmployeeLeaveAgreementForm()

        self.assertEqual(
            form.fields["initial_leave_days"].widget.attrs["step"], "0.5")
        self.assertEqual(
            form.fields["annual_leave_days"].widget.attrs["step"], "0.5")

    def test_unbound_form_compacts_initial_values(self):
        form = EmployeeLeaveAgreementForm(initial={
            "initial_leave_days": Decimal("20.00"),
            "annual_leave_days": Decimal("30.50"),
        })

        self.assertEqual(form.initial["initial_leave_days"], "20")
        self.assertEqual(form.initial["annual_leave_days"], "30.5")

    def test_form_with_instance_compacts_instance_values(self):
        account = self.make_account()
        _, profile = self.make_user_profile(
            "form-instance", account=account,
            initial_leave_days=Decimal("12.50"),
            annual_leave_days=Decimal("28.00"),
        )

        form = EmployeeLeaveAgreementForm(instance=profile)

        self.assertEqual(form.initial["initial_leave_days"], "12.5")
        self.assertEqual(form.initial["annual_leave_days"], "28")

    def test_form_saves_to_user_profile(self):
        account = self.make_account()
        _, profile = self.make_user_profile("form-save", account=account)

        form = EmployeeLeaveAgreementForm(
            data={"initial_leave_days": "5", "annual_leave_days": "24.5"},
            instance=profile,
        )
        self.assertTrue(form.is_valid(), form.errors)
        form.save()

        profile.refresh_from_db()
        self.assertEqual(profile.initial_leave_days, Decimal("5.00"))
        self.assertEqual(profile.annual_leave_days, Decimal("24.50"))


# ---------------------------------------------------------------------------
# Utils (owner_required / OwnerRequiredMixin)
# ---------------------------------------------------------------------------

@FAST_TEST_SETTINGS
class OwnerAccessUtilityTests(BusinessTestMixin, TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.account = self.make_account()

    def test_owner_required_allows_owner(self):
        owner_user, _ = self.make_user_profile(
            "utility-owner",
            account=self.account,
            role=UserProfile.Role.OWNER,
        )
        request = self.factory.get("/business/dashboard/")
        request.user = owner_user

        @owner_required
        def view(request):
            return "allowed"

        self.assertEqual(view(request), "allowed")

    def test_owner_required_redirects_staff(self):
        staff_user, _ = self.make_user_profile(
            "utility-staff",
            account=self.account,
            role=UserProfile.Role.STAFF,
        )
        request = self.factory.get("/business/dashboard/")
        request.user = staff_user

        @owner_required
        def view(request):
            return "allowed"

        response = view(request)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("dashboard"))

    def test_owner_required_preserves_view_name(self):
        @owner_required
        def my_view(request):
            return "ok"

        self.assertEqual(my_view.__name__, "my_view")

    def test_owner_required_mixin_allows_owner(self):
        owner_user, _ = self.make_user_profile(
            "mixin-owner",
            account=self.account,
            role=UserProfile.Role.OWNER,
        )
        request = self.factory.get("/business/dashboard/")
        request.user = owner_user

        class OwnerOnlyView(OwnerRequiredMixin, View):
            def get(self, request):
                return "allowed"

        self.assertEqual(OwnerOnlyView.as_view()(request), "allowed")

    def test_owner_required_mixin_redirects_staff(self):
        staff_user, _ = self.make_user_profile(
            "mixin-staff",
            account=self.account,
            role=UserProfile.Role.STAFF,
        )
        request = self.factory.get("/business/dashboard/")
        request.user = staff_user

        class OwnerOnlyView(OwnerRequiredMixin, View):
            def get(self, request):
                return "allowed"

        response = OwnerOnlyView.as_view()(request)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("dashboard"))

    def test_owner_required_mixin_redirects_anonymous_to_login(self):
        request = self.factory.get("/business/dashboard/")
        request.user = AnonymousUser()

        class OwnerOnlyView(OwnerRequiredMixin, View):
            def get(self, request):
                return "allowed"

        response = OwnerOnlyView.as_view()(request)

        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response.url)

    def run_view(self, decorator, user):
        request = self.factory.get("/attendance/team-calendar/")
        request.user = user

        @decorator
        def view(request):
            return "allowed"

        return view(request)

    def test_owner_required_redirects_admin(self):
        admin_user, _ = self.make_user_profile(
            "utility-admin", account=self.account,
            role=UserProfile.Role.ADMIN)

        response = self.run_view(owner_required, admin_user)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("dashboard"))

    def test_owner_required_sends_anonymous_to_login(self):
        response = self.run_view(owner_required, AnonymousUser())

        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response.url)

    def test_team_admin_required_allows_owner_and_admin(self):
        for role in (UserProfile.Role.OWNER, UserProfile.Role.ADMIN):
            with self.subTest(role=role):
                user, _ = self.make_user_profile(
                    f"team-{role}", account=self.account, role=role)

                self.assertEqual(
                    self.run_view(team_admin_required, user), "allowed")

    def test_team_admin_required_redirects_staff(self):
        staff_user, _ = self.make_user_profile(
            "team-staff", account=self.account, role=UserProfile.Role.STAFF)

        response = self.run_view(team_admin_required, staff_user)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("dashboard"))

    def test_team_admin_required_sends_anonymous_to_login(self):
        response = self.run_view(team_admin_required, AnonymousUser())

        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response.url)

    def test_team_admin_required_preserves_view_name(self):
        @team_admin_required
        def my_view(request):
            return "ok"

        self.assertEqual(my_view.__name__, "my_view")

    def test_team_admin_mixin_allows_admin_and_redirects_staff(self):
        class TeamView(TeamAdminRequiredMixin, View):
            def get(self, request):
                return "allowed"

        admin_user, _ = self.make_user_profile(
            "mixin-admin", account=self.account,
            role=UserProfile.Role.ADMIN)
        staff_user, _ = self.make_user_profile(
            "mixin-team-staff", account=self.account,
            role=UserProfile.Role.STAFF)

        request = self.factory.get("/attendance/team-calendar/")
        request.user = admin_user
        self.assertEqual(TeamView.as_view()(request), "allowed")

        request.user = staff_user
        response = TeamView.as_view()(request)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("dashboard"))


@FAST_TEST_SETTINGS
class AdminAccessTests(BusinessTestMixin, TestCase):
    """Which pages an admin may open: team pages yes, owner pages no."""

    def setUp(self):
        cache.clear()
        self.account = self.make_account()
        self.owner_user, self.owner_profile = self.make_user_profile(
            "acc-owner", account=self.account, role=UserProfile.Role.OWNER)
        self.admin_user, self.admin_profile = self.make_user_profile(
            "acc-admin", account=self.account, role=UserProfile.Role.ADMIN)
        _, self.other_admin_profile = self.make_user_profile(
            "acc-admin-2", account=self.account,
            role=UserProfile.Role.ADMIN)
        self.staff_user, self.staff_profile = self.make_user_profile(
            "acc-staff", account=self.account, role=UserProfile.Role.STAFF)

    def owner_urls(self):
        invitation = Invitation.objects.create(
            account=self.account, invited_by=self.owner_profile,
            email="new@example.com")
        return [
            reverse("business_dashboard"),
            reverse("business_details"),
            reverse("export_data"),
            reverse("account_settings"),
            reverse("seat_management"),
            reverse("revoke_invite", args=[invitation.token]),
            reverse("remove_employee", args=[self.staff_profile.pk]),
            reverse("billing"),
            reverse("complete"),
            reverse("billing_portal"),
            reverse("cancel_subscription"),
            reverse("change_plan"),
        ]

    def test_admin_and_staff_are_redirected_from_owner_pages(self):
        for user in (self.admin_user, self.staff_user):
            self.login(user)
            for url in self.owner_urls():
                with self.subTest(user=user.username, url=url):
                    for method in (self.client.get, self.client.post):
                        response = method(url)
                        self.assertRedirects(
                            response, reverse("dashboard"),
                            fetch_redirect_response=False)

        self.staff_profile.refresh_from_db()
        self.assertTrue(self.staff_profile.is_active)

    def test_leave_agreement_list_is_open_to_admin_with_staff_editable(self):
        self.login(self.admin_user)

        response = self.client.get(reverse("leave_agreements"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["leave_agreements_list"]), 4)
        self.assertEqual(
            response.context["editable_ids"], {self.staff_profile.pk})

    def test_owner_may_edit_every_leave_agreement(self):
        self.login(self.owner_user)

        response = self.client.get(reverse("leave_agreements"))

        self.assertEqual(
            response.context["editable_ids"],
            {self.owner_profile.pk, self.admin_profile.pk,
             self.other_admin_profile.pk, self.staff_profile.pk},
        )

    def test_admin_can_edit_staff_leave_agreement(self):
        self.login(self.admin_user)

        response = self.client.post(
            reverse("employee-leave-agreement",
                    args=[self.staff_profile.pk]),
            {"initial_leave_days": "10", "annual_leave_days": "28"},
        )

        self.assertRedirects(response, reverse("leave_agreements"))
        self.staff_profile.refresh_from_db()
        self.assertEqual(self.staff_profile.annual_leave_days, Decimal("28"))

    def test_admin_cannot_edit_own_other_admin_or_owner_agreement(self):
        self.login(self.admin_user)

        for profile in (self.admin_profile, self.other_admin_profile,
                        self.owner_profile):
            with self.subTest(profile=profile.user.username):
                url = reverse("employee-leave-agreement", args=[profile.pk])

                self.assertEqual(self.client.get(url).status_code, 404)
                response = self.client.post(
                    url,
                    {"initial_leave_days": "10", "annual_leave_days": "99"},
                )
                self.assertEqual(response.status_code, 404)
                profile.refresh_from_db()
                self.assertEqual(profile.annual_leave_days, Decimal("30.00"))

    def test_staff_cannot_open_leave_agreements(self):
        self.login(self.staff_user)

        response = self.client.get(reverse("leave_agreements"))

        self.assertRedirects(response, reverse("dashboard"))


# ---------------------------------------------------------------------------
# Views: business dashboard + business details
# ---------------------------------------------------------------------------

@FAST_TEST_SETTINGS
class BusinessDashboardViewTests(BusinessTestMixin, TestCase):
    def setUp(self):
        self.account = self.make_account()
        self.owner_user, _ = self.make_user_profile(
            "dash-owner", account=self.account,
            role=UserProfile.Role.OWNER,
        )
        self.staff_user, _ = self.make_user_profile(
            "dash-staff", account=self.account,
            role=UserProfile.Role.STAFF,
        )

    def test_requires_login(self):
        response = self.client.get(reverse("business_dashboard"))

        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response["Location"])

    def test_staff_is_redirected(self):
        self.login(self.staff_user)

        response = self.client.get(reverse("business_dashboard"))

        self.assertRedirects(
            response, reverse("dashboard"), fetch_redirect_response=False)

    def test_owner_can_view_dashboard(self):
        self.login(self.owner_user)

        response = self.client.get(reverse("business_dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["account"], self.account)
        self.assertTemplateUsed(response, "business/business_dashboard.html")


@FAST_TEST_SETTINGS
class BusinessDetailsViewTests(BusinessTestMixin, TestCase):
    def setUp(self):
        self.account = self.make_account()
        self.owner_user, self.owner_profile = self.make_user_profile(
            "details-owner",
            account=self.account,
            role=UserProfile.Role.OWNER,
        )
        self.staff_user, self.staff_profile = self.make_user_profile(
            "details-staff",
            account=self.account,
            role=UserProfile.Role.STAFF,
        )
        self.url = reverse("business_details")

    def test_requires_login(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response["Location"])

    def test_staff_is_redirected_on_get(self):
        self.login(self.staff_user)

        response = self.client.get(self.url)

        self.assertRedirects(
            response, reverse("dashboard"), fetch_redirect_response=False)

    def test_superuser_without_account_is_redirected_to_onboarding(self):
        # Superusers skip OnboardingMiddleware, so this reaches the view.
        UserProfile.objects.filter(pk=self.owner_profile.pk).update(
            account=None)
        User.objects.filter(pk=self.owner_user.pk).update(is_superuser=True)
        self.login(self.owner_user)

        response = self.client.get(self.url)

        self.assertRedirects(
            response, reverse("onboarding"), fetch_redirect_response=False)
        self.assertEqual(BusinessDetails.objects.count(), 1)

    @patch("business.views.sync_customer_tax_id")
    def test_staff_cannot_update_business_details(self, mock_sync):
        self.login(self.staff_user)

        response = self.client.post(self.url, {
            "name": "Hacked GmbH",
            "local_tax_id": "999",
        })

        self.assertRedirects(
            response, reverse("dashboard"), fetch_redirect_response=False)
        self.account.business_details.refresh_from_db()
        self.assertEqual(self.account.business_details.name, "Test GmbH")
        mock_sync.assert_not_called()

    def test_owner_can_view_existing_business_details_form(self):
        self.login(self.owner_user)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "business/business_details.html")
        self.assertIsInstance(
            response.context["business_form"], BusinessDetailsForm)
        self.assertEqual(
            response.context["business_form"].instance,
            self.account.business_details,
        )

    def test_get_prefills_form_with_current_values(self):
        self.login(self.owner_user)

        response = self.client.get(self.url)

        form = response.context["business_form"]
        self.assertEqual(form.initial["name"], "Test GmbH")
        self.assertEqual(form.initial["local_tax_id"], "12/345/67890")

    def test_view_creates_missing_business_details(self):
        self.account.business_details.delete()
        self.login(self.owner_user)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(
            BusinessDetails.objects.filter(account=self.account).exists()
        )

    @patch("business.views.sync_customer_tax_id")
    def test_owner_can_update_business_details(self, mock_sync):
        self.login(self.owner_user)

        response = self.client.post(self.url, {
            "name": "Updated GmbH",
            "local_tax_id": "98/765/43210",
        })

        business = BusinessDetails.objects.get(account=self.account)
        self.assertRedirects(
            response, reverse("dashboard"), fetch_redirect_response=False)
        self.assertEqual(business.name, "Updated GmbH")
        self.assertEqual(business.local_tax_id, "98/765/43210")
        self.assertIn(messages.SUCCESS, self.message_levels(response))

    @patch("business.views.sync_customer_tax_id")
    def test_successful_update_syncs_tax_id_with_stripe(self, mock_sync):
        self.login(self.owner_user)

        self.client.post(self.url, {
            "name": "Updated GmbH",
            "local_tax_id": "98/765/43210",
        })

        mock_sync.assert_called_once_with(self.account)

    @patch("business.views.sync_customer_tax_id")
    def test_update_strips_whitespace(self, mock_sync):
        self.login(self.owner_user)

        self.client.post(self.url, {
            "name": "  Trimmed GmbH  ",
            "local_tax_id": "  123  ",
        })

        business = BusinessDetails.objects.get(account=self.account)
        self.assertEqual(business.name, "Trimmed GmbH")
        self.assertEqual(business.local_tax_id, "123")

    @patch("business.views.sync_customer_tax_id")
    def test_invalid_post_rerenders_form_with_errors(self, mock_sync):
        self.login(self.owner_user)

        response = self.client.post(self.url, {
            "name": "",
            "local_tax_id": "1" * 21,
        })

        self.assertEqual(response.status_code, 200)
        form = response.context["business_form"]
        self.assertIn("name", form.errors)
        self.assertIn("local_tax_id", form.errors)
        self.assertIn(messages.ERROR, self.message_levels(response))

    @patch("business.views.sync_customer_tax_id")
    def test_invalid_post_does_not_save_or_sync(self, mock_sync):
        self.login(self.owner_user)

        self.client.post(self.url, {"name": "", "local_tax_id": "123"})

        business = BusinessDetails.objects.get(account=self.account)
        self.assertEqual(business.name, "Test GmbH")
        mock_sync.assert_not_called()

    @patch("business.views.sync_customer_tax_id")
    def test_owner_only_updates_own_account(self, mock_sync):
        other_account = self.make_account(name="Other GmbH")
        self.login(self.owner_user)

        self.client.post(self.url, {
            "name": "Updated GmbH",
            "local_tax_id": "123",
        })

        other_account.business_details.refresh_from_db()
        self.assertEqual(other_account.business_details.name, "Other GmbH")


# ---------------------------------------------------------------------------
# Views: leave agreements
# ---------------------------------------------------------------------------

@FAST_TEST_SETTINGS
class LeaveAgreementListViewTests(BusinessTestMixin, TestCase):
    def setUp(self):
        self.account = self.make_account()
        self.owner_user, self.owner_profile = self.make_user_profile(
            "agreement-owner",
            account=self.account,
            role=UserProfile.Role.OWNER,
            first_name="Owner",
            last_name="User",
        )
        self.staff_user, self.staff_profile = self.make_user_profile(
            "agreement-staff",
            account=self.account,
            role=UserProfile.Role.STAFF,
            first_name="Staff",
            last_name="Active",
        )
        self.inactive_user, self.inactive_profile = self.make_user_profile(
            "agreement-inactive",
            account=self.account,
            role=UserProfile.Role.STAFF,
            first_name="Inactive",
            last_name="Staff",
            is_active=False,
        )
        other_account = self.make_account(name="Other GmbH")
        _, self.other_profile = self.make_user_profile(
            "agreement-other",
            account=other_account,
            role=UserProfile.Role.STAFF,
        )
        self.url = reverse("leave_agreements")

    def test_requires_login(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response["Location"])

    def test_staff_is_redirected(self):
        self.login(self.staff_user)

        response = self.client.get(self.url)

        self.assertRedirects(
            response, reverse("dashboard"), fetch_redirect_response=False)

    def test_owner_sees_active_profiles_from_own_account_ordered_by_name(self):
        self.login(self.owner_user)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "business/leave_agreements.html")
        self.assertEqual(
            list(response.context["leave_agreements_list"]),
            [self.owner_profile, self.staff_profile],
        )

    def test_owner_does_not_see_inactive_or_other_account_profiles(self):
        self.login(self.owner_user)

        response = self.client.get(self.url)

        profiles = response.context["leave_agreements_list"]
        self.assertNotIn(self.inactive_profile, profiles)
        self.assertNotIn(self.other_profile, profiles)

    def test_admin_without_account_sees_no_profiles(self):
        # e.g. an admin whose account was deleted in the Django admin
        # (UserProfile.account is SET_NULL): must not list the profiles
        # of other users that have no account either.
        _, unlinked_profile = self.make_user_profile(
            "agreement-unlinked", account=None, first_name="Unlinked")
        orphan_user, _ = self.make_user_profile(
            "agreement-orphan-admin",
            account=None,
            role=UserProfile.Role.ADMIN,
        )
        self.login(orphan_user)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["leave_agreements_list"]), [])
        self.assertNotContains(response, unlinked_profile.first_name)


@FAST_TEST_SETTINGS
class EmployeeLeaveAgreementUpdateViewTests(BusinessTestMixin, TestCase):
    def setUp(self):
        self.account = self.make_account()
        self.owner_user, self.owner_profile = self.make_user_profile(
            "update-owner",
            account=self.account,
            role=UserProfile.Role.OWNER,
            first_name="Owner",
            last_name="User",
        )
        self.staff_user, self.staff_profile = self.make_user_profile(
            "update-staff",
            account=self.account,
            role=UserProfile.Role.STAFF,
            first_name="Staff",
            last_name="Active",
        )
        _, self.inactive_profile = self.make_user_profile(
            "update-inactive",
            account=self.account,
            role=UserProfile.Role.STAFF,
            is_active=False,
        )
        other_account = self.make_account(name="Other GmbH")
        _, self.other_profile = self.make_user_profile(
            "update-other",
            account=other_account,
            role=UserProfile.Role.STAFF,
        )

    def url_for(self, profile):
        return reverse("employee-leave-agreement", args=[profile.pk])

    def test_requires_login(self):
        response = self.client.get(self.url_for(self.staff_profile))

        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response["Location"])

    def test_staff_is_redirected(self):
        self.login(self.staff_user)

        response = self.client.get(self.url_for(self.staff_profile))

        self.assertRedirects(
            response, reverse("dashboard"), fetch_redirect_response=False)

    def test_staff_cannot_update_own_agreement(self):
        self.login(self.staff_user)

        self.client.post(self.url_for(self.staff_profile), {
            "initial_leave_days": "99",
            "annual_leave_days": "99",
        })

        self.staff_profile.refresh_from_db()
        self.assertEqual(self.staff_profile.annual_leave_days,
                         Decimal("30.00"))

    def test_owner_can_view_employee_leave_agreement_form(self):
        self.login(self.owner_user)

        response = self.client.get(self.url_for(self.staff_profile))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(
            response, "business/employee_leave_agreement.html")
        self.assertEqual(response.context["object"], self.staff_profile)
        self.assertIsInstance(
            response.context["form"], EmployeeLeaveAgreementForm)

    def test_owner_cannot_view_other_account_profile(self):
        self.login(self.owner_user)

        response = self.client.get(self.url_for(self.other_profile))

        self.assertEqual(response.status_code, 404)

    def test_owner_cannot_update_other_account_profile(self):
        self.login(self.owner_user)

        response = self.client.post(self.url_for(self.other_profile), {
            "initial_leave_days": "10",
            "annual_leave_days": "20",
        })

        self.assertEqual(response.status_code, 404)
        self.other_profile.refresh_from_db()
        self.assertEqual(self.other_profile.initial_leave_days,
                         Decimal("20.00"))

    def test_owner_cannot_view_inactive_profile(self):
        self.login(self.owner_user)

        response = self.client.get(self.url_for(self.inactive_profile))

        self.assertEqual(response.status_code, 404)

    def test_owner_cannot_update_inactive_profile(self):
        self.login(self.owner_user)

        response = self.client.post(self.url_for(self.inactive_profile), {
            "initial_leave_days": "10",
            "annual_leave_days": "20",
        })

        self.assertEqual(response.status_code, 404)
        self.inactive_profile.refresh_from_db()
        self.assertEqual(self.inactive_profile.initial_leave_days,
                         Decimal("20.00"))

    def test_owner_can_update_own_agreement(self):
        self.login(self.owner_user)

        response = self.client.post(self.url_for(self.owner_profile), {
            "initial_leave_days": "5",
            "annual_leave_days": "26",
        })

        self.assertRedirects(response, reverse("leave_agreements"))
        self.owner_profile.refresh_from_db()
        self.assertEqual(self.owner_profile.annual_leave_days,
                         Decimal("26.00"))

    def test_successful_update_shows_success_message(self):
        self.login(self.owner_user)

        response = self.client.post(self.url_for(self.staff_profile), {
            "initial_leave_days": "10",
            "annual_leave_days": "25",
        })

        self.assertIn(messages.SUCCESS, self.message_levels(response))

    def set_created_at(self, profile, created_at):
        UserProfile.objects.filter(pk=profile.pk).update(
            created_at=created_at)
        profile.refresh_from_db()

    def test_update_changes_this_and_later_years_but_keeps_past_years(self):
        this_year = timezone.localdate().year
        self.set_created_at(
            self.staff_profile,
            timezone.make_aware(datetime(this_year - 2, 6, 1, 12, 0)))
        past_years = [
            EmployeeLeaveYear.objects.create(
                user_profile=self.staff_profile, year=year,
                entitlement_days=Decimal("1.00"))
            for year in (this_year - 2, this_year - 1)
        ]
        current_and_next = [
            EmployeeLeaveYear.objects.create(
                user_profile=self.staff_profile, year=year,
                entitlement_days=Decimal("1.00"))
            for year in (this_year, this_year + 1)
        ]
        self.login(self.owner_user)

        response = self.client.post(self.url_for(self.staff_profile), {
            "initial_leave_days": "12.5",
            "annual_leave_days": "28",
        })

        self.assertRedirects(response, reverse("leave_agreements"))
        self.staff_profile.refresh_from_db()
        self.assertEqual(self.staff_profile.initial_leave_days,
                         Decimal("12.50"))
        self.assertEqual(self.staff_profile.annual_leave_days,
                         Decimal("28.00"))
        for leave_year in past_years:
            leave_year.refresh_from_db()
            self.assertEqual(leave_year.entitlement_days, Decimal("1.00"))
        for leave_year in current_and_next:
            leave_year.refresh_from_db()
            self.assertEqual(leave_year.entitlement_days, Decimal("28.00"))

    def test_update_fills_missing_past_years_with_the_previous_agreement(self):
        # Without this, a later calculation would create the missing rows
        # with the new agreement, changing the past after all.
        this_year = timezone.localdate().year
        self.set_created_at(
            self.staff_profile,
            timezone.make_aware(datetime(this_year - 2, 6, 1, 12, 0)))
        self.login(self.owner_user)

        self.client.post(self.url_for(self.staff_profile), {
            "initial_leave_days": "5",
            "annual_leave_days": "28",
        })

        entitlements = dict(EmployeeLeaveYear.objects.filter(
            user_profile=self.staff_profile,
        ).values_list("year", "entitlement_days"))
        # Previous agreement: 20 days in the first year, 30 after that.
        self.assertEqual(entitlements, {
            this_year - 2: Decimal("20.00"),
            this_year - 1: Decimal("30.00"),
        })

    def test_first_year_is_determined_in_local_time(self):
        # 23:30 UTC on 31 Dec is already 1 Jan in Europe/Berlin, so the
        # profile's first year is this year, and this year's row gets the
        # initial days, not the annual ones.
        this_year = timezone.localdate().year
        self.set_created_at(
            self.staff_profile,
            datetime(this_year - 1, 12, 31, 23, 30, tzinfo=dt.timezone.utc))
        current_year = EmployeeLeaveYear.objects.create(
            user_profile=self.staff_profile, year=this_year,
            entitlement_days=Decimal("1.00"),
        )
        self.login(self.owner_user)

        self.client.post(self.url_for(self.staff_profile), {
            "initial_leave_days": "12",
            "annual_leave_days": "28",
        })

        current_year.refresh_from_db()
        self.assertEqual(current_year.entitlement_days, Decimal("12.00"))
        # No past year exists for a profile that started this year.
        self.assertFalse(EmployeeLeaveYear.objects.filter(
            user_profile=self.staff_profile, year__lt=this_year).exists())

    def test_update_does_not_touch_other_employees_leave_years(self):
        other_staff_user, other_staff = self.make_user_profile(
            "update-staff-2", account=self.account,
            role=UserProfile.Role.STAFF,
        )
        untouched = EmployeeLeaveYear.objects.create(
            user_profile=other_staff, year=2026,
            entitlement_days=Decimal("7.00"),
        )
        self.login(self.owner_user)

        self.client.post(self.url_for(self.staff_profile), {
            "initial_leave_days": "10",
            "annual_leave_days": "25",
        })

        untouched.refresh_from_db()
        self.assertEqual(untouched.entitlement_days, Decimal("7.00"))

    def test_update_does_not_create_this_years_row(self):
        # The current year's row is created on the next calculation, with
        # the new agreement; only missing past years are filled in now.
        self.login(self.owner_user)

        response = self.client.post(self.url_for(self.staff_profile), {
            "initial_leave_days": "10",
            "annual_leave_days": "25",
        })

        self.assertRedirects(response, reverse("leave_agreements"))
        self.assertEqual(
            EmployeeLeaveYear.objects.filter(
                user_profile=self.staff_profile,
            ).count(),
            0,
        )

    def test_invalid_post_rerenders_form(self):
        self.login(self.owner_user)

        response = self.client.post(self.url_for(self.staff_profile), {
            "initial_leave_days": "not-a-number",
            "annual_leave_days": "25",
        })

        self.assertEqual(response.status_code, 200)
        self.assertIn("initial_leave_days", response.context["form"].errors)

    def test_invalid_post_does_not_change_profile_or_leave_years(self):
        leave_year = EmployeeLeaveYear.objects.create(
            user_profile=self.staff_profile, year=2026,
            entitlement_days=Decimal("1.00"),
        )
        self.login(self.owner_user)

        self.client.post(self.url_for(self.staff_profile), {
            "initial_leave_days": "-5",
            "annual_leave_days": "25",
        })

        self.staff_profile.refresh_from_db()
        leave_year.refresh_from_db()
        self.assertEqual(self.staff_profile.initial_leave_days,
                         Decimal("20.00"))
        self.assertEqual(leave_year.entitlement_days, Decimal("1.00"))


# ---------------------------------------------------------------------------
# Data export
# ---------------------------------------------------------------------------

@FAST_TEST_SETTINGS
class ExportDataTests(BusinessTestMixin, TestCase):
    url_name = "export_data"

    def setUp(self):
        cache.clear()  # django-ratelimit counters live in the cache
        self.plan = SubscriptionPlan.objects.create(
            plan_key="micro", display_name="Mikro", price_eur=Decimal("9.00"),
            max_seats=3, stripe_price_id="price_secret_123")
        self.account = self.make_account(name="Alpha GmbH")
        self.account.subscription_plan = self.plan
        self.account.stripe_customer_id = "cus_SECRET_CUSTOMER"
        self.account.stripe_subscription_id = "sub_SECRET_SUBSCRIPTION"
        self.account.save()
        self.owner_user, self.owner = self.make_user_profile(
            "owner", account=self.account, first_name="=cmd",
            annual_leave_days=Decimal("-2.50"))
        self.staff_user, self.staff = self.make_user_profile(
            "staff", account=self.account, role=UserProfile.Role.STAFF)

        self.other_account = self.make_account(name="Beta Konkurrenz AG")
        self.other_user, self.other = self.make_user_profile(
            "other", account=self.other_account, first_name="Zebulon")

        for profile, day in ((self.owner, 1), (self.other, 2)):
            WorkingHours.objects.create(
                user_profile=profile, workday=dt.date(2026, 3, day),
                time_arrived=dt.time(8, 0), time_departed=dt.time(16, 30),
                lunch_duration_minutes=30)
            Leave.objects.create(
                user_profile=profile, category=Leave.Category.ANNUAL,
                date_start=dt.date(2026, 4, 1), date_end=dt.date(2026, 4, 2))
            EmployeeLeaveYear.objects.create(
                user_profile=profile, year=2026,
                entitlement_days=Decimal("30"),
                remaining_days=Decimal("-1.50"))
            ConsentRecord.objects.create(
                user_profile=profile, document_type="agb",
                document_hash="a" * 64, document_url="/agb/",
                ip_address="203.0.113.77", user_agent="SecretBrowser/9.9")
        self.invitation = Invitation.objects.create(
            account=self.account, invited_by=self.owner,
            email="new@example.com")
        self.notice = LeaveExpiryNotice.objects.create(
            user_profile=self.staff, deadline=dt.date(2027, 3, 31),
            informed_on=dt.date(2026, 10, 15), confirmed_by=self.owner)
        LeaveExpiryNotice.objects.create(
            user_profile=self.other, deadline=dt.date(2026, 3, 31),
            informed_on=dt.date(2026, 3, 2))

    def download(self, user=None):
        if user is not None:
            self.login(user)
        return self.client.get(reverse(self.url_name))

    def read_zip(self, response):
        archive = zipfile.ZipFile(io.BytesIO(response.content))
        return {name: archive.read(name) for name in archive.namelist()}

    def test_zip_contains_exactly_the_expected_files(self):
        response = self.download(self.owner_user)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/zip")
        self.assertEqual(response["Cache-Control"], "no-store")
        self.assertIn("attachment; filename=\"tagesmappe-export-",
                      response["Content-Disposition"])
        expected = (
            {"README.txt", "data.json", "schema.json"}
            | {f"{c.key}.csv" for c in CATEGORIES}
        )
        self.assertEqual(set(self.read_zip(response)), expected)

    def test_csv_is_utf8_bom_with_semicolon_header(self):
        files = self.read_zip(self.download(self.owner_user))

        raw = files["working_hours.csv"]
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        header = raw.decode("utf-8-sig").splitlines()[0]
        self.assertEqual(header, ";".join(
            f.name for f in next(
                c for c in CATEGORIES if c.key == "working_hours").fields))

    def test_data_is_scoped_to_the_owners_account(self):
        files = self.read_zip(self.download(self.owner_user))

        joined = b"\n".join(files.values()).decode("utf-8-sig")
        for forbidden in ("Zebulon", "other@example.com",
                          "Beta Konkurrenz", "2026-03-02"):
            self.assertNotIn(forbidden, joined)
        data = json.loads(files["data.json"])["data"]
        self.assertEqual(len(data["business_details"]), 1)
        self.assertEqual(data["business_details"][0]["name"], "Alpha GmbH")
        profile_ids = {p["id"] for p in data["profiles"]}
        self.assertEqual(profile_ids, {self.owner.pk, self.staff.pk})
        for key in ("working_hours", "leave", "leave_year_balances",
                    "consent_records"):
            self.assertEqual(len(data[key]), 1, key)
            self.assertEqual(data[key][0]["profile_id"]
                             if "profile_id" in data[key][0] else None,
                             self.owner.pk)
        for key in ("subdivision_history", "work_weekends_history"):
            self.assertTrue(data[key], key)
            self.assertLessEqual(
                {row["profile_id"] for row in data[key]},
                {self.owner.pk, self.staff.pk},
                key,
            )
        self.assertEqual(
            [row["email"] for row in data["invitations"]],
            ["new@example.com"],
        )

    def test_leave_expiry_notices_are_exported(self):
        files = self.read_zip(self.download(self.owner_user))

        data = json.loads(files["data.json"])["data"]
        self.assertEqual(len(data["leave_expiry_notices"]), 1)
        row = data["leave_expiry_notices"][0]
        self.assertEqual(row["profile_id"], self.staff.pk)
        self.assertEqual(row["deadline"], "2027-03-31")
        self.assertEqual(row["informed_on"], "2026-10-15")
        self.assertEqual(row["confirmed_by_profile_id"], self.owner.pk)
        self.assertIsNone(row["withdrawn_at"])

    def test_leave_year_balances_include_the_year_end_expiry(self):
        files = self.read_zip(self.download(self.owner_user))

        data = json.loads(files["data.json"])["data"]
        self.assertIn("year_end_expired_days",
                      data["leave_year_balances"][0])
        balances = files["leave_year_balances.csv"].decode("utf-8-sig")
        self.assertIn("year_end_expired_days", balances.splitlines()[0])

    def test_formula_prefix_for_text_but_not_for_numbers(self):
        files = self.read_zip(self.download(self.owner_user))

        profiles = files["profiles.csv"].decode("utf-8-sig")
        self.assertIn(";'=cmd;", profiles)
        self.assertIn(";-2.5;", profiles)
        self.assertNotIn("'-2.5", profiles)
        balances = files["leave_year_balances.csv"].decode("utf-8-sig")
        self.assertIn(";-1.5;", balances)
        self.assertNotIn("'-1.5", balances)
        # JSON keeps the raw value, only CSV is protected.
        data = json.loads(files["data.json"])["data"]
        owner_row = next(p for p in data["profiles"]
                         if p["id"] == self.owner.pk)
        self.assertEqual(owner_row["first_name"], "=cmd")

    def test_formats_dates_booleans_and_empty_cells(self):
        files = self.read_zip(self.download(self.owner_user))

        hours = files["working_hours.csv"].decode("utf-8-sig")
        # locked: March 2026 is over and start and end are recorded
        self.assertIn("2026-03-01;08:00;16:30;30;true;", hours)
        leave = files["leave.csv"].decode("utf-8-sig")
        # approved_by / approved_at are empty cells
        self.assertIn(";2026-04-01;2026-04-02;full_day;pending;;;", leave)
        account_csv = files["account.csv"].decode("utf-8-sig")
        self.assertIn("active;micro;", account_csv)
        self.assertIn("DE", files["business_details.csv"].decode("utf-8-sig"))

    def test_no_secrets_in_output(self):
        files = self.read_zip(self.download(self.owner_user))

        joined = b"\n".join(files.values()).decode("utf-8-sig")
        for secret in (str(self.invitation.token), "cus_SECRET_CUSTOMER",
                       "sub_SECRET_SUBSCRIPTION", "price_secret_123",
                       "203.0.113.77", "SecretBrowser", "password",
                       "pbkdf2", "stripe"):
            self.assertNotIn(secret, joined.replace(
                "Stripe-Kennungen", ""), secret)
        for name in ("token", "ip_address", "user_agent",
                     "stripe_customer_id", "document_url"):
            self.assertNotIn(f'"{name}"', joined)

    def test_every_field_path_resolves_on_real_rows(self):
        # _get raises AttributeError for a misspelled attribute.
        for category in CATEGORIES:
            rows = list(category.queryset(self.account))
            # Without a row, a misspelled path would go unnoticed here.
            self.assertTrue(rows, f"setUp has no {category.key} row")
            for obj in rows:
                for field in category.fields:
                    _get(obj, field.path)

    def test_every_formula_prefix_is_escaped_in_csv(self):
        # Listed here, not read from FORMULA_PREFIXES, so that removing
        # a prefix from the code makes this test fail.
        for prefix in ("=", "+", "-", "@", "\t", "\r"):
            with self.subTest(prefix=repr(prefix)):
                self.assertEqual(_csv_cell(f"{prefix}x"), f"'{prefix}x")
        self.assertEqual(_csv_cell("normal"), "normal")
        self.assertEqual(_csv_cell(Decimal("-2.50")), "-2.5")

    def test_deactivated_profiles_are_exported(self):
        # The schema promises "auch deaktivierte" profiles.
        _, removed = self.make_user_profile(
            "removed", account=self.account, role=UserProfile.Role.STAFF,
            is_active=False)

        files = self.read_zip(self.download(self.owner_user))

        profiles = json.loads(files["data.json"])["data"]["profiles"]
        removed_row = next(p for p in profiles if p["id"] == removed.pk)
        self.assertIs(removed_row["is_active"], False)

    def test_timestamps_are_iso_8601_in_berlin_time(self):
        # 11:00 UTC in January is 12:00 in Berlin (CET, +01:00).
        UserProfile.objects.filter(pk=self.owner.pk).update(
            created_at=datetime(2026, 1, 15, 11, 0, tzinfo=dt.timezone.utc))

        files = self.read_zip(self.download(self.owner_user))

        profiles = json.loads(files["data.json"])["data"]["profiles"]
        owner_row = next(p for p in profiles if p["id"] == self.owner.pk)
        self.assertEqual(owner_row["created_at"], "2026-01-15T12:00:00+01:00")
        self.assertIn(
            ";2026-01-15T12:00:00+01:00",
            files["profiles.csv"].decode("utf-8-sig"))

    def test_export_text_stays_german_for_english_users(self):
        self.owner.preferred_language = "en"
        self.owner.save()

        files = self.read_zip(self.download(self.owner_user))

        schema = json.loads(files["schema.json"])["files"]
        profiles = next(c for c in schema if c["key"] == "profiles")
        self.assertTrue(profiles["description"].startswith("Nutzerprofile"))

    def test_schema_json_matches_schema_page_source(self):
        files = self.read_zip(self.download(self.owner_user))

        schema = json.loads(files["schema.json"])
        self.assertEqual(schema["schema_version"], SCHEMA_VERSION)
        self.assertEqual(schema["files"], get_schema())

    def test_schema_names_every_leave_category(self):
        leave = next(c for c in get_schema() if c["key"] == "leave")
        category = next(
            f for f in leave["fields"] if f["name"] == "category")
        for value in Leave.Category.values:
            with self.subTest(value=value):
                self.assertIn(value, category["description"])

    def test_anonymous_is_redirected_to_login(self):
        response = self.download()

        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response["Location"])

    def test_staff_cannot_download(self):
        response = self.download(self.staff_user)

        self.assertRedirects(
            response, reverse("dashboard"), fetch_redirect_response=False)
        self.assertNotEqual(response.get("Content-Type"), "application/zip")

    def test_locked_owner_can_still_download(self):
        self.account.account_status = Account.Status.LOCKED
        self.account.locked_at = timezone.now()
        self.account.save()

        response = self.download(self.owner_user)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/zip")

    def test_locked_staff_is_still_denied(self):
        self.account.account_status = Account.Status.LOCKED
        self.account.save()

        response = self.download(self.staff_user)

        self.assertEqual(response.status_code, 302)
        self.assertNotEqual(response.get("Content-Type"), "application/zip")

    def test_rate_limit_blocks_eleventh_request(self):
        self.login(self.owner_user)

        for _ in range(10):
            self.assertEqual(
                self.client.get(reverse(self.url_name)).status_code, 200)

        self.assertEqual(
            self.client.get(reverse(self.url_name)).status_code, 403)

    def test_rate_limit_also_counts_head_requests(self):
        self.login(self.owner_user)

        with patch("business.views.build_export_zip",
                   return_value=b"zip") as build_export_zip:
            for _ in range(10):
                self.assertEqual(
                    self.client.head(reverse(self.url_name)).status_code,
                    200)

            self.assertEqual(
                self.client.head(reverse(self.url_name)).status_code, 403)
            self.assertEqual(
                self.client.get(reverse(self.url_name)).status_code, 403)

        self.assertEqual(build_export_zip.call_count, 10)
