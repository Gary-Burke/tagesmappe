# attendance/services.py
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Prefetch
from django.utils import timezone

from profiles.models import UserProfile

from .models import EmployeeLeaveYear, Leave, LeaveExpiryNotice, WorkingHours
from .utils import leave_days_in_period


# Carried-over leave expires after 31 March if the employee was told in
# the first quarter (Q1); the rest of the leave expires at the end of the
# year if they were told from April to December (Q2-Q4). Both notices are
# a LeaveExpiryNotice, told apart by their deadline.
LEAVE_EXPIRE_DEADLINE = date(date.today().year, 3, 31)
YEAR_END_DEADLINE = date(date.today().year, 12, 31)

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
    # Leave left at the end of the year that expired on 31 December
    year_end_expired_days: Decimal = ZERO
    # The active confirmations for this year's deadlines, if any:
    # 31 March (carried-over leave) and 31 December (the year's leave)
    expiry_notice: object = None
    year_end_notice: object = None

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
    """The carryover deadline of year: 31 March (Q1 notice)."""
    # Keep unused profile parameter as trade-off since this function is called
    # from multiple places and the signature is consistent before removing
    # country selections.
    return date(year, LEAVE_EXPIRE_DEADLINE.month, LEAVE_EXPIRE_DEADLINE.day)


def year_end_deadline(year):
    """The year-end deadline of year: 31 December (Q2-Q4 notice)."""
    return date(year, YEAR_END_DEADLINE.month, YEAR_END_DEADLINE.day)


def notice_deadlines(year):
    """Both deadlines of year, in order: 31 March and 31 December."""
    return [deadline(None, year), year_end_deadline(year)]


def is_carryover_deadline(notice_deadline):
    """Whether notice_deadline is a 31 March one (Q1), not 31 December."""
    return notice_deadline == deadline(None, notice_deadline.year)


def notice_period_start(notice_deadline):
    """
    The first day the notice for notice_deadline can be given on: the
    period ends on the deadline and starts on 1 January for 31 March
    (Q1), on 1 April for 31 December (Q2-Q4).
    """
    if is_carryover_deadline(notice_deadline):
        return date(notice_deadline.year, 1, 1)
    return deadline(None, notice_deadline.year) + timedelta(days=1)


def carryover_expiry_reached(year, as_of, carryover_deadline):
    return year < as_of.year or as_of >= (
        carryover_deadline + timedelta(days=1))


def current_notice_deadline(today):
    """
    The deadline of the current notice period: 31 March from January to
    March (Q1), 31 December from April to December (Q2-Q4).
    """
    carryover_deadline = deadline(None, today.year)
    if today <= carryover_deadline:
        return carryover_deadline
    return year_end_deadline(today.year)


def informed_on_range(notice_deadline, today):
    """
    The first and last day a notice for notice_deadline can have been
    given on: within its period (notice_period_start up to the
    deadline), and never after today.
    """
    return notice_period_start(notice_deadline), min(notice_deadline, today)


def deadline_passed(notice_deadline, today):
    """
    Whether notice_deadline is over. From the day after it, notices for
    it can no longer be confirmed or withdrawn: the leave has already
    expired or been carried over.
    """
    return today > notice_deadline


def due_expiry_reminder_date(today):
    """
    The first day of the reminder window (settings.
    LEAVE_EXPIRY_REMINDER_DATES plus the catch-up days) that today falls
    in, or None outside the windows.
    """
    catch_up = timedelta(days=settings.LEAVE_EXPIRY_REMINDER_CATCH_UP_DAYS)
    for month, day in settings.LEAVE_EXPIRY_REMINDER_DATES:
        start = date(today.year, month, day)
        if start <= today <= start + catch_up:
            return start
    return None


def expiry_notice_profiles(profile):
    """
    The active employees for whom the profile may confirm or withdraw a
    notice: the owner for all of them, an admin for all except
    themselves, as with leave decisions (Leave.objects.decidable_by).
    The owner is never included: their own leave does not expire
    (leave_expires).
    """
    if not profile.account_id or not profile.is_team_admin:
        return UserProfile.objects.none()
    profiles = UserProfile.objects.filter(
        account_id=profile.account_id,
        is_active=True,
        role__in=UserProfile.EMPLOYEE_ROLES,
    )
    if profile.is_admin:
        profiles = profiles.exclude(pk=profile.pk)
    return profiles


def unconfirmed_expiry_notice_profiles(profile, carryover_deadline):
    """expiry_notice_profiles() without an active notice for the deadline"""
    confirmed = LeaveExpiryNotice.objects.active().filter(
        deadline=carryover_deadline).values("user_profile_id")
    return expiry_notice_profiles(profile).exclude(pk__in=confirmed)


def _active_expiry_notices(profile):
    """
    The profile's active confirmations. The team overview prefetches them
    as profile.active_expiry_notices; otherwise they are loaded once and
    kept on the instance, because the leave-year calculation asks once
    per year.
    """
    if not hasattr(profile, "active_expiry_notices"):
        profile.active_expiry_notices = list(
            LeaveExpiryNotice.objects.active().filter(user_profile=profile))
    return profile.active_expiry_notices


def _forget_expiry_notices(profile):
    if hasattr(profile, "active_expiry_notices"):
        del profile.active_expiry_notices


def active_expiry_notice(profile, notice_deadline):
    return next(
        (notice for notice in _active_expiry_notices(profile)
         if notice.deadline == notice_deadline),
        None,
    )


def leave_expires(profile, notice_deadline):
    """
    Whether leave not taken by notice_deadline expires: carried-over
    leave on 31 March, the leave left at the end of the year on
    31 December. Leave only expires if the employer asked the employee
    in time to take it and warned that it would expire otherwise.
    Tagesmappe can't know that, so it relies on a confirmation by the
    owner or an admin (LeaveExpiryNotice). Without it, the leave is
    carried over. The owner's own leave never expires: nobody confirms a
    notice for them.
    """
    if profile.is_owner:
        return False
    return active_expiry_notice(profile, notice_deadline) is not None


def record_expiry_notices(confirmed_by, employees, notice_deadline,
                          informed_on):
    """
    Saves a confirmation for each employee who has no active one for the
    deadline yet, and returns how many were saved. The caller checks
    who may be confirmed and the date (LeaveExpiryNoticeForm).
    """
    saved = 0
    for employee in employees:
        try:
            with transaction.atomic():
                LeaveExpiryNotice.objects.create(
                    user_profile=employee,
                    deadline=notice_deadline,
                    informed_on=informed_on,
                    confirmed_by=confirmed_by,
                )
        except IntegrityError:
            # Confirmed in the meantime, e.g. by another admin
            continue
        _forget_expiry_notices(employee)
        saved += 1
    return saved


def withdraw_expiry_notice(notice, withdrawn_by):
    """Withdraws a confirmation; the row is kept for the history."""
    notice.withdrawn_by = withdrawn_by
    notice.withdrawn_at = timezone.now()
    notice.save(update_fields=["withdrawn_by", "withdrawn_at"])
    _forget_expiry_notices(notice.user_profile)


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
    # this exact year (e.g. EmployeeLeaveOverviewList's prefetch of the
    # annual leave for the year being viewed) to skip this query
    # entirely — filtering to ANNUAL happens in Python instead.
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
        # Without a confirmed notice the days stay and are carried over
        # into the next year again.
        if (carryover_expiry_reached(year, as_of, carryover_deadline)
                and leave_expires(profile, carryover_deadline)):
            carryover_expired = carried_over - carryover_used
    else:
        carried_over_annual_taken = 0
        carryover_used = 0
        carryover_expired = 0

    current_year_used = annual_taken - carryover_used
    left_at_year_end = (
        balance.entitlement_days
        + carried_over
        - carryover_used
        - carryover_expired
        - current_year_used
    )

    # What is left at the end of the year expires on 31 December if the
    # employee was told in Q2-Q4; otherwise it is carried over into the
    # next year. This includes carried-over days that did not expire on
    # 31 March: they have become part of this year's leave.
    end_of_year = year_end_deadline(year)
    year_end_expired = ZERO
    if (deadline_passed(end_of_year, as_of)
            and leave_expires(profile, end_of_year)):
        year_end_expired = max(left_at_year_end, ZERO)
    remaining = left_at_year_end - year_end_expired

    balance.carried_over_days = carried_over
    balance.carryover_used_days = carryover_used
    balance.carryover_expired_days = carryover_expired
    balance.year_end_expired_days = year_end_expired
    balance.annual_leave_taken_days = annual_taken
    balance.current_year_used_days = current_year_used
    balance.remaining_days = remaining
    balance.calculated_at = timezone.now()
    balance.save(update_fields=[
        "carried_over_days",
        "carryover_used_days",
        "carryover_expired_days",
        "year_end_expired_days",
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
        year_end_expired_days=balance.year_end_expired_days,
        annual_leave_taken_days=balance.annual_leave_taken_days,
        current_year_used_days=balance.current_year_used_days,
        remaining_days=balance.remaining_days,
        expiry_notice=(
            active_expiry_notice(profile, carryover_deadline)
            if carryover_deadline else None
        ),
        year_end_notice=active_expiry_notice(profile, end_of_year),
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


@dataclass
class NoticePeriodStatus:
    """One notice period of one employee, for the breakdown table."""
    deadline: date
    notice: object = None
    # False before the period has started, or if the employee only
    # started after its deadline: no notice was due then
    due: bool = True


@dataclass
class ExpiryNoticeRow:
    employee: UserProfile
    # The days that expire on the deadline if the notice is confirmed:
    # on 31 March the carried-over days not taken by then, on
    # 31 December the leave left (planned leave counts as taken).
    open_days: Decimal
    notice: object = None
    # NoticePeriodStatus per deadline passed as breakdown_deadlines
    breakdown: list = None


def expiry_notice_rows(profile, notice_deadline, as_of=None,
                       breakdown_deadlines=()):
    """
    One row per employee the profile may confirm a notice for
    (expiry_notice_profiles), with the open days and the active
    confirmation for notice_deadline, if any, and the status of the
    notices for breakdown_deadlines.
    """
    as_of = as_of or timezone.localdate()
    employees = (
        expiry_notice_profiles(profile)
        .prefetch_related(Prefetch(
            "leave_expiry_notices",
            queryset=LeaveExpiryNotice.objects.active().select_related(
                "confirmed_by"),
            to_attr="active_expiry_notices",
        ))
        .order_by("first_name", "last_name")
    )
    rows = []
    for employee in employees:
        summary = get_employee_leave_year_summary(
            employee, notice_deadline.year, as_of=as_of)
        if is_carryover_deadline(notice_deadline):
            open_days = (summary.carried_over_days
                         - summary.carryover_used_days)
        else:
            open_days = summary.remaining_days
        started_on = (timezone.localtime(employee.created_at).date()
                      if employee.created_at else None)
        rows.append(ExpiryNoticeRow(
            employee=employee,
            open_days=max(open_days, ZERO),
            notice=active_expiry_notice(employee, notice_deadline),
            breakdown=[
                NoticePeriodStatus(
                    deadline=breakdown_deadline,
                    notice=active_expiry_notice(employee, breakdown_deadline),
                    due=(notice_period_start(breakdown_deadline) <= as_of
                         and (started_on is None
                              or started_on <= breakdown_deadline)),
                )
                for breakdown_deadline in breakdown_deadlines
            ],
        ))
    return rows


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
