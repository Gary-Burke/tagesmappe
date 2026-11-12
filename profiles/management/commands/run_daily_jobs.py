# profiles/management/commands/run_daily_jobs.py
import logging

from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

logger = logging.getLogger(__name__)

# In this order: the purge only deletes accounts locked for longer than
# settings.LOCKED_PERIOD_DAYS, so locking first never deletes anything in
# the same run. The legal texts promise these deletions, so all four must
# run every day.
JOBS = (
    "lock_expired_trials",
    "purge_locked_accounts",
    "purge_incomplete_signups",
    "clearsessions",
)


class Command(BaseCommand):
    help = (
        "Runs the daily jobs in order: lock_expired_trials, "
        "purge_locked_accounts, purge_incomplete_signups and Django's "
        "clearsessions. A failing job does not stop the others; the run "
        "then exits with an error naming it. Schedule it once a day, e.g. "
        "as a Railway cron service (start command: python manage.py "
        "run_daily_jobs, cron schedule: 0 1 * * *)."
    )

    def handle(self, *args, **options):
        # manage.py exits after this returns, which closes the database
        # connection: a Railway cron run must not stay active.
        failed = []
        for job in JOBS:
            self.stdout.write(f"Running {job} ...")
            try:
                call_command(job, stdout=self.stdout, stderr=self.stderr)
            except Exception as e:
                failed.append(job)
                logger.error(f"Daily job {job} failed: {e}", exc_info=True)

        if failed:
            raise CommandError(
                f"{len(failed)} daily job(s) failed: {', '.join(failed)}.")
        self.stdout.write(self.style.SUCCESS(
            f"All {len(JOBS)} daily jobs finished."))
