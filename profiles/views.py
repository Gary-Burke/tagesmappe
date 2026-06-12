from business.views import owner_required
from business.forms import BusinessDetailsForm
from legal.forms import ConsentForm
from legal.models import LegalDocument, ConsentRecord
from billing.models import SubscriptionPlan
from .forms import UserProfileForm
from .models import UserProfile, Account, Invitation

from django.db import transaction
from django.utils import timezone
from django.conf import settings
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.decorators import login_required
from django.views.generic.edit import UpdateView
from django.views.generic.list import ListView

from django.shortcuts import render, get_object_or_404, redirect
from django.contrib import messages
from django.template.loader import render_to_string
from django.core.mail import send_mail
from django.urls import reverse
import logging
logger = logging.getLogger(__name__)


# Create your views here.


class PricingListView(ListView):

    model = SubscriptionPlan
    template_name = "profiles/pricing.html"
    context_object_name = "pricing_list"

    def get_queryset(self):
        queryset = SubscriptionPlan.objects.filter(is_active=True)

        return queryset.order_by("price_eur")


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
        business_details_form = BusinessDetailsForm(request.POST)

        if consent_form.is_valid() and business_details_form.is_valid():
            with transaction.atomic():
                ip_address = (
                    request.META.get('HTTP_X_FORWARDED_FOR',
                                     '').split(',')[0].strip()
                    or request.META.get('REMOTE_ADDR')
                )
                user_agent = request.META.get('HTTP_USER_AGENT', '')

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
                business.street_address = business.street_address.strip()
                business.house_number = business.house_number.strip()
                business.postal_code = business.postal_code.strip()
                business.city = business.city.strip()
                business.save()

            return redirect("index")

    else:
        consent_form = ConsentForm()
        business_details_form = BusinessDetailsForm()

    template = "profiles/onboarding.html"
    context = {
        "consent_form": consent_form,
        "business_details_form": business_details_form,
        "documents": documents,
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
    }
    return render(request, template, context)


class UserProfileUpdateView(LoginRequiredMixin, UpdateView):

    model = UserProfile
    form_class = UserProfileForm
    template_name = "profiles/userprofile.html"
    success_url = "/dashboard/"

    def form_valid(self, form):
        messages.success(self.request,
                         "Ihre Daten wurden aktualisiert.")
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

    # Guard: staff members cannot manage seats
    if profile.role != UserProfile.Role.OWNER:
        return redirect('dashboard')

    account = profile.account

    # Guard: no account linked (e.g. superuser without onboarding / data issue)
    if not account:
        return redirect('onboarding')

    staff = UserProfile.objects.filter(
        account=account,
        role=UserProfile.Role.STAFF,
    ).select_related('user').order_by('last_name', 'first_name')

    pending_invites = Invitation.objects.filter(
        account=account,
        status=Invitation.Status.PENDING,
    ).order_by('-created_at')

    staff_count = staff.count()
    # During trial there is no subscription plan — no seat limit applies
    max_seats = (
        account.subscription_plan.max_seats
        if account.subscription_plan
        else None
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

        # Guard: email already belongs to someone on this account
        if UserProfile.objects.filter(
                account=account, user__email=email).exists():
            messages.error(
                request,
                "Diese E-Mail-Adresse ist bereits mit Ihrem Konto verknüpft."
            )
            return redirect('seat_management')

        # Guard: a pending invite for this email already exists on this account
        already_invited = Invitation.objects.filter(
            account=account,
            email=email,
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

        subject = f"Einladung zu Tagesmappe – {business_name}"
        message = render_to_string('profiles/emails/invite_email.txt', {
            'invite_url': invite_url,
            'business_name': business_name,
            'inviter_name': inviter_name,
            'expires_days': 7,
        })

        try:
            send_mail(subject, message, settings.DEFAULT_FROM_EMAIL, [email])
        except Exception:
            invitation.delete()
            messages.error(
                request,
                "Die Einladung konnte nicht gesendet werden. Bitte versuchen Sie es erneut."  # noqa
            )
            return redirect('seat_management')

        messages.success(request, f"Einladung an {email} wurde gesendet.")
        return redirect('seat_management')

    context = {
        'staff': staff,
        'pending_invites': pending_invites,
        'staff_count': staff_count,
        'max_seats': max_seats,
        'seats_available': seats_available,
    }
    return render(request, 'profiles/seat_management.html', context)


@login_required
def revoke_invite(request, token):
    """Revokes a pending invitation. POST only."""
    if request.method != "POST":
        return redirect('seat_management')

    profile = request.user.userprofile

    if profile.role != UserProfile.Role.OWNER:
        return redirect('dashboard')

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

        if consent_form.is_valid():
            with transaction.atomic():
                ip_address = (
                    request.META.get('HTTP_X_FORWARDED_FOR',
                                     '').split(',')[0].strip()
                    or request.META.get('REMOTE_ADDR')
                )
                user_agent = request.META.get('HTTP_USER_AGENT', '')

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

    return render(request, 'profiles/employee_consent.html', {
        'consent_form': consent_form,
        'documents': documents,
        'documents_unavailable': False,
    })
