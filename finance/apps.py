"""AppConfig for the finance (fines, discipline, dividends & double-entry GL) application."""

from django.apps import AppConfig


class FinanceConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "finance"
    verbose_name = "Finance, General Ledger, Banking & Dividends"

    def ready(self):
        import finance.signals  # noqa: F401
