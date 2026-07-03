# business/utils.py
from django.contrib.auth.mixins import LoginRequiredMixin
from django.shortcuts import redirect
from functools import wraps
from profiles.models import UserProfile


def owner_required(view_func):
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        profile = request.user.userprofile

        if profile.role != UserProfile.Role.OWNER:
            return redirect('dashboard')
        return view_func(request, *args, **kwargs)
    return wrapper


class OwnerRequiredMixin(LoginRequiredMixin):

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()

        if request.user.userprofile.role != UserProfile.Role.OWNER:
            return redirect('dashboard')

        return super().dispatch(request, *args, **kwargs)
