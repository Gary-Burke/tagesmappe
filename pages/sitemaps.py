from datetime import date
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib.sitemaps import Sitemap
from django.urls import reverse

from .guides import GUIDES

# The date each page's content last changed, sent to search engines as
# <lastmod>. Change a page's date when you change what it says, its
# <title> or description, or its structured data; not for layout or
# styling. The guides keep their dates in pages/guides.py.
# After the next deployment, bin/post_deploy.sh reports the changed
# pages to IndexNow (see pages/indexnow.py).
PAGE_MODIFIED = {
    "index": date(2026, 10, 31),
    "pricing": date(2026, 10, 31),
    "time_tracking": date(2026, 10, 31),
    "leave_management": date(2026, 10, 31),
    "guide_index": date(2026, 10, 31),
    "about": date(2026, 10, 31),
    "author": date(2026, 11, 1),
    "help": date(2026, 10, 31),
    "privacy_policy": date(2026, 10, 31),
    "agb": date(2026, 10, 31),
    "impressum": date(2026, 10, 31),
    "avv": date(2026, 10, 31),
    "data_schema": date(2026, 10, 31),
    "service_description": date(2026, 10, 31),
}


class SiteUrlSitemap(Sitemap):
    # Scheme and host come from settings.SITE_URL, not from the Sites
    # framework, whose database record defaults to "example.com".
    def get_protocol(self, protocol=None):
        return urlsplit(settings.SITE_URL).scheme

    def get_domain(self, site=None):
        return urlsplit(settings.SITE_URL).netloc


class StaticViewSitemap(SiteUrlSitemap):
    changefreq = "monthly"
    priorities = {
        "index": 1.0,
        "pricing": 0.8,
        "time_tracking": 0.8,
        "leave_management": 0.8,
        "guide_index": 0.5,
    }

    def items(self):
        return ["index", "pricing", "time_tracking", "leave_management",
                "guide_index", "about", "author", "help",
                "privacy_policy", "agb", "impressum", "avv", "data_schema",
                "service_description"]

    def location(self, item):
        return reverse(item)

    def priority(self, item):
        return self.priorities.get(item, 0.3)

    def lastmod(self, item):
        modified = PAGE_MODIFIED[item]
        if item in ("guide_index", "author"):
            # Both list each guide's title, description and date
            modified = max([modified, *(g.modified for g in GUIDES)])
        return modified


class GuideSitemap(SiteUrlSitemap):
    changefreq = "monthly"
    priority = 0.5

    def items(self):
        return GUIDES

    def location(self, guide):
        return reverse("guide_detail", args=[guide.slug])

    def lastmod(self, guide):
        return guide.modified


# All sitemaps, for sitemap.xml (tagesmappe/urls.py) and IndexNow
SITEMAPS = {
    "static": StaticViewSitemap,
    "guides": GuideSitemap,
}
