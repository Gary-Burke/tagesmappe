# 0018_backfill_subdivision_history.py
from django.db import migrations
from django.utils import timezone


def backfill_subdivision_history(apps, schema_editor):
    UserProfile = apps.get_model('profiles', 'UserProfile')
    SubdivisionHistory = apps.get_model('profiles', 'SubdivisionHistory')

    for profile in UserProfile.objects.exclude(subdivision=''):
        SubdivisionHistory.objects.create(
            user_profile=profile,
            subdivision=profile.subdivision,
            effective_from=timezone.localtime(profile.created_at).date(),
        )


class Migration(migrations.Migration):

    dependencies = [
        ('profiles', '0017_subdivisionhistory'),
    ]

    operations = [
        migrations.RunPython(
            backfill_subdivision_history, migrations.RunPython.noop),
    ]
