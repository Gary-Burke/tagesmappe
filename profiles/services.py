# profiles/services.py
from allauth.account.models import EmailAddress
from axes.models import AccessAttempt, AccessFailureLog, AccessLog
from django.db import transaction
from django.db.models import Q
from django.utils.translation import gettext as _, ngettext

from legal.models import ConsentRecord
from legal.utils import DOCUMENT_URLS, avv_hash

from .models import Account, Invitation, UserProfile


class AdminRoleError(Exception):
    """The role change is not possible; the message is shown to the owner."""


def _display_name(profile):
    name = f"{profile.first_name or ''} {profile.last_name or ''}".strip()
    return name or profile.user.email


def promote_to_admin(employee, *, owner, ip_address, user_agent):
    """
    Makes an active, onboarded staff member an admin, if the plan has a
    free admin place (Account.max_admins).

    The owner confirms that the person may see the employees' health data
    (sick leave), as required by § 8.2 of the AVV. The confirmation is
    stored like the AVV consent at onboarding, with the current AVV hash.

    The account row is locked, so two promotions at the same time cannot
    go over the limit.
    """
    with transaction.atomic():
        account = Account.objects.select_for_update().get(
            pk=employee.account_id)
        employee.refresh_from_db()

        if account.max_admins == 0:
            raise AdminRoleError(_("Ihr Tarif enthält keine Admins."))
        if employee.role == UserProfile.Role.ADMIN:
            raise AdminRoleError(_("{name} ist bereits Admin.").format(
                name=_display_name(employee)))
        if employee.role != UserProfile.Role.STAFF or not employee.is_active:
            raise AdminRoleError(_(
                "Nur aktive Mitarbeiter können zum Admin ernannt werden."))
        if not employee.first_name:
            raise AdminRoleError(_(
                "{email} hat die Registrierung noch nicht abgeschlossen."
            ).format(email=employee.user.email))
        if not account.has_free_admin_slot():
            raise AdminRoleError(ngettext(
                "Ihr Tarif erlaubt höchstens {max_admins} Admin.",
                "Ihr Tarif erlaubt höchstens {max_admins} Admins.",
                account.max_admins,
            ).format(max_admins=account.max_admins))

        employee.role = UserProfile.Role.ADMIN
        employee.save(update_fields=["role"])

        ConsentRecord.objects.create(
            user_profile=owner,
            document_type="avv",
            document_url=DOCUMENT_URLS["avv"],
            document_hash=avv_hash(),
            ip_address=ip_address,
            user_agent=user_agent,
        )
    return employee


def demote_admin(employee):
    """Turns an admin back into staff."""
    if employee.role != UserProfile.Role.ADMIN:
        raise AdminRoleError(_("{name} ist kein Admin.").format(
            name=_display_name(employee)))
    employee.role = UserProfile.Role.STAFF
    employee.save(update_fields=["role"])
    return employee


def reset_admins(account):
    """
    Turns every admin of the account back into staff, e.g. after a
    downgrade. Returns how many were reset.
    """
    return account.user_profiles.filter(
        role=UserProfile.Role.ADMIN,
    ).update(role=UserProfile.Role.STAFF)


def invitation_error(invitation):
    """
    Why the invitee cannot join with this invitation now, as the message
    shown to them, or None if they can. Checked when the invite link is
    opened and again at signup, since the invitation can be revoked,
    expire or lose its seat in between. None as invitation means it was
    deleted (with its account).
    """
    if invitation is not None:
        if invitation.status == Invitation.Status.ACCEPTED:
            return _("Diese Einladung wurde bereits angenommen.")
        if invitation.status == Invitation.Status.REVOKED:
            return _("Diese Einladung wurde widerrufen. Bitte wenden Sie "
                     "sich an Ihren Arbeitgeber.")
    if invitation is None or not invitation.is_valid():
        return _("Diese Einladung ist abgelaufen. Bitte wenden Sie "
                 "sich an Ihren Arbeitgeber.")
    # The invitation stays pending, so the link works again once the
    # owner frees a seat or upgrades the plan.
    if not invitation.account.has_free_seat():
        return _("Für dieses Unternehmen ist derzeit kein Mitarbeiterplatz "
                 "frei. Bitte wenden Sie sich an Ihren Arbeitgeber.")
    return None


def join_account(invitation, profile):
    """
    Makes the profile staff of the invitation's account and marks the
    invitation accepted. Returns None, or the message why not (see
    invitation_error), e.g. when the last free seat was taken since the
    caller checked the invitation.

    The account row is locked and the invitation re-checked, so two
    invitees cannot both take the last free seat, and an invitation is
    accepted only once.
    """
    with transaction.atomic():
        Account.objects.select_for_update().get(pk=invitation.account_id)
        invitation.refresh_from_db()
        error = invitation_error(invitation)
        if error:
            return error

        profile.account = invitation.account
        profile.role = UserProfile.Role.STAFF
        profile.save()

        invitation.status = Invitation.Status.ACCEPTED
        invitation.save()
    return None


def login_record_usernames(user):
    """
    The usernames django-axes may have stored for this user: every
    address the user has. Collect them before the user (and allauth's
    EmailAddress rows) are deleted.
    """
    usernames = {user.email, user.username}
    usernames.update(EmailAddress.objects.filter(
        user=user).values_list("email", flat=True))
    return usernames


def delete_login_records(usernames):
    """
    Deletes all django-axes records (username = email, IP address, user
    agent) of the given usernames. The rows have no foreign key to the
    user, so deleting a user leaves them behind.
    """
    query = Q()
    for username in {u for u in usernames if u}:
        query |= Q(username__iexact=username)
    if not query:
        return
    for model in (AccessLog, AccessAttempt, AccessFailureLog):
        model.objects.filter(query).delete()
