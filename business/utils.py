# business/utils.py
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.shortcuts import redirect
from functools import wraps


# Two access levels, one decorator (or mixin) per view. Both include the
# login check, so views don't need @login_required on top.
#   Owner     = the account owner only (business details, billing, seats)
#   TeamAdmin = the owner or an admin (team overviews, leave approvals)

def owner_required(view_func):
    @login_required
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        if not request.user.userprofile.is_owner:
            return redirect('dashboard')
        return view_func(request, *args, **kwargs)
    return wrapper


def team_admin_required(view_func):
    @login_required
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        if not request.user.userprofile.is_team_admin:
            return redirect('dashboard')
        return view_func(request, *args, **kwargs)
    return wrapper


class _RoleRequiredMixin(LoginRequiredMixin):
    def has_role(self, profile):
        raise NotImplementedError

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()

        if not self.has_role(request.user.userprofile):
            return redirect('dashboard')

        return super().dispatch(request, *args, **kwargs)


class OwnerRequiredMixin(_RoleRequiredMixin):
    def has_role(self, profile):
        return profile.is_owner


class TeamAdminRequiredMixin(_RoleRequiredMixin):
    def has_role(self, profile):
        return profile.is_team_admin
