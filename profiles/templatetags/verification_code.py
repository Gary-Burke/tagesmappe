# profiles/templatetags/verification_code.py
from allauth.account.internal.flows.email_verification_by_code import (
    EMAIL_VERIFICATION_CODE_SESSION_KEY,
)
from django import template

from profiles.utils import verification_code_minutes_left

register = template.Library()


@register.simple_tag(takes_context=True)
def code_minutes_left(context):
    """
    {% code_minutes_left as minutes %} on the code page: minutes until
    the code expires, or None without a pending verification.
    """
    state = context["request"].session.get(
        EMAIL_VERIFICATION_CODE_SESSION_KEY)
    return verification_code_minutes_left(state) if state else None
