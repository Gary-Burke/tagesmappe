# pages/templatetags/seo_tags.py
from django import template
from django.utils.safestring import SafeString, mark_safe

from pages.structured_data import (
    breadcrumb_structured_data,
    faq_structured_data,
    render_json_ld,
)

register = template.Library()


@register.simple_tag
def json_ld(data) -> SafeString:
    """{% json_ld structured_data %} -> <script type="application/ld+json">"""
    return render_json_ld(data)


@register.simple_tag(takes_context=True)
def breadcrumb_json_ld(context, name) -> SafeString:
    """{% breadcrumb_json_ld _("Preise") %}: Startseite > name (this page)"""
    return render_json_ld(
        breadcrumb_structured_data((name, context["request"].path)))


@register.filter
def faq_json_ld(accordion_html) -> SafeString:
    """
    Wrap an FAQ accordion in {% filter faq_json_ld %} ... {% endfilter %}.
    Outputs the accordion unchanged, followed by its FAQPage JSON-LD.
    """
    structured_data = faq_structured_data(str(accordion_html))
    return mark_safe(f"{accordion_html}{render_json_ld(structured_data)}")
