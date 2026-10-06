# profiles/management/commands/purge_locked_accounts.py
import logging
import datetime

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from legal.models import ConsentArchive, ConsentRecord
from profiles.models import Account, Invitation

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = (
        "Archives consent proof, then deletes personal data for accounts "
        "that have been LOCKED for longer than the grace period, and "
        "removes consent archive rows past their retention period. "
        "Intended to run daily via a scheduled task (e.g. Scalingo "
        "Scheduler)."
    )

    def handle(self, *args, **options):
        cutoff = timezone.now() - datetime.timedelta(
            days=settings.LOCKED_PERIOD_DAYS)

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

        try:
            deleted = self._cleanup_consent_archive()
            self.stdout.write(self.style.SUCCESS(
                f"Deleted {deleted} expired consent archive row(s)."))
        except Exception:
            logger.error("Failed to clean up consent archive", exc_info=True)

    def _cleanup_consent_archive(self):
        # The deletion date is computed here, not stored, so a changed
        # CONSENT_ARCHIVE_RETENTION_DAYS also applies to existing rows.
        cutoff = timezone.now() - datetime.timedelta(
            days=settings.CONSENT_ARCHIVE_RETENTION_DAYS)
        deleted, _details = ConsentArchive.objects.filter(
            account_locked_at__lte=cutoff).delete()
        return deleted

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
                timezone.now() - datetime.timedelta(
                    days=settings.LOCKED_PERIOD_DAYS)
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
                business_details.local_tax_id = "Gelöscht"
                business_details.save()

            for profile in list(account.user_profiles.select_related("user")):
                self._purge_user_profile(profile, account)

            account.data_purged_at = timezone.now()
            account.save()

        logger.info(f"Account {account_id} purged of personal data")
        return True

    def _purge_user_profile(self, profile, account):
        user = profile.user

        # 1. Keep proof of consent, tied to the real email. ConsentArchive
        #    has no foreign keys, so it survives the deletions below.
        consent_records = ConsentRecord.objects.filter(user_profile=profile)
        ConsentArchive.objects.bulk_create([
            ConsentArchive(
                email=user.email,
                ip_address=record.ip_address,
                document_type=record.document_type,
                document_hash=record.document_hash,
                consented_at=record.consented_at,
                account_locked_at=account.locked_at,
            )
            for record in consent_records
        ])

        # 2. ConsentRecord.user_profile is on_delete=PROTECT, so these
        #    rows must be deleted before the profile can be.
        consent_records.delete()

        # 3. Cascades to UserProfile, Leave, EmployeeLeaveYear,
        #    WorkingHours, SubdivisionHistory, WorkWeekendsHistory and
        #    allauth's EmailAddress (verify once with the count dict that
        #    user.delete() returns, see handoff notes).
        user.delete()
