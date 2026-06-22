# attendance/utils.py
from .models import Leave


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


def leave_days_in_period(leave, period_start, period_end):
    start = max(leave.date_start, period_start)
    end = min(leave.date_end, period_end)

    if start > end:
        return 0

    days = (end - start).days + 1

    if leave.leave_type == Leave.LeaveType.HALF_DAY:
        return days * 0.5

    return days


def date_validation(start, end):

    if end < start:
        return False
    else:
        return True
