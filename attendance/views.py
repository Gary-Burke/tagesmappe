from django.shortcuts import render, redirect
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from .models import WorkingHours
from datetime import date, timedelta


@login_required
def working_hours(request):
    template = 'attendance/working_hours.html'
    profile = request.user.userprofile
    today = date.today()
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
            'is_weekend': day.weekday() >= 5,  # Saturday=5, Sunday=6
        })

    if request.method == "POST":
        for day in week_days:
            date_str = day.strftime('%Y-%m-%d')
            arrived = request.POST.get(f'arrived_{date_str}') or None
            departed = request.POST.get(f'departed_{date_str}') or None
            lunch = request.POST.get(f'lunch_{date_str}') or None

            # Arrival is required — without it there is nothing to save
            if arrived:
                """
                'update_or_create' uses fields to lookup DB entries
                'defaults' is what is used to write to the DB
                """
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
        return redirect('dashboard')

    context = {
        'week': week,
        'profile': profile,
        'today': today,
    }
    return render(request, template, context)
