# billing/models.py
from dataclasses import dataclass
from decimal import Decimal

from django.db import models
from django.utils.translation import gettext_lazy as _

# Included in every plan: the plans differ only in team size and Admin
# places. Rows of the comparison table on the pricing page.
FEATURES_IN_EVERY_PLAN = (
    _("Arbeitszeiterfassung"),
    _("Urlaubsverwaltung"),
    _("Teamkalender"),
    _("Datenexport (CSV und JSON)"),
    _("Server in der EU"),
    _("Monatlich kündbar"),
)


@dataclass(frozen=True)
class PricingSummary:
    """The cheapest active plan and the largest team any plan covers."""
    entry_price: Decimal
    entry_seats: int
    max_seats: int


class SubscriptionPlan(models.Model):
    class PlanKey(models.TextChoices):
        MICRO = 'micro', 'Mikro'
        SMALL = 'small', 'Klein'
        PLUS = 'plus', 'Plus'
        PREMIUM = 'premium', 'Premium'

    # Highlighted on the pricing page as the plan that suits most
    # businesses: a border and a badge, nothing is pre-selected.
    RECOMMENDED_PLAN_KEY = PlanKey.SMALL

    plan_key = models.CharField(
        max_length=30, choices=PlanKey.choices, unique=True)
    display_name = models.CharField(max_length=255)
    price_eur = models.DecimalField(max_digits=5, decimal_places=2)
    max_seats = models.IntegerField()
    # Employees the owner can promote to Admin; 0 = no Admin feature.
    max_admins = models.PositiveSmallIntegerField(default=0)
    stripe_price_id = models.CharField(max_length=255, null=True, blank=True)
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return f"{self.display_name} ({self.plan_key})"

    @property
    def is_recommended(self) -> bool:
        return self.plan_key == self.RECOMMENDED_PLAN_KEY

    @classmethod
    def pricing_summary(cls) -> PricingSummary | None:
        """
        Entry price and team sizes for copy such as "ab 12 € im Monat für
        bis zu 5 Mitarbeiter". Read from the active plans, so the copy
        follows price changes. None when no plan is active.
        """
        plans = cls.objects.filter(is_active=True)
        entry = plans.order_by("price_eur").first()
        if entry is None:
            return None
        return PricingSummary(
            entry_price=entry.price_eur,
            entry_seats=entry.max_seats,
            max_seats=plans.aggregate(models.Max("max_seats"))[
                "max_seats__max"],
        )
