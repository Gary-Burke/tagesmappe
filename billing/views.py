# billing/views.py
import stripe
import json
import logging
import datetime
from django.utils import timezone

from django.http import JsonResponse
from django.shortcuts import render, redirect
from django.conf import settings
from django.urls import reverse
from django.db import transaction
from django.contrib import messages
from django.utils.translation import gettext as _

from django_ratelimit.decorators import ratelimit

from .models import SubscriptionPlan
from .utils import (
    get_plan_from_subscription,
    send_order_confirm_email,
    send_subscription_cancelled_email,
    is_eu_address,
    reject_non_eu_checkout,
    subscription_has_ended,
)

from profiles.models import Account
from business.utils import owner_required

logger = logging.getLogger(__name__)
client = stripe.StripeClient(settings.STRIPE_SECRET_KEY)


@owner_required
@ratelimit(key='user', rate='10/m', method='POST', block=True)
def billing(request):
    """
    Create Checkout Session Stripe
    """
    account = request.user.userprofile.account
    # An owner who hasn't finished onboarding has no account to bill yet
    if not account:
        return redirect("onboarding")

    if request.method == "POST":
        try:
            data = json.loads(request.body)
        except json.JSONDecodeError:
            return JsonResponse({"error": "Invalid JSON"}, status=400)

        price_id = data.get("price_id")
        if not price_id:
            return JsonResponse({"error": "Missing price_id"}, status=400)

        # Validate the price_id is actually one of ours
        valid_price_ids = set(
            SubscriptionPlan.objects.filter(is_active=True)
            .values_list("stripe_price_id", flat=True)
        )
        if price_id not in valid_price_ids:
            return JsonResponse({"error": "Invalid plan"}, status=400)

        # Drives the Checkout page language and, via the customer's
        # preferred_locales, the language of Stripe invoices and emails.
        language = request.user.userprofile.preferred_language
        business_details = getattr(account, 'business_details', None)
        local_tax_id = (
            business_details.local_tax_id.strip()
            if business_details and business_details.local_tax_id else None
        )
        custom_fields = (
            [{"name": "Steuernummer", "value": local_tax_id}]
            if local_tax_id else []
        )

        if account.account_status in (
            Account.Status.ACTIVE, Account.Status.GRACE,
            Account.Status.CANCELLED,
        ):
            return JsonResponse(
                {"error": "Sie haben bereits ein aktives Abonnement."},
                status=400,
            )

        # Create Stripe Customer once per account
        if not account.stripe_customer_id:
            # Lock the row so two concurrent checkout attempts (double
            # click, two open tabs) can't each create a separate Stripe
            # customer and race to save their own ID onto the account.
            # This briefly holds the row lock across one Stripe API call,
            # but it only happens once per account (the very first time
            # they check out), so the trade-off is worth the safety here.
            with transaction.atomic():
                account = Account.objects.select_for_update().get(
                    pk=account.pk)

                if not account.stripe_customer_id:
                    customer_params = {
                        "email": request.user.email,
                        "preferred_locales": [language],
                        "invoice_settings": {
                            "custom_fields": custom_fields
                        },
                        "metadata": {
                            "account_id": account.id,
                        }
                    }
                    try:
                        customer = client.v1.customers.create(
                            params=customer_params)
                    except stripe.StripeError as e:
                        logger.error(
                            f"Stripe customer creation failed for account {account.id}: {e}")  # noqa
                        return JsonResponse(
                            {"error": "Payment provider error. Please try again."},  # noqa
                            status=502,
                        )
                    account.stripe_customer_id = customer.id
                    account.save()
        else:
            # Customer already exists in Stripe — keep the invoice
            # custom field in sync in case local_tax_id was added or
            # changed on BusinessDetails after the customer was created.
            try:
                client.v1.customers.update(
                    account.stripe_customer_id,
                    params={
                        "preferred_locales": [language],
                        "invoice_settings": {"custom_fields": custom_fields},
                    },
                )
            except stripe.StripeError as e:
                logger.error(
                    f"Stripe customer update failed for account {account.id}: {e}")  # noqa

        # Expire this customer's other open Checkout Sessions (another
        # tab, an earlier visit). Each stays payable for 24 hours, and
        # paying a second one starts a second subscription that Stripe
        # bills but the account never tracks.
        try:
            open_sessions = client.v1.checkout.sessions.list(params={
                "customer": account.stripe_customer_id,
                "status": "open",
            })
            for open_session in open_sessions.auto_paging_iter():
                client.v1.checkout.sessions.expire(open_session.id)
        except stripe.StripeError as e:
            logger.error(
                f"Could not expire open checkout sessions for account {account.id}: {e}")  # noqa

        try:
            session = client.v1.checkout.sessions.create(params={
                'customer': account.stripe_customer_id,
                'client_reference_id': str(account.id),
                'mode': 'subscription',
                'ui_mode': 'embedded_page',
                'return_url':  request.build_absolute_uri("/billing/complete/") + "?session_id={CHECKOUT_SESSION_ID}",  # noqa
                'locale': language,
                'line_items': [{
                    'price': price_id,
                    'quantity': 1
                }],
                'automatic_tax': {'enabled': True},
                'billing_address_collection': 'required',
                'customer_update': {'address': 'auto', 'name': 'auto'},
                'tax_id_collection': {'enabled': True, 'required': 'never'},
                'name_collection': {
                    'business': {'enabled': True, 'optional': False}
                    },
                },
            )
        except stripe.StripeError as e:
            logger.error(
                f"Stripe checkout session creation failed for account {account.id}: {e}")  # noqa
            return JsonResponse(
                {"error": "Payment provider error. Please try again."},
                status=502,
            )
        return JsonResponse({"clientSecret": session.client_secret})

    subscription_plan = request.GET.get("subscription_plan")
    # Get all plan_keys from model that are Active
    ALLOWED_PLANS = set(
        SubscriptionPlan.objects.filter(is_active=True).values_list(
            "plan_key", flat=True))

    if subscription_plan not in ALLOWED_PLANS:
        return redirect("pricing")

    plan = SubscriptionPlan.objects.filter(
        plan_key=subscription_plan, is_active=True).first()
    if not plan:
        return redirect("pricing")

    template = "billing/checkout.html"
    context = {
        "STRIPE_PUBLIC_KEY": settings.STRIPE_PUBLIC_KEY,
        "price_id": plan.stripe_price_id,
    }
    return render(request, template, context)


@owner_required
def complete(request):
    session_id = request.GET.get('session_id')
    if not session_id:
        return redirect('pricing')
    account = request.user.userprofile.account
    if not account:
        return redirect('onboarding')
    try:
        session = client.v1.checkout.sessions.retrieve(session_id)
    except stripe.StripeError:
        return redirect('pricing')
    # Verify this session belongs to the current user's account before
    # anything of it is used or shown (status, customer email)
    if session.client_reference_id != str(account.id):
        logger.warning(
            f"Session/account mismatch: user {request.user.id}'s account "
            f"is {account.id}, but session client_reference_id is "
            f"{session.client_reference_id}"
        )
        return redirect('pricing')
    if session.status == 'complete':
        should_send_email = False

        try:
            with transaction.atomic():
                # Same row lock as handle_checkout_complete() in
                # webhooks.py — whichever of the two gets there first
                # handles the checkout, the other then finds it done, so
                # we never double-activate, double-reject, or double-send
                # an email.
                account = Account.objects.select_for_update().get(
                    pk=account.pk)

                # Only TRIAL and LOCKED accounts can check out (see
                # billing()). Any other status: the webhook already
                # handled this checkout, or an old return URL was opened
                # again (browser history, a restored tab).
                if account.account_status in (
                    Account.Status.TRIAL, Account.Status.LOCKED,
                ):
                    if not is_eu_address(session):
                        logger.warning(
                            f"Rejected non-EU checkout for account {account.id}"  # noqa
                        )
                        account.account_status = Account.Status.LOCKED
                        account.locked_at = timezone.now()
                        account.save()
                        messages.error(
                            request,
                            _("Dieser Dienst ist aktuell nur für Unternehmen "
                              "mit Sitz in der EU verfügbar. Ihre "
                              "Zahlung wurde storniert und erstattet.")
                        )
                        # Runs under the row lock so a concurrent webhook
                        # waits, then finds the subscription cancelled.
                        reject_non_eu_checkout(session, account)
                    elif subscription_has_ended(session.subscription):
                        # An old return URL, opened again after the
                        # subscription ended: nothing is paid any more.
                        logger.warning(
                            f"Checkout for account {account.id} not "
                            f"activated: subscription "
                            f"{session.subscription} has ended"
                        )
                    else:
                        account.stripe_customer_id = session.customer
                        account.stripe_subscription_id = session.subscription
                        account.account_status = Account.Status.ACTIVE
                        account.locked_at = None  # reactivated: not locked
                        account.subscription_start_date = datetime.datetime.fromtimestamp(  # noqa
                            session.created, tz=datetime.timezone.utc
                        )  # Get timestamp directly from the Stripe session
                        plan = get_plan_from_subscription(session.subscription)
                        if plan:
                            account.subscription_plan = plan
                        account.save()
                        should_send_email = True
        except Exception as e:
            logger.error(
                f"Error updating account after checkout for user {request.user.id}: {e}")  # noqa

        if should_send_email:
            try:
                send_order_confirm_email(account)
            except Exception as e:
                logger.error(
                    f"Failed to send confirmation email for account {account.id}: {e}",  # noqa
                    exc_info=True,
                )
    template = "billing/complete.html"
    context = {
        "status": session.status,
        "customer_email": session.customer_details.email if session.customer_details else None,  # noqa
    }
    return render(request, template, context)


@owner_required
def billing_portal(request):
    """
    Creates a fresh Stripe Billing Portal session for this account's
    Stripe customer and redirects there. Portal sessions can't be
    reused or hardcoded — Stripe requires a new session.create() call
    per visit, which is why this can't just be a static link like the
    old test-mode URL was.
    """
    account = request.user.userprofile.account

    if not account or not account.stripe_customer_id:
        messages.error(
            request,
            _("Für Ihr Konto wurde noch kein Stripe-Kunde angelegt.")
        )
        return redirect("account_settings")

    try:
        session = client.v1.billing_portal.sessions.create(params={
            "customer": account.stripe_customer_id,
            "return_url": request.build_absolute_uri(
                reverse("account_settings")),
        })
    except stripe.StripeError as e:
        logger.error(
            f"Stripe billing portal session creation failed for account {account.id}: {e}")  # noqa
        messages.error(
            request,
            _("Das Kundenportal konnte nicht geöffnet werden. Bitte "
              "versuchen Sie es erneut oder kontaktieren Sie den Support.")
        )
        return redirect("account_settings")

    return redirect(session.url)


@owner_required
def cancel_subscription(request):
    """
    Cancels the user's subscription at period end.
    User retains access until the current billing period expires.
    Allowed from ACTIVE or GRACE: in both cases Stripe still has a live
    subscription that can be told to stop renewing. GRACE only means the
    last payment attempt failed — it doesn't mean there's nothing left to
    cancel, so blocking it there just traps the customer.
    """
    if request.method != "POST":
        return redirect("account_settings")
    account = request.user.userprofile.account
    if not account:
        return redirect("onboarding")
    should_send_email = False
    with transaction.atomic():
        # Locks the row against a concurrent customer.subscription.updated
        # webhook (or a second click) touching the same account.
        account = Account.objects.select_for_update().get(pk=account.pk)
        # Guard: only accounts with a subscription still running on
        # Stripe's side can be cancelled
        if account.account_status not in (
            Account.Status.ACTIVE, Account.Status.GRACE
        ):
            messages.error(request, _("Kein aktives Abonnement gefunden."))
            return redirect("account_settings")
        if not account.stripe_subscription_id:
            messages.error(request, _("Kein Stripe-Abonnement verknüpft."))
            return redirect("account_settings")
        try:
            # Tell Stripe to cancel at period end — not immediately
            client.v1.subscriptions.update(
                account.stripe_subscription_id,
                params={"cancel_at_period_end": True}
            )
            # current_period_end is NOT re-read from this response:
            # cancel_at_period_end=True doesn't move the period end, it
            # only stops renewal, so the value already on `account`
            # (set by invoice.paid) is still accurate and unaffected by
            # this call.
            account.account_status = Account.Status.CANCELLED
            account.save()
            should_send_email = True

            if account.current_period_end:
                messages.success(
                    request,
                    _(
                        "Ihr Abonnement wurde gekündigt. "
                        "Sie haben bis zum %(date)s "
                        "weiterhin Zugang zu Tagesmappe."
                    ) % {
                        "date": account.current_period_end.strftime(
                            "%d.%m.%Y"),
                    }
                )
            else:
                messages.success(
                    request,
                    _(
                        "Ihr Abonnement wurde gekündigt. Sie haben bis zum "
                        "Ende des aktuellen Abrechnungszeitraums weiterhin "
                        "Zugang zu Tagesmappe."
                    )
                )

        except stripe.StripeError as e:
            logger.error(
                f"Stripe error during cancellation for account {account.id}: {e}")  # noqa
            messages.error(
                request,
                _(
                    "Bei der Kündigung ist ein Fehler aufgetreten. "
                    "Bitte versuchen Sie es erneut oder kontaktieren "
                    "Sie den Support."
                )
            )
    if should_send_email:
        try:
            send_subscription_cancelled_email(account)
        except Exception as e:
            logger.error(
                f"Failed to send subscription cancelled email for account {account.id}: {e}",  # noqa
                exc_info=True,
            )
    return redirect("account_settings")


@owner_required
def change_plan(request):
    """
    Switches an existing subscriber to a different plan (upgrade or
    downgrade) by updating their existing Stripe subscription directly
    — not by creating a new Checkout Session. Checkout always creates a
    brand-new subscription, which is what caused the double-subscription
    bug: an existing subscriber going through billing() again ended up
    with two live subscriptions instead of one changed one.
    Expects a POST with a `plan_key` field — resolved to a price_id
    server-side, matching how billing()'s own GET already works. The
    client never needs to know a Stripe price ID for this.
    Note: this view intentionally does NOT write account.subscription_
    plan or account.current_period_end itself. The
    customer.subscription.updated webhook (handle_subscription_updated
    in webhooks.py) already does that when Stripe confirms the price
    change, so there's a short delay (typically a second or two) before
    the account row reflects the new plan. Writing it here too would
    reintroduce the same kind of duplicate-write race that was removed
    from the checkout flow.
    """
    if request.method != "POST":
        return redirect("account_settings")
    plan_key = request.POST.get("plan_key")
    if not plan_key:
        messages.error(request, _("Kein Plan ausgewählt."))
        return redirect("account_settings")
    new_plan = SubscriptionPlan.objects.filter(
        plan_key=plan_key, is_active=True).first()
    if not new_plan:
        messages.error(request, _("Ungültiger Plan."))
        return redirect("account_settings")
    price_id = new_plan.stripe_price_id
    account = request.user.userprofile.account
    if not account:
        return redirect("onboarding")
    with transaction.atomic():
        # Locks the row against a concurrent webhook or a second click.
        account = Account.objects.select_for_update().get(pk=account.pk)
        # Same precondition as cancel_subscription, plus CANCELLED:
        # a CANCELLED account still has a live Stripe subscription
        # (cancel_at_period_end=True, but not yet ended) — it should be
        # modified/resumed here rather than sent through billing()'s
        # new-Checkout-Session flow, which would create a second,
        # independent subscription.
        if account.account_status not in (
            Account.Status.ACTIVE, Account.Status.GRACE,
            Account.Status.CANCELLED,
        ):
            messages.error(request, _("Kein aktives Abonnement gefunden."))
            return redirect("account_settings")
        if not account.stripe_subscription_id:
            messages.error(request, _("Kein Stripe-Abonnement verknüpft."))
            return redirect("account_settings")
        is_resuming = account.account_status == Account.Status.CANCELLED
        # No-op guard: already on this plan. Skipped for CANCELLED —
        # picking the same plan there still needs to resume the
        # subscription, so it must fall through to the Stripe call
        # below rather than stopping here.
        if (
            not is_resuming
            and account.subscription_plan
            and account.subscription_plan.stripe_price_id == price_id
        ):
            messages.info(request, _("Sie nutzen diesen Plan bereits."))
            return redirect("account_settings")
        # Seat check — blocks the switch if there are more active staff
        # than the target plan allows. Applies uniformly to upgrades and
        # downgrades; it just never fires in practice on a genuine
        # upgrade, so no separate "is this a downgrade" branch is needed.
        # Open invitations reserve a seat (as in seat_management), or a
        # downgrade would leave room for them to be accepted over the
        # new limit.
        active_seat_count = account.active_staff_count()
        open_invitation_count = account.open_invitation_count()
        if active_seat_count + open_invitation_count > new_plan.max_seats:
            params = {
                "plan_name": new_plan.display_name,
                "max_seats": new_plan.max_seats,
                "active_seats": active_seat_count,
                "open_invitations": open_invitation_count,
            }
            if open_invitation_count:
                error = _(
                    'Der Plan "%(plan_name)s" unterstützt maximal '
                    '%(max_seats)s Nutzer, Sie haben aktuell '
                    '%(active_seats)s aktive Nutzer und '
                    '%(open_invitations)s offene Einladungen. Bitte '
                    'deaktivieren Sie zunächst Nutzer oder widerrufen Sie '
                    'Einladungen, bevor Sie herabstufen.'
                ) % params
            else:
                error = _(
                    'Der Plan "%(plan_name)s" unterstützt maximal '
                    '%(max_seats)s Nutzer, Sie haben aktuell '
                    '%(active_seats)s aktive Nutzer. Bitte deaktivieren '
                    'Sie zunächst Nutzer, bevor Sie herabstufen.'
                ) % params
            messages.error(request, error)
            return redirect("account_settings")
        try:
            subscription = client.v1.subscriptions.retrieve(
                account.stripe_subscription_id)
            subscription_item_id = subscription.items.data[0].id
            client.v1.subscriptions.update(
                account.stripe_subscription_id,
                params={
                    "items": [{
                        "id": subscription_item_id,
                        "price": price_id,
                    }],
                    "proration_behavior": "create_prorations",
                    # Always sent, not just for CANCELLED: a no-op for
                    # ACTIVE/GRACE (already False), but this is what
                    # actually resumes a CANCELLED subscription. Keeping
                    # it unconditional avoids a separate code path per
                    # status. handle_subscription_updated already flips
                    # account_status back to ACTIVE when it sees this
                    # change — no new webhook code needed.
                    "cancel_at_period_end": False,
                },
            )
        except stripe.StripeError as e:
            logger.error(
                f"Stripe error changing plan for account {account.id}: {e}")
            messages.error(
                request,
                _(
                    "Bei der Planänderung ist ein Fehler aufgetreten. "
                    "Bitte versuchen Sie es erneut oder kontaktieren Sie den Support."  # noqa
                )
            )
            return redirect("account_settings")
        except (AttributeError, IndexError):
            logger.error(
                f"Could not read subscription item for account {account.id} "
                f"during plan change")
            messages.error(
                request,
                _(
                    "Bei der Planänderung ist ein Fehler aufgetreten. "
                    "Bitte kontaktieren Sie den Support."
                )
            )
            return redirect("account_settings")
    if is_resuming:
        messages.success(
            request,
            _(
                'Ihr Abonnement wurde reaktiviert und auf "%(plan_name)s" '
                'eingestellt. Etwaige Gutschriften oder zusätzliche Kosten '
                'werden auf Ihrer nächsten Rechnung berücksichtigt.'
            ) % {"plan_name": new_plan.display_name}
        )
    else:
        messages.success(
            request,
            _(
                'Ihr Plan wurde auf "%(plan_name)s" geändert. Etwaige '
                'Gutschriften oder zusätzliche Kosten werden auf Ihrer '
                'nächsten Rechnung berücksichtigt.'
            ) % {"plan_name": new_plan.display_name}
        )
    return redirect("dashboard")
