# profiles/middleware.py
from django.shortcuts import redirect, render
from django.conf import settings


class OnboardingMiddleware:
    # Computed once at startup, not on every request.
    # Use path prefixes — startswith() then correctly matches
    # any sub-path (e.g. /profiles/accept-invite/<uuid>/).
    ALLOWED_PATHS = [
        '/profiles/onboarding/',
        '/profiles/employee-consent/',
        '/profiles/accept-invite/',
        '/billing/',
        '/accounts/',   # covers AllAuth login, logout, signup, password reset
        '/help/',
    ]

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated and not request.user.is_superuser:
            profile = getattr(request.user, 'userprofile', None)

            if profile:
                is_allowed = any(
                    request.path.startswith(p) for p in self.ALLOWED_PATHS
                )

                # No account yet → owner needs to complete onboarding
                if not profile.account_id and not is_allowed:
                    return redirect('onboarding')

                # Has account but hasn't consented → staff needs to consent
                if profile.account_id and not profile.has_consented and not is_allowed:  # noqa
                    return redirect('employee_consent')

        return self.get_response(request)


class MaintenanceModeMiddleware:

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if getattr(settings, 'MAINTENANCE_MODE', False):
            if not request.path.startswith('/admin'):
                return render(request, 'pages/index.html', status=503)

        return self.get_response(request)
