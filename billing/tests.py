# billing/tests.py

import json
from datetime import datetime, timedelta, timezone as dt_timezone
from types import SimpleNamespace
from unittest.mock import patch

import stripe
from django.contrib.auth.models import User
from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from business.models import BusinessDetails
from profiles.models import Account, UserProfile

from .models import SubscriptionPlan
from .utils import (
    get_plan_from_subscription,
    send_access_ended_email,
    send_order_confirm_email,
    send_payment_failed_email,
    send_subscription_cancelled_email,
    send_subscription_reactivated_email,
    send_subscription_updated_email,
)
from .webhooks import (
    handle_checkout_complete,
    handle_invoice_paid,
    handle_payment_failed,
    handle_subscription_deleted,
    handle_subscription_updated,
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
        stripe_price_id=None,
        is_active=True,
    ):
        return SubscriptionPlan.objects.create(
            plan_key=plan_key,
            display_name=display_name or plan_key.title(),
            description=f"{plan_key.title()} plan",
            price_eur=price,
            max_seats=max_seats,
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
            name="Test GmbH",
            country="DE",
            street_address="Main Street",
            house_number="1",
            postal_code="10115",
            city="Berlin",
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


@FAST_TEST_SETTINGS
class SubscriptionPlanModelTests(BillingTestMixin, TestCase):
    def test_subscription_plan_string_includes_display_name_and_key(self):
        plan = self.make_plan(plan_key="micro", display_name="Micro")

        self.assertEqual(str(plan), "Micro (micro)")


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

        self.assertEqual(len(mail.outbox), 6)
        self.assertTrue(
            all(message.to == ["owner@example.com"] for message in mail.outbox)
        )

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


@FAST_TEST_SETTINGS
class BillingCheckoutViewTests(BillingTestMixin, TestCase):
    def setUp(self):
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

        self.client.post(
            reverse("billing"),
            data=json.dumps({"price_id": "price_micro"}),
            content_type="application/json",
        )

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
            session_params["customer_update"], {"address": "auto"}
        )

    def test_get_checkout_requires_active_plan_key(self):
        response = self.client.get(reverse("billing"), {
            "subscription_plan": "unknown",
        })

        self.assertRedirects(response, reverse("pricing"))

    def test_get_checkout_renders_active_plan_context(self):
        response = self.client.get(reverse("billing"), {
            "subscription_plan": self.plan.plan_key,
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["STRIPE_PUBLIC_KEY"], "pk_test")
        self.assertEqual(response.context["price_id"], "price_micro")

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

        response = self.client.post(
            reverse("billing"),
            data=json.dumps({"price_id": "price_micro"}),
            content_type="application/json",
        )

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

        response = self.client.post(
            reverse("billing"),
            data=json.dumps({"price_id": "price_micro"}),
            content_type="application/json",
        )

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

        response = self.client.post(
            reverse("billing"),
            data=json.dumps({"price_id": "price_micro"}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 502)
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

        response = self.client.post(
            reverse("billing"),
            data=json.dumps({"price_id": "price_micro"}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 502)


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
        self.user, _ = self.make_user_profile(
            "complete-user",
            account=self.account,
        )
        self.login(self.user)

    @patch("billing.utils.client")
    @patch("billing.views.client")
    def test_complete_rejects_non_german_billing_address(
        self,
        views_stripe_client,
        utils_stripe_client,
    ):
        session = self.complete_session()
        session.customer_details = SimpleNamespace(
            email="customer@example.com",
            address=SimpleNamespace(country="FR"),
        )
        views_stripe_client.v1.checkout.sessions.retrieve.return_value = session  # noqa
        utils_stripe_client.v1.subscriptions.retrieve.return_value = (
            SimpleNamespace(latest_invoice="in_test")
        )
        utils_stripe_client.v1.invoices.retrieve.return_value = (
            SimpleNamespace(payment_intent="pi_test")
        )

        response = self.client.get(reverse("complete"), {
            "session_id": "cs_test",
        })

        self.account.refresh_from_db()
        self.assertRedirects(response, reverse("pricing"))
        self.assertEqual(self.account.account_status, Account.Status.TRIAL)
        utils_stripe_client.v1.subscriptions.cancel.assert_called_once_with(
            "sub_completed"
        )
        utils_stripe_client.v1.refunds.create.assert_called_once_with(
            params={"payment_intent": "pi_test"}
        )
        self.assertEqual(len(mail.outbox), 1)

    def complete_session(self, *, account_id=None, status="complete"):
        return SimpleNamespace(
            status=status,
            customer="cus_completed",
            subscription="sub_completed",
            client_reference_id=str(account_id or self.account.id),
            created=1_700_000_000,
            customer_details=SimpleNamespace(
                email="customer@example.com",
                address=SimpleNamespace(country="DE"),
            ),
        )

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
        self.assertEqual(self.account.account_status, Account.Status.ACTIVE)
        self.assertEqual(self.account.subscription_plan, self.plan)
        self.assertEqual(self.account.stripe_customer_id, "cus_completed")
        self.assertEqual(self.account.stripe_subscription_id, "sub_completed")
        send_email.assert_called_once_with(self.account)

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

    def test_cancel_subscription_requires_post(self):
        response = self.client.get(reverse("cancel_subscription"))

        self.assertRedirects(response, reverse("account_settings"))

    @patch("billing.views.client")
    def test_cancel_subscription_marks_account_cancelled(self, stripe_client):
        response = self.client.post(reverse("cancel_subscription"))

        self.account.refresh_from_db()
        self.assertRedirects(response, reverse("account_settings"))
        self.assertEqual(self.account.account_status, Account.Status.CANCELLED)
        stripe_client.v1.subscriptions.update.assert_called_once_with(
            "sub_existing",
            params={"cancel_at_period_end": True},
        )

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
    def test_change_plan_rejects_same_active_plan(self, stripe_client):
        response = self.client.post(reverse("change_plan"), {
            "plan_key": "micro",
        })

        self.assertRedirects(response, reverse("account_settings"))
        stripe_client.v1.subscriptions.retrieve.assert_not_called()

    @patch("billing.views.client")
    def test_change_plan_blocks_when_active_users_exceed_target_plan(
        self,
        stripe_client,
    ):
        self.make_user_profile(
            "staff-one",
            account=self.account,
            role=UserProfile.Role.STAFF,
        )
        self.make_user_profile(
            "staff-two",
            account=self.account,
            role=UserProfile.Role.STAFF,
        )

        response = self.client.post(reverse("change_plan"), {
            "plan_key": "micro",
        })

        self.assertRedirects(response, reverse("account_settings"))
        stripe_client.v1.subscriptions.retrieve.assert_not_called()

    @patch("billing.views.client")
    def test_change_plan_updates_existing_stripe_subscription(self, stripe_client):  # noqa
        stripe_client.v1.subscriptions.retrieve.return_value = (
            self.stripe_subscription_object(item_id="si_existing")
        )

        response = self.client.post(reverse("change_plan"), {
            "plan_key": "small",
        })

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

    @patch("billing.utils.client")
    def test_checkout_complete_rejects_non_german_billing_and_notifies_owner(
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
        stripe_client.v1.subscriptions.retrieve.return_value = SimpleNamespace(
            latest_invoice="in_test",
        )
        stripe_client.v1.invoices.retrieve.return_value = SimpleNamespace(
            payment_intent="pi_test",
        )
        session = SimpleNamespace(
            customer="cus_nonde",
            subscription="sub_nonde",
            created=1_700_000_000,
            customer_details=SimpleNamespace(
                address=SimpleNamespace(country="FR"),
            ),
        )

        handle_checkout_complete(session)

        account.refresh_from_db()
        self.assertEqual(account.account_status, Account.Status.TRIAL)
        self.assertIsNone(account.stripe_subscription_id)
        stripe_client.v1.subscriptions.cancel.assert_called_once_with(
            "sub_nonde"
        )
        stripe_client.v1.refunds.create.assert_called_once_with(
            params={"payment_intent": "pi_test"}
        )
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["reject-owner@example.com"])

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
        session = SimpleNamespace(
            customer="cus_checkout",
            subscription="sub_checkout",
            created=1_700_000_000,
            customer_details=SimpleNamespace(
                address=SimpleNamespace(country="DE"),
            ),
        )

        handle_checkout_complete(session)

        account.refresh_from_db()
        self.assertEqual(account.account_status, Account.Status.ACTIVE)
        self.assertEqual(account.stripe_subscription_id, "sub_checkout")
        self.assertEqual(account.subscription_plan, self.micro)
        send_email.assert_called_once_with(account)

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
