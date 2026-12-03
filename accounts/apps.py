"""AppConfig for the accounts application."""

from django.apps import AppConfig


class AccountsConfig(AppConfig):
    name = "accounts"
    verbose_name = "Accounts & Roles"

    def ready(self):
        # Register post_save signals to mirror User.role into Django Groups.
        import accounts.signals  # noqa: F401
