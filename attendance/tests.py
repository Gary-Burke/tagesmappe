# attendance/tests.py
import re
from datetime import date, datetime, time, timedelta
from io import StringIO
from decimal import Decimal
from unittest.mock import patch

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.models import AnonymousUser, User
from django.contrib.messages import get_messages
from django.core import mail
from django.core.management import call_command
from django.core.management.base import CommandError
from django.core.mail import EmailMultiAlternatives
from django.db import IntegrityError, connection, transaction
from django.db.models.query import QuerySet
from django.test import RequestFactory, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone, translation

from business.models import BusinessDetails
from profiles.models import (
    Account,
    SubdivisionHistory,
    UserProfile,
    WorkWeekendsHistory,
)

from .contexts import leave_notify
from .forms import (
    EmployeeLeaveRequestUpdateForm,
    LeaveExpiryNoticeForm,
    LeaveRequestForm,
    LeaveSummaryForm,
)
from .models import (
    EmployeeLeaveYear,
    Leave,
    LeaveExpiryNotice,
    LeaveExpiryReminder,
    WorkingHours,
)
from .services import (
    annual_leave_days,
    apply_leave_agreement_change,
    calculate_employee_leave_year,
    carryover_expiry_reached,
    current_notice_deadline,
    deadline,
    deadline_passed,
    decimal_days,
    empty_leave_year_summary,
    entitlement_for_year,
    expiry_notice_profiles,
    first_leave_year,
    get_employee_leave_year_summary,
    informed_on_range,
    is_carryover_deadline,
    leave_expires,
    notice_deadlines,
    notice_period_start,
    record_expiry_notices,
    unconfirmed_expiry_notice_profiles,
    withdraw_expiry_notice,
    year_end_deadline,
)
from .utils import (
    date_validation,
    existing_leave_check,
    get_week_ranges,
    leave_days_in_period,
    minutes_to_display,
    parse_monday,
    send_leave_request_decision_email,
    send_leave_request_email,
)
from .views import EmployeeLeaveRequestUpdate

# attendance.views imports UserProfile from profiles.models, so this
# patches the one shared class no matter where it is looked up from.
HOLIDAYS_PATH = "profiles.models.UserProfile.get_holidays"
# WorkingHours.is_locked() compares with the local date in Berlin
LOCALDATE_PATH = "django.utils.timezone.localdate"

FAST_TEST_SETTINGS = override_settings(
    PASSWORD_HASHERS=[
        "django.contrib.auth.hashers.MD5PasswordHasher",
    ],
    SECURE_SSL_REDIRECT=False,
)


def first_monday(year):
    """First Monday of the given year (always a normal working day here)."""
    first_day = date(year, 1, 1)
    return first_day + timedelta(days=(7 - first_day.weekday()) % 7)


def row_by_name(rows, name):
    return next(row for row in rows if row["name"] == name)


class AttendanceTestMixin:
    password = "test-password"

    def make_account(self, name="Test GmbH", country="DE"):
        account = Account.objects.create(
            account_status=Account.Status.ACTIVE,
        )
        BusinessDetails.objects.create(
            account=account,
            name=name,
            local_tax_id="123/456/78901",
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

        # UserProfile.save() logs history rows dated "today". Remove them
        # so get_subdivision_on() / get_work_weekends_on() fall back to
        # the profile's current values, which keeps these tests
        # independent of the date they run on. Tests that need history
        # create their own rows.
        SubdivisionHistory.objects.filter(user_profile=profile).delete()
        WorkWeekendsHistory.objects.filter(user_profile=profile).delete()
        return user, profile

    def make_leave(
        self,
        profile,
        *,
        start=date(2026, 1, 5),
        end=None,
        category=Leave.Category.ANNUAL,
        status=Leave.Status.PENDING,
        leave_type=Leave.LeaveType.FULL_DAY,
    ):
        return Leave.objects.create(
            user_profile=profile,
            category=category,
            date_start=start,
            date_end=end or start,
            status=status,
            leave_type=leave_type,
        )

    def make_expiry_notice(self, profile, deadline_date, *,
                           informed_on=None, confirmed_by=None):
        return LeaveExpiryNotice.objects.create(
            user_profile=profile,
            deadline=deadline_date,
            informed_on=informed_on or date(deadline_date.year, 1, 10),
            confirmed_by=confirmed_by,
        )

    def make_working_hours(
        self,
        profile,
        workday,
        *,
        arrived=time(9, 0),
        departed=time(17, 0),
        lunch=None,
    ):
        return WorkingHours.objects.create(
            user_profile=profile,
            workday=workday,
            time_arrived=arrived,
            time_departed=departed,
            lunch_duration_minutes=lunch,
        )

    def login(self, user):
        self.client.force_login(user)

    def decision_data(self, leave, status):
        # The decision form sends back the request as the approver saw
        # it (Leave.snapshot()), see EmployeeLeaveRequestUpdate
        return {"status": status, "snapshot": leave.snapshot()}

    def message_levels(self, response):
        return [m.level for m in get_messages(response.wsgi_request)]


# --------------------------------------------------------------------------
# Models
# --------------------------------------------------------------------------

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
        self.assertEqual(record.total_hours_display(), "8H 00M")
        self.assertEqual(record.total_minutes(), 480)

    def test_total_hours_without_lunch_subtracts_nothing(self):
        record = self.make_working_hours(
            self.profile,
            date(2026, 1, 5),
            arrived=time(8, 0),
            departed=time(15, 30),
        )

        self.assertEqual(
            record.total_hours(), timedelta(hours=7, minutes=30))
        self.assertEqual(record.total_hours_display(), "7H 30M")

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

    def test_nightshift_ends_on_the_next_day(self):
        record = self.make_working_hours(
            self.profile, date(2026, 1, 5),
            arrived=time(20, 0), departed=time(8, 0))

        self.assertEqual(record.starts_at(), datetime(2026, 1, 5, 20, 0))
        self.assertEqual(record.ends_at(), datetime(2026, 1, 6, 8, 0))

    def test_day_shift_ends_on_the_same_day(self):
        record = self.make_working_hours(self.profile, date(2026, 1, 5))

        self.assertEqual(record.starts_at(), datetime(2026, 1, 5, 9, 0))
        self.assertEqual(record.ends_at(), datetime(2026, 1, 5, 17, 0))

    def test_shift_without_end_time_has_no_end(self):
        record = self.make_working_hours(
            self.profile, date(2026, 1, 5), departed=None)

        self.assertIsNone(record.ends_at())

    def test_day_is_locked_once_its_month_is_over(self):
        record = self.make_working_hours(self.profile, date(2026, 1, 31))

        self.assertFalse(record.is_locked(today=date(2026, 1, 31)))
        self.assertTrue(record.is_locked(today=date(2026, 2, 1)))

    def test_december_is_locked_in_january(self):
        record = self.make_working_hours(self.profile, date(2025, 12, 31))

        self.assertTrue(record.is_locked(today=date(2026, 1, 1)))

    def test_days_of_the_current_and_future_months_stay_open(self):
        for workday in (date(2026, 3, 1), date(2026, 3, 31),
                        date(2026, 4, 2)):
            with self.subTest(workday=workday):
                record = self.make_working_hours(self.profile, workday)
                self.assertFalse(record.is_locked(today=date(2026, 3, 15)))

    def test_day_without_end_time_stays_open_after_its_month(self):
        record = self.make_working_hours(
            self.profile, date(2026, 1, 5), departed=None)

        self.assertFalse(record.is_locked(today=date(2026, 6, 1)))

    def test_locked_compares_with_the_local_date(self):
        record = self.make_working_hours(self.profile, date(2026, 1, 31))

        with patch(LOCALDATE_PATH, return_value=date(2026, 1, 31)):
            self.assertFalse(record.locked)
        with patch(LOCALDATE_PATH, return_value=date(2026, 2, 1)):
            self.assertTrue(record.locked)

    def test_only_one_record_per_profile_and_day(self):
        self.make_working_hours(self.profile, date(2026, 1, 5))

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.make_working_hours(self.profile, date(2026, 1, 5))


@FAST_TEST_SETTINGS
class LeaveModelTests(AttendanceTestMixin, TestCase):
    def setUp(self):
        _, self.profile = self.make_user_profile("leave-model")

    def test_defaults_are_pending_and_full_day(self):
        leave = Leave.objects.create(
            user_profile=self.profile,
            category=Leave.Category.ANNUAL,
            date_start=date(2026, 1, 5),
            date_end=date(2026, 1, 5),
        )

        self.assertEqual(leave.status, Leave.Status.PENDING)
        self.assertEqual(leave.leave_type, Leave.LeaveType.FULL_DAY)
        self.assertIsNone(leave.approved_by)
        self.assertIsNone(leave.approved_at)

    def test_default_ordering_is_status_then_newest_start_first(self):
        pending = self.make_leave(
            self.profile, start=date(2026, 1, 5),
            status=Leave.Status.PENDING)
        old_approved = self.make_leave(
            self.profile, start=date(2026, 1, 12),
            status=Leave.Status.APPROVED)
        new_approved = self.make_leave(
            self.profile, start=date(2026, 1, 19),
            status=Leave.Status.APPROVED)

        self.assertEqual(
            list(Leave.objects.all()),
            [new_approved, old_approved, pending],
        )

    def test_str_contains_category_dates_and_status(self):
        leave = self.make_leave(
            self.profile, start=date(2026, 1, 5), end=date(2026, 1, 6))

        text = str(leave)

        self.assertIn("annual", text)
        self.assertIn("2026-01-05 to 2026-01-06", text)
        self.assertIn("pending", text)

    def test_can_be_changed_until_approved_leave_has_ended(self):
        today = date.today()
        yesterday = today - timedelta(days=1)

        for status, end, expected in (
            (Leave.Status.PENDING, yesterday, True),
            (Leave.Status.APPROVED, today, True),
            # Already taken, even while it isn't marked COMPLETED yet
            (Leave.Status.APPROVED, yesterday, False),
            (Leave.Status.COMPLETED, today, False),
            (Leave.Status.DENIED, today, False),
            (Leave.Status.WITHDRAWN, today, False),
        ):
            with self.subTest(status=status, end=end):
                leave = Leave(status=status, date_start=end, date_end=end)
                self.assertEqual(leave.can_be_changed(), expected)


@FAST_TEST_SETTINGS
class EmployeeLeaveYearModelTests(AttendanceTestMixin, TestCase):
    def setUp(self):
        _, self.profile = self.make_user_profile("leave-year-model")

    def test_available_days_is_entitlement_plus_carried_over(self):
        leave_year = EmployeeLeaveYear.objects.create(
            user_profile=self.profile,
            year=2026,
            entitlement_days=Decimal("30.00"),
            carried_over_days=Decimal("4.50"),
        )

        self.assertEqual(leave_year.available_days, Decimal("34.50"))

    def test_only_one_row_per_profile_and_year(self):
        EmployeeLeaveYear.objects.create(user_profile=self.profile, year=2026)

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                EmployeeLeaveYear.objects.create(
                    user_profile=self.profile, year=2026)


# --------------------------------------------------------------------------
# Utils
# --------------------------------------------------------------------------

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

    def test_existing_leave_check_counts_pending_leave(self):
        self.make_leave(
            self.profile,
            start=date(2026, 1, 10),
            status=Leave.Status.PENDING,
        )

        self.assertTrue(
            existing_leave_check(
                self.profile, date(2026, 1, 10), date(2026, 1, 10))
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

    def test_existing_leave_check_ignores_other_profiles(self):
        _, other_profile = self.make_user_profile("utility-other")
        self.make_leave(other_profile, start=date(2026, 1, 10))

        self.assertFalse(
            existing_leave_check(
                self.profile, date(2026, 1, 10), date(2026, 1, 10))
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

    def test_leave_days_in_period_is_zero_outside_the_period(self):
        leave = self.make_leave(
            self.profile, start=date(2026, 1, 5), end=date(2026, 1, 6))

        self.assertEqual(
            leave_days_in_period(
                self.profile, leave, date(2026, 2, 1), date(2026, 2, 28)),
            0,
        )

    def test_leave_days_in_period_counts_a_weekend_holiday_once(self):
        # 25.12.2026 is a Friday, 26.12.2026 a Saturday
        self.profile.get_subdivision_on = lambda day: "BE"
        self.profile.get_work_weekends_on = lambda day: False
        self.profile.get_holidays = lambda year, subdivision=None: {
            date(2026, 12, 25): "1. Weihnachtstag",
            date(2026, 12, 26): "2. Weihnachtstag",
        }
        week = self.make_leave(
            self.profile, start=date(2026, 12, 21), end=date(2026, 12, 27))
        saturday = self.make_leave(self.profile, start=date(2026, 12, 26))
        year_start, year_end = date(2026, 1, 1), date(2026, 12, 31)

        # Mon-Thu count; Fri is a holiday, Sat a holiday on a weekend
        # (subtracted once, not twice), Sun a weekend day
        self.assertEqual(leave_days_in_period(
            self.profile, week, year_start, year_end), 4)
        # Used to be -1, which added a day to the remaining leave
        self.assertEqual(leave_days_in_period(
            self.profile, saturday, year_start, year_end), 0)

    def test_parse_monday_snaps_to_monday_or_falls_back(self):
        default = date(2026, 3, 2)

        self.assertEqual(
            parse_monday("2026-01-08", default), date(2026, 1, 5))
        # Dates near date.min/date.max overflowed in the views
        for value in (None, "", "garbage", "2026-02-30",
                      "0001-01-01", "1999-12-31", "9999-12-31"):
            with self.subTest(value=value):
                self.assertEqual(parse_monday(value, default), default)

    def test_small_utility_helpers(self):
        self.assertTrue(date_validation(date(2026, 1, 1), date(2026, 1, 1)))
        self.assertFalse(date_validation(date(2026, 1, 2), date(2026, 1, 1)))
        self.assertEqual(minutes_to_display(0), "—")
        self.assertEqual(minutes_to_display(455), "7H 35M")

    def test_get_week_ranges_returns_newest_first_from_anchor(self):
        weeks = get_week_ranges(anchor=date(2026, 1, 14), num_weeks=3)

        self.assertEqual([week["start"] for week in weeks], [
            date(2026, 1, 12),
            date(2026, 1, 5),
            date(2025, 12, 29),
        ])
        self.assertEqual(weeks[0]["end"], date(2026, 1, 18))

    def test_get_week_ranges_labels_current_week_and_calendar_weeks(self):
        today = date.today()
        this_monday = today - timedelta(days=today.weekday())

        with translation.override("de"):
            weeks = get_week_ranges(anchor=this_monday, num_weeks=2)

        self.assertTrue(weeks[0]["this_week"])
        self.assertEqual(weeks[0]["label"], "Diese Woche")
        self.assertFalse(weeks[1]["this_week"])
        previous_week_number = weeks[1]["start"].isocalendar().week
        self.assertEqual(weeks[1]["label"], f"KW {previous_week_number}")


@FAST_TEST_SETTINGS
class LeaveDaysHistoryTests(AttendanceTestMixin, TestCase):
    """
    leave_days_in_period() must use the subdivision / weekend setting that
    was in effect on each day, not the profile's current values.
    """

    def setUp(self):
        _, profile = self.make_user_profile(
            "history", subdivision="BE", work_weekends=False)
        self.leave_source = profile
        self.profile_id = profile.pk

    def fresh_profile(self):
        # A fresh instance, so no history cache exists yet.
        return UserProfile.objects.select_related(
            "account__business_details").get(pk=self.profile_id)

    def test_holidays_use_the_subdivision_in_effect_on_each_day(self):
        SubdivisionHistory.objects.create(
            user_profile=self.leave_source,
            subdivision="BY",
            effective_from=date(2025, 1, 1),
        )
        SubdivisionHistory.objects.create(
            user_profile=self.leave_source,
            subdivision="BE",
            effective_from=date(2026, 1, 7),
        )
        leave = self.make_leave(
            self.leave_source,
            start=date(2026, 1, 5),
            end=date(2026, 1, 7),
            status=Leave.Status.APPROVED,
        )

        def fake_holidays(year, subdivision=None):
            if subdivision == "BY":
                return {date(2026, 1, 6): "Heilige Drei Könige"}
            return {}

        with patch(HOLIDAYS_PATH, side_effect=fake_holidays):
            days = leave_days_in_period(
                self.fresh_profile(), leave,
                date(2026, 1, 1), date(2026, 1, 31),
            )

        # Jan 6 was a holiday in BY (in effect then); the profile is BE now.
        self.assertEqual(days, 2)

    def test_weekend_days_use_the_work_weekends_setting_in_effect(self):
        WorkWeekendsHistory.objects.create(
            user_profile=self.leave_source,
            work_weekends=True,
            effective_from=date(2026, 1, 1),
        )
        WorkWeekendsHistory.objects.create(
            user_profile=self.leave_source,
            work_weekends=False,
            effective_from=date(2026, 1, 11),
        )
        # Sat 10 Jan (worked weekends then) and Sun 11 Jan (no longer).
        leave = self.make_leave(
            self.leave_source,
            start=date(2026, 1, 10),
            end=date(2026, 1, 11),
            status=Leave.Status.APPROVED,
        )

        with patch(HOLIDAYS_PATH, return_value={}):
            days = leave_days_in_period(
                self.fresh_profile(), leave,
                date(2026, 1, 1), date(2026, 1, 31),
            )

        self.assertEqual(days, 1)


# --------------------------------------------------------------------------
# Services
# --------------------------------------------------------------------------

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

    def test_first_leave_year_is_the_year_the_profile_was_created(self):
        self.assertEqual(first_leave_year(self.profile), 2025)

    def test_entitlement_uses_initial_days_for_first_year(self):
        self.assertEqual(
            entitlement_for_year(self.profile, 2025),
            Decimal("20.00"),
        )
        self.assertEqual(
            entitlement_for_year(self.profile, 2026),
            Decimal("30.00"),
        )

    def test_deadline_is_31_march_of_the_requested_year(self):
        self.assertEqual(deadline(self.profile, 2026), date(2026, 3, 31))
        self.assertEqual(deadline(self.profile, 2030), date(2030, 3, 31))

    def test_carryover_expiry_reached(self):
        carryover_deadline = date(2026, 3, 31)

        self.assertFalse(
            carryover_expiry_reached(
                2026, date(2026, 3, 31), carryover_deadline))
        self.assertTrue(
            carryover_expiry_reached(
                2026, date(2026, 4, 1), carryover_deadline))
        # Looking at a past year: the deadline has certainly passed.
        self.assertTrue(
            carryover_expiry_reached(
                2025, date(2026, 1, 1), date(2025, 3, 31)))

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
        self.make_expiry_notice(self.profile, date(2026, 3, 31))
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

    def test_carryover_has_not_expired_on_the_deadline_day(self):
        summary = get_employee_leave_year_summary(
            self.profile, 2026, as_of=date(2026, 3, 31))

        self.assertEqual(summary.carried_over_days, Decimal("20.00"))
        self.assertEqual(summary.carryover_expired_days, Decimal("0"))
        self.assertEqual(summary.remaining_days, Decimal("50.00"))

    def test_leave_across_deadline_uses_carryover_only_until_31_march(self):
        self.make_expiry_notice(self.profile, date(2026, 3, 31))
        # Mon 30 Mar - Thu 2 Apr: 2 days before the deadline, 2 after.
        self.make_leave(
            self.profile,
            start=date(2026, 3, 30),
            end=date(2026, 4, 2),
            status=Leave.Status.APPROVED,
        )

        summary = get_employee_leave_year_summary(
            self.profile, 2026, as_of=date(2026, 4, 3))

        self.assertEqual(summary.carried_over_days, Decimal("20.00"))
        self.assertEqual(summary.carryover_used_days, Decimal("2.00"))
        self.assertEqual(summary.carryover_expired_days, Decimal("18.00"))
        self.assertEqual(summary.current_year_used_days, Decimal("2.00"))
        self.assertEqual(summary.remaining_days, Decimal("28.00"))

    def test_leave_across_new_year_is_counted_in_each_year(self):
        # Mon 29 Dec 2025 - Fri 2 Jan 2026; 1 Jan is a public holiday.
        self.make_leave(
            self.profile,
            start=date(2025, 12, 29),
            end=date(2026, 1, 2),
            status=Leave.Status.APPROVED,
        )

        summary_2025 = get_employee_leave_year_summary(
            self.profile, 2025, as_of=date(2026, 1, 3))
        summary_2026 = get_employee_leave_year_summary(
            self.profile, 2026, as_of=date(2026, 1, 3))

        self.assertEqual(
            summary_2025.annual_leave_taken_days, Decimal("3.00"))
        self.assertEqual(summary_2025.remaining_days, Decimal("17.00"))
        self.assertEqual(
            summary_2026.annual_leave_taken_days, Decimal("1.00"))
        self.assertEqual(summary_2026.carried_over_days, Decimal("17.00"))

    def test_only_approved_or_completed_annual_leave_is_counted(self):
        self.make_leave(
            self.profile, start=date(2026, 1, 5),
            status=Leave.Status.APPROVED)
        self.make_leave(
            self.profile, start=date(2026, 1, 12),
            status=Leave.Status.COMPLETED)
        self.make_leave(
            self.profile, start=date(2026, 1, 6),
            status=Leave.Status.PENDING)
        self.make_leave(
            self.profile, start=date(2026, 1, 7),
            status=Leave.Status.DENIED)
        self.make_leave(
            self.profile, start=date(2026, 1, 8),
            category=Leave.Category.SICK, status=Leave.Status.APPROVED)
        self.make_leave(
            self.profile, start=date(2026, 1, 9),
            category=Leave.Category.SPECIAL, status=Leave.Status.APPROVED)

        summary = get_employee_leave_year_summary(
            self.profile, 2026, as_of=date(2026, 2, 1))

        self.assertEqual(summary.annual_leave_taken_days, Decimal("2.00"))

    def test_half_day_leave_counts_as_half_a_day(self):
        self.make_leave(
            self.profile,
            start=date(2026, 1, 5),
            leave_type=Leave.LeaveType.HALF_DAY,
            status=Leave.Status.APPROVED,
        )

        summary = get_employee_leave_year_summary(
            self.profile, 2026, as_of=date(2026, 2, 1))

        self.assertEqual(summary.annual_leave_taken_days, Decimal("0.50"))

    def test_overspent_year_is_not_carried_over_as_a_negative_balance(self):
        _, overspender = self.make_user_profile(
            "overspender",
            initial_leave_days=Decimal("1.00"),
            annual_leave_days=Decimal("30.00"),
            created_at=timezone.make_aware(datetime(2025, 1, 2, 12, 0)),
        )
        # Mon-Wed, 3 days taken against an entitlement of 1.
        self.make_leave(
            overspender,
            start=date(2025, 6, 2),
            end=date(2025, 6, 4),
            status=Leave.Status.APPROVED,
        )

        summary_2025 = get_employee_leave_year_summary(
            overspender, 2025, as_of=date(2025, 12, 31))
        summary_2026 = get_employee_leave_year_summary(
            overspender, 2026, as_of=date(2026, 4, 1))

        self.assertEqual(summary_2025.remaining_days, Decimal("-2.00"))
        self.assertEqual(summary_2026.carried_over_days, Decimal("0"))
        self.assertEqual(summary_2026.remaining_days, Decimal("30.00"))

    def test_calculating_twice_does_not_create_duplicate_rows(self):
        get_employee_leave_year_summary(
            self.profile, 2026, as_of=date(2026, 2, 1))
        get_employee_leave_year_summary(
            self.profile, 2026, as_of=date(2026, 2, 1))

        years = EmployeeLeaveYear.objects.filter(
            user_profile=self.profile).values_list("year", flat=True)
        self.assertEqual(sorted(years), [2025, 2026])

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

    def test_prefetched_leaves_are_filtered_to_annual_category(self):
        annual = self.make_leave(
            self.profile, start=date(2026, 2, 2),
            status=Leave.Status.APPROVED)
        sick = self.make_leave(
            self.profile, start=date(2026, 2, 3),
            category=Leave.Category.SICK, status=Leave.Status.APPROVED)

        summary = get_employee_leave_year_summary(
            self.profile, 2026, as_of=date(2026, 2, 10),
            leaves_for_year=[annual, sick],
        )

        self.assertEqual(summary.annual_leave_taken_days, Decimal("1.00"))

    def change_agreement(self, *, initial=None, annual=None, as_of):
        """Changes the profile's agreement like the owner's form does."""
        previous = UserProfile.objects.get(pk=self.profile.pk)
        if initial is not None:
            self.profile.initial_leave_days = Decimal(initial)
        if annual is not None:
            self.profile.annual_leave_days = Decimal(annual)
        self.profile.save()
        apply_leave_agreement_change(previous, self.profile, as_of=as_of)

    def entitlements(self):
        return dict(EmployeeLeaveYear.objects.filter(
            user_profile=self.profile,
        ).values_list("year", "entitlement_days"))

    def test_agreement_change_applies_from_the_current_year_on(self):
        for year, days in ((2025, "20"), (2026, "30"), (2027, "30")):
            EmployeeLeaveYear.objects.create(
                user_profile=self.profile, year=year,
                entitlement_days=Decimal(days))

        self.change_agreement(
            initial="10", annual="25", as_of=date(2026, 5, 1))

        self.assertEqual(self.entitlements(), {
            2025: Decimal("20.00"),  # past: unchanged
            2026: Decimal("25.00"),
            2027: Decimal("25.00"),
        })

    def test_agreement_change_fills_missing_past_years_first(self):
        # No rows yet, e.g. nobody opened the leave pages in 2025/2026.
        self.change_agreement(annual="25", as_of=date(2027, 2, 1))

        self.assertEqual(self.entitlements(), {
            2025: Decimal("20.00"),  # previous initial days
            2026: Decimal("30.00"),  # previous annual days
        })
        # The new agreement counts from 2027. 2026's 30 unused days are
        # carried over, and so are 2025's 20: without a confirmed notice
        # they did not expire on 31 March 2026.
        summary = get_employee_leave_year_summary(
            self.profile, 2027, as_of=date(2027, 2, 1))
        self.assertEqual(summary.entitlement_days, Decimal("25.00"))
        self.assertEqual(summary.carried_over_days, Decimal("50.00"))

    def test_initial_days_change_counts_while_the_first_year_is_current(self):
        EmployeeLeaveYear.objects.create(
            user_profile=self.profile, year=2025,
            entitlement_days=Decimal("20"))

        self.change_agreement(initial="12", as_of=date(2025, 9, 1))

        self.assertEqual(self.entitlements(), {2025: Decimal("12.00")})

    def test_annual_leave_days_queries_when_no_leaves_are_passed(self):
        self.make_leave(
            self.profile,
            start=date(2026, 1, 5),
            end=date(2026, 1, 7),
            status=Leave.Status.APPROVED,
        )

        total = annual_leave_days(
            self.profile, 2026, date(2026, 1, 1), date(2026, 1, 31))

        self.assertEqual(total, Decimal("3.00"))


@FAST_TEST_SETTINGS
class LeaveExpiryNoticeServiceTests(AttendanceTestMixin, TestCase):
    """
    Carried-over leave only expires on 31 March, and the leave left at
    the end of the year only on 31 December, if the owner or an admin
    confirmed that the employee was warned (LeaveExpiryNotice).
    """

    def setUp(self):
        self.account = self.make_account()
        created_at = timezone.make_aware(datetime(2025, 6, 1, 12, 0))
        _, self.owner = self.make_user_profile(
            "notice-owner", account=self.account,
            role=UserProfile.Role.OWNER, created_at=created_at)
        _, self.admin = self.make_user_profile(
            "notice-admin", account=self.account,
            role=UserProfile.Role.ADMIN, created_at=created_at)
        _, self.staff = self.make_user_profile(
            "notice-staff", account=self.account, created_at=created_at)
        # 20 days from 2025 carried over into 2026
        self.deadline_2026 = date(2026, 3, 31)
        self.year_end_2026 = date(2026, 12, 31)

    def summary(self, profile, year=2026, as_of=date(2026, 4, 1)):
        # A fresh instance, so no confirmations are cached on it
        profile = UserProfile.objects.get(pk=profile.pk)
        return get_employee_leave_year_summary(profile, year, as_of=as_of)

    # ---- the rule ----

    def test_carryover_does_not_expire_without_a_confirmed_notice(self):
        summary = self.summary(self.staff)

        self.assertEqual(summary.carried_over_days, Decimal("20.00"))
        self.assertEqual(summary.carryover_expired_days, Decimal("0"))
        self.assertEqual(summary.remaining_days, Decimal("50.00"))
        self.assertIsNone(summary.expiry_notice)

    def test_unexpired_carryover_is_carried_into_the_next_year(self):
        summary = self.summary(self.staff, year=2027, as_of=date(2027, 1, 5))

        # 2026: 30 days + 20 not expired from 2025
        self.assertEqual(summary.carried_over_days, Decimal("50.00"))

    def test_carryover_expires_with_a_confirmed_notice(self):
        notice = self.make_expiry_notice(self.staff, self.deadline_2026)

        summary = self.summary(self.staff)

        self.assertEqual(summary.carryover_expired_days, Decimal("20.00"))
        self.assertEqual(summary.remaining_days, Decimal("30.00"))
        self.assertEqual(summary.expiry_notice, notice)

    def test_withdrawn_notice_does_not_let_carryover_expire(self):
        notice = self.make_expiry_notice(self.staff, self.deadline_2026)
        withdraw_expiry_notice(notice, self.owner)

        summary = self.summary(self.staff)

        self.assertEqual(summary.carryover_expired_days, Decimal("0"))
        self.assertIsNone(summary.expiry_notice)

    def test_notice_for_another_deadline_does_not_count(self):
        self.make_expiry_notice(self.staff, date(2027, 3, 31),
                                informed_on=date(2026, 1, 10))

        summary = self.summary(self.staff)

        self.assertEqual(summary.carryover_expired_days, Decimal("0"))

    def test_owner_carryover_never_expires_even_with_a_notice(self):
        self.make_expiry_notice(self.owner, self.deadline_2026)

        summary = self.summary(self.owner)

        self.assertFalse(leave_expires(self.owner, self.deadline_2026))
        self.assertEqual(summary.carryover_expired_days, Decimal("0"))
        self.assertEqual(summary.remaining_days, Decimal("50.00"))

    def test_nothing_expires_before_the_deadline_has_passed(self):
        self.make_expiry_notice(self.staff, self.deadline_2026)

        summary = self.summary(self.staff, as_of=self.deadline_2026)

        self.assertEqual(summary.carryover_expired_days, Decimal("0"))

    # ---- year end ----

    def test_leave_left_at_year_end_is_carried_over_without_a_notice(self):
        summary = self.summary(self.staff, as_of=date(2027, 1, 1))

        self.assertEqual(summary.year_end_expired_days, Decimal("0"))
        self.assertEqual(summary.remaining_days, Decimal("50.00"))
        self.assertIsNone(summary.year_end_notice)
        self.assertEqual(
            self.summary(self.staff, year=2027, as_of=date(2027, 1, 1))
            .carried_over_days, Decimal("50.00"))

    def test_leave_left_at_year_end_expires_with_a_year_end_notice(self):
        notice = self.make_expiry_notice(
            self.staff, self.year_end_2026, informed_on=date(2026, 10, 1))

        summary = self.summary(self.staff, as_of=date(2027, 1, 1))

        # 30 days of 2026 plus the 20 carried-over days that did not
        # expire on 31 March: they became part of 2026's leave
        self.assertEqual(summary.year_end_expired_days, Decimal("50.00"))
        self.assertEqual(summary.remaining_days, Decimal("0"))
        self.assertEqual(summary.year_end_notice, notice)
        self.assertIsNone(summary.expiry_notice)
        # Nothing is carried over into 2027
        self.assertEqual(
            self.summary(self.staff, year=2027, as_of=date(2027, 1, 1))
            .carried_over_days, Decimal("0"))

    def test_both_notices_let_carryover_and_year_end_leave_expire(self):
        self.make_expiry_notice(self.staff, self.deadline_2026)
        self.make_expiry_notice(
            self.staff, self.year_end_2026, informed_on=date(2026, 10, 1))

        summary = self.summary(self.staff, as_of=date(2027, 1, 1))

        self.assertEqual(summary.carryover_expired_days, Decimal("20.00"))
        self.assertEqual(summary.year_end_expired_days, Decimal("30.00"))
        self.assertEqual(summary.remaining_days, Decimal("0"))

    def test_leave_taken_does_not_expire_at_year_end(self):
        self.make_leave(
            self.staff,
            start=date(2026, 11, 2),
            end=date(2026, 11, 6),
            status=Leave.Status.APPROVED,
        )
        self.make_expiry_notice(
            self.staff, self.year_end_2026, informed_on=date(2026, 10, 1))

        summary = self.summary(self.staff, as_of=date(2027, 1, 1))

        self.assertGreater(summary.annual_leave_taken_days, Decimal("0"))
        self.assertEqual(
            summary.year_end_expired_days,
            Decimal("50.00") - summary.annual_leave_taken_days)
        self.assertEqual(summary.remaining_days, Decimal("0"))

    def test_nothing_expires_at_year_end_before_the_deadline_has_passed(self):
        self.make_expiry_notice(
            self.staff, self.year_end_2026, informed_on=date(2026, 10, 1))

        summary = self.summary(self.staff, as_of=self.year_end_2026)

        self.assertEqual(summary.year_end_expired_days, Decimal("0"))
        self.assertEqual(summary.remaining_days, Decimal("50.00"))

    def test_owner_leave_never_expires_at_year_end(self):
        self.make_expiry_notice(
            self.owner, self.year_end_2026, informed_on=date(2026, 10, 1))

        summary = self.summary(self.owner, as_of=date(2027, 1, 1))

        self.assertFalse(leave_expires(self.owner, self.year_end_2026))
        self.assertEqual(summary.year_end_expired_days, Decimal("0"))
        self.assertEqual(summary.remaining_days, Decimal("50.00"))

    def test_year_end_expiry_is_saved_on_the_leave_year(self):
        self.make_expiry_notice(
            self.staff, self.year_end_2026, informed_on=date(2026, 10, 1))

        self.summary(self.staff, as_of=date(2027, 1, 1))

        leave_year = EmployeeLeaveYear.objects.get(
            user_profile=self.staff, year=2026)
        self.assertEqual(leave_year.year_end_expired_days, Decimal("50.00"))
        self.assertEqual(leave_year.remaining_days, Decimal("0"))

    def test_only_one_active_notice_per_employee_and_deadline(self):
        self.make_expiry_notice(self.staff, self.deadline_2026)

        with self.assertRaises(IntegrityError), transaction.atomic():
            self.make_expiry_notice(self.staff, self.deadline_2026)

    def test_deadline_can_be_confirmed_again_after_withdrawing(self):
        notice = self.make_expiry_notice(self.staff, self.deadline_2026)
        withdraw_expiry_notice(notice, self.owner)

        self.make_expiry_notice(self.staff, self.deadline_2026)

        self.assertEqual(LeaveExpiryNotice.objects.filter(
            user_profile=self.staff).count(), 2)
        self.assertEqual(LeaveExpiryNotice.objects.active().filter(
            user_profile=self.staff).count(), 1)

    # ---- recording and withdrawing ----

    def test_record_saves_one_notice_per_employee(self):
        saved = record_expiry_notices(
            self.owner, [self.staff, self.admin], self.deadline_2026,
            date(2026, 1, 12))

        self.assertEqual(saved, 2)
        notice = LeaveExpiryNotice.objects.get(user_profile=self.staff)
        self.assertEqual(notice.deadline, self.deadline_2026)
        self.assertEqual(notice.informed_on, date(2026, 1, 12))
        self.assertEqual(notice.confirmed_by, self.owner)
        self.assertIsNotNone(notice.confirmed_at)
        self.assertTrue(notice.is_active)

    def test_record_skips_employees_already_confirmed(self):
        self.make_expiry_notice(self.staff, self.deadline_2026)

        saved = record_expiry_notices(
            self.owner, [self.staff, self.admin], self.deadline_2026,
            date(2026, 1, 12))

        self.assertEqual(saved, 1)
        self.assertEqual(LeaveExpiryNotice.objects.filter(
            user_profile=self.staff).count(), 1)

    def test_record_updates_a_summary_calculated_before(self):
        self.assertEqual(
            get_employee_leave_year_summary(
                self.staff, 2026, as_of=date(2026, 4, 1)
            ).carryover_expired_days,
            Decimal("0"))

        record_expiry_notices(
            self.owner, [self.staff], self.deadline_2026, date(2026, 1, 12))

        # Same instance: the confirmations cached on it are reloaded
        self.assertEqual(
            get_employee_leave_year_summary(
                self.staff, 2026, as_of=date(2026, 4, 1)
            ).carryover_expired_days,
            Decimal("20.00"))

    def test_withdraw_keeps_the_row_with_who_and_when(self):
        notice = self.make_expiry_notice(self.staff, self.deadline_2026)

        withdraw_expiry_notice(notice, self.admin)

        notice.refresh_from_db()
        self.assertFalse(notice.is_active)
        self.assertEqual(notice.withdrawn_by, self.admin)
        self.assertIsNotNone(notice.withdrawn_at)

    # ---- who can be confirmed ----

    def test_owner_may_confirm_for_all_employees_but_not_themselves(self):
        self.assertCountEqual(
            expiry_notice_profiles(self.owner), [self.admin, self.staff])

    def test_admin_may_confirm_for_others_but_not_themselves_or_owner(self):
        _, other_admin = self.make_user_profile(
            "notice-admin-2", account=self.account,
            role=UserProfile.Role.ADMIN)

        self.assertCountEqual(
            expiry_notice_profiles(self.admin), [self.staff, other_admin])

    def test_staff_may_confirm_for_nobody(self):
        self.assertFalse(expiry_notice_profiles(self.staff).exists())

    def test_removed_employees_and_other_accounts_are_not_listed(self):
        _, removed = self.make_user_profile(
            "notice-removed", account=self.account)
        removed.is_active = False
        removed.save()
        self.make_user_profile("notice-other-account")

        self.assertCountEqual(
            expiry_notice_profiles(self.owner), [self.admin, self.staff])

    def test_unconfirmed_profiles_leave_out_active_notices_only(self):
        self.make_expiry_notice(self.admin, self.deadline_2026)
        withdrawn = self.make_expiry_notice(self.staff, self.deadline_2026)
        withdraw_expiry_notice(withdrawn, self.owner)
        # A notice for another deadline doesn't count either
        self.make_expiry_notice(self.admin, date(2027, 3, 31),
                                informed_on=date(2026, 10, 1))

        self.assertCountEqual(
            unconfirmed_expiry_notice_profiles(
                self.owner, self.deadline_2026),
            [self.staff])

    # ---- dates ----

    def test_current_notice_deadline(self):
        # Q1: carried-over leave, 31 March
        for today in (date(2026, 1, 1), date(2026, 3, 31)):
            with self.subTest(today=today):
                self.assertEqual(
                    current_notice_deadline(today), date(2026, 3, 31))
        # Q2-Q4: the year's leave, 31 December
        for today in (date(2026, 4, 1), date(2026, 12, 31)):
            with self.subTest(today=today):
                self.assertEqual(
                    current_notice_deadline(today), date(2026, 12, 31))

    def test_notice_periods(self):
        self.assertEqual(notice_deadlines(2026),
                         [date(2026, 3, 31), date(2026, 12, 31)])
        self.assertEqual(year_end_deadline(2026), date(2026, 12, 31))
        self.assertTrue(is_carryover_deadline(date(2026, 3, 31)))
        self.assertFalse(is_carryover_deadline(date(2026, 12, 31)))
        self.assertEqual(
            notice_period_start(date(2026, 3, 31)), date(2026, 1, 1))
        self.assertEqual(
            notice_period_start(date(2026, 12, 31)), date(2026, 4, 1))

    def test_informed_on_range(self):
        # Q1: from 1 January up to today...
        self.assertEqual(
            informed_on_range(date(2027, 3, 31), date(2027, 2, 10)),
            (date(2027, 1, 1), date(2027, 2, 10)))
        # ...but never after the deadline
        self.assertEqual(
            informed_on_range(date(2026, 3, 31), date(2026, 11, 1)),
            (date(2026, 1, 1), date(2026, 3, 31)))
        # Q2-Q4: from 1 April
        self.assertEqual(
            informed_on_range(date(2026, 12, 31), date(2026, 11, 1)),
            (date(2026, 4, 1), date(2026, 11, 1)))

    def test_deadline_passed(self):
        # Notices can still be changed on the deadline itself...
        self.assertFalse(
            deadline_passed(date(2027, 3, 31), date(2027, 3, 31)))
        self.assertFalse(
            deadline_passed(date(2027, 3, 31), date(2026, 11, 1)))
        # ...but not from the next day on
        self.assertTrue(
            deadline_passed(date(2027, 3, 31), date(2027, 4, 1)))


# --------------------------------------------------------------------------
# Forms
# --------------------------------------------------------------------------

@FAST_TEST_SETTINGS
class AttendanceFormTests(AttendanceTestMixin, TestCase):
    def test_leave_request_form_accepts_valid_leave_request(self):
        form = LeaveRequestForm(data={
            "category": Leave.Category.ANNUAL,
            "date_start": "2026-01-05",
            "date_end": "2026-01-06",
            "leave_type": Leave.LeaveType.FULL_DAY,
        })

        self.assertTrue(form.is_valid(), form.errors)

    def test_leave_request_form_exposes_only_the_expected_fields(self):
        form = LeaveRequestForm()

        self.assertEqual(
            list(form.fields),
            ["category", "date_start", "date_end", "leave_type"],
        )

    def test_expiry_notice_form_rejects_informed_on_after_the_deadline(self):
        form = LeaveExpiryNoticeForm(
            data={"deadline": "2026-03-31", "informed_on": "2026-04-01"},
            employees=UserProfile.objects.none(),
            notice_deadline=date(2026, 3, 31),
            today=date(2026, 4, 2),
        )

        self.assertFalse(form.is_valid())
        self.assertEqual(form.errors["informed_on"], [
            "Der Hinweis muss spätestens am 31.03.2026 gegeben worden sein."])

    def test_leave_request_form_requires_all_fields(self):
        form = LeaveRequestForm(data={})

        self.assertFalse(form.is_valid())
        self.assertEqual(
            set(form.errors),
            {"category", "date_start", "date_end", "leave_type"},
        )

    def test_leave_request_form_rejects_unknown_category(self):
        form = LeaveRequestForm(data={
            "category": "holiday",
            "date_start": "2026-01-05",
            "date_end": "2026-01-06",
            "leave_type": Leave.LeaveType.FULL_DAY,
        })

        self.assertFalse(form.is_valid())
        self.assertIn("category", form.errors)

    def test_leave_request_form_uses_date_inputs(self):
        form = LeaveRequestForm()

        self.assertEqual(form.fields["date_start"].widget.input_type, "date")
        self.assertEqual(form.fields["date_end"].widget.input_type, "date")

    def test_date_fields_render_initial_values_as_iso_in_every_language(self):
        leave = Leave(
            date_start=date(2026, 11, 2), date_end=date(2026, 11, 3))
        for language in ("de", "en"):
            with self.subTest(language=language):
                with translation.override(language):
                    form = LeaveRequestForm(instance=leave)
                    html = str(form["date_start"]) + str(form["date_end"])
                self.assertIn('value="2026-11-02"', html)
                self.assertIn('value="2026-11-03"', html)
                self.assertNotIn("02.11.2026", html)

    def test_date_fields_have_datepicker_class_and_translated_placeholder(
        self,
    ):
        # flatpickr's visible input copies the class (styling: pointer
        # cursor, calendar icon). The format hint is a data attribute
        # (placeholder is invalid on type="date"); the init scripts copy
        # it to the visible input.
        expected = {"de": "TT.MM.JJJJ", "en": "DD.MM.YYYY"}
        for language, placeholder in expected.items():
            for form in (LeaveRequestForm, LeaveSummaryForm):
                with self.subTest(language=language, form=form.__name__):
                    with translation.override(language):
                        html = str(form()["date_start"])
                        html += str(form()["date_end"])
                    self.assertEqual(
                        html.count(f'data-placeholder="{placeholder}"'), 2)
                    self.assertNotIn(' placeholder=', html)
                    self.assertEqual(html.count("datepicker"), 2)

    def test_leave_summary_form_is_valid_without_any_filters(self):
        self.assertTrue(LeaveSummaryForm(data={}).is_valid())

    def test_leave_summary_form_accepts_valid_filters(self):
        form = LeaveSummaryForm(data={
            "category": Leave.Category.SICK,
            "leave_type": Leave.LeaveType.HALF_DAY,
            "status": Leave.Status.APPROVED,
            "date_start": "2026-01-01",
            "date_end": "2026-01-31",
        })

        self.assertTrue(form.is_valid(), form.errors)

    def test_leave_summary_form_rejects_invalid_choice_and_date(self):
        form = LeaveSummaryForm(data={
            "status": "bogus",
            "date_start": "not-a-date",
        })

        self.assertFalse(form.is_valid())
        self.assertIn("status", form.errors)
        self.assertIn("date_start", form.errors)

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

    def test_employee_update_form_saves_the_chosen_status(self):
        _, profile = self.make_user_profile("update-form")
        leave = self.make_leave(profile)

        form = EmployeeLeaveRequestUpdateForm(
            data={"status": Leave.Status.DENIED}, instance=leave)

        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        leave.refresh_from_db()
        self.assertEqual(leave.status, Leave.Status.DENIED)


# --------------------------------------------------------------------------
# Context processor
# --------------------------------------------------------------------------

@FAST_TEST_SETTINGS
class LeaveNotifyContextTests(AttendanceTestMixin, TestCase):
    def setUp(self):
        self.account = self.make_account()
        self.owner_user, _ = self.make_user_profile(
            "notify-owner", account=self.account,
            role=UserProfile.Role.OWNER)
        self.staff_user, self.staff_profile = self.make_user_profile(
            "notify-staff", account=self.account,
            role=UserProfile.Role.STAFF)

    def context_for(self, user):
        request = RequestFactory().get("/")
        request.user = user
        return leave_notify(request)

    def test_owner_is_notified_of_pending_leave_in_own_account(self):
        self.make_leave(self.staff_profile, status=Leave.Status.PENDING)

        self.assertTrue(
            self.context_for(self.owner_user)["leave_to_approve"])

    def test_owner_is_not_notified_without_pending_leave(self):
        self.make_leave(self.staff_profile, status=Leave.Status.APPROVED)

        self.assertFalse(
            self.context_for(self.owner_user)["leave_to_approve"])

    def test_owner_is_not_notified_about_other_accounts(self):
        _, other_profile = self.make_user_profile(
            "notify-other", account=self.make_account(name="Other GmbH"))
        self.make_leave(other_profile, status=Leave.Status.PENDING)

        self.assertFalse(
            self.context_for(self.owner_user)["leave_to_approve"])

    def test_staff_is_never_notified(self):
        self.make_leave(self.staff_profile, status=Leave.Status.PENDING)

        self.assertFalse(
            self.context_for(self.staff_user)["leave_to_approve"])

    def test_anonymous_user_is_not_notified(self):
        self.assertFalse(
            self.context_for(AnonymousUser())["leave_to_approve"])


# --------------------------------------------------------------------------
# Emails
# --------------------------------------------------------------------------

@FAST_TEST_SETTINGS
class LeaveEmailTests(AttendanceTestMixin, TestCase):
    def setUp(self):
        self.account = self.make_account()
        self.owner_user, self.owner_profile = self.make_user_profile(
            "mail-owner", account=self.account,
            role=UserProfile.Role.OWNER)
        self.staff_user, self.staff_profile = self.make_user_profile(
            "mail-staff", account=self.account,
            role=UserProfile.Role.STAFF)
        self.leave = self.make_leave(self.staff_profile)

    def test_send_leave_request_email_skips_silently_when_account_has_no_owner(self):  # noqa
        account = self.make_account(name="No Owner GmbH")
        _, staff_profile = self.make_user_profile(
            "no-owner-staff",
            account=account,
            role=UserProfile.Role.STAFF,
        )
        leave = self.make_leave(staff_profile)

        # Should not raise, even though the account has no owner profile
        # to notify.
        with self.assertLogs("attendance.utils", level="ERROR"):
            send_leave_request_email(account, leave)

        self.assertEqual(len(mail.outbox), 0)

    def test_leave_request_email_goes_to_the_owner(self):
        send_leave_request_email(self.account, self.leave)

        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.owner_user.email])

    def test_sent_email_is_logged_by_profile_not_address(self):
        # INFO lines go to the production logs: no email addresses
        with self.assertLogs("attendance.utils", level="INFO") as logs:
            send_leave_request_email(self.account, self.leave)

        output = "\n".join(logs.output)
        self.assertIn(
            f"email sent to profile {self.owner_profile.pk}", output)
        self.assertNotIn(self.owner_user.email, output)

    def add_admin(self, username, **kwargs):
        user, profile = self.make_user_profile(
            username, account=self.account, role=UserProfile.Role.ADMIN)
        for field, value in kwargs.items():
            setattr(profile, field, value)
        profile.save()
        return user, profile

    def recipients(self):
        return sorted(address for m in mail.outbox for address in m.to)

    def test_staff_request_email_goes_to_owner_and_every_admin(self):
        admin_1, _ = self.add_admin("mail-admin-1")
        admin_2, _ = self.add_admin("mail-admin-2")

        send_leave_request_email(self.account, self.leave)

        # One email per approver, nobody sees the other addresses
        self.assertEqual(len(mail.outbox), 3)
        self.assertTrue(all(len(m.to) == 1 for m in mail.outbox))
        self.assertEqual(self.recipients(), sorted([
            self.owner_user.email, admin_1.email, admin_2.email]))

    def test_admin_request_email_skips_the_requesting_admin(self):
        _, requesting_admin = self.add_admin("mail-admin-1")
        other_admin, _ = self.add_admin("mail-admin-2")
        leave = self.make_leave(requesting_admin)

        send_leave_request_email(self.account, leave)

        self.assertEqual(self.recipients(), sorted([
            self.owner_user.email, other_admin.email]))

    def test_owner_request_email_goes_to_the_owner_only(self):
        self.add_admin("mail-admin-1")
        leave = self.make_leave(self.owner_profile)

        send_leave_request_email(self.account, leave)

        self.assertEqual(self.recipients(), [self.owner_user.email])

    def test_removed_admin_gets_no_request_email(self):
        self.add_admin("mail-admin-gone", is_active=False)

        send_leave_request_email(self.account, self.leave)

        self.assertEqual(self.recipients(), [self.owner_user.email])

    def test_request_email_uses_each_approvers_language(self):
        self.set_language(self.owner_profile, "de")
        admin_user, _ = self.add_admin(
            "mail-admin-en", preferred_language="en")

        send_leave_request_email(self.account, self.leave)

        subjects = {m.to[0]: m.subject for m in mail.outbox}
        self.assertTrue(
            subjects[self.owner_user.email].startswith("Abwesenheitsantrag"))
        self.assertTrue(
            subjects[admin_user.email].startswith("Absence request"))

    def test_failed_email_does_not_stop_the_other_approvers(self):
        admin_user, _ = self.add_admin("mail-admin-1")
        real_send = EmailMultiAlternatives.send

        def send_or_fail(email, *args, **kwargs):
            if email.to == [self.owner_user.email]:
                raise RuntimeError("brevo down")
            return real_send(email, *args, **kwargs)

        with patch.object(EmailMultiAlternatives, "send", send_or_fail), \
                self.assertLogs("attendance.utils", level="ERROR"):
            send_leave_request_email(self.account, self.leave)

        self.assertEqual(self.recipients(), [admin_user.email])

    def test_decision_email_goes_to_the_employee(self):
        send_leave_request_decision_email(self.account, self.leave)

        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.staff_user.email])

    def set_language(self, profile, language):
        profile.preferred_language = language
        profile.save(update_fields=["preferred_language"])

    def test_decision_email_uses_the_employees_language(self):
        self.set_language(self.owner_profile, "de")
        self.set_language(self.staff_profile, "en")

        with translation.override("de"):
            send_leave_request_decision_email(self.account, self.leave)

            # The request's own language must not be switched by the email.
            self.assertEqual(translation.get_language(), "de")
        self.assertTrue(
            mail.outbox[0].subject.startswith("Absence request"),
            mail.outbox[0].subject,
        )
        self.assertIn('<html lang="en">', mail.outbox[0].alternatives[0][0])

    def test_request_email_uses_the_owners_language(self):
        for owner_language, employee_language, subject_start in (
            ("de", "en", "Abwesenheitsantrag von Test User"),
            ("en", "de", "Absence request from Test User"),
        ):
            with self.subTest(owner=owner_language):
                mail.outbox = []
                self.set_language(self.owner_profile, owner_language)
                self.set_language(self.staff_profile, employee_language)

                send_leave_request_email(self.account, self.leave)

                self.assertTrue(
                    mail.outbox[0].subject.startswith(subject_start),
                    mail.outbox[0].subject,
                )
                self.assertIn(
                    f'<html lang="{owner_language}">',
                    mail.outbox[0].alternatives[0][0])

    def test_request_email_greets_the_owner_by_name(self):
        self.owner_profile.first_name = "Olivia"
        self.owner_profile.save(update_fields=["first_name"])

        for owner_language, greeting in (
            ("de", "Hallo Olivia,"),
            ("en", "Hello Olivia,"),
        ):
            with self.subTest(owner=owner_language):
                mail.outbox = []
                self.set_language(self.owner_profile, owner_language)

                send_leave_request_email(self.account, self.leave)

                email = mail.outbox[0]
                self.assertIn(greeting, email.body)
                self.assertIn(greeting, email.alternatives[0][0])

    def test_plain_text_emails_are_not_html_escaped(self):
        self.staff_profile.first_name = "D'Arcy"
        self.staff_profile.last_name = "O'Brien & Co"
        self.staff_profile.save(update_fields=["first_name", "last_name"])

        send_leave_request_email(self.account, self.leave)
        send_leave_request_decision_email(self.account, self.leave)

        request_email, decision_email = mail.outbox
        self.assertIn("D'Arcy O'Brien & Co", request_email.subject)
        self.assertIn("D'Arcy O'Brien & Co", request_email.body)
        self.assertIn("Hallo D'Arcy,", decision_email.body)
        # The HTML part still escapes it, as HTML must
        self.assertIn(
            "D&#x27;Arcy O&#x27;Brien &amp; Co",
            request_email.alternatives[0][0])


# --------------------------------------------------------------------------
# Access control (all attendance URLs)
# --------------------------------------------------------------------------

@FAST_TEST_SETTINGS
class AttendanceAccessControlTests(AttendanceTestMixin, TestCase):
    def setUp(self):
        self.account = self.make_account()
        self.owner_user, self.owner_profile = self.make_user_profile(
            "access-owner", account=self.account,
            role=UserProfile.Role.OWNER)
        self.staff_user, self.staff_profile = self.make_user_profile(
            "access-staff", account=self.account,
            role=UserProfile.Role.STAFF)
        self.leave = self.make_leave(self.staff_profile)

        self.owner_only_urls = [
            reverse("team_leave_requests"),
            reverse("employee_overview"),
            reverse("team_hours_overview"),
            reverse("owner_hours_dashboard"),
            reverse("team_calendar"),
            reverse("employee_leave_request", args=[self.leave.pk]),
            reverse("working_hours_detail", args=[self.staff_profile.pk]),
            reverse("leave_expiry_notices"),
            reverse("leave_expiry_notice_withdraw", args=[1]),
        ]
        self.login_only_urls = [
            reverse("working_hours"),
            reverse("leave_dashboard"),
            reverse("leave_request"),
            reverse("leave_summary"),
            reverse("leave_year_summary"),
            reverse("leave_edit", args=[self.leave.pk]),
            reverse("leave_withdraw", args=[self.leave.pk]),
        ]

    def test_anonymous_users_are_redirected_to_login_everywhere(self):
        for url in self.owner_only_urls + self.login_only_urls:
            with self.subTest(url=url):
                response = self.client.get(url)

                self.assertEqual(response.status_code, 302)
                self.assertIn("/accounts/login/", response["Location"])

    def test_staff_is_redirected_to_dashboard_from_owner_only_pages(self):
        self.login(self.staff_user)

        for url in self.owner_only_urls:
            with self.subTest(url=url):
                response = self.client.get(url)

                self.assertRedirects(
                    response, reverse("dashboard"),
                    fetch_redirect_response=False,
                )


# --------------------------------------------------------------------------
# Leave views (employee side)
# --------------------------------------------------------------------------

@FAST_TEST_SETTINGS
class LeaveRequestViewTests(AttendanceTestMixin, TestCase):
    def setUp(self):
        self.user, self.profile = self.make_user_profile("leave-user")

    def valid_data(self, **overrides):
        data = {
            "category": Leave.Category.ANNUAL,
            "date_start": "2026-01-05",
            "date_end": "2026-01-06",
            "leave_type": Leave.LeaveType.FULL_DAY,
        }
        data.update(overrides)
        return data

    def test_login_required_for_leave_request_page(self):
        response = self.client.get(reverse("leave_request"))

        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response["Location"])

    def test_leave_request_page_renders_empty_form(self):
        self.login(self.user)

        response = self.client.get(reverse("leave_request"))

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["leave_request_form"].is_bound)

    def test_user_can_submit_leave_request(self):
        self.login(self.user)

        response = self.client.post(
            reverse("leave_request"), self.valid_data())

        self.assertRedirects(response, reverse("leave_summary"))
        leave = Leave.objects.get()
        self.assertEqual(leave.user_profile, self.profile)
        self.assertEqual(leave.status, Leave.Status.PENDING)

    def test_incomplete_form_is_redisplayed_with_errors(self):
        self.login(self.user)

        response = self.client.post(reverse("leave_request"), {})

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["leave_request_form"].errors)
        self.assertEqual(Leave.objects.count(), 0)

    def test_leave_request_rejects_end_date_before_start_date(self):
        self.login(self.user)

        response = self.client.post(reverse("leave_request"), self.valid_data(
            date_start="2026-01-06", date_end="2026-01-05"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Leave.objects.count(), 0)
        self.assertEqual(self.message_levels(response), [messages.WARNING])

    def test_leave_request_rejects_overlapping_active_leave(self):
        self.make_leave(
            self.profile,
            start=date(2026, 1, 5),
            end=date(2026, 1, 7),
            status=Leave.Status.APPROVED,
        )
        self.login(self.user)

        response = self.client.post(reverse("leave_request"), self.valid_data(
            date_start="2026-01-07", date_end="2026-01-08"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Leave.objects.count(), 1)

    def test_leave_request_allows_dates_of_withdrawn_leave(self):
        self.make_leave(
            self.profile,
            start=date(2026, 1, 5),
            end=date(2026, 1, 6),
            status=Leave.Status.WITHDRAWN,
        )
        self.login(self.user)

        response = self.client.post(
            reverse("leave_request"), self.valid_data())

        self.assertRedirects(response, reverse("leave_summary"))
        self.assertEqual(Leave.objects.count(), 2)

    def test_leave_is_saved_even_if_the_notification_email_fails(self):
        self.login(self.user)

        with patch(
            "attendance.views.send_leave_request_email",
            side_effect=Exception("mail down"),
        ):
            with self.assertLogs("attendance.views", level="ERROR"):
                response = self.client.post(
                    reverse("leave_request"), self.valid_data())

        self.assertRedirects(response, reverse("leave_summary"))
        self.assertEqual(Leave.objects.count(), 1)

    def test_new_and_edited_requests_notify_the_owner(self):
        owner_user, _ = self.make_user_profile(
            "leave-owner", account=self.profile.account,
            role=UserProfile.Role.OWNER)
        self.login(self.user)

        self.client.post(reverse("leave_request"), self.valid_data())
        leave = Leave.objects.get()
        self.client.post(
            reverse("leave_edit", args=[leave.pk]),
            self.valid_data(date_end="2026-01-07"),
        )

        self.assertEqual(
            [email.to for email in mail.outbox],
            [[owner_user.email], [owner_user.email]],
        )

    def test_denied_or_withdrawn_leave_cannot_be_edited_or_withdrawn(self):
        self.login(self.user)

        for status in (Leave.Status.DENIED, Leave.Status.WITHDRAWN):
            with self.subTest(status=status):
                leave = self.make_leave(
                    self.profile, start=date(2026, 1, 5), status=status)

                edit = self.client.post(
                    reverse("leave_edit", args=[leave.pk]),
                    self.valid_data(category=Leave.Category.SPECIAL),
                )
                withdraw = self.client.post(
                    reverse("leave_withdraw", args=[leave.pk]))

                self.assertRedirects(edit, reverse("leave_summary"))
                self.assertRedirects(withdraw, reverse("leave_summary"))
                leave.refresh_from_db()
                self.assertEqual(leave.status, status)
                self.assertEqual(leave.category, Leave.Category.ANNUAL)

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

    def test_user_can_withdraw_approved_leave(self):
        # Upcoming leave: once its last day has passed it can't be withdrawn
        leave = self.make_leave(
            self.profile, start=date.today() + timedelta(days=30),
            status=Leave.Status.APPROVED)
        self.login(self.user)

        self.client.post(reverse("leave_withdraw", args=[leave.pk]))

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

    def test_approved_leave_that_has_ended_cannot_be_edited_or_withdrawn(
        self,
    ):
        # Still APPROVED: it only becomes COMPLETED when the employee
        # opens the leave summary. Withdrawing it gave the days back.
        yesterday = date.today() - timedelta(days=1)
        leave = self.make_leave(
            self.profile, start=yesterday, status=Leave.Status.APPROVED)
        self.login(self.user)

        edit = self.client.post(
            reverse("leave_edit", args=[leave.pk]),
            self.valid_data(category=Leave.Category.SPECIAL),
        )
        withdraw = self.client.post(
            reverse("leave_withdraw", args=[leave.pk]))

        # Not fetched: opening the summary would mark it COMPLETED
        self.assertRedirects(
            edit, reverse("leave_summary"), fetch_redirect_response=False)
        self.assertRedirects(
            withdraw, reverse("leave_summary"),
            fetch_redirect_response=False)
        leave.refresh_from_db()
        self.assertEqual(leave.status, Leave.Status.APPROVED)
        self.assertEqual(leave.category, Leave.Category.ANNUAL)

    def test_approved_leave_can_be_withdrawn_on_its_last_day(self):
        leave = self.make_leave(
            self.profile, start=date.today(), status=Leave.Status.APPROVED)
        self.login(self.user)

        self.client.post(reverse("leave_withdraw", args=[leave.pk]))

        leave.refresh_from_db()
        self.assertEqual(leave.status, Leave.Status.WITHDRAWN)

    def test_withdraw_only_accepts_post(self):
        leave = self.make_leave(self.profile)
        self.login(self.user)

        response = self.client.get(reverse("leave_withdraw", args=[leave.pk]))

        self.assertEqual(response.status_code, 405)
        leave.refresh_from_db()
        self.assertEqual(leave.status, Leave.Status.PENDING)

    def test_user_cannot_withdraw_someone_elses_leave(self):
        _, other_profile = self.make_user_profile("leave-other")
        leave = self.make_leave(other_profile)
        self.login(self.user)

        response = self.client.post(reverse("leave_withdraw", args=[leave.pk]))

        self.assertEqual(response.status_code, 404)
        leave.refresh_from_db()
        self.assertEqual(leave.status, Leave.Status.PENDING)

    def test_edit_page_prefills_the_existing_leave(self):
        leave = self.make_leave(self.profile)
        self.login(self.user)

        response = self.client.get(reverse("leave_edit", args=[leave.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context["leave_request_form"].instance, leave)

    def test_edit_page_renders_existing_dates_as_iso(self):
        # type="date" and flatpickr (dateFormat "Y-m-d") need ISO values.
        # The German locale format (02.11.2026) is not parsed: flatpickr
        # showed 01.01.2026 and native date inputs stayed empty.
        leave = self.make_leave(
            self.profile, start=date(2026, 11, 2), end=date(2026, 11, 3))
        self.login(self.user)

        response = self.client.get(reverse("leave_edit", args=[leave.pk]))

        self.assertContains(response, 'value="2026-11-02"')
        self.assertContains(response, 'value="2026-11-03"')
        self.assertNotContains(response, "02.11.2026")
        self.assertNotContains(response, "03.11.2026")

    def test_editing_approved_leave_resets_status_to_pending(self):
        start = date.today() + timedelta(days=30)
        leave = self.make_leave(
            self.profile,
            start=start,
            end=start,
            status=Leave.Status.APPROVED,
        )
        Leave.objects.filter(pk=leave.pk).update(
            approved_by=self.profile, approved_at=timezone.now())
        self.login(self.user)

        new_day = (start + timedelta(days=1)).isoformat()
        response = self.client.post(reverse("leave_edit", args=[leave.pk]), {
            "category": Leave.Category.SPECIAL,
            "date_start": new_day,
            "date_end": new_day,
            "leave_type": Leave.LeaveType.HALF_DAY,
        })

        self.assertRedirects(response, reverse("leave_summary"))
        leave.refresh_from_db()
        self.assertEqual(leave.category, Leave.Category.SPECIAL)
        self.assertEqual(leave.status, Leave.Status.PENDING)
        self.assertEqual(leave.leave_type, Leave.LeaveType.HALF_DAY)
        # The earlier decision no longer applies to the changed request
        self.assertIsNone(leave.approved_by)
        self.assertIsNone(leave.approved_at)

    def test_leave_can_be_edited_within_its_own_dates(self):
        leave = self.make_leave(
            self.profile, start=date(2026, 1, 5), end=date(2026, 1, 6))
        self.login(self.user)

        # Same dates as the leave itself: must not clash with itself.
        response = self.client.post(
            reverse("leave_edit", args=[leave.pk]),
            self.valid_data(category=Leave.Category.SPECIAL),
        )

        self.assertRedirects(response, reverse("leave_summary"))
        leave.refresh_from_db()
        self.assertEqual(leave.category, Leave.Category.SPECIAL)

    def test_edit_rejects_overlap_with_another_leave(self):
        leave = self.make_leave(self.profile, start=date(2026, 1, 5))
        self.make_leave(
            self.profile, start=date(2026, 1, 6), end=date(2026, 1, 7),
            status=Leave.Status.APPROVED)
        self.login(self.user)

        response = self.client.post(
            reverse("leave_edit", args=[leave.pk]),
            self.valid_data(date_start="2026-01-05", date_end="2026-01-06"),
        )

        self.assertEqual(response.status_code, 200)
        leave.refresh_from_db()
        self.assertEqual(leave.date_end, date(2026, 1, 5))

    def test_edit_rejects_end_date_before_start_date(self):
        leave = self.make_leave(self.profile, start=date(2026, 1, 5))
        self.login(self.user)

        response = self.client.post(
            reverse("leave_edit", args=[leave.pk]),
            self.valid_data(date_start="2026-01-09", date_end="2026-01-08"),
        )

        self.assertEqual(response.status_code, 200)
        leave.refresh_from_db()
        self.assertEqual(leave.date_start, date(2026, 1, 5))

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

    def test_user_cannot_edit_someone_elses_leave(self):
        _, other_profile = self.make_user_profile("leave-other-edit")
        leave = self.make_leave(other_profile)
        self.login(self.user)

        response = self.client.post(
            reverse("leave_edit", args=[leave.pk]), self.valid_data())

        self.assertEqual(response.status_code, 404)

    def test_leave_dashboard_renders_for_logged_in_user(self):
        self.login(self.user)

        response = self.client.get(reverse("leave_dashboard"))

        self.assertEqual(response.status_code, 200)


@FAST_TEST_SETTINGS
class LeaveSummaryViewTests(AttendanceTestMixin, TestCase):
    def setUp(self):
        self.user, self.profile = self.make_user_profile("summary-user")
        self.other_user, self.other_profile = self.make_user_profile("other")
        self.year = date.today().year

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

    @patch("attendance.views.deadline", return_value=None)
    @patch("attendance.views.get_employee_leave_year_summary")
    def test_leave_ending_today_and_other_users_leave_stay_approved(
        self,
        summary_mock,
        deadline_mock,
    ):
        summary_mock.return_value = empty_leave_year_summary(self.year)
        ends_today = self.make_leave(
            self.profile, start=date.today(), status=Leave.Status.APPROVED)
        others_past_leave = self.make_leave(
            self.other_profile,
            start=date.today() - timedelta(days=3),
            end=date.today() - timedelta(days=1),
            status=Leave.Status.APPROVED,
        )
        self.login(self.user)

        self.client.get(reverse("leave_summary"))

        ends_today.refresh_from_db()
        others_past_leave.refresh_from_db()
        self.assertEqual(ends_today.status, Leave.Status.APPROVED)
        self.assertEqual(others_past_leave.status, Leave.Status.APPROVED)

    @patch("attendance.views.deadline", return_value=None)
    @patch("attendance.views.get_employee_leave_year_summary")
    def test_leave_summary_filters_by_status_and_leave_type(
        self,
        summary_mock,
        deadline_mock,
    ):
        summary_mock.return_value = empty_leave_year_summary(self.year)
        monday = first_monday(self.year)
        match = self.make_leave(
            self.profile, start=monday,
            leave_type=Leave.LeaveType.HALF_DAY,
            status=Leave.Status.DENIED)
        self.make_leave(  # right type, wrong status
            self.profile, start=monday + timedelta(days=1),
            leave_type=Leave.LeaveType.HALF_DAY,
            status=Leave.Status.PENDING)
        self.make_leave(  # right status, wrong type
            self.profile, start=monday + timedelta(days=2),
            status=Leave.Status.DENIED)
        self.login(self.user)

        response = self.client.get(reverse("leave_summary"), {
            "status": Leave.Status.DENIED,
            "leave_type": Leave.LeaveType.HALF_DAY,
        })

        self.assertEqual(list(response.context["leave_list"]), [match])

    @patch("attendance.views.deadline", return_value=None)
    @patch("attendance.views.get_employee_leave_year_summary")
    def test_leave_summary_shows_no_totals_per_category(
        self,
        summary_mock,
        deadline_mock,
    ):
        summary_mock.return_value = empty_leave_year_summary(self.year)
        monday = first_monday(self.year)
        self.make_leave(
            self.profile, start=monday,
            category=Leave.Category.SICK, status=Leave.Status.APPROVED)
        self.make_leave(
            self.profile, start=monday + timedelta(days=1),
            category=Leave.Category.SPECIAL, status=Leave.Status.COMPLETED)
        self.login(self.user)

        with patch(HOLIDAYS_PATH, return_value={}):
            response = self.client.get(reverse("leave_summary"))

        # The summary is the annual leave of leave_year_summary only
        for total in ("annual_leave_taken", "sick_leave_taken",
                      "special_leave_taken"):
            self.assertNotIn(total, response.context)
        self.assertNotContains(response, "Krankheitstage")

    @patch("attendance.views.deadline", return_value=None)
    @patch("attendance.views.get_employee_leave_year_summary")
    def test_leave_summary_date_filter_narrows_list_and_updates_context(
        self,
        summary_mock,
        deadline_mock,
    ):
        summary_mock.return_value = empty_leave_year_summary(self.year)
        self.make_leave(self.profile, start=date(self.year, 1, 5))
        in_range = self.make_leave(
            self.profile, start=date(self.year, 3, 10))
        self.login(self.user)

        response = self.client.get(reverse("leave_summary"), {
            "date_start": f"{self.year}-03-01",
            "date_end": f"{self.year}-03-31",
        })

        self.assertEqual(list(response.context["leave_list"]), [in_range])
        self.assertEqual(
            response.context["start_date"], date(self.year, 3, 1))
        self.assertEqual(
            response.context["end_date"], date(self.year, 3, 31))

    @patch("attendance.views.deadline", return_value=None)
    @patch("attendance.views.get_employee_leave_year_summary")
    def test_leave_summary_ignores_an_invalid_filter_form(
        self,
        summary_mock,
        deadline_mock,
    ):
        summary_mock.return_value = empty_leave_year_summary(self.year)
        leave = self.make_leave(self.profile, start=date(self.year, 1, 5))
        self.login(self.user)

        response = self.client.get(
            reverse("leave_summary"), {"status": "bogus"})

        self.assertEqual(list(response.context["leave_list"]), [leave])
        self.assertEqual(
            response.context["start_date"], date(self.year, 1, 1))

    @patch("attendance.views.deadline", return_value=None)
    @patch("attendance.views.get_employee_leave_year_summary")
    def test_leave_summary_limit_controls_page_size_and_keeps_filters(
        self,
        summary_mock,
        deadline_mock,
    ):
        summary_mock.return_value = empty_leave_year_summary(self.year)
        monday = first_monday(self.year)
        for offset in range(3):
            self.make_leave(
                self.profile, start=monday + timedelta(days=offset),
                category=Leave.Category.ANNUAL)
        self.login(self.user)

        response = self.client.get(reverse("leave_summary"), {
            "category": Leave.Category.ANNUAL,
            "limit": 2,
        })

        self.assertTrue(response.context["is_paginated"])
        self.assertEqual(response.context["paginator"].per_page, 2)
        self.assertEqual(len(response.context["leave_list"]), 2)
        # "limit" is stripped so pagination links can add it back.
        self.assertEqual(
            response.context["query_string"],
            f"category={Leave.Category.ANNUAL}",
        )

    @patch("attendance.views.deadline", return_value=None)
    @patch("attendance.views.get_employee_leave_year_summary")
    def test_leave_summary_limit_ignores_invalid_and_caps_huge_values(
        self,
        summary_mock,
        deadline_mock,
    ):
        summary_mock.return_value = empty_leave_year_summary(self.year)
        monday = first_monday(self.year)
        for offset in range(12):
            self.make_leave(
                self.profile, start=monday + timedelta(days=offset))
        self.login(self.user)

        for bad_value in ("abc", "", "0", "-5"):
            with self.subTest(limit=bad_value):
                response = self.client.get(
                    reverse("leave_summary"), {"limit": bad_value})

                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context["paginator"].per_page, 10)

        response = self.client.get(reverse("leave_summary"), {"limit": 5000})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["paginator"].per_page, 1000)

    # ---- year navigation, as in the team overview ----

    def test_leave_summary_year_navigation_context(self):
        self.login(self.user)

        response = self.client.get(
            reverse("leave_summary"), {"year": self.year - 1})

        self.assertEqual(response.context["year"], self.year - 1)
        self.assertEqual(response.context["prev_year"], self.year - 2)
        self.assertEqual(response.context["next_year"], self.year)
        self.assertEqual(response.context["this_year"], self.year)
        self.assertEqual(response.context["max_year"], self.year + 1)
        self.assertTemplateUsed(response, "attendance/_year_navigation.html")

    def test_year_changes_the_summary_table_but_not_the_list(self):
        self.make_leave(self.profile, start=date(self.year - 1, 6, 1))
        this_year = self.make_leave(
            self.profile, start=date(self.year, 6, 1))
        self.login(self.user)

        response = self.client.get(
            reverse("leave_summary"), {"year": self.year - 1})

        # The list keeps the current year, which its filter can change
        self.assertEqual(list(response.context["leave_list"]), [this_year])
        self.assertEqual(
            response.context["start_date"], date(self.year, 1, 1))
        self.assertEqual(
            response.context["end_date"], date(self.year, 12, 31))
        self.assertEqual(
            response.context["leave_year_summary"].year, self.year - 1)
        self.assertEqual(
            response.context["carryover_deadline"],
            date(self.year - 1, 3, 31))

    def test_leave_summary_date_filter_sets_the_list_range(self):
        self.login(self.user)

        response = self.client.get(reverse("leave_summary"), {
            "year": self.year - 1,
            "date_start": f"{self.year}-03-01",
        })

        self.assertEqual(
            response.context["start_date"], date(self.year, 3, 1))
        self.assertEqual(
            response.context["leave_year_summary"].year, self.year - 1)

    def test_leave_summary_falls_back_to_this_year_on_bad_input(self):
        self.login(self.user)

        for year in ("abc", "0", "-3", "10000", str(self.year + 2)):
            with self.subTest(year=year):
                response = self.client.get(
                    reverse("leave_summary"), {"year": year})

                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context["year"], self.year)

        self.assertFalse(EmployeeLeaveYear.objects.filter(
            year__gt=self.year + 1).exists())

    def test_leave_summary_year_links_keep_the_list_as_it_is(self):
        self.login(self.user)

        response = self.client.get(reverse("leave_summary"), {
            "year": self.year,
            "category": Leave.Category.ANNUAL,
            "date_start": f"{self.year}-03-01",
            "limit": "20",
        })

        query = f"category=annual&date_start={self.year}-03-01&limit=20"
        self.assertEqual(response.context["year_nav_query"], query)
        # ...and jump back to the summary table
        self.assertContains(
            response,
            f'href="?year={self.year - 1}&amp;'
            f'{query.replace("&", "&amp;")}#leave-year-summary"')

    def test_leave_summary_year_navigation_is_below_the_summary_table(self):
        self.login(self.user)

        response = self.client.get(reverse("leave_summary"))

        html = response.content.decode()
        table = html.index('id="leave-year-summary"')
        self.assertGreater(html.index('id="prev"'), table)
        self.assertGreater(html.index('id="next"'), table)
        # The year is no heading there: the page has its own h1
        self.assertNotIn(f"<h1 class=\"text-center m-0\">{self.year}", html)

    def test_leave_summary_table_can_be_swapped_without_reloading(self):
        self.login(self.user)

        response = self.client.get(reverse("leave_summary"))

        # leave_summary.js loads another year into this container
        self.assertContains(
            response,
            f'<div id="leave-year-summary" class="mt-5" '
            f'data-partial-url="{reverse("leave_year_summary")}">')
        self.assertTemplateUsed(
            response, "attendance/_leave_year_summary.html")
        self.assertContains(response, "data-year-link", count=3)
        # ...and updates the year these carry
        self.assertContains(response, "data-keeps-year", count=2)

    def test_leave_year_summary_partial_holds_only_the_table(self):
        self.login(self.user)

        response = self.client.get(reverse("leave_year_summary"), {
            "year": self.year - 1,
            "category": Leave.Category.ANNUAL,
        })

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(
            response, "attendance/_leave_year_summary.html")
        self.assertTemplateNotUsed(response, "base.html")
        self.assertEqual(
            response.context["leave_year_summary"].year, self.year - 1)
        html = response.content.decode()
        self.assertNotIn("<html", html)
        self.assertNotIn('id="leave-year-summary"', html)
        self.assertIn(f"<td>{self.year - 1}</td>", html)
        # The links point at the page, keeping the list's filters
        self.assertIn(
            f'href="?year={self.year - 2}&amp;category=annual'
            '#leave-year-summary"', html)

    def test_leave_year_summary_partial_shows_only_the_users_own_year(self):
        EmployeeLeaveYear.objects.create(
            user_profile=self.other_profile, year=self.year,
            entitlement_days=Decimal("99"))
        self.login(self.user)

        response = self.client.get(reverse("leave_year_summary"))

        # The user's first year: their initial days, not the other's 99
        self.assertEqual(
            response.context["leave_year_summary"].entitlement_days,
            Decimal("20.00"))
        self.assertNotContains(response, ">99<")

    def test_leave_year_summary_partial_falls_back_to_this_year(self):
        self.login(self.user)

        response = self.client.get(
            reverse("leave_year_summary"), {"year": "10000"})

        self.assertEqual(response.context["year"], self.year)

    def test_leave_summary_filter_form_keeps_the_year(self):
        self.login(self.user)

        response = self.client.get(
            reverse("leave_summary"), {"year": self.year - 1})

        self.assertContains(
            response,
            f'<input type="hidden" name="year" value="{self.year - 1}" '
            'data-keeps-year>',
            html=True)
        self.assertContains(
            response,
            f'href="{reverse("leave_summary")}?year={self.year - 1}"')


# --------------------------------------------------------------------------
# Leave views (owner side)
# --------------------------------------------------------------------------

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

    def test_pending_requests_are_ordered_by_start_date(self):
        later = self.make_leave(
            self.staff_profile, start=date(2026, 2, 2))
        earlier = self.make_leave(
            self.staff_profile, start=date(2026, 1, 5))
        self.login(self.owner_user)

        response = self.client.get(reverse("team_leave_requests"))

        self.assertEqual(
            list(response.context["leave_requests"]), [earlier, later])

    def test_owner_can_approve_pending_leave_request(self):
        leave = self.make_leave(
            self.staff_profile,
            start=date(2026, 1, 5),
            status=Leave.Status.PENDING,
        )
        self.login(self.owner_user)

        response = self.client.post(
            reverse("employee_leave_request", args=[leave.pk]),
            self.decision_data(leave, Leave.Status.APPROVED),
        )

        self.assertRedirects(response, reverse("team_leave_requests"))
        leave.refresh_from_db()
        self.assertEqual(leave.status, Leave.Status.APPROVED)
        self.assertEqual(leave.approved_by, self.owner_profile)
        self.assertIsNotNone(leave.approved_at)

    def test_owner_can_deny_pending_leave_request(self):
        leave = self.make_leave(self.staff_profile)
        self.login(self.owner_user)

        self.client.post(
            reverse("employee_leave_request", args=[leave.pk]),
            self.decision_data(leave, Leave.Status.DENIED),
        )

        leave.refresh_from_db()
        self.assertEqual(leave.status, Leave.Status.DENIED)
        self.assertEqual(leave.approved_by, self.owner_profile)

    def test_decision_email_is_sent_to_the_employee(self):
        leave = self.make_leave(self.staff_profile)
        self.login(self.owner_user)

        self.client.post(
            reverse("employee_leave_request", args=[leave.pk]),
            self.decision_data(leave, Leave.Status.APPROVED),
        )

        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.staff_user.email])
        # The email is sent before the save, so it must already carry the
        # decision, not the old "Ausstehend" status.
        self.assertIn("Genehmigt", mail.outbox[0].subject)
        self.assertNotIn("Ausstehend", mail.outbox[0].subject)

    def test_decision_is_saved_even_if_the_email_fails(self):
        leave = self.make_leave(self.staff_profile)
        self.login(self.owner_user)

        with patch(
            "attendance.views.send_leave_request_decision_email",
            side_effect=Exception("mail down"),
        ):
            with self.assertLogs("attendance.views", level="ERROR"):
                response = self.client.post(
                    reverse("employee_leave_request", args=[leave.pk]),
                    self.decision_data(leave, Leave.Status.APPROVED),
                )

        self.assertRedirects(response, reverse("team_leave_requests"))
        leave.refresh_from_db()
        self.assertEqual(leave.status, Leave.Status.APPROVED)

    def test_only_approve_or_deny_are_accepted_as_a_decision(self):
        leave = self.make_leave(self.staff_profile)
        self.login(self.owner_user)

        response = self.client.post(
            reverse("employee_leave_request", args=[leave.pk]),
            self.decision_data(leave, Leave.Status.COMPLETED),
        )

        self.assertEqual(response.status_code, 200)
        leave.refresh_from_db()
        self.assertEqual(leave.status, Leave.Status.PENDING)

    def test_already_decided_leave_can_not_be_decided_again(self):
        leave = self.make_leave(
            self.staff_profile, status=Leave.Status.APPROVED)
        self.login(self.owner_user)

        response = self.client.post(
            reverse("employee_leave_request", args=[leave.pk]),
            self.decision_data(leave, Leave.Status.DENIED),
        )

        self.assertEqual(response.status_code, 404)
        leave.refresh_from_db()
        self.assertEqual(leave.status, Leave.Status.APPROVED)

    def test_owner_cannot_update_other_account_leave_request(self):
        leave = self.make_leave(
            self.other_profile,
            start=date(2026, 1, 5),
            status=Leave.Status.PENDING,
        )
        self.login(self.owner_user)

        response = self.client.post(
            reverse("employee_leave_request", args=[leave.pk]),
            self.decision_data(leave, Leave.Status.APPROVED),
        )

        self.assertEqual(response.status_code, 404)
        leave.refresh_from_db()
        self.assertEqual(leave.status, Leave.Status.PENDING)

    def test_decision_page_sends_back_the_request_as_shown(self):
        leave = self.make_leave(self.staff_profile)
        self.login(self.owner_user)

        response = self.client.get(
            reverse("employee_leave_request", args=[leave.pk]))

        self.assertContains(response, 'type="hidden" name="snapshot"')
        self.assertContains(response, f'value="{leave.snapshot()}"')

    def test_request_changed_after_the_page_was_loaded_is_not_decided(self):
        leave = self.make_leave(self.staff_profile, start=date(2026, 1, 5))
        as_shown = self.decision_data(leave, Leave.Status.APPROVED)
        # The employee changes the request while the owner's page is open
        Leave.objects.filter(pk=leave.pk).update(date_end=date(2026, 1, 9))
        self.login(self.owner_user)

        # Old snapshot, and no snapshot at all (a page from before)
        for data in (as_shown, {"status": Leave.Status.APPROVED}):
            with self.subTest(snapshot=data.get("snapshot")):
                response = self.client.post(
                    reverse("employee_leave_request", args=[leave.pk]), data)

                # Back to the request, which now shows the new dates
                self.assertRedirects(
                    response,
                    reverse("employee_leave_request", args=[leave.pk]),
                    fetch_redirect_response=False)
                self.assertIn(messages.WARNING, self.message_levels(response))
                leave.refresh_from_db()
                self.assertEqual(leave.status, Leave.Status.PENDING)
                self.assertIsNone(leave.approved_by)

        self.assertEqual(len(mail.outbox), 0)

    @patch(HOLIDAYS_PATH, return_value={})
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

    @patch(HOLIDAYS_PATH, return_value={})
    def test_employee_overview_excludes_removed_employees(
        self,
        holidays_mock,
    ):
        self.staff_profile.is_active = False
        self.staff_profile.save()
        self.login(self.owner_user)

        response = self.client.get(reverse("employee_overview"))

        profile_ids = {
            profile.pk for profile in response.context["employee_overview"]
        }
        self.assertNotIn(self.staff_profile.pk, profile_ids)

    @patch(HOLIDAYS_PATH, return_value={})
    def test_employee_overview_counts_annual_leave_only(
        self,
        holidays_mock,
    ):
        year = date.today().year
        monday = first_monday(year)
        self.make_leave(
            self.staff_profile, start=monday, end=monday + timedelta(days=2),
            category=Leave.Category.ANNUAL, status=Leave.Status.APPROVED)
        self.make_leave(
            self.staff_profile, start=monday + timedelta(days=3),
            category=Leave.Category.SPECIAL, status=Leave.Status.APPROVED)
        self.make_leave(
            self.staff_profile, start=monday + timedelta(days=4),
            category=Leave.Category.SICK, status=Leave.Status.COMPLETED)
        # Pending leave is not counted.
        self.make_leave(
            self.staff_profile, start=monday + timedelta(days=7),
            category=Leave.Category.ANNUAL, status=Leave.Status.PENDING)
        self.login(self.owner_user)

        response = self.client.get(reverse("employee_overview"))

        staff = next(
            p for p in response.context["employee_overview"]
            if p.pk == self.staff_profile.pk
        )
        # Sick and special leave are not counted
        self.assertEqual(
            staff.leave_year_summary.annual_leave_taken_days, Decimal("3"))
        for total in ("annual_leave_taken", "sick_leave_taken",
                      "special_leave_taken"):
            self.assertFalse(hasattr(staff, total))
        self.assertNotContains(response, "Krankheitstage")

    @patch(HOLIDAYS_PATH, return_value={})
    def test_employee_overview_year_navigation_context(self, holidays_mock):
        this_year = date.today().year
        self.login(self.owner_user)

        response = self.client.get(
            reverse("employee_overview"), {"year": this_year - 1})

        self.assertEqual(response.context["year"], this_year - 1)
        self.assertEqual(response.context["prev_year"], this_year - 2)
        self.assertEqual(response.context["next_year"], this_year)
        self.assertEqual(response.context["max_year"], this_year + 1)

    @patch(HOLIDAYS_PATH, return_value={})
    def test_employee_overview_falls_back_to_this_year_on_bad_input(
        self,
        holidays_mock,
    ):
        self.login(self.owner_user)

        response = self.client.get(
            reverse("employee_overview"), {"year": "abc"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["year"], date.today().year)

    @patch(HOLIDAYS_PATH, return_value={})
    def test_employee_overview_ignores_years_out_of_range(
        self,
        holidays_mock,
    ):
        this_year = date.today().year
        self.login(self.owner_user)

        # 0, -3 and 10000 crashed date(); far-future years created a
        # leave-year row per employee for every year in between
        for year in ("0", "-3", "10000", str(this_year + 2)):
            with self.subTest(year=year):
                response = self.client.get(
                    reverse("employee_overview"), {"year": year})

                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context["year"], this_year)

        self.assertFalse(EmployeeLeaveYear.objects.filter(
            year__gt=this_year + 1).exists())


# --------------------------------------------------------------------------
# Working hours (employee side)
# --------------------------------------------------------------------------

@FAST_TEST_SETTINGS
class WorkingHoursViewTests(AttendanceTestMixin, TestCase):
    def setUp(self):
        self.user, self.profile = self.make_user_profile("hours-user")
        self.login(self.user)
        self.url = reverse("working_hours")
        self.monday = date(2026, 1, 5)

    def post_week(self, data):
        return self.client.post(
            f"{self.url}?week={self.monday.isoformat()}", data)

    @patch(HOLIDAYS_PATH, return_value={})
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
        self.assertEqual(monday_record.total_minutes(), 450)
        self.assertIsNone(tuesday_record.time_departed)

    @patch(LOCALDATE_PATH, return_value=date(2026, 2, 10))
    @patch(HOLIDAYS_PATH, return_value={})
    def test_working_hours_post_does_not_change_locked_days(
        self,
        holidays_mock,
        localdate_mock,
    ):
        # January is over: the complete day is locked, the day with
        # only a start time is still open.
        open_day = self.make_working_hours(
            self.profile, date(2026, 1, 5), departed=None)
        locked_day = self.make_working_hours(self.profile, date(2026, 1, 6))

        self.post_week({
            "arrived_2026-01-05": "08:30",
            "departed_2026-01-05": "16:30",
            "arrived_2026-01-06": "08:00",
            "departed_2026-01-06": "16:00",
        })

        open_day.refresh_from_db()
        locked_day.refresh_from_db()
        self.assertEqual(open_day.time_arrived, time(8, 30))
        self.assertEqual(open_day.time_departed, time(16, 30))
        self.assertTrue(open_day.locked)
        self.assertEqual(locked_day.time_arrived, time(9, 0))
        self.assertEqual(locked_day.time_departed, time(17, 0))

    @patch(LOCALDATE_PATH, return_value=date(2026, 1, 31))
    @patch(HOLIDAYS_PATH, return_value={})
    def test_complete_day_of_the_current_month_can_be_changed(
        self,
        holidays_mock,
        localdate_mock,
    ):
        record = self.make_working_hours(self.profile, date(2026, 1, 6))

        response = self.post_week({
            "arrived_2026-01-06": "08:00",
            "departed_2026-01-06": "15:00",
            "lunch_2026-01-06": "30",
        })

        record.refresh_from_db()
        self.assertEqual(record.time_arrived, time(8, 0))
        self.assertEqual(record.time_departed, time(15, 0))
        self.assertEqual(record.lunch_duration_minutes, 30)
        self.assertEqual(self.message_levels(response), [messages.SUCCESS])

    @patch(LOCALDATE_PATH, return_value=date(2026, 1, 31))
    @patch(HOLIDAYS_PATH, return_value={})
    def test_clearing_the_start_time_deletes_an_open_day(
        self,
        holidays_mock,
        localdate_mock,
    ):
        self.make_working_hours(self.profile, date(2026, 1, 6))

        response = self.post_week({
            "arrived_2026-01-06": "",
            "departed_2026-01-06": "17:00",
            "lunch_2026-01-06": "0",
            "had_entry_2026-01-06": "1",
        })

        self.assertFalse(WorkingHours.objects.exists())
        self.assertEqual(self.message_levels(response), [messages.SUCCESS])

    @patch(LOCALDATE_PATH, return_value=date(2026, 2, 10))
    @patch(HOLIDAYS_PATH, return_value={})
    def test_clearing_the_start_time_keeps_a_locked_day(
        self,
        holidays_mock,
        localdate_mock,
    ):
        self.make_working_hours(self.profile, date(2026, 1, 6))

        # Not possible in the page (the inputs are disabled), only with
        # a crafted request
        self.post_week({
            "arrived_2026-01-06": "",
            "had_entry_2026-01-06": "1",
        })

        self.assertTrue(
            WorkingHours.objects.filter(workday=date(2026, 1, 6)).exists())

    @patch(LOCALDATE_PATH, return_value=date(2026, 1, 31))
    @patch(HOLIDAYS_PATH, return_value={})
    def test_day_is_kept_unless_the_page_showed_it_and_sent_an_empty_start(
        self,
        holidays_mock,
        localdate_mock,
    ):
        self.make_working_hours(self.profile, date(2026, 1, 6))

        for data in (
            # A form opened before the day was saved on another device
            {"arrived_2026-01-06": "", "departed_2026-01-06": ""},
            # The start field was not sent at all
            {"had_entry_2026-01-06": "1"},
        ):
            with self.subTest(data=data):
                self.post_week(data)
                self.assertTrue(WorkingHours.objects.filter(
                    workday=date(2026, 1, 6)).exists())

    @patch(LOCALDATE_PATH, return_value=date(2026, 2, 10))
    @patch(HOLIDAYS_PATH, return_value={})
    def test_had_entry_is_rendered_for_open_days_with_an_entry_only(
        self,
        holidays_mock,
        localdate_mock,
    ):
        self.make_working_hours(  # January: open, no end time yet
            self.profile, date(2026, 1, 5), departed=None)
        self.make_working_hours(  # January: locked
            self.profile, date(2026, 1, 6))

        html = self.client.get(
            self.url, {"week": "2026-01-05"}).content.decode()

        self.assertIn('name="had_entry_2026-01-05"', html)
        self.assertNotIn('name="had_entry_2026-01-06"', html)
        self.assertNotIn('name="had_entry_2026-01-07"', html)

    @patch(LOCALDATE_PATH, return_value=date(2026, 2, 10))
    @patch(HOLIDAYS_PATH, return_value={})
    def test_only_locked_days_have_disabled_inputs_and_a_lock(
        self,
        holidays_mock,
        localdate_mock,
    ):
        self.make_working_hours(  # January: open, no end time yet
            self.profile, date(2026, 1, 5), departed=None)
        self.make_working_hours(  # January: locked
            self.profile, date(2026, 1, 6))
        self.make_working_hours(  # February: open, current month
            self.profile, date(2026, 2, 2))

        for week, day, locked in (
            ("2026-01-05", "2026-01-05", False),
            ("2026-01-05", "2026-01-06", True),
            ("2026-01-05", "2026-01-07", False),
            ("2026-02-02", "2026-02-02", False),
        ):
            with self.subTest(day=day):
                html = self.client.get(
                    self.url, {"week": week}).content.decode()
                disabled = re.search(
                    rf'name="arrived_{day}"[^>]*disabled', html)
                self.assertEqual(bool(disabled), locked)

        html = self.client.get(
            self.url, {"week": "2026-01-05"}).content.decode()
        self.assertEqual(html.count("fa-lock wh-lock"), 1)

    @patch(HOLIDAYS_PATH, return_value={})
    def test_successful_save_shows_a_success_message(self, holidays_mock):
        response = self.post_week({"arrived_2026-01-05": "09:00"})

        self.assertEqual(self.message_levels(response), [messages.SUCCESS])

    @patch(HOLIDAYS_PATH, return_value={})
    def test_lunch_duration_is_saved(self, holidays_mock):
        self.post_week({
            "arrived_2026-01-05": "09:00",
            "departed_2026-01-05": "17:00",
            "lunch_2026-01-05": "45",
        })

        record = WorkingHours.objects.get(workday=self.monday)
        self.assertEqual(record.lunch_duration_minutes, 45)

    @patch(HOLIDAYS_PATH, return_value={})
    def test_lunch_of_exactly_four_hours_is_accepted(self, holidays_mock):
        self.post_week({
            "arrived_2026-01-05": "09:00",
            "departed_2026-01-05": "17:00",
            "lunch_2026-01-05": "240",
        })

        record = WorkingHours.objects.get(workday=self.monday)
        self.assertEqual(record.lunch_duration_minutes, 240)

    @patch(HOLIDAYS_PATH, return_value={})
    def test_invalid_lunch_values_are_rejected(self, holidays_mock):
        for bad_value in ("-5", "241", "abc"):
            with self.subTest(lunch=bad_value):
                # Start each case with a clean session, otherwise the error
                # messages queued by the previous iteration are still there.
                self.client.logout()
                self.login(self.user)

                response = self.post_week({
                    "arrived_2026-01-05": "09:00",
                    "lunch_2026-01-05": bad_value,
                })

                self.assertEqual(WorkingHours.objects.count(), 0)
                self.assertEqual(
                    self.message_levels(response), [messages.ERROR])

    @patch(HOLIDAYS_PATH, return_value={})
    def test_malformed_time_is_not_saved_and_shows_an_error(
        self,
        holidays_mock,
    ):
        response = self.post_week({"arrived_2026-01-05": "9am"})

        self.assertEqual(WorkingHours.objects.count(), 0)
        self.assertEqual(self.message_levels(response), [messages.ERROR])
        self.assertRedirects(
            response,
            f"{self.url}?week={self.monday.isoformat()}",
            fetch_redirect_response=False,
        )

    @patch(HOLIDAYS_PATH, return_value={})
    def test_valid_days_are_saved_when_another_day_is_invalid(
        self,
        holidays_mock,
    ):
        response = self.post_week({
            "arrived_2026-01-05": "09:00",
            "departed_2026-01-05": "17:00",
            "arrived_2026-01-06": "99:99",
        })

        self.assertTrue(
            WorkingHours.objects.filter(workday=date(2026, 1, 5)).exists())
        self.assertFalse(
            WorkingHours.objects.filter(workday=date(2026, 1, 6)).exists())
        self.assertEqual(self.message_levels(response), [messages.ERROR])

    @patch(HOLIDAYS_PATH, return_value={})
    def test_time_with_seconds_is_saved_without_seconds(self, holidays_mock):
        # A native <input type="time"> (touch screens) may send HH:MM:SS
        response = self.post_week({
            "arrived_2026-01-05": "09:00:00",
            "departed_2026-01-05": "17:30:45",
        })

        record = WorkingHours.objects.get(workday=self.monday)
        self.assertEqual(record.time_arrived, time(9, 0))
        self.assertEqual(record.time_departed, time(17, 30))
        self.assertEqual(self.message_levels(response), [messages.SUCCESS])

    @patch(HOLIDAYS_PATH, return_value={})
    def test_departure_without_arrival_saves_nothing(self, holidays_mock):
        self.post_week({"departed_2026-01-05": "17:00"})

        self.assertEqual(WorkingHours.objects.count(), 0)

    @patch(HOLIDAYS_PATH, return_value={})
    def test_lunch_as_long_as_the_shift_or_longer_is_rejected(
        self,
        holidays_mock,
    ):
        for departed in ("09:30", "10:00"):
            with self.subTest(departed=departed):
                self.client.logout()
                self.login(self.user)

                response = self.post_week({
                    "arrived_2026-01-05": "09:00",
                    "departed_2026-01-05": departed,
                    "lunch_2026-01-05": "60",
                })

                # Would be saved and locked with 0 or negative hours
                self.assertEqual(WorkingHours.objects.count(), 0)
                self.assertEqual(
                    self.message_levels(response), [messages.ERROR])

    @patch(HOLIDAYS_PATH, return_value={})
    def test_night_shift_with_lunch_is_saved(self, holidays_mock):
        self.post_week({
            "arrived_2026-01-05": "22:00",
            "departed_2026-01-05": "06:00",
            "lunch_2026-01-05": "30",
        })

        record = WorkingHours.objects.get(workday=self.monday)
        self.assertEqual(record.total_minutes(), 450)

    def saved_times(self):
        return {
            record.workday: (record.time_arrived, record.time_departed)
            for record in WorkingHours.objects.filter(
                user_profile=self.profile)
        }

    def message_texts(self, response):
        return [str(m) for m in get_messages(response.wsgi_request)]

    @patch(HOLIDAYS_PATH, return_value={})
    def test_shift_can_start_when_the_nightshift_before_ends(
        self,
        holidays_mock,
    ):
        response = self.post_week({
            "arrived_2026-01-05": "20:00",
            "departed_2026-01-05": "08:00",
            "arrived_2026-01-06": "08:00",
            "departed_2026-01-06": "16:00",
        })

        self.assertEqual(self.saved_times(), {
            date(2026, 1, 5): (time(20, 0), time(8, 0)),
            date(2026, 1, 6): (time(8, 0), time(16, 0)),
        })
        self.assertEqual(self.message_levels(response), [messages.SUCCESS])

    @patch(HOLIDAYS_PATH, return_value={})
    def test_shift_starting_before_the_nightshift_ends_is_not_saved(
        self,
        holidays_mock,
    ):
        for departed in ("15:00", ""):
            with self.subTest(departed=departed):
                WorkingHours.objects.all().delete()
                self.client.logout()
                self.login(self.user)

                response = self.post_week({
                    "arrived_2026-01-05": "20:00",
                    "departed_2026-01-05": "08:00",
                    "arrived_2026-01-06": "07:45",
                    "departed_2026-01-06": departed,
                })

                # The nightshift is saved, the shift of the next day not
                self.assertEqual(self.saved_times(), {
                    date(2026, 1, 5): (time(20, 0), time(8, 0)),
                })
                self.assertEqual(
                    self.message_levels(response), [messages.ERROR])
                self.assertIn("2026-01-06", self.message_texts(response)[0])

    @patch(LOCALDATE_PATH, return_value=date(2026, 1, 31))
    @patch(HOLIDAYS_PATH, return_value={})
    def test_nightshift_ending_after_the_saved_next_day_starts_is_not_saved(
        self,
        holidays_mock,
        localdate_mock,
    ):
        self.make_working_hours(self.profile, self.monday)
        self.make_working_hours(
            self.profile, date(2026, 1, 6),
            arrived=time(7, 0), departed=time(15, 0))

        response = self.post_week({
            "arrived_2026-01-05": "20:00",
            "departed_2026-01-05": "08:00",
            "arrived_2026-01-06": "07:00",
            "departed_2026-01-06": "15:00",
        })

        self.assertEqual(self.saved_times(), {
            date(2026, 1, 5): (time(9, 0), time(17, 0)),
            date(2026, 1, 6): (time(7, 0), time(15, 0)),
        })
        self.assertEqual(self.message_levels(response), [messages.ERROR])
        self.assertIn("2026-01-05", self.message_texts(response)[0])

    @patch(LOCALDATE_PATH, return_value=date(2026, 1, 31))
    @patch(HOLIDAYS_PATH, return_value={})
    def test_nightshift_and_later_start_of_the_next_day_are_saved_together(
        self,
        holidays_mock,
        localdate_mock,
    ):
        self.make_working_hours(
            self.profile, date(2026, 1, 6),
            arrived=time(7, 0), departed=time(15, 0))

        response = self.post_week({
            "arrived_2026-01-05": "20:00",
            "departed_2026-01-05": "08:00",
            "arrived_2026-01-06": "09:00",
            "departed_2026-01-06": "17:00",
        })

        self.assertEqual(self.saved_times(), {
            date(2026, 1, 5): (time(20, 0), time(8, 0)),
            date(2026, 1, 6): (time(9, 0), time(17, 0)),
        })
        self.assertEqual(self.message_levels(response), [messages.SUCCESS])

    @patch(LOCALDATE_PATH, return_value=date(2026, 1, 31))
    @patch(HOLIDAYS_PATH, return_value={})
    def test_nightshift_and_deleted_next_day_are_saved_together(
        self,
        holidays_mock,
        localdate_mock,
    ):
        self.make_working_hours(
            self.profile, date(2026, 1, 6),
            arrived=time(7, 0), departed=time(15, 0))

        response = self.post_week({
            "arrived_2026-01-05": "20:00",
            "departed_2026-01-05": "08:00",
            "arrived_2026-01-06": "",
            "had_entry_2026-01-06": "1",
        })

        self.assertEqual(self.saved_times(), {
            date(2026, 1, 5): (time(20, 0), time(8, 0)),
        })
        self.assertEqual(self.message_levels(response), [messages.SUCCESS])

    @patch(LOCALDATE_PATH, return_value=date(2026, 1, 31))
    @patch(HOLIDAYS_PATH, return_value={})
    def test_nightshift_of_the_previous_week_is_checked(
        self,
        holidays_mock,
        localdate_mock,
    ):
        # Sunday of the week before, not shown on the page
        self.make_working_hours(
            self.profile, date(2026, 1, 4),
            arrived=time(22, 0), departed=time(6, 0))

        for arrived, saved in (("05:30", False), ("06:00", True)):
            with self.subTest(arrived=arrived):
                self.post_week({"arrived_2026-01-05": arrived})

                self.assertEqual(
                    WorkingHours.objects.filter(
                        workday=self.monday).exists(),
                    saved)

    @patch(HOLIDAYS_PATH, return_value={})
    def test_day_shift_does_not_restrict_the_next_day(self, holidays_mock):
        response = self.post_week({
            "arrived_2026-01-05": "14:00",
            "departed_2026-01-05": "23:30",
            "arrived_2026-01-06": "00:00",
            "departed_2026-01-06": "08:00",
        })

        self.assertEqual(len(self.saved_times()), 2)
        self.assertEqual(self.message_levels(response), [messages.SUCCESS])

    @patch(LOCALDATE_PATH, return_value=date(2026, 1, 31))
    @patch(HOLIDAYS_PATH, return_value={})
    def test_earlier_nightshift_is_kept_back_when_the_next_one_is(
        self,
        holidays_mock,
        localdate_mock,
    ):
        before = {
            date(2026, 1, 5): (time(9, 0), time(17, 0)),
            date(2026, 1, 6): (time(7, 0), time(15, 0)),
            date(2026, 1, 7): (time(6, 0), time(14, 0)),
        }
        for day, (arrived, departed) in before.items():
            self.make_working_hours(
                self.profile, day, arrived=arrived, departed=departed)

        # Tuesday's nightshift overlaps Wednesday, so Tuesday keeps its
        # saved start of 07:00, which Monday's nightshift then overlaps
        response = self.post_week({
            "arrived_2026-01-05": "20:00",
            "departed_2026-01-05": "08:00",
            "arrived_2026-01-06": "21:00",
            "departed_2026-01-06": "07:00",
            "arrived_2026-01-07": "06:00",
            "departed_2026-01-07": "14:00",
        })

        self.assertEqual(self.saved_times(), before)
        self.assertEqual(self.message_levels(response), [messages.ERROR])
        self.assertIn(
            "2026-01-05, 2026-01-06", self.message_texts(response)[0])

    @patch(LOCALDATE_PATH, return_value=date(2026, 2, 10))
    @patch(HOLIDAYS_PATH, return_value={})
    def test_values_sent_for_a_locked_day_do_not_block_the_next_day(
        self,
        holidays_mock,
        localdate_mock,
    ):
        self.make_working_hours(self.profile, self.monday)  # locked
        self.make_working_hours(  # open, no end time yet
            self.profile, date(2026, 1, 6),
            arrived=time(7, 0), departed=None)

        # Not possible in the page (the inputs are disabled), only with
        # a crafted request
        self.post_week({
            "arrived_2026-01-05": "20:00",
            "departed_2026-01-05": "08:00",
            "arrived_2026-01-06": "07:00",
            "departed_2026-01-06": "15:00",
        })

        self.assertEqual(self.saved_times(), {
            date(2026, 1, 5): (time(9, 0), time(17, 0)),
            date(2026, 1, 6): (time(7, 0), time(15, 0)),
        })

    @patch(LOCALDATE_PATH, return_value=date(2026, 1, 31))
    @patch(HOLIDAYS_PATH, return_value={})
    def test_overlap_saved_before_does_not_block_other_changes(
        self,
        holidays_mock,
        localdate_mock,
    ):
        # Saved before overlapping shifts were checked
        self.make_working_hours(
            self.profile, self.monday,
            arrived=time(20, 0), departed=time(8, 0))
        tuesday = self.make_working_hours(
            self.profile, date(2026, 1, 6),
            arrived=time(7, 0), departed=time(15, 0))

        response = self.post_week({
            "arrived_2026-01-05": "20:00",
            "departed_2026-01-05": "08:00",
            "arrived_2026-01-06": "07:00",
            "departed_2026-01-06": "15:00",
            "lunch_2026-01-06": "30",
        })

        tuesday.refresh_from_db()
        self.assertEqual(tuesday.lunch_duration_minutes, 30)
        self.assertEqual(self.message_levels(response), [messages.SUCCESS])

    @patch(HOLIDAYS_PATH, return_value={})
    def test_hours_for_future_days_are_saved(self, holidays_mock):
        today = date.today()
        next_monday = today + timedelta(days=7 - today.weekday())
        day = next_monday.isoformat()

        response = self.client.post(f"{self.url}?week={day}", {
            f"arrived_{day}": "09:00",
            f"departed_{day}": "17:00",
        })

        self.assertTrue(
            WorkingHours.objects.filter(workday=next_monday).exists())
        self.assertEqual(self.message_levels(response), [messages.SUCCESS])

    @patch(HOLIDAYS_PATH, return_value={})
    def test_hours_for_today_are_saved(self, holidays_mock):
        # Weekends shown too, so today is in the week on any weekday
        self.profile.work_weekends = True
        self.profile.save()
        today = date.today().isoformat()

        self.client.post(f"{self.url}?week={today}", {
            f"arrived_{today}": "09:00",
            f"departed_{today}": "17:00",
        })

        self.assertTrue(
            WorkingHours.objects.filter(workday=date.today()).exists())

    @patch(HOLIDAYS_PATH, return_value={})
    def test_inputs_for_future_days_are_enabled(self, holidays_mock):
        self.profile.work_weekends = True
        self.profile.save()
        today = date.today()

        for week in (today, today + timedelta(days=7)):
            response = self.client.get(self.url, {"week": week.isoformat()})
            html = response.content.decode()

            for day in response.context["week"]:
                with self.subTest(day=day["date"]):
                    name = f'arrived_{day["date"].isoformat()}'
                    disabled = re.search(rf'name="{name}"[^>]*disabled', html)
                    self.assertIsNone(disabled)

    @patch(HOLIDAYS_PATH, return_value={})
    def test_every_input_has_a_label(self, holidays_mock):
        # On small screens the table header is hidden and the labels name
        # the inputs of each day's card
        response = self.client.get(self.url, {"week": "2026-01-05"})

        for day in response.context["week"]:
            for field in ("arrived", "departed", "lunch"):
                name = f'{field}_{day["date"].isoformat()}'
                with self.subTest(name=name):
                    self.assertContains(response, f'<label for="{name}"')
                    self.assertContains(response, f'id="{name}" name="{name}"')

    @patch(HOLIDAYS_PATH, return_value={})
    def test_record_created_by_a_parallel_request_is_updated(
        self,
        holidays_mock,
    ):
        # A double-clicked "Speichern": the other request creates the
        # record just after this one looked for it. The patched get()
        # misses the existing record once to simulate that, so the
        # view's create() runs into the unique (profile, day) rule.
        self.make_working_hours(self.profile, self.monday, departed=None)
        real_get = QuerySet.get
        missed = []

        def get_missing_once(queryset, *args, **kwargs):
            if queryset.model is WorkingHours and not missed:
                missed.append(True)
                raise WorkingHours.DoesNotExist
            return real_get(queryset, *args, **kwargs)

        with patch.object(QuerySet, "get", get_missing_once):
            response = self.post_week({
                "arrived_2026-01-05": "08:00",
                "departed_2026-01-05": "16:00",
            })

        self.assertTrue(missed)
        self.assertEqual(self.message_levels(response), [messages.SUCCESS])
        record = WorkingHours.objects.get(workday=self.monday)
        self.assertEqual(record.time_arrived, time(8, 0))
        self.assertEqual(record.time_departed, time(16, 0))

    @patch(HOLIDAYS_PATH, return_value={})
    def test_other_users_records_are_never_touched(self, holidays_mock):
        _, other_profile = self.make_user_profile("hours-other")
        other_record = self.make_working_hours(
            other_profile, self.monday, departed=None)

        self.post_week({
            "arrived_2026-01-05": "07:00",
            "departed_2026-01-05": "15:00",
        })

        other_record.refresh_from_db()
        self.assertEqual(other_record.time_arrived, time(9, 0))
        self.assertIsNone(other_record.time_departed)

    @patch(HOLIDAYS_PATH, return_value={})
    def test_weekend_entries_are_ignored_for_employees_without_weekends(
        self,
        holidays_mock,
    ):
        # Only the days shown (Mon-Fri) are read from the POST data.
        self.post_week({
            "arrived_2026-01-05": "09:00",
            "arrived_2026-01-10": "09:00",  # Saturday
            "departed_2026-01-10": "17:00",
        })

        self.assertEqual(
            list(WorkingHours.objects.values_list("workday", flat=True)),
            [self.monday],
        )

    @patch(HOLIDAYS_PATH, return_value={})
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

    @patch(HOLIDAYS_PATH, return_value={})
    def test_working_hours_shows_five_days_by_default(self, holidays_mock):
        response = self.client.get(self.url, {"week": "2026-01-05"})

        self.assertEqual(len(response.context["week"]), 5)

    @patch(HOLIDAYS_PATH, return_value={})
    def test_week_parameter_is_snapped_to_monday(self, holidays_mock):
        response = self.client.get(self.url, {"week": "2026-01-07"})

        self.assertEqual(response.context["monday"], date(2026, 1, 5))
        self.assertEqual(response.context["prev_week"], "2025-12-29")
        self.assertEqual(response.context["next_week"], "2026-01-12")

    @patch(HOLIDAYS_PATH, return_value={})
    def test_invalid_week_parameter_falls_back_to_current_week(
        self,
        holidays_mock,
    ):
        today = date.today()
        this_monday = today - timedelta(days=today.weekday())

        response = self.client.get(self.url, {"week": "garbage"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["monday"], this_monday)

    @patch(HOLIDAYS_PATH, return_value={})
    def test_week_includes_existing_records_and_leave(self, holidays_mock):
        record = self.make_working_hours(self.profile, date(2026, 1, 5))
        leave = self.make_leave(
            self.profile, start=date(2026, 1, 6),
            status=Leave.Status.APPROVED)
        # Pending leave must not show up in the week.
        self.make_leave(
            self.profile, start=date(2026, 1, 7),
            status=Leave.Status.PENDING)

        response = self.client.get(self.url, {"week": "2026-01-05"})

        week = response.context["week"]
        self.assertEqual(week[0]["record"], record)
        self.assertEqual(week[1]["leave"], leave)
        self.assertIsNone(week[2]["leave"])

    def test_week_totals_include_leave_and_public_holidays(self):
        self.make_working_hours(self.profile, date(2026, 1, 5))  # 8h
        self.make_leave(
            self.profile, start=date(2026, 1, 6),
            status=Leave.Status.APPROVED)  # 8h
        self.make_leave(
            self.profile, start=date(2026, 1, 7),
            leave_type=Leave.LeaveType.HALF_DAY,
            status=Leave.Status.APPROVED)  # 4h
        # Thursday is a public holiday, and also has leave booked on it.
        self.make_leave(
            self.profile, start=date(2026, 1, 8),
            status=Leave.Status.APPROVED)

        with patch(
            HOLIDAYS_PATH,
            return_value={date(2026, 1, 8): "Feiertag"},
        ):
            response = self.client.get(self.url, {"week": "2026-01-05"})

        # Leave on a public holiday is not counted twice.
        self.assertEqual(response.context["leave_total"], 12)
        self.assertEqual(response.context["public_holidays_total"], 8)
        self.assertEqual(response.context["total_hours"], 8 + 12 + 8)
        self.assertEqual(response.context["total_minutes"], 0)

    def test_week_spanning_new_year_uses_holidays_of_both_years(self):
        def fake_holidays(year, subdivision=None):
            return {date(2026, 1, 1): "Neujahr"} if year == 2026 else {}

        with patch(HOLIDAYS_PATH, side_effect=fake_holidays):
            response = self.client.get(self.url, {"week": "2025-12-29"})

        week = response.context["week"]
        self.assertEqual(week[3]["date"], date(2026, 1, 1))
        self.assertEqual(week[3]["public_holidays"], "Neujahr")

    @patch(HOLIDAYS_PATH, return_value={})
    def test_days_are_coloured_by_leave_category(self, holidays_mock):
        categories = [
            Leave.Category.ANNUAL,
            Leave.Category.SICK,
            Leave.Category.CHILD,
            Leave.Category.PARENTAL,
            Leave.Category.SPECIAL,
        ]
        for i, category in enumerate(categories):
            self.make_leave(
                self.profile, start=self.monday + timedelta(days=i),
                category=category, status=Leave.Status.APPROVED)
        # A half day has the same colour as a full day
        Leave.objects.filter(category=Leave.Category.SICK).update(
            leave_type=Leave.LeaveType.HALF_DAY)

        response = self.client.get(self.url, {"week": "2026-01-05"})

        self.assertEqual(
            [day["css_class"] for day in response.context["week"]],
            ["leave-class", "sick-class", "child-class", "parental-class",
             "special-class"])

    def test_public_holiday_and_weekend_days_are_coloured(self):
        self.profile.work_weekends = True
        self.profile.save()
        # Leave on a public holiday is shown as the public holiday
        self.make_leave(
            self.profile, start=date(2026, 1, 6),
            category=Leave.Category.SICK, status=Leave.Status.APPROVED)

        with patch(
            HOLIDAYS_PATH,
            return_value={date(2026, 1, 6): "Feiertag"},
        ):
            response = self.client.get(self.url, {"week": "2026-01-05"})

        week = response.context["week"]
        self.assertEqual(week[0]["css_class"], "")
        self.assertEqual(week[1]["css_class"], "public-holiday-class")
        self.assertEqual(week[5]["css_class"], "weekend-class")
        self.assertEqual(week[6]["css_class"], "weekend-class")


@FAST_TEST_SETTINGS
class WorkingHoursDetailViewTests(AttendanceTestMixin, TestCase):
    def setUp(self):
        self.account = self.make_account()
        self.owner_user, self.owner_profile = self.make_user_profile(
            "detail-owner", account=self.account,
            role=UserProfile.Role.OWNER)
        _, self.staff_profile = self.make_user_profile(
            "detail-staff", account=self.account,
            role=UserProfile.Role.STAFF)
        _, self.other_profile = self.make_user_profile(
            "detail-other", account=self.make_account(name="Other GmbH"))
        self.login(self.owner_user)

    @patch(HOLIDAYS_PATH, return_value={})
    def test_owner_sees_an_employees_week(self, holidays_mock):
        record = self.make_working_hours(
            self.staff_profile, date(2026, 1, 5))

        response = self.client.get(
            reverse("working_hours_detail", args=[self.staff_profile.pk]),
            {"week": "2026-01-05"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["profile"], self.staff_profile)
        self.assertEqual(response.context["week"][0]["record"], record)
        self.assertEqual(response.context["monday"], date(2026, 1, 5))

    @patch(HOLIDAYS_PATH, return_value={})
    def test_owner_sees_the_employees_leave_not_their_own(
        self,
        holidays_mock,
    ):
        staff_leave = self.make_leave(
            self.staff_profile, start=date(2026, 1, 6),
            status=Leave.Status.APPROVED)
        self.make_leave(
            self.owner_profile, start=date(2026, 1, 7),
            status=Leave.Status.APPROVED)

        response = self.client.get(
            reverse("working_hours_detail", args=[self.staff_profile.pk]),
            {"week": "2026-01-05"},
        )

        week = response.context["week"]
        self.assertEqual(week[1]["leave"], staff_leave)
        self.assertIsNone(week[2]["leave"])

    def test_days_are_coloured_by_leave_and_public_holiday(self):
        self.make_leave(
            self.staff_profile, start=date(2026, 1, 5),
            category=Leave.Category.SPECIAL, status=Leave.Status.APPROVED)
        self.make_leave(
            self.staff_profile, start=date(2026, 1, 6),
            category=Leave.Category.CHILD,
            leave_type=Leave.LeaveType.HALF_DAY,
            status=Leave.Status.APPROVED)
        # Leave on a public holiday is shown as the public holiday
        self.make_leave(
            self.staff_profile, start=date(2026, 1, 7),
            status=Leave.Status.APPROVED)

        with patch(
            HOLIDAYS_PATH,
            return_value={date(2026, 1, 7): "Feiertag"},
        ):
            response = self.client.get(
                reverse(
                    "working_hours_detail", args=[self.staff_profile.pk]),
                {"week": "2026-01-05"},
            )

        self.assertEqual(
            [day["css_class"] for day in response.context["week"]],
            ["special-class", "child-class", "public-holiday-class", "",
             ""])

    @patch(HOLIDAYS_PATH, return_value={})
    def test_week_parameter_is_snapped_to_monday_or_falls_back(
        self,
        holidays_mock,
    ):
        url = reverse("working_hours_detail", args=[self.staff_profile.pk])
        today = date.today()
        this_monday = today - timedelta(days=today.weekday())

        snapped = self.client.get(url, {"week": "2026-01-08"})
        invalid = self.client.get(url, {"week": "garbage"})

        self.assertEqual(snapped.context["monday"], date(2026, 1, 5))
        self.assertEqual(invalid.context["monday"], this_monday)

    def test_owner_cannot_see_an_employee_of_another_account(self):
        response = self.client.get(
            reverse("working_hours_detail", args=[self.other_profile.pk]))

        # 404 like an unknown ID, so profile IDs can't be probed
        self.assertEqual(response.status_code, 404)

    def test_unknown_profile_returns_404(self):
        response = self.client.get(
            reverse("working_hours_detail", args=[999999]))

        self.assertEqual(response.status_code, 404)


# --------------------------------------------------------------------------
# Team hours overview
# --------------------------------------------------------------------------

@FAST_TEST_SETTINGS
class TeamHoursOverviewViewTests(AttendanceTestMixin, TestCase):
    def setUp(self):
        self.account = self.make_account()
        self.owner_user, self.owner_profile = self.make_user_profile(
            "overview-owner", account=self.account,
            role=UserProfile.Role.OWNER,
            first_name="Olivia", last_name="Owner")
        _, self.staff_profile = self.make_user_profile(
            "overview-staff", account=self.account,
            role=UserProfile.Role.STAFF,
            first_name="Sam", last_name="Staff")
        _, self.removed_profile = self.make_user_profile(
            "overview-removed", account=self.account,
            role=UserProfile.Role.STAFF,
            first_name="Ina", last_name="Inactive")
        self.removed_profile.is_active = False
        self.removed_profile.save()
        _, self.other_profile = self.make_user_profile(
            "overview-other", account=self.make_account(name="Other GmbH"),
            first_name="Otto", last_name="Other")

        holidays_patcher = patch(HOLIDAYS_PATH, return_value={})
        self.holidays_mock = holidays_patcher.start()
        self.addCleanup(holidays_patcher.stop)

        self.login(self.owner_user)
        self.url = reverse("team_hours_overview")
        self.anchor = date(2026, 1, 12)  # a Monday, newest week shown

    def get_overview(self, **params):
        params.setdefault("anchor", self.anchor.isoformat())
        return self.client.get(self.url, params)

    def test_lists_active_employees_of_the_owners_account_only(self):
        response = self.get_overview()

        names = {row["name"] for row in response.context["employee_rows"]}
        self.assertEqual(names, {"Olivia Owner", "Sam Staff"})

    def test_shows_eight_weeks_oldest_first_ending_at_the_anchor(self):
        response = self.get_overview()

        weeks = response.context["display_weeks"]
        self.assertEqual(len(weeks), 8)
        self.assertEqual(weeks[-1]["start"], self.anchor)
        self.assertEqual(weeks[0]["start"], self.anchor - timedelta(weeks=7))

    def test_weekly_total_counts_only_records_with_a_departure_time(self):
        self.make_working_hours(self.staff_profile, date(2026, 1, 12))
        self.make_working_hours(
            self.staff_profile, date(2026, 1, 13), departed=None)

        response = self.get_overview()

        row = row_by_name(response.context["employee_rows"], "Sam Staff")
        self.assertEqual(row["weekly_totals"][-1]["value"], "8H 00M")
        # Earlier weeks have no hours.
        self.assertEqual(
            row["weekly_totals"][0]["value"], minutes_to_display(0))

    def test_records_are_added_up_per_week(self):
        self.make_working_hours(
            self.staff_profile, date(2026, 1, 12), lunch=60)  # 7h
        self.make_working_hours(
            self.staff_profile, date(2026, 1, 13), lunch=60)  # 7h

        response = self.get_overview()

        row = row_by_name(response.context["employee_rows"], "Sam Staff")
        self.assertEqual(row["weekly_totals"][-1]["value"], "14H 00M")

    def test_hours_of_other_accounts_are_not_shown(self):
        self.make_working_hours(self.other_profile, date(2026, 1, 12))

        response = self.get_overview()

        names = {row["name"] for row in response.context["employee_rows"]}
        self.assertNotIn("Otto Other", names)

    def test_employee_without_a_name_is_shown_by_email(self):
        user, _ = self.make_user_profile(
            "overview-nameless", account=self.account,
            first_name="", last_name="")

        response = self.get_overview()

        names = {row["name"] for row in response.context["employee_rows"]}
        self.assertIn(user.email, names)

    def test_combined_total_adds_approved_leave(self):
        self.make_leave(
            self.staff_profile, start=date(2026, 1, 13),
            status=Leave.Status.APPROVED)

        response = self.get_overview()

        combined = row_by_name(
            response.context["combined_rows"], "Sam Staff")
        self.assertEqual(
            combined["weekly_combined_totals"][-1]["value"], "8H 00M")
        worked = row_by_name(response.context["employee_rows"], "Sam Staff")
        self.assertEqual(
            worked["weekly_totals"][-1]["value"], minutes_to_display(0))

    def test_half_day_leave_counts_four_hours(self):
        self.make_leave(
            self.staff_profile, start=date(2026, 1, 13),
            leave_type=Leave.LeaveType.HALF_DAY,
            status=Leave.Status.APPROVED)

        response = self.get_overview()

        combined = row_by_name(
            response.context["combined_rows"], "Sam Staff")
        self.assertEqual(
            combined["weekly_combined_totals"][-1]["value"], "4H 00M")

    def test_pending_leave_is_not_added_to_the_combined_total(self):
        self.make_leave(
            self.staff_profile, start=date(2026, 1, 13),
            status=Leave.Status.PENDING)

        response = self.get_overview()

        combined = row_by_name(
            response.context["combined_rows"], "Sam Staff")
        self.assertEqual(
            combined["weekly_combined_totals"][-1]["value"],
            minutes_to_display(0),
        )

    def test_leave_on_a_non_working_weekend_is_not_counted(self):
        # Sat 17 Jan - Sun 18 Jan; Sam does not work weekends.
        self.make_leave(
            self.staff_profile, start=date(2026, 1, 17),
            end=date(2026, 1, 18), status=Leave.Status.APPROVED)

        response = self.get_overview()

        combined = row_by_name(
            response.context["combined_rows"], "Sam Staff")
        self.assertEqual(
            combined["weekly_combined_totals"][-1]["value"],
            minutes_to_display(0),
        )

    def test_public_holidays_count_as_eight_hours_in_the_combined_total(self):
        self.holidays_mock.return_value = {date(2026, 1, 14): "Feiertag"}

        response = self.get_overview()

        holiday_row = row_by_name(
            response.context["holiday_rows"], "Sam Staff")
        self.assertEqual(
            holiday_row["weekly_holiday_totals"][-1]["value"], "8H 00M")
        combined = row_by_name(
            response.context["combined_rows"], "Sam Staff")
        self.assertEqual(
            combined["weekly_combined_totals"][-1]["value"], "8H 00M")

    def test_leave_on_a_public_holiday_is_not_counted_twice(self):
        self.holidays_mock.return_value = {date(2026, 1, 14): "Feiertag"}
        self.make_leave(
            self.staff_profile, start=date(2026, 1, 14),
            status=Leave.Status.APPROVED)

        response = self.get_overview()

        combined = row_by_name(
            response.context["combined_rows"], "Sam Staff")
        self.assertEqual(
            combined["weekly_combined_totals"][-1]["value"], "8H 00M")

    def test_defaults_to_the_current_week(self):
        today = date.today()
        this_monday = today - timedelta(days=today.weekday())

        response = self.client.get(self.url)

        self.assertEqual(response.context["anchor"], this_monday)
        self.assertTrue(response.context["display_weeks"][-1]["this_week"])

    def test_anchor_in_the_future_is_clamped_to_the_current_week(self):
        today = date.today()
        this_monday = today - timedelta(days=today.weekday())

        response = self.get_overview(anchor="2999-01-01")

        self.assertEqual(response.context["anchor"], this_monday)
        self.assertEqual(response.context["next_anchor"], this_monday)

    def test_invalid_anchor_falls_back_to_the_current_week(self):
        today = date.today()
        this_monday = today - timedelta(days=today.weekday())

        response = self.get_overview(anchor="garbage")

        self.assertEqual(response.context["anchor"], this_monday)

    def test_anchor_is_snapped_to_monday_and_navigation_steps_eight_weeks(
        self,
    ):
        response = self.get_overview(anchor="2026-01-14")  # a Wednesday

        self.assertEqual(response.context["anchor"], self.anchor)
        self.assertEqual(
            response.context["prev_anchor"], self.anchor - timedelta(weeks=8))


@FAST_TEST_SETTINGS
class OwnerWithoutAccountViewTests(AttendanceTestMixin, TestCase):
    """
    A superuser created via createsuperuser has an owner profile but no
    account and so no business details. The team views must not crash.
    (OnboardingMiddleware lets superusers through without an account.)
    """

    def setUp(self):
        self.user, self.profile = self.make_user_profile(
            "superuser", role=UserProfile.Role.OWNER)
        UserProfile.objects.filter(pk=self.profile.pk).update(account=None)
        User.objects.filter(pk=self.user.pk).update(is_superuser=True)
        self.login(self.user)

    def test_team_hours_overview_renders(self):
        response = self.client.get(
            reverse("team_hours_overview"), {"anchor": "2026-01-12"})

        self.assertEqual(response.status_code, 200)

    def test_team_hours_overview_counts_no_holidays(self):
        response = self.client.get(
            reverse("team_hours_overview"), {"anchor": "2026-01-12"})

        row = row_by_name(response.context["holiday_rows"], "Test User")
        self.assertTrue(all(
            week["value"] == minutes_to_display(0)
            for week in row["weekly_holiday_totals"]
        ))

    def test_team_calendar_renders(self):
        response = self.client.get(
            reverse("team_calendar"), {"week": "2026-01-05"})

        self.assertEqual(response.status_code, 200)


# --------------------------------------------------------------------------
# Team calendar
# --------------------------------------------------------------------------

@FAST_TEST_SETTINGS
class TeamCalendarViewTests(AttendanceTestMixin, TestCase):
    def setUp(self):
        self.account = self.make_account()
        self.owner_user, self.owner_profile = self.make_user_profile(
            "calendar-owner", account=self.account,
            role=UserProfile.Role.OWNER)
        _, self.staff_profile = self.make_user_profile(
            "calendar-staff", account=self.account,
            role=UserProfile.Role.STAFF)
        _, self.weekend_profile = self.make_user_profile(
            "calendar-weekend", account=self.account,
            role=UserProfile.Role.STAFF, work_weekends=True)
        _, self.other_profile = self.make_user_profile(
            "calendar-other", account=self.make_account(name="Other GmbH"))

        holidays_patcher = patch(HOLIDAYS_PATH, return_value={})
        self.holidays_mock = holidays_patcher.start()
        self.addCleanup(holidays_patcher.stop)

        self.login(self.owner_user)
        self.url = reverse("team_calendar")
        # Window: Mon 5 Jan - Sun 18 Jan 2026 (index 0..13)
        self.monday = date(2026, 1, 5)

    def get_calendar(self):
        return self.client.get(self.url, {"week": self.monday.isoformat()})

    def days_for(self, response, profile):
        row = next(
            r for r in response.context["employee_rows"]
            if r["profile_pk"] == profile.pk
        )
        return row["days"]

    def test_shows_active_employees_of_the_owners_account_only(self):
        response = self.get_calendar()

        pks = {r["profile_pk"] for r in response.context["employee_rows"]}
        self.assertIn(self.owner_profile.pk, pks)
        self.assertIn(self.staff_profile.pk, pks)
        self.assertNotIn(self.other_profile.pk, pks)

    def test_removed_employees_are_not_shown(self):
        self.staff_profile.is_active = False
        self.staff_profile.save()

        response = self.get_calendar()

        pks = {r["profile_pk"] for r in response.context["employee_rows"]}
        self.assertNotIn(self.staff_profile.pk, pks)

    def test_covers_fourteen_days_and_marks_the_second_week(self):
        response = self.get_calendar()

        header = response.context["header_days"]
        self.assertEqual(len(header), 14)
        self.assertEqual(header[0]["date"], self.monday)
        self.assertFalse(header[6]["new_week"])
        self.assertTrue(header[7]["new_week"])
        self.assertEqual(
            response.context["end_date"], self.monday + timedelta(days=13))

    def test_week_navigation_moves_by_seven_days(self):
        response = self.get_calendar()

        self.assertEqual(response.context["prev_week"], "2025-12-29")
        self.assertEqual(response.context["next_week"], "2026-01-12")

    def test_invalid_week_parameter_falls_back_to_the_current_week(self):
        today = date.today()
        this_monday = today - timedelta(days=today.weekday())

        response = self.client.get(self.url, {"week": "garbage"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["monday"], this_monday)

    def test_employee_without_a_name_is_shown_by_email(self):
        user, profile = self.make_user_profile(
            "calendar-nameless", account=self.account,
            first_name="", last_name="")

        rows = self.get_calendar().context["employee_rows"]

        row = next(r for r in rows if r["profile_pk"] == profile.pk)
        self.assertEqual(row["name"], user.email)

    def test_cells_are_classified_by_leave_holiday_and_weekend(self):
        self.make_leave(  # Tue: annual leave
            self.staff_profile, start=date(2026, 1, 6),
            category=Leave.Category.ANNUAL, status=Leave.Status.APPROVED)
        self.make_leave(  # Wed: sick leave
            self.staff_profile, start=date(2026, 1, 7),
            category=Leave.Category.SICK, status=Leave.Status.APPROVED)
        self.make_leave(  # Thu: half day
            self.staff_profile, start=date(2026, 1, 8),
            leave_type=Leave.LeaveType.HALF_DAY,
            status=Leave.Status.APPROVED)
        self.make_leave(  # Fri: leave that falls on a public holiday
            self.staff_profile, start=date(2026, 1, 9),
            status=Leave.Status.APPROVED)
        self.make_leave(  # Mon next week: pending, so not shown
            self.staff_profile, start=date(2026, 1, 12),
            status=Leave.Status.PENDING)
        self.holidays_mock.return_value = {date(2026, 1, 9): "Feiertag"}

        days = self.days_for(self.get_calendar(), self.staff_profile)

        self.assertEqual((days[0]["css_class"], days[0]["label"]), ("", ""))
        self.assertEqual(
            (days[1]["css_class"], days[1]["label"]), ("leave-class", "U"))
        self.assertEqual(
            (days[2]["css_class"], days[2]["label"]), ("sick-class", "K"))
        self.assertEqual(
            (days[3]["css_class"], days[3]["label"]), ("leave-class", "U½"))
        # A public holiday wins over leave booked on the same day.
        self.assertEqual(
            (days[4]["css_class"], days[4]["label"]),
            ("public-holiday-class", "F"))
        self.assertEqual(
            (days[5]["css_class"], days[5]["label"]),
            ("weekend-class", "W"))
        self.assertEqual(days[7]["css_class"], "")
        self.assertTrue(days[7]["new_week"])

    def test_special_and_half_day_sick_leave_have_their_own_labels(self):
        self.make_leave(  # Mon: special leave
            self.staff_profile, start=date(2026, 1, 5),
            category=Leave.Category.SPECIAL, status=Leave.Status.APPROVED)
        self.make_leave(  # Tue: special leave, half day
            self.staff_profile, start=date(2026, 1, 6),
            category=Leave.Category.SPECIAL,
            leave_type=Leave.LeaveType.HALF_DAY,
            status=Leave.Status.APPROVED)
        self.make_leave(  # Wed: sick leave, half day
            self.staff_profile, start=date(2026, 1, 7),
            category=Leave.Category.SICK,
            leave_type=Leave.LeaveType.HALF_DAY,
            status=Leave.Status.APPROVED)

        days = self.days_for(self.get_calendar(), self.staff_profile)

        # A half day has the colour of a full day, only the label differs
        self.assertEqual(
            (days[0]["css_class"], days[0]["label"]), ("special-class", "S"))
        self.assertEqual(
            (days[1]["css_class"], days[1]["label"]), ("special-class", "S½"))
        self.assertEqual(
            (days[2]["css_class"], days[2]["label"]), ("sick-class", "K½"))

    def test_child_sick_and_parental_leave_have_their_own_cells(self):
        self.make_leave(  # Mon: child sick leave
            self.staff_profile, start=date(2026, 1, 5),
            category=Leave.Category.CHILD, status=Leave.Status.APPROVED)
        self.make_leave(  # Tue: child sick leave, half day
            self.staff_profile, start=date(2026, 1, 6),
            category=Leave.Category.CHILD,
            leave_type=Leave.LeaveType.HALF_DAY,
            status=Leave.Status.APPROVED)
        self.make_leave(  # Wed: parental leave
            self.staff_profile, start=date(2026, 1, 7),
            category=Leave.Category.PARENTAL, status=Leave.Status.APPROVED)
        self.make_leave(  # Thu: parental leave, half day
            self.staff_profile, start=date(2026, 1, 8),
            category=Leave.Category.PARENTAL,
            leave_type=Leave.LeaveType.HALF_DAY,
            status=Leave.Status.APPROVED)

        days = self.days_for(self.get_calendar(), self.staff_profile)

        self.assertEqual(
            (days[0]["css_class"], days[0]["label"]), ("child-class", "C"))
        self.assertEqual(
            (days[1]["css_class"], days[1]["label"]), ("child-class", "C½"))
        self.assertEqual(
            (days[2]["css_class"], days[2]["label"]), ("parental-class", "E"))
        self.assertEqual(
            (days[3]["css_class"], days[3]["label"]),
            ("parental-class", "E½"))

    def test_labels_are_in_the_language_of_the_request(self):
        self.make_leave(  # Mon: sick leave
            self.staff_profile, start=date(2026, 1, 5),
            category=Leave.Category.SICK, status=Leave.Status.APPROVED)
        self.make_leave(  # Tue: sick leave, half day
            self.staff_profile, start=date(2026, 1, 6),
            category=Leave.Category.SICK,
            leave_type=Leave.LeaveType.HALF_DAY,
            status=Leave.Status.APPROVED)
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en"

        days = self.days_for(self.get_calendar(), self.staff_profile)

        self.assertEqual(days[0]["label"], "S")
        self.assertEqual(days[1]["label"], "S½")

    def test_weekend_is_not_marked_for_employees_who_work_weekends(self):
        days = self.days_for(self.get_calendar(), self.weekend_profile)

        self.assertEqual(days[5]["css_class"], "")
        self.assertEqual(days[6]["css_class"], "")

    def test_other_accounts_leave_is_not_shown(self):
        self.make_leave(
            self.other_profile, start=date(2026, 1, 6),
            status=Leave.Status.APPROVED)

        days = self.days_for(self.get_calendar(), self.staff_profile)

        self.assertEqual(days[1]["css_class"], "")


# --------------------------------------------------------------------------
# Dashboards
# --------------------------------------------------------------------------

@FAST_TEST_SETTINGS
class OwnerHoursDashboardViewTests(AttendanceTestMixin, TestCase):
    def test_owner_can_open_the_owner_hours_dashboard(self):
        owner_user, _ = self.make_user_profile(
            "dash-owner", role=UserProfile.Role.OWNER)
        self.login(owner_user)

        response = self.client.get(reverse("owner_hours_dashboard"))

        self.assertEqual(response.status_code, 200)


# --------------------------------------------------------------------------
# Admin role: team access and leave decisions
# --------------------------------------------------------------------------

@FAST_TEST_SETTINGS
class AdminLeaveDecisionTests(AttendanceTestMixin, TestCase):
    def setUp(self):
        self.account = self.make_account()
        self.owner_user, self.owner_profile = self.make_user_profile(
            "dec-owner", account=self.account, role=UserProfile.Role.OWNER)
        self.admin_user, self.admin_profile = self.make_user_profile(
            "dec-admin", account=self.account, role=UserProfile.Role.ADMIN)
        _, self.other_admin_profile = self.make_user_profile(
            "dec-admin-2", account=self.account,
            role=UserProfile.Role.ADMIN)
        _, self.staff_profile = self.make_user_profile(
            "dec-staff", account=self.account, role=UserProfile.Role.STAFF)

        self.staff_leave = self.make_leave(
            self.staff_profile, start=date(2026, 1, 5))
        self.other_admin_leave = self.make_leave(
            self.other_admin_profile, start=date(2026, 1, 6))
        self.own_leave = self.make_leave(
            self.admin_profile, start=date(2026, 1, 7))
        self.owner_leave = self.make_leave(
            self.owner_profile, start=date(2026, 1, 8))

    def test_admin_sees_staff_and_other_admin_requests_only(self):
        self.login(self.admin_user)

        response = self.client.get(reverse("team_leave_requests"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            list(response.context["leave_requests"]),
            [self.staff_leave, self.other_admin_leave],
        )

    def test_owner_sees_every_request_including_admins(self):
        self.login(self.owner_user)

        response = self.client.get(reverse("team_leave_requests"))

        self.assertEqual(
            list(response.context["leave_requests"]),
            [self.staff_leave, self.other_admin_leave, self.own_leave,
             self.owner_leave],
        )

    def test_admin_can_approve_a_staff_request(self):
        self.login(self.admin_user)

        response = self.client.post(
            reverse("employee_leave_request", args=[self.staff_leave.pk]),
            self.decision_data(self.staff_leave, Leave.Status.APPROVED),
        )

        self.assertRedirects(response, reverse("team_leave_requests"))
        self.staff_leave.refresh_from_db()
        self.assertEqual(self.staff_leave.status, Leave.Status.APPROVED)
        self.assertEqual(self.staff_leave.approved_by, self.admin_profile)

    def test_admin_cannot_decide_own_or_owners_request(self):
        self.login(self.admin_user)

        for leave in (self.own_leave, self.owner_leave):
            with self.subTest(leave=leave.user_profile.user.username):
                response = self.client.post(
                    reverse("employee_leave_request", args=[leave.pk]),
                    self.decision_data(leave, Leave.Status.APPROVED),
                )

                self.assertEqual(response.status_code, 404)
                leave.refresh_from_db()
                self.assertEqual(leave.status, Leave.Status.PENDING)

    def test_request_decided_by_someone_else_meanwhile_is_not_overwritten(
        self,
    ):
        # Owner and admin open the same request; the owner denies it while
        # the admin's page is still open, then the admin approves.
        real_get_form = EmployeeLeaveRequestUpdate.get_form

        def get_form_after_owner_decided(view, *args, **kwargs):
            Leave.objects.filter(pk=self.staff_leave.pk).update(
                status=Leave.Status.DENIED,
                approved_by=self.owner_profile,
            )
            return real_get_form(view, *args, **kwargs)

        self.login(self.admin_user)
        with patch.object(EmployeeLeaveRequestUpdate, "get_form",
                          get_form_after_owner_decided):
            response = self.client.post(
                reverse("employee_leave_request",
                        args=[self.staff_leave.pk]),
                self.decision_data(self.staff_leave, Leave.Status.APPROVED),
            )

        self.assertRedirects(response, reverse("team_leave_requests"))
        self.assertEqual(self.message_levels(response), [messages.WARNING])
        self.staff_leave.refresh_from_db()
        self.assertEqual(self.staff_leave.status, Leave.Status.DENIED)
        self.assertEqual(self.staff_leave.approved_by, self.owner_profile)
        self.assertEqual(len(mail.outbox), 0)

    def test_admin_is_notified_only_of_requests_they_can_decide(self):
        request = RequestFactory().get("/")
        request.user = self.admin_user
        self.assertTrue(leave_notify(request)["leave_to_approve"])

        Leave.objects.filter(
            pk__in=[self.staff_leave.pk, self.other_admin_leave.pk],
        ).update(status=Leave.Status.APPROVED)

        # Only the admin's own and the owner's requests are left
        self.assertFalse(leave_notify(request)["leave_to_approve"])

    def test_admin_can_open_team_pages(self):
        self.login(self.admin_user)

        for url in (
            reverse("owner_hours_dashboard"),
            reverse("team_hours_overview"),
            reverse("working_hours_detail", args=[self.staff_profile.pk]),
            reverse("employee_overview"),
            reverse("team_calendar"),
        ):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)

    def test_admin_cannot_see_hours_of_another_account(self):
        _, other_profile = self.make_user_profile(
            "dec-other", account=self.make_account(name="Other GmbH"))
        self.login(self.admin_user)

        response = self.client.get(
            reverse("working_hours_detail", args=[other_profile.pk]))

        self.assertEqual(response.status_code, 404)


# --------------------------------------------------------------------------
# Week navigation range
# --------------------------------------------------------------------------

@FAST_TEST_SETTINGS
class WeekNavigationRangeTests(AttendanceTestMixin, TestCase):
    """
    Dates near date.min/date.max in ?week= / ?anchor= crashed these
    pages (OverflowError when adding or subtracting weeks). They now
    fall back to the current week, like any other invalid date.
    """

    def setUp(self):
        self.owner_user, self.owner_profile = self.make_user_profile(
            "nav-owner", role=UserProfile.Role.OWNER)
        self.login(self.owner_user)
        today = date.today()
        self.this_monday = today - timedelta(days=today.weekday())

    @patch(HOLIDAYS_PATH, return_value={})
    def test_out_of_range_dates_fall_back_to_the_current_week(
        self,
        holidays_mock,
    ):
        pages = (
            (reverse("working_hours"), "week", "monday"),
            (reverse("working_hours_detail", args=[self.owner_profile.pk]),
             "week", "monday"),
            (reverse("team_calendar"), "week", "monday"),
            (reverse("team_hours_overview"), "anchor", "anchor"),
        )
        for url, param, context_key in pages:
            for value in ("0001-01-01", "9999-12-31"):
                with self.subTest(url=url, value=value):
                    response = self.client.get(url, {param: value})

                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(
                        response.context[context_key], self.this_monday)


# --------------------------------------------------------------------------
# Notice on the expiry of carried-over leave (owner / admin)
# --------------------------------------------------------------------------

@FAST_TEST_SETTINGS
class LeaveExpiryNoticeViewTests(AttendanceTestMixin, TestCase):
    # In Q2-Q4: the current period's deadline is 31 December 2026
    today = date(2026, 11, 1)

    def setUp(self):
        self.account = self.make_account()
        created_at = timezone.make_aware(datetime(2025, 6, 1, 12, 0))
        self.owner_user, self.owner = self.make_user_profile(
            "expiry-owner", account=self.account,
            role=UserProfile.Role.OWNER, first_name="Olga",
            last_name="Owner", created_at=created_at)
        self.admin_user, self.admin = self.make_user_profile(
            "expiry-admin", account=self.account,
            role=UserProfile.Role.ADMIN, first_name="Anna",
            last_name="Admin", created_at=created_at)
        self.staff_user, self.staff = self.make_user_profile(
            "expiry-staff", account=self.account, first_name="Sam",
            last_name="Staff", created_at=created_at)
        self.url = reverse("leave_expiry_notices")

        patcher = patch(LOCALDATE_PATH, return_value=self.today)
        self.localdate = patcher.start()
        self.addCleanup(patcher.stop)

    def post(self, employees, informed_on="2026-10-15",
             deadline="2026-12-31"):
        data = {
            "employees": [employee.pk for employee in employees],
            "informed_on": informed_on,
        }
        if deadline is not None:
            data["deadline"] = deadline
        return self.client.post(self.url, data)

    def withdraw(self, notice):
        return self.client.post(reverse(
            "leave_expiry_notice_withdraw", args=[notice.pk]))

    def listed(self, response):
        return [row.employee for row in response.context["rows"]]

    def status_cells(self, response):
        return re.findall(
            r'data-id="notice-status"[^>]*>(.*?)</td>',
            response.content.decode(), re.S)

    def message_texts(self, response):
        return [str(m) for m in get_messages(response.wsgi_request)]

    def breakdown_cells(self, response):
        """The breakdown cells' text, including the screen reader text"""
        return [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", cell)).strip()
                for cell in re.findall(
                    r'data-id="notice-breakdown"[^>]*>(.*?)</td>',
                    response.content.decode(), re.S)]

    # ---- page ----

    def test_owner_sees_all_employees_but_not_themselves(self):
        self.login(self.owner_user)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(
            response, "attendance/leave_expiry_notices.html")
        self.assertEqual(self.listed(response), [self.admin, self.staff])

    def test_admin_sees_neither_themselves_nor_the_owner(self):
        self.login(self.admin_user)

        response = self.client.get(self.url)

        self.assertEqual(self.listed(response), [self.staff])

    def test_employees_of_other_accounts_are_not_listed(self):
        self.make_user_profile("expiry-other-account")
        self.login(self.owner_user)

        response = self.client.get(self.url)

        self.assertEqual(self.listed(response), [self.admin, self.staff])

    def test_only_the_current_period_is_shown(self):
        self.login(self.owner_user)

        response = self.client.get(self.url)

        self.assertEqual(
            response.context["notice_deadline"], date(2026, 12, 31))
        self.assertContains(response, "Verfall am 31.12.2026")
        self.assertContains(
            response, "Aktueller Zeitraum: Q2–Q4 (01.04.2026 – 31.12.2026), "
            "Jahresurlaub")
        self.assertContains(response, "<th>Jahresurlaub Übrig</th>",
                            html=True)
        self.assertContains(
            response, "dass nicht genommener Urlaub am 31.12.2026 verfällt")
        # No navigation to other deadlines
        self.assertNotIn("prev_year", response.context)
        self.assertNotIn("next_year", response.context)
        self.assertNotContains(response, f"{self.url}?year=")
        self.assertContains(
            response, '<input type="hidden" name="deadline" '
            'value="2026-12-31">', html=True)

    def test_q1_is_about_carried_over_leave(self):
        self.localdate.return_value = date(2027, 2, 1)
        self.login(self.owner_user)

        response = self.client.get(self.url)

        self.assertEqual(
            response.context["notice_deadline"], date(2027, 3, 31))
        self.assertContains(response, "Verfall am 31.03.2027")
        self.assertContains(
            response, "Aktueller Zeitraum: Q1 (01.01.2027 – 31.03.2027), "
            "übertragener Resturlaub")
        self.assertContains(response, "<th>Aktueller Resturlaub</th>",
                            html=True)
        self.assertContains(
            response,
            "dass nicht genommener Resturlaub am 31.03.2027 verfällt")
        self.assertContains(
            response, '<input type="hidden" name="deadline" '
            'value="2027-03-31">', html=True)
        self.assertContains(response, 'min="2027-01-01"')
        self.assertContains(response, 'max="2027-02-01"')

    def test_year_parameter_is_ignored(self):
        self.login(self.owner_user)

        for year in ("2025", "2026", "2028", "abc"):
            with self.subTest(year=year):
                response = self.client.get(self.url, {"year": year})

                self.assertEqual(
                    response.context["notice_deadline"],
                    date(2026, 12, 31))

    def test_current_period_moves_on_after_the_deadline(self):
        self.login(self.owner_user)

        for today, expected in ((date(2026, 12, 31), date(2026, 12, 31)),
                                (date(2027, 1, 1), date(2027, 3, 31)),
                                (date(2027, 3, 31), date(2027, 3, 31)),
                                (date(2027, 4, 1), date(2027, 12, 31))):
            with self.subTest(today=today):
                self.localdate.return_value = today

                response = self.client.get(self.url)

                self.assertEqual(
                    response.context["notice_deadline"], expected)

    def test_rows_show_the_leave_left_in_q2_to_q4(self):
        self.make_leave(
            self.staff,
            start=date(2026, 11, 2),
            end=date(2026, 11, 6),
            status=Leave.Status.APPROVED,
        )
        self.login(self.owner_user)

        response = self.client.get(self.url)

        # 2026: 30 days, plus 2025's 20 that did not expire (no notice),
        # minus the planned leave
        row = response.context["rows"][1]
        self.assertEqual(row.employee, self.staff)
        taken = get_employee_leave_year_summary(
            UserProfile.objects.get(pk=self.staff.pk), 2026,
            as_of=self.today).annual_leave_taken_days
        self.assertGreater(taken, Decimal("0"))
        self.assertEqual(row.open_days, Decimal("50.00") - taken)
        self.assertIsNone(row.notice)

    def test_rows_show_the_open_carried_over_days_in_q1(self):
        self.localdate.return_value = date(2027, 2, 1)
        self.login(self.owner_user)

        response = self.client.get(self.url)

        # 2026's 50 days were carried over into 2027, none taken yet
        row = response.context["rows"][1]
        self.assertEqual(row.employee, self.staff)
        self.assertEqual(row.open_days, Decimal("50.00"))

    def test_confirmed_row_shows_the_date_and_a_withdraw_button(self):
        notice = self.make_expiry_notice(
            self.staff, date(2026, 12, 31), informed_on=date(2026, 10, 15),
            confirmed_by=self.owner)
        self.login(self.owner_user)

        response = self.client.get(self.url)

        # Ordered by first name: Anna (not confirmed), Sam (confirmed)
        unconfirmed, confirmed = self.status_cells(response)
        self.assertIn('class="fa-regular fa-circle-check text-success"',
                      confirmed)
        self.assertIn("15.10.2026", confirmed)
        self.assertIn("bestätigt von Olga Owner am", confirmed)
        self.assertNotIn("fa-circle-xmark", confirmed)
        self.assertContains(response, reverse(
            "leave_expiry_notice_withdraw", args=[notice.pk]))
        # Only the admin can still be selected
        self.assertContains(response, 'name="employees"', count=1)
        self.assertContains(response, f'value="{self.admin.pk}"')

    def test_status_is_shown_as_icons_not_words(self):
        self.make_expiry_notice(
            self.staff, date(2026, 12, 31), informed_on=date(2026, 10, 15))
        self.login(self.owner_user)

        response = self.client.get(self.url)

        unconfirmed, confirmed = self.status_cells(response)
        self.assertIn('class="fa-regular fa-circle-xmark text-danger"',
                      unconfirmed)
        self.assertNotIn("fa-circle-check", unconfirmed)
        # The words are only there for screen readers
        self.assertIn(
            '<span class="visually-hidden">Nicht bestätigt</span>',
            unconfirmed)
        self.assertIn(
            '<span class="visually-hidden">Hingewiesen am</span>',
            confirmed)
        self.assertNotContains(
            response, '<span class="text-danger fw-semibold">')
        # Legend below the table, as in the team overview
        self.assertContains(
            response,
            '<p class="small mb-0 ms-1">'
            '<i class="fa-regular fa-circle-check text-success" '
            'aria-hidden="true"></i> bestätigt '
            '<i class="fa-regular fa-circle-xmark text-danger ms-2" '
            'aria-hidden="true"></i> nicht bestätigt '
            '<span class="ms-2" aria-hidden="true">–</span> nicht fällig'
            '</p>', html=True)

    def test_breakdown_shows_last_and_this_year_per_period(self):
        self.make_expiry_notice(
            self.staff, date(2025, 12, 31), informed_on=date(2025, 10, 1))
        self.make_expiry_notice(
            self.staff, date(2026, 3, 31), informed_on=date(2026, 2, 10))
        withdrawn = self.make_expiry_notice(
            self.admin, date(2026, 3, 31), informed_on=date(2026, 2, 10))
        withdraw_expiry_notice(withdrawn, self.owner)
        self.login(self.owner_user)

        response = self.client.get(self.url)

        self.assertEqual(response.context["breakdown_years"], [2025, 2026])
        staff_row = response.context["rows"][1]
        self.assertEqual(
            [period.deadline for period in staff_row.breakdown],
            [date(2025, 3, 31), date(2025, 12, 31),
             date(2026, 3, 31), date(2026, 12, 31)])
        self.assertContains(response, '<th colspan="2" scope="colgroup" '
                            'class="text-center">2025</th>', html=True)
        self.assertContains(response, '<th colspan="2" scope="colgroup" '
                            'class="text-center">2026</th>', html=True)
        # Both started in June 2025, so 2025 Q1 was not due.
        # Anna (admin): the withdrawn notice does not count
        # Sam (staff): confirmed for 2025 Q2-Q4 and 2026 Q1
        self.assertEqual(self.breakdown_cells(response), [
            "– Nicht fällig", "Nicht bestätigt",
            "Nicht bestätigt", "Nicht bestätigt",
            "– Nicht fällig", "Hingewiesen am 01.10.",
            "Hingewiesen am 10.02.", "Nicht bestätigt",
        ])

    def test_breakdown_marks_periods_that_are_not_due(self):
        # In Q1 2027: Q2-Q4 2027 has not started yet. Nobody had to be
        # told about a deadline before they started.
        self.localdate.return_value = date(2027, 2, 1)
        self.make_user_profile(
            "expiry-new", account=self.account, first_name="Zoe",
            created_at=timezone.make_aware(datetime(2026, 5, 1, 12, 0)))
        self.login(self.owner_user)

        response = self.client.get(self.url)

        self.assertEqual(response.context["breakdown_years"], [2026, 2027])
        cells = self.breakdown_cells(response)
        # Anna, Sam: 2026 Q1, 2026 Q2-Q4, 2027 Q1, 2027 Q2-Q4
        self.assertEqual(cells[:4], [
            "Nicht bestätigt", "Nicht bestätigt", "Nicht bestätigt",
            "– Nicht fällig"])
        # Zoe started in May 2026, after 31 March 2026
        self.assertEqual(cells[8:], [
            "– Nicht fällig", "Nicht bestätigt", "Nicht bestätigt",
            "– Nicht fällig"])

    def test_select_all_checkbox_is_shown_while_someone_is_unconfirmed(self):
        self.login(self.owner_user)

        response = self.client.get(self.url)

        self.assertContains(response, 'id="select-all-employees"')
        self.assertContains(response, 'name="employees"', count=2)
        # Labelled, and hidden until leave_expiry_notices.js shows it:
        # without JavaScript it would do nothing
        self.assertContains(
            response, '<label for="select-all-employees">Alle</label>',
            html=True)
        self.assertContains(response, '<div id="select-all-wrapper" hidden>')

    def test_no_form_once_everybody_is_confirmed(self):
        for employee in (self.admin, self.staff):
            self.make_expiry_notice(
                employee, date(2026, 12, 31), informed_on=date(2026, 10, 15))
        self.login(self.owner_user)

        response = self.client.get(self.url)

        self.assertNotContains(response, 'id="select-all-employees"')
        self.assertNotContains(response, 'name="employees"')
        self.assertContains(response, "Alle Mitarbeiter sind bestätigt.")

    def test_date_field_is_limited_to_the_allowed_days(self):
        self.login(self.owner_user)

        response = self.client.get(self.url)

        # Q2-Q4: from 1 April up to today
        self.assertContains(response, 'min="2026-04-01"')
        self.assertContains(response, 'max="2026-11-01"')

    def test_page_is_translated(self):
        self.login(self.owner_user)
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en"

        response = self.client.get(self.url)

        self.assertContains(response, "Leave expiry notice")
        self.assertContains(response, "Expiry on 31.12.2026")
        self.assertContains(
            response, "Current period: Q2–Q4 (01.04.2026 – 31.12.2026), "
            "annual leave")
        self.assertContains(response, "Overview of notices")
        self.assertContains(response, "<th>Annual leave remaining</th>",
                            html=True)
        self.assertContains(
            response, '<label for="select-all-employees">All</label>',
            html=True)
        self.assertContains(response, "Confirm notice")

    def test_leave_dashboard_links_the_page_for_team_admins_only(self):
        for user, expected in ((self.owner_user, True),
                               (self.admin_user, True),
                               (self.staff_user, False)):
            with self.subTest(user=user.username):
                self.login(user)

                response = self.client.get(reverse("leave_dashboard"))

                if expected:
                    self.assertContains(response, self.url)
                else:
                    self.assertNotContains(response, self.url)

    # ---- confirming ----

    def test_confirm_saves_a_notice_per_selected_employee(self):
        self.login(self.owner_user)

        response = self.post([self.admin, self.staff])

        self.assertRedirects(
            response, self.url, fetch_redirect_response=False)
        notices = LeaveExpiryNotice.objects.order_by("user_profile__pk")
        self.assertEqual(
            [notice.user_profile for notice in notices],
            [self.admin, self.staff])
        for notice in notices:
            self.assertEqual(notice.deadline, date(2026, 12, 31))
            self.assertEqual(notice.informed_on, date(2026, 10, 15))
            self.assertEqual(notice.confirmed_by, self.owner)
        self.assertEqual(
            self.message_levels(response), [messages.SUCCESS])

    def test_admin_can_confirm_for_staff(self):
        self.login(self.admin_user)

        self.post([self.staff])

        notice = LeaveExpiryNotice.objects.get()
        self.assertEqual(notice.user_profile, self.staff)
        self.assertEqual(notice.confirmed_by, self.admin)

    def test_owner_cannot_be_confirmed(self):
        self.login(self.owner_user)

        response = self.post([self.owner])

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["form"].errors["employees"])
        self.assertFalse(LeaveExpiryNotice.objects.exists())

    def test_admin_cannot_confirm_for_themselves(self):
        self.login(self.admin_user)

        self.post([self.admin])

        self.assertFalse(LeaveExpiryNotice.objects.exists())

    def test_employee_of_another_account_cannot_be_confirmed(self):
        _, other = self.make_user_profile("expiry-other")
        self.login(self.owner_user)

        self.post([other])

        self.assertFalse(LeaveExpiryNotice.objects.exists())

    def test_already_confirmed_employee_is_not_confirmed_twice(self):
        self.make_expiry_notice(self.staff, date(2026, 12, 31),
                                informed_on=date(2026, 10, 1))
        self.login(self.owner_user)

        self.post([self.staff])

        self.assertEqual(LeaveExpiryNotice.objects.count(), 1)

    def test_at_least_one_employee_must_be_selected(self):
        self.login(self.owner_user)

        response = self.post([])

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response, "Bitte wählen Sie mindestens einen Mitarbeiter aus.")

    def test_selection_is_kept_when_the_form_has_errors(self):
        self.login(self.owner_user)

        response = self.post([self.staff], informed_on="2026-11-02")

        self.assertEqual(
            response.context["selected_employees"], [str(self.staff.pk)])

    def test_informed_on_must_not_be_in_the_future(self):
        self.login(self.owner_user)

        response = self.post([self.staff], informed_on="2026-11-02")

        self.assertContains(
            response, "Das Datum darf nicht in der Zukunft liegen.")
        self.assertFalse(LeaveExpiryNotice.objects.exists())

    def test_informed_on_must_be_in_the_period(self):
        self.login(self.owner_user)

        # Q2-Q4 starts on 1 April
        response = self.post([self.staff], informed_on="2026-03-31")

        self.assertContains(
            response, "Für den Verfall am 31.12.2026 zählt ein Hinweis ab "
            "dem 01.04.2026.")
        self.assertFalse(LeaveExpiryNotice.objects.exists())

    def test_q1_notice_must_be_given_in_q1(self):
        self.localdate.return_value = date(2027, 2, 1)
        self.login(self.owner_user)

        response = self.post(
            [self.staff], informed_on="2026-12-15", deadline="2027-03-31")

        self.assertContains(
            response, "Für den Verfall am 31.03.2027 zählt ein Hinweis ab "
            "dem 01.01.2027.")
        self.assertFalse(LeaveExpiryNotice.objects.exists())

    def test_year_end_notice_lets_the_leave_left_expire(self):
        self.login(self.owner_user)

        self.post([self.staff], informed_on="2026-10-15")

        summary = get_employee_leave_year_summary(
            UserProfile.objects.get(pk=self.staff.pk), 2026,
            as_of=date(2027, 1, 1))
        self.assertEqual(summary.year_end_expired_days, Decimal("50.00"))
        self.assertEqual(summary.remaining_days, Decimal("0"))

    def test_notice_for_a_passed_deadline_cannot_be_confirmed(self):
        self.login(self.owner_user)

        response = self.post(
            [self.staff], informed_on="2026-01-12", deadline="2026-03-31")

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response, "Der Verfall am 31.03.2026 ist vorbei. Der Status "
            "kann nicht mehr geändert werden.")
        self.assertFalse(LeaveExpiryNotice.objects.exists())
        # 2025's carried-over days were not deducted
        summary = get_employee_leave_year_summary(
            UserProfile.objects.get(pk=self.staff.pk), 2026,
            as_of=self.today)
        self.assertEqual(summary.carryover_expired_days, Decimal("0"))
        # The form is for the current deadline again
        self.assertContains(
            response, '<input type="hidden" name="deadline" '
            'value="2026-12-31">', html=True)

    def test_page_left_open_past_the_deadline_cannot_confirm(self):
        # Shown on the deadline, sent on the next day: the notice must
        # not count for the next period instead
        self.login(self.owner_user)

        for today, posted, informed_on in (
                (date(2027, 4, 1), "2027-03-31", "2027-03-15"),
                (date(2027, 1, 1), "2026-12-31", "2026-12-15")):
            with self.subTest(deadline=posted):
                self.localdate.return_value = today

                response = self.post(
                    [self.staff], informed_on=informed_on,
                    deadline=posted)

                self.assertContains(response, "ist vorbei. Der Status kann "
                                    "nicht mehr geändert werden.")
                self.assertFalse(LeaveExpiryNotice.objects.exists())

    def test_notice_can_be_confirmed_on_the_deadline(self):
        self.login(self.owner_user)

        for notice_deadline in (date(2026, 12, 31), date(2027, 3, 31)):
            with self.subTest(deadline=notice_deadline):
                self.localdate.return_value = notice_deadline

                response = self.post(
                    [self.staff], informed_on=notice_deadline.isoformat(),
                    deadline=notice_deadline.isoformat())

                self.assertRedirects(
                    response, self.url, fetch_redirect_response=False)
                self.assertTrue(LeaveExpiryNotice.objects.filter(
                    user_profile=self.staff,
                    deadline=notice_deadline).exists())

    def test_only_the_current_deadline_can_be_confirmed(self):
        self.login(self.owner_user)

        response = self.post([self.staff], deadline="2027-03-31")

        self.assertContains(
            response, "Hinweise können nur für den Verfall am 31.12.2026 "
            "bestätigt werden.")
        self.assertFalse(LeaveExpiryNotice.objects.exists())

    def test_confirm_needs_the_deadline(self):
        self.login(self.owner_user)

        response = self.post([self.staff], deadline=None)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["form"].errors["deadline"])
        self.assertFalse(LeaveExpiryNotice.objects.exists())

    # ---- withdrawing ----

    def test_withdraw_keeps_the_notice_as_withdrawn(self):
        notice = self.make_expiry_notice(
            self.staff, date(2027, 3, 31), informed_on=date(2026, 10, 15))
        self.login(self.owner_user)

        response = self.withdraw(notice)

        self.assertRedirects(
            response, self.url, fetch_redirect_response=False)
        notice.refresh_from_db()
        self.assertFalse(notice.is_active)
        self.assertEqual(notice.withdrawn_by, self.owner)

    def test_notice_for_a_passed_deadline_cannot_be_withdrawn(self):
        notice = self.make_expiry_notice(
            self.staff, date(2026, 3, 31), informed_on=date(2026, 1, 12))
        self.login(self.owner_user)

        response = self.withdraw(notice)

        self.assertRedirects(
            response, self.url, fetch_redirect_response=False)
        self.assertEqual(self.message_levels(response), [messages.ERROR])
        self.assertEqual(self.message_texts(response), [
            "Der Verfall am 31.03.2026 ist vorbei. Der Status kann nicht "
            "mehr geändert werden."])
        notice.refresh_from_db()
        self.assertTrue(notice.is_active)

    def test_passed_deadline_message_is_translated(self):
        notice = self.make_expiry_notice(self.staff, date(2026, 3, 31))
        self.login(self.owner_user)
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en"

        response = self.withdraw(notice)

        self.assertEqual(self.message_texts(response), [
            "The expiry on 31.03.2026 has passed. The status can no longer "
            "be changed."])

    def test_page_left_open_past_the_deadline_cannot_withdraw(self):
        notice = self.make_expiry_notice(
            self.staff, date(2027, 3, 31), informed_on=date(2026, 10, 15))
        self.login(self.owner_user)

        for today, withdrawn in ((date(2027, 4, 1), False),
                                 (date(2027, 3, 31), True)):
            with self.subTest(today=today):
                self.localdate.return_value = today

                self.withdraw(notice)

                notice.refresh_from_db()
                self.assertEqual(not notice.is_active, withdrawn)

    def test_withdraw_needs_post(self):
        notice = self.make_expiry_notice(self.staff, date(2027, 3, 31))
        self.login(self.owner_user)

        response = self.client.get(reverse(
            "leave_expiry_notice_withdraw", args=[notice.pk]))

        self.assertEqual(response.status_code, 405)

    def test_admin_cannot_withdraw_their_own_notice(self):
        notice = self.make_expiry_notice(self.admin, date(2027, 3, 31))
        self.login(self.admin_user)

        response = self.client.post(reverse(
            "leave_expiry_notice_withdraw", args=[notice.pk]))

        self.assertEqual(response.status_code, 404)
        notice.refresh_from_db()
        self.assertTrue(notice.is_active)

    def test_notice_of_another_account_cannot_be_withdrawn(self):
        _, other = self.make_user_profile("expiry-other")
        notice = self.make_expiry_notice(other, date(2027, 3, 31))
        self.login(self.owner_user)

        response = self.client.post(reverse(
            "leave_expiry_notice_withdraw", args=[notice.pk]))

        self.assertEqual(response.status_code, 404)

    def test_withdrawn_notice_cannot_be_withdrawn_again(self):
        notice = self.make_expiry_notice(self.staff, date(2027, 3, 31))
        withdraw_expiry_notice(notice, self.owner)
        self.login(self.owner_user)

        response = self.client.post(reverse(
            "leave_expiry_notice_withdraw", args=[notice.pk]))

        self.assertEqual(response.status_code, 404)


@FAST_TEST_SETTINGS
class LeaveExpiryNoticeOverviewTests(AttendanceTestMixin, TestCase):
    """The notice status in the team overview and the employee summary."""

    def setUp(self):
        self.year = date.today().year
        self.deadline = date(self.year, 3, 31)
        # Created last year, so this year has carried-over days
        created_at = timezone.make_aware(datetime(self.year - 1, 1, 2, 12))
        self.account = self.make_account()
        self.owner_user, self.owner = self.make_user_profile(
            "overview-owner", account=self.account,
            role=UserProfile.Role.OWNER, created_at=created_at)
        self.staff_user, self.staff = self.make_user_profile(
            "overview-staff", account=self.account, first_name="Sam",
            created_at=created_at)
        _, self.confirmed = self.make_user_profile(
            "overview-confirmed", account=self.account, first_name="Cleo",
            created_at=created_at)
        self.make_expiry_notice(
            self.confirmed, self.deadline,
            informed_on=date(self.year, 1, 12))

    def status_cells(self, response):
        return re.findall(
            r'data-id="notice-status"[^>]*>(.*?)</td>',
            response.content.decode(), re.S)

    def statuses(self, response):
        """The cells' text, including the text for screen readers"""
        return [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", cell)).strip()
                for cell in self.status_cells(response)]

    def headers(self, response):
        html = response.content.decode()
        return [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", header)).strip()
                for header in re.findall(r"<th[^>]*>(.*?)</th>", html, re.S)]

    def test_team_overview_shows_the_status_per_employee(self):
        self.login(self.owner_user)

        response = self.client.get(
            reverse("employee_overview"), {"year": self.year})

        # Ordered by first name: Cleo, Sam, Test (the owner)
        self.assertEqual(self.statuses(response), [
            f"Hingewiesen am 12.01.{self.year}",
            "Nicht bestätigt",
            "– Verfällt nicht",
        ])
        confirmed, unconfirmed, owner = self.status_cells(response)
        self.assertIn('class="fa-regular fa-circle-check text-success',
                      confirmed)
        self.assertIn('class="fa-regular fa-circle-xmark text-danger',
                      unconfirmed)
        self.assertNotIn("fa-circle-", owner)

    def year_end_statuses(self, response):
        return [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", cell)).strip()
                for cell in re.findall(
                    r'data-id="year-end-notice-status"[^>]*>(.*?)</td>',
                    response.content.decode(), re.S)]

    def test_team_overview_shows_the_year_end_columns(self):
        self.make_expiry_notice(
            self.staff, date(self.year, 12, 31),
            informed_on=date(self.year, 10, 1))
        self.login(self.owner_user)

        response = self.client.get(
            reverse("employee_overview"), {"year": self.year})

        headers = self.headers(response)
        position = headers.index("Jahresurlaub Genommen")
        self.assertEqual(headers[position + 1], "Jahresurlaub Hinweis")
        self.assertEqual(
            headers[position + 2],
            f"Jahresurlaub Abgelaufen (nach dem 31.12.{self.year})")
        self.assertEqual(headers[position + 3], "Jahresurlaub Übrig")
        # Ordered by first name: Cleo, Sam, Test (the owner)
        self.assertEqual(self.year_end_statuses(response), [
            "Nicht bestätigt",
            f"Hingewiesen am 01.10.{self.year}",
            "– Verfällt nicht",
        ])
        # The Q1 column is unchanged
        self.assertEqual(self.statuses(response)[0],
                         f"Hingewiesen am 12.01.{self.year}")

    def test_team_overview_shows_the_column_after_carryover_taken(self):
        self.login(self.owner_user)

        response = self.client.get(
            reverse("employee_overview"), {"year": self.year})

        headers = self.headers(response)
        position = headers.index("Resturlaub Genommen")
        self.assertEqual(headers[position + 1], "Resturlaub Hinweis")
        self.assertTrue(
            headers[position + 2].startswith("Resturlaub Abgelaufen"))
        self.assertNotIn("Hinweis auf Verfall", headers)

    def test_team_overview_links_the_notice_page(self):
        self.login(self.owner_user)

        response = self.client.get(
            reverse("employee_overview"), {"year": self.year})

        self.assertContains(response, reverse("leave_expiry_notices"))

    def test_team_overview_uses_the_prefetched_notices(self):
        self.login(self.owner_user)
        url = reverse("employee_overview")
        # Warm up the leave-year rows, so both requests do the same work
        self.client.get(url, {"year": self.year})

        with CaptureQueriesContext(connection) as queries:
            self.client.get(url, {"year": self.year})

        notice_queries = [
            query["sql"] for query in queries.captured_queries
            if "attendance_leaveexpirynotice" in query["sql"]]
        self.assertEqual(len(notice_queries), 1)

    def test_employee_without_confirmation_is_told_nothing_is_deducted(self):
        self.login(self.staff_user)

        response = self.client.get(reverse("leave_summary"))

        self.assertContains(
            response,
            "Ihr Arbeitgeber hat noch nicht bestätigt, Sie auf den Verfall "
            f"Ihres Resturlaubs am 31.03.{self.year} hingewiesen zu haben.")

    def test_employee_with_confirmation_sees_the_date(self):
        user = self.confirmed.user
        self.login(user)

        response = self.client.get(reverse("leave_summary"))

        self.assertContains(
            response,
            f"Ihr Arbeitgeber hat bestätigt, Sie am 12.01.{self.year} "
            "darauf hingewiesen zu haben")

    def test_owner_is_told_their_carryover_does_not_expire(self):
        self.login(self.owner_user)

        response = self.client.get(reverse("leave_summary"))

        self.assertContains(
            response,
            "Ihr eigener übertragener Resturlaub verfällt in Tagesmappe "
            "nicht.")

    def test_no_note_without_carried_over_days(self):
        user, _ = self.make_user_profile(
            "overview-new", account=self.account)
        self.login(user)

        response = self.client.get(reverse("leave_summary"))

        self.assertNotContains(response, 'data-id="notice-note"')

    def test_leave_summary_shows_the_column_after_carryover_taken(self):
        self.login(self.confirmed.user)

        response = self.client.get(reverse("leave_summary"))

        headers = self.headers(response)
        position = headers.index("Resturlaub Genommen")
        self.assertEqual(headers[position + 1], "Resturlaub Hinweis")
        self.assertEqual(
            self.statuses(response), [f"Hingewiesen am 12.01.{self.year}"])
        self.assertIn('class="fa-regular fa-circle-check text-success',
                      self.status_cells(response)[0])

    def test_leave_summary_column_without_confirmation(self):
        self.login(self.staff_user)

        response = self.client.get(reverse("leave_summary"))

        self.assertEqual(self.statuses(response), ["Nicht bestätigt"])
        self.assertIn('class="fa-regular fa-circle-xmark text-danger',
                      self.status_cells(response)[0])

    def test_leave_summary_column_for_the_owner(self):
        self.login(self.owner_user)

        response = self.client.get(reverse("leave_summary"))

        self.assertEqual(self.statuses(response), ["– Verfällt nicht"])

    def test_leave_summary_shows_the_year_end_notice(self):
        self.make_expiry_notice(
            self.staff, date(self.year, 12, 31),
            informed_on=date(self.year, 10, 1))
        self.login(self.staff_user)

        response = self.client.get(reverse("leave_summary"))

        self.assertEqual(self.year_end_statuses(response),
                         [f"Hingewiesen am 01.10.{self.year}"])
        self.assertContains(
            response,
            f"Ihr Arbeitgeber hat bestätigt, Sie am 01.10.{self.year} "
            "darauf hingewiesen zu haben, dass Ihr Urlaub am "
            f"31.12.{self.year} verfällt")

    def test_employee_without_year_end_notice_is_told_leave_carries_over(
            self):
        self.login(self.staff_user)

        response = self.client.get(reverse("leave_summary"))

        self.assertEqual(self.year_end_statuses(response),
                         ["Nicht bestätigt"])
        self.assertContains(
            response, "Ohne diese Bestätigung wird Ihr Urlaub ins nächste "
            "Jahr übertragen.")

    def test_owner_gets_no_year_end_note(self):
        self.login(self.owner_user)

        response = self.client.get(reverse("leave_summary"))

        self.assertEqual(self.year_end_statuses(response),
                         ["– Verfällt nicht"])
        self.assertNotContains(response, 'data-id="year-end-notice-note"')

    def test_leave_summary_column_follows_the_selected_year(self):
        # Last year's deadline has no confirmation
        self.login(self.confirmed.user)

        response = self.client.get(
            reverse("leave_summary"), {"year": self.year + 1})

        self.assertEqual(self.statuses(response), ["Nicht bestätigt"])


@FAST_TEST_SETTINGS
class LeaveExpiryReminderCommandTests(AttendanceTestMixin, TestCase):
    """send_leave_expiry_reminders: January and October reminders."""

    def setUp(self):
        self.account = self.make_account()
        self.owner_user, self.owner = self.make_user_profile(
            "reminder-owner", account=self.account,
            role=UserProfile.Role.OWNER, first_name="Olga")
        self.admin_user, self.admin = self.make_user_profile(
            "reminder-admin", account=self.account,
            role=UserProfile.Role.ADMIN, first_name="Anna")
        _, self.staff = self.make_user_profile(
            "reminder-staff", account=self.account)

    def run_on(self, today):
        out = StringIO()
        with patch(LOCALDATE_PATH, return_value=today):
            call_command("send_leave_expiry_reminders", stdout=out)
        return out.getvalue()

    def recipients(self):
        return sorted(message.to[0] for message in mail.outbox)

    def test_nothing_is_sent_outside_the_reminder_windows(self):
        output = self.run_on(date(2027, 2, 1))

        self.assertEqual(mail.outbox, [])
        self.assertIn("No leave expiry reminder due today.", output)

    def test_january_reminder_goes_to_owner_and_admins(self):
        self.run_on(date(2027, 1, 7))

        self.assertEqual(self.recipients(), [
            "reminder-admin@example.com", "reminder-owner@example.com"])
        reminders = LeaveExpiryReminder.objects.all()
        self.assertEqual(len(reminders), 2)
        for reminder in reminders:
            self.assertEqual(reminder.reminder_date, date(2027, 1, 7))
            self.assertEqual(reminder.deadline, date(2027, 3, 31))
            self.assertTrue(reminder.email_sent)

    def test_email_names_the_deadline_the_open_count_and_the_page(self):
        self.run_on(date(2027, 1, 7))

        email = next(message for message in mail.outbox
                     if message.to == ["reminder-owner@example.com"])
        self.assertEqual(
            email.subject,
            "Erinnerung: Hinweis auf Urlaubsverfall am 31.03.2027 | "
            "Tagesmappe")
        self.assertIn("Hallo Olga,", email.body)
        # The owner confirms for the admin and the staff member
        self.assertIn("2 von 2 Mitarbeitern", email.body)
        self.assertIn(
            f"{settings.SITE_URL}{reverse('leave_expiry_notices')}",
            email.body)
        self.assertIn(
            "Tagesmappe verschickt den Hinweis nicht und prüft ihn nicht.",
            email.body)
        html = email.alternatives[0][0]
        self.assertIn("2 von 2 Mitarbeitern", html)
        self.assertIn(reverse("leave_expiry_notices"), html)
        self.assertNotIn("?year=", html)

    def test_email_is_written_in_the_recipients_language(self):
        self.owner.preferred_language = "en"
        self.owner.save()

        self.run_on(date(2027, 1, 7))

        email = next(message for message in mail.outbox
                     if message.to == ["reminder-owner@example.com"])
        self.assertEqual(
            email.subject,
            "Reminder: leave expiry notice for 31.03.2027 | Tagesmappe")
        self.assertIn("2 of 2 employees", email.body)
        self.assertIn("Tagesmappe neither sends nor checks the notice.",
                      email.body)

    def test_admin_count_leaves_out_themselves(self):
        self.run_on(date(2027, 1, 7))

        email = next(message for message in mail.outbox
                     if message.to == ["reminder-admin@example.com"])
        self.assertIn("1 von 1 Mitarbeitern", email.body)

    def test_email_holds_no_employee_names(self):
        self.staff.first_name = "Zacharias"
        self.staff.save()

        self.run_on(date(2027, 1, 7))

        for email in mail.outbox:
            self.assertNotIn("Zacharias", email.body)

    def test_october_reminder_is_about_next_years_deadline(self):
        self.run_on(date(2026, 10, 1))

        self.assertEqual(len(mail.outbox), 2)
        self.assertIn("31.03.2027", mail.outbox[0].subject)

    def test_each_reminder_is_sent_once(self):
        self.run_on(date(2027, 1, 7))
        self.run_on(date(2027, 1, 8))

        self.assertEqual(len(mail.outbox), 2)

    def test_october_and_january_are_separate_reminders(self):
        self.run_on(date(2026, 10, 1))
        self.run_on(date(2027, 1, 7))

        self.assertEqual(len(mail.outbox), 4)

    def test_missed_runs_are_caught_up_for_seven_days(self):
        self.run_on(date(2027, 1, 14))
        self.assertEqual(len(mail.outbox), 2)

    def test_no_reminder_after_the_catch_up_days(self):
        self.run_on(date(2027, 1, 15))
        self.assertEqual(mail.outbox, [])

    def test_nobody_left_to_confirm_means_no_email(self):
        for employee in (self.admin, self.staff):
            self.make_expiry_notice(employee, date(2027, 3, 31),
                                    informed_on=date(2026, 10, 10))

        self.run_on(date(2027, 1, 7))

        self.assertEqual(mail.outbox, [])
        # Claimed anyway, so later runs in the window don't check again
        self.assertEqual(
            LeaveExpiryReminder.objects.filter(email_sent=False).count(), 2)

    def test_account_without_employees_gets_no_email(self):
        account = self.make_account()
        self.make_user_profile(
            "reminder-solo", account=account, role=UserProfile.Role.OWNER)

        self.run_on(date(2027, 1, 7))

        self.assertNotIn("reminder-solo@example.com", self.recipients())

    def test_staff_and_removed_admins_get_no_email(self):
        self.admin.is_active = False
        self.admin.save()

        self.run_on(date(2027, 1, 7))

        self.assertEqual(self.recipients(), ["reminder-owner@example.com"])

    def test_read_only_accounts_get_no_email(self):
        cases = {
            "locked": {"account_status": Account.Status.LOCKED},
            "trial ended": {
                "account_status": Account.Status.TRIAL,
                "trial_end_date": timezone.now() - timedelta(days=1),
            },
        }
        for name, fields in cases.items():
            with self.subTest(name):
                mail.outbox = []
                LeaveExpiryReminder.objects.all().delete()
                Account.objects.filter(pk=self.account.pk).update(**fields)

                self.run_on(date(2027, 1, 7))

                self.assertEqual(mail.outbox, [])

    def test_running_trial_gets_the_reminder(self):
        Account.objects.filter(pk=self.account.pk).update(
            account_status=Account.Status.TRIAL,
            trial_end_date=timezone.now() + timedelta(days=10))

        self.run_on(date(2027, 1, 7))

        self.assertEqual(len(mail.outbox), 2)

    def test_failed_email_is_retried_and_the_others_are_sent(self):
        original_send = EmailMultiAlternatives.send

        def fail_for_owner(message, *args, **kwargs):
            if message.to == ["reminder-owner@example.com"]:
                raise ConnectionError("Brevo down")
            return original_send(message, *args, **kwargs)

        with patch.object(EmailMultiAlternatives, "send", fail_for_owner), \
                self.assertLogs(
                    "attendance.management.commands."
                    "send_leave_expiry_reminders", level="ERROR") as logs:
            with self.assertRaises(CommandError):
                self.run_on(date(2027, 1, 7))

        self.assertIn(f"profile {self.owner.pk}", logs.output[0])

        self.assertEqual(self.recipients(), ["reminder-admin@example.com"])
        # The owner's claim was released, so the next run sends it
        self.assertFalse(LeaveExpiryReminder.objects.filter(
            user_profile=self.owner).exists())

        self.run_on(date(2027, 1, 8))

        self.assertEqual(self.recipients(), [
            "reminder-admin@example.com", "reminder-owner@example.com"])
