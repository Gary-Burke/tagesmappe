from django.shortcuts import render
from django.contrib.auth.decorators import login_required

from .models import WorkingHours
from profiles.models import UserProfile


# Create your views here.


@login_required
def working_hours(request):

    template = "attendance/working_hours.html"

    profile = request.user.userprofile

    context = {
        "profile": profile,
    }

    return render(request, template, context)
