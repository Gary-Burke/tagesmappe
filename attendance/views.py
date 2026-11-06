# attendance/views.py
import logging

from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.views.generic import ListView, TemplateView, UpdateView
from django.views.decorators.http import require_POST
from django.db import transaction
from django.db.models import Prefetch

from django.contrib import messages
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext as _, ngettext
from datetime import date, timedelta, datetime, time
from django.urls import reverse, reverse_lazy
from collections import defaultdict

from .services import (
    get_employee_leave_year_summary,
    current_notice_deadline,
    deadline,
    deadline_passed,
    expiry_notice_profiles,
    expiry_notice_rows,
    is_carryover_deadline,
    notice_deadlines,
    notice_period_start,
    overlapping_shift_days,
    record_expiry_notices,
    unconfirmed_expiry_notice_profiles,
    week_days_for,
    withdraw_expiry_notice,
    working_week_summary,
    year_end_deadline,
)
from .utils import (
    get_week_ranges,
    minutes_to_display,
    existing_leave_check,
    date_validation,
    parse_monday,
    send_leave_request_email,
    send_leave_request_decision_email,
)
from .models import WorkingHours, Leave, LeaveExpiryNotice
from .forms import (
    LeaveExpiryNoticeForm,
    LeaveRequestForm,
    LeaveSummaryForm,
    EmployeeLeaveRequestUpdateForm
)

from profiles.models import UserProfile
from business.utils import TeamAdminRequiredMixin, team_admin_required

logger = logging.getLogger(__name__)

MAX_LUNCH_MINUTES = 240  # 4 hours


def _parse_time_field(value):
    """
    Validates a HH:MM time string from the flatpickr or native time input.
    Returns HH:MM if valid, or None if missing/malformed. HH:MM:SS is also
    accepted (a native <input type="time"> may send seconds); the seconds
    are dropped.
    """
    if not value:
        return None
    for fmt in ('%H:%M', '%H:%M:%S'):
        try:
            return datetime.strptime(value, fmt).strftime('%H:%M')
        except ValueError:
            continue
    return None


def _parse_lunch_minutes(value):
    """
    Validates the lunch duration POST value.
    Returns None if not submitted, the int if it's a sane non-negative
    number of minutes, or False if present but invalid (so the caller
    can tell "not provided" apart from "bad input").
    """
    if not value:
        return None
    try:
        minutes = int(value)
    except (TypeError, ValueError):
        return False
    if minutes < 0 or minutes > MAX_LUNCH_MINUTES:
        return False
    return minutes


# Leave colour schema in attendance.css, one colour per leave category.
# Used by the working hours tables and TeamCalendar.
LEAVE_CSS_CLASSES = {
    Leave.Category.ANNUAL: "leave-class",
    Leave.Category.SICK: "sick-class",
    Leave.Category.CHILD: "child-class",
    Leave.Category.PARENTAL: "parental-class",
    Leave.Category.SPECIAL: "special-class",
}


def _week_day_css_class(day):
    """
    The row colour of a day of working_week_summary's week, for the
    working hours tables. Order matters: a public holiday overrides
    leave, the same as in TeamCalendar. A half day has the same colour
    as a full day.
    """
    if day['public_holidays']:
        return "public-holiday-class"
    if day['leave']:
        return LEAVE_CSS_CLASSES[day['leave'].category]
    if day['is_weekend']:
        return "weekend-class"
    return ""


@team_admin_required
def owner_hours_dashboard(request):
    template = "attendance/owner_hours_dashboard.html"

    return render(request, template)


@login_required
def working_hours(request):
    """
    Displays user current work week and lets them save their working hours.
    Filter allows for navigation to prev/next weeks.
    Query only updates a row if at least time arrived is entered; clearing
    the time arrived deletes the row.
    A day can be changed until it is locked: its month is over and start
    and end are recorded (WorkingHours.is_locked).
    A shift must not start before the nightshift of the day before has
    ended (overlapping_shift_days).
    """
    template = 'attendance/working_hours.html'
    profile = request.user.userprofile
    today = date.today()
    this_monday = today - timedelta(days=today.weekday())

    # Determine which Monday to show.
    # The ?week= parameter carries an absolute date (YYYY-MM-DD) — not a
    # relative direction. This means each prev/next link knows exactly
    # which week to load, regardless of how many times the user has navigated.
    monday = parse_monday(request.GET.get('week'), this_monday)

    if request.method == "POST":
        invalid_days = []
        # The days to save, checked together for overlapping nightshifts
        # before any of them is saved: {day: unsaved WorkingHours, or
        # None to delete the day}
        shifts = {}
        for day in week_days_for(profile, monday):
            date_str = day.strftime('%Y-%m-%d')
            arrived_raw = request.POST.get(f'arrived_{date_str}') or None
            departed_raw = request.POST.get(f'departed_{date_str}') or None
            lunch_raw = request.POST.get(f'lunch_{date_str}') or None

            arrived = _parse_time_field(arrived_raw)
            departed = _parse_time_field(departed_raw)
            lunch_value = _parse_lunch_minutes(lunch_raw)

            # Skip the whole day if anything submitted for it fails
            # validation, rather than saving a partial/garbage record.
            if ((arrived_raw and not arrived)
                    or (departed_raw and not departed)
                    or lunch_value is False):
                invalid_days.append(date_str)
                continue

            if not arrived:
                # Clearing the start time deletes the day while it is open.
                # Only if the field was sent (a locked day's inputs are
                # disabled and not sent) and the page showed an entry for
                # the day (had_entry_): a form left open on another device
                # must not delete a day saved there in the meantime.
                if (f'arrived_{date_str}' in request.POST
                        and request.POST.get(f'had_entry_{date_str}')):
                    shifts[day] = None
                continue

            shift = WorkingHours(
                user_profile=profile,
                workday=day,
                time_arrived=time.fromisoformat(arrived),
                time_departed=(
                    time.fromisoformat(departed) if departed else None),
                lunch_duration_minutes=lunch_value,
            )

            # The lunch break must be shorter than the shift, otherwise
            # a zero or negative working time would be saved.
            if departed and shift.total_minutes() <= 0:
                invalid_days.append(date_str)
                continue

            shifts[day] = shift

        overlapping_days = overlapping_shift_days(profile, shifts)

        for day, shift in shifts.items():
            if day in overlapping_days:
                continue

            if shift is None:
                record = WorkingHours.objects.filter(
                    user_profile=profile, workday=day).first()
                if record and not record.locked:
                    record.delete()
                continue

            # get_or_create instead of a lookup followed by create():
            # a double-clicked "Speichern" sends two requests at once,
            # and the second create() would break the one-record-
            # per-day rule (unique_together) and crash with a 500.
            obj, created = WorkingHours.objects.get_or_create(
                user_profile=profile,
                workday=day,
                defaults={
                    'time_arrived': shift.time_arrived,
                    'time_departed': shift.time_departed,
                    'lunch_duration_minutes': shift.lunch_duration_minutes,
                },
            )

            if not created and not obj.locked:
                obj.time_arrived = shift.time_arrived
                obj.time_departed = shift.time_departed
                obj.lunch_duration_minutes = shift.lunch_duration_minutes
                obj.save()

        if invalid_days:
            messages.error(
                request,
                _("Für folgende Tage wurden ungültige Werte übermittelt und "
                  "nicht gespeichert: %(days)s") % {
                    "days": ", ".join(invalid_days)
                }
            )
        if overlapping_days:
            messages.error(
                request,
                _("Folgende Tage wurden nicht gespeichert, weil sich eine "
                  "Nachtschicht mit der Schicht des nächsten Tages "
                  "überschneidet. Die nächste Schicht darf frühestens zum "
                  "Ende der Nachtschicht beginnen: %(days)s") % {
                    "days": ", ".join(
                        day.strftime('%Y-%m-%d') for day in overlapping_days)
                }
            )
        if not invalid_days and not overlapping_days:
            messages.success(request, _("Ihre Arbeitszeit wurde gespeichert."))

        # Return to the same week after saving, not the dashboard
        return redirect(
            f"{reverse('working_hours')}?week={monday.strftime('%Y-%m-%d')}"
        )

    week_summary = working_week_summary(profile, monday)
    for day in week_summary['week']:
        day['css_class'] = _week_day_css_class(day)

    context = {
        'profile': profile,
        'today': today,
        'this_monday': this_monday,
        'monday': monday,
        'prev_week': (monday - timedelta(days=7)).strftime('%Y-%m-%d'),
        'next_week': (monday + timedelta(days=7)).strftime('%Y-%m-%d'),
        **week_summary,
    }
    return render(request, template, context)


@team_admin_required
def team_hours_overview(request):
    template = "attendance/team_hours_overview.html"
    num_weeks = 8
    today = date.today()
    current_monday = today - timedelta(days=today.weekday())

    # --- Parse anchor from GET param (normalised to Monday) ---
    anchor = parse_monday(request.GET.get('anchor'), current_monday)

    # Guard: never allow navigation beyond the current week
    if anchor > current_monday:
        anchor = current_monday

    # weeks[0] = anchor week (newest), weeks[-1] = oldest
    weeks = get_week_ranges(anchor, num_weeks)

    # Reversed for display: oldest first, current/newest week last
    display_weeks = list(reversed(weeks))

    # Navigation anchors
    prev_anchor = anchor - timedelta(weeks=num_weeks)
    next_anchor = min(anchor + timedelta(weeks=num_weeks), current_monday)

    earliest_start = display_weeks[0]['start']   # oldest Monday
    latest_end = display_weeks[-1]['end']         # newest Sunday

    # --- 1. Single DB query for all relevant records ---
    records = (
        WorkingHours.objects
        .filter(
            user_profile__account=request.user.userprofile.account,
            workday__range=(earliest_start, latest_end),
            time_departed__isnull=False,
        )
        .select_related('user_profile__user')
    )

    # --- Leave Records ---
    status_list = [Leave.Status.COMPLETED, Leave.Status.APPROVED]
    leave_records = (
        Leave.objects
        .filter(
            user_profile__account=request.user.userprofile.account,
            status__in=status_list,
            date_start__lte=latest_end,
            date_end__gte=earliest_start,
        )
        .select_related('user_profile__user')
    )

    # --- All profiles (moved up — needed by steps 3.5 and 3.6) ---
    all_profiles = (
        UserProfile.objects
        .filter(
            account=request.user.userprofile.account,
            is_active=True,  # Exclude removed employees
        )
        # business_details is read inside get_cached_holidays() below for
        # every profile — without this join that's 1-2 extra queries per
        # employee instead of one JOIN for all.
        .select_related('user', 'account__business_details')
        .order_by('user__last_name', 'user__first_name')
    )

    # One canonical profile instance per employee, reused for step 3.5
    # below instead of the separate `leave.user_profile` object each Leave
    # row would otherwise carry. Without this, an employee with several
    # leave records in the window gets a fresh, separately-fetched
    # UserProfile object per leave row — each paying its own subdivision
    # history + account/business_details lookup instead of sharing the
    # one already loaded here.
    profiles_by_id = {profile.pk: profile for profile in all_profiles}

    # --- 2. Build workday → week_start lookup ---
    workday_to_week_start = {}
    for week in display_weeks:
        current_day = week['start']
        while current_day <= week['end']:
            workday_to_week_start[current_day] = week['start']
            current_day += timedelta(days=1)

    # --- Holiday cache ---
    # Avoids calling get_holidays() repeatedly for the same
    # country/subdivision/year combination inside loops.
    # Key: (country_code, subdivision, year) → holidays object
    _holiday_cache = {}

    def get_cached_holidays(profile, day):
        subdivision = profile.get_subdivision_on(day)
        key = (profile.country_code, subdivision, day.year)
        if key not in _holiday_cache:
            _holiday_cache[key] = profile.get_holidays(
                day.year, subdivision=subdivision)
        return _holiday_cache[key]

    # --- 3. Aggregate minutes per user per week ---
    user_week_minutes = defaultdict(lambda: defaultdict(int))
    for record in records:
        week_start = workday_to_week_start.get(record.workday)
        if week_start:
            user_week_minutes[record.user_profile_id][week_start] += record.total_minutes()  # noqa

    # --- 3.5. Aggregate leave minutes per user per week ---
    HALF_DAY_MINUTES = 240   # 4 hours
    FULL_DAY_MINUTES = 480   # 8 hours

    user_week_leave_minutes = defaultdict(lambda: defaultdict(int))

    for leave in leave_records:
        # Reuse the same profile instance as all_profiles/step 3.6 rather
        # than leave.user_profile (a separate object per Leave row) — falls
        # back to leave.user_profile only for the edge case of a leave
        # belonging to a since-deactivated employee, who won't be in
        # profiles_by_id since all_profiles filters is_active=True.
        profile = profiles_by_id.get(
            leave.user_profile_id, leave.user_profile)

        day_cursor = max(leave.date_start, earliest_start)
        day_end = min(leave.date_end, latest_end)

        while day_cursor <= day_end:
            # Cache call —
            # same object returned if already fetched for this year
            year_holidays = get_cached_holidays(profile, day_cursor)

            if (not profile.get_work_weekends_on(day_cursor)
                    and day_cursor.weekday() >= 5):
                day_cursor += timedelta(days=1)
                continue

            if day_cursor in year_holidays:
                day_cursor += timedelta(days=1)
                continue  # skip public holidays (guard)

            week_start = workday_to_week_start.get(day_cursor)
            if week_start:
                leave_mins = (
                    HALF_DAY_MINUTES
                    if leave.leave_type == Leave.LeaveType.HALF_DAY
                    else FULL_DAY_MINUTES
                )
                user_week_leave_minutes[leave.user_profile_id][week_start] += leave_mins  # noqa

            day_cursor += timedelta(days=1)

    # --- 3.6. Aggregate public holiday minutes per user per week ---
    # Counts public holidays that fall on a working day for each employee.
    # Uses each employee's country/subdivision to determine their holidays.
    # Only counts past/present days up to today — no future holidays.
    user_week_holiday_minutes = defaultdict(lambda: defaultdict(int))

    for profile in all_profiles:
        day_cursor = earliest_start
        while day_cursor <= min(latest_end, today):
            if (not profile.get_work_weekends_on(day_cursor)
                    and day_cursor.weekday() >= 5):
                day_cursor += timedelta(days=1)
                continue

            year_holidays = get_cached_holidays(profile, day_cursor)
            if day_cursor in year_holidays:
                week_start = workday_to_week_start.get(day_cursor)
                if week_start:
                    user_week_holiday_minutes[profile.pk][week_start] += FULL_DAY_MINUTES  # noqa

            day_cursor += timedelta(days=1)

    # --- 4. Build rows for ALL employees ---
    week_starts = [w['start'] for w in display_weeks]
    employee_rows = []
    combined_rows = []
    holiday_rows = []

    for profile in all_profiles:
        weekly_totals = []
        weekly_combined_totals = []
        weekly_holiday_totals = []

        for week_start in week_starts:
            # Working hours
            mins = user_week_minutes[profile.pk].get(week_start, 0)
            weekly_totals.append({
                'value': minutes_to_display(mins),
                'this_week': week_start == current_monday,
                'week_start': week_start,
            })

            # Public holidays
            holiday_mins = user_week_holiday_minutes[profile.pk].get(
                week_start, 0)
            weekly_holiday_totals.append({
                'value': minutes_to_display(holiday_mins),
                'this_week': week_start == current_monday,
                'week_start': week_start,
            })

            # Combined: working hours + leave hours + public holidays
            leave_mins = user_week_leave_minutes[profile.pk].get(week_start, 0)
            combined_mins = mins + leave_mins + holiday_mins
            weekly_combined_totals.append({
                'value': minutes_to_display(combined_mins),
                'this_week': week_start == current_monday,
                'week_start': week_start,
            })

        if profile.first_name and profile.last_name:
            name = (profile.first_name + " " + profile.last_name).strip()
        else:
            name = profile.user.email

        employee_rows.append({
            'name': name,
            'weekly_totals': weekly_totals,
            'profile_pk': profile.id,
        })
        holiday_rows.append({
            'name': name,
            'weekly_holiday_totals': weekly_holiday_totals,
        })
        combined_rows.append({
            'name': name,
            'weekly_combined_totals': weekly_combined_totals,
            'profile_pk': profile.id,
        })

    context = {
        'display_weeks': display_weeks,
        'employee_rows': employee_rows,
        'holiday_rows': holiday_rows,
        'combined_rows': combined_rows,
        'anchor': anchor,
        'prev_anchor': prev_anchor,
        'next_anchor': next_anchor,
        'range_start': earliest_start,
        'range_end': latest_end,
        'current_monday': current_monday,
    }

    return render(request, template, context)


@login_required
def leave_request(request):
    """
    Lets user submit a leave request.
    Model: attendance/Leave
    Form: attendance/LeaveRequestForm
    """
    template = "attendance/leave_request.html"
    profile = request.user.userprofile

    if request.method == "POST":
        leave_request_form = LeaveRequestForm(request.POST)
        if leave_request_form.is_valid():
            date_start = leave_request_form.cleaned_data['date_start']
            date_end = leave_request_form.cleaned_data['date_end']

            if not date_validation(date_start, date_end):
                messages.warning(
                    request,
                    _("Das Enddatum muss nach dem Startdatum liegen")
                )
                # Re-render the form with the user's input intact
                return render(request, template, {
                    'leave_request_form': leave_request_form
                })

            if existing_leave_check(profile, date_start, date_end):
                messages.warning(
                    request,
                    _(
                        "Ihr Antrag überschneidet sich mit einem bestehenden "
                        "Urlaubsantrag. Bitte wählen Sie "
                        "einen anderen Zeitraum."
                    )
                )
                # Re-render the form with the user's input intact
                return render(request, template, {
                    'leave_request_form': leave_request_form
                })

            leave = leave_request_form.save(commit=False)
            leave.user_profile = profile
            leave.save()
            messages.success(request, _("Ihr Urlaubsantrag wurde abgesendet."))
            try:
                send_leave_request_email(profile.account, leave)
            except Exception as e:
                logger.error(
                    f"Failed to send leave request email from {profile.user.email}: {e}",  # noqa
                    exc_info=True,
                )
            return redirect('leave_summary')
    else:
        leave_request_form = LeaveRequestForm()

    context = {
        "leave_request_form": leave_request_form,
    }
    return render(request, template, context)


class YearNavigationMixin:
    """
    ?year= picks the year a page shows, from 1 up to next year; anything
    else shows the current year. get_year_navigation_context() holds what
    attendance/_year_navigation.html needs.
    """

    def get_max_year(self):
        # Same limit as the "next year" arrow in the template
        return date.today().year + 1

    def get_selected_year(self):
        this_year = date.today().year

        try:
            year_selected = int(self.request.GET.get("year", this_year))
        except ValueError:
            return this_year

        # date() only accepts years 1-9999, and the leave-year summary
        # creates a row per employee for every year up to the selected
        # one, so ?year=9999 would write thousands of rows.
        if not 1 <= year_selected <= self.get_max_year():
            return this_year
        return year_selected

    def get_year_range(self):
        year = self.get_selected_year()
        return date(year, 1, 1), date(year, 12, 31)

    def get_year_navigation_context(self):
        year = self.get_selected_year()
        return {
            "year": year,
            "this_year": date.today().year,
            "prev_year": year - 1,
            "next_year": year + 1,
            "max_year": self.get_max_year(),
        }


class LeaveYearSummaryMixin(YearNavigationMixin):
    """
    The summary table of the leave summary page: the user's leave year
    chosen with the year navigation below it (?year=), and the note on
    the expiry of carried-over leave. Rendered with the page (LeaveList)
    and on its own (LeaveYearSummaryPartial), so the year can change
    without reloading the page.
    """

    def get_leave_year_summary_context(self):
        profile = UserProfile.objects.get(user=self.request.user)
        year = self.get_selected_year()

        context = self.get_year_navigation_context()
        context["carryover_deadline"] = deadline(profile, year)
        context["year_end_deadline"] = year_end_deadline(year)
        # The summary is not affected by the list filters
        context["leave_year_summary"] = get_employee_leave_year_summary(
            profile, year)

        # The year links keep the list's filters and length as they are
        year_params = self.request.GET.copy()
        year_params.pop("year", None)
        context["year_nav_query"] = year_params.urlencode()
        return context


class LeaveList(LoginRequiredMixin, LeaveYearSummaryMixin, ListView):
    """
    List View to display leave history of current user.
    Filter available in template for user to use; without date filters
    the list shows the current year.
    Below it, the leave summary table of the year chosen with its year
    navigation (?year=, default: current year). The year only changes
    that table, not the list.
    Model: attendance/Leave
    """
    template_name = "attendance/leave_summary.html"
    context_object_name = "leave_list"
    paginate_by = 10
    max_paginate_by = 1000

    def get_paginate_by(self, queryset):
        """
        The page size comes from the "Mehr anzeigen" link (?limit=).
        Treat it as untrusted input: anything that isn't a positive
        number falls back to the default, and very large values are
        capped.
        """
        try:
            limit = int(self.request.GET.get("limit", self.paginate_by))
        except ValueError:
            return self.paginate_by
        if limit < 1:
            return self.paginate_by
        return min(limit, self.max_paginate_by)

    def get(self, request, *args, **kwargs):
        today = date.today()

        # Changes leave status from approved to completed
        # if the leave end date is in the past
        Leave.objects.filter(
            user_profile__user=self.request.user,
            status=Leave.Status.APPROVED,
            date_end__lt=today
        ).update(status=Leave.Status.COMPLETED)

        return super().get(request, *args, **kwargs)

    def get_queryset(self):
        qs = Leave.objects.filter(user_profile__user=self.request.user)

        # Defaults: current calendar year. The year navigation only
        # changes the summary table, not the list.
        self.date_start = date(date.today().year, 1, 1)
        self.date_end = date(date.today().year, 12, 31)

        # Filter used by user
        self.summary_form = LeaveSummaryForm(self.request.GET or None)

        if self.summary_form.is_valid():
            category = self.summary_form.cleaned_data.get("category")
            if category:
                qs = qs.filter(category=category)

            leave_type = self.summary_form.cleaned_data.get("leave_type")
            if leave_type:
                qs = qs.filter(leave_type=leave_type)

            status = self.summary_form.cleaned_data.get("status")
            if status:
                qs = qs.filter(status=status)

            # Override defaults only if the user supplied a valid date.
            # This keeps self.date_start / self.date_end in sync with
            # whatever was actually used to filter the queryset.
            form_start = self.summary_form.cleaned_data.get("date_start")
            form_end = self.summary_form.cleaned_data.get("date_end")

            if form_start:
                self.date_start = form_start
            if form_end:
                self.date_end = form_end

        # Applied once, using the final resolved dates — no double filter.
        qs = qs.filter(
            date_start__lte=self.date_end,
            date_end__gte=self.date_start,
        )

        return qs.order_by("-date_start")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(self.get_leave_year_summary_context())

        # Guaranteed to be date objects and always match what was filtered.
        context['start_date'] = self.date_start
        context['end_date'] = self.date_end
        context['summary_form'] = self.summary_form

        # Preserve URL params and pass to template for pagination
        query_params = self.request.GET.copy()
        query_params.pop("limit", None)
        context["query_string"] = query_params.urlencode()
        return context


class LeaveYearSummaryPartial(LoginRequiredMixin, LeaveYearSummaryMixin,
                              TemplateView):
    """
    Only the summary table of the leave summary page, for another year.
    leave_summary.js loads it when a year link is clicked and swaps it
    in, so the page neither reloads nor jumps to the top.
    """
    template_name = "attendance/_leave_year_summary.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(self.get_leave_year_summary_context())
        return context


class EmployeeLeaveOverviewList(TeamAdminRequiredMixin, YearNavigationMixin,
                                ListView):
    """
    Displays a list to the owner with an overview of all employee leave.
    Also calculates and siaplys the remaining days of leave per employee.
    Year navigation available in the template to the user.
    Model: attendance/Leave
    Model: profiles/UserProfile
    """
    template_name = "attendance/team_leave_overview.html"
    context_object_name = "employee_overview"

    def get_queryset(self):
        year_start, year_end = self.get_year_range()

        leave_qs = Leave.objects.filter(
            user_profile__account=self.request.user.userprofile.account,
            category=Leave.Category.ANNUAL,
            status__in=[
                Leave.Status.APPROVED,
                Leave.Status.COMPLETED,
            ],
            date_start__lte=year_end,
            date_end__gte=year_start,
        )

        return (
            UserProfile.objects
            .filter(
                account=self.request.user.userprofile.account,
                is_active=True,  # Exclude removed employees
            )
            # get_context_data below calls deadline(), which reads
            # employee.account.business_details — without this join that's
            # 1-2 extra queries per employee instead of one JOIN for all.
            .select_related("account__business_details")
            .prefetch_related(
                Prefetch(
                    "leaves",
                    queryset=leave_qs,
                    to_attr="selected_year_leaves",
                ),
                # Read by the leave-year calculation (leave_expires)
                # and shown per employee
                Prefetch(
                    "leave_expiry_notices",
                    queryset=LeaveExpiryNotice.objects.active(),
                    to_attr="active_expiry_notices",
                ),
            )
            .order_by("first_name", "last_name")
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        year = self.get_selected_year()

        for employee in context["employee_overview"]:
            employee.leave_year_summary = get_employee_leave_year_summary(
                employee, year, leaves_for_year=employee.selected_year_leaves)

        carryover_deadline = deadline(self.request.user.userprofile, year)

        context.update(self.get_year_navigation_context())
        context["carryover_deadline"] = carryover_deadline
        context["year_end_deadline"] = year_end_deadline(year)

        return context


@team_admin_required
def leave_expiry_notices(request):
    """
    The owner or an admin confirms which employees were warned that their
    leave expires. Only the current period can be confirmed:
    - Q1 (January-March): carried-over leave expires after 31 March
    - Q2-Q4 (April-December): the leave left expires on 31 December
    Once a deadline has passed, its notices can no longer be changed
    (services.deadline_passed). Tagesmappe only lets leave expire for
    confirmed employees (services.leave_expires).
    Next to it, a breakdown of the notices of the last and this year.
    Model: attendance/LeaveExpiryNotice
    """
    profile = request.user.userprofile
    today = timezone.localdate()
    notice_deadline = current_notice_deadline(today)
    form_kwargs = {
        "employees": unconfirmed_expiry_notice_profiles(
            profile, notice_deadline),
        "notice_deadline": notice_deadline,
        "today": today,
    }

    if request.method == "POST":
        form = LeaveExpiryNoticeForm(request.POST, **form_kwargs)
        if form.is_valid():
            saved = record_expiry_notices(
                profile,
                form.cleaned_data["employees"],
                notice_deadline,
                form.cleaned_data["informed_on"],
            )
            if saved:
                messages.success(request, ngettext(
                    "Hinweis für %(count)d Mitarbeiter bestätigt.",
                    "Hinweis für %(count)d Mitarbeiter bestätigt.",
                    saved,
                ) % {"count": saved})
            else:
                messages.info(request, _(
                    "Die ausgewählten Mitarbeiter waren bereits "
                    "bestätigt."))
            return redirect("leave_expiry_notices")
    else:
        form = LeaveExpiryNoticeForm(**form_kwargs)

    breakdown_years = [today.year - 1, today.year]
    rows = expiry_notice_rows(
        profile, notice_deadline, as_of=today,
        breakdown_deadlines=[
            breakdown_deadline for year in breakdown_years
            for breakdown_deadline in notice_deadlines(year)
        ],
    )
    context = {
        "form": form,
        "rows": rows,
        "has_unconfirmed": any(row.notice is None for row in rows),
        "selected_employees": request.POST.getlist("employees"),
        "notice_deadline": notice_deadline,
        "notice_period_start": notice_period_start(notice_deadline),
        "is_carryover_period": is_carryover_deadline(notice_deadline),
        "breakdown_years": breakdown_years,
        "year": notice_deadline.year,
    }
    return render(request, "attendance/leave_expiry_notices.html", context)


@team_admin_required
@require_POST
def leave_expiry_notice_withdraw(request, pk):
    """
    Withdraws a confirmation, e.g. one saved by mistake. Only for
    employees the user may confirm for (services.expiry_notice_profiles)
    and only until the deadline has passed (services.deadline_passed).
    Model: attendance/LeaveExpiryNotice
    """
    profile = request.user.userprofile
    notice = get_object_or_404(
        LeaveExpiryNotice.objects.active().select_related("user_profile"),
        pk=pk,
        user_profile__in=expiry_notice_profiles(profile),
    )
    if deadline_passed(notice.deadline, timezone.localdate()):
        messages.error(request, _(
            "Der Verfall am %(deadline)s ist vorbei. Der Status kann nicht "
            "mehr geändert werden.") % {
            "deadline": date_format(notice.deadline, "d.m.Y")})
        return redirect("leave_expiry_notices")
    withdraw_expiry_notice(notice, profile)
    messages.success(request, _(
        "Die Bestätigung für %(name)s wurde zurückgenommen.") % {
        "name": f"{notice.user_profile.first_name} "
                f"{notice.user_profile.last_name}"})
    return redirect("leave_expiry_notices")


class TeamCalendar(TeamAdminRequiredMixin, ListView):
    """
    Displays a 14-day (this week + next week) calendar to the owner:
    one row per active employee, one column per day, each cell
    coloured according to any leave/holiday/weekend on that day.
    Uses the same leave colour classes as the working hours tables
    (LEAVE_CSS_CLASSES), applied per cell instead of per row.
    Navigation mirrors working_hours(): the `week` GET param carries
    an absolute Monday date, moved back/forward by 7 days per click.
    Model: profiles/UserProfile
    Model: attendance/Leave
    """
    template_name = "attendance/team_calendar.html"
    context_object_name = "employee_rows"

    def get_queryset(self):
        today = date.today()
        self.today = today
        self.this_monday = today - timedelta(days=today.weekday())

        monday = parse_monday(self.request.GET.get('week'), self.this_monday)
        self.monday = monday

        # 14 days: this week (Mon–Sun) + next week (Mon–Sun)
        self.days = [monday + timedelta(days=i) for i in range(14)]
        self.end_date = self.days[-1]

        account = self.request.user.userprofile.account

        profiles = UserProfile.objects.filter(
            account=account,
            is_active=True,
        ).select_related(
            'user', 'account__business_details'
        ).order_by('first_name', 'last_name')

        status_list = [Leave.Status.COMPLETED, Leave.Status.APPROVED]
        leaves = Leave.objects.filter(
            user_profile__account=account,
            status__in=status_list,
            date_start__lte=self.end_date,
            date_end__gte=self.monday,
        ).select_related('user_profile')

        # {profile_id: {date: leave}} — clipped to the visible window
        leave_days_by_profile = defaultdict(dict)
        for leave in leaves:
            start = max(leave.date_start, self.monday)
            end = min(leave.date_end, self.end_date)
            current = start
            while current <= end:
                leave_days_by_profile[leave.user_profile_id][current] = leave
                current += timedelta(days=1)

        # Holiday cache shared across employees, keyed by
        # (country, subdivision, year) — same pattern as
        # team_hours_overview's get_cached_holidays().
        holiday_cache = {}

        def get_cached_holidays(profile, day):
            subdivision = profile.get_subdivision_on(day)
            key = (profile.country_code, subdivision, day.year)
            if key not in holiday_cache:
                holiday_cache[key] = profile.get_holidays(
                    day.year, subdivision=subdivision)
            return holiday_cache[key]

        # Label per leave category: (full day, half day). Here and not
        # next to LEAVE_CSS_CLASSES, so they are translated into the
        # language of the request.
        leave_labels = {
            Leave.Category.ANNUAL: (_("U"), _("U½")),
            Leave.Category.SICK: (_("K"), _("K½")),
            Leave.Category.CHILD: (_("C"), _("C½")),
            Leave.Category.PARENTAL: (_("E"), _("E½")),
            Leave.Category.SPECIAL: (_("S"), _("S½")),
        }

        rows = []
        for profile in profiles:
            profile_leaves = leave_days_by_profile.get(profile.pk, {})
            day_cells = []

            for i, day in enumerate(self.days):
                leave = profile_leaves.get(day)
                is_weekend = day.weekday() >= 5
                is_non_working = (
                    is_weekend and not profile.get_work_weekends_on(day)
                )
                is_holiday = day in get_cached_holidays(profile, day)

                css_class = ""
                label = ""
                title = ""

                # Order matters: a public holiday overrides leave
                # display, consistent with leave_days_in_period()
                # excluding holiday days from leave day counts.
                if is_holiday:
                    css_class = "public-holiday-class"
                    label = _("F")
                    title = str(_("Feiertag"))
                elif leave:
                    # A half day has the colour of a full day, only the
                    # label differs
                    css_class = LEAVE_CSS_CLASSES[leave.category]
                    full_day_label, half_day_label = (
                        leave_labels[leave.category])
                    if leave.leave_type == Leave.LeaveType.HALF_DAY:
                        label = half_day_label
                    else:
                        label = full_day_label
                    title = (
                        f"{leave.get_category_display()}: "
                        f"{leave.get_leave_type_display()}"
                    )
                elif is_non_working:
                    css_class = "weekend-class"
                    label = _("W")

                day_cells.append({
                    'date': day,
                    'css_class': css_class,
                    'label': label,
                    'title': title,
                    'new_week': i == 7,
                })

            if profile.first_name and profile.last_name:
                name = (profile.first_name + " " + profile.last_name).strip()
            else:
                name = profile.user.email

            rows.append({
                'name': name,
                'profile_pk': profile.pk,
                'days': day_cells,
            })

        return rows

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['header_days'] = [
            {
                'date': day,
                'new_week': i == 7,
                'is_today': day == self.today,
            }
            for i, day in enumerate(self.days)
        ]
        context['monday'] = self.monday
        context['end_date'] = self.end_date
        context['this_monday'] = self.this_monday
        context['prev_week'] = (
            self.monday - timedelta(days=7)).strftime('%Y-%m-%d')
        context['next_week'] = (
            self.monday + timedelta(days=7)).strftime('%Y-%m-%d')
        return context


class LeaveRequestsList(TeamAdminRequiredMixin, ListView):
    """
    Displays the pending leave requests the owner or admin may decide on
    (an admin not their own or the owner's).
    model: attendance/Leave
    """
    template_name = "attendance/team_leave_requests.html"
    context_object_name = "leave_requests"
    model = Leave

    def get_queryset(self):
        return Leave.objects.decidable_by(
            self.request.user.userprofile,
        ).filter(status=Leave.Status.PENDING).order_by("date_start")


class EmployeeLeaveRequestUpdate(TeamAdminRequiredMixin, UpdateView):
    """
    Lets the owner or an admin approve or deny a pending leave request.
    Requests they may not decide on (see Leave.objects.decidable_by)
    return 404.
    Form: attendance/EmployeeLeaveRequestUpdateForm
    Model: attendance/Leave
    """
    model = Leave
    form_class = EmployeeLeaveRequestUpdateForm
    template_name = "attendance/employee_leave_request.html"
    success_url = reverse_lazy("team_leave_requests")

    def get_queryset(self):
        return Leave.objects.decidable_by(
            self.request.user.userprofile,
        ).filter(status=Leave.Status.PENDING)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["leave_request_form"] = context["form"]
        context["userprofile"] = self.object.user_profile
        return context

    def form_valid(self, form):
        with transaction.atomic():
            # The owner and the admins can decide: lock the request
            # and make sure nobody else decided on it since this page was
            # loaded, otherwise the later decision would overwrite it.
            locked_leave = Leave.objects.select_for_update().filter(
                pk=self.object.pk, status=Leave.Status.PENDING,
            ).first()
            if locked_leave is None:
                messages.warning(
                    self.request,
                    _("Dieser Antrag wurde bereits bearbeitet."))
                return redirect(self.success_url)

            # The employee may have edited the request (dates, category,
            # type) after this page was loaded. Show it again instead of
            # deciding on something the approver hasn't seen.
            if form.cleaned_data["snapshot"] != locked_leave.snapshot():
                messages.warning(
                    self.request,
                    _("Der Antrag wurde inzwischen geändert. "
                      "Bitte prüfen Sie ihn erneut."))
                return redirect("employee_leave_request", pk=self.object.pk)

            form.instance.approved_by = self.request.user.userprofile
            form.instance.approved_at = timezone.now()
            response = super().form_valid(form)

        messages.success(self.request, _("Der Antrag wurde aktualisiert."))

        try:
            send_leave_request_decision_email(
                self.object.user_profile.account, self.object
            )
        except Exception as e:
            logger.error(
                f"Failed to send leave request decision to {self.object.user_profile.user.email}: {e}",  # noqa
                exc_info=True,
            )
        return response


@login_required
def leave_dashboard(request):
    template = 'attendance/leave_dashboard.html'

    return render(request, template)


@login_required
@require_POST
def leave_withdraw(request, pk):
    """
    Allows user to withdraw leave that is pending/approved (NOT completed)
    Model: attendance/Leave
    """
    leave = get_object_or_404(
        Leave,
        pk=pk,
        user_profile__user=request.user  # ownership guard
    )

    # Not after approved leave has ended (see Leave.can_be_changed)
    if not leave.can_be_changed():
        messages.warning(
            request,
            _("Dieser Antrag kann nicht mehr abgesagt werden.")
        )
        return redirect("leave_summary")

    leave.status = Leave.Status.WITHDRAWN
    leave.save()
    messages.success(request, _("Ihr Antrag wurde abgesagt."))
    return redirect("leave_summary")


@login_required
def leave_edit(request, pk):
    """
    Allows user to edit leave that is pending/approved (NOT completed).
    Once approved will change to pending after edit.
    Model: attendance/Leave
    Form: attendance/LeaveRequestForm
    """
    template = "attendance/leave_request.html"
    profile = request.user.userprofile
    leave = get_object_or_404(
        Leave,
        pk=pk,
        user_profile__user=request.user
    )

    # Not after approved leave has ended (see Leave.can_be_changed)
    if not leave.can_be_changed():
        messages.warning(
            request,
            _("Dieser Antrag kann nicht mehr geändert werden.")
        )
        return redirect("leave_summary")

    if request.method == "POST":
        leave_request_form = LeaveRequestForm(request.POST, instance=leave)

        if leave_request_form.is_valid():
            date_start = leave_request_form.cleaned_data['date_start']
            date_end = leave_request_form.cleaned_data['date_end']

            if not date_validation(date_start, date_end):
                messages.warning(
                    request,
                    _("Das Enddatum muss nach dem Startdatum liegen")
                )
                # Re-render the form with the user's input intact
                return render(request, template, {
                    'leave_request_form': leave_request_form
                })

            if existing_leave_check(
                    profile, date_start, date_end, exclude_pk=leave.pk):
                messages.warning(
                    request,
                    _(
                        "Ihr Antrag überschneidet sich mit einem bestehenden "
                        "Urlaubsantrag. Bitte wählen Sie "
                        "einen anderen Zeitraum."
                    )
                )
                # Re-render the form with the user's input intact
                return render(request, template, {
                    'leave_request_form': leave_request_form
                })

            leave = leave_request_form.save(commit=False)
            leave.user_profile = profile
            leave.status = Leave.Status.PENDING
            # Back to pending: an earlier decision no longer applies
            leave.approved_by = None
            leave.approved_at = None
            leave.save()
            messages.success(request, _("Ihr Antrag wurde aktualisiert."))

            try:
                send_leave_request_email(profile.account, leave)
            except Exception as e:
                logger.error(
                    f"Failed to send leave request email from {profile.user.email}: {e}",  # noqa
                    exc_info=True,
                )

            return redirect("leave_summary")
    else:
        leave_request_form = LeaveRequestForm(instance=leave)

    context = {
        "leave_request_form": leave_request_form,
    }

    return render(request, template, context)


@team_admin_required
def working_hours_detail(request, pk):
    template = 'attendance/working_hours_detail.html'
    # 404 for an employee of another account, the same as for an unknown
    # ID, so a team admin can't find out which profile IDs exist.
    profile = get_object_or_404(
        UserProfile, pk=pk, account=request.user.userprofile.account)

    today = date.today()
    this_monday = today - timedelta(days=today.weekday())

    # Determine which Monday to show.
    # The ?week= parameter carries an absolute date (YYYY-MM-DD) — not a
    # relative direction. This means each prev/next link knows exactly
    # which week to load, regardless of how many times the user has navigated.
    monday = parse_monday(request.GET.get('week'), this_monday)

    week_summary = working_week_summary(profile, monday)
    for day in week_summary['week']:
        day['css_class'] = _week_day_css_class(day)

    context = {
        'profile': profile,
        'today': today,
        'this_monday': this_monday,
        'monday': monday,
        'prev_week': (monday - timedelta(days=7)).strftime('%Y-%m-%d'),
        'next_week': (monday + timedelta(days=7)).strftime('%Y-%m-%d'),
        **week_summary,
    }

    return render(request, template, context)
