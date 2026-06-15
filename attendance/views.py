# attendance/views.py
from django.shortcuts import render, redirect
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from .models import WorkingHours
from datetime import date, timedelta, datetime
from django.urls import reverse

from .forms import LeaveRequestForm


@login_required
def working_hours(request):
    template = 'attendance/working_hours.html'
    profile = request.user.userprofile
    today = date.today()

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

    week_days = [monday + timedelta(days=i) for i in range(7)]  # Mon–Sun

    existing = WorkingHours.objects.filter(
        user_profile=profile,
        workday__in=week_days
    )
    records = {record.workday: record for record in existing}

    week = []
    for day in week_days:
        week.append({
            'date': day,
            'record': records.get(day),
            'is_weekend': day.weekday() >= 5,
        })

    if request.method == "POST":
        for day in week_days:
            date_str = day.strftime('%Y-%m-%d')
            arrived = request.POST.get(f'arrived_{date_str}') or None
            departed = request.POST.get(f'departed_{date_str}') or None
            lunch = request.POST.get(f'lunch_{date_str}') or None

            if arrived:
                lunch_value = int(lunch) if lunch else None
                WorkingHours.objects.update_or_create(
                    user_profile=profile,
                    workday=day,
                    defaults={
                        'time_arrived': arrived,
                        'time_departed': departed,
                        'lunch_duration_minutes': lunch_value,
                    }
                )

        messages.success(request, "Ihre Arbeitszeit wurden gespeichert.")
        # Return to the same week after saving, not the dashboard
        return redirect(
            f"{reverse('working_hours')}?week={monday.strftime('%Y-%m-%d')}"
        )

    context = {
        'week': week,
        'profile': profile,
        'today': today,
        'monday': monday,
        'sunday': monday + timedelta(days=6),
        'prev_week': (monday - timedelta(days=7)).strftime('%Y-%m-%d'),
        'next_week': (monday + timedelta(days=7)).strftime('%Y-%m-%d'),
    }
    return render(request, template, context)


@login_required
def leave_request(request):
    template = "attendance/leave_request.html"
    profile = request.user.userprofile

    if request.method == "POST":
        leave_request_form = LeaveRequestForm(request.POST)
        if leave_request_form.is_valid():
            leave = leave_request_form.save(commit=False)
            leave.user_profile = profile
            leave.save()
            messages.success(request, "Ihr Urlaubsantrag wurde abgesendet.")
            return redirect('dashboard')

    else:
        leave_request_form = LeaveRequestForm()

    context = {
        "leave_request_form": leave_request_form,
    }
    return render(request, template, context)
