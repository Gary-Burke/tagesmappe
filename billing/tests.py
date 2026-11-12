# billing/tests.py

import hashlib
import hmac
import json
import time
from datetime import datetime, timedelta, timezone as dt_timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import stripe
from django.contrib.auth.models import User
from django.conf import settings
from django.core import mail
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from business.models import BusinessDetails
from profiles.models import Account, Invitation, UserProfile

from .models import SubscriptionPlan
from .utils import (
    get_plan_from_subscription,
    is_eu_address,
    reject_non_eu_checkout,
    send_access_ended_email,
    send_non_eu_billing_rejected_email,
    send_order_confirm_email,
    send_payment_failed_email,
    send_subscription_cancelled_email,
    send_subscription_reactivated_email,
    send_subscription_updated_email,
    subscription_has_ended,
    sync_customer_locale,
    sync_customer_tax_id,
)
from .webhooks import (
    handle_checkout_complete,
    handle_invoice_paid,
    handle_payment_failed,
    handle_subscription_deleted,
    handle_subscription_updated,
    handle_tax_id_updated,
)


FAST_TEST_SETTINGS = override_settings(
    PASSWORD_HASHERS=[
        "django.contrib.auth.hashers.MD5PasswordHasher",
    ],
    SECURE_SSL_REDIRECT=False,
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    DEFAULT_FROM_EMAIL="no-reply@example.com",
    SITE_URL="https://example.com",
    STRIPE_PUBLIC_KEY="pk_test",
    STRIPE_SECRET_KEY="sk_test",
    STRIPE_WH_SECRET="whsec_test",
)

TAX_ID = "12/345/67890"
TAX_ID_FIELDS = [{"name": "Steuernummer", "value": TAX_ID}]


def stripe_subscription_payload(
    *,
    subscription_id="sub_test",
    item_id="si_test",
    price_id="price_micro",
    period_end=1_790_000_000,
    cancel_at_period_end=False,
):
    """A subscription as Stripe sends it in JSON, for real Stripe objects."""
    return {
        "id": subscription_id,
        "object": "subscription",
        "cancel_at_period_end": cancel_at_period_end,
        "items": {
            "object": "list",
            "data": [{
                "id": item_id,
                "object": "subscription_item",
                "current_period_end": period_end,
                "price": {"id": price_id, "object": "price"},
            }],
        },
    }


class AttrDict(dict):
    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc


class BillingTestMixin:
    password = "test-password"

    def make_plan(
        self,
        *,
        plan_key="micro",
        display_name=None,
        price="9.00",
        max_seats=3,
        max_admins=0,
        stripe_price_id=None,
        is_active=True,
    ):
        return SubscriptionPlan.objects.create(
            plan_key=plan_key,
            display_name=display_name or plan_key.title(),
            price_eur=price,
            max_seats=max_seats,
            max_admins=max_admins,
            stripe_price_id=stripe_price_id or f"price_{plan_key}",
            is_active=is_active,
        )

    def make_account(
        self,
        *,
        plan=None,
        status=Account.Status.ACTIVE,
        stripe_customer_id="cus_test",
        stripe_subscription_id="sub_test",
        current_period_end=None,
        business_name="Test GmbH",
        local_tax_id=TAX_ID,
    ):
        account = Account.objects.create(
            subscription_plan=plan,
            account_status=status,
            stripe_customer_id=stripe_customer_id,
            stripe_subscription_id=stripe_subscription_id,
            subscription_start_date=timezone.now(),
            current_period_end=(
                current_period_end or timezone.now() + timedelta(days=30)
            ),
        )
        BusinessDetails.objects.create(
            account=account,
            name=business_name,
            local_tax_id=local_tax_id,
            country="DE",
        )
        return account

    def make_user_profile(
        self,
        username,
        *,
        account=None,
        role=UserProfile.Role.OWNER,
        email=None,
        first_name="Ada",
        last_name="Lovelace",
        has_consented=True,
        is_active=True,
        preferred_language="de",
    ):
        user = User.objects.create_user(
            username=username,
            email=email or f"{username}@example.com",
            password=self.password,
            first_name=first_name,
            last_name=last_name,
            is_active=is_active,
        )
        profile = user.userprofile
        profile.account = account
        profile.role = role
        profile.first_name = first_name
        profile.last_name = last_name
        profile.subdivision = "BE"
        profile.has_consented = has_consented
        profile.is_active = is_active
        profile.preferred_language = preferred_language
        profile.save()
        return user, profile

    def login(self, user):
        self.client.force_login(user)

    def stripe_subscription_dict(self, price_id):
        return {
            "items": {
                "data": [
                    {
                        "price": {
                            "id": price_id,
                        },
                    },
                ],
            },
        }

    def stripe_subscription_object(
        self,
        *,
        subscription_id="sub_test",
        price_id="price_micro",
        item_id="si_test",
        period_end=None,
        cancel_at_period_end=False,
    ):
        period_end = period_end or int(
            (timezone.now() + timedelta(days=30)).timestamp()
        )
        return SimpleNamespace(
            id=subscription_id,
            cancel_at_period_end=cancel_at_period_end,
            items=SimpleNamespace(
                data=[
                    SimpleNamespace(
                        id=item_id,
                        price=SimpleNamespace(id=price_id),
                        current_period_end=period_end,
                    )
                ]
            ),
        )

    def make_session(
        self,
        *,
        customer="cus_completed",
        subscription="sub_completed",
        country="DE",
        account_id=None,
        status="complete",
    ):
        return SimpleNamespace(
            status=status,
            customer=customer,
            subscription=subscription,
            client_reference_id=(
                str(account_id) if account_id is not None else None
            ),
            created=1_700_000_000,
            customer_details=SimpleNamespace(
                email="customer@example.com",
                address=SimpleNamespace(country=country),
            ),
        )

    def make_refundable_invoice(self, payment_intent_id="pi_test"):
        """Shape returned by invoices.retrieve(expand=payments...)."""
        return SimpleNamespace(
            payments=SimpleNamespace(
                data=[
                    SimpleNamespace(
                        payment=SimpleNamespace(
                            type="payment_intent",
                            payment_intent=SimpleNamespace(
                                id=payment_intent_id),
                        )
                    )
                ]
            )
        )

    def mock_non_eu_stripe(self, utils_client, payment_intent_id="pi_test"):  # noqa
        utils_client.v1.subscriptions.retrieve.return_value = (
            SimpleNamespace(status="active", latest_invoice="in_test")
        )
        utils_client.v1.invoices.retrieve.return_value = (
            self.make_refundable_invoice(payment_intent_id)
        )


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------

@FAST_TEST_SETTINGS
class SubscriptionPlanModelTests(BillingTestMixin, TestCase):
    def test_subscription_plan_string_includes_display_name_and_key(self):
        plan = self.make_plan(plan_key="micro", display_name="Micro")

        self.assertEqual(str(plan), "Micro (micro)")

    def test_only_the_small_plan_is_recommended(self):
        small = self.make_plan(plan_key="small")
        plus = self.make_plan(plan_key="plus")

        self.assertTrue(small.is_recommended)
        self.assertFalse(plus.is_recommended)

    def test_pricing_summary_uses_the_cheapest_and_largest_active_plans(self):
        self.make_plan(plan_key="small", price="20.00", max_seats=10)
        self.make_plan(plan_key="micro", price="12.00", max_seats=5)
        self.make_plan(plan_key="premium", price="90.00", max_seats=50)
        self.make_plan(
            plan_key="plus", price="5.00", max_seats=99, is_active=False)

        summary = SubscriptionPlan.pricing_summary()

        self.assertEqual(summary.entry_price, Decimal("12.00"))
        self.assertEqual(summary.entry_seats, 5)
        self.assertEqual(summary.max_seats, 50)

    def test_pricing_summary_is_none_without_active_plans(self):
        self.make_plan(plan_key="micro", is_active=False)

        self.assertIsNone(SubscriptionPlan.pricing_summary())


# ---------------------------------------------------------------------------
# billing/utils.py
# ---------------------------------------------------------------------------

@FAST_TEST_SETTINGS
class BillingUtilityTests(BillingTestMixin, TestCase):
    @patch("billing.utils.client")
    def test_get_plan_from_subscription_resolves_plan_by_stripe_price(
        self,
        stripe_client,
    ):
        plan = self.make_plan(stripe_price_id="price_small")
        stripe_client.v1.subscriptions.retrieve.return_value = (
            self.stripe_subscription_dict("price_small")
        )

        result = get_plan_from_subscription("sub_123")

        self.assertEqual(result, plan)
        stripe_client.v1.subscriptions.retrieve.assert_called_once_with(
            "sub_123"
        )

    @patch("billing.utils.client")
    def test_get_plan_from_subscription_returns_none_on_stripe_error(
        self,
        stripe_client,
    ):
        stripe_client.v1.subscriptions.retrieve.side_effect = (
            stripe.StripeError("boom")
        )

        self.assertIsNone(get_plan_from_subscription("sub_123"))

    @patch("billing.utils.client")
    def test_get_plan_from_subscription_returns_none_for_malformed_subscription(  # noqa
        self,
        stripe_client,
    ):
        stripe_client.v1.subscriptions.retrieve.return_value = {"items": {}}

        self.assertIsNone(get_plan_from_subscription("sub_123"))

    @patch("billing.utils.client")
    def test_subscription_has_ended_only_for_terminal_statuses(
        self,
        stripe_client,
    ):
        statuses = {
            "canceled": True,
            "incomplete_expired": True,
            "active": False,
            "trialing": False,
            "past_due": False,
            "incomplete": False,
        }
        for status, ended in statuses.items():
            with self.subTest(status=status):
                stripe_client.v1.subscriptions.retrieve.return_value = (
                    SimpleNamespace(status=status))

                self.assertIs(subscription_has_ended("sub_123"), ended)

    @patch("billing.utils.client")
    def test_subscription_has_ended_raises_stripe_error(self, stripe_client):
        # Not swallowed: the webhook returns 500 so Stripe retries.
        stripe_client.v1.subscriptions.retrieve.side_effect = (
            stripe.StripeError("boom"))

        with self.assertRaises(stripe.StripeError):
            subscription_has_ended("sub_123")

    @patch("billing.utils.client")
    def test_get_plan_from_subscription_returns_none_for_unknown_price(
        self,
        stripe_client,
    ):
        stripe_client.v1.subscriptions.retrieve.return_value = (
            self.stripe_subscription_dict("price_unknown")
        )

        self.assertIsNone(get_plan_from_subscription("sub_123"))

    def test_account_email_helpers_send_to_owner_profile(self):
        plan = self.make_plan()
        account = self.make_account(plan=plan)
        self.make_user_profile(
            "email-owner",
            account=account,
            role=UserProfile.Role.OWNER,
            email="owner@example.com",
            preferred_language="en",
        )

        send_order_confirm_email(account)
        send_payment_failed_email(account)
        send_subscription_updated_email(account)
        send_access_ended_email(account)
        send_subscription_reactivated_email(account)
        send_subscription_cancelled_email(account)
        send_non_eu_billing_rejected_email(account)

        self.assertEqual(len(mail.outbox), 7)
        self.assertTrue(
            all(message.to == ["owner@example.com"] for message in mail.outbox)
        )

    def test_account_emails_declare_the_owners_language(self):
        # <html lang> tells screen readers which language to read it in
        account = self.make_account(plan=self.make_plan())
        _, owner = self.make_user_profile(
            "lang-owner",
            account=account,
            role=UserProfile.Role.OWNER,
        )

        for language in ("de", "en"):
            owner.preferred_language = language
            owner.save(update_fields=["preferred_language"])
            mail.outbox = []

            send_order_confirm_email(account)
            send_payment_failed_email(account)
            send_subscription_updated_email(account)
            send_access_ended_email(account)
            send_subscription_reactivated_email(account)
            send_subscription_cancelled_email(account)
            send_non_eu_billing_rejected_email(account)

            self.assertEqual(len(mail.outbox), 7)
            for message in mail.outbox:
                with self.subTest(language=language, subject=message.subject):
                    self.assertIn(
                        f'<html lang="{language}">',
                        message.alternatives[0][0])

    def test_sent_email_is_logged_by_profile_not_address(self):
        # INFO lines go to the production logs: no email addresses
        account = self.make_account(plan=self.make_plan())
        _, owner = self.make_user_profile(
            "log-owner",
            account=account,
            role=UserProfile.Role.OWNER,
            email="log-owner@example.com",
        )

        with self.assertLogs("billing.utils", level="INFO") as logs:
            send_order_confirm_email(account)

        output = "\n".join(logs.output)
        self.assertIn(f"email sent to profile {owner.pk}", output)
        self.assertNotIn("log-owner@example.com", output)

    def test_access_ended_email_explains_read_only_and_self_service_export(
        self,
    ):
        account = self.make_account(plan=self.make_plan())
        self.make_user_profile(
            "ended-owner",
            account=account,
            role=UserProfile.Role.OWNER,
            email="owner@example.com",
            preferred_language="de",
        )

        send_access_ended_email(account)

        message = mail.outbox[0]
        html = message.alternatives[0][0]
        export_link = f"{settings.SITE_URL}{reverse('account_settings')}"
        for body in (message.body, html):
            self.assertIn("schreibgeschützt", body)
            self.assertIn(export_link, body)
            self.assertIn(f"{settings.LOCKED_PERIOD_DAYS} Tagen", body)
            # no manual "request a copy by email" any more
            self.assertNotIn("anfordern", body)

    def test_account_email_helpers_skip_accounts_without_owner(self):
        plan = self.make_plan()
        account = self.make_account(plan=plan)
        self.make_user_profile(
            "email-staff",
            account=account,
            role=UserProfile.Role.STAFF,
            email="staff@example.com",
        )

        send_order_confirm_email(account)

        self.assertEqual(mail.outbox, [])

    def test_is_eu_address(self):
        for country in ("DE", "FR", "AT", "SK"):
            with self.subTest(country=country):
                self.assertTrue(
                    is_eu_address(self.make_session(country=country)))
        for country in ("US", "CH", "GB", "NO"):
            with self.subTest(country=country):
                self.assertFalse(
                    is_eu_address(self.make_session(country=country)))

    def test_is_eu_address_false_when_details_missing(self):
        no_details = SimpleNamespace(customer_details=None)
        no_address = SimpleNamespace(
            customer_details=SimpleNamespace(address=None))
        no_country = SimpleNamespace(
            customer_details=SimpleNamespace(address=SimpleNamespace()))

        self.assertFalse(is_eu_address(no_details))
        self.assertFalse(is_eu_address(no_address))
        self.assertFalse(is_eu_address(no_country))


@FAST_TEST_SETTINGS
class RejectNonEuCheckoutTests(BillingTestMixin, TestCase):
    def setUp(self):
        self.account = self.make_account(
            status=Account.Status.LOCKED,
            stripe_customer_id="cus_nonde",
            stripe_subscription_id=None,
        )
        self.make_user_profile(
            "reject-util-owner",
            account=self.account,
            email="reject-util@example.com",
        )
        self.session = self.make_session(
            customer="cus_nonde", subscription="sub_nonde", country="US")

    @patch("billing.utils.client")
    def test_cancels_subscription_refunds_payment_and_emails_owner(
        self,
        stripe_client,
    ):
        self.mock_non_eu_stripe(stripe_client)

        reject_non_eu_checkout(self.session, self.account)

        stripe_client.v1.subscriptions.cancel.assert_called_once_with(
            "sub_nonde")
        stripe_client.v1.invoices.retrieve.assert_called_once_with(
            "in_test",
            params={"expand": ["payments.data.payment.payment_intent"]},
        )
        stripe_client.v1.refunds.create.assert_called_once_with(
            params={"payment_intent": "pi_test"}
        )
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["reject-util@example.com"])

    @patch("billing.utils.client")
    def test_skips_refund_when_subscription_has_no_invoice(
        self,
        stripe_client,
    ):
        stripe_client.v1.subscriptions.retrieve.return_value = (
            SimpleNamespace(status="active", latest_invoice=None)
        )

        reject_non_eu_checkout(self.session, self.account)

        stripe_client.v1.subscriptions.cancel.assert_called_once()
        stripe_client.v1.invoices.retrieve.assert_not_called()
        stripe_client.v1.refunds.create.assert_not_called()
        self.assertEqual(len(mail.outbox), 1)

    @patch("billing.utils.client")
    def test_skips_refund_when_invoice_has_no_payment_intent(
        self,
        stripe_client,
    ):
        stripe_client.v1.subscriptions.retrieve.return_value = (
            SimpleNamespace(status="active", latest_invoice="in_test")
        )
        stripe_client.v1.invoices.retrieve.return_value = SimpleNamespace(
            payments=SimpleNamespace(data=[])
        )

        reject_non_eu_checkout(self.session, self.account)

        stripe_client.v1.refunds.create.assert_not_called()
        self.assertEqual(len(mail.outbox), 1)

    @patch("billing.utils.client")
    def test_still_emails_owner_when_stripe_fails(self, stripe_client):
        stripe_client.v1.subscriptions.retrieve.side_effect = (
            stripe.StripeError("boom")
        )

        reject_non_eu_checkout(self.session, self.account)

        stripe_client.v1.refunds.create.assert_not_called()
        self.assertEqual(len(mail.outbox), 1)

    @patch("billing.utils.client")
    def test_noop_when_subscription_already_cancelled(self, stripe_client):
        stripe_client.v1.subscriptions.retrieve.return_value = (
            SimpleNamespace(status="canceled", latest_invoice="in_test")
        )

        reject_non_eu_checkout(self.session, self.account)

        stripe_client.v1.subscriptions.cancel.assert_not_called()
        stripe_client.v1.refunds.create.assert_not_called()
        self.assertEqual(mail.outbox, [])

    @patch("billing.utils.send_non_eu_billing_rejected_email")
    @patch("billing.utils.client")
    def test_refund_still_happens_when_email_fails(
        self,
        stripe_client,
        send_email,
    ):
        self.mock_non_eu_stripe(stripe_client)
        send_email.side_effect = RuntimeError("brevo down")

        with self.assertLogs("billing.utils", level="ERROR"):
            reject_non_eu_checkout(self.session, self.account)  # no raise

        stripe_client.v1.subscriptions.cancel.assert_called_once()
        stripe_client.v1.refunds.create.assert_called_once()


@FAST_TEST_SETTINGS
class SyncCustomerLocaleTests(BillingTestMixin, TestCase):
    @patch("billing.utils.client")
    def test_pushes_owner_language_to_stripe(self, stripe_client):
        account = self.make_account(stripe_customer_id="cus_locale")
        _user, profile = self.make_user_profile(
            "locale-owner", account=account, preferred_language="en")

        sync_customer_locale(profile)

        stripe_client.v1.customers.update.assert_called_once_with(
            "cus_locale", params={"preferred_locales": ["en"]})

    @patch("billing.utils.client")
    def test_noop_for_staff(self, stripe_client):
        account = self.make_account(stripe_customer_id="cus_locale")
        _user, profile = self.make_user_profile(
            "locale-staff", account=account,
            role=UserProfile.Role.STAFF, preferred_language="en")

        sync_customer_locale(profile)

        stripe_client.v1.customers.update.assert_not_called()

    @patch("billing.utils.client")
    def test_noop_without_stripe_customer(self, stripe_client):
        account = self.make_account(stripe_customer_id=None)
        _user, profile = self.make_user_profile(
            "locale-no-customer", account=account)

        sync_customer_locale(profile)

        stripe_client.v1.customers.update.assert_not_called()

    @patch("billing.utils.client")
    def test_swallows_stripe_errors(self, stripe_client):
        account = self.make_account(stripe_customer_id="cus_locale")
        _user, profile = self.make_user_profile(
            "locale-err", account=account)
        stripe_client.v1.customers.update.side_effect = stripe.StripeError(
            "boom")

        sync_customer_locale(profile)  # must not raise


@FAST_TEST_SETTINGS
class SyncCustomerTaxIdTests(BillingTestMixin, TestCase):
    @patch("billing.utils.client")
    def test_noop_without_stripe_customer(self, stripe_client):
        account = self.make_account(stripe_customer_id=None)

        sync_customer_tax_id(account)

        stripe_client.v1.customers.update.assert_not_called()

    @patch("billing.utils.client")
    def test_pushes_only_tax_id_to_stripe(self, stripe_client):
        account = self.make_account(stripe_customer_id="cus_sync")
        self.make_user_profile("sync-owner", account=account)

        sync_customer_tax_id(account)

        stripe_client.v1.customers.update.assert_called_once_with(
            "cus_sync",
            params={
                "invoice_settings": {"custom_fields": TAX_ID_FIELDS},
            },
        )

    @patch("billing.utils.client")
    def test_sends_empty_custom_fields_when_tax_id_blank(self, stripe_client):
        account = self.make_account(
            stripe_customer_id="cus_sync", local_tax_id="")
        self.make_user_profile("sync-owner-blank", account=account)

        sync_customer_tax_id(account)

        params = stripe_client.v1.customers.update.call_args.kwargs["params"]
        self.assertEqual(params["invoice_settings"], {"custom_fields": []})

    @patch("billing.utils.client")
    def test_swallows_stripe_errors(self, stripe_client):
        account = self.make_account(stripe_customer_id="cus_sync")
        self.make_user_profile("sync-owner-err", account=account)
        stripe_client.v1.customers.update.side_effect = stripe.StripeError(
            "boom")

        sync_customer_tax_id(account)  # must not raise


# ---------------------------------------------------------------------------
# billing() – Checkout Session creation
# ---------------------------------------------------------------------------

@FAST_TEST_SETTINGS
class BillingCheckoutViewTests(BillingTestMixin, TestCase):
    def setUp(self):
        cache.clear()  # django-ratelimit counters live in the cache
        self.plan = self.make_plan(stripe_price_id="price_micro")
        self.account = self.make_account(
            plan=None,
            status=Account.Status.TRIAL,
            stripe_customer_id=None,
            stripe_subscription_id=None,
        )
        self.user, self.profile = self.make_user_profile(
            "checkout-user",
            account=self.account,
            email="checkout@example.com",
        )
        self.login(self.user)

    def post_checkout(self, price_id="price_micro"):
        return self.client.post(
            reverse("billing"),
            data=json.dumps({"price_id": price_id}),
            content_type="application/json",
        )

    def test_checkout_requires_login(self):
        self.client.logout()

        response = self.client.get(reverse("billing"))

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith("/accounts/login/"))

    @patch("billing.views.client")
    def test_post_checkout_customer_has_no_address_and_session_has_tax_params(
        self,
        stripe_client,
    ):
        stripe_client.v1.customers.create.return_value = SimpleNamespace(
            id="cus_new"
        )
        stripe_client.v1.checkout.sessions.create.return_value = (
            SimpleNamespace(client_secret="secret_123")
        )

        self.post_checkout()

        customer_params = (
            stripe_client.v1.customers.create.call_args.kwargs["params"]
        )
        self.assertNotIn("address", customer_params)
        self.assertNotIn("shipping", customer_params)

        session_params = (
            stripe_client.v1.checkout.sessions.create.call_args.kwargs["params"]  # noqa
        )
        self.assertEqual(
            session_params["billing_address_collection"], "required"
        )
        self.assertEqual(
            session_params["customer_update"],
            {"address": "auto", "name": "auto"},
        )
        self.assertEqual(session_params["automatic_tax"], {"enabled": True})
        self.assertEqual(
            session_params["tax_id_collection"],
            {"enabled": True, "required": "never"},
        )
        self.assertEqual(
            session_params["name_collection"],
            {"business": {"enabled": True, "optional": False}},
        )

    @patch("billing.views.client")
    def test_post_checkout_session_is_embedded_subscription_for_account(
        self,
        stripe_client,
    ):
        self.account.stripe_customer_id = "cus_existing"
        self.account.save()
        stripe_client.v1.checkout.sessions.create.return_value = (
            SimpleNamespace(client_secret="secret")
        )

        self.post_checkout()

        params = (
            stripe_client.v1.checkout.sessions.create.call_args.kwargs["params"]  # noqa
        )
        self.assertEqual(params["mode"], "subscription")
        self.assertEqual(params["ui_mode"], "embedded_page")
        self.assertEqual(params["locale"], "de")
        self.assertEqual(params["client_reference_id"], str(self.account.id))
        self.assertEqual(
            params["line_items"], [{"price": "price_micro", "quantity": 1}])
        self.assertIn("/billing/complete/", params["return_url"])
        self.assertIn("{CHECKOUT_SESSION_ID}", params["return_url"])

    @patch("billing.views.client")
    def test_post_checkout_expires_other_open_sessions(self, stripe_client):
        # A session from another tab could still be paid and would start
        # a second subscription.
        self.account.stripe_customer_id = "cus_existing"
        self.account.save()
        stripe_client.v1.checkout.sessions.list.return_value.auto_paging_iter.return_value = [  # noqa
            SimpleNamespace(id="cs_other_tab"),
        ]
        stripe_client.v1.checkout.sessions.create.return_value = (
            SimpleNamespace(client_secret="secret"))

        response = self.post_checkout()

        self.assertEqual(response.json(), {"clientSecret": "secret"})
        stripe_client.v1.checkout.sessions.list.assert_called_once_with(
            params={"customer": "cus_existing", "status": "open"})
        stripe_client.v1.checkout.sessions.expire.assert_called_once_with(
            "cs_other_tab")

    @patch("billing.views.client")
    def test_post_checkout_continues_when_expiring_open_sessions_fails(
        self,
        stripe_client,
    ):
        self.account.stripe_customer_id = "cus_existing"
        self.account.save()
        stripe_client.v1.checkout.sessions.list.side_effect = (
            stripe.StripeError("boom"))
        stripe_client.v1.checkout.sessions.create.return_value = (
            SimpleNamespace(client_secret="secret"))

        response = self.post_checkout()

        self.assertEqual(response.json(), {"clientSecret": "secret"})

    @patch("billing.views.client")
    def test_owner_without_account_is_sent_to_onboarding(self, stripe_client):
        # The onboarding middleware lets /billing/ through before the
        # owner has an account; these views used to crash with a 500.
        user, _profile = self.make_user_profile("no-account", account=None)
        self.login(user)
        requests = [
            (self.client.get, reverse("billing"),
             {"subscription_plan": "micro"}),
            (self.client.post, reverse("billing"), {}),
            (self.client.get, reverse("complete"), {"session_id": "cs_x"}),
            (self.client.post, reverse("cancel_subscription"), {}),
            (self.client.post, reverse("change_plan"),
             {"plan_key": "micro"}),
        ]
        for method, url, data in requests:
            with self.subTest(url=url, method=method.__name__):
                response = method(url, data)

                self.assertRedirects(
                    response, reverse("onboarding"),
                    fetch_redirect_response=False)
        stripe_client.v1.checkout.sessions.retrieve.assert_not_called()

    @patch("billing.views.client")
    def test_new_customer_includes_tax_id_but_not_business_name(
        self,
        stripe_client,
    ):
        stripe_client.v1.customers.create.return_value = SimpleNamespace(
            id="cus_new")
        stripe_client.v1.checkout.sessions.create.return_value = (
            SimpleNamespace(client_secret="secret"))
        BusinessDetails.objects.filter(account=self.account).update(
            name="Acme GmbH", local_tax_id=TAX_ID)

        self.post_checkout()

        params = stripe_client.v1.customers.create.call_args.kwargs["params"]
        self.assertNotIn("name", params)
        self.assertNotIn("business_name", params["metadata"])
        self.assertEqual(
            params["invoice_settings"], {"custom_fields": TAX_ID_FIELDS})
        self.assertEqual(params["metadata"]["account_id"], self.account.id)

    @patch("billing.views.client")
    def test_new_customer_without_business_details_has_no_name(
        self,
        stripe_client,
    ):
        BusinessDetails.objects.filter(account=self.account).delete()
        stripe_client.v1.customers.create.return_value = SimpleNamespace(
            id="cus_new")
        stripe_client.v1.checkout.sessions.create.return_value = (
            SimpleNamespace(client_secret="secret"))

        self.post_checkout()

        params = stripe_client.v1.customers.create.call_args.kwargs["params"]
        self.assertNotIn("name", params)
        self.assertEqual(params["invoice_settings"], {"custom_fields": []})

    @patch("billing.views.client")
    def test_existing_customer_is_synced_with_current_tax_id(
        self,
        stripe_client,
    ):
        self.account.stripe_customer_id = "cus_existing"
        self.account.save()
        BusinessDetails.objects.filter(account=self.account).update(
            name="Acme GmbH", local_tax_id=TAX_ID)
        stripe_client.v1.checkout.sessions.create.return_value = (
            SimpleNamespace(client_secret="secret"))

        self.post_checkout()

        stripe_client.v1.customers.update.assert_called_once_with(
            "cus_existing",
            params={
                "preferred_locales": ["de"],
                "invoice_settings": {"custom_fields": TAX_ID_FIELDS},
            },
        )

    @patch("billing.views.client")
    def test_checkout_uses_owner_preferred_language(self, stripe_client):
        self.profile.preferred_language = "en"
        self.profile.save()
        stripe_client.v1.customers.create.return_value = SimpleNamespace(
            id="cus_new")
        stripe_client.v1.checkout.sessions.create.return_value = (
            SimpleNamespace(client_secret="secret"))

        self.post_checkout()

        customer_params = (
            stripe_client.v1.customers.create.call_args.kwargs["params"])
        self.assertEqual(customer_params["preferred_locales"], ["en"])
        session_params = (
            stripe_client.v1.checkout.sessions.create.call_args.kwargs["params"]  # noqa
        )
        self.assertEqual(session_params["locale"], "en")

    @patch("billing.views.client")
    def test_customer_sync_failure_does_not_block_checkout(
        self,
        stripe_client,
    ):
        self.account.stripe_customer_id = "cus_existing"
        self.account.save()
        stripe_client.v1.customers.update.side_effect = stripe.StripeError(
            "boom")
        stripe_client.v1.checkout.sessions.create.return_value = (
            SimpleNamespace(client_secret="secret"))

        response = self.post_checkout()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"clientSecret": "secret"})

    @patch("billing.views.client")
    def test_post_checkout_blocks_accounts_with_live_subscription(
        self,
        stripe_client,
    ):
        for status in (
            Account.Status.ACTIVE,
            Account.Status.GRACE,
            Account.Status.CANCELLED,
        ):
            with self.subTest(status=status):
                self.account.account_status = status
                self.account.save()

                response = self.post_checkout()

                self.assertEqual(response.status_code, 400)
        stripe_client.v1.checkout.sessions.create.assert_not_called()
        stripe_client.v1.customers.create.assert_not_called()

    def test_post_checkout_is_rate_limited_per_user(self):
        for _attempt in range(10):
            response = self.client.post(
                reverse("billing"), data="{", content_type="application/json")
            self.assertEqual(response.status_code, 400)

        blocked = self.client.post(
            reverse("billing"), data="{", content_type="application/json")

        self.assertEqual(blocked.status_code, 403)

    def test_get_checkout_requires_active_plan_key(self):
        response = self.client.get(reverse("billing"), {
            "subscription_plan": "unknown",
        })

        self.assertRedirects(response, reverse("pricing"))

    def test_get_checkout_redirects_when_plan_key_missing(self):
        response = self.client.get(reverse("billing"))

        self.assertRedirects(response, reverse("pricing"))

    def test_get_checkout_rejects_inactive_plan(self):
        self.make_plan(plan_key="small", is_active=False)

        response = self.client.get(reverse("billing"), {
            "subscription_plan": "small",
        })

        self.assertRedirects(response, reverse("pricing"))

    def test_get_checkout_renders_active_plan_context(self):
        response = self.client.get(reverse("billing"), {
            "subscription_plan": self.plan.plan_key,
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["STRIPE_PUBLIC_KEY"], "pk_test")
        self.assertEqual(response.context["price_id"], "price_micro")

    def test_get_checkout_error_message_is_in_owners_language(self):
        # checkout.js shows it if the Checkout can't be loaded; it used to
        # be hard-coded German, with "du" instead of "Sie".
        messages = {
            "de": "Es ist ein Fehler aufgetreten. Bitte versuchen Sie es "
                  "erneut oder kontaktieren Sie den Support.",
            "en": "An error occurred. Please try again or contact support.",
        }
        for language, message in messages.items():
            with self.subTest(language=language):
                self.profile.preferred_language = language
                self.profile.save()
                self.client.cookies.pop(settings.LANGUAGE_COOKIE_NAME, None)

                response = self.client.get(reverse("billing"), {
                    "subscription_plan": self.plan.plan_key,
                })

                self.assertContains(
                    response, f'data-error-message="{message}"')

    def test_get_checkout_shows_the_portfolio_test_mode_notice(self):
        # Portfolio project: a modal the owner has to acknowledge before
        # the form loads (checkout.js), and a banner with the test card.
        texts = {
            "de": ("Dies ist ein Portfolio-Projekt. Verwenden Sie keine "
                   "echten Daten.",
                   "Kartennummer <strong>4242 4242 4242 4242</strong>"),
            "en": ("This is a portfolio project. Do not use real data.",
                   "card number <strong>4242 4242 4242 4242</strong>"),
        }
        for language, (warning, card) in texts.items():
            with self.subTest(language=language):
                self.profile.preferred_language = language
                self.profile.save()
                self.client.cookies.pop(settings.LANGUAGE_COOKIE_NAME, None)

                response = self.client.get(reverse("billing"), {
                    "subscription_plan": self.plan.plan_key,
                })

                self.assertContains(response, 'id="checkout-notice"')
                self.assertContains(response, 'data-bs-backdrop="static"')
                self.assertContains(response, warning)
                self.assertContains(response, card)
                self.assertContains(response, 'id="checkout-test-card"')
                # Its own notice replaces the site-wide one: no two modals
                self.assertNotContains(response, 'id="portfolio-notice"')

    def test_post_checkout_rejects_invalid_json_missing_price_and_invalid_plan(self):  # noqa
        invalid_json = self.client.post(
            reverse("billing"),
            data="{",
            content_type="application/json",
        )
        missing_price = self.client.post(
            reverse("billing"),
            data=json.dumps({}),
            content_type="application/json",
        )
        invalid_plan = self.client.post(
            reverse("billing"),
            data=json.dumps({"price_id": "price_other"}),
            content_type="application/json",
        )

        self.assertEqual(invalid_json.status_code, 400)
        self.assertEqual(missing_price.status_code, 400)
        self.assertEqual(invalid_plan.status_code, 400)

    @patch("billing.views.client")
    def test_post_checkout_rejects_inactive_plan_price(self, stripe_client):
        self.make_plan(
            plan_key="small", stripe_price_id="price_small", is_active=False)

        response = self.post_checkout("price_small")

        self.assertEqual(response.status_code, 400)
        stripe_client.v1.checkout.sessions.create.assert_not_called()

    @patch("billing.views.client")
    def test_post_checkout_creates_customer_once_and_returns_client_secret(
        self,
        stripe_client,
    ):
        stripe_client.v1.customers.create.return_value = SimpleNamespace(
            id="cus_new"
        )
        stripe_client.v1.checkout.sessions.create.return_value = (
            SimpleNamespace(client_secret="secret_123")
        )

        response = self.post_checkout()

        self.account.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"clientSecret": "secret_123"})
        self.assertEqual(self.account.stripe_customer_id, "cus_new")
        stripe_client.v1.customers.create.assert_called_once()
        stripe_client.v1.checkout.sessions.create.assert_called_once()

    @patch("billing.views.client")
    def test_post_checkout_reuses_existing_stripe_customer(self, stripe_client):  # noqa
        self.account.stripe_customer_id = "cus_existing"
        self.account.save()
        stripe_client.v1.checkout.sessions.create.return_value = (
            SimpleNamespace(client_secret="secret_existing")
        )

        response = self.post_checkout()

        self.assertEqual(response.status_code, 200)
        stripe_client.v1.customers.create.assert_not_called()
        checkout_params = (
            stripe_client.v1.checkout.sessions.create.call_args.kwargs["params"]  # noqa
        )
        self.assertEqual(checkout_params["customer"], "cus_existing")

    @patch("billing.views.client")
    def test_post_checkout_returns_502_when_customer_creation_fails(
        self,
        stripe_client,
    ):
        stripe_client.v1.customers.create.side_effect = stripe.StripeError(
            "boom"
        )

        response = self.post_checkout()

        self.account.refresh_from_db()
        self.assertEqual(response.status_code, 502)
        self.assertIsNone(self.account.stripe_customer_id)
        stripe_client.v1.checkout.sessions.create.assert_not_called()

    @patch("billing.views.client")
    def test_post_checkout_returns_502_when_session_creation_fails(
        self,
        stripe_client,
    ):
        self.account.stripe_customer_id = "cus_existing"
        self.account.save()
        stripe_client.v1.checkout.sessions.create.side_effect = (
            stripe.StripeError("boom")
        )

        response = self.post_checkout()

        self.assertEqual(response.status_code, 502)


# ---------------------------------------------------------------------------
# complete() – Stripe return_url
# ---------------------------------------------------------------------------

@FAST_TEST_SETTINGS
class BillingCompleteViewTests(BillingTestMixin, TestCase):
    def setUp(self):
        self.plan = self.make_plan(stripe_price_id="price_micro")
        self.account = self.make_account(
            plan=None,
            status=Account.Status.TRIAL,
            stripe_customer_id="cus_existing",
            stripe_subscription_id=None,
        )
        self.user, _profile = self.make_user_profile(
            "complete-user",
            account=self.account,
        )
        self.login(self.user)
        # The session's subscription is live unless a test says otherwise
        patcher = patch(
            "billing.views.subscription_has_ended", return_value=False)
        self.subscription_has_ended = patcher.start()
        self.addCleanup(patcher.stop)

    def complete_session(self, *, account_id=None, status="complete",
                         country="DE"):
        return self.make_session(
            account_id=account_id or self.account.id,
            status=status,
            country=country,
        )

    @patch("billing.views.send_order_confirm_email")
    @patch("billing.views.get_plan_from_subscription")
    @patch("billing.views.client")
    def test_complete_does_not_activate_when_subscription_has_ended(
        self,
        stripe_client,
        get_plan,
        send_email,
    ):
        # The subscription ended (customer.subscription.deleted), then the
        # owner opens the old return URL again: the session is still
        # 'complete' at Stripe, but nothing is paid any more.
        self.account.account_status = Account.Status.LOCKED
        self.account.locked_at = timezone.now()
        self.account.save()
        stripe_client.v1.checkout.sessions.retrieve.return_value = (
            self.complete_session()
        )
        get_plan.return_value = self.plan
        self.subscription_has_ended.return_value = True

        response = self.client.get(reverse("complete"), {
            "session_id": "cs_old",
        })

        self.account.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.account.account_status, Account.Status.LOCKED)
        self.assertIsNotNone(self.account.locked_at)
        self.assertIsNone(self.account.stripe_subscription_id)
        self.subscription_has_ended.assert_called_once_with("sub_completed")
        send_email.assert_not_called()

    @patch("billing.views.send_order_confirm_email")
    @patch("billing.utils.client")
    @patch("billing.views.client")
    def test_complete_leaves_subscribed_account_alone(
        self,
        views_stripe_client,
        utils_stripe_client,
        send_email,
    ):
        # An old return URL opened again while the account is subscribed:
        # it used to forget a cancellation (back to ACTIVE, with a second
        # order confirmation) or, for an old non-EU checkout, lock an
        # account that is still paying.
        self.account.stripe_subscription_id = "sub_completed"
        for status in (Account.Status.GRACE, Account.Status.CANCELLED):
            for country in ("DE", "US"):
                with self.subTest(status=status, country=country):
                    self.account.account_status = status
                    self.account.save()
                    views_stripe_client.v1.checkout.sessions.retrieve.return_value = (  # noqa
                        self.complete_session(country=country)
                    )

                    response = self.client.get(reverse("complete"), {
                        "session_id": "cs_old",
                    })

                    self.account.refresh_from_db()
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(self.account.account_status, status)
                    self.assertIsNone(self.account.locked_at)
        utils_stripe_client.v1.subscriptions.cancel.assert_not_called()
        send_email.assert_not_called()
        self.assertEqual(mail.outbox, [])

    @patch("billing.views.client")
    def test_complete_hides_other_accounts_session_from_active_account(
        self,
        stripe_client,
    ):
        # The ownership check used to run only for accounts that weren't
        # ACTIVE yet; an ACTIVE owner saw any session's customer email.
        self.account.account_status = Account.Status.ACTIVE
        self.account.save()
        stripe_client.v1.checkout.sessions.retrieve.return_value = (
            self.complete_session(account_id=999)
        )

        response = self.client.get(reverse("complete"), {
            "session_id": "cs_other",
        })

        self.assertRedirects(response, reverse("pricing"))

    @patch("billing.utils.client")
    @patch("billing.views.client")
    def test_complete_rejects_non_eu_billing_address(
        self,
        views_stripe_client,
        utils_stripe_client,
    ):
        views_stripe_client.v1.checkout.sessions.retrieve.return_value = (
            self.complete_session(country="US")
        )
        self.mock_non_eu_stripe(utils_stripe_client)

        response = self.client.get(reverse("complete"), {
            "session_id": "cs_test",
        })

        self.account.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.account.account_status, Account.Status.LOCKED)
        self.assertIsNotNone(self.account.locked_at)
        self.assertIsNone(self.account.stripe_subscription_id)
        utils_stripe_client.v1.subscriptions.cancel.assert_called_once_with(
            "sub_completed"
        )
        utils_stripe_client.v1.refunds.create.assert_called_once_with(
            params={"payment_intent": "pi_test"}
        )
        self.assertEqual(len(mail.outbox), 1)

    @patch("billing.utils.client")
    @patch("billing.views.client")
    def test_complete_does_not_reject_non_eu_checkout_twice(
        self,
        views_stripe_client,
        utils_stripe_client,
    ):
        # The webhook already rejected this checkout and cancelled the
        # subscription before the return_url view ran.
        self.account.account_status = Account.Status.LOCKED
        self.account.locked_at = timezone.now()
        self.account.save()
        views_stripe_client.v1.checkout.sessions.retrieve.return_value = (
            self.complete_session(country="US")
        )
        utils_stripe_client.v1.subscriptions.retrieve.return_value = (
            SimpleNamespace(status="canceled", latest_invoice="in_test")
        )

        response = self.client.get(reverse("complete"), {
            "session_id": "cs_test",
        })

        self.assertEqual(response.status_code, 200)
        utils_stripe_client.v1.subscriptions.cancel.assert_not_called()
        utils_stripe_client.v1.refunds.create.assert_not_called()
        self.assertEqual(mail.outbox, [])

    def test_complete_requires_login(self):
        self.client.logout()

        response = self.client.get(reverse("complete"), {
            "session_id": "cs_test",
        })

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith("/accounts/login/"))

    def test_complete_redirects_without_session_id(self):
        response = self.client.get(reverse("complete"))

        self.assertRedirects(response, reverse("pricing"))

    @patch("billing.views.client")
    def test_complete_redirects_when_stripe_retrieve_fails(self, stripe_client):  # noqa
        stripe_client.v1.checkout.sessions.retrieve.side_effect = (
            stripe.StripeError("boom")
        )

        response = self.client.get(
            reverse("complete"),
            {
                "session_id": "cs_test",
            },
        )

        self.assertRedirects(response, reverse("pricing"))

    @patch("billing.views.send_order_confirm_email")
    @patch("billing.views.get_plan_from_subscription")
    @patch("billing.views.client")
    def test_complete_updates_account_and_sends_confirmation(
        self,
        stripe_client,
        get_plan,
        send_email,
    ):
        stripe_client.v1.checkout.sessions.retrieve.return_value = (
            self.complete_session()
        )
        get_plan.return_value = self.plan

        response = self.client.get(
            reverse("complete"),
            {
                "session_id": "cs_test",
            },
        )

        self.account.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["status"], "complete")
        self.assertEqual(
            response.context["customer_email"], "customer@example.com")
        self.assertEqual(self.account.account_status, Account.Status.ACTIVE)
        self.assertEqual(self.account.subscription_plan, self.plan)
        self.assertEqual(self.account.stripe_customer_id, "cus_completed")
        self.assertEqual(self.account.stripe_subscription_id, "sub_completed")
        self.assertEqual(
            self.account.subscription_start_date,
            datetime.fromtimestamp(1_700_000_000, tz=dt_timezone.utc),
        )
        send_email.assert_called_once_with(self.account)

    @patch("billing.views.send_order_confirm_email")
    @patch("billing.views.client")
    def test_complete_does_nothing_for_unfinished_session(
        self,
        stripe_client,
        send_email,
    ):
        stripe_client.v1.checkout.sessions.retrieve.return_value = (
            self.complete_session(status="open")
        )

        response = self.client.get(reverse("complete"), {
            "session_id": "cs_test",
        })

        self.account.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["status"], "open")
        self.assertEqual(self.account.account_status, Account.Status.TRIAL)
        send_email.assert_not_called()

    @patch("billing.views.send_order_confirm_email")
    @patch("billing.views.client")
    def test_complete_rejects_session_for_different_account(
        self,
        stripe_client,
        send_email,
    ):
        stripe_client.v1.checkout.sessions.retrieve.return_value = (
            self.complete_session(account_id=999)
        )

        response = self.client.get(
            reverse("complete"),
            {
                "session_id": "cs_test",
            },
        )

        self.account.refresh_from_db()
        self.assertRedirects(response, reverse("pricing"))
        self.assertEqual(self.account.account_status, Account.Status.TRIAL)
        send_email.assert_not_called()

    @patch("billing.views.send_order_confirm_email")
    @patch("billing.views.client")
    def test_complete_does_not_reactivate_or_email_already_active_account(
        self,
        stripe_client,
        send_email,
    ):
        self.account.account_status = Account.Status.ACTIVE
        self.account.save()

        stripe_client.v1.checkout.sessions.retrieve.return_value = (
            self.complete_session()
        )

        response = self.client.get(
            reverse("complete"),
            {
                "session_id": "cs_test",
            },
        )

        self.assertEqual(response.status_code, 200)
        send_email.assert_not_called()

    @patch("billing.views.send_order_confirm_email")
    @patch("billing.views.get_plan_from_subscription")
    @patch("billing.views.client")
    def test_complete_reactivates_locked_account_in_eu(
        self,
        stripe_client,
        get_plan,
        send_email,
    ):
        self.account.account_status = Account.Status.LOCKED
        self.account.locked_at = timezone.now()
        self.account.save()
        stripe_client.v1.checkout.sessions.retrieve.return_value = (
            self.complete_session()
        )
        get_plan.return_value = self.plan

        response = self.client.get(reverse("complete"), {
            "session_id": "cs_test",
        })

        self.account.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.account.account_status, Account.Status.ACTIVE)
        self.assertIsNone(self.account.locked_at)  # reactivated
        send_email.assert_called_once()

    @patch("billing.views.send_order_confirm_email")
    @patch("billing.views.get_plan_from_subscription")
    @patch("billing.views.client")
    def test_complete_still_renders_when_confirmation_email_fails(
        self,
        stripe_client,
        get_plan,
        send_email,
    ):
        stripe_client.v1.checkout.sessions.retrieve.return_value = (
            self.complete_session()
        )
        get_plan.return_value = self.plan
        send_email.side_effect = RuntimeError("brevo down")

        response = self.client.get(reverse("complete"), {
            "session_id": "cs_test",
        })

        self.account.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.account.account_status, Account.Status.ACTIVE)


# ---------------------------------------------------------------------------
# cancel_subscription / change_plan
# ---------------------------------------------------------------------------

@FAST_TEST_SETTINGS
class BillingSubscriptionManagementViewTests(BillingTestMixin, TestCase):
    def setUp(self):
        self.micro = self.make_plan(
            plan_key="micro",
            display_name="Micro",
            stripe_price_id="price_micro",
            max_seats=2,
        )
        self.small = self.make_plan(
            plan_key="small",
            display_name="Small",
            stripe_price_id="price_small",
            max_seats=5,
        )
        self.account = self.make_account(
            plan=self.micro,
            status=Account.Status.ACTIVE,
            stripe_subscription_id="sub_existing",
        )
        self.user, self.owner_profile = self.make_user_profile(
            "subscription-owner",
            account=self.account,
            role=UserProfile.Role.OWNER,
        )
        self.login(self.user)

    # --- cancel_subscription ---

    def test_cancel_subscription_requires_post(self):
        response = self.client.get(reverse("cancel_subscription"))

        self.assertRedirects(response, reverse("account_settings"))

    @patch("billing.views.send_subscription_cancelled_email")
    @patch("billing.views.client")
    def test_cancel_subscription_marks_account_cancelled(
        self,
        stripe_client,
        send_email,
    ):
        response = self.client.post(reverse("cancel_subscription"))

        self.account.refresh_from_db()
        self.assertRedirects(response, reverse("account_settings"))
        self.assertEqual(self.account.account_status, Account.Status.CANCELLED)
        stripe_client.v1.subscriptions.update.assert_called_once_with(
            "sub_existing",
            params={"cancel_at_period_end": True},
        )
        send_email.assert_called_once_with(self.account)

    @patch("billing.views.send_subscription_cancelled_email")
    @patch("billing.views.client")
    def test_cancel_subscription_allowed_from_grace(
        self,
        stripe_client,
        send_email,
    ):
        self.account.account_status = Account.Status.GRACE
        self.account.save()

        self.client.post(reverse("cancel_subscription"))

        self.account.refresh_from_db()
        self.assertEqual(self.account.account_status, Account.Status.CANCELLED)
        stripe_client.v1.subscriptions.update.assert_called_once()

    @patch("billing.views.send_subscription_cancelled_email")
    @patch("billing.views.client")
    def test_cancel_subscription_works_before_period_end_is_known(
        self,
        stripe_client,
        send_email,
    ):
        # current_period_end is filled by invoice.paid /
        # subscription.updated webhooks, which can arrive after checkout.
        self.account.current_period_end = None
        self.account.save()

        response = self.client.post(reverse("cancel_subscription"))

        self.account.refresh_from_db()
        self.assertRedirects(
            response, reverse("account_settings"),
            fetch_redirect_response=False)
        self.assertEqual(self.account.account_status, Account.Status.CANCELLED)
        stripe_client.v1.subscriptions.update.assert_called_once()
        send_email.assert_called_once_with(self.account)

    @patch("billing.views.send_subscription_cancelled_email")
    @patch("billing.views.client")
    def test_cancel_subscription_succeeds_when_email_fails(
        self,
        stripe_client,
        send_email,
    ):
        send_email.side_effect = RuntimeError("brevo down")

        response = self.client.post(reverse("cancel_subscription"))

        self.account.refresh_from_db()
        self.assertRedirects(response, reverse("account_settings"))
        self.assertEqual(self.account.account_status, Account.Status.CANCELLED)

    @patch("billing.views.client")
    def test_cancel_subscription_rejects_account_without_active_subscription(
        self,
        stripe_client,
    ):
        self.account.account_status = Account.Status.TRIAL
        self.account.save()

        response = self.client.post(reverse("cancel_subscription"))

        self.account.refresh_from_db()
        self.assertRedirects(response, reverse("account_settings"))
        self.assertEqual(self.account.account_status, Account.Status.TRIAL)
        stripe_client.v1.subscriptions.update.assert_not_called()

    @patch("billing.views.client")
    def test_cancel_subscription_rejects_missing_stripe_subscription(
        self,
        stripe_client,
    ):
        self.account.stripe_subscription_id = None
        self.account.save()

        response = self.client.post(reverse("cancel_subscription"))

        self.assertRedirects(response, reverse("account_settings"))
        stripe_client.v1.subscriptions.update.assert_not_called()

    @patch("billing.views.client")
    def test_cancel_subscription_keeps_account_active_on_stripe_error(
        self,
        stripe_client,
    ):
        stripe_client.v1.subscriptions.update.side_effect = stripe.StripeError(
            "boom"
        )

        response = self.client.post(reverse("cancel_subscription"))

        self.account.refresh_from_db()
        self.assertRedirects(response, reverse("account_settings"))
        self.assertEqual(self.account.account_status, Account.Status.ACTIVE)

    # --- change_plan ---

    def test_change_plan_requires_post(self):
        response = self.client.get(reverse("change_plan"))

        self.assertRedirects(response, reverse("account_settings"))

    def test_change_plan_requires_valid_plan_key(self):
        missing = self.client.post(reverse("change_plan"), {})
        invalid = self.client.post(reverse("change_plan"), {
            "plan_key": "unknown",
        })

        self.assertRedirects(missing, reverse("account_settings"))
        self.assertRedirects(invalid, reverse("account_settings"))

    @patch("billing.views.client")
    def test_change_plan_rejects_inactive_plan(self, stripe_client):
        self.make_plan(
            plan_key="plus", stripe_price_id="price_plus", is_active=False)

        response = self.client.post(reverse("change_plan"), {
            "plan_key": "plus",
        })

        self.assertRedirects(response, reverse("account_settings"))
        stripe_client.v1.subscriptions.retrieve.assert_not_called()

    @patch("billing.views.client")
    def test_change_plan_rejects_same_active_plan(self, stripe_client):
        response = self.client.post(reverse("change_plan"), {
            "plan_key": "micro",
        })

        self.assertRedirects(response, reverse("account_settings"))
        stripe_client.v1.subscriptions.retrieve.assert_not_called()

    @patch("billing.views.client")
    def test_change_plan_rejects_account_without_live_subscription(
        self,
        stripe_client,
    ):
        self.account.account_status = Account.Status.TRIAL
        self.account.save()

        response = self.client.post(reverse("change_plan"), {
            "plan_key": "small",
        })

        self.assertRedirects(response, reverse("account_settings"))
        stripe_client.v1.subscriptions.retrieve.assert_not_called()

    @patch("billing.views.client")
    def test_change_plan_rejects_missing_stripe_subscription(
        self,
        stripe_client,
    ):
        self.account.stripe_subscription_id = None
        self.account.save()

        response = self.client.post(reverse("change_plan"), {
            "plan_key": "small",
        })

        self.assertRedirects(response, reverse("account_settings"))
        stripe_client.v1.subscriptions.retrieve.assert_not_called()

    @patch("billing.views.client")
    def test_change_plan_blocks_downgrade_when_active_users_exceed_target_plan(  # noqa
        self,
        stripe_client,
    ):
        # Start on "small" (5 seats) and try to downgrade to "micro" (2).
        # Seats = staff only, so 3 active staff > 2.
        self.account.subscription_plan = self.small
        self.account.save()
        for name in ("staff-one", "staff-two", "staff-three"):
            self.make_user_profile(
                name,
                account=self.account,
                role=UserProfile.Role.STAFF,
            )

        response = self.client.post(reverse("change_plan"), {
            "plan_key": "micro",
        })

        self.assertRedirects(response, reverse("account_settings"))
        stripe_client.v1.subscriptions.retrieve.assert_not_called()
        stripe_client.v1.subscriptions.update.assert_not_called()

    def make_invitation(self, email, *, expires_at=None):
        invitation = Invitation.objects.create(
            account=self.account,
            invited_by=self.owner_profile,
            email=email,
        )
        if expires_at is not None:
            Invitation.objects.filter(pk=invitation.pk).update(
                expires_at=expires_at)
        return invitation

    @patch("billing.views.client")
    def test_change_plan_counts_open_invitations_as_seats(
        self,
        stripe_client,
    ):
        # "micro" allows 2 seats: 1 staff + 2 open invitations is 3.
        self.account.subscription_plan = self.small
        self.account.save()
        self.make_user_profile(
            "staff-one",
            account=self.account,
            role=UserProfile.Role.STAFF,
        )
        self.make_invitation("one@example.com")
        self.make_invitation("two@example.com")

        response = self.client.post(reverse("change_plan"), {
            "plan_key": "micro",
        })

        self.assertRedirects(response, reverse("account_settings"))
        stripe_client.v1.subscriptions.update.assert_not_called()
        [message] = list(get_messages(response.wsgi_request))
        self.assertIn("2 offene Einladungen", message.message)

    @patch("billing.views.client")
    def test_change_plan_ignores_expired_and_revoked_invitations(
        self,
        stripe_client,
    ):
        self.account.subscription_plan = self.small
        self.account.save()
        self.make_user_profile(
            "staff-one",
            account=self.account,
            role=UserProfile.Role.STAFF,
        )
        self.make_invitation(
            "old@example.com",
            expires_at=timezone.now() - timedelta(days=1),
        )
        revoked = self.make_invitation("revoked@example.com")
        revoked.status = Invitation.Status.REVOKED
        revoked.save()
        stripe_client.v1.subscriptions.retrieve.return_value = (
            self.stripe_subscription_object(item_id="si_existing")
        )

        response = self.client.post(reverse("change_plan"), {
            "plan_key": "micro",
        })

        self.assertRedirects(response, reverse("dashboard"))
        stripe_client.v1.subscriptions.update.assert_called_once()

    @patch("billing.views.client")
    def test_change_plan_does_not_count_owner_as_seat(self, stripe_client):
        # "micro" allows 2 seats: 2 staff fit even though owner + 2 staff
        # is 3 active profiles.
        self.account.subscription_plan = self.small
        self.account.save()
        for name in ("staff-one", "staff-two"):
            self.make_user_profile(
                name,
                account=self.account,
                role=UserProfile.Role.STAFF,
            )
        stripe_client.v1.subscriptions.retrieve.return_value = (
            self.stripe_subscription_object(item_id="si_existing")
        )

        response = self.client.post(reverse("change_plan"), {
            "plan_key": "micro",
        })

        self.assertRedirects(response, reverse("dashboard"))
        stripe_client.v1.subscriptions.update.assert_called_once()

    @patch("billing.views.client")
    def test_change_plan_ignores_deactivated_users_in_seat_check(
        self,
        stripe_client,
    ):
        self.account.subscription_plan = self.small
        self.account.save()
        self.make_user_profile(
            "former-staff-one",
            account=self.account,
            role=UserProfile.Role.STAFF,
            is_active=False,
        )
        self.make_user_profile(
            "former-staff-two",
            account=self.account,
            role=UserProfile.Role.STAFF,
            is_active=False,
        )
        stripe_client.v1.subscriptions.retrieve.return_value = (
            self.stripe_subscription_object(item_id="si_existing")
        )

        response = self.client.post(reverse("change_plan"), {
            "plan_key": "micro",
        })

        self.assertRedirects(response, reverse("dashboard"))
        stripe_client.v1.subscriptions.update.assert_called_once()

    @patch("billing.views.client")
    def test_change_plan_updates_existing_stripe_subscription(self, stripe_client):  # noqa
        stripe_client.v1.subscriptions.retrieve.return_value = (
            self.stripe_subscription_object(item_id="si_existing")
        )

        response = self.client.post(reverse("change_plan"), {
            "plan_key": "small",
        })

        self.account.refresh_from_db()
        self.assertRedirects(response, reverse("dashboard"))
        stripe_client.v1.subscriptions.update.assert_called_once_with(
            "sub_existing",
            params={
                "items": [{
                    "id": "si_existing",
                    "price": "price_small",
                }],
                "proration_behavior": "create_prorations",
                "cancel_at_period_end": False,
            },
        )
        # The view must leave plan/status changes to the webhook.
        self.assertEqual(self.account.subscription_plan, self.micro)

    @patch("billing.views.client")
    def test_change_plan_reads_the_item_from_a_real_stripe_subscription(
        self,
        stripe_client,
    ):
        # The other tests use SimpleNamespace; this one checks that
        # subscription.items.data[0] also works on the real Stripe class.
        stripe_client.v1.subscriptions.retrieve.return_value = (
            stripe.Subscription.construct_from(
                stripe_subscription_payload(item_id="si_real"), "sk_test")
        )

        response = self.client.post(reverse("change_plan"), {
            "plan_key": "small",
        })

        self.assertRedirects(response, reverse("dashboard"))
        params = stripe_client.v1.subscriptions.update.call_args.kwargs["params"]  # noqa
        self.assertEqual(
            params["items"], [{"id": "si_real", "price": "price_small"}])

    @patch("billing.views.client")
    def test_change_plan_resumes_cancelled_subscription_even_on_same_plan(
        self,
        stripe_client,
    ):
        self.account.account_status = Account.Status.CANCELLED
        self.account.save()
        stripe_client.v1.subscriptions.retrieve.return_value = (
            self.stripe_subscription_object(item_id="si_existing")
        )

        response = self.client.post(reverse("change_plan"), {
            "plan_key": "micro",
        })

        self.assertRedirects(response, reverse("dashboard"))
        stripe_client.v1.subscriptions.update.assert_called_once()
        params = stripe_client.v1.subscriptions.update.call_args.kwargs["params"]  # noqa
        self.assertIs(params["cancel_at_period_end"], False)

    @patch("billing.views.client")
    def test_change_plan_handles_stripe_and_malformed_subscription_errors(
        self,
        stripe_client,
    ):
        stripe_client.v1.subscriptions.retrieve.side_effect = (
            stripe.StripeError("boom")
        )
        stripe_error = self.client.post(reverse("change_plan"), {
            "plan_key": "small",
        })

        stripe_client.v1.subscriptions.retrieve.side_effect = None
        stripe_client.v1.subscriptions.retrieve.return_value = (
            SimpleNamespace(items=SimpleNamespace(data=[]))
        )
        malformed = self.client.post(reverse("change_plan"), {
            "plan_key": "small",
        })

        self.assertRedirects(stripe_error, reverse("account_settings"))
        self.assertRedirects(malformed, reverse("account_settings"))
        stripe_client.v1.subscriptions.update.assert_not_called()


# ---------------------------------------------------------------------------
# billing_portal
# ---------------------------------------------------------------------------

@FAST_TEST_SETTINGS
class BillingOwnerOnlyTests(BillingTestMixin, TestCase):
    def setUp(self):
        cache.clear()
        self.plan = self.make_plan(stripe_price_id="price_micro")
        self.account = self.make_account(
            plan=self.plan, status=Account.Status.ACTIVE)
        staff_user, _profile = self.make_user_profile(
            "billing-staff",
            account=self.account,
            role=UserProfile.Role.STAFF,
        )
        self.login(staff_user)

    @patch("billing.views.client")
    def test_staff_cannot_use_billing_views(self, stripe_client):
        requests = [
            ("get", reverse("billing"), {"subscription_plan": "micro"}),
            ("post", reverse("billing"), {}),
            ("get", reverse("complete"), {"session_id": "cs_test"}),
            ("post", reverse("cancel_subscription"), {}),
            ("post", reverse("change_plan"), {"plan_key": "small"}),
        ]
        for method, url, data in requests:
            with self.subTest(method=method, url=url):
                response = getattr(self.client, method)(url, data)

                self.assertRedirects(
                    response, reverse("dashboard"),
                    fetch_redirect_response=False)

        # Nothing reached Stripe.
        self.assertEqual(stripe_client.mock_calls, [])


@FAST_TEST_SETTINGS
class BillingPortalViewTests(BillingTestMixin, TestCase):
    def setUp(self):
        self.account = self.make_account(
            status=Account.Status.ACTIVE,
            stripe_customer_id="cus_portal",
        )
        self.user, self.owner_profile = self.make_user_profile(
            "portal-owner", account=self.account)
        self.login(self.user)

    def test_portal_requires_login(self):
        self.client.logout()

        response = self.client.get(reverse("billing_portal"))

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith("/accounts/login/"))

    def test_portal_blocks_staff(self):
        staff_user, _profile = self.make_user_profile(
            "portal-staff",
            account=self.account,
            role=UserProfile.Role.STAFF,
        )
        self.login(staff_user)

        response = self.client.get(reverse("billing_portal"))

        self.assertRedirects(
            response, reverse("dashboard"), fetch_redirect_response=False)

    @patch("billing.views.client")
    def test_portal_redirects_to_fresh_stripe_session(self, stripe_client):
        stripe_client.v1.billing_portal.sessions.create.return_value = (
            SimpleNamespace(url="https://billing.stripe.com/session/test")
        )

        response = self.client.get(reverse("billing_portal"))

        self.assertRedirects(
            response,
            "https://billing.stripe.com/session/test",
            fetch_redirect_response=False,
        )
        stripe_client.v1.billing_portal.sessions.create.assert_called_once_with(  # noqa
            params={
                "customer": "cus_portal",
                "return_url": "http://testserver" + reverse(
                    "account_settings"),
            }
        )

    @patch("billing.views.client")
    def test_portal_redirects_back_when_no_stripe_customer(
        self,
        stripe_client,
    ):
        self.account.stripe_customer_id = None
        self.account.save()

        response = self.client.get(reverse("billing_portal"))

        self.assertRedirects(response, reverse("account_settings"))
        stripe_client.v1.billing_portal.sessions.create.assert_not_called()

    @patch("billing.views.client")
    def test_portal_redirects_back_on_stripe_error(self, stripe_client):
        stripe_client.v1.billing_portal.sessions.create.side_effect = (
            stripe.StripeError("boom")
        )

        response = self.client.get(reverse("billing_portal"))

        self.assertRedirects(response, reverse("account_settings"))


# ---------------------------------------------------------------------------
# Webhook endpoint
# ---------------------------------------------------------------------------

@FAST_TEST_SETTINGS
class StripeWebhookViewTests(BillingTestMixin, TestCase):
    def stripe_event(self, event_type, obj, previous_attributes=None):
        return AttrDict({
            "type": event_type,
            "data": AttrDict({
                "object": obj,
                "previous_attributes": previous_attributes or {},
            }),
        })

    def post_event(self, event):
        with patch(
            "billing.webhooks.stripe.Webhook.construct_event",
            return_value=event,
        ):
            return self.client.post(
                reverse("stripe_webhook"),
                data=b"{}",
                content_type="application/json",
                HTTP_STRIPE_SIGNATURE="sig",
            )

    def test_stripe_webhook_rejects_get(self):
        response = self.client.get(reverse("stripe_webhook"))

        self.assertEqual(response.status_code, 405)

    @patch("billing.webhooks.handle_checkout_complete")
    @patch("billing.webhooks.stripe.Webhook.construct_event")
    def test_stripe_webhook_verifies_and_dispatches_checkout_event(
        self,
        construct_event,
        handler,
    ):
        session = SimpleNamespace(customer="cus_123")
        construct_event.return_value = self.stripe_event(
            "checkout.session.completed",
            session,
        )

        response = self.client.post(
            reverse("stripe_webhook"),
            data=b"{}",
            content_type="application/json",
            HTTP_STRIPE_SIGNATURE="sig",
        )

        self.assertEqual(response.status_code, 200)
        handler.assert_called_once_with(session)

    def test_stripe_webhook_dispatches_each_event_type_to_its_handler(self):
        routes = {
            "invoice.paid": "handle_invoice_paid",
            "invoice.payment_failed": "handle_payment_failed",
            "customer.subscription.deleted": "handle_subscription_deleted",
            "customer.tax_id.updated": "handle_tax_id_updated",
        }
        for event_type, handler_name in routes.items():
            with self.subTest(event_type=event_type):
                obj = SimpleNamespace(id="x")
                with patch(f"billing.webhooks.{handler_name}") as handler:
                    response = self.post_event(
                        self.stripe_event(event_type, obj))

                self.assertEqual(response.status_code, 200)
                handler.assert_called_once_with(obj)

    @patch("billing.webhooks.handle_subscription_updated")
    def test_stripe_webhook_passes_previous_attributes_on_update(
        self,
        handler,
    ):
        obj = SimpleNamespace(id="sub_1")
        previous = {"cancel_at_period_end": False}

        response = self.post_event(self.stripe_event(
            "customer.subscription.updated", obj, previous))

        self.assertEqual(response.status_code, 200)
        handler.assert_called_once_with(obj, previous)

    def test_stripe_webhook_acknowledges_unhandled_event_types(self):
        response = self.post_event(
            self.stripe_event("customer.created", SimpleNamespace()))

        self.assertEqual(response.status_code, 200)

    @patch("billing.webhooks.stripe.Webhook.construct_event")
    def test_stripe_webhook_rejects_invalid_payload_and_signature(
        self,
        construct_event,
    ):
        construct_event.side_effect = ValueError("invalid")
        invalid_payload = self.client.post(
            reverse("stripe_webhook"),
            data=b"bad",
            content_type="application/json",
            HTTP_STRIPE_SIGNATURE="sig",
        )

        construct_event.side_effect = stripe.SignatureVerificationError(
            "invalid",
            "sig",
        )
        invalid_signature = self.client.post(
            reverse("stripe_webhook"),
            data=b"{}",
            content_type="application/json",
            HTTP_STRIPE_SIGNATURE="sig",
        )

        self.assertEqual(invalid_payload.status_code, 400)
        self.assertEqual(invalid_signature.status_code, 400)

    @patch("billing.webhooks.handle_invoice_paid")
    @patch("billing.webhooks.stripe.Webhook.construct_event")
    def test_stripe_webhook_returns_500_when_handler_raises(
        self,
        construct_event,
        handler,
    ):
        construct_event.return_value = self.stripe_event(
            "invoice.paid",
            SimpleNamespace(customer="cus_123"),
        )
        handler.side_effect = RuntimeError("db down")

        response = self.client.post(
            reverse("stripe_webhook"),
            data=b"{}",
            content_type="application/json",
            HTTP_STRIPE_SIGNATURE="sig",
        )

        self.assertEqual(response.status_code, 500)


# ---------------------------------------------------------------------------
# Webhook handlers
# ---------------------------------------------------------------------------

@FAST_TEST_SETTINGS
class StripeWebhookHandlerTests(BillingTestMixin, TestCase):
    def setUp(self):
        self.micro = self.make_plan(
            plan_key="micro",
            stripe_price_id="price_micro",
        )
        self.small = self.make_plan(
            plan_key="small",
            stripe_price_id="price_small",
        )
        # The session's subscription is live unless a test says otherwise
        patcher = patch(
            "billing.webhooks.subscription_has_ended", return_value=False)
        self.subscription_has_ended = patcher.start()
        self.addCleanup(patcher.stop)

    # --- checkout.session.completed ---

    @patch("billing.webhooks.send_order_confirm_email")
    @patch("billing.webhooks.get_plan_from_subscription")
    def test_checkout_complete_does_not_reactivate_ended_subscription(
        self,
        get_plan,
        send_email,
    ):
        # A late retry of the event after the subscription has ended
        account = self.make_account(
            plan=None,
            status=Account.Status.LOCKED,
            stripe_customer_id="cus_locked",
            stripe_subscription_id=None,
        )
        get_plan.return_value = self.micro
        self.subscription_has_ended.return_value = True

        handle_checkout_complete(self.make_session(
            customer="cus_locked", subscription="sub_ended"))

        account.refresh_from_db()
        self.assertEqual(account.account_status, Account.Status.LOCKED)
        self.assertIsNone(account.stripe_subscription_id)
        self.subscription_has_ended.assert_called_once_with("sub_ended")
        send_email.assert_not_called()

    @patch("billing.webhooks.send_order_confirm_email")
    def test_checkout_complete_logs_second_subscription_of_subscribed_account(  # noqa
        self,
        send_email,
    ):
        # E.g. a checkout in a second tab was paid as well: Stripe bills
        # it, so it must not be dropped silently.
        for status in (
            Account.Status.ACTIVE, Account.Status.GRACE,
            Account.Status.CANCELLED,
        ):
            with self.subTest(status=status):
                account = self.make_account(
                    plan=self.micro,
                    status=status,
                    stripe_customer_id=f"cus_{status}",
                    stripe_subscription_id=f"sub_first_{status}",
                )

                with self.assertLogs("billing.webhooks", level="ERROR") as logs:  # noqa
                    handle_checkout_complete(self.make_session(
                        customer=f"cus_{status}",
                        subscription=f"sub_second_{status}",
                    ))

                account.refresh_from_db()
                self.assertEqual(account.account_status, status)
                self.assertEqual(
                    account.stripe_subscription_id, f"sub_first_{status}")
                self.assertIn(f"sub_second_{status}", logs.output[0])
        send_email.assert_not_called()

    @patch("billing.webhooks.send_order_confirm_email")
    def test_checkout_complete_already_handled_is_silent(self, send_email):
        # views.complete() activated the account first: same subscription
        account = self.make_account(
            plan=self.micro,
            status=Account.Status.ACTIVE,
            stripe_customer_id="cus_done",
            stripe_subscription_id="sub_done",
        )

        with self.assertNoLogs("billing.webhooks", level="ERROR"):
            handle_checkout_complete(self.make_session(
                customer="cus_done", subscription="sub_done"))

        account.refresh_from_db()
        self.assertEqual(account.account_status, Account.Status.ACTIVE)
        send_email.assert_not_called()

    @patch("billing.utils.client")
    def test_checkout_complete_rejects_non_eu_billing_and_notifies_owner(
        self,
        stripe_client,
    ):
        account = self.make_account(
            plan=None,
            status=Account.Status.TRIAL,
            stripe_customer_id="cus_nonde",
            stripe_subscription_id=None,
        )
        self.make_user_profile(
            "reject-owner",
            account=account,
            role=UserProfile.Role.OWNER,
            email="reject-owner@example.com",
        )
        self.mock_non_eu_stripe(stripe_client)
        session = self.make_session(
            customer="cus_nonde", subscription="sub_nonde", country="US")

        handle_checkout_complete(session)

        account.refresh_from_db()
        self.assertEqual(account.account_status, Account.Status.LOCKED)
        self.assertIsNotNone(account.locked_at)
        self.assertIsNone(account.stripe_subscription_id)
        stripe_client.v1.subscriptions.cancel.assert_called_once_with(
            "sub_nonde"
        )
        stripe_client.v1.refunds.create.assert_called_once_with(
            params={"payment_intent": "pi_test"}
        )
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["reject-owner@example.com"])

    @patch("billing.utils.client")
    def test_checkout_complete_rejects_non_eu_checkout_only_once(
        self,
        stripe_client,
    ):
        account = self.make_account(
            plan=None,
            status=Account.Status.TRIAL,
            stripe_customer_id="cus_nonde",
            stripe_subscription_id=None,
        )
        self.make_user_profile(
            "reject-once-owner",
            account=account,
            email="reject-once@example.com",
        )
        self.mock_non_eu_stripe(stripe_client)
        session = self.make_session(
            customer="cus_nonde", subscription="sub_nonde", country="US")

        handle_checkout_complete(session)

        # A duplicate delivery (or the return_url view racing the webhook)
        # now sees the subscription already cancelled on Stripe's side.
        stripe_client.v1.subscriptions.retrieve.return_value = (
            SimpleNamespace(status="canceled", latest_invoice="in_test")
        )
        handle_checkout_complete(session)

        stripe_client.v1.subscriptions.cancel.assert_called_once_with(
            "sub_nonde")
        stripe_client.v1.refunds.create.assert_called_once()
        self.assertEqual(len(mail.outbox), 1)

    @patch("billing.webhooks.send_order_confirm_email")
    @patch("billing.webhooks.get_plan_from_subscription")
    def test_checkout_complete_activates_account_and_sends_email(
        self,
        get_plan,
        send_email,
    ):
        account = self.make_account(
            plan=None,
            status=Account.Status.TRIAL,
            stripe_customer_id="cus_checkout",
            stripe_subscription_id=None,
        )
        get_plan.return_value = self.micro
        session = self.make_session(
            customer="cus_checkout", subscription="sub_checkout")

        handle_checkout_complete(session)

        account.refresh_from_db()
        self.assertEqual(account.account_status, Account.Status.ACTIVE)
        self.assertEqual(account.stripe_subscription_id, "sub_checkout")
        self.assertEqual(account.subscription_plan, self.micro)
        self.assertEqual(
            account.subscription_start_date,
            datetime.fromtimestamp(1_700_000_000, tz=dt_timezone.utc),
        )
        send_email.assert_called_once_with(account)

    @patch("billing.webhooks.send_order_confirm_email")
    @patch("billing.webhooks.get_plan_from_subscription")
    def test_checkout_complete_activates_even_when_plan_unresolved(
        self,
        get_plan,
        send_email,
    ):
        account = self.make_account(
            plan=None,
            status=Account.Status.TRIAL,
            stripe_customer_id="cus_checkout",
            stripe_subscription_id=None,
        )
        get_plan.return_value = None

        handle_checkout_complete(self.make_session(
            customer="cus_checkout", subscription="sub_checkout"))

        account.refresh_from_db()
        self.assertEqual(account.account_status, Account.Status.ACTIVE)
        self.assertIsNone(account.subscription_plan)
        send_email.assert_called_once()

    @patch("billing.webhooks.send_order_confirm_email")
    @patch("billing.webhooks.get_plan_from_subscription")
    def test_checkout_complete_reactivates_locked_account_in_eu(
        self,
        get_plan,
        send_email,
    ):
        account = self.make_account(
            plan=None,
            status=Account.Status.LOCKED,
            stripe_customer_id="cus_locked",
            stripe_subscription_id=None,
        )
        account.locked_at = timezone.now() - timedelta(days=10)
        account.save()
        get_plan.return_value = self.micro

        handle_checkout_complete(self.make_session(
            customer="cus_locked", subscription="sub_new"))

        account.refresh_from_db()
        self.assertEqual(account.account_status, Account.Status.ACTIVE)
        self.assertEqual(account.stripe_subscription_id, "sub_new")
        self.assertIsNone(account.locked_at)  # reactivated

    @patch("billing.webhooks.send_order_confirm_email")
    @patch("billing.webhooks.get_plan_from_subscription")
    def test_checkout_complete_survives_email_failure(
        self,
        get_plan,
        send_email,
    ):
        account = self.make_account(
            plan=None,
            status=Account.Status.TRIAL,
            stripe_customer_id="cus_checkout",
            stripe_subscription_id=None,
        )
        get_plan.return_value = self.micro
        send_email.side_effect = RuntimeError("brevo down")

        handle_checkout_complete(self.make_session(
            customer="cus_checkout", subscription="sub_checkout"))

        account.refresh_from_db()
        self.assertEqual(account.account_status, Account.Status.ACTIVE)

    @patch("billing.webhooks.send_order_confirm_email")
    def test_checkout_complete_is_noop_for_missing_ids_or_active_account(
        self,
        send_email,
    ):
        active_account = self.make_account(
            status=Account.Status.ACTIVE,
            stripe_customer_id="cus_active",
        )

        handle_checkout_complete(SimpleNamespace(
            customer=None,
            subscription="sub_missing",
            created=1_700_000_000,
        ))
        handle_checkout_complete(SimpleNamespace(
            customer="cus_active",
            subscription="sub_active",
            created=1_700_000_000,
        ))
        handle_checkout_complete(SimpleNamespace(
            customer="cus_unknown",
            subscription="sub_unknown",
            created=1_700_000_000,
        ))

        active_account.refresh_from_db()
        self.assertEqual(active_account.stripe_subscription_id, "sub_test")
        send_email.assert_not_called()

    # --- invoice.paid ---

    @patch("billing.webhooks.get_plan_from_subscription")
    def test_invoice_paid_updates_period_status_and_plan(self, get_plan):
        account = self.make_account(
            plan=None,
            status=Account.Status.GRACE,
            stripe_customer_id="cus_invoice",
            stripe_subscription_id="sub_invoice",
        )
        get_plan.return_value = self.small
        period_end = int(
            datetime(2026, 8, 31, tzinfo=dt_timezone.utc).timestamp()
        )
        invoice = SimpleNamespace(
            customer="cus_invoice",
            lines=SimpleNamespace(
                data=[SimpleNamespace(period=SimpleNamespace(end=period_end))]
            ),
        )

        handle_invoice_paid(invoice)

        account.refresh_from_db()
        self.assertEqual(account.account_status, Account.Status.ACTIVE)
        self.assertEqual(account.subscription_plan, self.small)
        self.assertEqual(account.current_period_end.year, 2026)
        self.assertEqual(account.current_period_end.month, 8)

    @patch("billing.webhooks.get_plan_from_subscription")
    def test_invoice_paid_keeps_period_when_invoice_has_no_lines(
        self,
        get_plan,
    ):
        original_end = timezone.now() + timedelta(days=10)
        account = self.make_account(
            stripe_customer_id="cus_invoice",
            stripe_subscription_id="sub_invoice",
            current_period_end=original_end,
        )
        get_plan.return_value = self.micro

        handle_invoice_paid(SimpleNamespace(customer="cus_invoice"))

        account.refresh_from_db()
        self.assertEqual(account.current_period_end, original_end)

    @patch("billing.webhooks.get_plan_from_subscription")
    def test_invoice_paid_skips_plan_lookup_without_subscription_id(
        self,
        get_plan,
    ):
        account = self.make_account(
            status=Account.Status.TRIAL,
            stripe_customer_id="cus_early",
            stripe_subscription_id=None,
        )

        handle_invoice_paid(SimpleNamespace(customer="cus_early"))

        get_plan.assert_not_called()
        account.refresh_from_db()
        self.assertEqual(account.account_status, Account.Status.TRIAL)

    def test_invoice_paid_is_noop_for_unknown_customer(self):
        with self.assertLogs("billing.webhooks", level="ERROR"):
            handle_invoice_paid(SimpleNamespace(customer="cus_unknown"))

    # --- invoice.payment_failed ---

    @patch("billing.webhooks.send_payment_failed_email")
    def test_payment_failed_moves_account_to_grace_and_is_idempotent(
        self,
        send_email,
    ):
        account = self.make_account(
            status=Account.Status.ACTIVE,
            stripe_customer_id="cus_failed",
        )
        invoice = SimpleNamespace(customer="cus_failed")

        handle_payment_failed(invoice)
        handle_payment_failed(invoice)

        account.refresh_from_db()
        self.assertEqual(account.account_status, Account.Status.GRACE)
        send_email.assert_called_once_with(account)

    @patch("billing.webhooks.send_payment_failed_email")
    def test_payment_failed_only_moves_active_accounts_to_grace(
        self,
        send_email,
    ):
        for status in (
            Account.Status.CANCELLED,
            Account.Status.LOCKED,
            Account.Status.TRIAL,
        ):
            with self.subTest(status=status):
                account = self.make_account(
                    status=status,
                    stripe_customer_id=f"cus_{status}",
                    stripe_subscription_id=f"sub_{status}",
                )

                handle_payment_failed(
                    SimpleNamespace(customer=f"cus_{status}"))

                account.refresh_from_db()
                self.assertEqual(account.account_status, status)
        send_email.assert_not_called()

    @patch("billing.webhooks.get_plan_from_subscription", return_value=None)
    @patch("billing.webhooks.send_payment_failed_email")
    @patch("billing.views.send_subscription_cancelled_email")
    @patch("billing.views.client")
    def test_cancelling_during_grace_stays_cancelled_through_retries(
        self,
        stripe_client,
        cancelled_email,
        failed_email,
        get_plan,
    ):
        # Stripe retries a failed invoice several times. An owner who
        # cancels in between must stay CANCELLED, whatever the retries do,
        # because Stripe still ends the subscription at the period end.
        account = self.make_account(
            status=Account.Status.ACTIVE, stripe_customer_id="cus_retry")
        owner, _ = self.make_user_profile("retry-owner", account=account)
        invoice = SimpleNamespace(customer="cus_retry")

        handle_payment_failed(invoice)  # first attempt fails
        self.client.force_login(owner)
        self.client.post(reverse("cancel_subscription"))
        handle_payment_failed(invoice)  # a retry fails
        handle_invoice_paid(invoice)  # a later retry succeeds

        account.refresh_from_db()
        self.assertEqual(account.account_status, Account.Status.CANCELLED)
        failed_email.assert_called_once()  # only for the first failure
        cancelled_email.assert_called_once()

    @patch("billing.webhooks.send_payment_failed_email")
    def test_payment_failed_survives_email_failure(self, send_email):
        account = self.make_account(
            status=Account.Status.ACTIVE,
            stripe_customer_id="cus_failed",
        )
        send_email.side_effect = RuntimeError("brevo down")

        with self.assertLogs("billing.webhooks", level="ERROR"):
            handle_payment_failed(SimpleNamespace(customer="cus_failed"))

        account.refresh_from_db()
        self.assertEqual(account.account_status, Account.Status.GRACE)

    @patch("billing.webhooks.send_payment_failed_email")
    def test_payment_failed_is_noop_for_unknown_customer(self, send_email):
        handle_payment_failed(SimpleNamespace(customer="cus_unknown"))

        send_email.assert_not_called()

    # --- customer.subscription.updated ---

    @patch("billing.webhooks.send_subscription_updated_email")
    def test_subscription_updated_changes_plan_and_period(
        self,
        send_email,
    ):
        account = self.make_account(
            plan=self.micro,
            status=Account.Status.ACTIVE,
            stripe_subscription_id="sub_updated",
        )
        period_end = int(
            datetime(2026, 9, 30, tzinfo=dt_timezone.utc).timestamp()
        )
        subscription = self.stripe_subscription_object(
            subscription_id="sub_updated",
            price_id="price_small",
            period_end=period_end,
        )

        handle_subscription_updated(subscription, previous_attributes={})

        account.refresh_from_db()
        self.assertEqual(account.subscription_plan, self.small)
        self.assertEqual(account.current_period_end.month, 9)
        send_email.assert_called_once_with(account)

    @patch("billing.webhooks.send_subscription_updated_email")
    def test_subscription_updated_ignores_unknown_price(self, send_email):
        account = self.make_account(
            plan=self.micro,
            stripe_subscription_id="sub_updated",
        )
        subscription = self.stripe_subscription_object(
            subscription_id="sub_updated",
            price_id="price_unknown",
        )

        handle_subscription_updated(subscription, previous_attributes={})

        account.refresh_from_db()
        self.assertEqual(account.subscription_plan, self.micro)
        send_email.assert_not_called()

    @patch("billing.webhooks.send_subscription_updated_email")
    def test_subscription_updated_does_not_email_when_plan_unchanged(
        self,
        send_email,
    ):
        self.make_account(
            plan=self.micro,
            stripe_subscription_id="sub_same",
        )
        subscription = self.stripe_subscription_object(
            subscription_id="sub_same", price_id="price_micro")

        handle_subscription_updated(subscription, previous_attributes={})

        send_email.assert_not_called()

    @patch("billing.webhooks.send_subscription_cancelled_email")
    def test_subscription_updated_marks_account_cancelled_when_toggle_enabled(
        self,
        send_email,
    ):
        account = self.make_account(
            plan=self.micro,
            status=Account.Status.ACTIVE,
            stripe_subscription_id="sub_cancel_toggle",
        )
        subscription = self.stripe_subscription_object(
            subscription_id="sub_cancel_toggle",
            price_id="price_micro",
            cancel_at_period_end=True,
        )

        handle_subscription_updated(
            subscription,
            previous_attributes={"cancel_at_period_end": False},
        )

        account.refresh_from_db()
        self.assertEqual(account.account_status, Account.Status.CANCELLED)
        send_email.assert_called_once_with(account)

    @patch("billing.webhooks.send_subscription_cancelled_email")
    def test_subscription_updated_does_not_resend_cancel_email_when_already_cancelled(  # noqa
        self,
        send_email,
    ):
        self.make_account(
            plan=self.micro,
            status=Account.Status.CANCELLED,
            stripe_subscription_id="sub_cancel_toggle",
        )
        subscription = self.stripe_subscription_object(
            subscription_id="sub_cancel_toggle",
            price_id="price_micro",
            cancel_at_period_end=True,
        )

        handle_subscription_updated(
            subscription,
            previous_attributes={"cancel_at_period_end": False},
        )

        send_email.assert_not_called()

    @patch("billing.webhooks.send_subscription_reactivated_email")
    def test_subscription_updated_reactivates_cancelled_account(
        self,
        send_email,
    ):
        account = self.make_account(
            plan=self.micro,
            status=Account.Status.CANCELLED,
            stripe_subscription_id="sub_reactivate",
        )
        subscription = self.stripe_subscription_object(
            subscription_id="sub_reactivate",
            price_id="price_micro",
            cancel_at_period_end=False,
        )

        handle_subscription_updated(
            subscription,
            previous_attributes={"cancel_at_period_end": True},
        )

        account.refresh_from_db()
        self.assertEqual(account.account_status, Account.Status.ACTIVE)
        send_email.assert_called_once_with(account)

    @patch("billing.webhooks.send_subscription_reactivated_email")
    @patch("billing.webhooks.send_subscription_updated_email")
    def test_subscription_updated_reactivation_with_plan_change_sends_only_plan_email(  # noqa
        self,
        updated_email,
        reactivated_email,
    ):
        account = self.make_account(
            plan=self.micro,
            status=Account.Status.CANCELLED,
            stripe_subscription_id="sub_both",
        )
        subscription = self.stripe_subscription_object(
            subscription_id="sub_both",
            price_id="price_small",
            cancel_at_period_end=False,
        )

        handle_subscription_updated(
            subscription,
            previous_attributes={"cancel_at_period_end": True},
        )

        account.refresh_from_db()
        self.assertEqual(account.account_status, Account.Status.ACTIVE)
        self.assertEqual(account.subscription_plan, self.small)
        updated_email.assert_called_once_with(account)
        reactivated_email.assert_not_called()

    @patch("billing.webhooks.send_subscription_reactivated_email")
    def test_subscription_updated_keeps_cancelled_status_without_toggle_change(  # noqa
        self,
        send_email,
    ):
        account = self.make_account(
            plan=self.micro,
            status=Account.Status.CANCELLED,
            stripe_subscription_id="sub_still_cancelled",
        )
        subscription = self.stripe_subscription_object(
            subscription_id="sub_still_cancelled",
            price_id="price_micro",
            cancel_at_period_end=False,
        )

        handle_subscription_updated(subscription, previous_attributes={})

        account.refresh_from_db()
        self.assertEqual(account.account_status, Account.Status.CANCELLED)
        send_email.assert_not_called()

    def test_subscription_updated_is_noop_for_unknown_subscription(self):
        with self.assertLogs("billing.webhooks", level="ERROR"):
            handle_subscription_updated(
                self.stripe_subscription_object(subscription_id="sub_unknown"),
                previous_attributes={},
            )

    # --- customer.subscription.deleted ---

    @patch("billing.webhooks.send_access_ended_email")
    def test_subscription_deleted_locks_account_and_clears_subscription(
        self,
        send_email,
    ):
        account = self.make_account(
            plan=self.micro,
            status=Account.Status.CANCELLED,
            stripe_subscription_id="sub_deleted",
        )
        subscription = SimpleNamespace(id="sub_deleted")

        handle_subscription_deleted(subscription)

        account.refresh_from_db()
        self.assertEqual(account.account_status, Account.Status.LOCKED)
        self.assertIsNone(account.stripe_subscription_id)
        self.assertIsNone(account.subscription_plan)
        self.assertIsNone(account.current_period_end)
        self.assertIsNotNone(account.locked_at)
        send_email.assert_called_once_with(account)

    @patch("billing.webhooks.send_access_ended_email")
    def test_subscription_deleted_is_noop_for_unknown_subscription(
        self,
        send_email,
    ):
        handle_subscription_deleted(SimpleNamespace(id="sub_unknown"))

        send_email.assert_not_called()

    @patch("billing.webhooks.send_access_ended_email")
    def test_subscription_deleted_survives_email_failure(self, send_email):
        account = self.make_account(
            plan=self.micro,
            status=Account.Status.CANCELLED,
            stripe_subscription_id="sub_deleted",
        )
        send_email.side_effect = RuntimeError("brevo down")

        handle_subscription_deleted(SimpleNamespace(id="sub_deleted"))

        account.refresh_from_db()
        self.assertEqual(account.account_status, Account.Status.LOCKED)


@FAST_TEST_SETTINGS
class AdminResetOnPlanChangeTests(BillingTestMixin, TestCase):
    """A switch to fewer admin places turns every admin back into staff."""

    def setUp(self):
        self.small = self.make_plan(
            plan_key="small", max_seats=10, max_admins=0)
        self.plus = self.make_plan(
            plan_key="plus", max_seats=25, max_admins=1)
        self.premium = self.make_plan(
            plan_key="premium", max_seats=50, max_admins=2)

    def make_account_with_admins(self, plan, admins=2, suffix="a"):
        account = self.make_account(
            plan=plan, stripe_customer_id=f"cus_{suffix}",
            stripe_subscription_id=f"sub_{suffix}")
        self.make_user_profile(f"owner-{suffix}", account=account)
        profiles = [
            self.make_user_profile(
                f"admin-{suffix}-{i}", account=account,
                role=UserProfile.Role.ADMIN)[1]
            for i in range(admins)
        ]
        return account, profiles

    def roles(self, profiles):
        for profile in profiles:
            profile.refresh_from_db()
        return [profile.role for profile in profiles]

    def change_plan_via_webhook(self, account, plan):
        handle_subscription_updated(
            self.stripe_subscription_object(
                subscription_id=account.stripe_subscription_id,
                price_id=plan.stripe_price_id,
            ),
            previous_attributes={},
        )

    @patch("billing.webhooks.send_subscription_updated_email")
    def test_downgrade_to_fewer_admin_places_resets_every_admin(self, _):
        # Premium (2) -> Plus (1): both go back, not just one
        account, admins = self.make_account_with_admins(self.premium)

        self.change_plan_via_webhook(account, self.plus)

        account.refresh_from_db()
        self.assertEqual(account.subscription_plan, self.plus)
        self.assertEqual(
            self.roles(admins), [UserProfile.Role.STAFF] * 2)

    @patch("billing.webhooks.send_subscription_updated_email")
    def test_downgrade_to_a_plan_without_admins_resets_the_admin(self, _):
        account, admins = self.make_account_with_admins(self.plus, admins=1)

        self.change_plan_via_webhook(account, self.small)

        self.assertEqual(self.roles(admins), [UserProfile.Role.STAFF])

    @patch("billing.webhooks.send_subscription_updated_email")
    def test_upgrade_keeps_the_admins(self, _):
        account, admins = self.make_account_with_admins(self.plus, admins=1)

        self.change_plan_via_webhook(account, self.premium)

        self.assertEqual(self.roles(admins), [UserProfile.Role.ADMIN])

    @patch("billing.webhooks.send_subscription_updated_email")
    def test_other_accounts_keep_their_admins(self, _):
        account, _admins = self.make_account_with_admins(self.premium)
        _other, other_admins = self.make_account_with_admins(
            self.premium, suffix="b")

        self.change_plan_via_webhook(account, self.small)

        self.assertEqual(
            self.roles(other_admins), [UserProfile.Role.ADMIN] * 2)

    @patch("billing.webhooks.send_access_ended_email")
    def test_ended_subscription_resets_every_admin(self, _):
        account, admins = self.make_account_with_admins(self.premium)

        handle_subscription_deleted(
            SimpleNamespace(id=account.stripe_subscription_id))

        self.assertEqual(
            self.roles(admins), [UserProfile.Role.STAFF] * 2)

    @patch("billing.views.client")
    def test_change_plan_does_not_block_a_downgrade_with_admins(
        self, stripe_client,
    ):
        account, admins = self.make_account_with_admins(self.premium)
        owner = account.user_profiles.get(role=UserProfile.Role.OWNER)
        self.login(owner.user)
        stripe_client.v1.subscriptions.retrieve.return_value = (
            self.stripe_subscription_object(item_id="si_existing")
        )

        response = self.client.post(
            reverse("change_plan"), {"plan_key": "small"})

        self.assertRedirects(response, reverse("dashboard"))
        stripe_client.v1.subscriptions.update.assert_called_once()
        # The reset happens when Stripe confirms (webhook), not here
        self.assertEqual(
            self.roles(admins), [UserProfile.Role.ADMIN] * 2)


class TaxIdUpdatedWebhookTests(TestCase):
    def make_tax_id(self, status, tax_type="eu_vat"):
        return SimpleNamespace(
            id="txi_test",
            customer="cus_test",
            type=tax_type,
            verification=SimpleNamespace(status=status),
        )

    @patch("billing.utils.client")
    def test_unverified_eu_vat_id_is_removed(self, client):
        handle_tax_id_updated(self.make_tax_id("unverified"))

        client.v1.customers.tax_ids.delete.assert_called_once_with(
            "cus_test", "txi_test")

    @patch("billing.utils.client")
    def test_verified_pending_or_unavailable_vat_id_is_kept(self, client):
        for status in ("verified", "pending", "unavailable"):
            with self.subTest(status=status):
                handle_tax_id_updated(self.make_tax_id(status))

        client.v1.customers.tax_ids.delete.assert_not_called()

    @patch("billing.utils.client")
    def test_non_eu_vat_tax_id_is_kept(self, client):
        handle_tax_id_updated(self.make_tax_id("unverified", "gb_vat"))

        client.v1.customers.tax_ids.delete.assert_not_called()

    @patch("billing.utils.client")
    def test_failed_removal_is_raised_so_stripe_retries(self, client):
        # The webhook view turns the exception into a 500, and Stripe
        # resends the event, instead of the invalid VAT ID staying on the
        # customer (and reverse charge being applied) without anyone
        # noticing.
        client.v1.customers.tax_ids.delete.side_effect = stripe.StripeError(
            "boom")

        with self.assertLogs("billing.utils", level="ERROR"):
            with self.assertRaises(stripe.StripeError):
                handle_tax_id_updated(self.make_tax_id("unverified"))


@FAST_TEST_SETTINGS
class SignedStripeWebhookTests(BillingTestMixin, TestCase):
    """
    The other webhook tests mock construct_event and use SimpleNamespace.
    These send a real signed payload, so the signature check, Stripe's
    own event objects and the handlers are tested together.
    """

    def post_signed(self, event, secret="whsec_test"):
        payload = json.dumps(event)
        timestamp = int(time.time())
        signature = hmac.new(
            secret.encode(),
            f"{timestamp}.{payload}".encode(),
            hashlib.sha256,
        ).hexdigest()
        return self.client.post(
            reverse("stripe_webhook"),
            data=payload,
            content_type="application/json",
            HTTP_STRIPE_SIGNATURE=f"t={timestamp},v1={signature}",
        )

    def event(self, event_type, obj):
        return {
            "id": "evt_test",
            "object": "event",
            "type": event_type,
            "data": {"object": obj},
        }

    def test_subscription_update_changes_plan_and_period(self):
        micro = self.make_plan(plan_key="micro", stripe_price_id="price_micro")
        small = self.make_plan(plan_key="small", stripe_price_id="price_small")
        account = self.make_account(plan=micro, stripe_subscription_id="sub_1")

        # No previous_attributes in the event: the view must cope with that.
        response = self.post_signed(self.event(
            "customer.subscription.updated",
            stripe_subscription_payload(
                subscription_id="sub_1", price_id="price_small"),
        ))

        self.assertEqual(response.status_code, 200)
        account.refresh_from_db()
        self.assertEqual(account.subscription_plan, small)
        self.assertEqual(
            account.current_period_end,
            datetime.fromtimestamp(1_790_000_000, tz=dt_timezone.utc),
        )

    @patch("billing.utils.client")
    @patch("billing.webhooks.get_plan_from_subscription")
    def test_checkout_completed_activates_account(
        self,
        get_plan,
        utils_client,
    ):
        get_plan.return_value = self.make_plan()
        utils_client.v1.subscriptions.retrieve.return_value = (
            stripe.Subscription.construct_from(
                {"id": "sub_new", "object": "subscription",
                 "status": "active"},
                "sk_test",
            )
        )
        account = self.make_account(
            status=Account.Status.TRIAL,
            stripe_customer_id="cus_new",
            stripe_subscription_id=None,
        )
        self.make_user_profile(
            "signed-owner", account=account, email="signed@example.com")

        response = self.post_signed(self.event(
            "checkout.session.completed",
            {
                "id": "cs_test",
                "object": "checkout.session",
                "customer": "cus_new",
                "subscription": "sub_new",
                "created": 1_700_000_000,
                "customer_details": {
                    "email": "signed@example.com",
                    "address": {"country": "DE"},
                },
            },
        ))

        self.assertEqual(response.status_code, 200)
        account.refresh_from_db()
        self.assertEqual(account.account_status, Account.Status.ACTIVE)
        self.assertEqual(account.stripe_subscription_id, "sub_new")
        self.assertEqual(mail.outbox[0].to, ["signed@example.com"])

    def test_event_signed_with_another_secret_is_rejected(self):
        micro = self.make_plan(plan_key="micro", stripe_price_id="price_micro")
        self.make_plan(plan_key="small", stripe_price_id="price_small")
        account = self.make_account(plan=micro, stripe_subscription_id="sub_1")

        response = self.post_signed(
            self.event(
                "customer.subscription.updated",
                stripe_subscription_payload(
                    subscription_id="sub_1", price_id="price_small"),
            ),
            secret="whsec_attacker",
        )

        self.assertEqual(response.status_code, 400)
        account.refresh_from_db()
        self.assertEqual(account.subscription_plan, micro)

    @override_settings(STRIPE_WH_SECRET="")
    def test_event_is_rejected_while_webhook_secret_is_unset(self):
        # construct_event() accepts an event signed with an empty key, so
        # with the secret unset anyone could forge events.
        micro = self.make_plan(plan_key="micro", stripe_price_id="price_micro")
        self.make_plan(plan_key="small", stripe_price_id="price_small")
        account = self.make_account(plan=micro, stripe_subscription_id="sub_1")

        response = self.post_signed(
            self.event(
                "customer.subscription.updated",
                stripe_subscription_payload(
                    subscription_id="sub_1", price_id="price_small"),
            ),
            secret="",
        )

        self.assertEqual(response.status_code, 500)
        account.refresh_from_db()
        self.assertEqual(account.subscription_plan, micro)


class StripeTestKeyCheckTests(TestCase):
    """Portfolio project: live Stripe keys must never be configured."""

    def run_check(self):
        from .checks import stripe_keys_are_test_keys
        return stripe_keys_are_test_keys(None)

    @override_settings(STRIPE_SECRET_KEY="sk_test_abc",
                       STRIPE_PUBLIC_KEY="pk_test_abc")
    def test_test_keys_pass(self):
        self.assertEqual(self.run_check(), [])

    @override_settings(STRIPE_SECRET_KEY="", STRIPE_PUBLIC_KEY="")
    def test_missing_keys_pass(self):
        # Local development and the test suite run without keys
        self.assertEqual(self.run_check(), [])

    def test_live_keys_are_errors(self):
        cases = {
            "STRIPE_SECRET_KEY": ("sk_live_abc", "rk_live_abc"),
            "STRIPE_PUBLIC_KEY": ("pk_live_abc",),
        }
        for name, values in cases.items():
            for value in values:
                with self.subTest(name=name, value=value):
                    with override_settings(**{name: value}):
                        errors = self.run_check()
                    self.assertEqual([e.id for e in errors], ["billing.E001"])
                    self.assertIn(name, errors[0].msg)

    def test_check_is_registered(self):
        from django.core import checks
        from .checks import stripe_keys_are_test_keys
        self.assertIn(stripe_keys_are_test_keys,
                      checks.registry.registry.get_checks())
