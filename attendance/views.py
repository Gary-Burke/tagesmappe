from django.shortcuts import render, redirect
from django.contrib.auth.decorators import login_required
from django.contrib import messages

from .models import WorkingHours

from datetime import date, timedelta


# Create your views here.


@login_required
def working_hours(request):
    template = 'attendance/working_hours.html'
    profile = request.user.userprofile

    # Get Monday of the current week
    today = date.today()
    monday = today - timedelta(days=today.weekday())
    week_days = [monday + timedelta(days=i) for i in range(7)]  # Mon-Sun

    # Fetch any existing records for this week
    existing = WorkingHours.objects.filter(
        user_profile=profile,
        workday__in=week_days
    )

    # Map date → record for easy template lookup
    records = {record.workday: record for record in existing}

    # Build a list of days with their existing record or None
    week = []
    for day in week_days:
        week.append({
            'date': day,
            'record': records.get(day),  # None if not yet logged
        })

    if request.method == "POST":
        for day in week_days:
            date_str = day.strftime('%Y-%m-%d')
            arrived = request.POST.get(f'arrived_{date_str}')
            departed = request.POST.get(f'departed_{date_str}')
            lunch = request.POST.get(f'lunch_{date_str}') or None

            # Only save if at least arrival time was provided
            if arrived:
                WorkingHours.objects.update_or_create(
                    user_profile=profile,
                    workday=day,
                    defaults={
                        'time_arrived': arrived,
                        'time_departed': departed or None,
                        'lunch_duration_minutes': lunch,
                    }
                )

        messages.success(request, "Ihre Arbeitszeit wurden gespeichert.")
        return redirect('dashboard')

    context = {
        'week': week,
        'profile': profile,
        'today': today,
    }
    return render(request, template, context)
