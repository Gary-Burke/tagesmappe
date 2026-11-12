from django.apps import AppConfig


class BillingConfig(AppConfig):
    name = 'billing'

    def ready(self):
        # Registers the system check that refuses live Stripe keys
        from . import checks  # noqa: F401
