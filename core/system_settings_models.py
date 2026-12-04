"""
Singleton System Settings, Notification Templates, Role-Module Permissions & Settings Change Log.

All sensitive credentials (SMTP password, SMS API key, Bank account numbers) are encrypted
at rest via `core.crypto.EncryptedTextField`, masked in the UI, and never written to logs.
Uploaded branding images receive safe UUID filenames and are validated & resized via Pillow.
"""

from datetime import date, time
from io import BytesIO
from pathlib import Path
import secrets
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db import models

from core.crypto import EncryptedTextField, mask_identifier
from core.validators import validate_no_script_injection, validate_safe_image_upload

HEX_COLOR_VALIDATOR = RegexValidator(
    regex=r"^#[0-9A-Fa-f]{6}$",
    message="Enter a valid 6-digit hex color code (e.g. #0B1F4D).",
)

SENSITIVE_SETTING_FIELDS: frozenset[str] = frozenset(
    {
        "smtp_password",
        "sms_api_key",
        "main_bank_account_number",
        "project_bank_account_number",
        "mpesa_consumer_secret",
        "mpesa_passkey",
        "mpesa_callback_secret",
    }
)


def _safe_branding_upload(subdir: str):
    def _upload_to(instance, filename: str) -> str:
        ext = Path(filename or "image.png").suffix.lower()
        if ext not in {".png", ".jpg", ".jpeg", ".webp"}:
            ext = ".png"
        return f"branding/{subdir}/{uuid.uuid4().hex[:16]}{ext}"

    return _upload_to


def _logo_upload(instance, filename):
    return _safe_branding_upload("logo")(instance, filename)


def _favicon_upload(instance, filename):
    return _safe_branding_upload("favicon")(instance, filename)


def _login_bg_upload(instance, filename):
    return _safe_branding_upload("login_bg")(instance, filename)


def _letterhead_upload(instance, filename):
    return _safe_branding_upload("letterhead")(instance, filename)


def _chair_sig_upload(instance, filename):
    return _safe_branding_upload("signatures")(instance, filename)


def _sec_sig_upload(instance, filename):
    return _safe_branding_upload("signatures")(instance, filename)


class ThemeModeChoice(models.TextChoices):
    AUTO = "auto", "Auto (Follow System)"
    LIGHT = "light", "Light Mode"
    DARK = "dark", "Dark Mode"


class SidebarStyleChoice(models.TextChoices):
    NAVY = "navy", "G-10 Brand Navy"
    DARK = "dark", "Deep Slate Dark"
    LIGHT = "light", "Crisp White"


class PaperSizeChoice(models.TextChoices):
    A4 = "A4", "A4 (210 × 297 mm)"
    LETTER = "LETTER", "US Letter (8.5 × 11 in)"


class SMSProviderChoice(models.TextChoices):
    CONSOLE = "console", "Console / Local Log (Development)"
    AFRICASTALKING = "africastalking", "Africa's Talking (Kenya)"
    PLACEHOLDER = "placeholder", "Custom HTTP Gateway (Placeholder)"


class Loan50PctModeChoice(models.TextChoices):
    SHARES_PLUS_50_PCT = "SHARES_PLUS_50_PCT", "Shares + 50% (150% of 3-Month Backdated Shares)"
    PCT_OF_SHARES = "PCT_OF_SHARES", "50% of 3-Month Backdated Shares"


class MpesaEnvironmentChoice(models.TextChoices):
    SANDBOX = "sandbox", "Sandbox (Testing — Safaricom Daraja)"
    PRODUCTION = "production", "Production (Live Safaricom M-Pesa)"


class MpesaTransactionTypeChoice(models.TextChoices):
    PAYBILL = "CustomerPayBillOnline", "Paybill (CustomerPayBillOnline)"
    BUY_GOODS = "CustomerBuyGoodsOnline", "Till / Buy Goods (CustomerBuyGoodsOnline)"


class SystemSetting(models.Model):
    """
    Singleton configuration model (`pk=1`) governing organization identity, branding,
    financial metadata, loans/meetings toggles, email/SMS gateways, security, documents,
    and maintenance mode across the entire G-10 platform.
    """

    # --- Tab 1: General / Organization ---
    group_name = models.CharField(
        max_length=150,
        default="G-10 Self Help Group",
        validators=[validate_no_script_injection],
    )
    short_name = models.CharField(
        max_length=40,
        default="G-10",
        validators=[validate_no_script_injection],
    )
    tagline = models.CharField(
        max_length=200,
        default="Unity, Discipline & Shared Prosperity",
        blank=True,
        validators=[validate_no_script_injection],
    )
    registration_number = models.CharField(max_length=100, blank=True, default="")
    date_of_formation = models.DateField(default=date(2019, 4, 28))
    postal_address = models.CharField(
        max_length=160,
        default="P.O. Box 2250-30200, Kitale",
        help_text="Single authoritative postal address (resolves the 2250-30200 vs 4413-30200 mismatch).",
    )
    town_locality = models.CharField(max_length=100, default="Kitale")
    country = models.CharField(max_length=100, default="Kenya")
    org_phone = models.CharField(max_length=30, blank=True, default="")
    org_email = models.EmailField(blank=True, default="")
    website = models.URLField(blank=True, default="")
    max_members = models.PositiveSmallIntegerField(
        default=10,
        validators=[MinValueValidator(2), MaxValueValidator(500)],
    )

    # --- Tab 2: Branding ---
    logo = models.ImageField(
        upload_to=_logo_upload,
        blank=True,
        null=True,
        validators=[validate_safe_image_upload],
    )
    favicon = models.ImageField(
        upload_to=_favicon_upload,
        blank=True,
        null=True,
        validators=[validate_safe_image_upload],
    )
    login_background = models.ImageField(
        upload_to=_login_bg_upload,
        blank=True,
        null=True,
        validators=[validate_safe_image_upload],
    )
    pdf_letterhead = models.ImageField(
        upload_to=_letterhead_upload,
        blank=True,
        null=True,
        validators=[validate_safe_image_upload],
    )
    chairperson_signature = models.ImageField(
        upload_to=_chair_sig_upload,
        blank=True,
        null=True,
        validators=[validate_safe_image_upload],
    )
    secretary_signature = models.ImageField(
        upload_to=_sec_sig_upload,
        blank=True,
        null=True,
        validators=[validate_safe_image_upload],
    )
    primary_color = models.CharField(
        max_length=7,
        default="#0B1F4D",
        validators=[HEX_COLOR_VALIDATOR],
    )
    secondary_color = models.CharField(
        max_length=7,
        default="#2563EB",
        validators=[HEX_COLOR_VALIDATOR],
    )
    default_theme = models.CharField(
        max_length=10,
        choices=ThemeModeChoice.choices,
        default=ThemeModeChoice.AUTO,
    )
    sidebar_style = models.CharField(
        max_length=10,
        choices=SidebarStyleChoice.choices,
        default=SidebarStyleChoice.NAVY,
    )

    # --- Tab 3: Financial ---
    currency_code = models.CharField(max_length=10, default="KES")
    currency_symbol = models.CharField(max_length=10, default="Ksh")
    number_format = models.CharField(max_length=30, default="#,##0.00")
    date_format = models.CharField(max_length=30, default="d M Y")
    financial_year_start_month = models.PositiveSmallIntegerField(
        default=1,
        validators=[MinValueValidator(1), MaxValueValidator(12)],
    )
    main_bank_name = models.CharField(max_length=120, default="I&M Bank")
    main_bank_branch = models.CharField(max_length=120, default="Kitale")
    main_bank_account_name = models.CharField(max_length=160, default="G-10 Self Help Group")
    main_bank_account_number = EncryptedTextField(blank=True, default="")
    project_bank_name = models.CharField(max_length=120, default="I&M Bank")
    project_bank_branch = models.CharField(max_length=120, default="Kitale")
    project_bank_account_name = models.CharField(
        max_length=160, default="G-10 Self Help Group Project Account"
    )
    project_bank_account_number = EncryptedTextField(blank=True, default="")
    mpesa_paybill = models.CharField(max_length=30, blank=True, default="")
    mpesa_account_ref = models.CharField(max_length=60, blank=True, default="")
    mpesa_till_number = models.CharField(max_length=30, blank=True, default="")

    # --- Tab 5: Loans ---
    unsecured_50pct_interpretation = models.CharField(
        max_length=30,
        choices=Loan50PctModeChoice.choices,
        default=Loan50PctModeChoice.SHARES_PLUS_50_PCT,
    )
    require_unanimous_member_voting = models.BooleanField(default=True)
    exclude_borrower_on_unsecured_vote = models.BooleanField(default=True)
    allowed_collateral_types = models.CharField(
        max_length=255,
        default="Vehicle Logbook, Land Title Deed",
    )
    long_term_max_months = models.PositiveSmallIntegerField(
        default=36,
        validators=[MinValueValidator(1), MaxValueValidator(120)],
    )
    top_up_allowed = models.BooleanField(default=True)
    top_up_max_total_months = models.PositiveSmallIntegerField(
        default=36,
        validators=[MinValueValidator(1), MaxValueValidator(120)],
    )

    # --- Tab 6: Meetings ---
    regular_meeting_day = models.CharField(
        max_length=100, default="First Sunday of every month"
    )
    default_meeting_time = models.TimeField(default=time(14, 0))
    default_meeting_venue = models.CharField(max_length=160, default="Kitale")
    agm_deadline_week = models.CharField(max_length=100, default="4th week of November")
    agm_notice_days = models.PositiveSmallIntegerField(
        default=30,
        validators=[MinValueValidator(7), MaxValueValidator(120)],
    )
    reminder_days_before_contribution = models.PositiveSmallIntegerField(
        default=5, validators=[MinValueValidator(1), MaxValueValidator(30)]
    )
    reminder_days_before_installment = models.PositiveSmallIntegerField(
        default=5, validators=[MinValueValidator(1), MaxValueValidator(30)]
    )
    reminder_days_before_meeting = models.PositiveSmallIntegerField(
        default=7, validators=[MinValueValidator(1), MaxValueValidator(30)]
    )

    # --- Tab 7: Notifications (Email SMTP & SMS Gateway) ---
    smtp_host = models.CharField(max_length=200, blank=True, default="")
    smtp_port = models.PositiveIntegerField(
        default=587, validators=[MinValueValidator(1), MaxValueValidator(65535)]
    )
    smtp_username = models.CharField(max_length=200, blank=True, default="")
    smtp_password = EncryptedTextField(blank=True, default="")
    smtp_use_tls = models.BooleanField(default=True)
    smtp_from_name = models.CharField(max_length=120, default="G-10 Self Help Group")
    smtp_from_email = models.EmailField(default="noreply@g10-kitale.or.ke")

    sms_enabled = models.BooleanField(default=True)
    sms_provider = models.CharField(
        max_length=30,
        choices=SMSProviderChoice.choices,
        default=SMSProviderChoice.CONSOLE,
    )
    sms_username = models.CharField(max_length=120, blank=True, default="sandbox")
    sms_api_key = EncryptedTextField(blank=True, default="")
    sms_sender_id = models.CharField(max_length=20, blank=True, default="G10KITALE")

    notify_on_registration = models.BooleanField(default=True)
    notify_on_account_approval = models.BooleanField(default=True)
    notify_on_contribution = models.BooleanField(default=True)
    notify_on_loan_vote = models.BooleanField(default=True)
    notify_on_meeting_notice = models.BooleanField(default=True)
    notify_on_arrears = models.BooleanField(default=True)

    # --- Tab 8: Security ---
    public_registration_enabled = models.BooleanField(default=True)
    require_admin_approval = models.BooleanField(
        default=True,
        help_text="Constitutional security invariant: System Admin approval is always required before login.",
    )
    password_min_length = models.PositiveSmallIntegerField(
        default=8, validators=[MinValueValidator(6), MaxValueValidator(64)]
    )
    password_require_uppercase = models.BooleanField(default=True)
    password_require_digit = models.BooleanField(default=True)
    password_require_special = models.BooleanField(default=False)
    session_timeout_minutes = models.PositiveSmallIntegerField(
        default=30, validators=[MinValueValidator(5), MaxValueValidator(480)]
    )
    login_max_attempts = models.PositiveSmallIntegerField(
        default=5, validators=[MinValueValidator(2), MaxValueValidator(20)]
    )
    login_lockout_minutes = models.PositiveSmallIntegerField(
        default=15, validators=[MinValueValidator(1), MaxValueValidator(180)]
    )
    two_factor_placeholder_enabled = models.BooleanField(default=False)
    allowed_email_domains = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text="Optional comma-separated email domains allowed to self-register (leave blank for any).",
    )
    ip_logging_enabled = models.BooleanField(default=True)
    allow_audit_log_deletion = models.BooleanField(
        default=True,
        help_text="Allow System Admin to hard-delete audit log entries (requires password re-entry & reason, logged permanently in Deletion History).",
    )
    allow_approval_log_deletion = models.BooleanField(
        default=True,
        verbose_name="Allow deletion of approval and status logs",
        help_text="Allow System Admin to delete Account Approval & Status Audit Trail entries (requires password re-entry & reason, logged permanently in Deletion History).",
    )
    password_reset_link_expiry_hours = models.PositiveSmallIntegerField(
        default=24,
        validators=[MinValueValidator(1), MaxValueValidator(168)],
        help_text="Expiry window in hours for System Admin-sent single-use password reset links (default 24 hours).",
    )

    # --- Tab 13: M-Pesa (Safaricom Daraja STK Push & C2B) ---
    mpesa_enabled = models.BooleanField(
        default=True,
        help_text="Enable Member 'Pay with M-Pesa' STK Push and automated C2B Paybill recording.",
    )
    mpesa_environment = models.CharField(
        max_length=15,
        choices=MpesaEnvironmentChoice.choices,
        default=MpesaEnvironmentChoice.SANDBOX,
    )
    mpesa_consumer_key = models.CharField(max_length=255, blank=True, default="")
    mpesa_consumer_secret = EncryptedTextField(blank=True, default="")
    mpesa_business_shortcode = models.CharField(
        max_length=20,
        blank=True,
        default="174379",
        help_text="Safaricom Paybill or Till Shortcode (Sandbox default: 174379).",
    )
    mpesa_transaction_type = models.CharField(
        max_length=30,
        choices=MpesaTransactionTypeChoice.choices,
        default=MpesaTransactionTypeChoice.PAYBILL,
    )
    mpesa_passkey = EncryptedTextField(blank=True, default="")
    mpesa_callback_base_url = models.URLField(
        blank=True,
        default="",
        help_text="Public HTTPS base URL of this portal (e.g. https://g10.example.co.ke) used for Daraja callbacks.",
    )
    mpesa_callback_secret = EncryptedTextField(
        blank=True,
        default="",
        help_text="Secret URL token authenticating Daraja STK & C2B callbacks (auto-generated if left blank).",
    )
    mpesa_allowed_ips = models.TextField(
        blank=True,
        default="",
        help_text="Optional comma-separated Safaricom callback IP allow-list (leave blank to allow any IP with valid secret token).",
    )
    mpesa_cooldown_seconds = models.PositiveSmallIntegerField(
        default=60,
        validators=[MinValueValidator(10), MaxValueValidator(600)],
        help_text="Minimum cooldown between M-Pesa STK Push requests per member.",
    )
    mpesa_pending_timeout_minutes = models.PositiveSmallIntegerField(
        default=15,
        validators=[MinValueValidator(2), MaxValueValidator(120)],
        help_text="Minutes before an unanswered PENDING STK Push is marked TIMEOUT by the fallback check.",
    )

    # --- Tab 9: Documents & Printing ---
    receipt_prefix = models.CharField(max_length=20, default="G10-RCT")
    receipt_number_format = models.CharField(max_length=60, default="{prefix}-{year}-{seq:04d}")
    next_receipt_number = models.PositiveIntegerField(default=1, validators=[MinValueValidator(1)])
    loan_number_format = models.CharField(max_length=60, default="G10-LN-{year}-{seq:04d}")
    member_number_format = models.CharField(max_length=60, default="G10-{seq:03d}")
    certificate_body_text = models.TextField(
        default=(
            "is a duly registered member in good standing of {group_name}, subject to the "
            "Constitution and Rules of the Group."
        )
    )
    report_footer_text = models.CharField(
        max_length=255,
        default="Official Computer-Generated Record — G-10 Self Help Group, Kitale, Kenya",
    )
    default_paper_size = models.CharField(
        max_length=10,
        choices=PaperSizeChoice.choices,
        default=PaperSizeChoice.A4,
    )

    # --- Tab 11: Data & Maintenance ---
    maintenance_mode = models.BooleanField(default=False)
    maintenance_message = models.TextField(
        default="The G-10 Self Help Group portal is undergoing scheduled maintenance. Please check back shortly."
    )
    last_backup_at = models.DateTimeField(null=True, blank=True)

    # --- Data Migration Mode (Existing Records Cut-Over Control) ---
    data_migration_mode = models.BooleanField(
        default=False,
        help_text=(
            "When enabled, suppresses all SMS, email, in-app notifications, automated penalties/fines, "
            "scheduled reminders, and M-Pesa calls while historical records are imported and reconciled."
        ),
    )
    migration_go_live_date = models.DateField(
        null=True,
        blank=True,
        help_text=(
            "Cut-over / Go-Live date separating imported/opening historical records from live operations. "
            "After finalization, records dated on or before this date are read-only except by reversal entries."
        ),
    )
    migration_finalized_lock = models.BooleanField(
        default=False,
        help_text="Automatically enabled once Reconciliation passes and migration is finalized.",
    )
    migration_finalized_at = models.DateTimeField(null=True, blank=True)
    migration_finalized_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="finalized_data_migrations",
    )

    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="updated_system_settings",
    )

    IMAGE_RESIZE_SPECS: dict[str, tuple[int, int, str]] = {
        "logo": (512, 512, "PNG"),
        "favicon": (64, 64, "PNG"),
        "login_background": (1920, 1080, "JPEG"),
        "pdf_letterhead": (1200, 300, "PNG"),
        "chairperson_signature": (400, 160, "PNG"),
        "secretary_signature": (400, 160, "PNG"),
    }

    class Meta:
        verbose_name = "System Settings"
        verbose_name_plural = "System Settings"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._initial_images = {
            fname: self.__dict__.get(fname) or "" for fname in self.IMAGE_RESIZE_SPECS
        }

    def _resize_uploaded_image(self, field_name: str, max_w: int, max_h: int, fmt: str) -> None:
        field_file = getattr(self, field_name, None)
        if not field_file:
            return
        current_name = field_file.name or ""
        if current_name == self._initial_images.get(field_name, ""):
            return
        try:
            from PIL import Image, ImageOps

            field_file.open("rb")
            with Image.open(field_file) as img:
                img = ImageOps.exif_transpose(img)
                if fmt == "JPEG":
                    if img.mode != "RGB":
                        img = img.convert("RGB")
                else:
                    if img.mode not in ("RGB", "RGBA"):
                        img = img.convert("RGBA")
                img.thumbnail((max_w, max_h), Image.Resampling.LANCZOS)
                buf = BytesIO()
                save_kwargs = {"optimize": True}
                if fmt == "JPEG":
                    save_kwargs["quality"] = 85
                img.save(buf, format=fmt, **save_kwargs)
                ext = ".jpg" if fmt == "JPEG" else ".png"
                new_name = f"{uuid.uuid4().hex[:16]}{ext}"
                field_file.save(new_name, ContentFile(buf.getvalue()), save=False)
        except Exception:
            pass

    def clean(self):
        super().clean()
        # Require admin approval is strictly always enabled
        self.require_admin_approval = True

    def save(self, *args, **kwargs):
        # Enforce strict singleton (pk=1) and always-on admin approval invariant
        self.pk = 1
        self.require_admin_approval = True
        if not self.mpesa_callback_secret:
            self.mpesa_callback_secret = secrets.token_urlsafe(24)
        for field_name, (mw, mh, fmt) in self.IMAGE_RESIZE_SPECS.items():
            self._resize_uploaded_image(field_name, mw, mh, fmt)
        super().save(*args, **kwargs)
        self._initial_images = {
            fname: (getattr(self, fname).name if getattr(self, fname) else "")
            for fname in self.IMAGE_RESIZE_SPECS
        }
        from core.cache_utils import invalidate_system_settings_cache

        invalidate_system_settings_cache()

    def delete(self, *args, **kwargs):
        raise ValidationError("The singleton SystemSetting record cannot be deleted.")

    @classmethod
    def get_solo(cls) -> "SystemSetting":
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    @property
    def location_display(self) -> str:
        parts = [p for p in (self.town_locality, self.country) if p]
        return ", ".join(parts) if parts else "Kitale, Kenya"

    @property
    def formation_date_display(self) -> str:
        if self.date_of_formation:
            return self.date_of_formation.strftime("%d %B %Y").lstrip("0")
        return "28 April 2019"

    @property
    def main_bank_display(self) -> str:
        parts = [p for p in (self.main_bank_name, self.main_bank_branch) if p]
        return ", ".join(parts) if parts else "I&M Bank, Kitale"

    @property
    def masked_main_bank_account(self) -> str:
        return mask_identifier(self.main_bank_account_number, visible_tail=4)

    @property
    def masked_project_bank_account(self) -> str:
        return mask_identifier(self.project_bank_account_number, visible_tail=4)

    @property
    def masked_smtp_password(self) -> str:
        return "••••••••" if self.smtp_password else "Not configured"

    @property
    def masked_sms_api_key(self) -> str:
        return mask_identifier(self.sms_api_key, visible_tail=4) if self.sms_api_key else "Not configured"

    @property
    def masked_mpesa_consumer_secret(self) -> str:
        return "••••••••" if self.mpesa_consumer_secret else "Not configured"

    @property
    def masked_mpesa_passkey(self) -> str:
        return "••••••••" if self.mpesa_passkey else "Not configured"

    @property
    def masked_mpesa_callback_secret(self) -> str:
        return (
            mask_identifier(self.mpesa_callback_secret, visible_tail=6)
            if self.mpesa_callback_secret
            else "Auto-generated on save"
        )

    @property
    def is_mpesa_sandbox(self) -> bool:
        return self.mpesa_environment != MpesaEnvironmentChoice.PRODUCTION

    def __str__(self) -> str:
        return f"System Settings ({self.group_name})"


class NotificationTemplate(models.Model):
    """Editable email/SMS notification templates supporting placeholders ({member_name}, {amount}, {due_date})."""

    event_key = models.CharField(max_length=60, unique=True, db_index=True)
    label = models.CharField(max_length=120)
    subject_template = models.CharField(max_length=200)
    body_template = models.TextField()
    sms_template = models.CharField(max_length=320, blank=True, default="")
    available_placeholders = models.CharField(
        max_length=255,
        default="{member_name}, {group_name}, {amount}, {due_date}",
    )
    is_active = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["label"]
        verbose_name = "Notification Template"
        verbose_name_plural = "Notification Templates"

    def __str__(self) -> str:
        return f"{self.label} ({self.event_key})"


class ModuleKey(models.TextChoices):
    MEMBERS = "members", "Members & Profiles"
    NEXT_OF_KIN = "next_of_kin", "Confidential Next of Kin"
    CONTRIBUTIONS = "contributions", "Shares & Contributions (Money)"
    LOANS = "loans", "Loans & Collateral"
    WELFARE = "welfare", "Welfare & Claims"
    INVESTMENTS = "investments", "Investments & Projects"
    MEETINGS = "meetings", "Meetings & Roll Call"
    FINANCE = "finance", "Fines, Banking & Dividends"
    GOVERNANCE = "governance", "Governance, Audits & Exits"
    REPORTS = "reports", "Reports & Exports"
    SETTINGS = "settings", "System Settings & User Approvals"


class RoleModulePermission(models.Model):
    """Editable role-by-module permission matrix backed by Django auth Groups & Permissions."""

    role = models.CharField(max_length=20, db_index=True)
    module_key = models.CharField(max_length=30, choices=ModuleKey.choices, db_index=True)
    can_view = models.BooleanField(default=False)
    can_add = models.BooleanField(default=False)
    can_edit = models.BooleanField(default=False)
    can_approve = models.BooleanField(default=False)
    can_delete = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [("role", "module_key")]
        ordering = ["role", "module_key"]
        verbose_name = "Role Module Permission"
        verbose_name_plural = "Role Module Permissions"

    def __str__(self) -> str:
        return f"{self.role} — {self.get_module_key_display()}"


class SystemSettingChangeLog(models.Model):
    """Filterable audit log of every System Settings modification (secrets strictly redacted)."""

    tab = models.CharField(max_length=40, db_index=True)
    field_name = models.CharField(max_length=80, db_index=True)
    field_label = models.CharField(max_length=140)
    old_value = models.TextField(blank=True)
    new_value = models.TextField(blank=True)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="system_setting_changes",
    )
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    note = models.CharField(max_length=255, blank=True)
    changed_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-changed_at", "-id"]
        indexes = [
            models.Index(fields=["tab", "-changed_at"]),
        ]
        verbose_name = "System Setting Change Log"
        verbose_name_plural = "System Setting Change Logs"

    def __str__(self) -> str:
        return f"[{self.tab}] {self.field_label} ({self.changed_at:%Y-%m-%d %H:%M})"

