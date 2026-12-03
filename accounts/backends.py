"""Custom authentication backend enabling login via email OR phone number strictly for ACTIVE accounts."""

from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend

from accounts.models import AccountStatus
from accounts.validators import normalize_phone_number

UserModel = get_user_model()


class EmailOrPhoneBackend(ModelBackend):
    """
    Authenticate a G-10 user using either their email address (case-insensitive)
    or their phone number (normalized, e.g. `0712345678` or `+254712345678`).

    Strictly blocks any account whose `account_status` is not `ACTIVE`.
    """

    def user_can_authenticate(self, user) -> bool:
        return bool(
            super().user_can_authenticate(user)
            and getattr(user, "account_status", None) == AccountStatus.ACTIVE
        )

    def authenticate(self, request, username=None, password=None, **kwargs):
        identifier = (
            username
            or kwargs.get(UserModel.USERNAME_FIELD)
            or kwargs.get("email")
            or kwargs.get("phone_number")
        )
        if not identifier or password is None:
            return None

        identifier = str(identifier).strip()
        user = None

        try:
            if "@" in identifier:
                user = UserModel._default_manager.get(email__iexact=identifier)
            else:
                normalized_phone = normalize_phone_number(identifier)
                user = UserModel._default_manager.get(phone_number=normalized_phone)
        except UserModel.DoesNotExist:
            # Mitigate user-enumeration timing differences (matches ModelBackend).
            UserModel().set_password(password)
            return None

        if user.check_password(password) and self.user_can_authenticate(user):
            return user
        return None
