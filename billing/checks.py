# billing/checks.py
from django.conf import settings
from django.core import checks

# Tagesmappe is a portfolio project: the checkout notice and the legal
# texts promise that no real money is charged, so only Stripe test keys
# may be configured. A live key fails the system checks, and with them
# "manage.py migrate" in bin/post_deploy.sh, which stops the deployment.
LIVE_KEY_PREFIXES = ("sk_live_", "rk_live_", "pk_live_")


@checks.register()
def stripe_keys_are_test_keys(app_configs, **kwargs):
    errors = []
    for name in ("STRIPE_SECRET_KEY", "STRIPE_PUBLIC_KEY"):
        if (getattr(settings, name, "") or "").startswith(LIVE_KEY_PREFIXES):
            errors.append(checks.Error(
                f"{name} is a live Stripe key.",
                hint=(
                    "Tagesmappe is a portfolio project: the checkout notice "
                    "and the legal texts say that no real money is charged. "
                    "Set Stripe test keys (sk_test_..., pk_test_...)."
                ),
                id="billing.E001",
            ))
    return errors
