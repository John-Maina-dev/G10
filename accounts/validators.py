"""Phone number normalization and validation helpers (Kenya-friendly)."""

import re

from django.core.exceptions import ValidationError

# Matches Kenyan local mobile numbers (07XXXXXXXX or 01XXXXXXXX)
_KE_LOCAL_RE = re.compile(r"^0([17]\d{8})$")
# Matches Kenyan country code without leading '+' (2547XXXXXXXX or 2541XXXXXXXX)
_KE_INTL_NO_PLUS_RE = re.compile(r"^254([17]\d{8})$")
# Matches Kenyan E.164 format (+2547XXXXXXXX or +2541XXXXXXXX)
_KE_E164_RE = re.compile(r"^\+254([17]\d{8})$")
# Generic E.164-like international phone number (9 to 15 digits, optional '+')
_GENERIC_PHONE_RE = re.compile(r"^\+?\d{9,15}$")


def normalize_phone_number(raw_phone: str) -> str:
    """
    Normalize a phone number into a canonical format for storage and lookup.

    Kenyan numbers such as `0712 345 678`, `254712345678`, or `+254-712-345-678`
    all normalize to `+254712345678` so login works regardless of format.
    """
    if not raw_phone:
        return ""

    cleaned = re.sub(r"[\s\-\(\)\.]+", "", str(raw_phone).strip())

    match = _KE_LOCAL_RE.match(cleaned)
    if match:
        return f"+254{match.group(1)}"

    match = _KE_INTL_NO_PLUS_RE.match(cleaned)
    if match:
        return f"+254{match.group(1)}"

    match = _KE_E164_RE.match(cleaned)
    if match:
        return f"+254{match.group(1)}"

    return cleaned


def validate_phone_number(value: str) -> None:
    """Validate that a phone number is a valid Kenyan or international number."""
    normalized = normalize_phone_number(value)
    if not normalized or not _GENERIC_PHONE_RE.match(normalized):
        raise ValidationError(
            "Enter a valid phone number (e.g. 0712345678 or +254712345678)."
        )
    if normalized.startswith("+254") and not _KE_E164_RE.match(normalized):
        raise ValidationError(
            "Enter a valid Kenyan mobile number (e.g. 0712345678 or +254712345678)."
        )

