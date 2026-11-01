# pages/founder.py
"""
The founder, shown on the Über-uns page, in the footer and in the
structured data (pages/structured_data.py). The founder is also the
author of the Ratgeber guides: their byline links to the author page
(/autor/gary-burke/), and the guides' Article JSON-LD names the same
person with the profiles below as sameAs.

The photo and the profiles stay empty until they exist: the pages
then show the name only, never a placeholder image or a dead link.
- FOUNDER_PHOTO: path below static/, e.g. "images/founder.webp". Square,
  at least 192x192 pixels. The file must exist, a test checks it.
- FOUNDER_PROFILES: the founder's own profiles on other sites, as
  (link text, URL), main profile first: the footer links the founder's
  name to it. Never the company's profiles (see pages/company.py).
"""
from dataclasses import dataclass

# As named in the Impressum and the AVV
FOUNDER_NAME = "Gary Burke"
FOUNDER_PHOTO = "images/founder.webp"
FOUNDER_PROFILES: list[tuple[str, str]] = [
    ("LinkedIn", "https://www.linkedin.com/in/gary-lewis-burke"),
    ("GitHub", "https://github.com/Gary-Burke"),
]


@dataclass(frozen=True)
class FounderProfile:
    label: str
    url: str


@dataclass(frozen=True)
class Founder:
    name: str
    photo: str
    profiles: tuple[FounderProfile, ...]

    @property
    def profile_url(self) -> str:
        """The main profile (the first), or "" while there is none."""
        return self.profiles[0].url if self.profiles else ""


def get_founder() -> Founder:
    return Founder(
        name=FOUNDER_NAME,
        photo=FOUNDER_PHOTO,
        profiles=tuple(
            FounderProfile(label, url) for label, url in FOUNDER_PROFILES),
    )
