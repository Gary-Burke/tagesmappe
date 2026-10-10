# pages/contexts.py
from django.conf import settings
from django.http import HttpRequest


def seo(request: HttpRequest) -> dict[str, str]:
    """
    Absolute URLs for SEO tags (canonical, Open Graph, JSON-LD) and the
    optional search engine verification codes.

    Built from settings.SITE_URL instead of the request, so the canonical
    URL is always on the same host and never carries a query string
    (e.g. ?utm_source=...).
    """
    return {
        "site_url": settings.SITE_URL,
        "canonical_url": f"{settings.SITE_URL}{request.path}",
        "google_site_verification": settings.GOOGLE_SITE_VERIFICATION,
        "bing_site_verification": settings.BING_SITE_VERIFICATION,
    }
