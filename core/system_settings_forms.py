"""Validated ModelForms for each tab of the G-10 System Settings module."""

from django import forms
from django.core.exceptions import ValidationError

from core.system_settings_models import NotificationTemplate, SystemSetting


def _apply_bootstrap_classes(form: forms.BaseForm) -> None:
    for field in form.fields.values():
        w = field.widget
        if isinstance(w, forms.CheckboxInput):
            w.attrs.setdefault("class", "form-check-input")
        elif isinstance(w, forms.Select):
            w.attrs.setdefault("class", "form-select form-select-sm")
        elif isinstance(w, forms.FileInput):
            w.attrs.setdefault("class", "form-control form-control-sm")
        else:
            w.attrs.setdefault("class", "form-control form-control-sm")


class _SecretPreservingModelForm(forms.ModelForm):
    """Base settings form that masks secret inputs and preserves existing encrypted values when left blank."""

    SECRET_FIELDS: tuple[str, ...] = ()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _apply_bootstrap_classes(self)
        # Snapshot existing secrets BEFORE `is_valid()` / `_post_clean()` mutates `self.instance`
        self._existing_secrets = {
            fname: getattr(self.instance, fname, "")
            for fname in self.SECRET_FIELDS
            if fname in self.fields and self.instance is not None
        }
        for fname in self.SECRET_FIELDS:
            if fname in self.fields:
                self.fields[fname].required = False
                self.fields[fname].widget = forms.PasswordInput(
                    render_value=False,
                    attrs={
                        "class": "form-control form-control-sm",
                        "autocomplete": "new-password",
                        "placeholder": "Leave blank to keep existing saved value",
                    },
                )

    def save(self, commit=True):
        instance = super().save(commit=False)
        for fname, old_val in self._existing_secrets.items():
            submitted = (self.cleaned_data.get(fname) or "").strip()
            if not submitted:
                setattr(instance, fname, old_val)
        if commit:
            instance.save()
        return instance


class GeneralSettingsForm(_SecretPreservingModelForm):
    class Meta:
        model = SystemSetting
        fields = [
            "group_name",
            "short_name",
            "tagline",
            "registration_number",
            "date_of_formation",
            "postal_address",
            "town_locality",
            "country",
            "org_phone",
            "org_email",
            "website",
            "max_members",
        ]
        widgets = {
            "date_of_formation": forms.DateInput(attrs={"type": "date"}),
        }

    def clean_group_name(self):
        val = (self.cleaned_data.get("group_name") or "").strip()
        if len(val) < 2:
            raise ValidationError("Organization name must be at least 2 characters.")
        return val


class BrandingSettingsForm(_SecretPreservingModelForm):
    MAX_SMALL_BYTES = 2 * 1024 * 1024  # 2 MB for logo/favicon/signatures
    MAX_LARGE_BYTES = 4 * 1024 * 1024  # 4 MB for login background / letterhead

    class Meta:
        model = SystemSetting
        fields = [
            "logo",
            "favicon",
            "login_background",
            "pdf_letterhead",
            "chairperson_signature",
            "secretary_signature",
            "primary_color",
            "secondary_color",
            "default_theme",
            "sidebar_style",
        ]
        widgets = {
            "primary_color": forms.TextInput(attrs={"type": "color", "style": "height: 36px;"}),
            "secondary_color": forms.TextInput(attrs={"type": "color", "style": "height: 36px;"}),
        }

    def _check_img_size(self, field_name: str, limit: int):
        f = self.cleaned_data.get(field_name)
        if f and getattr(f, "size", 0) > limit:
            mb = limit // (1024 * 1024)
            raise ValidationError(f"Uploaded file is too large (maximum {mb} MB).")
        return f

    def clean_logo(self):
        return self._check_img_size("logo", self.MAX_SMALL_BYTES)

    def clean_favicon(self):
        return self._check_img_size("favicon", 1 * 1024 * 1024)

    def clean_chairperson_signature(self):
        return self._check_img_size("chairperson_signature", self.MAX_SMALL_BYTES)

    def clean_secretary_signature(self):
        return self._check_img_size("secretary_signature", self.MAX_SMALL_BYTES)

    def clean_login_background(self):
        return self._check_img_size("login_background", self.MAX_LARGE_BYTES)

    def clean_pdf_letterhead(self):
        return self._check_img_size("pdf_letterhead", self.MAX_LARGE_BYTES)


class FinancialSettingsForm(_SecretPreservingModelForm):
    SECRET_FIELDS = ("main_bank_account_number", "project_bank_account_number")

    class Meta:
        model = SystemSetting
        fields = [
            "currency_code",
            "currency_symbol",
            "number_format",
            "date_format",
            "financial_year_start_month",
            "main_bank_name",
            "main_bank_branch",
            "main_bank_account_name",
            "main_bank_account_number",
            "project_bank_name",
            "project_bank_branch",
            "project_bank_account_name",
            "project_bank_account_number",
            "mpesa_paybill",
            "mpesa_account_ref",
            "mpesa_till_number",
        ]


class LoanSettingsForm(_SecretPreservingModelForm):
    class Meta:
        model = SystemSetting
        fields = [
            "unsecured_50pct_interpretation",
            "require_unanimous_member_voting",
            "exclude_borrower_on_unsecured_vote",
            "allowed_collateral_types",
            "long_term_max_months",
            "top_up_allowed",
            "top_up_max_total_months",
        ]


class MeetingSettingsForm(_SecretPreservingModelForm):
    class Meta:
        model = SystemSetting
        fields = [
            "regular_meeting_day",
            "default_meeting_time",
            "default_meeting_venue",
            "agm_deadline_week",
            "agm_notice_days",
            "reminder_days_before_contribution",
            "reminder_days_before_installment",
            "reminder_days_before_meeting",
        ]
        widgets = {
            "default_meeting_time": forms.TimeInput(attrs={"type": "time"}),
        }


class NotificationSettingsForm(_SecretPreservingModelForm):
    SECRET_FIELDS = ("smtp_password", "sms_api_key")

    class Meta:
        model = SystemSetting
        fields = [
            "smtp_host",
            "smtp_port",
            "smtp_username",
            "smtp_password",
            "smtp_use_tls",
            "smtp_from_name",
            "smtp_from_email",
            "sms_enabled",
            "sms_provider",
            "sms_username",
            "sms_api_key",
            "sms_sender_id",
            "notify_on_registration",
            "notify_on_account_approval",
            "notify_on_contribution",
            "notify_on_loan_vote",
            "notify_on_meeting_notice",
            "notify_on_arrears",
        ]


class SecuritySettingsForm(_SecretPreservingModelForm):
    class Meta:
        model = SystemSetting
        fields = [
            "public_registration_enabled",
            "require_admin_approval",
            "password_min_length",
            "password_require_uppercase",
            "password_require_digit",
            "password_require_special",
            "password_reset_link_expiry_hours",
            "session_timeout_minutes",
            "login_max_attempts",
            "login_lockout_minutes",
            "two_factor_placeholder_enabled",
            "allowed_email_domains",
            "ip_logging_enabled",
            "allow_audit_log_deletion",
            "allow_approval_log_deletion",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["require_admin_approval"].initial = True
        self.fields["require_admin_approval"].disabled = True

    def clean_require_admin_approval(self):
        return True


class MpesaSettingsForm(_SecretPreservingModelForm):
    SECRET_FIELDS = ("mpesa_consumer_secret", "mpesa_passkey", "mpesa_callback_secret")

    class Meta:
        model = SystemSetting
        fields = [
            "mpesa_enabled",
            "mpesa_environment",
            "mpesa_consumer_key",
            "mpesa_consumer_secret",
            "mpesa_business_shortcode",
            "mpesa_transaction_type",
            "mpesa_passkey",
            "mpesa_callback_base_url",
            "mpesa_callback_secret",
            "mpesa_allowed_ips",
            "mpesa_cooldown_seconds",
            "mpesa_pending_timeout_minutes",
        ]
        widgets = {
            "mpesa_allowed_ips": forms.Textarea(
                attrs={
                    "rows": 2,
                    "placeholder": "Optional comma-separated Safaricom IPs, e.g. 196.201.214.200, 196.201.214.206",
                }
            ),
        }

    def clean_mpesa_callback_base_url(self):
        url = (self.cleaned_data.get("mpesa_callback_base_url") or "").strip().rstrip("/")
        env = self.cleaned_data.get("mpesa_environment")
        if url and env == "production" and not url.lower().startswith("https://"):
            raise ValidationError("Production Daraja callbacks strictly require an HTTPS base URL.")
        return url


class DocumentSettingsForm(_SecretPreservingModelForm):
    class Meta:
        model = SystemSetting
        fields = [
            "receipt_prefix",
            "receipt_number_format",
            "next_receipt_number",
            "loan_number_format",
            "member_number_format",
            "certificate_body_text",
            "report_footer_text",
            "default_paper_size",
        ]
        widgets = {
            "certificate_body_text": forms.Textarea(attrs={"rows": 3}),
        }


class MaintenanceSettingsForm(_SecretPreservingModelForm):
    class Meta:
        model = SystemSetting
        fields = [
            "data_migration_mode",
            "migration_go_live_date",
            "maintenance_mode",
            "maintenance_message",
        ]
        widgets = {
            "migration_go_live_date": forms.DateInput(attrs={"type": "date"}),
            "maintenance_message": forms.Textarea(attrs={"rows": 3}),
        }

    def clean(self):
        cleaned = super().clean()
        was_enabled = bool(getattr(self.instance, "data_migration_mode", False))
        wants_enabled = bool(cleaned.get("data_migration_mode", False))
        go_live = cleaned.get("migration_go_live_date")
        if wants_enabled and not go_live:
            self.add_error(
                "migration_go_live_date",
                "Specify a Go-Live (cut-over) date when turning Data Migration Mode on.",
            )
        if was_enabled and not wants_enabled:
            # Disabling Data Migration Mode requires a passing Reconciliation via the Migration module
            from data_migration.reconciliation import can_exit_migration_mode

            ok, reason = can_exit_migration_mode()
            if not ok:
                raise ValidationError(reason)
        return cleaned


class NotificationTemplateForm(forms.ModelForm):
    class Meta:
        model = NotificationTemplate
        fields = ["subject_template", "body_template", "sms_template", "is_active"]
        widgets = {
            "body_template": forms.Textarea(attrs={"rows": 3}),
            "sms_template": forms.TextInput(),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _apply_bootstrap_classes(self)

