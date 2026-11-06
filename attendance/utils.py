# attendance/utils.py
import logging

from django.utils.translation import gettext as _
from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import translation
from datetime import date, datetime, timedelta

from .models import Leave
from profiles.models import UserProfile

logger = logging.getLogger(__name__)

# Week navigation only accepts dates in this range. The views add and
# subtract weeks from the chosen date (prev/next links, 14-day
# calendar, 8-week overview), which near date.min/date.max overflows.
EARLIEST_NAV_DATE = date(2000, 1, 1)
LATEST_NAV_DATE = date(2099, 12, 31)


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

    # Exclude public holidays and non-working weekend days. Both are
    # checked per day with elif, so a holiday on a weekend is subtracted
    # once, not twice (which undercounted leave, down to -1 for leave
    # on a single weekend holiday such as Easter Sunday in Brandenburg).
    # The employee's subdivision and work_weekends may have changed
    # during or after this leave, so resolve the values that were
    # actually in effect on each day rather than the current ones.
    holiday_cache = {}
    for day in days_list:
        subdivision = profile.get_subdivision_on(day)
        cache_key = (subdivision, day.year)
        if cache_key not in holiday_cache:
            holiday_cache[cache_key] = profile.get_holidays(
                day.year, subdivision=subdivision)
        if day in holiday_cache[cache_key]:
            days -= 1
        elif day.weekday() > 4 and not profile.get_work_weekends_on(day):
            days -= 1

    if leave.leave_type == Leave.LeaveType.HALF_DAY:
        return days * 0.5
    return days


def parse_monday(value, default):
    """
    Monday of the week containing the YYYY-MM-DD date in value (the
    ?week= / ?anchor= navigation parameter). Returns default when value
    is missing, malformed or outside the supported range.
    """
    if not value:
        return default
    try:
        day = datetime.strptime(value, '%Y-%m-%d').date()
    except ValueError:
        return default
    if not EARLIEST_NAV_DATE <= day <= LATEST_NAV_DATE:
        return default
    return day - timedelta(days=day.weekday())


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
    """Converts an integer of minutes to a readable string like '7H 30M'."""
    if not total_minutes:
        return '—'
    hours, mins = divmod(total_minutes, 60)
    return f'{hours}H {mins:02d}M'


def _get_owner_profile(account):
    profile = account.user_profiles.filter(
        role=UserProfile.Role.OWNER
    ).select_related("user").first()

    if profile is None:
        logger.error(
            "No owner profile found for account %s",
            account.id,
        )

    return profile


def _send_leave_email(account, leave, recipient, template_name, log_label):

    if recipient is None:
        return

    profile = leave.user_profile

    context = {
        "profile": profile,
        "site_url": settings.SITE_URL,
        "account": account,
        "leave": leave,
        "recipient": recipient,
    }

    # translation.override() restores whatever language was active
    # before this call on exit (including "none active"), unlike
    # activate()/deactivate() — deactivate() resets to LANGUAGE_CODE,
    # which would clobber the requesting user's own active language if
    # this is called mid-request (e.g. complete() sends this email
    # before rendering its own template in the customer's language).
    # The email is written in the recipient's language: the owner for
    # a new request, the employee for a decision.
    with translation.override(recipient.preferred_language):
        subject = render_to_string(
            f"attendance/emails/{template_name}_subject.txt",
            context,
        ).strip()
        text_body = render_to_string(
            f"attendance/emails/{template_name}_body.txt",
            context,
        )
        html_body = render_to_string(
            f"attendance/emails/{template_name}_body.html",
            context,
        )

    email = EmailMultiAlternatives(
        subject=subject,
        body=text_body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[recipient.user.email],
    )
    email.attach_alternative(html_body, "text/html")
    email.send()
    logger.info("%s email sent to profile %s", log_label, recipient.pk)


def _get_leave_approvers(account, leave):
    """
    Everyone who can decide on the leave request: the owner, plus the
    admins for a request from an employee. An admin never decides on
    their own request or the owner's (see Leave.objects.decidable_by).
    """
    approvers = []
    owner = _get_owner_profile(account)
    if owner is not None:
        approvers.append(owner)

    requester = leave.user_profile
    if not requester.is_owner:
        approvers.extend(
            account.user_profiles.filter(
                role=UserProfile.Role.ADMIN, is_active=True,
            ).exclude(pk=requester.pk).select_related("user")
        )
    return approvers


def send_leave_request_email(account, leave):
    """
    Emails every approver separately, each in their own language. A
    failed email is logged and does not stop the others.
    """
    for recipient in _get_leave_approvers(account, leave):
        try:
            _send_leave_email(
                account,
                leave,
                recipient=recipient,
                template_name="leave_request",
                log_label="Leave Request",
            )
        except Exception:
            logger.exception(
                "Failed to send leave request email to %s",
                recipient.user.email,
            )


def send_leave_request_decision_email(account, leave):
    _send_leave_email(
        account,
        leave,
        recipient=leave.user_profile,
        template_name="leave_request_decision",
        log_label="Leave Request Decision",
    )


def send_leave_expiry_reminder(recipient, carryover_deadline,
                               unconfirmed_count, total_count):
    """
    Reminds the owner or an admin to warn their employees that
    carried-over leave expires on carryover_deadline, and to confirm the
    notice in Tagesmappe. Written in the recipient's language. Holds no
    names or leave days, only how many employees are not confirmed yet.
    """
    context = {
        "recipient": recipient,
        "carryover_deadline": carryover_deadline,
        "unconfirmed_count": unconfirmed_count,
        "total_count": total_count,
        # The page always shows the current period, which is the
        # deadline the reminder is for
        "notices_url": (
            f"{settings.SITE_URL}{reverse('leave_expiry_notices')}"
        ),
        "guide_url": (
            settings.SITE_URL + reverse("guide_detail", args=["resturlaub"])
        ),
        "site_url": settings.SITE_URL,
    }

    with translation.override(recipient.preferred_language):
        subject = render_to_string(
            "attendance/emails/leave_expiry_reminder_subject.txt",
            context,
        ).strip()
        text_body = render_to_string(
            "attendance/emails/leave_expiry_reminder_body.txt",
            context,
        )
        html_body = render_to_string(
            "attendance/emails/leave_expiry_reminder_body.html",
            context,
        )

    email = EmailMultiAlternatives(
        subject=subject,
        body=text_body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[recipient.user.email],
    )
    email.attach_alternative(html_body, "text/html")
    email.send()
    logger.info("Leave expiry reminder sent to profile %s", recipient.pk)
