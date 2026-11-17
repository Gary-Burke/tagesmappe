# profiles/middleware.py
from django.shortcuts import redirect, render
from django.conf import settings
from django.contrib import messages
from django.utils import timezone, translation
from django.utils.translation import gettext as _

from .models import Account, UserProfile


class OnboardingMiddleware:
    # Computed once at startup, not on every request.
    # Use path prefixes — startswith() then correctly matches
    # any sub-path (e.g. /profiles/accept-invite/<uuid>/).
    ALLOWED_PATHS = [
        '/profiles/onboarding/',
        '/profiles/employee-onboard/',
        '/profiles/accept-invite/',
        '/profiles/set-language/',
        '/profiles/pricing/',
        '/billing/',
        '/accounts/',   # covers AllAuth login, logout, signup, password reset
        '/help/',
        '/privacy-policy/',
        '/agb/',
        '/impressum/',
        '/avv/',
        '/service-description/',
        '/privacy-supplement/',  # redirects to /privacy-policy/
        '/data-schema/',
        '/arbeitszeiterfassung/',
        '/urlaubsverwaltung/',
        '/ratgeber/',
        '/ueber-uns/',
        '/autor/',
    ]

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated:
            profile = getattr(request.user, 'userprofile', None)
            if profile and not any(
                request.path.startswith(p) for p in self.ALLOWED_PATHS
            ):
                if (profile.role == UserProfile.Role.OWNER
                        and not profile.account_id
                        and not request.user.is_superuser):
                    return redirect('onboarding')
                if (profile.role in UserProfile.EMPLOYEE_ROLES
                        and profile.account_id
                        and not profile.first_name):
                    return redirect('employee_onboard')
        return self.get_response(request)


class AccountAccessMiddleware:
    """
    Enforces account_status-based access to the app:

    - Status.TRIAL past trial_end_date: treated like a locked account.
      The transition to LOCKED (with locked_at) is done by the
      management command lock_expired_trials (run by hand, nothing
      is scheduled), not in the request.
    - Status.LOCKED: read-only phase (until purge_locked_accounts
      deletes it, at the earliest after settings.LOCKED_PERIOD_DAYS).
      Everyone in the account, owner and staff, keeps full read access
      (GET/HEAD/OPTIONS) to view and export their data, but any write
      (POST/PUT/PATCH/DELETE) is blocked and redirected to the
      dashboard. The billing, pricing, account (login/logout/password)
      and language paths stay open so the owner can still subscribe
      again and retain the full history.
      request.account_read_only is set for templates (banner).

    GRACE and ACTIVE are untouched: GRACE is an intentional grace
    period (per handle_payment_failed), ACTIVE is fully paid. CANCELLED
    is also untouched on purpose — cancel_subscription sets CANCELLED
    immediately but access is meant to continue until the period ends;
    only handle_subscription_deleted moves it to LOCKED at that point,
    so blocking on CANCELLED here would cut access off early.

    Runs after OnboardingMiddleware, so by the time this executes the
    user is guaranteed to already have an account — accounts still mid
    onboarding never reach this check.
    """
    SAFE_METHODS = ('GET', 'HEAD', 'OPTIONS')

    ALLOWED_PATHS = [
        '/billing/',
        '/accounts/',   # covers AllAuth login, logout, signup, password reset
        '/profiles/pricing/',
        '/profiles/set-language/',
        '/profiles/employee-onboard/',
        '/help/',
        '/privacy-policy/',
        '/agb/',
        '/impressum/',
        '/avv/',
        '/service-description/',
        '/privacy-supplement/',  # redirects to /privacy-policy/
        '/data-schema/',
        '/arbeitszeiterfassung/',
        '/urlaubsverwaltung/',
        '/ratgeber/',
        '/ueber-uns/',
        '/autor/',
        # A locked owner can still download their data; owner_required
        # on the view still applies.
        '/business/export/',
    ]

    def __init__(self, get_response):
        self.get_response = get_response

    @staticmethod
    def is_read_only(account):
        """
        LOCKED accounts are read-only. So is a TRIAL account whose trial
        has ended: the lock_expired_trials command turns it into LOCKED
        (run by hand), until then this check keeps it read-only without
        any database write in the request.
        """
        if account.account_status == Account.Status.LOCKED:
            return True
        return bool(
            account.account_status == Account.Status.TRIAL
            and account.trial_end_date
            and account.trial_end_date < timezone.now()
        )

    def __call__(self, request):
        if request.user.is_authenticated:
            profile = getattr(request.user, 'userprofile', None)

            if profile and profile.account_id:
                is_allowed = any(
                    request.path.startswith(p) for p in self.ALLOWED_PATHS
                )

                if not is_allowed:
                    if self.is_read_only(profile.account):
                        request.account_read_only = True

                        if request.method not in self.SAFE_METHODS:
                            messages.warning(
                                request,
                                _("Ihr Konto ist schreibgeschützt. Bitte "
                                  "wählen Sie einen Plan, um wieder "
                                  "Änderungen vornehmen zu können.")
                            )
                            return redirect('dashboard')

        return self.get_response(request)


class DefaultLanguageMiddleware:
    """
    Makes German (LANGUAGE_CODE) the default for visitors who have not
    chosen a language yet, instead of following the browser's
    Accept-Language header. Must run before LocaleMiddleware.

    A language cookie (set via the language switcher) still wins, and
    LanguagePreferenceMiddleware restores a logged-in user's saved
    preference on a new device.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.META.pop('HTTP_ACCEPT_LANGUAGE', None)
        return self.get_response(request)


class LanguagePreferenceMiddleware:
    """
    Restores a returning authenticated user's saved language preference
    when no language cookie is present yet (e.g. a new browser/device).
    Activates it for the current request and sets the cookie so later
    requests are handled directly by LocaleMiddleware on their own.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        preferred_language = None
        if (
            request.user.is_authenticated
            and settings.LANGUAGE_COOKIE_NAME not in request.COOKIES
        ):
            profile = getattr(request.user, 'userprofile', None)
            if profile and profile.preferred_language:
                preferred_language = profile.preferred_language
                translation.activate(preferred_language)
                request.LANGUAGE_CODE = translation.get_language()

        response = self.get_response(request)

        if preferred_language:
            response.set_cookie(
                settings.LANGUAGE_COOKIE_NAME, preferred_language)

        return response


class MaintenanceModeMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if getattr(settings, 'MAINTENANCE_MODE', False):
            if not request.path.startswith('/admin'):
                context = {
                    "maintenance_mode": settings.MAINTENANCE_MODE,
                }
                return render(request, 'pages/index.html', context, status=503)
        return self.get_response(request)
