# profiles/management/commands/seed_load_test_data.py
import random
from datetime import date, timedelta, time

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand

from attendance.models import Leave, WorkingHours
from business.models import BusinessDetails
from profiles.models import Account, UserProfile

# Markers used to identify (and later clean up) fake data.
# '.invalid' is a reserved TLD (RFC 2606) meant exactly for this purpose.
LOADTEST_USERNAME_PREFIX = "loadtest_"
LOADTEST_BUSINESS_PREFIX = "LoadTest"


class Command(BaseCommand):
    help = (
        "Seeds fake accounts, users, and attendance history so you can "
        "measure realistic table sizes (e.g. pg_total_relation_size). "
        "Use --cleanup to remove everything this command created."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--accounts", type=int, default=100,
            help="Number of fake business accounts to create (default: 100)")
        parser.add_argument(
            "--profiles-per-account", type=int, default=10,
            help="Number of fake employees per account (default: 10)")
        parser.add_argument(
            "--days", type=int, default=365,
            help="Days of attendance history per profile (default: 365)")
        parser.add_argument(
            "--cleanup", action="store_true",
            help="Delete previously seeded load-test data instead of "
                 "creating new data")

    def handle(self, *args, **options):
        if options["cleanup"]:
            self._cleanup()
            return

        num_accounts = options["accounts"]
        profiles_per_account = options["profiles_per_account"]
        days = options["days"]

        self.stdout.write(
            f"Seeding {num_accounts} accounts x {profiles_per_account} "
            f"profiles, {days} days of history each. This can take a "
            f"few minutes..."
        )

        for account_index in range(num_accounts):
            account = Account.objects.create(
                account_status=Account.Status.ACTIVE)
            BusinessDetails.objects.create(
                account=account,
                name=f"{LOADTEST_BUSINESS_PREFIX} {account_index}",
                country="DE",
            )

            profiles = []
            for profile_index in range(profiles_per_account):
                username = f"{LOADTEST_USERNAME_PREFIX}{account_index}_{profile_index}"  # noqa
                user = User.objects.create_user(
                    username=username,
                    email=f"{username}@example.invalid",
                    password=None,  # results in an unusable password
                )

                # The post_save signal on User already created a blank
                # UserProfile for us — fetch and fill it in rather than
                # creating a second one.
                profile = user.userprofile
                profile.account = account
                profile.first_name = f"Test{profile_index}"
                profile.last_name = f"User{account_index}"
                profile.subdivision = "BE"
                profile.role = (
                    UserProfile.Role.OWNER if profile_index == 0
                    else UserProfile.Role.STAFF
                )
                profile.has_consented = True
                profile.initial_leave_days = 20
                profile.annual_leave_days = 24
                profile.save()
                profiles.append(profile)

            self._seed_attendance(profiles, days)

            if account_index % 10 == 0:
                self.stdout.write(f"  ...{account_index}/{num_accounts} done")

        self.stdout.write(self.style.SUCCESS(
            "Done. Re-run your pg_total_relation_size query to check sizes."
        ))

    def _seed_attendance(self, profiles, days):
        """Bulk-creates WorkingHours and Leave rows for one account's
        worth of profiles at a time, so memory use stays bounded."""
        start = date.today() - timedelta(days=days)
        working_hours_batch = []
        leave_batch = []

        for profile in profiles:
            day = start
            leave_count = 0
            while day <= date.today():
                if day.weekday() < 5:  # weekdays only
                    working_hours_batch.append(WorkingHours(
                        user_profile=profile,
                        workday=day,
                        time_arrived=time(9, 0),
                        time_departed=time(17, 30),
                        lunch_duration_minutes=30,
                        submitted=True,
                    ))
                # Roughly a handful of leave requests per profile per year
                if (day.weekday() == 0 and leave_count < 8
                        and random.random() < 0.05):
                    leave_batch.append(Leave(
                        user_profile=profile,
                        category=Leave.Category.ANNUAL,
                        date_start=day,
                        date_end=day + timedelta(
                            days=random.choice([0, 1, 4])),
                        status=Leave.Status.COMPLETED,
                        leave_type=Leave.LeaveType.FULL_DAY,
                    ))
                    leave_count += 1
                day += timedelta(days=1)

        WorkingHours.objects.bulk_create(working_hours_batch, batch_size=2000)
        Leave.objects.bulk_create(leave_batch, batch_size=2000)

    def _cleanup(self):
        self.stdout.write(
            "Deleting load-test users (cascades to profiles, working "
            "hours, and leave records)..."
        )
        deleted_users, _ = User.objects.filter(
            username__startswith=LOADTEST_USERNAME_PREFIX
        ).delete()

        self.stdout.write(
            "Deleting load-test accounts (cascades to business details)...")
        deleted_accounts, _ = Account.objects.filter(
            business_details__name__startswith=LOADTEST_BUSINESS_PREFIX
        ).delete()

        self.stdout.write(self.style.SUCCESS(
            f"Cleanup done. Removed {deleted_users} user-related row(s) "
            f"and {deleted_accounts} account-related row(s)."
        ))
