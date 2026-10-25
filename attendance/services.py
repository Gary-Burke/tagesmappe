# attendance/services.py
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from django.utils import timezone

from .models import EmployeeLeaveYear, Leave, WorkingHours
from .utils import leave_days_in_period


LEAVE_EXPIRE_DEADLINE = date(date.today().year, 3, 31)

APPROVED_LEAVE_STATUSES = [
    Leave.Status.APPROVED,
    Leave.Status.COMPLETED,
]

ZERO = Decimal("0")


@dataclass
class LeaveYearSummary:
    year: int
    entitlement_days: Decimal = ZERO
    carried_over_days: Decimal = ZERO
    carryover_used_days: Decimal = ZERO
    carryover_expired_days: Decimal = ZERO
    annual_leave_taken_days: Decimal = ZERO
    current_year_used_days: Decimal = ZERO
    remaining_days: Decimal = ZERO

    @property
    def available_days(self):
        return self.entitlement_days + self.carried_over_days


def decimal_days(value):
    return Decimal(str(value)).quantize(Decimal("0.01"))


def first_leave_year(profile):
    if profile.created_at:
        return timezone.localtime(profile.created_at).year

    return date.today().year


def entitlement_for_year(profile, year):
    if year == first_leave_year(profile):
        return profile.initial_leave_days or ZERO

    return profile.annual_leave_days or ZERO


def annual_leave_days(profile, year, period_start, period_end, leaves=None):
    """
    leaves: optionally pass a pre-fetched iterable of the year's ANNUAL
    leaves to avoid querying again. leave_days_in_period() clips each
    leave to period_start/period_end and returns 0 for leaves outside
    that range, so a full-year list works correctly even when this is
    called for a narrower sub-period (e.g. the carryover-deadline
    window in calculate_employee_leave_year).
    """
    if leaves is None:
        leaves = Leave.objects.filter(
            user_profile=profile,
            category=Leave.Category.ANNUAL,
            status__in=APPROVED_LEAVE_STATUSES,
            date_start__lte=period_end,
            date_end__gte=period_start,
        )

    total = ZERO
    for leave in leaves:
        total += decimal_days(
            leave_days_in_period(profile, leave, period_start, period_end)
        )

    return total


def deadline(profile, year):
    # Keep unused profile parameter as trade-off since this function is called
    # from multiple places and the signature is consistent before removing
    # country selections.
    return date(year, LEAVE_EXPIRE_DEADLINE.month, LEAVE_EXPIRE_DEADLINE.day)


def carryover_expiry_reached(year, as_of, carryover_deadline):
    return year < as_of.year or as_of >= (
        carryover_deadline + timedelta(days=1))


def empty_leave_year_summary(year):
    return LeaveYearSummary(year=year)


def calculate_employee_leave_year(
        profile, year, previous_summary, as_of=None, leaves_for_year=None):
    as_of = as_of or date.today()
    year_start = date(year, 1, 1)
    year_end = date(year, 12, 31)

    balance, _ = EmployeeLeaveYear.objects.get_or_create(
        user_profile=profile,
        year=year,
        defaults={
            "entitlement_days": entitlement_for_year(profile, year),
        },
    )

    carried_over = (
        max(previous_summary.remaining_days, ZERO)
        if previous_summary
        else ZERO
    )

    # leaves_for_year: pass the caller's own already-fetched leaves for
    # this exact year (e.g. EmployeeLeaveOverviewList's prefetch already
    # covers every category for the year being viewed) to skip this
    # query entirely — filtering to ANNUAL happens in Python instead.
    # Falls back to querying when nothing was passed in, unchanged from
    # before.
    if leaves_for_year is not None:
        year_leaves = [
            leave for leave in leaves_for_year
            if leave.category == Leave.Category.ANNUAL
        ]
    else:
        year_leaves = list(Leave.objects.filter(
            user_profile=profile,
            category=Leave.Category.ANNUAL,
            status__in=APPROVED_LEAVE_STATUSES,
            date_start__lte=year_end,
            date_end__gte=year_start,
        ))

    annual_taken = annual_leave_days(
        profile, year, year_start, year_end, leaves=year_leaves)

    carryover_deadline = deadline(profile, year)

    carryover_expired = ZERO

    if carryover_deadline:
        carried_over_annual_taken = annual_leave_days(
            profile, year, year_start, carryover_deadline, leaves=year_leaves)
        carryover_used = min(carried_over, carried_over_annual_taken)
        if carryover_expiry_reached(year, as_of, carryover_deadline):
            carryover_expired = carried_over - carryover_used
    else:
        carried_over_annual_taken = 0
        carryover_used = 0
        carryover_expired = 0

    current_year_used = annual_taken - carryover_used
    remaining = (
        balance.entitlement_days
        + carried_over
        - carryover_used
        - carryover_expired
        - current_year_used
    )

    balance.carried_over_days = carried_over
    balance.carryover_used_days = carryover_used
    balance.carryover_expired_days = carryover_expired
    balance.annual_leave_taken_days = annual_taken
    balance.current_year_used_days = current_year_used
    balance.remaining_days = remaining
    balance.calculated_at = timezone.now()
    balance.save(update_fields=[
        "carried_over_days",
        "carryover_used_days",
        "carryover_expired_days",
        "annual_leave_taken_days",
        "current_year_used_days",
        "remaining_days",
        "calculated_at",
    ])

    return LeaveYearSummary(
        year=year,
        entitlement_days=balance.entitlement_days,
        carried_over_days=balance.carried_over_days,
        carryover_used_days=balance.carryover_used_days,
        carryover_expired_days=balance.carryover_expired_days,
        annual_leave_taken_days=balance.annual_leave_taken_days,
        current_year_used_days=balance.current_year_used_days,
        remaining_days=balance.remaining_days,
    )


def get_employee_leave_year_summary(profile, year, as_of=None,
                                    leaves_for_year=None):
    start_year = first_leave_year(profile)

    if year < start_year:
        return empty_leave_year_summary(year)

    previous_summary = None
    summary = None

    for leave_year in range(start_year, year + 1):
        summary = calculate_employee_leave_year(
            profile=profile,
            year=leave_year,
            previous_summary=previous_summary,
            as_of=as_of,
            # Only relevant for the final iteration (== year) — earlier
            # years aren't covered by the caller's pre-fetched leaves,
            # so they still query for themselves as before.
            leaves_for_year=(
                leaves_for_year if leave_year == year else None
            ),
        )
        previous_summary = summary

    return summary


def apply_leave_agreement_change(previous_profile, profile, as_of=None):
    """
    Called after an owner changed an employee's leave agreement
    (initial_leave_days / annual_leave_days). The change applies from the
    current year on; past years keep the entitlement of the agreement
    that was in force then.

    previous_profile: the profile as it was before the change, e.g. a
    fresh copy from the database taken before saving the form.

    Leave-year rows are created lazily, with the profile's current
    entitlement. So every past year is first calculated with the previous
    agreement: existing rows keep their entitlement, missing ones are
    created with the old values, and a later calculation can't fill them
    in with the new ones.
    """
    as_of = as_of or timezone.localdate()

    if as_of.year > first_leave_year(previous_profile):
        get_employee_leave_year_summary(
            previous_profile, as_of.year - 1, as_of=as_of)

    for leave_year in EmployeeLeaveYear.objects.filter(
            user_profile=profile, year__gte=as_of.year):
        leave_year.entitlement_days = entitlement_for_year(
            profile, leave_year.year)
        leave_year.save(update_fields=["entitlement_days"])


def week_days_for(profile, monday):
    """
    The days shown for the week starting on monday: Mon-Sun if the
    employee worked weekends that week, otherwise Mon-Fri.
    """
    day_count = 7 if profile.get_work_weekends_on(monday) else 5
    return [monday + timedelta(days=i) for i in range(day_count)]


def overlapping_shift_days(profile, shifts):
    """
    The days of shifts that must not be saved because they would
    overlap a nightshift. A nightshift ends on the next day, and that
    day's shift must not start before it ends: start Mon 20:00, end
    Tue 08:00 means Tue starts at 08:00 at the earliest.

    shifts: the days to save as {day: unsaved WorkingHours, or None if
    the day is deleted}. Each day is checked against the day before and
    the day after, as they will be after saving. Of two overlapping
    days the later one is not saved; if the earlier one still overlaps
    the later day as it was saved before, it is not saved either.
    Only changed start and end times are checked, so an overlap saved
    before this check existed does not block other changes. A locked
    day is not changed (see the working_hours view).
    """
    if not shifts:
        return []
    one_day = timedelta(days=1)
    saved = {
        record.workday: record
        for record in WorkingHours.objects.filter(
            user_profile=profile,
            workday__range=(min(shifts) - one_day, max(shifts) + one_day),
        )
    }

    def times(record):
        if record is None:
            return None
        return (record.time_arrived, record.time_departed)

    changed = {
        day for day, shift in shifts.items()
        if not (day in saved and saved[day].locked)
        and times(shift) != times(saved.get(day))
    }
    after_saving = {**saved, **{day: shifts[day] for day in changed}}

    def starts_too_early(day):
        # Whether the shift of the day before is still running when the
        # day's shift starts
        before = after_saving.get(day - one_day)
        shift = after_saving.get(day)
        if before is None or shift is None or before.ends_at() is None:
            return False
        return before.ends_at() > shift.starts_at()

    overlapping = []
    while True:
        # Every pair of days with a change, named by its later day
        later_days = sorted(changed | {day + one_day for day in changed})
        later = next((day for day in later_days if starts_too_early(day)),
                     None)
        if later is None:
            return sorted(overlapping)
        # Keep the later day as it was saved, or else the earlier one
        day = later if later in changed else later - one_day
        changed.remove(day)
        after_saving[day] = saved.get(day)
        overlapping.append(day)


def working_week_summary(profile, monday):
    """
    One week of an employee's working hours, leave and public holidays,
    plus the week's totals. Shared by the employee's own page
    (working_hours) and the team admin's read-only view
    (working_hours_detail), so both always show the same numbers.
    """
    week_days = week_days_for(profile, monday)
    end_of_week = week_days[-1]

    # Return existing instances matching selected week (date range)
    existing = WorkingHours.objects.filter(
        user_profile=profile,
        workday__in=week_days
    )

    # Fetch only leave records that overlap with the visible week
    # (avoids loading entire leave history as the app grows)
    leaves = Leave.objects.filter(
        user_profile=profile,
        status__in=APPROVED_LEAVE_STATUSES,
        date_start__lte=end_of_week,
        date_end__gte=monday,
    )

    # Handle weeks spanning New Year — Jan 1 would be missed if only
    # fetching holidays for monday.year
    week_subdivision = profile.get_subdivision_on(monday)

    if end_of_week.year != monday.year:
        public_holidays = {
            **profile.get_holidays(monday.year, subdivision=week_subdivision),
            **profile.get_holidays
            (end_of_week.year, subdivision=week_subdivision),
        }
    else:
        public_holidays = profile.get_holidays(
            monday.year, subdivision=week_subdivision)

    # Store all leave as individual days
    # Used by adding to list week and passing to template
    leave_days = {}
    for leave in leaves:
        start = leave.date_start
        end = leave.date_end
        duration = (end - start).days + 1
        for i in range(duration):
            leave_days[start + timedelta(days=i)] = leave

    # Store working hours record per day in range
    # Used by adding to list week and passing to template
    records = {}
    for record in existing:
        records[record.workday] = record

    week = []
    for day in week_days:
        week.append({
            'date': day,
            'record': records.get(day),
            'leave': leave_days.get(day),
            'is_weekend': day.weekday() >= 5,
            'public_holidays': public_holidays.get(day),
        })

    # Calculate total amount of time worked during selected week
    week_total = sum(
        (
            day["record"].total_hours()
            for day in week
            if day["record"] and day["record"].total_hours()
        ),
        timedelta()
    )

    total_minutes = int(week_total.total_seconds() // 60)
    total_hours, total_minutes = divmod(total_minutes, 60)

    # Calculate total amount of public holidays during selected week
    public_holidays_total = sum(
        8 if day["public_holidays"] else 0 for day in week
    )

    # Calculate total amount of leave during selected week
    leave_total = sum(
        4 if day["leave"] and not day["public_holidays"] and day["leave"].leave_type == Leave.LeaveType.HALF_DAY  # noqa
        else 8 if day["leave"] and not day["public_holidays"]
        else 0
        for day in week
    )

    total_hours += leave_total
    total_hours += public_holidays_total

    return {
        'week': week,
        'end_of_week': end_of_week,
        'total_hours': total_hours,
        'total_minutes': total_minutes,
        'leave_total': leave_total,
        'public_holidays_total': public_holidays_total,
    }
