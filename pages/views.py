# pages/views.py
from django.shortcuts import render, redirect
from django.contrib.auth.decorators import login_required
from django.conf import settings
from django.http import Http404, HttpResponse
from django.urls import reverse
from django.utils import translation

from billing.models import SubscriptionPlan
from business.export import SCHEMA_VERSION, get_schema
from .guides import GUIDES, get_guide
from .social_proof import get_social_proof
from .structured_data import (
    about_structured_data,
    article_structured_data,
    author_page_structured_data,
    breadcrumb_structured_data,
    home_structured_data,
)

# Create your views here.


def index(request):
    if request.user.is_authenticated:
        return redirect("dashboard")
    else:
        context = {
            "structured_data": home_structured_data(),
            "pricing": SubscriptionPlan.pricing_summary(),
            "proof": get_social_proof(),
        }
        return render(request, "pages/index.html", context)


@login_required
def dashboard(request):
    account = request.user.userprofile.account
    template = "pages/dashboard.html"
    context = {
        "account": account,
    }
    return render(request, template, context)


def help(request):
    template = "pages/help.html"
    context = {
        "locked_period_days": settings.LOCKED_PERIOD_DAYS,
        "trial_days": settings.TRIAL_DAYS,
        "trial_max_seats": settings.TRIAL_MAX_SEATS,
    }
    return render(request, template, context)


def privacy_policy(request):
    return render(request, "pages/privacy_policy.html")


def agb(request):
    return render(request, "pages/agb.html")


def service_description(request):
    return render(request, "pages/service_description.html")


def privacy_supplement(request):
    # Now part of the privacy policy page; old links keep working.
    return redirect(
        reverse("privacy_policy") + "#ergaenzende-datenschutzhinweise",
        permanent=True)


def impressum(request):
    return render(request, "pages/impressum.html")


def avv(request):
    return render(request, "pages/avv.html")


def data_schema(request):
    context = {
        "schema": get_schema(),
        "schema_version": SCHEMA_VERSION,
    }
    return render(request, "pages/data_schema.html", context)


def time_tracking(request):
    return render(request, "pages/arbeitszeiterfassung.html")


def leave_management(request):
    return render(request, "pages/urlaubsverwaltung.html")


def guide_index(request):
    return render(request, "pages/ratgeber/index.html", {"guides": GUIDES})


def guide_detail(request, slug):
    guide = get_guide(slug)
    if guide is None:
        raise Http404("Unknown guide")
    context = {
        "guide": guide,
        "other_guides": [g for g in GUIDES if g != guide],
        "breadcrumbs": breadcrumb_structured_data(
            ("Ratgeber", reverse("guide_index")),
            (guide.title, request.path),
        ),
        "article": article_structured_data(guide, request.path),
    }
    return render(request, guide.template, context)


def about(request):
    context = {
        "structured_data": about_structured_data(request.path),
    }
    return render(request, "pages/ueber_uns.html", context)


def author(request):
    """
    The author page of the Ratgeber: the founder with a short bio, their
    profile and every guide. Each guide links here from its byline.
    """
    context = {
        "guides": GUIDES,
        "structured_data": author_page_structured_data(request.path),
    }
    return render(request, "pages/autor.html", context)


def indexnow_key(request, key):
    """
    /<key>.txt: the IndexNow key file. Search engines load it to check
    that a report really comes from this site (pages/indexnow.py).
    """
    if not settings.INDEXNOW_KEY or key != settings.INDEXNOW_KEY:
        raise Http404("Unknown key")
    return HttpResponse(key, content_type="text/plain; charset=utf-8")


def llms_txt(request):
    """
    /llms.txt: what Tagesmappe is, what it costs and where the main pages
    are, as plain text for AI assistants (https://llmstxt.org). German,
    like the Ratgeber, and built from the same plans and guides as the
    site so it cannot drift from it.
    """
    context = {
        "plans": SubscriptionPlan.objects.filter(
            is_active=True).order_by("price_eur"),
        "pricing": SubscriptionPlan.pricing_summary(),
        "guides": GUIDES,
        "trial_days": settings.TRIAL_DAYS,
    }
    with translation.override("de"):
        return render(request, "llms.txt", context,
                      content_type="text/plain; charset=utf-8")
