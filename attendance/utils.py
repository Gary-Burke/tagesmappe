# attendance/utils.py
from django.utils.translation import gettext as _
from .models import Leave
from datetime import date, timedelta


def existing_leave_check(profile, date_start, date_end, exclude_pk=None):
    """
    Returns True if the given date range overlaps with any active
    or pending leave for this profile.
    Two date ranges overlap when: start_a <= end_b AND end_a >= start_b.
    exclude_pk: optionally exclude a specific Leave pk — used when editing
    an existing record so it doesn't conflict with itself.
    """
    qs = profile.leaves.filter(
        date_start__lte=date_end,
        date_end__gte=date_start,
    ).exclude(
        status__in=[Leave.Status.DENIED, Leave.Status.WITHDRAWN]
    )
    if exclude_pk is not None:
        qs = qs.exclude(pk=exclude_pk)
    return qs.exists()


def leave_days_in_period(profile, leave, period_start, period_end):
    start = max(leave.date_start, period_start)
    end = min(leave.date_end, period_end)
    if start > end:
        return 0

    days = (end - start).days + 1
    days_list = [start + timedelta(days=i) for i in range(days)]

    # Exclude public holidays. The employee's subdivision may have
    # changed during or after this leave, so resolve the subdivision
    # that was actually in effect on each day rather than using the
    # profile's current subdivision.
    holiday_cache = {}
    for day in days_list:
        subdivision = profile.get_subdivision_on(day)
        cache_key = (subdivision, day.year)
        if cache_key not in holiday_cache:
            holiday_cache[cache_key] = profile.get_holidays(
                day.year, subdivision=subdivision)
        if day in holiday_cache[cache_key]:
            days -= 1

    # work_weekends may have changed during or after this leave, so
    # resolve the setting in effect on each day rather than the
    # profile's current value.
    for day in days_list:
        if day.weekday() > 4 and not profile.get_work_weekends_on(day):
            days -= 1

    if leave.leave_type == Leave.LeaveType.HALF_DAY:
        return days * 0.5
    return days


def date_validation(start, end):
    if end < start:
        return False
    else:
        return True


def get_week_ranges(anchor=None, num_weeks=5):
    """
    Returns weeks as a list, newest first (index 0 = anchor week).
    anchor: a date within the most recent week to show. Defaults to today.
    Note: never use date.today() as a default argument directly —
    it gets evaluated once at import time, not each call.
    """
    if anchor is None:
        anchor = date.today()
    today = date.today()
    current_monday = today - timedelta(days=today.weekday())
    monday = anchor - timedelta(days=anchor.weekday())
    weeks = []
    for i in range(num_weeks):
        week_start = monday - timedelta(weeks=i)
        week_end = week_start + timedelta(days=6)
        week_number = week_start.isocalendar().week
        this_week = True if week_start == current_monday else False
        label = (
            _('Diese Woche') if this_week
            else _('KW %(week_number)s') % {'week_number': week_number}
        )
        weeks.append({
            'label': label,
            'start': week_start,
            'end': week_end,
            'this_week': this_week,
        })
    return weeks


def minutes_to_display(total_minutes):
    """Converts an integer of minutes to a readable string like '7h 30m'."""
    if not total_minutes:
        return '—'
    hours, mins = divmod(total_minutes, 60)
    return f'{hours}h {mins:02d}m'
