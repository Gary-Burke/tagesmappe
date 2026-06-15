# attendance/utils.py
from .models import Leave


def existing_leave_check(profile, date_start, date_end):
    """
    Returns True if the given date range overlaps with any active
    or pending leave for this profile.
    Two date ranges overlap when: start_a <= end_b AND end_a >= start_b.
    """
    return profile.leaves.filter(
        date_start__lte=date_end,
        date_end__gte=date_start,
    ).exclude(
        status__in=[Leave.Status.DENIED, Leave.Status.WITHDRAWN]
    ).exists()
