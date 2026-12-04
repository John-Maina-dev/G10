"""
cPanel-friendly Django cache helpers and automatic signal invalidation.

Works identically with Django's `DatabaseCache`, `FileBasedCache`, or `LocMemCache`
(zero Redis / Celery dependency required).
"""

from django.core.cache import cache
from django.db.models.signals import post_delete, post_save

DASHBOARD_STATS_KEY_PREFIX = "g10:dashboard:group_stats_v1:"
DASHBOARD_STATS_TTL = 120

NOTIF_USER_KEY_PREFIX = "g10:notif:user_v1:"
NOTIF_USER_TTL = 120

SIGNATORY_USER_KEY_PREFIX = "g10:signatory:user_v1:"
SIGNATORY_USER_TTL = 300

MEMBER_PROFILE_USER_KEY_PREFIX = "g10:member_prof:user_v1:"
MEMBER_PROFILE_USER_TTL = 300

SYSTEM_SETTINGS_CACHE_KEY = "g10:system_setting_solo_v1"
SYSTEM_SETTINGS_TTL = 300

PENDING_APPROVALS_COUNT_KEY = "g10:pending_approvals_count_v1"
PENDING_APPROVALS_COUNT_TTL = 120


def dashboard_stats_cache_key(today_iso: str) -> str:
    return f"{DASHBOARD_STATS_KEY_PREFIX}{today_iso}"


def user_notifications_cache_key(user_id: int) -> str:
    return f"{NOTIF_USER_KEY_PREFIX}{user_id}"


def user_signatory_cache_key(user_id: int) -> str:
    return f"{SIGNATORY_USER_KEY_PREFIX}{user_id}"


def user_member_profile_cache_key(user_id: int) -> str:
    return f"{MEMBER_PROFILE_USER_KEY_PREFIX}{user_id}"


def invalidate_dashboard_cache(*args, **kwargs) -> None:
    """Clear today's cached group dashboard KPIs and chart datasets."""
    from django.utils import timezone

    today_iso = timezone.localdate().isoformat()
    cache.delete(dashboard_stats_cache_key(today_iso))


def invalidate_user_notifications_cache(user_id: int | None) -> None:
    if user_id:
        cache.delete(user_notifications_cache_key(user_id))


def invalidate_user_signatory_cache(user_id: int | None) -> None:
    if user_id:
        cache.delete(user_signatory_cache_key(user_id))


def invalidate_user_member_profile_cache(user_id: int | None) -> None:
    if user_id:
        cache.delete(user_member_profile_cache_key(user_id))


def invalidate_system_settings_cache(*args, **kwargs) -> None:
    """Clear the cached singleton SystemSetting instance."""
    cache.delete(SYSTEM_SETTINGS_CACHE_KEY)


def invalidate_pending_approvals_cache(*args, **kwargs) -> None:
    """Clear the cached System Admin sidebar count of pending account approvals."""
    cache.delete(PENDING_APPROVALS_COUNT_KEY)


def _on_system_settings_change(sender, instance, **kwargs) -> None:
    invalidate_system_settings_cache()


def _on_user_change(sender, instance, **kwargs) -> None:
    invalidate_pending_approvals_cache()


def _on_member_change(sender, instance, **kwargs) -> None:
    invalidate_user_member_profile_cache(getattr(instance, "user_id", None))
    invalidate_dashboard_cache()


def _on_constitution_change(sender, instance, **kwargs) -> None:
    from core.services import invalidate_constitution_cache

    invalidate_constitution_cache()
    invalidate_dashboard_cache()


def _on_notification_change(sender, instance, **kwargs) -> None:
    invalidate_user_notifications_cache(getattr(instance, "recipient_id", None))


def _on_signatory_change(sender, instance, **kwargs) -> None:
    invalidate_user_signatory_cache(getattr(instance, "user_id", None))


def register_cache_invalidation_signals() -> None:
    """Connect `post_save` and `post_delete` signals for automatic cache invalidation."""
    from django.apps import apps

    # SystemSetting -> bust singleton System Settings cache
    try:
        SystemSetting = apps.get_model("core", "SystemSetting")
        post_save.connect(
            _on_system_settings_change,
            sender=SystemSetting,
            dispatch_uid="g10_cache_system_setting_save",
        )
        post_delete.connect(
            _on_system_settings_change,
            sender=SystemSetting,
            dispatch_uid="g10_cache_system_setting_delete",
        )
    except LookupError:
        pass

    # User -> bust pending approvals count badge cache
    try:
        User = apps.get_model("accounts", "User")
        post_save.connect(
            _on_user_change,
            sender=User,
            dispatch_uid="g10_cache_user_pending_save",
        )
        post_delete.connect(
            _on_user_change,
            sender=User,
            dispatch_uid="g10_cache_user_pending_delete",
        )
    except LookupError:
        pass

    # ConstitutionSetting -> bust settings + dashboard caches
    try:
        ConstitutionSetting = apps.get_model("core", "ConstitutionSetting")
        post_save.connect(
            _on_constitution_change,
            sender=ConstitutionSetting,
            dispatch_uid="g10_cache_constitution_save",
        )
        post_delete.connect(
            _on_constitution_change,
            sender=ConstitutionSetting,
            dispatch_uid="g10_cache_constitution_delete",
        )
    except LookupError:
        pass

    # Notification -> bust recipient's topbar notification badge cache
    try:
        Notification = apps.get_model("core", "Notification")
        post_save.connect(
            _on_notification_change,
            sender=Notification,
            dispatch_uid="g10_cache_notification_save",
        )
        post_delete.connect(
            _on_notification_change,
            sender=Notification,
            dispatch_uid="g10_cache_notification_delete",
        )
    except LookupError:
        pass

    # MainBankSignatory -> bust user signatory flag cache
    try:
        MainBankSignatory = apps.get_model("finance", "MainBankSignatory")
        post_save.connect(
            _on_signatory_change,
            sender=MainBankSignatory,
            dispatch_uid="g10_cache_signatory_save",
        )
        post_delete.connect(
            _on_signatory_change,
            sender=MainBankSignatory,
            dispatch_uid="g10_cache_signatory_delete",
        )
    except LookupError:
        pass

    # Member -> bust user's cached profile link + dashboard stats
    try:
        Member = apps.get_model("members", "Member")
        post_save.connect(
            _on_member_change,
            sender=Member,
            dispatch_uid="g10_cache_member_save",
        )
        post_delete.connect(
            _on_member_change,
            sender=Member,
            dispatch_uid="g10_cache_member_delete",
        )
    except LookupError:
        pass

    # Financial / operational domain models -> bust shared dashboard stats & charts cache
    dashboard_models = [
        ("contributions", "MemberLedgerEntry"),
        ("contributions", "MonthlyShareContribution"),
        ("contributions", "WelfareContribution"),
        ("contributions", "MembershipDefaultFlag"),
        ("loans", "LoanApplication"),
        ("loans", "LoanInstallment"),
        ("welfare", "WelfareClaim"),
        ("welfare", "WelfareRefund"),
        ("finance", "Fine"),
        ("meetings", "Meeting"),
        ("meetings", "MeetingAttendance"),
        ("investments", "InvestmentProject"),
        ("investments", "ProjectMemberHolding"),
        ("investments", "MainToProjectTransfer"),
        ("investments", "ProjectCashflow"),
        ("investments", "ProfitDistribution"),
        ("mpesa", "MpesaTransaction"),
    ]
    for app_label, model_name in dashboard_models:
        try:
            model_cls = apps.get_model(app_label, model_name)
        except LookupError:
            continue
        post_save.connect(
            invalidate_dashboard_cache,
            sender=model_cls,
            dispatch_uid=f"g10_cache_dash_save_{app_label}_{model_name}",
        )
        post_delete.connect(
            invalidate_dashboard_cache,
            sender=model_cls,
            dispatch_uid=f"g10_cache_dash_del_{app_label}_{model_name}",
        )
