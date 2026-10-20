# profiles/templatetags/verification_code.py
from django import template

from profiles.utils import (
    pending_code_verification,
    verification_code_minutes_left,
)

register = template.Library()


@register.simple_tag(takes_context=True)
def code_minutes_left(context):
    """
    {% code_minutes_left as minutes %} on the code page: minutes until
    the code expires, or None without a pending verification.
    """
    state = pending_code_verification(context["request"])
    return verification_code_minutes_left(state) if state else None
