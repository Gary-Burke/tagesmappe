# attendance/views.py
import logging

from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.views.generic import ListView, UpdateView
from django.views.decorators.http import require_POST
from django.db import transaction
from django.db.models import Prefetch

from django.contrib import messages
from django.utils import timezone
from django.utils.translation import gettext as _
from datetime import date, timedelta, datetime
from django.urls import reverse, reverse_lazy
from collections import defaultdict

from .services import get_employee_leave_year_summary, deadline
from .utils import (
    leave_days_in_period,
    get_week_ranges,
    minutes_to_display,
    existing_leave_check,
    date_validation,
    send_leave_request_email,
    send_leave_request_decision_email,
)
from .models import WorkingHours, Leave
from .forms import (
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


@team_admin_required
def owner_hours_dashboard(request):
    template = "attendance/owner_hours_dashboard.html"

    return render(request, template)


@login_required
def working_hours(request):
    """
    Displays user current work week and lets them save their working hours.
    Filter allows for navigation to prev/next weeks.
    Query only updates a row if at least time arrived is entered.
    If time departed is saved, then the entries can't be changed anymore.
    """
    template = 'attendance/working_hours.html'
    profile = request.user.userprofile
    today = date.today()
    this_monday = today - timedelta(days=today.weekday())

    # Determine which Monday to show.
    # The ?week= parameter carries an absolute date (YYYY-MM-DD) — not a
    # relative direction. This means each prev/next link knows exactly
    # which week to load, regardless of how many times the user has navigated.
    week_str = request.GET.get('week')
    if week_str:
        try:
            monday = datetime.strptime(week_str, '%Y-%m-%d').date()
            # Snap to Monday in case of a malformed or non-Monday date
            monday -= timedelta(days=monday.weekday())
        except ValueError:
            monday = today - timedelta(days=today.weekday())
    else:
        monday = today - timedelta(days=today.weekday())

    # If user works weekends then display 7 days else 5 days
    week_work_weekends = profile.get_work_weekends_on(monday)

    day_count = 7 if week_work_weekends else 5
    week_days = [monday + timedelta(days=i) for i in range(day_count)]
    end_of_week = week_days[-1]

    # Return existing instances matching selected week (date range)
    existing = WorkingHours.objects.filter(
        user_profile=profile,
        workday__in=week_days
    )

    # Fetch only leave records that overlap with the visible week
    # (avoids loading entire leave history as the app grows)
    status_list = [Leave.Status.COMPLETED, Leave.Status.APPROVED]
    leaves = Leave.objects.filter(
        user_profile__user=request.user,
        status__in=status_list,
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

    if request.method == "POST":
        invalid_days = []
        for day in week_days:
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

            if arrived:
                obj = WorkingHours.objects.filter(
                    user_profile=profile,
                    workday=day,
                ).first()

                if obj is None:
                    WorkingHours.objects.create(
                        user_profile=profile,
                        workday=day,
                        time_arrived=arrived,
                        time_departed=departed,
                        lunch_duration_minutes=lunch_value,
                        submitted=True if departed else False,
                    )

                elif not obj.submitted:
                    obj.time_arrived = arrived
                    obj.time_departed = departed
                    obj.lunch_duration_minutes = lunch_value

                    if departed:
                        obj.submitted = True

                    obj.save()

        if invalid_days:
            messages.error(
                request,
                _("Für folgende Tage wurden ungültige Werte übermittelt und "
                  "nicht gespeichert: %(days)s") % {
                    "days": ", ".join(invalid_days)
                }
            )
        else:
            messages.success(request, _("Ihre Arbeitszeit wurde gespeichert."))

        # Return to the same week after saving, not the dashboard
        return redirect(
            f"{reverse('working_hours')}?week={monday.strftime('%Y-%m-%d')}"
        )

    context = {
        'week': week,
        'profile': profile,
        'today': today,
        'this_monday': this_monday,
        'monday': monday,
        'end_of_week': end_of_week,
        'prev_week': (monday - timedelta(days=7)).strftime('%Y-%m-%d'),
        'next_week': (monday + timedelta(days=7)).strftime('%Y-%m-%d'),
        'total_hours': total_hours,
        'total_minutes': total_minutes,
        'leave_total': leave_total,
        'public_holidays_total': public_holidays_total,
    }
    return render(request, template, context)


@team_admin_required
def team_hours_overview(request):
    template = "attendance/team_hours_overview.html"
    num_weeks = 8
    today = date.today()
    current_monday = today - timedelta(days=today.weekday())

    # --- Parse anchor from GET param ---
    anchor_str = request.GET.get('anchor')
    if anchor_str:
        try:
            anchor = date.fromisoformat(anchor_str)
            # normalise to Monday
            anchor = anchor - timedelta(days=anchor.weekday())
        except ValueError:
            anchor = current_monday
    else:
        anchor = current_monday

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


class LeaveList(LoginRequiredMixin, ListView):
    """
    List View to display leave history of current user.
    Filter available in template for user to use.
    Displays current period leave summary.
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

        # Defaults: current calendar year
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
        employee = UserProfile.objects.get(user=self.request.user)
        year = date.today().year
        year_start = date(year, 1, 1)
        year_end = date(year, 12, 31)

        carryover_deadline = deadline(self.request.user.userprofile, year)

        # Separate queryset for the summary — not affected by the list filters
        this_year_leaves = Leave.objects.filter(
            user_profile=employee,
            status__in=[Leave.Status.APPROVED, Leave.Status.COMPLETED],
            date_start__lte=year_end,
            date_end__gte=year_start,
        )

        context["carryover_deadline"] = carryover_deadline
        context["year"] = year
        context["annual_leave_taken"] = 0
        context["special_leave_taken"] = 0
        context["sick_leave_taken"] = 0
        context["leave_year_summary"] = get_employee_leave_year_summary(
            employee, year)

        for leave in this_year_leaves:
            days = leave_days_in_period(employee, leave, year_start, year_end)
            if leave.category == Leave.Category.ANNUAL:
                context["annual_leave_taken"] += days
            elif leave.category == Leave.Category.SPECIAL:
                context["special_leave_taken"] += days
            elif leave.category == Leave.Category.SICK:
                context["sick_leave_taken"] += days

        # Guaranteed to be date objects and always match what was filtered.
        context['start_date'] = self.date_start
        context['end_date'] = self.date_end
        context['summary_form'] = self.summary_form

        # Preserve URL params and pass to template for pagination
        query_params = self.request.GET.copy()
        query_params.pop("limit", None)
        context["query_string"] = query_params.urlencode()
        return context


class EmployeeLeaveOverviewList(TeamAdminRequiredMixin, ListView):
    """
    Displays a list to the owner with an overview of all employee leave.
    Also calculates and siaplys the remaining days of leave per employee.
    Year navigation available in the template to the user.
    Model: attendance/Leave
    Model: profiles/UserProfile
    """
    template_name = "attendance/team_leave_overview.html"
    context_object_name = "employee_overview"

    def get_selected_year(self):
        this_year = date.today().year

        try:
            year_selected = int(self.request.GET.get("year", this_year))
            return year_selected
        except ValueError:
            return this_year

    def get_year_range(self):
        year = self.get_selected_year()
        return date(year, 1, 1), date(year, 12, 31)

    def get_queryset(self):
        year_start, year_end = self.get_year_range()

        leave_qs = Leave.objects.filter(
            user_profile__account=self.request.user.userprofile.account,
            category__in=[
                Leave.Category.ANNUAL,
                Leave.Category.SPECIAL,
                Leave.Category.SICK,
            ],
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
                )
            )
            .order_by("first_name", "last_name")
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        this_year = date.today().year
        year = self.get_selected_year()
        year_start, year_end = self.get_year_range()

        for employee in context["employee_overview"]:
            employee.annual_leave_taken = 0
            employee.special_leave_taken = 0
            employee.sick_leave_taken = 0
            employee.leave_year_summary = get_employee_leave_year_summary(
                employee, year, leaves_for_year=employee.selected_year_leaves)

            for leave in employee.selected_year_leaves:
                days = leave_days_in_period(
                    employee, leave, year_start, year_end)

                if leave.category == Leave.Category.ANNUAL:
                    employee.annual_leave_taken += days
                elif leave.category == Leave.Category.SPECIAL:
                    employee.special_leave_taken += days
                elif leave.category == Leave.Category.SICK:
                    employee.sick_leave_taken += days

        carryover_deadline = deadline(self.request.user.userprofile, year)

        context["carryover_deadline"] = carryover_deadline
        context["this_year"] = this_year
        context["year"] = year
        context["prev_year"] = year - 1
        context["next_year"] = year + 1
        context["max_year"] = this_year + 1

        return context


class TeamCalendar(TeamAdminRequiredMixin, ListView):
    """
    Displays a 14-day (this week + next week) calendar to the owner:
    one row per active employee, one column per day, each cell
    coloured according to any leave/holiday/weekend on that day.
    Uses the same Bootstrap contextual classes as working_hours.html's
    row colouring (table-primary/warning/success/secondary), applied
    per cell instead of per row.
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

        week_str = self.request.GET.get('week')
        if week_str:
            try:
                monday = datetime.strptime(week_str, '%Y-%m-%d').date()
                monday -= timedelta(days=monday.weekday())
            except ValueError:
                monday = self.this_monday
        else:
            monday = self.this_monday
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
                    if leave.category == Leave.Category.SICK:
                        css_class = "sick-class"
                        label = _("K")
                    else:
                        css_class = "leave-class"
                        label = _("U")
                    if leave.leave_type == Leave.LeaveType.HALF_DAY:
                        css_class = "leave-half-class"
                        label = _("H")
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
            still_pending = Leave.objects.select_for_update().filter(
                pk=self.object.pk, status=Leave.Status.PENDING,
            ).exists()
            if not still_pending:
                messages.warning(
                    self.request,
                    _("Dieser Antrag wurde bereits bearbeitet."))
                return redirect(self.success_url)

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

    if leave.status not in [Leave.Status.PENDING, Leave.Status.APPROVED]:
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

    if leave.status not in [
            Leave.Status.PENDING,
            Leave.Status.APPROVED,
    ]:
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
    profile = get_object_or_404(UserProfile, pk=pk)

    if profile.account != request.user.userprofile.account:
        return redirect("dashboard")

    today = date.today()
    this_monday = today - timedelta(days=today.weekday())

    # Determine which Monday to show.
    # The ?week= parameter carries an absolute date (YYYY-MM-DD) — not a
    # relative direction. This means each prev/next link knows exactly
    # which week to load, regardless of how many times the user has navigated.
    week_str = request.GET.get('week')
    if week_str:
        try:
            monday = datetime.strptime(week_str, '%Y-%m-%d').date()
            # Snap to Monday in case of a malformed or non-Monday date
            monday -= timedelta(days=monday.weekday())
        except ValueError:
            monday = today - timedelta(days=today.weekday())
    else:
        monday = today - timedelta(days=today.weekday())

    # If user works weekends then display 7 days else 5 days
    week_work_weekends = profile.get_work_weekends_on(monday)

    day_count = 7 if week_work_weekends else 5
    week_days = [monday + timedelta(days=i) for i in range(day_count)]
    end_of_week = week_days[-1]

    # Return existing instances matching selected week (date range)
    existing = WorkingHours.objects.filter(
        user_profile=profile,
        workday__in=week_days
    )

    # Fetch only leave records that overlap with the visible week
    # (avoids loading entire leave history as the app grows)
    status_list = [Leave.Status.COMPLETED, Leave.Status.APPROVED]
    leaves = Leave.objects.filter(
        user_profile=profile,
        status__in=status_list,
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

    context = {
        'week': week,
        'profile': profile,
        'today': today,
        'this_monday': this_monday,
        'monday': monday,
        'end_of_week': end_of_week,
        'prev_week': (monday - timedelta(days=7)).strftime('%Y-%m-%d'),
        'next_week': (monday + timedelta(days=7)).strftime('%Y-%m-%d'),
        'total_hours': total_hours,
        'total_minutes': total_minutes,
        'leave_total': leave_total,
        'public_holidays_total': public_holidays_total,
    }

    return render(request, template, context)
