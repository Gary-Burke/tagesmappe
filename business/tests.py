from datetime import datetime
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django.views import View

from attendance.models import EmployeeLeaveYear
from billing.models import SubscriptionPlan
from profiles.models import Account, UserProfile

from .forms import (
    BusinessDetailsForm,
    BusinessDetailsOnboardingForm,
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

    def make_plan(self, *, max_seats=5):
        return SubscriptionPlan.objects.create(
            plan_key=f"plan-{SubscriptionPlan.objects.count()}",
            display_name="Test Plan",
            description="Test plan",
            price_eur="9.00",
            max_seats=max_seats,
            stripe_price_id=f"price_{SubscriptionPlan.objects.count()}",
            is_active=True,
        )

    def make_account(self, *, name="Test GmbH", country="DE"):
        account = Account.objects.create(
            subscription_plan=None,
            account_status=Account.Status.ACTIVE,
        )
        BusinessDetails.objects.create(
            account=account,
            name=name,
            country=country,
            street_address="Main Street",
            house_number="1",
            postal_code="10115",
            city="Berlin",
            email="office@example.com",
            phone="+49 30 123456",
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


@FAST_TEST_SETTINGS
class BusinessFormTests(BusinessTestMixin, TestCase):
    def test_compact_decimal_field_prepares_values_without_trailing_zeroes(self):
        field = CompactDecimalField(max_digits=5, decimal_places=2)

        self.assertEqual(field.prepare_value(Decimal("30.00")), "30")
        self.assertEqual(field.prepare_value(Decimal("12.50")), "12.5")
        self.assertEqual(field.prepare_value("not-a-decimal"), "not-a-decimal")
        self.assertEqual(field.prepare_value(""), "")

    def test_business_details_onboarding_form_accepts_required_fields(self):
        form = BusinessDetailsOnboardingForm(data={
            "name": "New Company",
            "country": "DE",
        })

        self.assertTrue(form.is_valid(), form.errors)

    def test_business_details_form_accepts_full_business_data(self):
        form = BusinessDetailsForm(data={
            "name": "Updated GmbH",
            "street_address": "Updated Street",
            "house_number": "42",
            "postal_code": "10117",
            "city": "Berlin",
            "email": "office@example.com",
            "phone": "+49 30 123456",
            "country": "DE",
            "rest_leave_expire": "2026-03-31",
        })

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["rest_leave_expire"].year, 2026)

    def test_business_details_form_rejects_invalid_email(self):
        form = BusinessDetailsForm(data={
            "name": "Updated GmbH",
            "email": "not-an-email",
            "country": "DE",
        })

        self.assertFalse(form.is_valid())
        self.assertIn("email", form.errors)

    def test_employee_leave_agreement_form_accepts_decimal_values(self):
        form = EmployeeLeaveAgreementForm(data={
            "initial_leave_days": "12.5",
            "annual_leave_days": "30",
        })

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(
            form.cleaned_data["initial_leave_days"],
            Decimal("12.50"),
        )
        self.assertEqual(
            form.cleaned_data["annual_leave_days"],
            Decimal("30.00"),
        )

    def test_employee_leave_agreement_form_compacts_initial_values(self):
        form = EmployeeLeaveAgreementForm(initial={
            "initial_leave_days": Decimal("20.00"),
            "annual_leave_days": Decimal("30.50"),
        })

        self.assertEqual(form.initial["initial_leave_days"], "20")
        self.assertEqual(form.initial["annual_leave_days"], "30.5")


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

    def test_business_dashboard_requires_login(self):
        response = self.client.get(reverse("business_dashboard"))

        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response["Location"])

    def test_staff_is_redirected_from_business_dashboard(self):
        self.login(self.staff_user)

        response = self.client.get(reverse("business_dashboard"))

        self.assertRedirects(response, reverse("dashboard"))

    def test_owner_can_view_business_dashboard(self):
        self.login(self.owner_user)

        response = self.client.get(reverse("business_dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["account"], self.account)
        self.assertTrue(response.context["show_sidebar"])

    def test_owner_can_view_existing_business_details_form(self):
        self.login(self.owner_user)

        response = self.client.get(reverse("business_details"))

        self.assertEqual(response.status_code, 200)
        self.assertIsInstance(response.context["business_form"],
                              BusinessDetailsForm)
        self.assertEqual(
            response.context["business_form"].instance,
            self.account.business_details,
        )

    def test_business_details_view_creates_missing_business_details(self):
        self.account.business_details.delete()
        self.login(self.owner_user)

        response = self.client.get(reverse("business_details"))

        self.assertEqual(response.status_code, 200)
        self.assertTrue(
            BusinessDetails.objects.filter(account=self.account).exists()
        )

    def test_owner_can_update_business_details(self):
        self.login(self.owner_user)

        response = self.client.post(reverse("business_details"), {
            "name": "Updated GmbH",
            "street_address": "Updated Street",
            "house_number": "42",
            "postal_code": "10117",
            "city": "Berlin",
            "email": "updated@example.com",
            "phone": "+49 30 999999",
            "country": "DE",
            "rest_leave_expire": "2026-03-31",
        })

        business = BusinessDetails.objects.get(account=self.account)
        self.assertRedirects(response, reverse("dashboard"))
        self.assertEqual(business.name, "Updated GmbH")
        self.assertEqual(business.email, "updated@example.com")
        self.assertEqual(business.rest_leave_expire.year, 2026)

    def test_invalid_business_details_post_rerenders_form(self):
        self.login(self.owner_user)

        response = self.client.post(reverse("business_details"), {
            "name": "Updated GmbH",
            "email": "invalid-email",
            "country": "DE",
        })

        self.assertEqual(response.status_code, 200)
        self.assertIn("email", response.context["business_form"].errors)


@FAST_TEST_SETTINGS
class LeaveAgreementViewTests(BusinessTestMixin, TestCase):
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

    def test_staff_is_redirected_from_leave_agreements_list(self):
        self.login(self.staff_user)

        response = self.client.get(reverse("leave_agreements"))

        self.assertRedirects(response, reverse("dashboard"))

    def test_owner_sees_active_profiles_from_own_account_ordered_by_name(self):
        self.login(self.owner_user)

        response = self.client.get(reverse("leave_agreements"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            list(response.context["leave_agreements_list"]),
            [self.owner_profile, self.staff_profile],
        )
        self.assertTrue(response.context["show_sidebar"])

    def test_owner_can_view_employee_leave_agreement_form(self):
        self.login(self.owner_user)

        response = self.client.get(reverse(
            "employee-leave-agreement",
            args=[self.staff_profile.pk],
        ))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["object"], self.staff_profile)
        self.assertIsInstance(response.context["form"],
                              EmployeeLeaveAgreementForm)

    def test_owner_cannot_update_other_account_profile(self):
        self.login(self.owner_user)

        response = self.client.post(reverse(
            "employee-leave-agreement",
            args=[self.other_profile.pk],
        ), {
            "initial_leave_days": "10",
            "annual_leave_days": "20",
        })

        self.assertEqual(response.status_code, 404)
        self.other_profile.refresh_from_db()
        self.assertEqual(self.other_profile.initial_leave_days,
                         Decimal("20.00"))

    def test_owner_cannot_update_inactive_profile(self):
        self.login(self.owner_user)

        response = self.client.get(reverse(
            "employee-leave-agreement",
            args=[self.inactive_profile.pk],
        ))

        self.assertEqual(response.status_code, 404)

    def test_owner_updates_leave_agreement_and_existing_leave_year_entitlements(self):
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

        response = self.client.post(reverse(
            "employee-leave-agreement",
            args=[self.staff_profile.pk],
        ), {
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

    def test_leave_agreement_update_does_not_create_missing_leave_years(self):
        self.login(self.owner_user)

        response = self.client.post(reverse(
            "employee-leave-agreement",
            args=[self.staff_profile.pk],
        ), {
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

    def test_invalid_leave_agreement_post_rerenders_form(self):
        self.login(self.owner_user)

        response = self.client.post(reverse(
            "employee-leave-agreement",
            args=[self.staff_profile.pk],
        ), {
            "initial_leave_days": "not-a-number",
            "annual_leave_days": "25",
        })

        self.assertEqual(response.status_code, 200)
        self.assertIn("initial_leave_days", response.context["form"].errors)
