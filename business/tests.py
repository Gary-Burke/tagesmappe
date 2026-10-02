# business/tests.py
import datetime as dt
from datetime import datetime
from decimal import Decimal
from unittest.mock import patch

from django.contrib import messages
from django.contrib.auth.models import AnonymousUser, User
from django.contrib.messages import get_messages
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django.views import View

from attendance.models import EmployeeLeaveYear
from profiles.models import Account, UserProfile

from .forms import (
    BusinessDetailsForm,
    CompactDecimalField,
    EmployeeLeaveAgreementForm,
)
from .models import BusinessDetails
from .utils import OwnerRequiredMixin, owner_required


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

    def test_local_tax_id_longer_than_15_characters_fails_validation(self):
        account = Account.objects.create(account_status=Account.Status.ACTIVE)
        business = BusinessDetails(
            account=account, name="Long Tax GmbH", local_tax_id="1" * 16)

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

    def test_form_requires_local_tax_id(self):
        form = BusinessDetailsForm(data={"name": "GmbH", "local_tax_id": ""})

        self.assertFalse(form.is_valid())
        self.assertIn("local_tax_id", form.errors)

    def test_form_rejects_whitespace_only_name(self):
        form = BusinessDetailsForm(data={
            "name": "   ", "local_tax_id": "123"})

        self.assertFalse(form.is_valid())
        self.assertIn("name", form.errors)

    def test_form_rejects_tax_id_longer_than_15_characters(self):
        form = BusinessDetailsForm(data={
            "name": "GmbH", "local_tax_id": "1" * 16})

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
            "annual_leave_days": "999.9",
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
            "local_tax_id": "1" * 16,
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

    def test_owner_updates_leave_agreement_and_existing_leave_year_entitlements(self):  # noqa
        created_at = timezone.make_aware(datetime(2025, 6, 1, 12, 0))
        UserProfile.objects.filter(pk=self.staff_profile.pk).update(
            created_at=created_at,
        )
        self.staff_profile.refresh_from_db()
        first_year = EmployeeLeaveYear.objects.create(
            user_profile=self.staff_profile,
            year=2025,
            entitlement_days=Decimal("1.00"),
        )
        later_year = EmployeeLeaveYear.objects.create(
            user_profile=self.staff_profile,
            year=2026,
            entitlement_days=Decimal("1.00"),
        )
        self.login(self.owner_user)

        response = self.client.post(self.url_for(self.staff_profile), {
            "initial_leave_days": "12.5",
            "annual_leave_days": "28",
        })

        self.staff_profile.refresh_from_db()
        first_year.refresh_from_db()
        later_year.refresh_from_db()
        self.assertRedirects(response, reverse("leave_agreements"))
        self.assertEqual(self.staff_profile.initial_leave_days,
                         Decimal("12.50"))
        self.assertEqual(self.staff_profile.annual_leave_days,
                         Decimal("28.00"))
        self.assertEqual(first_year.entitlement_days, Decimal("12.50"))
        self.assertEqual(later_year.entitlement_days, Decimal("28.00"))

    def test_first_year_is_determined_in_local_time(self):
        # 23:30 UTC on 31 Dec is already 1 Jan in Europe/Berlin, so the
        # profile's "first year" must be 2026, not 2025.
        created_at = datetime(2025, 12, 31, 23, 30, tzinfo=dt.timezone.utc)
        UserProfile.objects.filter(pk=self.staff_profile.pk).update(
            created_at=created_at,
        )
        self.staff_profile.refresh_from_db()
        year_2025 = EmployeeLeaveYear.objects.create(
            user_profile=self.staff_profile, year=2025,
            entitlement_days=Decimal("1.00"),
        )
        year_2026 = EmployeeLeaveYear.objects.create(
            user_profile=self.staff_profile, year=2026,
            entitlement_days=Decimal("1.00"),
        )
        self.login(self.owner_user)

        self.client.post(self.url_for(self.staff_profile), {
            "initial_leave_days": "12",
            "annual_leave_days": "28",
        })

        year_2025.refresh_from_db()
        year_2026.refresh_from_db()
        self.assertEqual(year_2026.entitlement_days, Decimal("12.00"))
        self.assertEqual(year_2025.entitlement_days, Decimal("28.00"))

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

    def test_leave_agreement_update_does_not_create_missing_leave_years(self):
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
