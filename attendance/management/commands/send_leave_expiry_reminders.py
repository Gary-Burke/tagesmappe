# attendance/management/commands/send_leave_expiry_reminders.py
import logging

from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from attendance.models import LeaveExpiryReminder
from attendance.services import (
    due_expiry_reminder_date,
    expiry_notice_profiles,
    unconfirmed_expiry_notice_profiles,
    upcoming_deadline,
)
from attendance.utils import send_leave_expiry_reminder
from profiles.models import Account, UserProfile

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = (
        "Reminds the owner and the admins of each account in use to warn "
        "their employees that carried-over leave expires on 31 March, and "
        "to confirm it in Tagesmappe. Sent in the windows of "
        "settings.LEAVE_EXPIRY_REMINDER_DATES, once per recipient and "
        "window (LeaveExpiryReminder), and only to those with employees "
        "left to confirm. Intended to run daily via a scheduled task "
        "(e.g. Scalingo Scheduler)."
    )

    def handle(self, *args, **options):
        today = timezone.localdate()
        reminder_date = due_expiry_reminder_date(today)
        if reminder_date is None:
            self.stdout.write("No leave expiry reminder due today.")
            return

        carryover_deadline = upcoming_deadline(reminder_date)
        due_ids = list(
            UserProfile.objects.filter(
                self._accounts_in_use(),
                role__in=(UserProfile.Role.OWNER, UserProfile.Role.ADMIN),
                is_active=True,
            )
            .exclude(leave_expiry_reminders__reminder_date=reminder_date)
            .values_list("pk", flat=True)
        )

        sent_count = 0
        failed_ids = []
        for profile_id in due_ids:
            try:
                if self._send(profile_id, reminder_date, carryover_deadline):
                    sent_count += 1
            except Exception as e:
                failed_ids.append(profile_id)
                logger.error(
                    f"Failed to send leave expiry reminder to profile "
                    f"{profile_id}: {e}",
                    exc_info=True,
                )

        self.stdout.write(self.style.SUCCESS(
            f"Sent {sent_count} leave expiry reminder(s)."))

        # Exit with an error, so the scheduler shows the run as failed,
        # not only the log. The other emails were still sent.
        if failed_ids:
            raise CommandError(
                f"Failed to send {len(failed_ids)} leave expiry "
                f"reminder(s): profile IDs {failed_ids}.")

    @staticmethod
    def _accounts_in_use():
        """
        Accounts that can still be changed: not LOCKED, and no TRIAL that
        has ended (see profiles.middleware for read-only accounts).
        """
        return (
            Q(account__account_status__in=(
                Account.Status.ACTIVE,
                Account.Status.GRACE,
                Account.Status.CANCELLED,
            ))
            | Q(account__account_status=Account.Status.TRIAL,
                account__trial_end_date__gt=timezone.now())
        )

    def _send(self, profile_id, reminder_date, carryover_deadline):
        # Claim the reminder first, so two overlapping runs cannot both
        # send it.
        try:
            with transaction.atomic():
                reminder = LeaveExpiryReminder.objects.create(
                    user_profile_id=profile_id,
                    reminder_date=reminder_date,
                    deadline=carryover_deadline,
                )
        except IntegrityError:
            return False

        profile = UserProfile.objects.select_related("user").get(
            pk=profile_id)
        unconfirmed_count = unconfirmed_expiry_notice_profiles(
            profile, carryover_deadline).count()
        if not unconfirmed_count:
            # Nobody left to confirm (or no employees): nothing to remind
            # of. Keep the claim, so the next runs don't check again.
            return False

        try:
            send_leave_expiry_reminder(
                profile,
                carryover_deadline,
                unconfirmed_count,
                expiry_notice_profiles(profile).count(),
            )
        except Exception:
            # Release the claim, so the next run tries again
            reminder.delete()
            raise

        reminder.email_sent = True
        reminder.save(update_fields=["email_sent"])
        return True
