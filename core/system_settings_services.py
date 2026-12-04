"""
Cached service layer for G-10 System Settings, secret-safe change logging,
per-tab Reset-to-Default, live SMTP email & SMS test dispatch, Django Group
permission sync, and full JSON backup export.
"""

from datetime import date, time
from io import BytesIO, StringIO
import zipfile

from django.conf import settings
from django.contrib.auth.models import Group, Permission
from django.core.cache import cache
from django.core.mail import EmailMessage, get_connection
from django.core.management import call_command
from django.db import OperationalError, ProgrammingError, transaction
from django.utils import timezone

from accounts.models import UserRole
from core.audit import record_audit_event
from core.cache_utils import (
    SYSTEM_SETTINGS_CACHE_KEY,
    SYSTEM_SETTINGS_TTL,
    invalidate_system_settings_cache,
)
from core.models import AuditCategory
from core.system_settings_models import (
    Loan50PctModeChoice,
    ModuleKey,
    MpesaEnvironmentChoice,
    MpesaTransactionTypeChoice,
    NotificationTemplate,
    PaperSizeChoice,
    RoleModulePermission,
    SENSITIVE_SETTING_FIELDS,
    SMSProviderChoice,
    SidebarStyleChoice,
    SystemSetting,
    SystemSettingChangeLog,
    ThemeModeChoice,
)


# Authoritative per-tab default field values (used by `seed_settings` and "Reset to Default")
TAB_DEFAULTS: dict[str, dict] = {
    "general": {
        "group_name": "G-10 Self Help Group",
        "short_name": "G-10",
        "tagline": "Unity, Discipline & Shared Prosperity",
        "registration_number": "",
        "date_of_formation": date(2019, 4, 28),
        "postal_address": "P.O. Box 2250-30200, Kitale",
        "town_locality": "Kitale",
        "country": "Kenya",
        "org_phone": "",
        "org_email": "",
        "website": "",
        "max_members": 10,
    },
    "branding": {
        "primary_color": "#0B1F4D",
        "secondary_color": "#2563EB",
        "default_theme": ThemeModeChoice.AUTO,
        "sidebar_style": SidebarStyleChoice.NAVY,
    },
    "financial": {
        "currency_code": "KES",
        "currency_symbol": "Ksh",
        "number_format": "#,##0.00",
        "date_format": "d M Y",
        "financial_year_start_month": 1,
        "main_bank_name": "I&M Bank",
        "main_bank_branch": "Kitale",
        "main_bank_account_name": "G-10 Self Help Group",
        "project_bank_name": "I&M Bank",
        "project_bank_branch": "Kitale",
        "project_bank_account_name": "G-10 Self Help Group Project Account",
        "mpesa_paybill": "",
        "mpesa_account_ref": "",
        "mpesa_till_number": "",
    },
    "loans": {
        "unsecured_50pct_interpretation": Loan50PctModeChoice.SHARES_PLUS_50_PCT,
        "require_unanimous_member_voting": True,
        "exclude_borrower_on_unsecured_vote": True,
        "allowed_collateral_types": "Vehicle Logbook, Land Title Deed",
        "long_term_max_months": 36,
        "top_up_allowed": True,
        "top_up_max_total_months": 36,
    },
    "meetings": {
        "regular_meeting_day": "First Sunday of every month",
        "default_meeting_time": time(14, 0),
        "default_meeting_venue": "Kitale",
        "agm_deadline_week": "4th week of November",
        "agm_notice_days": 30,
        "reminder_days_before_contribution": 5,
        "reminder_days_before_installment": 5,
        "reminder_days_before_meeting": 7,
    },
    "notifications": {
        "smtp_host": "",
        "smtp_port": 587,
        "smtp_username": "",
        "smtp_use_tls": True,
        "smtp_from_name": "G-10 Self Help Group",
        "smtp_from_email": "noreply@g10-kitale.or.ke",
        "sms_enabled": True,
        "sms_provider": SMSProviderChoice.CONSOLE,
        "sms_username": "sandbox",
        "sms_sender_id": "G10KITALE",
        "notify_on_registration": True,
        "notify_on_account_approval": True,
        "notify_on_contribution": True,
        "notify_on_loan_vote": True,
        "notify_on_meeting_notice": True,
        "notify_on_arrears": True,
    },
    "security": {
        "public_registration_enabled": True,
        "require_admin_approval": True,
        "password_min_length": 8,
        "password_require_uppercase": True,
        "password_require_digit": True,
        "password_require_special": False,
        "password_reset_link_expiry_hours": 24,
        "session_timeout_minutes": 30,
        "login_max_attempts": 5,
        "login_lockout_minutes": 15,
        "two_factor_placeholder_enabled": False,
        "allowed_email_domains": "",
        "ip_logging_enabled": True,
        "allow_audit_log_deletion": True,
        "allow_approval_log_deletion": True,
    },
    "mpesa": {
        "mpesa_enabled": True,
        "mpesa_environment": MpesaEnvironmentChoice.SANDBOX,
        "mpesa_consumer_key": "",
        "mpesa_business_shortcode": "174379",
        "mpesa_transaction_type": MpesaTransactionTypeChoice.PAYBILL,
        "mpesa_callback_base_url": "",
        "mpesa_allowed_ips": "",
        "mpesa_cooldown_seconds": 60,
        "mpesa_pending_timeout_minutes": 15,
    },
    "documents": {
        "receipt_prefix": "G10-RCT",
        "receipt_number_format": "{prefix}-{year}-{seq:04d}",
        "next_receipt_number": 1,
        "loan_number_format": "G10-LN-{year}-{seq:04d}",
        "member_number_format": "G10-{seq:03d}",
        "certificate_body_text": (
            "is a duly registered member in good standing of {group_name}, subject to the "
            "Constitution and Rules of the Group."
        ),
        "report_footer_text": "Official Computer-Generated Record — G-10 Self Help Group, Kitale, Kenya",
        "default_paper_size": PaperSizeChoice.A4,
    },
    "maintenance": {
        "maintenance_mode": False,
        "maintenance_message": (
            "The G-10 Self Help Group portal is undergoing scheduled maintenance. Please check back shortly."
        ),
    },
}


DEFAULT_NOTIFICATION_TEMPLATES: list[dict] = [
    {
        "event_key": "account_approved",
        "label": "Account Approved",
        "subject_template": "[{group_name}] Your Account Has Been Approved",
        "body_template": (
            "Hello {member_name},\n\n"
            "Your account on the {group_name} portal has been approved (Role: {role}). "
            "You may now sign in using your email or phone number.\n\n— {group_name}"
        ),
        "sms_template": "{group_name}: Hello {member_name}, your account has been approved ({role}). You can now sign in.",
        "available_placeholders": "{member_name}, {group_name}, {role}, {reason}",
    },
    {
        "event_key": "account_rejected",
        "label": "Account Rejected",
        "subject_template": "[{group_name}] Account Registration Decision",
        "body_template": (
            "Hello {member_name},\n\n"
            "Your account registration for {group_name} was not approved.\n"
            "Reason: {reason}\n\nPlease contact the System Admin if you need assistance."
        ),
        "sms_template": "{group_name}: Hello {member_name}, your registration was not approved. Reason: {reason}",
        "available_placeholders": "{member_name}, {group_name}, {reason}",
    },
    {
        "event_key": "monthly_contribution_reminder",
        "label": "Monthly Contribution Reminder",
        "subject_template": "[{group_name}] Monthly Contribution Reminder — Due {due_date}",
        "body_template": (
            "Hello {member_name},\n\n"
            "This is a friendly reminder that your monthly contribution of {amount} is due by {due_date}.\n\n— {group_name}"
        ),
        "sms_template": "{group_name}: Reminder {member_name}, monthly contribution {amount} is due {due_date}.",
        "available_placeholders": "{member_name}, {group_name}, {amount}, {due_date}",
    },
    {
        "event_key": "loan_installment_reminder",
        "label": "Loan Installment Reminder",
        "subject_template": "[{group_name}] Loan Installment Due {due_date}",
        "body_template": (
            "Hello {member_name},\n\n"
            "Your loan installment of {amount} is due on {due_date}. Timely repayment avoids the 5% monthly late penalty.\n\n— {group_name}"
        ),
        "sms_template": "{group_name}: Loan installment {amount} is due {due_date}. Pay on time to avoid 5% penalty.",
        "available_placeholders": "{member_name}, {group_name}, {amount}, {due_date}",
    },
    {
        "event_key": "meeting_notice",
        "label": "Group Meeting / AGM Notice",
        "subject_template": "[{group_name}] Official Meeting Notice — {due_date}",
        "body_template": (
            "Hello {member_name},\n\n"
            "You are hereby invited to the upcoming {group_name} meeting scheduled for {due_date}.\n\n— {group_name}"
        ),
        "sms_template": "{group_name}: Official meeting notice for {due_date}. Attendance is mandatory.",
        "available_placeholders": "{member_name}, {group_name}, {due_date}",
    },
]


# Constitutional default role-module permission matrix:
# (can_view, can_add, can_edit, can_approve, can_delete)
DEFAULT_ROLE_MODULE_PERMISSIONS: dict[str, dict[str, tuple[bool, bool, bool, bool, bool]]] = {
    UserRole.CHAIRPERSON: {
        ModuleKey.MEMBERS: (True, True, True, True, False),
        ModuleKey.NEXT_OF_KIN: (False, False, False, False, False),  # Strictly Secretary & own member
        ModuleKey.CONTRIBUTIONS: (True, False, False, False, False),  # Strictly Treasurer records money
        ModuleKey.LOANS: (True, True, True, True, False),
        ModuleKey.WELFARE: (True, True, True, True, False),
        ModuleKey.INVESTMENTS: (True, True, True, True, False),
        ModuleKey.MEETINGS: (True, True, True, True, False),
        ModuleKey.FINANCE: (True, False, False, True, False),  # Co-signs 3-of-4 bank vouchers
        ModuleKey.GOVERNANCE: (True, True, True, True, False),
        ModuleKey.REPORTS: (True, False, False, False, False),
        ModuleKey.SETTINGS: (False, False, False, False, False),
    },
    UserRole.SECRETARY: {
        ModuleKey.MEMBERS: (True, True, True, False, False),
        ModuleKey.NEXT_OF_KIN: (True, True, True, True, True),  # Constitutional custodian of NOK
        ModuleKey.CONTRIBUTIONS: (True, False, False, False, False),
        ModuleKey.LOANS: (True, True, True, True, False),
        ModuleKey.WELFARE: (True, True, True, True, False),
        ModuleKey.INVESTMENTS: (True, True, True, True, False),
        ModuleKey.MEETINGS: (True, True, True, True, False),
        ModuleKey.FINANCE: (True, False, False, True, False),  # Co-signs 3-of-4 bank vouchers
        ModuleKey.GOVERNANCE: (True, True, True, True, False),
        ModuleKey.REPORTS: (True, False, False, False, False),
        ModuleKey.SETTINGS: (False, False, False, False, False),
    },
    UserRole.TREASURER: {
        ModuleKey.MEMBERS: (True, False, False, False, False),
        ModuleKey.NEXT_OF_KIN: (False, False, False, False, False),
        ModuleKey.CONTRIBUTIONS: (True, True, True, True, False),  # ONLY Treasurer records money
        ModuleKey.LOANS: (True, True, True, True, False),
        ModuleKey.WELFARE: (True, False, True, True, False),
        ModuleKey.INVESTMENTS: (True, True, True, True, False),
        ModuleKey.MEETINGS: (True, False, False, False, False),
        ModuleKey.FINANCE: (True, True, True, True, False),
        ModuleKey.GOVERNANCE: (True, False, False, False, False),
        ModuleKey.REPORTS: (True, False, False, False, False),
        ModuleKey.SETTINGS: (False, False, False, False, False),
    },
    UserRole.CHIEF_WHIP: {
        ModuleKey.MEMBERS: (True, False, False, False, False),
        ModuleKey.NEXT_OF_KIN: (False, False, False, False, False),
        ModuleKey.CONTRIBUTIONS: (False, False, False, False, False),
        ModuleKey.LOANS: (True, False, False, True, False),
        ModuleKey.WELFARE: (True, False, False, False, False),
        ModuleKey.INVESTMENTS: (True, False, False, False, False),
        ModuleKey.MEETINGS: (True, True, True, False, False),  # ONLY Chief Whip records roll call
        ModuleKey.FINANCE: (True, True, False, False, False),  # ONLY Chief Whip raises fines
        ModuleKey.GOVERNANCE: (True, True, False, False, False),
        ModuleKey.REPORTS: (True, False, False, False, False),
        ModuleKey.SETTINGS: (False, False, False, False, False),
    },
    UserRole.AUDITOR: {
        ModuleKey.MEMBERS: (True, False, False, False, False),
        ModuleKey.NEXT_OF_KIN: (False, False, False, False, False),
        ModuleKey.CONTRIBUTIONS: (True, False, False, False, False),
        ModuleKey.LOANS: (True, False, False, False, False),
        ModuleKey.WELFARE: (True, False, False, False, False),
        ModuleKey.INVESTMENTS: (True, False, False, False, False),
        ModuleKey.MEETINGS: (True, False, False, False, False),
        ModuleKey.FINANCE: (True, False, False, False, False),
        ModuleKey.GOVERNANCE: (True, True, True, False, False),  # Audit reports & findings
        ModuleKey.REPORTS: (True, False, False, False, False),
        ModuleKey.SETTINGS: (False, False, False, False, False),
    },
    UserRole.MEMBER: {
        ModuleKey.MEMBERS: (True, False, False, False, False),
        ModuleKey.NEXT_OF_KIN: (True, True, True, False, False),  # Own NOK only
        ModuleKey.CONTRIBUTIONS: (True, False, False, False, False),
        ModuleKey.LOANS: (True, True, False, True, False),  # Apply & vote
        ModuleKey.WELFARE: (True, True, False, False, False),
        ModuleKey.INVESTMENTS: (True, False, False, False, False),
        ModuleKey.MEETINGS: (True, False, False, False, False),
        ModuleKey.FINANCE: (True, False, False, False, False),
        ModuleKey.GOVERNANCE: (True, False, False, True, False),
        ModuleKey.REPORTS: (True, False, False, False, False),
        ModuleKey.SETTINGS: (False, False, False, False, False),
    },
    UserRole.SYSTEM_ADMIN: {
        ModuleKey.MEMBERS: (True, True, True, False, False),
        ModuleKey.NEXT_OF_KIN: (False, False, False, False, False),
        ModuleKey.CONTRIBUTIONS: (True, False, False, False, False),
        ModuleKey.LOANS: (True, False, False, False, False),
        ModuleKey.WELFARE: (True, False, False, False, False),
        ModuleKey.INVESTMENTS: (True, False, False, False, False),
        ModuleKey.MEETINGS: (True, False, False, False, False),
        ModuleKey.FINANCE: (True, False, False, False, False),
        ModuleKey.GOVERNANCE: (True, False, False, False, False),
        ModuleKey.REPORTS: (True, False, False, False, False),
        ModuleKey.SETTINGS: (True, True, True, True, True),  # ONLY System Admin manages Settings & Users
    },
}


def get_system_settings() -> SystemSetting:
    """Return the cached singleton `SystemSetting` (0 warm SQL queries)."""
    cached = cache.get(SYSTEM_SETTINGS_CACHE_KEY)
    if cached is not None:
        return cached
    try:
        obj = SystemSetting.get_solo()
        cache.set(SYSTEM_SETTINGS_CACHE_KEY, obj, timeout=SYSTEM_SETTINGS_TTL)
        return obj
    except (OperationalError, ProgrammingError):
        # Safe in-memory fallback before initial migrations run
        return SystemSetting(pk=1)


def _format_log_value(field_name: str, value) -> str:
    if field_name in SENSITIVE_SETTING_FIELDS:
        return "[REDACTED]" if value else "(empty)"
    if value is None or value == "":
        return "(empty)"
    if hasattr(value, "name"):
        return str(value.name or "(empty)")
    return str(value)


def log_setting_changes(
    *,
    tab: str,
    before_snapshot: dict,
    instance: SystemSetting,
    changed_by,
    ip_address: str | None = None,
    note: str = "",
) -> int:
    """Compare before/after field values and persist secret-safe `SystemSettingChangeLog` entries."""
    entries: list[SystemSettingChangeLog] = []
    for field_name, old_val in before_snapshot.items():
        new_val = getattr(instance, field_name)
        old_cmp = getattr(old_val, "name", old_val)
        new_cmp = getattr(new_val, "name", new_val)
        if old_cmp == new_cmp:
            continue
        field_obj = instance._meta.get_field(field_name)
        label = str(getattr(field_obj, "verbose_name", field_name)).title()
        entries.append(
            SystemSettingChangeLog(
                tab=tab,
                field_name=field_name,
                field_label=label,
                old_value=_format_log_value(field_name, old_val),
                new_value=_format_log_value(field_name, new_val),
                changed_by=changed_by,
                ip_address=ip_address,
                note=(note or "")[:255],
            )
        )
    if entries:
        SystemSettingChangeLog.objects.bulk_create(entries)
        record_audit_event(
            category=AuditCategory.SECURITY,
            action="SYSTEM_SETTINGS_UPDATED",
            actor=changed_by,
            target=instance,
            summary=f"Updated {len(entries)} System Setting(s) in '{tab}' tab.",
            metadata={"tab": tab, "fields": [e.field_name for e in entries]},
            ip_address=ip_address,
        )
    return len(entries)


@transaction.atomic
def reset_settings_tab_to_defaults(
    *,
    tab: str,
    actor,
    ip_address: str | None = None,
) -> int:
    """Reset all fields in `tab` back to their constitutional defaults and log changes."""
    defaults = TAB_DEFAULTS.get(tab)
    if not defaults:
        return 0
    instance = SystemSetting.get_solo()
    before = {k: getattr(instance, k) for k in defaults}
    for key, val in defaults.items():
        setattr(instance, key, val)
    if tab == "branding":
        for img_field in instance.IMAGE_RESIZE_SPECS:
            before[img_field] = getattr(instance, img_field)
            setattr(instance, img_field, None)
    instance.updated_by = actor
    instance.save()
    return log_setting_changes(
        tab=tab,
        before_snapshot=before,
        instance=instance,
        changed_by=actor,
        ip_address=ip_address,
        note=f"Reset '{tab}' tab to constitutional defaults.",
    )


def seed_all_system_settings() -> dict:
    """Idempotently seed SystemSetting singleton, NotificationTemplates, RoleModulePermissions & Groups."""
    from core.services import seed_constitution_settings

    sys_obj = SystemSetting.get_solo()
    const_created, const_total = seed_constitution_settings()

    tpl_created = 0
    for spec in DEFAULT_NOTIFICATION_TEMPLATES:
        _, created = NotificationTemplate.objects.get_or_create(
            event_key=spec["event_key"],
            defaults=spec,
        )
        if created:
            tpl_created += 1

    perm_created = 0
    for role_code, modules in DEFAULT_ROLE_MODULE_PERMISSIONS.items():
        for mod_key, flags in modules.items():
            _, created = RoleModulePermission.objects.get_or_create(
                role=role_code,
                module_key=mod_key,
                defaults={
                    "can_view": flags[0],
                    "can_add": flags[1],
                    "can_edit": flags[2],
                    "can_approve": flags[3],
                    "can_delete": flags[4],
                },
            )
            if created:
                perm_created += 1

    sync_role_module_permissions_to_groups()
    invalidate_system_settings_cache()
    return {
        "system_setting_pk": sys_obj.pk,
        "constitution_created": const_created,
        "constitution_total": const_total,
        "templates_created": tpl_created,
        "role_permissions_created": perm_created,
    }


def sync_role_module_permissions_to_groups() -> None:
    """Mirror `RoleModulePermission` rows into Django `auth.Group` & `auth.Permission` mappings."""
    module_app_map: dict[str, list[str]] = {
        ModuleKey.MEMBERS: ["members"],
        ModuleKey.NEXT_OF_KIN: ["members"],
        ModuleKey.CONTRIBUTIONS: ["contributions"],
        ModuleKey.LOANS: ["loans"],
        ModuleKey.WELFARE: ["welfare"],
        ModuleKey.INVESTMENTS: ["investments"],
        ModuleKey.MEETINGS: ["meetings"],
        ModuleKey.FINANCE: ["finance"],
        ModuleKey.GOVERNANCE: ["governance"],
        ModuleKey.REPORTS: ["reports"],
        ModuleKey.SETTINGS: ["core", "accounts"],
    }
    role_label_map = dict(UserRole.choices)
    all_rows = list(RoleModulePermission.objects.all())
    by_role: dict[str, list[RoleModulePermission]] = {}
    for row in all_rows:
        by_role.setdefault(row.role, []).append(row)

    for role_code, label in role_label_map.items():
        group, _ = Group.objects.get_or_create(name=label)
        rows = by_role.get(role_code, [])
        if not rows:
            continue
        desired_ids: set[int] = set()
        for r in rows:
            apps = module_app_map.get(r.module_key, [])
            prefixes = []
            if r.can_view:
                prefixes.append("view_")
            if r.can_add:
                prefixes.append("add_")
            if r.can_edit or r.can_approve:
                prefixes.append("change_")
            if r.can_delete:
                prefixes.append("delete_")
            if not prefixes:
                continue
            qs = Permission.objects.filter(content_type__app_label__in=apps)
            for p in qs.only("id", "codename"):
                if any(p.codename.startswith(pref) for pref in prefixes):
                    desired_ids.add(p.id)
        group.permissions.set(desired_ids)


def render_notification_template(
    event_key: str,
    context: dict,
    fallback_subject: str,
    fallback_body: str,
) -> tuple[str, str]:
    """Render an editable `NotificationTemplate` safely without crashing on unknown keys."""

    class _SafeDict(dict):
        def __missing__(self, key):
            return "{" + key + "}"

    safe_ctx = _SafeDict(context)
    tpl = NotificationTemplate.objects.filter(event_key=event_key, is_active=True).first()
    if tpl:
        return (
            tpl.subject_template.format_map(safe_ctx),
            tpl.body_template.format_map(safe_ctx),
        )
    return fallback_subject.format_map(safe_ctx), fallback_body.format_map(safe_ctx)


def send_email_with_system_settings(
    *,
    subject: str,
    body: str,
    recipient_list: list[str],
    fail_silently: bool = True,
) -> int:
    """
    Send an email using live SMTP settings stored in `SystemSetting` when configured,
    falling back gracefully to Django's configured default mailer (e.g. console/locmem in tests).

    Strictly suppressed while Data Migration Mode is active (returns 0).
    """
    sys_cfg = get_system_settings()
    if getattr(sys_cfg, "data_migration_mode", False):
        return 0
    from_addr = sys_cfg.smtp_from_email or getattr(
        settings, "DEFAULT_FROM_EMAIL", "noreply@g10-kitale.or.ke"
    )
    from_header = (
        f"{sys_cfg.smtp_from_name} <{from_addr}>" if sys_cfg.smtp_from_name else from_addr
    )

    connection = None
    # Use custom SMTP backend ONLY when an explicit smtp_host is configured AND we are not
    # running inside Django's in-memory test email backend.
    default_backend = settings.MAILERS.get("default", {}).get("BACKEND", "") if hasattr(settings, "MAILERS") else ""
    if sys_cfg.smtp_host and "locmem" not in default_backend and "dummy" not in default_backend:
        connection = get_connection(
            backend="django.core.mail.backends.smtp.EmailBackend",
            host=sys_cfg.smtp_host,
            port=sys_cfg.smtp_port or 587,
            username=sys_cfg.smtp_username or None,
            password=sys_cfg.smtp_password or None,
            use_tls=bool(sys_cfg.smtp_use_tls),
            timeout=15,
            fail_silently=fail_silently,
        )

    msg = EmailMessage(
        subject=subject,
        body=body,
        from_email=from_header,
        to=recipient_list,
        connection=connection,
    )
    return msg.send(fail_silently=fail_silently)


def send_test_email(to_email: str) -> tuple[bool, str]:
    """Dispatch a test email using live System Settings and return `(ok, message)`."""
    sys_cfg = get_system_settings()
    try:
        sent = send_email_with_system_settings(
            subject=f"[{sys_cfg.group_name}] Test Email Configuration",
            body=(
                f"Hello,\n\nThis is a test email from {sys_cfg.group_name} ({sys_cfg.location_display}) "
                f"confirming your System Settings email configuration.\n\nSent at: {timezone.localtime(timezone.now()):%d %b %Y %H:%M EAT}"
            ),
            recipient_list=[to_email],
            fail_silently=False,
        )
        if sent:
            return True, f"Test email dispatched to {to_email}."
        return False, "Email backend returned 0 messages sent."
    except Exception as exc:
        return False, f"Email test failed: {exc}"


def send_test_sms(to_phone: str) -> tuple[bool, str]:
    """Dispatch a test SMS using live System Settings SMS gateway configuration."""
    from core.sms import dispatch_sms

    sys_cfg = get_system_settings()
    if not sys_cfg.sms_enabled:
        return False, "SMS gateway is currently disabled in System Settings."
    res = dispatch_sms(
        phone_number=to_phone,
        message=f"[{sys_cfg.short_name}] Test SMS confirming your gateway settings ({sys_cfg.sms_provider}).",
    )
    if res.status in {"SENT", "QUEUED"}:
        return True, f"Test SMS ({res.status}) sent via {res.provider} to {res.recipient_phone}."
    return False, f"SMS test failed ({res.status}): {res.error or 'check SMS settings'}"


def export_all_data_zip() -> bytes:
    """Export all domain data as a UTF-8 JSON dump inside a downloadable ZIP archive."""
    json_buf = StringIO()
    call_command(
        "dumpdata",
        "accounts",
        "core",
        "members",
        "contributions",
        "loans",
        "welfare",
        "investments",
        "meetings",
        "finance",
        "governance",
        indent=2,
        stdout=json_buf,
    )
    zip_buf = BytesIO()
    stamp = timezone.localtime(timezone.now()).strftime("%Y%m%d_%H%M%S")
    with zipfile.ZipFile(zip_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"g10_full_export_{stamp}.json", json_buf.getvalue().encode("utf-8"))
    return zip_buf.getvalue()

