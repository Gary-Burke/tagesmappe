# profiles/management/commands/lock_expired_trials.py
import logging

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from profiles.models import Account

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = (
        "Locks TRIAL accounts whose trial has ended (status LOCKED, "
        "locked_at = now), so they enter the read-only phase and are "
        "purged by purge_locked_accounts after settings.LOCKED_PERIOD_DAYS. "
        "locked_at is the time of locking, not the trial end, so an "
        "account never loses its data in the same run that locks it. "
        "Until this runs, AccountAccessMiddleware already treats an "
        "expired trial as read-only. Not scheduled: run it by hand "
        "(heroku run python manage.py lock_expired_trials), before "
        "the purge."
    )

    def handle(self, *args, **options):
        expired_ids = list(Account.objects.filter(
            account_status=Account.Status.TRIAL,
            trial_end_date__isnull=False,
            trial_end_date__lt=timezone.now(),
        ).values_list("pk", flat=True))

        locked_count = 0
        failed_ids = []
        for account_id in expired_ids:
            try:
                if self._lock_account(account_id):
                    locked_count += 1
            except Exception as e:
                failed_ids.append(account_id)
                logger.error(
                    f"Failed to lock expired trial {account_id}: {e}",
                    exc_info=True,
                )

        self.stdout.write(
            self.style.SUCCESS(f"Locked {locked_count} expired trial(s)."))

        # Exit with an error, so the scheduler shows the run as failed,
        # not only the log. The other trials were still locked.
        if failed_ids:
            raise CommandError(
                f"Failed to lock {len(failed_ids)} expired trial(s): "
                f"account IDs {failed_ids}.")

    def _lock_account(self, account_id):
        with transaction.atomic():
            # Lock and re-check: a checkout webhook could have activated
            # the account between the query above and this point.
            account = Account.objects.select_for_update().filter(
                pk=account_id).first()

            if (
                account is None
                or account.account_status != Account.Status.TRIAL
                or not account.trial_end_date
                or account.trial_end_date >= timezone.now()
            ):
                return False

            account.account_status = Account.Status.LOCKED
            account.locked_at = timezone.now()
            account.save(update_fields=["account_status", "locked_at"])

        logger.info(f"Account {account_id} locked: trial expired")
        return True
