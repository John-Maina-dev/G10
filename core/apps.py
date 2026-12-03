"""AppConfig for the core application."""

from django.apps import AppConfig


class CoreConfig(AppConfig):
    name = "core"
    verbose_name = "Core & Constitution Rules"

    def ready(self):
        import core.signals  # noqa: F401
        from core.audit_signals import connect_sensitive_model_audit_signals
        from core.cache_utils import register_cache_invalidation_signals

        connect_sensitive_model_audit_signals()
        register_cache_invalidation_signals()
