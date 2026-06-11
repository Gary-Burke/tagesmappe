from django.shortcuts import redirect


class OnboardingMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated and not request.user.is_superuser:
            profile = getattr(request.user, 'userprofile', None)

            # Has no account yet → force onboarding
            if profile and not profile.account_id:
                allowed = [
                    '/accounts/logout/',
                    '/help/',
                    '/profiles/onboarding/',
                    '/profiles/accept-invite/',
                ]
                if not any(request.path.startswith(p) for p in allowed):
                    return redirect("onboarding")

        return self.get_response(request)
