# profiles/views.py
import holidays
import logging
import pycountry

from functools import lru_cache

from allauth.account.forms import ResetPasswordForm
from attendance.models import Leave

from business.utils import owner_required
from business.forms import BusinessDetailsOnboardingForm
from legal.forms import ConsentForm
from legal.models import LegalDocument, ConsentRecord
from billing.models import SubscriptionPlan
from .forms import UserProfileForm
from .models import UserProfile, Account, Invitation


from django.db import transaction
from django.utils import timezone, translation
from django.conf import settings
from django.http import HttpResponseRedirect

from django.views.decorators.http import require_POST
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.decorators import login_required

from django.views.generic.edit import UpdateView
from django.views.generic.list import ListView

from django.shortcuts import render, get_object_or_404, redirect
from django.contrib import messages
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.urls import reverse

logger = logging.getLogger(__name__)


# Create your views here.


@require_POST
def set_language(request):
    """
    Switches the UI language. Sets the language cookie for everyone,
    and additionally persists the choice to the user's profile when
    authenticated, so it can be used outside a request/response cycle
    (e.g. billing webhook emails in billing/utils.py).
    """
    language = request.POST.get('language')
    next_url = request.POST.get('next') or request.META.get('HTTP_REFERER') or '/'  # noqa

    if language not in dict(settings.LANGUAGES):
        return HttpResponseRedirect(next_url)

    translation.activate(language)

    if request.user.is_authenticated:
        profile = getattr(request.user, 'userprofile', None)
        if profile and profile.preferred_language != language:
            profile.preferred_language = language
            profile.save(update_fields=['preferred_language'])

    response = HttpResponseRedirect(next_url)
    response.set_cookie(settings.LANGUAGE_COOKIE_NAME, language)
    return response


class PricingListView(ListView):
    model = SubscriptionPlan
    template_name = "profiles/pricing.html"
    context_object_name = "pricing_list"

    def get_queryset(self):
        queryset = SubscriptionPlan.objects.filter(is_active=True)
        if queryset:
            return queryset.order_by("price_eur")
        else:
            logger.error("Subscription Plans are missing from DB / not active")
            return queryset.order_by("price_eur")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        current_plan_key = None
        has_active_subscription = False
        is_cancelled = False

        if self.request.user.is_authenticated:
            profile = getattr(self.request.user, 'userprofile', None)
            if profile and profile.account_id:
                account = profile.account
                # CANCELLED is included here on purpose: it still has a
                # live Stripe subscription (cancel_at_period_end=True,
                # not yet ended), so it must route through change_plan
                # to be modified/resumed, not through a new Checkout
                # Session — which would create a second subscription.
                has_active_subscription = account.account_status in (
                    Account.Status.ACTIVE, Account.Status.GRACE,
                    Account.Status.CANCELLED,
                )
                is_cancelled = (
                    account.account_status == Account.Status.CANCELLED
                )
                if account.subscription_plan:
                    current_plan_key = account.subscription_plan.plan_key

        context['has_active_subscription'] = has_active_subscription
        context['is_cancelled'] = is_cancelled
        context['current_plan_key'] = current_plan_key
        return context


@lru_cache(maxsize=None)
def _get_subdivision_name(country_code: str, subdiv_code: str) -> str:
    """
    Returns the human-readable name for a subdivision code.
    @lru_cache means pycountry is only queried once per unique pair
    for the lifetime of the server process.
    """
    full_code = f"{country_code}-{subdiv_code}"
    subdiv = pycountry.subdivisions.get(code=full_code)
    return subdiv.name if subdiv else subdiv_code


def _build_subdivisions_data() -> dict:
    supported = holidays.list_supported_countries()
    rich = {}
    for country_code, codes in supported.items():
        if codes:
            rich[country_code] = [
                {'code': c, 'name': _get_subdivision_name(country_code, c)}
                for c in codes
            ]
    return rich  # ← returns the dict — json_script handles serialization


_SUBDIVISIONS_DATA = _build_subdivisions_data()


@login_required
def onboarding(request):
    profile = get_object_or_404(UserProfile, user=request.user)

    # Guard: invited employees already have an account linked via signal
    if profile.account:
        return redirect('dashboard')

    # Fetch current version of each legal document
    documents = {
        'agb': LegalDocument.get_current('agb'),
        'datenschutz': LegalDocument.get_current('datenschutz'),
        'av_vertrag': LegalDocument.get_current('av_vertrag'),
    }

    if not all(documents.values()):
        missing = [key for key, doc in documents.items() if doc is None]
        logger.error(
            "Onboarding blocked: missing legal documents: %s",
            missing
        )
        return render(request, 'profiles/onboarding.html', {
            'documents_unavailable': True,
            'consent_form': None,
            'business_details_form': None,
            'documents': documents,
        })

    if request.method == "POST":
        # profile already fetched above — no second get_object_or_404 needed
        consent_form = ConsentForm(request.POST)
        business_details_form = BusinessDetailsOnboardingForm(request.POST)
        # Read the country the employer chose so the subdivision choices
        # are validated against the right country
        country_code = request.POST.get('country', 'DE')
        profile_form = UserProfileForm(request.POST, country_code=country_code)

        if consent_form.is_valid() and business_details_form.is_valid() and profile_form.is_valid():  # noqa
            with transaction.atomic():
                ip_address = (
                    request.META.get('HTTP_X_FORWARDED_FOR',
                                     '').split(',')[0].strip()
                    or request.META.get('REMOTE_ADDR')
                )
                user_agent = request.META.get('HTTP_USER_AGENT', '')

                profile.first_name = profile_form.cleaned_data["first_name"]
                profile.last_name = profile_form.cleaned_data["last_name"]
                profile.subdivision = profile_form.cleaned_data["subdivision"]

                for document in documents.values():
                    ConsentRecord.objects.create(
                        user_profile=profile,
                        legal_document=document,
                        ip_address=ip_address,
                        user_agent=user_agent,
                    )

                account = Account.objects.create(
                    subscription_plan=None,
                    account_status=Account.Status.TRIAL,
                    trial_start_date=timezone.now(),
                    trial_end_date=timezone.now() + timezone.timedelta(
                        days=settings.TRIAL_DAYS),
                )

                profile.account = account
                profile.has_consented = True
                profile.save()

                business = business_details_form.save(commit=False)
                business.account = account
                business.name = business.name.strip()
                business.save()

            return redirect("index")

    else:
        consent_form = ConsentForm()
        business_details_form = BusinessDetailsOnboardingForm()
        profile_form = UserProfileForm(country_code='DE')  # default load

    template = "profiles/onboarding.html"
    context = {
        "consent_form": consent_form,
        "business_details_form": business_details_form,
        "documents": documents,
        'profile_form': profile_form,
        'subdivisions_json': _SUBDIVISIONS_DATA,
    }

    return render(request, template, context)


@login_required
@owner_required
def account_settings(request):
    account = request.user.userprofile.account

    if not account:
        return redirect('onboarding')

    template = "profiles/account_settings.html"
    context = {
        "account": account,
        "free_seats": settings.TRIAL_MAX_SEATS,
    }
    return render(request, template, context)


class UserProfileUpdateView(LoginRequiredMixin, UpdateView):
    model = UserProfile
    form_class = UserProfileForm
    template_name = "profiles/userprofile.html"
    success_url = "/dashboard/"

    def get_queryset(self):
        return UserProfile.objects.filter(
            account=self.request.user.userprofile.account,
            is_active=True,
        )

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        try:
            country_code = str(self.object.account.business_details.country)
        except AttributeError:
            country_code = 'DE'
        kwargs['country_code'] = country_code
        return kwargs

    # No get_context_data needed — subdivision choices are server-rendered
    # correctly by __init__, and there's no country select on this page
    # for the JS to react to.

    def form_valid(self, form):
        messages.success(self.request, "Ihre Daten wurden aktualisiert.")
        return super().form_valid(form)


# No @login_required — this is a public link clicked from an email
def accept_invite(request, token):
    """
    Validates the invite token, stores it in the session,
    and redirects the employee to AllAuth signup.
    """
    # If already logged in they cannot accept an invite
    if request.user.is_authenticated:
        messages.warning(
            request,
            "Sie sind bereits angemeldet. Bitte melden Sie sich ab, "
            "um eine Einladung anzunehmen."
        )
        return redirect('dashboard')

    invitation = get_object_or_404(Invitation, token=token)

    if not invitation.is_valid():
        if invitation.status == Invitation.Status.ACCEPTED:
            error = "Diese Einladung wurde bereits angenommen."
        elif invitation.status == Invitation.Status.REVOKED:
            error = "Diese Einladung wurde widerrufen. Bitte wenden Sie sich an Ihren Arbeitgeber."  # noqa
        else:
            error = "Diese Einladung ist abgelaufen. Bitte wenden Sie sich an Ihren Arbeitgeber."  # noqa

        return render(
            request, 'profiles/invite_invalid.html', {'error': error})

    # Store token and email in session — picked up by user_signed_up signal
    request.session['invite_token'] = str(invitation.token)
    request.session['invite_email'] = invitation.email

    # Pre-fill the email on the AllAuth signup form
    return redirect(f"/accounts/signup/?email={invitation.email}")


@login_required
@owner_required
def seat_management(request):
    """Owner-only view to manage employee seats and invitations."""
    profile = request.user.userprofile

    account = profile.account
    if not account:
        return redirect('onboarding')

    staff = UserProfile.objects.filter(
        account=account,
        role=UserProfile.Role.STAFF,
        is_active=True,
    ).select_related('user').order_by('last_name', 'first_name')

    former_staff = UserProfile.objects.filter(
        account=account,
        role=UserProfile.Role.STAFF,
        is_active=False,
    ).select_related('user').order_by('last_name', 'first_name')

    pending_invites = Invitation.objects.filter(
        account=account,
        status=Invitation.Status.PENDING,
    ).order_by('-created_at')

    staff_count = staff.count()
    max_seats = (
        account.subscription_plan.max_seats
        if account.subscription_plan
        else settings.TRIAL_MAX_SEATS
    )
    seats_available = max_seats is None or staff_count < max_seats

    if request.method == "POST":
        email = request.POST.get('email', '').strip().lower()

        if not email:
            messages.error(request, "Bitte geben Sie eine E-Mail-Adresse ein.")
            return redirect('seat_management')

        if not seats_available:
            messages.error(
                request,
                "Sie haben die maximale Anzahl an Mitarbeiterplätzen erreicht."
            )
            return redirect('seat_management')

        # Rehire check: a previously removed employee on THIS account.
        # Must run before the "already linked" guard below, since their
        # UserProfile.account was never cleared on removal.
        removed_employee = UserProfile.objects.filter(
            account=account,
            user__email__iexact=email,
            role=UserProfile.Role.STAFF,
            is_active=False,
        ).select_related('user').first()

        if removed_employee:
            return _reactivate_employee(request, removed_employee)

        # Guard: email already belongs to an active member of this account
        if UserProfile.objects.filter(
            account=account, user__email__iexact=email, is_active=True
        ).exists():
            messages.error(
                request,
                "Diese E-Mail-Adresse ist bereits mit Ihrem Konto verknüpft."
            )
            return redirect('seat_management')

        # Guard: email belongs to a UserProfile on a DIFFERENT account.
        # Without this, the invite below would be created and emailed,
        # but AllAuth signup would reject it on the duplicate-email check —
        # a dead end for the invited person.
        if UserProfile.objects.filter(
            user__email__iexact=email
        ).exclude(account=account).exclude(account__isnull=True).exists():
            messages.error(
                request,
                "Diese E-Mail-Adresse ist bereits einem anderen Konto "
                "zugeordnet. Bitte kontaktieren Sie unseren Support."
            )
            return redirect('seat_management')

        # Guard: a pending invite for this email already exists on this account
        already_invited = Invitation.objects.filter(
            account=account,
            email__iexact=email,
            status=Invitation.Status.PENDING
        ).exists()
        if already_invited:
            messages.warning(
                request,
                f"An {email} wurde bereits eine Einladung gesendet."
            )
            return redirect('seat_management')

        invitation = Invitation.objects.create(
            account=account,
            invited_by=profile,
            email=email,
        )

        invite_url = request.build_absolute_uri(
            reverse('accept_invite', args=[str(invitation.token)])
        )
        business_name = (
            account.business_details.name
            if hasattr(account, 'business_details')
            else 'Tagesmappe'
        )
        inviter_name = (
            f"{profile.first_name} {profile.last_name}".strip()
            or request.user.email
        )

        context = {
            'invite_url': invite_url,
            'business_name': business_name,
            'inviter_name': inviter_name,
            'expires_days': 7,
        }

        # HERE
        subject = render_to_string(
            "profiles/emails/invite_email_subject.txt",
            context,
        ).strip()
        text_body = render_to_string(
            "profiles/emails/invite_email_body.txt",
            context,
        )
        html_body = render_to_string(
            "profiles/emails/invite_email_body.html",
            context,
        )

        try:
            email_to_send = EmailMultiAlternatives(
                subject=subject,
                body=text_body,
                from_email=settings.DEFAULT_FROM_EMAIL,
                to=[email],
            )
            email_to_send.attach_alternative(html_body, "text/html")
            email_to_send.send()
        except Exception:
            invitation.delete()
            logger.exception("Failed to send invite email to %s", email)
            messages.error(
                request,
                "Die Einladung konnte nicht gesendet werden. "
                "Bitte versuchen Sie es erneut."
            )
            return redirect('seat_management')

        messages.success(request, f"Einladung an {email} wurde gesendet.")
        return redirect('seat_management')

    context = {
        'staff': staff,
        'former_staff': former_staff,
        'pending_invites': pending_invites,
        'staff_count': staff_count,
        'max_seats': max_seats,
        'seats_available': seats_available,
        "path": "seat_management",
    }
    template = "business/business.html"
    return render(request, template, context)


def _reactivate_employee(request, employee_profile):
    """
    Reactivates a previously removed employee on the same account.

    The employee's User and UserProfile rows were never deleted on
    removal, only deactivated — so reactivating them in place restores
    login and re-links them to ALL their existing WorkingHours and Leave
    records automatically, since those FKs were never disturbed.

    has_consented is reset to False so the middleware routes them through
    employee_consent again on next login (legal documents may have
    changed since they left).
    """
    user = employee_profile.user

    with transaction.atomic():
        user.is_active = True
        user.save()

        employee_profile.is_active = True
        employee_profile.has_consented = False
        employee_profile.save()

    reset_form = ResetPasswordForm({'email': user.email})
    if reset_form.is_valid():
        try:
            reset_form.save(request)
        except Exception:
            logger.exception("Password reset email failed for %s", user.email)
            messages.warning(
                request,
                f"{user.email} wurde reaktiviert, aber die E-Mail zum "
                f"Zurücksetzen des Passworts konnte nicht gesendet werden. "
                f"Bitte informieren Sie die Person, sich über "
                f"'Passwort vergessen' anzumelden."
            )
        else:
            messages.success(
                request,
                f"{user.email} wurde reaktiviert und erhält eine E-Mail "
                f"zum Zurücksetzen des Passworts."
            )
    else:
        logger.error("ResetPasswordForm invalid for %s: %s",
                     user.email, reset_form.errors)
        messages.warning(
            request,
            f"{user.email} wurde reaktiviert, aber die E-Mail zum "
            f"Zurücksetzen des Passworts konnte nicht gesendet werden. "
            f"Bitte informieren Sie die Person, sich über "
            f"'Passwort vergessen' anzumelden."
        )

    return redirect('seat_management')


@login_required
@owner_required
def revoke_invite(request, token):
    """Revokes a pending invitation. POST only."""
    if request.method != "POST":
        return redirect('seat_management')

    profile = request.user.userprofile

    invitation = get_object_or_404(
        Invitation, token=token, account=profile.account
    )

    if invitation.status == Invitation.Status.PENDING:
        invitation.status = Invitation.Status.REVOKED
        invitation.save()
        messages.success(
            request, f"Einladung für {invitation.email} wurde widerrufen.")
    else:
        messages.warning(
            request, "Diese Einladung kann nicht widerrufen werden.")

    return redirect('seat_management')


@login_required
def employee_consent(request):
    profile = request.user.userprofile

    # Only staff who haven't consented yet should be here
    if profile.role != UserProfile.Role.STAFF:
        return redirect('dashboard')
    if profile.has_consented:
        return redirect('dashboard')

    documents = {
        'agb': LegalDocument.get_current('agb'),
        'datenschutz': LegalDocument.get_current('datenschutz'),
        'av_vertrag': LegalDocument.get_current('av_vertrag'),
    }

    if not all(documents.values()):
        missing = [key for key, doc in documents.items() if doc is None]
        logger.error(
            "Employee consent blocked: missing legal documents: %s", missing
        )
        return render(request, 'profiles/employee_consent.html', {
            'documents_unavailable': True,
            'documents': documents,
        })

    if request.method == "POST":
        consent_form = ConsentForm(request.POST)
        profile_form = UserProfileForm(request.POST)

        if consent_form.is_valid() and profile_form.is_valid():
            with transaction.atomic():
                ip_address = (
                    request.META.get('HTTP_X_FORWARDED_FOR',
                                     '').split(',')[0].strip()
                    or request.META.get('REMOTE_ADDR')
                )
                user_agent = request.META.get('HTTP_USER_AGENT', '')

                profile.first_name = profile_form.cleaned_data["first_name"]
                profile.last_name = profile_form.cleaned_data["last_name"]
                profile.subdivision = profile_form.cleaned_data["subdivision"]

                for document in documents.values():
                    ConsentRecord.objects.create(
                        user_profile=profile,
                        legal_document=document,
                        ip_address=ip_address,
                        user_agent=user_agent,
                    )

                profile.has_consented = True
                profile.save()

            return redirect('dashboard')
    else:
        consent_form = ConsentForm()
        profile_form = UserProfileForm()

    return render(request, 'profiles/employee_consent.html', {
        'consent_form': consent_form,
        'documents': documents,
        'documents_unavailable': False,
        'profile_form': profile_form,
    })


@login_required
@owner_required
def remove_employee(request, profile_id):
    """
    Permanently revokes an employee's access. POST only.

    The UserProfile and all historical records (WorkingHours, Leave)
    remain intact for reporting. The Django User account is deactivated,
    which blocks login entirely — including invalidating any existing
    session on the employee's next request.
    """
    if request.method != "POST":
        return redirect('seat_management')

    profile = request.user.userprofile

    if not profile.account:
        return redirect('onboarding')

    employee = get_object_or_404(
        UserProfile,
        pk=profile_id,
        account=profile.account,
        role=UserProfile.Role.STAFF,
    )

    if not employee.is_active:
        messages.warning(
            request, f"{employee.user.email} wurde bereits entfernt.")
        return redirect('seat_management')

    with transaction.atomic():
        employee.user.is_active = False
        employee.user.save()

        employee.is_active = False
        employee.save()

        Leave.objects.filter(
            user_profile=employee,
            status=Leave.Status.PENDING,
        ).update(
            status=Leave.Status.DENIED,
            approved_by=profile,
            approved_at=timezone.now(),
        )

    messages.success(
        request,
        f"{employee.user.email} wurde entfernt. Arbeitszeit- und Urlaubsdaten "
        f"bleiben für Berichte erhalten."
    )
    return redirect('seat_management')
