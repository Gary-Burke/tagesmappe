from django.contrib.sitemaps import Sitemap
from django.urls import reverse


class StaticViewSitemap(Sitemap):
    changefreq = "monthly"
    priorities = {"index": 1.0, "pricing": 0.8}

    def items(self):
        return ["index", "pricing", "help",
                "privacy_policy", "agb", "impressum", "avv", "data_schema",
                "service_description", "privacy_supplement"]

    def location(self, item):
        return reverse(item)

    def priority(self, item):
        return self.priorities.get(item, 0.3)
