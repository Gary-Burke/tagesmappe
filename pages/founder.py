# pages/founder.py
"""
The founder, shown on the Über-uns page, in the footer and in the
structured data (pages/structured_data.py). The founder is also the
author of the Ratgeber guides: their byline links to the author page
(/autor/gary-burke/), and the guides' Article JSON-LD names the same
person with the profile below as sameAs.

The photo and the profile link stay empty until they exist: the pages
then show the name only, never a placeholder image or a dead link.
- FOUNDER_PHOTO: path below static/, e.g. "images/founder.webp". Square,
  at least 192x192 pixels. The file must exist, a test checks it.
- FOUNDER_PROFILE_URL: a professional profile, e.g. on LinkedIn.
- FOUNDER_PROFILE_LABEL: the link text, e.g. "LinkedIn".
"""
from dataclasses import dataclass

# As named in the Impressum and the AVV
FOUNDER_NAME = "Gary Burke"
FOUNDER_PHOTO = "images/founder.webp"
FOUNDER_PROFILE_URL = "https://www.linkedin.com/in/gary-lewis-burke"
FOUNDER_PROFILE_LABEL = "LinkedIn"


@dataclass(frozen=True)
class Founder:
    name: str
    photo: str
    profile_url: str
    profile_label: str


def get_founder() -> Founder:
    return Founder(
        name=FOUNDER_NAME,
        photo=FOUNDER_PHOTO,
        profile_url=FOUNDER_PROFILE_URL,
        profile_label=FOUNDER_PROFILE_LABEL or FOUNDER_PROFILE_URL,
    )
