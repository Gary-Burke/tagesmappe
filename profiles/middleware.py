from django.shortcuts import redirect


class OnboardingMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated and not request.user.is_superuser:
            profile = getattr(request.user, 'userprofile', None)

            if profile:
                allowed = [
                    '/profiles/onboarding/',
                    '/profiles/employee-consent/',
                    '/profiles/accept-invite/',
                    '/accounts/logout/',
                    '/help/',
                ]
                is_allowed = any(request.path.startswith(p) for p in allowed)

                # No account yet → owner needs to complete onboarding
                if not profile.account_id and not is_allowed:
                    return redirect('onboarding')

                # Has account but hasn't consented → staff needs to consent
                if profile.account_id and not profile.has_consented and not is_allowed:  # noqa
                    return redirect('employee_consent')

        return self.get_response(request)
