# pages/guides.py
"""
The Ratgeber (guides): short answers to legal questions that employers
in small businesses search for. The guides are German only, because they
explain German law (the same as the legal pages).

This list drives the URLs, the overview page, the sitemap and the
structured data. To add a guide: add an entry here and a template in
pages/templates/pages/ratgeber/. When you change the content of a guide,
set `modified` to the date of the change.
"""
from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class Guide:
    slug: str  # URL: /ratgeber/<slug>/
    title: str  # H1: the question the guide answers
    description: str  # meta description and teaser on the overview
    published: date
    modified: date
    # <title> when the question is too long for it (see page_title)
    seo_title: str = ""

    @property
    def template(self) -> str:
        return f"pages/ratgeber/{self.slug.replace('-', '_')}.html"

    @property
    def page_title(self) -> str:
        """
        The page's own part of the <title>, before " - Tagesmappe".
        Search results cut titles after about 60 characters, so with the
        suffix this part should be 17-47 characters long. A test flags
        guides whose title is too long instead of cutting it here.
        """
        return self.seo_title or self.title


GUIDES = [
    Guide(
        slug="arbeitszeiterfassung-pflicht",
        title="Ist Arbeitszeiterfassung Pflicht?",
        description=(
            "Ja: Arbeitgeber in Deutschland müssen die Arbeitszeit ihrer "
            "Mitarbeiter erfassen, auch im kleinen Betrieb. Was Sie erfassen "
            "müssen und was bei Verstößen droht."
        ),
        published=date(2026, 10, 10),
        modified=date(2026, 11, 1),
    ),
    Guide(
        slug="urlaubsanspruch",
        title="Wie viele Urlaubstage stehen Mitarbeitern zu?",
        description=(
            "Bei einer 5-Tage-Woche sind es mindestens 20 Urlaubstage im "
            "Jahr. So berechnen Sie den Urlaubsanspruch, auch bei Teilzeit "
            "und im Eintrittsjahr."
        ),
        published=date(2026, 10, 10),
        modified=date(2026, 11, 1),
    ),
    Guide(
        slug="resturlaub",
        title="Wann verfällt Resturlaub?",
        description=(
            "Übertragener Urlaub muss meist bis zum 31. März genommen werden. "
            "Er verfällt aber nur, wenn der Arbeitgeber rechtzeitig darauf "
            "hingewiesen hat."
        ),
        published=date(2026, 10, 10),
        modified=date(2026, 11, 1),
    ),
    Guide(
        slug="urlaubsverfall-hinweis",
        title="Wie weise ich Mitarbeiter auf den Urlaubsverfall hin?",
        seo_title="Hinweis auf Urlaubsverfall: Muster und Fristen",
        description=(
            "Urlaub verfällt nur nach einem Hinweis des Arbeitgebers. Was "
            "darin stehen muss, wann er kommen sollte und zwei Mustertexte "
            "zum Übernehmen."
        ),
        published=date(2026, 11, 5),
        modified=date(2026, 11, 5),
    ),
    Guide(
        slug="arbeitszeit-pausen",
        title="Wie lange darf man am Tag arbeiten und welche Pausen gelten?",
        seo_title="Arbeitszeit und Pausen: Was gilt pro Tag?",
        description=(
            "8 Stunden am Tag, höchstens 10 Stunden, 30 oder 45 Minuten Pause "
            "und 11 Stunden Ruhezeit: die wichtigsten Regeln des "
            "Arbeitszeitgesetzes einfach erklärt."
        ),
        published=date(2026, 10, 10),
        modified=date(2026, 11, 1),
    ),
]


def get_guide(slug: str) -> Guide | None:
    return next((guide for guide in GUIDES if guide.slug == slug), None)
