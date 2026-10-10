# pages/middleware.py
from urllib.parse import urlsplit

from django.conf import settings
from django.http import HttpRequest, HttpResponsePermanentRedirect


class CanonicalHostMiddleware:
    """
    301-redirects page views from the other host variant to the host in
    settings.SITE_URL (tagesmappe.de -> www.tagesmappe.de), so search
    engines only index one version of each page.

    Only GET and HEAD are redirected. Browsers turn a redirected POST into
    a GET, and webhooks (e.g. Stripe) do not follow redirects, so POSTs
    are always passed through unchanged.
    """

    def __init__(self, get_response):
        self.get_response = get_response
        canonical_host = urlsplit(settings.SITE_URL).netloc
        if canonical_host.startswith("www."):
            self.redirect_host = canonical_host.removeprefix("www.")
        else:
            self.redirect_host = f"www.{canonical_host}"

    def __call__(self, request: HttpRequest):
        if (
            request.method in ("GET", "HEAD")
            and request.get_host().lower() == self.redirect_host
        ):
            return HttpResponsePermanentRedirect(
                f"{settings.SITE_URL}{request.get_full_path()}")
        return self.get_response(request)
