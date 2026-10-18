from django.db import migrations

# Starting values only: the Admin feature itself reads max_admins, never
# the plan key. Plans that do not exist yet (e.g. a fresh database) are
# simply skipped; set max_admins for them in the Django admin.
MAX_ADMINS = {
    "plus": 1,
    "premium": 2,
}


def set_max_admins(apps, schema_editor):
    SubscriptionPlan = apps.get_model("billing", "SubscriptionPlan")
    for plan_key, max_admins in MAX_ADMINS.items():
        SubscriptionPlan.objects.filter(plan_key=plan_key).update(
            max_admins=max_admins)


def reset_max_admins(apps, schema_editor):
    SubscriptionPlan = apps.get_model("billing", "SubscriptionPlan")
    SubscriptionPlan.objects.update(max_admins=0)


class Migration(migrations.Migration):

    dependencies = [
        ("billing", "0003_subscriptionplan_max_admins"),
    ]

    operations = [
        migrations.RunPython(set_max_admins, reset_max_admins),
    ]
