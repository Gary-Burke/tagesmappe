# attendance/contexts.py
from .models import Leave
from profiles.models import UserProfile


def leave_notify(request):

    leave_to_approve = False

    if (request.user.is_authenticated
            and request.user.userprofile.role == UserProfile.Role.OWNER):

        leave_to_approve = Leave.objects.filter(
            user_profile__account=request.user.userprofile.account,
            status=Leave.Status.PENDING,
        ).exists()

    return {"leave_to_approve": leave_to_approve}
