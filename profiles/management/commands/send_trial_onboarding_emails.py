# profiles/management/commands/send_trial_onboarding_emails.py
import logging
import datetime

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from profiles.models import Account
from profiles.utils import send_trial_onboarding_email

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = (
        "Sends the personal onboarding email to the owner of each running "
        "TRIAL account that started settings.TRIAL_ONBOARDING_EMAIL_DAY "
        "days ago (catching up missed runs for "
        "settings.TRIAL_ONBOARDING_EMAIL_CATCH_UP_DAYS more days). Each "
        "account gets it once (trial_onboarding_email_sent_at). Not "
        "scheduled: run it by hand (heroku run python manage.py "
        "send_trial_onboarding_emails)."
    )

    def handle(self, *args, **options):
        today = timezone.localdate()
        # Trial started on or before this day: the email day is reached
        latest_start = today - datetime.timedelta(
            days=settings.TRIAL_ONBOARDING_EMAIL_DAY)
        # ...but not before this day: older trials are past the catch-up
        earliest_start = latest_start - datetime.timedelta(
            days=settings.TRIAL_ONBOARDING_EMAIL_CATCH_UP_DAYS)

        due_ids = list(Account.objects.filter(
            account_status=Account.Status.TRIAL,
            trial_onboarding_email_sent_at__isnull=True,
            trial_start_date__isnull=False,
            trial_start_date__gte=self._start_of_day(earliest_start),
            trial_start_date__lt=self._start_of_day(
                latest_start + datetime.timedelta(days=1)),
            trial_end_date__gt=timezone.now(),
        ).values_list("pk", flat=True))

        sent_count = 0
        failed_ids = []
        for account_id in due_ids:
            try:
                if self._send(account_id):
                    sent_count += 1
            except Exception as e:
                failed_ids.append(account_id)
                logger.error(
                    f"Failed to send trial onboarding email for account "
                    f"{account_id}: {e}",
                    exc_info=True,
                )

        self.stdout.write(self.style.SUCCESS(
            f"Sent {sent_count} trial onboarding email(s)."))

        # Exit with an error, so the scheduler shows the run as failed,
        # not only the log. The other emails were still sent.
        if failed_ids:
            raise CommandError(
                f"Failed to send {len(failed_ids)} trial onboarding "
                f"email(s): account IDs {failed_ids}.")

    @staticmethod
    def _start_of_day(day):
        return timezone.make_aware(
            datetime.datetime.combine(day, datetime.time.min))

    def _send(self, account_id):
        # Claim the account first, so two overlapping runs cannot both
        # send. The update only matches if nobody has claimed it yet.
        claimed = Account.objects.filter(
            pk=account_id,
            account_status=Account.Status.TRIAL,
            trial_onboarding_email_sent_at__isnull=True,
        ).update(trial_onboarding_email_sent_at=timezone.now())
        if not claimed:
            return False

        account = Account.objects.get(pk=account_id)
        try:
            sent = send_trial_onboarding_email(account)
        except Exception:
            # Release the claim, so the next run tries again
            Account.objects.filter(pk=account_id).update(
                trial_onboarding_email_sent_at=None)
            raise

        if not sent:
            # No owner: nobody to write to. Keep the claim so the error
            # is logged once, not on every run of the catch-up window.
            return False
        return True
