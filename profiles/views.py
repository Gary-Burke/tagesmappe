# profiles/views.py
import logging

from allauth.account.forms import ResetPasswordForm
from allauth.account.views import email_verification_sent
from allauth.account.views import SignupView as AllauthSignupView
from attendance.models import Leave

from django.core.exceptions import ValidationError
from django.core.validators import validate_email

from business.utils import owner_required
from business.forms import BusinessDetailsForm
from legal.forms import ConsentForm
from legal.models import ConsentRecord
from legal.utils import B2B_TEXT, DOCUMENT_URLS, resolve_consent_hashes
from billing.models import FEATURES_IN_EVERY_PLAN, SubscriptionPlan
from billing.utils import sync_customer_locale
from pages.social_proof import get_social_proof

from .forms import UserProfileForm
from .models import UserProfile, Account, Invitation
from .utils import (
    pending_code_verification,
    send_invite_accepted_email,
    verification_code_seconds_left,
)
from . import services


from django.db import transaction
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils import timezone, translation
from django.utils.translation import gettext as _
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

from django_ratelimit.decorators import ratelimit

logger = logging.getLogger(__name__)


# Create your views here.

def _get_client_ip(request):
    """
    Railway's edge proxy is the only way in to this app and sets
    X-Real-IP to the client's IP on every request. Unlike the first entry
    of X-Forwarded-For, the client should not be able to choose it; check
    after deploying (see README, Deployment).
    https://docs.railway.com/networking/public-networking/specs-and-limits
    """
    return request.META.get(
        'HTTP_X_REAL_IP') or request.META.get('REMOTE_ADDR')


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

    # Only redirect to this site; anything else (external hosts,
    # "//evil.com", "javascript:" URLs) falls back to the home page.
    if not url_has_allowed_host_and_scheme(
        next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        next_url = '/'

    if language not in dict(settings.LANGUAGES):
        return HttpResponseRedirect(next_url)

    translation.activate(language)

    if request.user.is_authenticated:
        profile = getattr(request.user, 'userprofile', None)
        if profile and profile.preferred_language != language:
            profile.preferred_language = language
            profile.save(update_fields=['preferred_language'])
            sync_customer_locale(profile)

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
        admin_count = 0
        current_max_admins = 0

        if self.request.user.is_authenticated:
            profile = getattr(self.request.user, 'userprofile', None)
            if profile and profile.account_id:
                account = profile.account
                has_active_subscription = account.account_status in (
                    Account.Status.ACTIVE, Account.Status.GRACE,
                    Account.Status.CANCELLED,
                )
                is_cancelled = (
                    account.account_status == Account.Status.CANCELLED
                )
                if account.subscription_plan:
                    current_plan_key = account.subscription_plan.plan_key
                admin_count = account.active_admin_count()
                current_max_admins = account.max_admins

        context['has_active_subscription'] = has_active_subscription
        context['is_cancelled'] = is_cancelled
        context['current_plan_key'] = current_plan_key
        # A switch to a plan with fewer admin places turns every admin back
        # into staff (see handle_subscription_updated); the modal warns.
        context['admin_count'] = admin_count
        context['current_max_admins'] = current_max_admins
        context['features_in_every_plan'] = FEATURES_IN_EVERY_PLAN
        context['review_ratings'] = get_social_proof().ratings
        return context


@login_required
def onboarding(request):
    profile = get_object_or_404(UserProfile, user=request.user)

    if profile.account:
        return redirect('dashboard')

    # An invitee who had started a signup of their own logs in and is
    # sent here, to set up a business. If they opened an invite link in
    # this session, show them the invitation instead. Taken from the
    # session, so this happens once and cannot loop.
    invite_token = request.session.pop('invite_token', None)
    request.session.pop('invite_email', None)
    if invite_token:
        return redirect('accept_invite', token=invite_token)

    documents = {
        doc_type: url_name for doc_type, url_name in DOCUMENT_URLS.items()
    }

    if request.method == "POST":
        consent_form = ConsentForm(request.POST)
        business_details_form = BusinessDetailsForm(request.POST)
        profile_form = UserProfileForm(request.POST)

        if consent_form.is_valid() and business_details_form.is_valid() and profile_form.is_valid():  # noqa
            document_hashes = resolve_consent_hashes(documents)
            with transaction.atomic():
                # Lock and re-check: a double click sends the form twice,
                # and both requests would otherwise create an account.
                profile = UserProfile.objects.select_for_update().get(
                    pk=profile.pk)
                if profile.account_id:
                    return redirect('dashboard')

                ip_address = _get_client_ip(request)
                user_agent = request.META.get('HTTP_USER_AGENT', '')

                profile.first_name = profile_form.cleaned_data["first_name"]
                profile.last_name = profile_form.cleaned_data["last_name"]
                profile.subdivision = profile_form.cleaned_data["subdivision"]
                profile.work_weekends = profile_form.cleaned_data["work_weekends"]  # noqa

                for doc_type, doc_url in documents.items():
                    ConsentRecord.objects.create(
                        user_profile=profile,
                        document_type=doc_type,
                        document_url=doc_url,
                        document_hash=document_hashes[doc_type],
                        ip_address=ip_address,
                        user_agent=user_agent,
                    )

                # Ensure users get a full last day
                trial_end = (
                    timezone.localtime() + timezone.timedelta(
                        days=settings.TRIAL_DAYS)
                ).replace(hour=23, minute=59, second=59, microsecond=0)

                account = Account.objects.create(
                    subscription_plan=None,
                    account_status=Account.Status.TRIAL,
                    trial_start_date=timezone.now(),
                    trial_end_date=trial_end,
                )

                profile.account = account
                profile.has_consented = True
                profile.save()

                business = business_details_form.save(commit=False)
                business.account = account
                business.name = business.name.strip()
                business.local_tax_id = (business.local_tax_id or "").strip()
                business.save()

                messages.success(
                    request,
                    _("Ihr Konto wurde erfolgreich erstellt.")
                )

            return redirect("index")

    else:
        consent_form = ConsentForm()
        business_details_form = BusinessDetailsForm()
        profile_form = UserProfileForm()

    template = "profiles/onboarding.html"
    context = {
        "consent_form": consent_form,
        "business_details_form": business_details_form,
        "documents": documents,
        'profile_form': profile_form,
        'b2b_text': B2B_TEXT,
    }

    return render(request, template, context)


@owner_required
def account_settings(request):
    account = request.user.userprofile.account

    if not account:
        return redirect('onboarding')

    template = "profiles/account_settings.html"
    context = {
        "account": account,
        "free_seats": settings.TRIAL_MAX_SEATS,
        "locked_period_days": settings.LOCKED_PERIOD_DAYS,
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
            user=self.request.user,
            is_active=True,
        )

    def form_valid(self, form):
        messages.success(self.request, _("Ihre Daten wurden aktualisiert."))
        return super().form_valid(form)


def confirm_email_code(request):
    """
    allauth's code page (account_email_verification_sent), routed in
    tagesmappe/urls.py before allauth's own URL. Covers two cases
    allauth handles without a word:
    - The code has expired: allauth sends the user to the login page,
      where logging in emails a new code. The message says so.
    - Logged in with nothing left to verify (e.g. browser back after
      entering the code): allauth shows its email management page, the
      start page fits better.
    """
    state = pending_code_verification(request)
    expired = bool(state) and verification_code_seconds_left(state) < 0
    if request.user.is_authenticated and (not state or expired):
        return redirect('index')

    response = email_verification_sent(request)
    if expired:
        messages.warning(
            request,
            _("Der Bestätigungscode ist abgelaufen. Bitte melden Sie sich "
              "an, dann senden wir Ihnen einen neuen Code.")
        )
    return response


class SignupView(AllauthSignupView):
    """
    allauth's signup page (account_signup), routed in tagesmappe/urls.py
    before allauth's own URL, for invited employees:

    - accept_invite checked the invitation when the link was opened; if
      it was revoked, expired or lost its seat since, signing up would
      create the owner of a new business instead. Say why on the start
      page, before any account is created.
    - The email field is fixed to the invited address (forms.SignupForm).
    """

    def dispatch(self, request, *args, **kwargs):
        token = request.session.get('invite_token')
        if token and request.user.is_anonymous:
            invitation = Invitation.objects.select_related(
                'account').filter(token=token).first()
            error = services.invitation_error(invitation)
            if error:
                request.session.pop('invite_token', None)
                request.session.pop('invite_email', None)
                messages.error(request, error)
                return redirect('index')
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['invite_email'] = self.request.session.get('invite_email')
        return kwargs


def accept_invite(request, token):
    invitation = get_object_or_404(Invitation, token=token)

    error = services.invitation_error(invitation)
    if error:
        return render(
            request, 'profiles/invite_invalid.html', {'error': error})

    if request.user.is_authenticated:
        profile = request.user.userprofile
        # The invitee started a signup of their own with the invited
        # address (e.g. by mistake) and has no business yet, so signing
        # up again is not possible: they join from here instead. The
        # invite link proves the address.
        if (not profile.account_id
                and request.user.email.lower() == invitation.email.lower()):
            return _join_from_invite(request, invitation, profile)

        # Someone else is logged in, e.g. the owner on a shared computer.
        # Logging out clears the session, so the page's logout button
        # leads back to this link, which then stores the invitation for
        # the invitee.
        return render(request, 'profiles/invite_logged_in.html')

    request.session['invite_token'] = str(invitation.token)
    request.session['invite_email'] = invitation.email

    # SignupView takes the address from the session, not from the URL:
    # a signup page without the invitation then shows an empty field
    # instead of one that looks like the invitee's.
    return redirect('account_signup')


def _join_from_invite(request, invitation, profile):
    """
    Makes a logged-in invitee without a business staff of the inviting
    business. Joining takes a click on a button (POST): following a link
    alone, e.g. one placed on another website, never moves a user into a
    business.
    """
    if request.method != "POST":
        business_name = (
            invitation.account.business_details.name
            if hasattr(invitation.account, 'business_details')
            else 'Tagesmappe'
        )
        return render(request, 'profiles/invite_join.html', {
            'business_name': business_name,
        })

    error = services.join_account(invitation, profile)
    request.session.pop('invite_token', None)
    request.session.pop('invite_email', None)
    if error:
        return render(
            request, 'profiles/invite_invalid.html', {'error': error})

    # As after an invited signup (handle_invite_signup): the owner is
    # told, and a mail failure must not stop the employee from joining.
    try:
        send_invite_accepted_email(invitation, profile)
    except Exception:
        logger.exception(
            "Failed to send invite accepted email for invite %s",
            invitation.pk)

    messages.success(request, _("Sie haben die Einladung angenommen."))
    return redirect('employee_onboard')


@owner_required
@ratelimit(key='user', rate='20/h', method='POST', block=True)
def seat_management(request):
    profile = request.user.userprofile

    account = profile.account
    if not account:
        return redirect('onboarding')

    template = "business/seat_management.html"

    staff = UserProfile.objects.filter(
        account=account,
        role__in=UserProfile.EMPLOYEE_ROLES,
        is_active=True,
    ).select_related('user').order_by('last_name', 'first_name')

    former_staff = UserProfile.objects.filter(
        account=account,
        role__in=UserProfile.EMPLOYEE_ROLES,
        is_active=False,
    ).select_related('user').order_by('last_name', 'first_name')

    pending_invites = Invitation.objects.filter(
        account=account,
        status=Invitation.Status.PENDING,
    ).order_by('-created_at')

    staff_count = staff.count()
    # An open invitation reserves a seat; otherwise more invitations
    # than free seats could be sent and all of them accepted.
    seats_used = staff_count + account.open_invitation_count()
    max_seats = account.max_seats
    seats_available = max_seats is None or seats_used < max_seats

    max_admins = account.max_admins
    admin_count = account.active_admin_count()

    if request.method == "POST":
        email = request.POST.get('email', '').strip().lower()

        if not email:
            messages.error(request, _(
                "Bitte geben Sie eine E-Mail-Adresse ein."))
            return redirect('seat_management')

        try:
            validate_email(email)
        except ValidationError:
            messages.error(request, _(
                "Bitte geben Sie eine gültige E-Mail-Adresse ein."))
            return redirect('seat_management')

        # Expired invitations keep status PENDING, so filter by date too;
        # otherwise an expired one blocks inviting the person again.
        already_invited = Invitation.objects.filter(
            account=account,
            email__iexact=email,
            status=Invitation.Status.PENDING,
            expires_at__gt=timezone.now(),
        ).exists()
        if already_invited:
            messages.warning(
                request,
                _("An {email} wurde bereits eine Einladung gesendet.").format(
                    email=email)
            )
            return redirect('seat_management')

        if not seats_available:
            messages.error(
                request,
                _("Sie haben die maximale Anzahl an Mitarbeiterplätzen erreicht.")  # noqa
            )
            return redirect('seat_management')

        removed_employee = UserProfile.objects.filter(
            account=account,
            user__email__iexact=email,
            role__in=UserProfile.EMPLOYEE_ROLES,
            is_active=False,
        ).select_related('user').first()

        if removed_employee:
            return _reactivate_employee(request, removed_employee)

        if UserProfile.objects.filter(
            account=account, user__email__iexact=email, is_active=True
        ).exists():
            messages.error(
                request,
                _("Diese E-Mail-Adresse ist bereits mit Ihrem Konto verknüpft.")  # noqa
            )
            return redirect('seat_management')

        if UserProfile.objects.filter(
            user__email__iexact=email
        ).exclude(account=account).exclude(account__isnull=True).exists():
            messages.error(
                request,
                _("Diese E-Mail-Adresse ist bereits einem anderen Konto "
                  "zugeordnet. Bitte kontaktieren Sie unseren Support.")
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
            'site_url': settings.SITE_URL,
        }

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
                _("Die Einladung konnte nicht gesendet werden. "
                  "Bitte versuchen Sie es erneut.")
            )
            return redirect('seat_management')

        messages.success(
            request,
            _("Einladung an {email} wurde gesendet.").format(email=email)
        )
        return redirect('seat_management')

    context = {
        'staff': staff,
        'former_staff': former_staff,
        'pending_invites': pending_invites,
        'staff_count': staff_count,
        'seats_used': seats_used,
        'max_seats': max_seats,
        'seats_available': seats_available,
        'max_admins': max_admins,
        'admin_count': admin_count,
        'admin_slots_available': admin_count < max_admins,
    }

    return render(request, template, context)


def _reactivate_employee(request, employee_profile):
    """
    Reactivates a previously removed employee on the same account.

    The employee's User and UserProfile rows were never deleted on
    removal, only deactivated — so reactivating them in place restores
    login and re-links them to ALL their existing WorkingHours and Leave
    records automatically, since those FKs were never disturbed.

    Staff do not give legal consent (only the owner does, at onboarding),
    and their name, subdivision and weekend setting are kept, so they are
    not sent through employee_onboard again.
    """
    user = employee_profile.user

    with transaction.atomic():
        user.is_active = True
        user.save()

        employee_profile.is_active = True
        employee_profile.save()

    reset_form = ResetPasswordForm({'email': user.email})
    if reset_form.is_valid():
        try:
            reset_form.save(request)
        except Exception:
            logger.exception("Password reset email failed for %s", user.email)
            messages.warning(
                request,
                _("{email} wurde reaktiviert, aber die E-Mail zum "
                  "Zurücksetzen des Passworts konnte nicht gesendet werden. "
                  "Bitte informieren Sie die Person, sich über "
                  "'Passwort vergessen' anzumelden.").format(email=user.email)
            )
        else:
            messages.success(
                request,
                _("{email} wurde reaktiviert und erhält eine E-Mail "
                  "zum Zurücksetzen des Passworts.").format(email=user.email)
            )
    else:
        logger.error("ResetPasswordForm invalid for %s: %s",
                     user.email, reset_form.errors)
        messages.warning(
            request,
            _("{email} wurde reaktiviert, aber die E-Mail zum "
              "Zurücksetzen des Passworts konnte nicht gesendet werden. "
              "Bitte informieren Sie die Person, sich über "
              "'Passwort vergessen' anzumelden.").format(email=user.email)
        )

    return redirect('seat_management')


@owner_required
def revoke_invite(request, token):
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
            request,
            _("Einladung für {email} wurde widerrufen.").format(
                email=invitation.email)
        )
    else:
        messages.warning(
            request, _("Diese Einladung kann nicht widerrufen werden."))

    return redirect('seat_management')


@login_required
def employee_onboard(request):
    profile = request.user.userprofile
    template = 'profiles/employee_onboard.html'

    if profile.role not in UserProfile.EMPLOYEE_ROLES:
        return redirect('dashboard')

    # Only until onboarding is done (same check as OnboardingMiddleware).
    # This path stays open on a read-only account so a new employee can
    # finish signing up; afterwards it must not be a way around it.
    if profile.first_name:
        return redirect('dashboard')

    if request.method == "POST":
        profile_form = UserProfileForm(request.POST, instance=profile)

        if profile_form.is_valid():
            profile.save()

            messages.success(
                request,
                _("Ihr Konto wurde erfolgreich erstellt."))

            return redirect('dashboard')
    else:
        profile_form = UserProfileForm()

    context = {
        'profile_form': profile_form,
    }

    return render(request, template, context)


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
        role__in=UserProfile.EMPLOYEE_ROLES,
    )

    if not employee.is_active:
        messages.warning(
            request,
            _("{email} wurde bereits entfernt.").format(
                email=employee.user.email)
        )
        return redirect('seat_management')

    with transaction.atomic():
        employee.user.is_active = False
        employee.user.save()

        # A removed admin loses the admin role; if reactivated later,
        # they come back as staff.
        employee.is_active = False
        employee.role = UserProfile.Role.STAFF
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
        _("{email} wurde entfernt. Arbeitszeit- und Urlaubsdaten "
          "bleiben für Berichte erhalten.").format(email=employee.user.email)
    )
    return redirect('seat_management')


def _get_seat_employee(request, profile_id):
    """An active employee (staff or admin) of the owner's account."""
    return get_object_or_404(
        UserProfile,
        pk=profile_id,
        account=request.user.userprofile.account,
        role__in=UserProfile.EMPLOYEE_ROLES,
        is_active=True,
    )


@owner_required
def promote_admin(request, profile_id):
    """
    Makes an employee an admin. POST only. The owner must confirm that
    the person may see health data (sick leave) of the employees.
    """
    if request.method != "POST":
        return redirect('seat_management')

    profile = request.user.userprofile
    if not profile.account:
        return redirect('onboarding')

    employee = _get_seat_employee(request, profile_id)

    if not request.POST.get('confirm_health_data'):
        messages.error(
            request,
            _("Bitte bestätigen Sie, dass die Person Krankmeldungen der "
              "Mitarbeiter einsehen darf.")
        )
        return redirect('seat_management')

    try:
        services.promote_to_admin(
            employee,
            owner=profile,
            ip_address=_get_client_ip(request),
            user_agent=request.META.get('HTTP_USER_AGENT', ''),
        )
    except services.AdminRoleError as e:
        messages.error(request, str(e))
        return redirect('seat_management')

    messages.success(
        request,
        _("{email} ist jetzt Admin.").format(email=employee.user.email)
    )
    return redirect('seat_management')


@owner_required
def demote_admin(request, profile_id):
    """Turns an admin back into staff. POST only."""
    if request.method != "POST":
        return redirect('seat_management')

    if not request.user.userprofile.account:
        return redirect('onboarding')

    employee = _get_seat_employee(request, profile_id)

    try:
        services.demote_admin(employee)
    except services.AdminRoleError as e:
        messages.error(request, str(e))
        return redirect('seat_management')

    messages.success(
        request,
        _("{email} hat keine Admin-Rechte mehr.").format(
            email=employee.user.email)
    )
    return redirect('seat_management')
