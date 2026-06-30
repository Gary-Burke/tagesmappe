from .models import Leave


def leave_notify(request):

    leave_to_approve = request.session.get("leave_to_approve", {})

    if request.user.is_authenticated:

        leave_to_approve = Leave.objects.filter(
            user_profile__account=request.user.userprofile.account,
            status=Leave.Status.PENDING,
        ).order_by("date_start")

    context = {
        "leave_to_approve": leave_to_approve,
    }

    print("Context:", context)
    return context
