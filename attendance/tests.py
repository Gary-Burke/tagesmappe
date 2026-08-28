# attendance/tests.py
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from unittest.mock import patch
from django.core import mail

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from business.models import BusinessDetails
from profiles.models import Account, UserProfile

from .forms import EmployeeLeaveRequestUpdateForm, LeaveRequestForm
from .models import EmployeeLeaveYear, Leave, WorkingHours
from .services import (
    calculate_employee_leave_year,
    decimal_days,
    empty_leave_year_summary,
    entitlement_for_year,
    get_employee_leave_year_summary,
)
from .utils import (
    date_validation,
    existing_leave_check,
    get_week_ranges,
    leave_days_in_period,
    minutes_to_display,
    send_leave_request_email,
)


FAST_TEST_SETTINGS = override_settings(
    PASSWORD_HASHERS=[
        "django.contrib.auth.hashers.MD5PasswordHasher",
    ],
    SECURE_SSL_REDIRECT=False,
)


class AttendanceTestMixin:
    password = "test-password"

    def make_account(self, name="Test GmbH", country="DE"):
        account = Account.objects.create(
            account_status=Account.Status.ACTIVE,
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
        account=None,
        role=UserProfile.Role.STAFF,
        first_name="Test",
        last_name="User",
        subdivision="BE",
        work_weekends=False,
        initial_leave_days=Decimal("20.00"),
        annual_leave_days=Decimal("30.00"),
        created_at=None,
    ):
        account = account or self.make_account()
        user = User.objects.create_user(
            username=username,
            email=f"{username}@example.com",
            password=self.password,
            first_name=first_name,
            last_name=last_name,
        )
        profile = user.userprofile
        profile.account = account
        profile.first_name = first_name
        profile.last_name = last_name
        profile.subdivision = subdivision
        profile.role = role
        profile.has_consented = True
        profile.work_weekends = work_weekends
        profile.initial_leave_days = initial_leave_days
        profile.annual_leave_days = annual_leave_days
        profile.save()
        if created_at is not None:
            UserProfile.objects.filter(pk=profile.pk).update(
                created_at=created_at,
            )
            profile.refresh_from_db()
        return user, profile

    def make_leave(
        self,
        profile,
        *,
        start=date(2026, 1, 5),
        end=date(2026, 1, 5),
        category=Leave.Category.ANNUAL,
        status=Leave.Status.PENDING,
        leave_type=Leave.LeaveType.FULL_DAY,
    ):
        return Leave.objects.create(
            user_profile=profile,
            category=category,
            date_start=start,
            date_end=end,
            status=status,
            leave_type=leave_type,
        )

    def login(self, user):
        self.client.force_login(user)


@FAST_TEST_SETTINGS
class SendLeaveRequestEmailTests(AttendanceTestMixin, TestCase):
    def test_send_leave_request_email_skips_silently_when_account_has_no_owner(self):  # noqa
        account = self.make_account()
        _, staff_profile = self.make_user_profile(
            "no-owner-staff",
            account=account,
            role=UserProfile.Role.STAFF,
        )
        leave = self.make_leave(staff_profile)

        # Should not raise, even though the account has no owner profile
        # to notify.
        send_leave_request_email(account, leave)

        self.assertEqual(len(mail.outbox), 0)


@FAST_TEST_SETTINGS
class WorkingHoursModelTests(AttendanceTestMixin, TestCase):
    def setUp(self):
        _, self.profile = self.make_user_profile("worker")

    def test_total_hours_subtracts_lunch_and_formats_display(self):
        record = WorkingHours.objects.create(
            user_profile=self.profile,
            workday=date(2026, 1, 5),
            time_arrived=time(9, 0),
            time_departed=time(17, 30),
            lunch_duration_minutes=30,
        )

        self.assertEqual(record.total_hours(), timedelta(hours=8))
        self.assertEqual(record.total_hours_display(), "8h 00min")
        self.assertEqual(record.total_minutes(), 480)

    def test_total_hours_handles_missing_departure(self):
        record = WorkingHours.objects.create(
            user_profile=self.profile,
            workday=date(2026, 1, 5),
            time_arrived=time(9, 0),
        )

        self.assertIsNone(record.total_hours())
        self.assertEqual(record.total_hours_display(), "---")
        self.assertEqual(record.total_minutes(), 0)

    def test_total_hours_handles_nightshift(self):
        record = WorkingHours.objects.create(
            user_profile=self.profile,
            workday=date(2026, 1, 5),
            time_arrived=time(22, 0),
            time_departed=time(6, 30),
            lunch_duration_minutes=30,
        )

        self.assertEqual(record.total_hours(), timedelta(hours=8))


@FAST_TEST_SETTINGS
class AttendanceUtilityTests(AttendanceTestMixin, TestCase):
    def setUp(self):
        _, self.profile = self.make_user_profile("utility")

    def test_existing_leave_check_detects_active_overlap(self):
        self.make_leave(
            self.profile,
            start=date(2026, 1, 10),
            end=date(2026, 1, 12),
            status=Leave.Status.APPROVED,
        )

        self.assertTrue(
            existing_leave_check(
                self.profile,
                date(2026, 1, 12),
                date(2026, 1, 14),
            )
        )
        self.assertFalse(
            existing_leave_check(
                self.profile,
                date(2026, 1, 13),
                date(2026, 1, 14),
            )
        )

    def test_existing_leave_check_ignores_denied_withdrawn_and_excluded_leave(self):  # noqa
        denied = self.make_leave(
            self.profile,
            start=date(2026, 1, 10),
            end=date(2026, 1, 12),
            status=Leave.Status.DENIED,
        )
        self.make_leave(
            self.profile,
            start=date(2026, 1, 14),
            end=date(2026, 1, 15),
            status=Leave.Status.WITHDRAWN,
        )

        self.assertFalse(
            existing_leave_check(
                self.profile,
                date(2026, 1, 10),
                date(2026, 1, 15),
            )
        )
        denied.status = Leave.Status.PENDING
        denied.save()
        self.assertFalse(
            existing_leave_check(
                self.profile,
                date(2026, 1, 10),
                date(2026, 1, 12),
                exclude_pk=denied.pk,
            )
        )

    def test_leave_days_in_period_clips_dates_and_skips_holidays_and_weekends(self):  # noqa
        leave = self.make_leave(
            self.profile,
            start=date(2026, 1, 1),
            end=date(2026, 1, 7),
            status=Leave.Status.APPROVED,
        )
        self.profile.get_subdivision_on = lambda day: "BE"
        self.profile.get_work_weekends_on = lambda day: False
        self.profile.get_holidays = (
            lambda year, subdivision=None: {date(2026, 1, 2): "Holiday"}
        )

        days = leave_days_in_period(
            self.profile,
            leave,
            date(2026, 1, 2),
            date(2026, 1, 6),
        )

        self.assertEqual(days, 2)

    def test_leave_days_in_period_counts_half_days(self):
        leave = self.make_leave(
            self.profile,
            start=date(2026, 1, 5),
            end=date(2026, 1, 6),
            leave_type=Leave.LeaveType.HALF_DAY,
        )
        self.profile.get_subdivision_on = lambda day: "BE"
        self.profile.get_work_weekends_on = lambda day: False
        self.profile.get_holidays = lambda year, subdivision=None: {}

        self.assertEqual(
            leave_days_in_period(
                self.profile,
                leave,
                date(2026, 1, 1),
                date(2026, 1, 31),
            ),
            1,
        )

    def test_small_utility_helpers(self):
        self.assertTrue(date_validation(date(2026, 1, 1), date(2026, 1, 1)))
        self.assertFalse(date_validation(date(2026, 1, 2), date(2026, 1, 1)))
        self.assertEqual(minutes_to_display(0), "—")
        self.assertEqual(minutes_to_display(455), "7h 35m")

    def test_get_week_ranges_returns_newest_first_from_anchor(self):
        weeks = get_week_ranges(anchor=date(2026, 1, 14), num_weeks=3)

        self.assertEqual([week["start"] for week in weeks], [
            date(2026, 1, 12),
            date(2026, 1, 5),
            date(2025, 12, 29),
        ])
        self.assertEqual(weeks[0]["end"], date(2026, 1, 18))


@FAST_TEST_SETTINGS
class LeaveYearServiceTests(AttendanceTestMixin, TestCase):
    def setUp(self):
        created_at = timezone.make_aware(datetime(2025, 6, 1, 12, 0))
        _, self.profile = self.make_user_profile(
            "leave-service",
            initial_leave_days=Decimal("20.00"),
            annual_leave_days=Decimal("30.00"),
            created_at=created_at,
        )

    def test_decimal_days_quantizes_to_two_decimal_places(self):
        self.assertEqual(decimal_days(1.235), Decimal("1.24"))

    def test_entitlement_uses_initial_days_for_first_year(self):
        self.assertEqual(
            entitlement_for_year(self.profile, 2025),
            Decimal("20.00"),
        )
        self.assertEqual(
            entitlement_for_year(self.profile, 2026),
            Decimal("30.00"),
        )

    def test_year_before_profile_start_returns_empty_summary(self):
        summary = get_employee_leave_year_summary(self.profile, 2024)

        self.assertEqual(summary, empty_leave_year_summary(2024))
        self.assertFalse(
            EmployeeLeaveYear.objects.filter(
                user_profile=self.profile,
                year=2024,
            ).exists()
        )

    def test_summary_carries_over_remaining_days_and_expires_unused_balance(self):  # noqa
        self.make_leave(
            self.profile,
            start=date(2026, 1, 5),
            end=date(2026, 1, 7),
            status=Leave.Status.APPROVED,
        )

        summary = get_employee_leave_year_summary(
            self.profile,
            2026,
            as_of=date(2026, 4, 1),
        )

        self.assertEqual(summary.entitlement_days, Decimal("30.00"))
        self.assertEqual(summary.carried_over_days, Decimal("20.00"))
        self.assertEqual(summary.carryover_used_days, Decimal("3.00"))
        self.assertEqual(summary.carryover_expired_days, Decimal("17.00"))
        self.assertEqual(summary.annual_leave_taken_days, Decimal("3.00"))
        self.assertEqual(summary.current_year_used_days, Decimal("0.00"))
        self.assertEqual(summary.remaining_days, Decimal("30.00"))

    def test_calculate_summary_uses_prefetched_final_year_leaves(self):
        leave = self.make_leave(
            self.profile,
            start=date(2026, 2, 2),
            end=date(2026, 2, 2),
            status=Leave.Status.APPROVED,
        )

        previous_summary = calculate_employee_leave_year(
            self.profile,
            2025,
            previous_summary=None,
            as_of=date(2025, 12, 31),
        )
        summary = calculate_employee_leave_year(
            self.profile,
            2026,
            previous_summary=previous_summary,
            as_of=date(2026, 2, 3),
            leaves_for_year=[leave],
        )

        self.assertEqual(summary.annual_leave_taken_days, Decimal("1.00"))
        self.assertEqual(summary.carryover_used_days, Decimal("1.00"))


@FAST_TEST_SETTINGS
class AttendanceFormTests(AttendanceTestMixin, TestCase):
    def test_leave_request_form_accepts_valid_leave_request(self):
        form = LeaveRequestForm(data={
            "category": Leave.Category.ANNUAL,
            "date_start": "2026-01-05",
            "date_end": "2026-01-06",
            "leave_type": Leave.LeaveType.FULL_DAY,
            "notes": "Family trip",
        })

        self.assertTrue(form.is_valid(), form.errors)

    def test_employee_update_form_only_allows_approve_or_deny(self):
        form = EmployeeLeaveRequestUpdateForm()

        self.assertEqual(
            list(form.fields["status"].choices),
            [
                (Leave.Status.APPROVED, "Genehmigt"),
                (Leave.Status.DENIED, "Abgelehnt"),
            ],
        )
        invalid_form = EmployeeLeaveRequestUpdateForm(data={
            "status": Leave.Status.COMPLETED,
        })
        self.assertFalse(invalid_form.is_valid())


@FAST_TEST_SETTINGS
class LeaveRequestViewTests(AttendanceTestMixin, TestCase):
    def setUp(self):
        self.user, self.profile = self.make_user_profile("leave-user")

    def test_login_required_for_leave_request_page(self):
        response = self.client.get(reverse("leave_request"))

        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response["Location"])

    def test_user_can_submit_leave_request(self):
        self.login(self.user)

        response = self.client.post(reverse("leave_request"), {
            "category": Leave.Category.ANNUAL,
            "date_start": "2026-01-05",
            "date_end": "2026-01-06",
            "leave_type": Leave.LeaveType.FULL_DAY,
            "notes": "Vacation",
        })

        self.assertRedirects(response, reverse("leave_summary"))
        leave = Leave.objects.get()
        self.assertEqual(leave.user_profile, self.profile)
        self.assertEqual(leave.status, Leave.Status.PENDING)

    def test_leave_request_rejects_end_date_before_start_date(self):
        self.login(self.user)

        response = self.client.post(reverse("leave_request"), {
            "category": Leave.Category.ANNUAL,
            "date_start": "2026-01-06",
            "date_end": "2026-01-05",
            "leave_type": Leave.LeaveType.FULL_DAY,
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Leave.objects.count(), 0)

    def test_leave_request_rejects_overlapping_active_leave(self):
        self.make_leave(
            self.profile,
            start=date(2026, 1, 5),
            end=date(2026, 1, 7),
            status=Leave.Status.APPROVED,
        )
        self.login(self.user)

        response = self.client.post(reverse("leave_request"), {
            "category": Leave.Category.ANNUAL,
            "date_start": "2026-01-07",
            "date_end": "2026-01-08",
            "leave_type": Leave.LeaveType.FULL_DAY,
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Leave.objects.count(), 1)

    def test_user_can_withdraw_pending_leave(self):
        leave = self.make_leave(
            self.profile,
            status=Leave.Status.PENDING,
        )
        self.login(self.user)

        response = self.client.post(reverse("leave_withdraw", args=[leave.pk]))

        self.assertRedirects(response, reverse("leave_summary"))
        leave.refresh_from_db()
        self.assertEqual(leave.status, Leave.Status.WITHDRAWN)

    def test_completed_leave_cannot_be_withdrawn(self):
        leave = self.make_leave(
            self.profile,
            status=Leave.Status.COMPLETED,
        )
        self.login(self.user)

        response = self.client.post(reverse("leave_withdraw", args=[leave.pk]))

        self.assertRedirects(response, reverse("leave_summary"))
        leave.refresh_from_db()
        self.assertEqual(leave.status, Leave.Status.COMPLETED)

    def test_editing_approved_leave_resets_status_to_pending(self):
        leave = self.make_leave(
            self.profile,
            start=date(2026, 1, 5),
            end=date(2026, 1, 5),
            status=Leave.Status.APPROVED,
        )
        self.login(self.user)

        response = self.client.post(reverse("leave_edit", args=[leave.pk]), {
            "category": Leave.Category.SPECIAL,
            "date_start": "2026-01-06",
            "date_end": "2026-01-06",
            "leave_type": Leave.LeaveType.HALF_DAY,
            "notes": "Updated",
        })

        self.assertRedirects(response, reverse("leave_summary"))
        leave.refresh_from_db()
        self.assertEqual(leave.category, Leave.Category.SPECIAL)
        self.assertEqual(leave.status, Leave.Status.PENDING)
        self.assertEqual(leave.leave_type, Leave.LeaveType.HALF_DAY)

    def test_editing_completed_leave_redirects_without_changes(self):
        leave = self.make_leave(
            self.profile,
            start=date(2026, 1, 5),
            status=Leave.Status.COMPLETED,
        )
        self.login(self.user)

        response = self.client.post(reverse("leave_edit", args=[leave.pk]), {
            "category": Leave.Category.SPECIAL,
            "date_start": "2026-01-06",
            "date_end": "2026-01-06",
            "leave_type": Leave.LeaveType.HALF_DAY,
        })

        self.assertRedirects(response, reverse("leave_summary"))
        leave.refresh_from_db()
        self.assertEqual(leave.category, Leave.Category.ANNUAL)
        self.assertEqual(leave.status, Leave.Status.COMPLETED)


@FAST_TEST_SETTINGS
class LeaveSummaryViewTests(AttendanceTestMixin, TestCase):
    def setUp(self):
        self.user, self.profile = self.make_user_profile("summary-user")
        self.other_user, self.other_profile = self.make_user_profile("other")

    @patch("attendance.views.deadline", return_value=None)
    @patch("attendance.views.get_employee_leave_year_summary")
    def test_leave_summary_lists_only_current_user_and_applies_filters(
        self,
        summary_mock,
        deadline_mock,
    ):
        summary_mock.return_value = empty_leave_year_summary(date.today().year)
        own_annual = self.make_leave(
            self.profile,
            start=date(date.today().year, 1, 5),
            category=Leave.Category.ANNUAL,
            status=Leave.Status.APPROVED,
        )
        self.make_leave(
            self.profile,
            start=date(date.today().year, 1, 6),
            category=Leave.Category.SICK,
            status=Leave.Status.APPROVED,
        )
        self.make_leave(
            self.other_profile,
            start=date(date.today().year, 1, 5),
            category=Leave.Category.ANNUAL,
            status=Leave.Status.APPROVED,
        )
        self.login(self.user)

        response = self.client.get(reverse("leave_summary"), {
            "category": Leave.Category.ANNUAL,
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["leave_list"]), [own_annual])
        deadline_mock.assert_called_once()

    @patch("attendance.views.deadline", return_value=None)
    @patch("attendance.views.get_employee_leave_year_summary")
    def test_leave_summary_marks_past_approved_leave_completed(
        self,
        summary_mock,
        deadline_mock,
    ):
        summary_mock.return_value = empty_leave_year_summary(date.today().year)
        past_leave = self.make_leave(
            self.profile,
            start=date.today() - timedelta(days=5),
            end=date.today() - timedelta(days=1),
            status=Leave.Status.APPROVED,
        )
        self.login(self.user)

        self.client.get(reverse("leave_summary"))

        past_leave.refresh_from_db()
        self.assertEqual(past_leave.status, Leave.Status.COMPLETED)


@FAST_TEST_SETTINGS
class OwnerLeaveViewTests(AttendanceTestMixin, TestCase):
    def setUp(self):
        self.account = self.make_account()
        self.owner_user, self.owner_profile = self.make_user_profile(
            "owner",
            account=self.account,
            role=UserProfile.Role.OWNER,
        )
        self.staff_user, self.staff_profile = self.make_user_profile(
            "staff",
            account=self.account,
            role=UserProfile.Role.STAFF,
        )
        other_account = self.make_account(name="Other GmbH")
        _, self.other_profile = self.make_user_profile(
            "other-account",
            account=other_account,
        )

    def test_staff_is_redirected_from_owner_leave_requests(self):
        self.login(self.staff_user)

        response = self.client.get(reverse("team_leave_requests"))

        self.assertRedirects(response, reverse("dashboard"))

    def test_owner_sees_only_same_account_pending_leave_requests(self):
        pending = self.make_leave(
            self.staff_profile,
            start=date(2026, 1, 5),
            status=Leave.Status.PENDING,
        )
        self.make_leave(
            self.staff_profile,
            start=date(2026, 1, 6),
            status=Leave.Status.APPROVED,
        )
        self.make_leave(
            self.other_profile,
            start=date(2026, 1, 5),
            status=Leave.Status.PENDING,
        )
        self.login(self.owner_user)

        response = self.client.get(reverse("team_leave_requests"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["leave_requests"]), [pending])

    def test_owner_can_approve_pending_leave_request(self):
        leave = self.make_leave(
            self.staff_profile,
            start=date(2026, 1, 5),
            status=Leave.Status.PENDING,
        )
        self.login(self.owner_user)

        response = self.client.post(
            reverse("employee_leave_request", args=[leave.pk]),
            {"status": Leave.Status.APPROVED},
        )

        self.assertRedirects(response, reverse("team_leave_requests"))
        leave.refresh_from_db()
        self.assertEqual(leave.status, Leave.Status.APPROVED)
        self.assertEqual(leave.approved_by, self.owner_profile)
        self.assertIsNotNone(leave.approved_at)

    def test_owner_cannot_update_other_account_leave_request(self):
        leave = self.make_leave(
            self.other_profile,
            start=date(2026, 1, 5),
            status=Leave.Status.PENDING,
        )
        self.login(self.owner_user)

        response = self.client.post(
            reverse("employee_leave_request", args=[leave.pk]),
            {"status": Leave.Status.APPROVED},
        )

        self.assertEqual(response.status_code, 404)
        leave.refresh_from_db()
        self.assertEqual(leave.status, Leave.Status.PENDING)

    @patch("attendance.views.UserProfile.get_holidays", return_value={})
    def test_employee_overview_includes_active_profiles_from_owner_account(
        self,
        holidays_mock,
    ):
        self.make_leave(
            self.staff_profile,
            start=date(date.today().year, 1, 5),
            status=Leave.Status.APPROVED,
        )
        self.login(self.owner_user)

        response = self.client.get(reverse("employee_overview"))

        self.assertEqual(response.status_code, 200)
        profile_ids = {
            profile.pk for profile in response.context["employee_overview"]
        }
        self.assertIn(self.owner_profile.pk, profile_ids)
        self.assertIn(self.staff_profile.pk, profile_ids)
        self.assertNotIn(self.other_profile.pk, profile_ids)


@FAST_TEST_SETTINGS
class WorkingHoursViewTests(AttendanceTestMixin, TestCase):
    def setUp(self):
        self.user, self.profile = self.make_user_profile("hours-user")
        self.login(self.user)

    @patch("attendance.views.UserProfile.get_holidays", return_value={})
    def test_working_hours_post_creates_records_and_preserves_selected_week(
        self,
        holidays_mock,
    ):
        monday = date(2026, 1, 5)

        response = self.client.post(
            f"{reverse('working_hours')}?week={monday.isoformat()}",
            {
                "arrived_2026-01-05": "09:00",
                "departed_2026-01-05": "17:00",
                "lunch_2026-01-05": "30",
                "arrived_2026-01-06": "10:00",
            },
        )

        self.assertRedirects(
            response,
            f"{reverse('working_hours')}?week={monday.isoformat()}",
        )
        monday_record = WorkingHours.objects.get(
            user_profile=self.profile,
            workday=monday,
        )
        tuesday_record = WorkingHours.objects.get(
            user_profile=self.profile,
            workday=date(2026, 1, 6),
        )
        self.assertTrue(monday_record.submitted)
        self.assertEqual(monday_record.total_minutes(), 450)
        self.assertFalse(tuesday_record.submitted)
        self.assertIsNone(tuesday_record.time_departed)

    @patch("attendance.views.UserProfile.get_holidays", return_value={})
    def test_working_hours_post_updates_only_unsubmitted_records(
        self,
        holidays_mock,
    ):
        monday = date(2026, 1, 5)
        unsubmitted = WorkingHours.objects.create(
            user_profile=self.profile,
            workday=monday,
            time_arrived=time(9, 0),
        )
        submitted = WorkingHours.objects.create(
            user_profile=self.profile,
            workday=date(2026, 1, 6),
            time_arrived=time(9, 0),
            time_departed=time(17, 0),
            submitted=True,
        )

        self.client.post(
            f"{reverse('working_hours')}?week={monday.isoformat()}",
            {
                "arrived_2026-01-05": "08:30",
                "departed_2026-01-05": "16:30",
                "arrived_2026-01-06": "08:00",
                "departed_2026-01-06": "16:00",
            },
        )

        unsubmitted.refresh_from_db()
        submitted.refresh_from_db()
        self.assertEqual(unsubmitted.time_arrived, time(8, 30))
        self.assertEqual(unsubmitted.time_departed, time(16, 30))
        self.assertTrue(unsubmitted.submitted)
        self.assertEqual(submitted.time_arrived, time(9, 0))
        self.assertEqual(submitted.time_departed, time(17, 0))

    @patch("attendance.views.UserProfile.get_holidays", return_value={})
    def test_working_hours_shows_weekend_days_for_weekend_workers(
        self,
        holidays_mock,
    ):
        self.profile.work_weekends = True
        self.profile.save()

        response = self.client.get(
            reverse("working_hours"),
            {"week": "2026-01-05"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["week"]), 7)
