# profiles/management/commands/purge_locked_accounts.py
import logging
import datetime

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from profiles.models import (
    Account, Invitation,
    SubdivisionHistory, WorkWeekendsHistory,
)
from attendance.models import Leave, EmployeeLeaveYear, WorkingHours

logger = logging.getLogger(__name__)

# How long an account stays LOCKED before its data is purged.
LOCKED_PERIOD_DAYS = 60


class Command(BaseCommand):
    help = (
        "Anonymizes and deletes personal data for accounts that have "
        "been LOCKED for longer than the grace period. Intended to run "
        "daily via a scheduled task (e.g. Scalingo Scheduler)."
    )

    def handle(self, *args, **options):
        cutoff = timezone.now() - datetime.timedelta(days=LOCKED_PERIOD_DAYS)

        accounts = Account.objects.filter(
            account_status=Account.Status.LOCKED,
            locked_at__isnull=False,
            locked_at__lte=cutoff,
            data_purged_at__isnull=True,
        )

        purged_count = 0
        for account in accounts:
            try:
                if self._purge_account(account.pk):
                    purged_count += 1
            except Exception as e:
                logger.error(
                    f"Failed to purge account {account.pk}: {e}",
                    exc_info=True,
                )

        self.stdout.write(
            self.style.SUCCESS(f"Purged {purged_count} account(s)."))

    def _purge_account(self, account_id):
        with transaction.atomic():
            # Lock and re-check: an account could have been reactivated
            # (new checkout) in the time between the query above and
            # this command reaching it.
            account = Account.objects.select_for_update().get(pk=account_id)

            if account.account_status != Account.Status.LOCKED:
                return False
            if account.data_purged_at is not None:
                return False  # already purged, guard against double-run
            if not account.locked_at or account.locked_at > (
                timezone.now() - datetime.timedelta(days=LOCKED_PERIOD_DAYS)
            ):
                return False  # grace period not actually elapsed

            # Pending invitations no longer make sense for a locked account
            Invitation.objects.filter(account=account).delete()

            # Business details: clear identifying contact/address info.
            # Not treated as a financial record — Stripe holds the
            # actual invoice/payment history, this is just contact data
            # used to prefill Stripe customer creation.
            business_details = getattr(account, 'business_details', None)
            if business_details:
                business_details.name = "Gelöschtes Unternehmen"
                business_details.street_address = None
                business_details.house_number = None
                business_details.postal_code = None
                business_details.city = None
                business_details.email = None
                business_details.phone = None
                business_details.save()

            for profile in account.user_profiles.all():
                self._purge_user_profile(profile)

            account.data_purged_at = timezone.now()
            account.save()

        logger.info(f"Account {account_id} purged of personal data")
        return True

    def _purge_user_profile(self, profile):
        # Delete attendance data outright, per current policy.
        Leave.objects.filter(user_profile=profile).delete()
        EmployeeLeaveYear.objects.filter(user_profile=profile).delete()
        WorkingHours.objects.filter(user_profile=profile).delete()
        SubdivisionHistory.objects.filter(user_profile=profile).delete()
        WorkWeekendsHistory.objects.filter(user_profile=profile).delete()

        # NOTE: ConsentRecord is intentionally left untouched — it is
        # proof of consent (document_type, consented_at) and its FK to
        # UserProfile is on_delete=PROTECT, so this profile row must be
        # anonymized, never deleted, while consent records reference it.

        # TODO: django-allauth stores its own EmailAddress record(s) for
        # this user (verified email tracking). Those aren't covered here
        # since their exact fields weren't available when this command
        # was written — check allauth.account.models.EmailAddress and
        # anonymize/delete rows for this user too.

        profile.first_name = "Gelöscht"
        profile.last_name = ""
        profile.subdivision = ""
        profile.is_active = False
        profile.save()

        user = profile.user
        placeholder = f"deleted-user-{profile.pk}@deleted.tagesmappe.de"
        user.first_name = ""
        user.last_name = ""
        user.email = placeholder
        user.username = placeholder
        user.is_active = False
        user.set_unusable_password()
        user.save()
