# pages/contexts.py
from django.conf import settings
from django.http import HttpRequest

from .company import CompanyProfile, get_company_profiles, get_social_links
from .founder import Founder, get_founder


def seo(request: HttpRequest) -> dict[str, str]:
    """
    Absolute URLs for SEO tags (canonical, Open Graph, JSON-LD).

    Built from settings.SITE_URL instead of the request, so the canonical
    URL is always on the same host and never carries a query string
    (e.g. ?utm_source=...).
    """
    return {
        "site_url": settings.SITE_URL,
        "canonical_url": f"{settings.SITE_URL}{request.path}",
    }


def founder(request: HttpRequest) -> dict[str, Founder]:
    """The founder for the footer and the Über-uns page."""
    return {"founder": get_founder()}


def company(request: HttpRequest) -> dict[str, list[CompanyProfile]]:
    """
    The company's own profiles (pages/company.py) for the footer, and
    the generic social links it shows while there are none.
    """
    return {
        "company_profiles": get_company_profiles(),
        "social_links": get_social_links(),
    }
