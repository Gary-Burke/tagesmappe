# profiles/management/commands/purge_incomplete_signups.py
import logging
import datetime

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from profiles import services
from profiles.models import UserProfile

logger = logging.getLogger(__name__)


def incomplete_signups(cutoff):
    """
    Profiles of signups that never got an account (email not confirmed,
    or onboarding not finished) and have not been used since cutoff:
    signed up and last logged in (if ever) before it.

    Only owners who never consented: an invited employee is linked to
    the employer's account at signup, and a profile that lost its account
    any other way is not an unfinished signup. Staff and superusers have
    no account either and are never included.
    """
    return UserProfile.objects.filter(
        account__isnull=True,
        role=UserProfile.Role.OWNER,
        has_consented=False,
        user__is_staff=False,
        user__is_superuser=False,
        user__date_joined__lt=cutoff,
    ).filter(
        Q(user__last_login__isnull=True) | Q(user__last_login__lt=cutoff))


class Command(BaseCommand):
    help = (
        "Deletes signups that were never completed (email not confirmed "
        "or onboarding not finished) once the signup and the last login "
        "are longer ago than settings.INCOMPLETE_SIGNUP_RETENTION_DAYS: "
        "the user, profile, allauth email addresses and django-axes "
        "login records. Not scheduled: run it by hand (heroku run "
        "python manage.py purge_incomplete_signups)."
    )

    def handle(self, *args, **options):
        cutoff = timezone.now() - datetime.timedelta(
            days=settings.INCOMPLETE_SIGNUP_RETENTION_DAYS)

        profile_ids = list(
            incomplete_signups(cutoff).values_list("pk", flat=True))

        deleted_count = 0
        failed_ids = []
        for profile_id in profile_ids:
            try:
                if self._delete_signup(profile_id, cutoff):
                    deleted_count += 1
            except Exception as e:
                failed_ids.append(profile_id)
                logger.error(
                    f"Failed to delete incomplete signup {profile_id}: {e}",
                    exc_info=True,
                )

        self.stdout.write(self.style.SUCCESS(
            f"Deleted {deleted_count} incomplete signup(s)."))

        # Exit with an error, so the scheduler shows the run as failed,
        # not only the log. The other signups were still deleted.
        if failed_ids:
            raise CommandError(
                f"Failed to delete {len(failed_ids)} incomplete signup(s): "
                f"profile IDs {failed_ids}.")

    def _delete_signup(self, profile_id, cutoff):
        with transaction.atomic():
            # Lock and re-check: the user could have finished onboarding
            # or logged in between the query above and this point.
            profile = incomplete_signups(cutoff).select_for_update().filter(
                pk=profile_id).select_related("user").first()
            if profile is None:
                return False

            user = profile.user
            usernames = services.login_record_usernames(user)

            # Cascades to UserProfile, its history rows and allauth's
            # EmailAddress. Consent records, business details and
            # attendance data only exist with an account.
            user.delete()

            services.delete_login_records(usernames)

        logger.info(f"Incomplete signup {profile_id} deleted")
        return True
