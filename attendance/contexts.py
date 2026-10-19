# attendance/contexts.py
from .models import Leave


def leave_notify(request):

    leave_to_approve = False

    if (request.user.is_authenticated
            and request.user.userprofile.is_team_admin):

        leave_to_approve = Leave.objects.decidable_by(
            request.user.userprofile,
        ).filter(status=Leave.Status.PENDING).exists()

    return {"leave_to_approve": leave_to_approve}
