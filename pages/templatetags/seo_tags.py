# pages/templatetags/seo_tags.py
from html import unescape

from django import template
from django.utils.html import strip_tags
from django.utils.safestring import SafeString, mark_safe

from pages.structured_data import (
    breadcrumb_structured_data,
    faq_structured_data,
    render_json_ld,
    webpage_structured_data,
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


@register.simple_tag(takes_context=True)
def webpage_json_ld(context, title) -> SafeString:
    """
    {% webpage_json_ld page_title %}: WebPage for the current page, with
    the rendered <title> as headline and the canonical URL.
    """
    headline = " ".join(unescape(strip_tags(str(title))).split())
    return render_json_ld(
        webpage_structured_data(headline, context["canonical_url"]))


@register.filter
def faq_json_ld(accordion_html) -> SafeString:
    """
    Wrap an FAQ accordion in {% filter faq_json_ld %} ... {% endfilter %}.
    Outputs the accordion unchanged, followed by its FAQPage JSON-LD.
    """
    structured_data = faq_structured_data(str(accordion_html))
    return mark_safe(f"{accordion_html}{render_json_ld(structured_data)}")


class CaptureNode(template.Node):
    def __init__(self, nodelist, varname):
        # "nodelist" is the name Django searches for {% block %} tags, so
        # child templates can still override a block inside {% capture %}
        self.nodelist = nodelist
        self.varname = varname

    def render(self, context):
        context[self.varname] = self.nodelist.render(context)
        return ""


@register.tag
def capture(parser, token):
    """
    {% capture as name %}...{% endcapture %} renders its content once and
    stores it in `name` instead of printing it. Lets base.html use a block
    in two places, e.g. og_title in both Open Graph and Twitter Card tags.
    """
    bits = token.split_contents()
    if len(bits) != 3 or bits[1] != "as":
        raise template.TemplateSyntaxError(
            "Usage: {% capture as name %}...{% endcapture %}")
    nodelist = parser.parse(("endcapture",))
    parser.delete_first_token()
    return CaptureNode(nodelist, bits[2])
