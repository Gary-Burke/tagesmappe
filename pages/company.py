# pages/company.py
"""
Profiles of the company Tagesmappe on other sites, e.g. its LinkedIn
company page. They go into "sameAs" of the Organization in the structured
data (pages/structured_data.py), which tells search engines and AI
assistants that the site and these profiles are the same company. The
footer links them too, so the structured data only says what the page
shows.

Add only profiles the company owns, never the founder's personal
profiles (those belong to the founder, see pages/founder.py). Search
engines look for at least three. The list stays empty until they exist:
the footer then shows no links and the structured data has no sameAs.

Each entry is (link text, URL), for example:
    ("LinkedIn", "https://www.linkedin.com/company/tagesmappe"),
"""
from dataclasses import dataclass

COMPANY_PROFILES: list[tuple[str, str]] = [
    ("Youtube", "https://www.youtube.com/@Tagesmappe/"),
    ("Facebook", "https://www.facebook.com/people/Tagesmappe/61595812724082/"),
    ("Instagram", "https://www.instagram.com/tagesmappe/")
]


@dataclass(frozen=True)
class CompanyProfile:
    label: str
    url: str


def get_company_profiles() -> list[CompanyProfile]:
    return [CompanyProfile(label, url) for label, url in COMPANY_PROFILES]
