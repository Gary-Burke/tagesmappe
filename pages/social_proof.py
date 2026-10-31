# pages/social_proof.py
"""
Customer proof on the homepage and the pricing page: what customers
say, how many businesses use Tagesmappe and ratings on review portals.

Everything here stays empty until it is real, and each part is only
shown once it is filled in: the site never shows placeholder or made-up
proof. Only use quotes customers wrote themselves and agreed to have
published, a customer count you can back up, and ratings as the portal
shows them. Invented or embellished proof is misleading advertising
(§ 5 UWG). Never add these ratings to the structured data either.

- TESTIMONIALS: e.g.
    Testimonial(
        quote="Seit dem Wechsel keine Stundenzettel mehr.",
        name="Anna K.",
        business="Malerbetrieb mit 8 Mitarbeitern, Köln",
    )
- CUSTOMER_COUNT: number of businesses using Tagesmappe, e.g. 40.
  Keep it current; a number that only grows on paper is misleading.
- REVIEW_RATINGS: e.g.
    ReviewRating(
        portal="OMR Reviews", url="https://omr.com/de/reviews/...",
        rating=Decimal("4.8"), count=12, as_of=date(2026, 11, 1),
    )
  Update as_of whenever you copy the figures from the portal again.
"""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal


@dataclass(frozen=True)
class Testimonial:
    quote: str  # the customer's own words, German as written
    name: str  # first name and initial of the last name
    business: str  # kind of business, size or place

    @property
    def initials(self) -> str:
        """Letters for the round avatar, e.g. "AK" for "Anna K."."""
        return "".join(part[0] for part in self.name.split()[:2]).upper()


@dataclass(frozen=True)
class ReviewRating:
    portal: str  # name of the review portal
    url: str  # Tagesmappe's profile on the portal
    rating: Decimal  # average rating as shown on the portal
    count: int  # number of reviews behind the rating
    as_of: date  # when the figures were read from the portal
    scale: int = 5  # best possible rating


TESTIMONIALS: list[Testimonial] = []
CUSTOMER_COUNT: int | None = None
REVIEW_RATINGS: list[ReviewRating] = []


@dataclass(frozen=True)
class SocialProof:
    testimonials: list[Testimonial]
    customer_count: int | None
    ratings: list[ReviewRating]

    def __bool__(self) -> bool:
        return bool(self.testimonials or self.customer_count or self.ratings)


def get_social_proof() -> SocialProof:
    return SocialProof(
        testimonials=list(TESTIMONIALS),
        customer_count=CUSTOMER_COUNT,
        ratings=list(REVIEW_RATINGS),
    )
