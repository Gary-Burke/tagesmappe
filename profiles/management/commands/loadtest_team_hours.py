# profiles/management/commands/loadtest_team_hours.py
import statistics
import time
import tracemalloc

from django.conf import settings
from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError
from django.test import Client
from django.urls import reverse


class Command(BaseCommand):
    help = (
        "Times and memory-profiles the team_hours_overview view against "
        "one of your seeded LoadTest accounts, to get a rough signal on "
        "CPU/RAM needs before picking a Scalingo container size."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--account-index", type=int, default=0,
            help="Which seeded LoadTest account's owner to log in as "
                 "(matches --accounts range from the seed command). "
                 "Default: 0")
        parser.add_argument(
            "--requests", type=int, default=5,
            help="How many times to request the view (default: 5)")

    def handle(self, *args, **options):
        account_index = options["account_index"]
        num_requests = options["requests"]

        username = f"loadtest_{account_index}_0"  # profile_index 0 = OWNER
        try:
            user = User.objects.get(username=username)
        except User.DoesNotExist:
            raise CommandError(
                f"No user '{username}' found. Run "
                f"'python manage.py seed_load_test_data' first, or pass "
                f"--account-index for an account you actually seeded."
            )

        if settings.DEBUG:
            self.stdout.write(self.style.WARNING(
                "DEBUG=True — Django Debug Toolbar adds overhead to every "
                "request, so these timings will run slower than "
                "production. Treat them as a comparative signal, not an "
                "absolute number."
            ))

        # Client defaults to HTTP_HOST 'testserver', which isn't in
        # ALLOWED_HOSTS — 'localhost' already is (see settings.py).
        client = Client(SERVER_NAME="localhost")
        client.force_login(user)
        url = reverse("team_hours_overview")

        durations = []
        peak_memories = []

        for i in range(num_requests):
            tracemalloc.start()
            start = time.perf_counter()

            response = client.get(url)

            elapsed = time.perf_counter() - start
            _, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()

            if response.status_code != 200:
                raise CommandError(
                    f"Request {i + 1} returned status "
                    f"{response.status_code}, expected 200. Check the "
                    f"account/user is set up correctly."
                )

            durations.append(elapsed)
            peak_memories.append(peak)
            self.stdout.write(
                f"  Request {i + 1}: {elapsed * 1000:.1f} ms, "
                f"peak Python memory {peak / 1024 / 1024:.2f} MB"
            )

        self.stdout.write("")
        self.stdout.write(self.style.SUCCESS(
            f"Over {num_requests} requests to team_hours_overview:\n"
            f"  Time   — min {min(durations) * 1000:.1f} ms, "
            f"avg {statistics.mean(durations) * 1000:.1f} ms, "
            f"max {max(durations) * 1000:.1f} ms\n"
            f"  Memory — min {min(peak_memories) / 1024 / 1024:.2f} MB, "
            f"avg {statistics.mean(peak_memories) / 1024 / 1024:.2f} MB, "
            f"max {max(peak_memories) / 1024 / 1024:.2f} MB"
        ))
