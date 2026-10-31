# pages/management/commands/indexnow_ping.py
import logging

import requests
from django.conf import settings
from django.core.management.base import BaseCommand

from pages import indexnow

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = (
        "Reports pages whose <lastmod> in the sitemap changed since the "
        "last run to IndexNow (pages/indexnow.py). Runs after every "
        "deployment from bin/post_deploy.sh. Does nothing without "
        "settings.INDEXNOW_KEY or outside the https site. Never fails: "
        "errors are logged and the pages are reported on the next run."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run", action="store_true",
            help="List the changed pages without reporting them.")

    def handle(self, *args, **options):
        key = settings.INDEXNOW_KEY
        if not key:
            self.stdout.write("INDEXNOW_KEY is not set: nothing reported.")
            return
        if not settings.SITE_URL.startswith("https://"):
            self.stdout.write(
                f"Not the live site ({settings.SITE_URL}): nothing reported.")
            return

        lastmods = indexnow.sitemap_lastmods()
        urls = indexnow.changed_urls(lastmods)
        if not urls:
            self.stdout.write("No page changed since the last report.")
            return
        if options["dry_run"]:
            self.stdout.write("Would report:\n" + "\n".join(urls))
            return

        try:
            status = indexnow.submit(urls, key)
        except requests.RequestException as e:
            logger.warning("IndexNow not reachable: %s", e)
            self.stderr.write(f"IndexNow not reachable: {e}")
            return
        if status not in (200, 202):
            logger.warning("IndexNow answered %s for %d URLs",
                           status, len(urls))
            self.stderr.write(f"IndexNow answered {status}: nothing saved, "
                              "the pages are reported on the next run.")
            return

        indexnow.record(urls, lastmods)
        self.stdout.write(self.style.SUCCESS(
            f"Reported {len(urls)} page(s) to IndexNow."))
