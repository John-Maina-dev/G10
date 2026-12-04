"""
Centralized Data Migration Mode & Go-Live Date guardrails (zero extra warm DB queries).

Used across notifications, SMS, emails, reminders, auto-penalty crons, M-Pesa Daraja
integration, and post-finalization historical period read-only locks.
"""

from datetime import date

from django.core.exceptions import ValidationError


def _get_sys_settings_safe():
    try:
        from core.system_settings_services import get_system_settings

        return get_system_settings()
    except Exception:
        return None


def is_migration_mode_active() -> bool:
    """Return True if System Admin has enabled Data Migration Mode."""
    cfg = _get_sys_settings_safe()
    return bool(cfg and getattr(cfg, "data_migration_mode", False))


def get_migration_go_live_date() -> date | None:
    """Return the configured Go-Live (cut-over) date, or None if not set."""
    cfg = _get_sys_settings_safe()
    return getattr(cfg, "migration_go_live_date", None) if cfg else None


def is_migration_finalized() -> bool:
    """Return True if Data Migration has been reconciled and finalized (locking pre-go-live records)."""
    cfg = _get_sys_settings_safe()
    return bool(cfg and getattr(cfg, "migration_finalized_lock", False))


def is_date_before_or_on_go_live(target_date: date | None) -> bool:
    """Return True if `target_date` falls on or before the configured `migration_go_live_date`."""
    if target_date is None:
        return False
    go_live = get_migration_go_live_date()
    return bool(go_live and target_date <= go_live)


def assert_date_not_locked_by_finalized_migration(
    target_date: date | None,
    *,
    is_reversal: bool = False,
    allow_adjustment: bool = False,
) -> None:
    """
    Enforce the post-finalization rule: once migration is finalized, records dated on
    or before the Go-Live Date become strictly read-only except by explicit reversal entries.
    """
    if is_reversal or allow_adjustment or target_date is None:
        return
    cfg = _get_sys_settings_safe()
    if (
        cfg
        and getattr(cfg, "migration_finalized_lock", False)
        and not getattr(cfg, "data_migration_mode", False)
        and getattr(cfg, "migration_go_live_date", None) is not None
        and target_date <= cfg.migration_go_live_date
    ):
        raise ValidationError(
            f"Historical records on or before the finalized Go-Live Date "
            f"({cfg.migration_go_live_date.strftime('%d %b %Y')}) are read-only. "
            f"Post an authorized reversal entry instead."
        )


def assert_mpesa_allowed() -> None:
    """Block outbound M-Pesa Daraja API calls while Data Migration Mode is active."""
    if is_migration_mode_active():
        raise ValidationError(
            "M-Pesa calls are disabled while Data Migration Mode is active. "
            "Finalize migration and exit Migration Mode before initiating live M-Pesa transactions."
        )

