# pages/indexnow.py
"""
IndexNow (https://www.indexnow.org) tells participating search engines,
such as Bing, right away which pages changed, instead of waiting until
they crawl the sitemap again. Google does not take part; it reads the
sitemap's <lastmod>.

bin/pre_deploy.sh (Railway's pre-deploy command) runs
`python manage.py indexnow_ping` with every deployment. It reports each
page whose <lastmod> in the sitemap is newer than the one reported last
time, so a change is reported once.

Setup: set INDEXNOW_KEY in the environment (see tagesmappe/settings.py).
The key file the search engines check is served at /<key>.txt.
"""
from datetime import date
from urllib.parse import urlsplit

import requests
from django.conf import settings

from .models import IndexNowSubmission
from .sitemaps import SITEMAPS

ENDPOINT = "https://api.indexnow.org/indexnow"
TIMEOUT_SECONDS = 10


def sitemap_lastmods() -> dict[str, date]:
    """Absolute URL -> <lastmod> of every page in the sitemap."""
    lastmods = {}
    for sitemap_class in SITEMAPS.values():
        sitemap = sitemap_class()
        for item in sitemap.items():
            url = f"{settings.SITE_URL}{sitemap.location(item)}"
            lastmods[url] = sitemap.lastmod(item)
    return lastmods


def changed_urls(lastmods: dict[str, date]) -> list[str]:
    """URLs whose <lastmod> is newer than the one reported last time."""
    reported = dict(
        IndexNowSubmission.objects.values_list("url", "lastmod"))
    return [url for url, lastmod in lastmods.items()
            if url not in reported or lastmod > reported[url]]


def submit(urls: list[str], key: str) -> int:
    """
    Sends the URLs in one POST. Returns the HTTP status: 200 and 202
    mean accepted. Network errors raise requests.RequestException.
    """
    payload = {
        "host": urlsplit(settings.SITE_URL).netloc,
        "key": key,
        "keyLocation": f"{settings.SITE_URL}/{key}.txt",
        "urlList": urls,
    }
    response = requests.post(ENDPOINT, json=payload, timeout=TIMEOUT_SECONDS)
    return response.status_code


def record(urls: list[str], lastmods: dict[str, date]) -> None:
    """Remembers what was reported, so it is not reported again."""
    for url in urls:
        IndexNowSubmission.objects.update_or_create(
            url=url, defaults={"lastmod": lastmods[url]})
