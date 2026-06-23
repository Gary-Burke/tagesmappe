from datetime import date
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone

from profiles.models import UserProfile

from .models import EmployeeLeaveYear, Leave
from .services import get_employee_leave_year_summary


class EmployeeLeaveYearSummaryTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="employee@example.com",
            email="employee@example.com",
            password="testpass123",
        )
        self.profile = self.user.userprofile
        self.profile.initial_leave_days = Decimal("10")
        self.profile.annual_leave_days = Decimal("25")
        self.profile.save()
        UserProfile.objects.filter(pk=self.profile.pk).update(
            created_at=timezone.datetime(
                2025, 6, 1, tzinfo=timezone.get_current_timezone()
            )
        )
        self.profile.refresh_from_db()

    def test_first_tracked_year_uses_initial_leave(self):
        summary = get_employee_leave_year_summary(
            self.profile,
            2025,
            as_of=date(2025, 12, 31),
        )

        self.assertEqual(summary.entitlement_days, Decimal("10.00"))
        self.assertEqual(summary.carried_over_days, Decimal("0.00"))
        self.assertEqual(summary.remaining_days, Decimal("10.00"))

    def test_later_year_uses_annual_leave_and_expires_unused_carryover(self):
        Leave.objects.create(
            user_profile=self.profile,
            category=Leave.Category.ANNUAL,
            date_start=date(2025, 12, 1),
            date_end=date(2025, 12, 5),
            status=Leave.Status.APPROVED,
        )
        Leave.objects.create(
            user_profile=self.profile,
            category=Leave.Category.ANNUAL,
            date_start=date(2026, 2, 2),
            date_end=date(2026, 2, 3),
            status=Leave.Status.APPROVED,
        )
        Leave.objects.create(
            user_profile=self.profile,
            category=Leave.Category.ANNUAL,
            date_start=date(2026, 4, 6),
            date_end=date(2026, 4, 9),
            status=Leave.Status.APPROVED,
        )

        summary = get_employee_leave_year_summary(
            self.profile,
            2026,
            as_of=date(2026, 4, 1),
        )

        self.assertEqual(summary.entitlement_days, Decimal("25.00"))
        self.assertEqual(summary.carried_over_days, Decimal("5.00"))
        self.assertEqual(summary.carryover_used_days, Decimal("2.00"))
        self.assertEqual(summary.carryover_expired_days, Decimal("3.00"))
        self.assertEqual(summary.annual_leave_taken_days, Decimal("6.00"))
        self.assertEqual(summary.current_year_used_days, Decimal("4.00"))
        self.assertEqual(summary.remaining_days, Decimal("21.00"))

    def test_existing_year_keeps_entitlement_snapshot(self):
        EmployeeLeaveYear.objects.create(
            user_profile=self.profile,
            year=2026,
            entitlement_days=Decimal("24"),
        )
        self.profile.annual_leave_days = Decimal("30")
        self.profile.save()

        summary = get_employee_leave_year_summary(
            self.profile,
            2026,
            as_of=date(2026, 1, 1),
        )

        self.assertEqual(summary.entitlement_days, Decimal("24.00"))
