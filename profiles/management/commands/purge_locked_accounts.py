# profiles/management/commands/purge_locked_accounts.py
import logging
import datetime

from allauth.account.models import EmailAddress
from axes.models import AccessAttempt, AccessFailureLog, AccessLog
from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from legal.models import ConsentArchive, ConsentRecord
from profiles.models import Account

logger = logging.getLogger(__name__)


def consent_archive_cutoff(now=None):
    """
    Archive rows with account_locked_at before this moment are expired.

    The retention clock starts on 1 January of the year after the account
    was locked and runs for settings.CONSENT_ARCHIVE_RETENTION_DAYS. A row
    is therefore expired once 1 January of (its year + 1) plus the
    retention days lies in the past, which comes down to: it was locked
    before 1 January of the year of (now - retention days).
    """
    now = timezone.localtime(now or timezone.now())
    threshold = now - datetime.timedelta(
        days=settings.CONSENT_ARCHIVE_RETENTION_DAYS)
    return timezone.make_aware(datetime.datetime(threshold.year, 1, 1))


class Command(BaseCommand):
    help = (
        "Archives consent proof, then deletes accounts that have been "
        "LOCKED for longer than settings.LOCKED_PERIOD_DAYS completely "
        "(all profiles and users, attendance data, business details and "
        "the Account row itself), and removes consent archive rows and "
        "django-axes login records past their retention period. Intended "
        "to run daily via a scheduled task (e.g. Scalingo Scheduler)."
    )

    def handle(self, *args, **options):
        cutoff = timezone.now() - datetime.timedelta(
            days=settings.LOCKED_PERIOD_DAYS)

        accounts = Account.objects.filter(
            account_status=Account.Status.LOCKED,
            locked_at__isnull=False,
            locked_at__lte=cutoff,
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

        try:
            deleted = self._cleanup_login_records()
            self.stdout.write(self.style.SUCCESS(
                f"Deleted {deleted} expired login record(s)."))
        except Exception:
            logger.error("Failed to clean up login records", exc_info=True)

    def _cleanup_login_records(self):
        # django-axes stores username (= email), IP address and user agent
        # for every login and failed login. The rows have no foreign key
        # to the user, so they are not removed with the account.
        cutoff = timezone.now() - datetime.timedelta(
            days=settings.LOGIN_LOG_RETENTION_DAYS)
        deleted = 0
        for model in (AccessLog, AccessAttempt, AccessFailureLog):
            count, _details = model.objects.filter(
                attempt_time__lt=cutoff).delete()
            deleted += count
        return deleted

    @staticmethod
    def _delete_login_records_for(emails):
        """Deletes all axes records of the given usernames (emails)."""
        query = Q()
        for email in {e for e in emails if e}:
            query |= Q(username__iexact=email)
        if not query:
            return
        for model in (AccessLog, AccessAttempt, AccessFailureLog):
            model.objects.filter(query).delete()

    def _cleanup_consent_archive(self):
        # The deletion date is computed here, not stored, so a changed
        # CONSENT_ARCHIVE_RETENTION_DAYS also applies to existing rows.
        deleted, _details = ConsentArchive.objects.filter(
            account_locked_at__lt=consent_archive_cutoff()).delete()
        return deleted

    def _purge_account(self, account_id):
        with transaction.atomic():
            # Lock and re-check: an account could have been reactivated
            # (new checkout) in the time between the query above and
            # this command reaching it.
            account = Account.objects.select_for_update().filter(
                pk=account_id).first()

            if account is None:
                return False  # already deleted by a parallel run
            if account.account_status != Account.Status.LOCKED:
                return False
            if not account.locked_at or account.locked_at > (
                timezone.now() - datetime.timedelta(
                    days=settings.LOCKED_PERIOD_DAYS)
            ):
                return False  # grace period not actually elapsed

            # Users and profiles first: this archives and removes the
            # consent records, which block deleting a profile (PROTECT).
            for profile in list(account.user_profiles.select_related("user")):
                self._purge_user_profile(profile, account)

            # No placeholders, no anonymising: the Account row goes too.
            # This cascades to BusinessDetails and Invitation. Stripe keeps
            # the invoice/payment history on its side.
            account.delete()

        logger.info(f"Account {account_id} deleted completely")
        return True

    def _purge_user_profile(self, profile, account):
        user = profile.user

        # The axes records are keyed by email, not linked to the user.
        # Collect the addresses before the user (and allauth's
        # EmailAddress rows) are gone.
        emails = {user.email, user.username}
        emails.update(EmailAddress.objects.filter(
            user=user).values_list("email", flat=True))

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

        # 4. Login records (username, IP address, user agent) of this user.
        self._delete_login_records_for(emails)
