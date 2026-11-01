# pages/structured_data.py
"""
Builds schema.org structured data (JSON-LD) for the public pages.

Search engines read it to understand who runs the site, what Tagesmappe
is and what it costs. Only facts that are also visible on the site belong
here: never add ratings or reviews that do not exist.
Check changes with https://search.google.com/test/rich-results
"""
import json
import re
from html.parser import HTMLParser
from typing import Any

from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.templatetags.static import static
from django.urls import reverse
from django.utils.html import format_html
from django.utils.safestring import SafeString, mark_safe
from django.utils.translation import get_language, gettext as _

from billing.models import SubscriptionPlan

from .company import get_company_profiles
from .founder import get_founder

SUPPORT_EMAIL = "support@tagesmappe.de"
INFO_EMAIL = "info@tagesmappe.de"
# The founder's role as shown on the Über-uns page. German, like the
# guides and the author page that use it.
AUTHOR_JOB_TITLE = "Gründer von Tagesmappe"

# Same escapes as Django's json_script filter, so text such as "</script>"
# inside a value cannot end the <script> tag early.
_JSON_SCRIPT_ESCAPES = {
    ord(">"): "\\u003E",
    ord("<"): "\\u003C",
    ord("&"): "\\u0026",
}


def render_json_ld(data: dict[str, Any] | None) -> SafeString:
    """Returns data as a <script type="application/ld+json"> tag."""
    if not data:
        return mark_safe("")
    payload = json.dumps(
        data, cls=DjangoJSONEncoder, ensure_ascii=False
    ).translate(_JSON_SCRIPT_ESCAPES)
    return format_html(
        '<script type="application/ld+json">{}</script>', mark_safe(payload))


def organization_structured_data(**fields: Any) -> dict[str, Any]:
    """
    The company Tagesmappe as an Organization, plus the given fields.
    sameAs lists the company's own profiles (pages/company.py) and is left
    out while there are none.
    """
    organization: dict[str, Any] = {
        "@type": "Organization",
        "@id": f"{settings.SITE_URL}/#organization",
        "name": "Tagesmappe",
        "url": f"{settings.SITE_URL}/",
        **fields,
    }
    same_as = [profile.url for profile in get_company_profiles()]
    if same_as:
        organization["sameAs"] = same_as
    return organization


def home_structured_data() -> dict[str, Any]:
    """Organization, WebSite and SoftwareApplication for the landing page."""
    home_url = f"{settings.SITE_URL}/"
    organization = organization_structured_data(
        logo=f"{settings.SITE_URL}{static('images/logo-hero.webp')}",
        founder=founder_structured_data(),
        contactPoint={
            "@type": "ContactPoint",
            "contactType": "customer support",
            "email": SUPPORT_EMAIL,
            "availableLanguage": ["de", "en"],
        },
    )
    organization_id = organization["@id"]
    website = {
        "@type": "WebSite",
        "@id": f"{home_url}#website",
        "name": "Tagesmappe",
        "url": home_url,
        "inLanguage": get_language(),
        "publisher": {"@id": organization_id},
    }
    software_application = {
        "@type": "SoftwareApplication",
        "@id": f"{home_url}#software",
        "name": "Tagesmappe",
        "url": home_url,
        "applicationCategory": "BusinessApplication",
        "operatingSystem": "Web",
        "description": _("Arbeitszeiterfassung und Urlaubsverwaltung "
                         "für kleine Unternehmen"),
        "publisher": {"@id": organization_id},
    }
    offers = plan_offers()
    if offers:
        software_application["offers"] = offers

    return {
        "@context": "https://schema.org",
        "@graph": [organization, website, software_application],
    }


def founder_structured_data() -> dict[str, Any]:
    """Person: the founder, with photo and profile once they exist."""
    founder = get_founder()
    person: dict[str, Any] = {"@type": "Person", "name": founder.name}
    if founder.photo:
        person["image"] = f"{settings.SITE_URL}{static(founder.photo)}"
    if founder.profiles:
        person["sameAs"] = [profile.url for profile in founder.profiles]
    return person


def author_structured_data() -> dict[str, Any]:
    """
    Person: the author of the Ratgeber guides, who is the founder
    (pages/founder.py). url is the author page on this site, sameAs the
    founder's own profiles. The guides' Article names it as author and the
    author page as its mainEntity, both with the same @id, so search
    engines see one person behind every guide.
    """
    url = f"{settings.SITE_URL}{reverse('author')}"
    return {
        "@type": "Person",
        "@id": f"{url}#person",
        **founder_structured_data(),
        "url": url,
        "jobTitle": AUTHOR_JOB_TITLE,
        "worksFor": organization_structured_data(),
    }


def plan_offers() -> list[dict[str, Any]]:
    """One Offer per active plan, with the net monthly price from the DB."""
    pricing_url = f"{settings.SITE_URL}{reverse('pricing')}"
    offers = []
    for plan in SubscriptionPlan.objects.filter(
            is_active=True).order_by("price_eur"):
        price = f"{plan.price_eur:.2f}"
        offers.append({
            "@type": "Offer",
            "name": plan.display_name,
            "price": price,
            "priceCurrency": "EUR",
            "url": pricing_url,
            "priceSpecification": {
                "@type": "UnitPriceSpecification",
                "price": price,
                "priceCurrency": "EUR",
                # UN/CEFACT code for "month": the price is per month
                "unitCode": "MON",
                # Prices are shown "zzgl. gesetzlicher USt."
                "valueAddedTaxIncluded": False,
            },
        })
    return offers


def webpage_structured_data(title: str, url: str) -> dict[str, Any]:
    """
    WebPage for a page without a more specific type (Article, AboutPage,
    the landing page's Organization). base.html builds it from the
    page's own <title> and canonical URL, so it cannot drift from them.
    """
    return {
        "@context": "https://schema.org",
        "@type": "WebPage",
        "headline": title,
        "url": url,
        "mainEntityOfPage": url,
        "inLanguage": get_language(),
    }


def breadcrumb_structured_data(*crumbs: tuple[str, str]) -> dict[str, Any]:
    """
    BreadcrumbList from the landing page down to the current page.
    crumbs are (name, path) pairs below the landing page, current page last.
    """
    items = [(_("Startseite"), "/"), *crumbs]
    return {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {
                "@type": "ListItem",
                "position": position,
                "name": str(name),
                "item": f"{settings.SITE_URL}{path}",
            }
            for position, (name, path) in enumerate(items, start=1)
        ],
    }


def article_structured_data(guide, path: str) -> dict[str, Any]:
    """Article for a Ratgeber guide (see pages/guides.py)."""
    url = f"{settings.SITE_URL}{path}"
    organization = organization_structured_data()
    return {
        "@context": "https://schema.org",
        "@type": "Article",
        "headline": guide.title,
        "description": guide.description,
        "inLanguage": "de",
        "url": url,
        "mainEntityOfPage": url,
        "datePublished": guide.published.isoformat(),
        "dateModified": guide.modified.isoformat(),
        "author": author_structured_data(),
        "publisher": {
            **organization,
            "logo": {
                "@type": "ImageObject",
                "url": f"{settings.SITE_URL}{static('images/logo-hero.webp')}",
            },
        },
    }


def author_page_structured_data(path: str) -> dict[str, Any]:
    """ProfilePage for the author page, about the guides' author."""
    return {
        "@context": "https://schema.org",
        "@type": "ProfilePage",
        "url": f"{settings.SITE_URL}{path}",
        "inLanguage": "de",
        "mainEntity": author_structured_data(),
    }


def about_structured_data(path: str) -> dict[str, Any]:
    """
    Organization and AboutPage for /ueber-uns/. The Organization is a node
    of its own (with the founder and sameAs), the AboutPage points to it.
    """
    organization = organization_structured_data(
        email=INFO_EMAIL,
        founder=founder_structured_data(),
    )
    about_page = {
        "@type": "AboutPage",
        "url": f"{settings.SITE_URL}{path}",
        "inLanguage": get_language(),
        "mainEntity": {"@id": organization["@id"]},
    }
    return {
        "@context": "https://schema.org",
        "@graph": [organization, about_page],
    }


def faq_structured_data(accordion_html: str) -> dict[str, Any] | None:
    """
    FAQPage built from a rendered Bootstrap accordion: each
    .accordion-button is a question and the .accordion-body after it is
    the answer. Reading the visible HTML keeps the structured data
    identical to what visitors see.
    """
    parser = _AccordionParser()
    parser.feed(accordion_html)
    parser.close()
    items = [item for item in parser.items if item["answer"]]
    if not items:
        return None
    return {
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "mainEntity": [
            {
                "@type": "Question",
                "name": item["question"],
                "acceptedAnswer": {"@type": "Answer", "text": item["answer"]},
            }
            for item in items
        ],
    }


class _AccordionParser(HTMLParser):
    """Collects the plain text of each accordion question and answer."""

    # Tags without a closing tag
    VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img",
                 "input", "link", "meta", "source", "track", "wbr"}
    # Tags that separate words, e.g. two paragraphs in one answer
    BLOCK_TAGS = {"br", "div", "li", "ol", "p", "ul"}

    def __init__(self):
        super().__init__()
        self.items: list[dict[str, str]] = []
        self._target: str | None = None  # "question" or "answer"
        self._depth = 0  # tags opened inside the current target
        self._text: list[str] = []

    def handle_starttag(self, tag, attrs):
        if self._target:
            if tag in self.BLOCK_TAGS:
                self._text.append(" ")
            if tag not in self.VOID_TAGS:
                self._depth += 1
            return
        classes = (dict(attrs).get("class") or "").split()
        if "accordion-button" in classes:
            self._start("question")
        elif "accordion-body" in classes:
            self._start("answer")

    def handle_endtag(self, tag):
        if not self._target or tag in self.VOID_TAGS:
            return
        if self._depth:
            self._depth -= 1
            if tag in self.BLOCK_TAGS:
                self._text.append(" ")
            return
        text = " ".join("".join(self._text).split())
        # "22/21 <i class="fa-..."></i>)" would otherwise end as "22/21 )"
        text = re.sub(r" ([).,;:!?])", r"\1", text)
        if self._target == "question":
            self.items.append({"question": text, "answer": ""})
        elif self.items:
            self.items[-1]["answer"] = text
        self._target = None

    def handle_data(self, data):
        if self._target:
            self._text.append(data)

    def _start(self, target: str):
        self._target = target
        self._depth = 0
        self._text = []
