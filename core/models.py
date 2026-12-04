"""Versioned constitutional rule storage and immutable amendment history."""

from datetime import date
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils import timezone


class SettingCategory(models.TextChoices):
    """Logical sections of the G-10 Self Help Group Constitution."""

    SHARES = "SHARES", "Shares & Contributions"
    LOANS = "LOANS", "Loans, Rates & Caps"
    WELFARE = "WELFARE", "Welfare & Payouts"
    INVESTMENTS = "INVESTMENTS", "Investments & Projects"
    FINES = "FINES", "Fines & Penalties"
    MEMBERSHIP = "MEMBERSHIP", "Membership, Notices & Refunds"
    MEETINGS = "MEETINGS", "Meetings & AGM"
    GOVERNANCE = "GOVERNANCE", "Governance & Banking"


class SettingValueType(models.TextChoices):
    """Typed parser rules ensuring monetary and numeric precision."""

    DECIMAL_AMOUNT = "DECIMAL_AMOUNT", "Currency Amount (KES)"
    DECIMAL_RATE = "DECIMAL_RATE", "Percentage / Rate (%)"
    INTEGER = "INTEGER", "Whole Number"
    TEXT = "TEXT", "Rule / Schedule Text"


class ChangeType(models.TextChoices):
    """Distinguishes original 28 Apr 2019 adoption from subsequent amendments."""

    INITIAL_ADOPTION = "INITIAL_ADOPTION", "Initial Constitutional Adoption"
    AMENDMENT = "AMENDMENT", "Constitutional Amendment (2/3 Vote)"


def parse_and_validate_setting_value(value_type: str, raw_value: str) -> str:
    """
    Validate `raw_value` against `value_type` and return its canonical string form.

    Monetary amounts and rates are always parsed via `Decimal` (never float).
    """
    cleaned = str(raw_value).strip() if raw_value is not None else ""
    if not cleaned:
        raise ValidationError("Setting value cannot be empty.")

    if value_type == SettingValueType.DECIMAL_AMOUNT:
        try:
            dec = Decimal(cleaned.replace(",", ""))
        except (InvalidOperation, ValueError) as exc:
            raise ValidationError("Enter a valid decimal currency amount (e.g. 15000.00).") from exc
        if dec < Decimal("0.00"):
            raise ValidationError("Currency amount cannot be negative.")
        return f"{dec.quantize(Decimal('0.01'))}"

    if value_type == SettingValueType.DECIMAL_RATE:
        try:
            dec = Decimal(cleaned.replace("%", "").strip())
        except (InvalidOperation, ValueError) as exc:
            raise ValidationError("Enter a valid percentage rate (e.g. 5.00 or 0.50).") from exc
        if dec < Decimal("0.00") or dec > Decimal("100.00"):
            raise ValidationError("Percentage rate must be between 0.00 and 100.00.")
        return f"{dec.quantize(Decimal('0.01'))}"

    if value_type == SettingValueType.INTEGER:
        try:
            num = int(cleaned)
        except (TypeError, ValueError) as exc:
            raise ValidationError("Enter a valid whole number.") from exc
        if num < 0:
            raise ValidationError("Whole number value cannot be negative.")
        return str(num)

    if value_type == SettingValueType.TEXT:
        return cleaned

    raise ValidationError(f"Unsupported value_type '{value_type}'.")


def check_two_thirds_majority(votes_in_favor: int, total_eligible_members: int) -> bool:
    """
    Exact integer check for the constitutional 2/3 majority rule:
    `votes_in_favor / total_eligible_members >= 2 / 3` <=> `votes_in_favor * 3 >= total_eligible_members * 2`.
    """
    if total_eligible_members <= 0 or votes_in_favor < 0:
        return False
    return (votes_in_favor * 3) >= (total_eligible_members * 2)


def minimum_two_thirds_votes(total_eligible_members: int) -> int:
    """Return the minimum whole votes required to satisfy a 2/3 majority."""
    if total_eligible_members <= 0:
        return 0
    return (total_eligible_members * 2 + 2) // 3


class ConstitutionSetting(models.Model):
    """
    Single source of truth for every editable, versioned constitutional rule.

    All domain modules read monetary amounts, rates, limits, deadlines, and
    fines from this model via `core.services` rather than hard-coding values.
    """

    key = models.CharField(
        max_length=80,
        unique=True,
        db_index=True,
        help_text="Canonical code referenced by application modules.",
    )
    label = models.CharField(max_length=150)
    category = models.CharField(
        max_length=20,
        choices=SettingCategory.choices,
        db_index=True,
    )
    value_type = models.CharField(
        max_length=20,
        choices=SettingValueType.choices,
    )
    raw_value = models.CharField(
        max_length=255,
        help_text="Current active value stored in canonical string form.",
    )
    unit = models.CharField(max_length=40, blank=True)
    clause_reference = models.CharField(max_length=100, blank=True)
    description = models.TextField(blank=True)

    # Version & amendment metadata
    version = models.PositiveIntegerField(default=1)
    effective_date = models.DateField(default=timezone.localdate)

    @property
    def effective_from(self) -> date:
        """Canonical alias for `effective_date` used by historical/legacy rule resolution."""
        return self.effective_date

    @effective_from.setter
    def effective_from(self, value: date) -> None:
        self.effective_date = value
    last_amended_at = models.DateTimeField(null=True, blank=True)
    last_amended_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="amended_constitution_settings",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["category", "label"]
        verbose_name = "Constitution Setting"
        verbose_name_plural = "Constitution Settings"

    def clean(self):
        super().clean()
        self.key = (self.key or "").strip().upper()
        self.raw_value = parse_and_validate_setting_value(self.value_type, self.raw_value)

    def save(self, *args, **kwargs):
        self.key = (self.key or "").strip().upper()
        self.raw_value = parse_and_validate_setting_value(self.value_type, self.raw_value)
        super().save(*args, **kwargs)

    @property
    def typed_value(self):
        """Return the strongly-typed Python representation (Decimal, int, or str)."""
        if self.value_type in {
            SettingValueType.DECIMAL_AMOUNT,
            SettingValueType.DECIMAL_RATE,
        }:
            return Decimal(self.raw_value)
        if self.value_type == SettingValueType.INTEGER:
            return int(self.raw_value)
        return self.raw_value

    @property
    def decimal_value(self) -> Decimal:
        """Return value as `Decimal` for monetary/rate settings."""
        if self.value_type not in {
            SettingValueType.DECIMAL_AMOUNT,
            SettingValueType.DECIMAL_RATE,
        }:
            raise TypeError(f"Setting '{self.key}' is of type {self.value_type}, not Decimal.")
        return Decimal(self.raw_value)

    @property
    def rate_fraction(self) -> Decimal:
        """Convert a percentage setting (e.g. 5.00%) into a Decimal multiplier (0.05)."""
        if self.value_type != SettingValueType.DECIMAL_RATE:
            raise TypeError(f"Setting '{self.key}' is not a DECIMAL_RATE setting.")
        return Decimal(self.raw_value) / Decimal("100")

    @property
    def formatted_value(self) -> str:
        """Human-friendly display value formatted with KES or unit labels."""
        if self.value_type == SettingValueType.DECIMAL_AMOUNT:
            return f"{settings.CURRENCY_SYMBOL} {Decimal(self.raw_value):,.2f}"
        if self.value_type == SettingValueType.DECIMAL_RATE:
            unit_suffix = f" {self.unit}" if self.unit and self.unit != "%" else "%"
            return f"{Decimal(self.raw_value):.2f}{unit_suffix}"
        if self.value_type == SettingValueType.INTEGER:
            return f"{int(self.raw_value):,} {self.unit}".strip()
        return self.raw_value

    def amend(
        self,
        *,
        new_value: str | Decimal | int,
        meeting_reference: str,
        amendment_date: date,
        approved_by,
        total_eligible_members: int,
        votes_in_favor: int,
        votes_against: int = 0,
        votes_abstained: int = 0,
        approver_names: str = "",
        registrar_approved: bool = False,
        registrar_reference: str = "",
        registrar_approval_date: date | None = None,
        reason: str = "",
    ) -> "ConstitutionSettingHistory":
        """
        Atomically enact a versioned constitutional amendment.

        Enforces:
        - Type-safe value validation (`Decimal` for amounts/rates)
        - Non-identical value change
        - Strict 2/3 majority vote (`votes_in_favor * 3 >= total_eligible_members * 2`)
        - Immutable `ConstitutionSettingHistory` audit trail entry
        """
        canonical_new = parse_and_validate_setting_value(self.value_type, str(new_value))
        if canonical_new == self.raw_value:
            raise ValidationError(
                {"new_value": "The new value is identical to the current constitutional value."}
            )
        if not (meeting_reference or "").strip():
            raise ValidationError(
                {"meeting_reference": "Meeting reference (e.g. AGM 2026) is required."}
            )
        if amendment_date is None:
            raise ValidationError({"amendment_date": "Amendment date is required."})

        with transaction.atomic():
            locked = ConstitutionSetting.objects.select_for_update().get(pk=self.pk)
            previous_value = locked.raw_value
            next_version = locked.version + 1

            history_entry = ConstitutionSettingHistory(
                setting=locked,
                version=next_version,
                change_type=ChangeType.AMENDMENT,
                previous_value=previous_value,
                new_value=canonical_new,
                meeting_reference=meeting_reference.strip(),
                amendment_date=amendment_date,
                approved_by=approved_by,
                approver_names=(approver_names or "").strip(),
                total_eligible_members=total_eligible_members,
                votes_in_favor=votes_in_favor,
                votes_against=votes_against,
                votes_abstained=votes_abstained,
                registrar_approved=registrar_approved,
                registrar_reference=(registrar_reference or "").strip(),
                registrar_approval_date=registrar_approval_date,
                reason=(reason or "").strip(),
            )
            history_entry.full_clean()
            history_entry.save()

            locked.raw_value = canonical_new
            locked.version = next_version
            locked.effective_date = amendment_date
            locked.last_amended_at = timezone.now()
            locked.last_amended_by = approved_by
            locked.save()

            # Refresh caller instance in place
            self.raw_value = locked.raw_value
            self.version = locked.version
            self.effective_date = locked.effective_date
            self.last_amended_at = locked.last_amended_at
            self.last_amended_by = locked.last_amended_by

            return history_entry

    def __str__(self) -> str:
        return f"{self.label} ({self.formatted_value} — v{self.version})"


class ConstitutionSettingHistory(models.Model):
    """
    Immutable audit log capturing every constitutional adoption and amendment.

    Records the previous & new value, general meeting reference, amendment date,
    exact vote tally verifying the 2/3 majority rule, approving officer, and
    Registrar of Societies approval status.
    """

    setting = models.ForeignKey(
        ConstitutionSetting,
        on_delete=models.PROTECT,
        related_name="history",
    )
    version = models.PositiveIntegerField()
    change_type = models.CharField(
        max_length=20,
        choices=ChangeType.choices,
        default=ChangeType.AMENDMENT,
    )
    previous_value = models.CharField(max_length=255, blank=True)
    new_value = models.CharField(max_length=255)
    meeting_reference = models.CharField(
        max_length=200,
        help_text="General meeting / AGM where this amendment was passed.",
    )
    amendment_date = models.DateField(
        help_text="Date of the meeting / constitutional amendment.",
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_constitution_changes",
        help_text="Officer recording/approving the passed resolution.",
    )
    approver_names = models.CharField(
        max_length=255,
        blank=True,
        help_text="Names/titles of signatories or resolution reference (e.g. Chair & Secretary).",
    )

    # 2/3 Supermajority Vote Record
    total_eligible_members = models.PositiveIntegerField(
        help_text="Total eligible voting members at the general meeting.",
    )
    votes_in_favor = models.PositiveIntegerField(
        help_text="Number of members voting in favor (must be >= 2/3 of eligible members).",
    )
    votes_against = models.PositiveIntegerField(default=0)
    votes_abstained = models.PositiveIntegerField(default=0)

    # Registrar of Societies approval metadata (per Amendments clause)
    registrar_approved = models.BooleanField(
        default=False,
        help_text="Indicates approval received from the Registrar of Societies.",
    )
    registrar_reference = models.CharField(
        max_length=100,
        blank=True,
        help_text="Registrar of Societies filing / approval reference number.",
    )
    registrar_approval_date = models.DateField(null=True, blank=True)

    reason = models.TextField(blank=True)
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-amendment_date", "-version", "-recorded_at"]
        unique_together = [("setting", "version")]
        verbose_name = "Constitution Amendment History"
        verbose_name_plural = "Constitution Amendment Histories"

    def clean(self):
        super().clean()
        if self.total_eligible_members <= 0:
            raise ValidationError(
                {"total_eligible_members": "Total eligible voting members must be at least 1."}
            )
        total_cast = self.votes_in_favor + self.votes_against + self.votes_abstained
        if total_cast > self.total_eligible_members:
            raise ValidationError(
                "Total votes cast (favor + against + abstained) cannot exceed total eligible members."
            )

        if self.change_type == ChangeType.AMENDMENT:
            if not check_two_thirds_majority(
                self.votes_in_favor, self.total_eligible_members
            ):
                min_needed = minimum_two_thirds_votes(self.total_eligible_members)
                raise ValidationError(
                    {
                        "votes_in_favor": (
                            f"Constitutional amendments require at least a 2/3 majority "
                            f"({min_needed} of {self.total_eligible_members} members). "
                            f"Received {self.votes_in_favor}."
                        )
                    }
                )

    @property
    def meets_two_thirds_rule(self) -> bool:
        return check_two_thirds_majority(self.votes_in_favor, self.total_eligible_members)

    @property
    def required_votes(self) -> int:
        return minimum_two_thirds_votes(self.total_eligible_members)

    @property
    def vote_percentage(self) -> Decimal:
        if not self.total_eligible_members:
            return Decimal("0.00")
        pct = (Decimal(self.votes_in_favor) * Decimal("100")) / Decimal(
            self.total_eligible_members
        )
        return pct.quantize(Decimal("0.01"))

    def format_raw_value(self, raw_val: str) -> str:
        """Format a historical raw string using the parent setting's type/unit."""
        if not raw_val:
            return "—"
        stype = self.setting.value_type
        if stype == SettingValueType.DECIMAL_AMOUNT:
            return f"{settings.CURRENCY_SYMBOL} {Decimal(raw_val):,.2f}"
        if stype == SettingValueType.DECIMAL_RATE:
            unit_suffix = (
                f" {self.setting.unit}"
                if self.setting.unit and self.setting.unit != "%"
                else "%"
            )
            return f"{Decimal(raw_val):.2f}{unit_suffix}"
        if stype == SettingValueType.INTEGER:
            return f"{int(raw_val):,} {self.setting.unit}".strip()
        return raw_val

    @property
    def formatted_previous_value(self) -> str:
        return self.format_raw_value(self.previous_value)

    @property
    def formatted_new_value(self) -> str:
        return self.format_raw_value(self.new_value)

    def __str__(self) -> str:
        return f"{self.setting.key} v{self.version} ({self.amendment_date})"


class NotificationCategory(models.TextChoices):
    """Categories for in-app and email group notifications."""

    LOAN_VOTE = "LOAN_VOTE", "Loan Vote Required"
    LOAN_STATUS = "LOAN_STATUS", "Loan Status Update"
    CONTRIBUTION = "CONTRIBUTION", "Contribution & Arrears"
    MEETING = "MEETING", "Meeting Notice"
    GOVERNANCE = "GOVERNANCE", "Governance & Amendments"
    GENERAL = "GENERAL", "General"


class Notification(models.Model):
    """In-app notification delivered to G-10 members and officers."""

    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="notifications",
    )
    category = models.CharField(
        max_length=20,
        choices=NotificationCategory.choices,
        default=NotificationCategory.GENERAL,
        db_index=True,
    )
    title = models.CharField(max_length=200)
    message = models.TextField()
    link_url = models.CharField(max_length=255, blank=True)
    is_read = models.BooleanField(default=False, db_index=True)
    read_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["is_read", "-created_at"]
        indexes = [
            models.Index(fields=["recipient", "is_read", "-created_at"]),
        ]
        verbose_name = "Notification"
        verbose_name_plural = "Notifications"

    def mark_read(self) -> None:
        if not self.is_read:
            self.is_read = True
            self.read_at = timezone.now()
            self.save(update_fields=["is_read", "read_at"])

    def __str__(self) -> str:
        state = "Read" if self.is_read else "Unread"
        return f"[{state}] {self.recipient.email}: {self.title}"


class SMSDeliveryStatus(models.TextChoices):
    QUEUED = "QUEUED", "Queued (SMS-Ready)"
    SENT = "SENT", "Sent"
    SKIPPED = "SKIPPED", "Skipped"
    FAILED = "FAILED", "Failed"


class SMSLog(models.Model):
    """Audit log of every SMS-ready alert dispatched to G-10 members and officers."""

    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="sms_logs",
    )
    phone_number = models.CharField(max_length=30, db_index=True)
    category = models.CharField(
        max_length=20,
        choices=NotificationCategory.choices,
        default=NotificationCategory.GENERAL,
        db_index=True,
    )
    message = models.TextField()
    provider = models.CharField(max_length=40, default="console")
    status = models.CharField(
        max_length=15,
        choices=SMSDeliveryStatus.choices,
        default=SMSDeliveryStatus.QUEUED,
        db_index=True,
    )
    provider_message_id = models.CharField(max_length=120, blank=True)
    error_message = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = "SMS Dispatch Log"
        verbose_name_plural = "SMS Dispatch Logs"

    def __str__(self) -> str:
        return f"[{self.status}] {self.phone_number} ({self.provider})"


class ReminderType(models.TextChoices):
    MONTHLY_CONTRIBUTION = "MONTHLY_CONTRIBUTION", "Monthly Share & Welfare Contribution"
    LOAN_INSTALLMENT = "LOAN_INSTALLMENT", "Loan Installment Due / Overdue"
    UPCOMING_MEETING = "UPCOMING_MEETING", "Upcoming Meeting Notice"
    AGM_NOTICE_DEADLINE = "AGM_NOTICE_DEADLINE", "AGM 30-Day Notice Deadline"


class ReminderDispatchLog(models.Model):
    """Idempotency ledger preventing duplicate constitutional reminders for the same cycle."""

    reminder_key = models.CharField(max_length=180, unique=True, db_index=True)
    reminder_type = models.CharField(
        max_length=30,
        choices=ReminderType.choices,
        db_index=True,
    )
    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="reminder_logs",
    )
    target_date = models.DateField(db_index=True)
    summary = models.CharField(max_length=255)
    sent_email = models.BooleanField(default=True)
    sent_sms = models.BooleanField(default=False)
    dispatched_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-dispatched_at", "-id"]
        verbose_name = "Reminder Dispatch Log"
        verbose_name_plural = "Reminder Dispatch Logs"

    def __str__(self) -> str:
        return f"{self.get_reminder_type_display()} — {self.reminder_key}"


class AuditCategory(models.TextChoices):
    AUTH = "AUTH", "Authentication & Sessions"
    RBAC = "RBAC", "User Accounts & Roles"
    PRIVACY_NOK = "PRIVACY_NOK", "Confidential Next of Kin"
    PRIVACY_ID = "PRIVACY_ID", "National ID & Member PII"
    FINANCIAL = "FINANCIAL", "Financial & Banking"
    LOAN = "LOAN", "Loans & Collateral"
    WELFARE = "WELFARE", "Welfare Claims & Refunds"
    INVESTMENT = "INVESTMENT", "Investments & Project Accounts"
    GOVERNANCE = "GOVERNANCE", "Governance, Exits & Audits"
    CONSTITUTION = "CONSTITUTION", "Constitution & 2/3 Amendments"
    SECURITY = "SECURITY", "Access Control & Security"
    BACKUP = "BACKUP", "Backups & System Maintenance"


class ImmutableAuditLogQuerySet(models.QuerySet):
    """Strictly append-only queryset preventing ORM `.update()` or `.delete()` tampering."""

    def update(self, **kwargs):
        from django.core.exceptions import PermissionDenied

        raise PermissionDenied("AuditLog records are strictly immutable and cannot be updated.")

    def delete(self):
        from django.core.exceptions import PermissionDenied

        raise PermissionDenied("AuditLog records are strictly immutable and cannot be deleted.")


class ImmutableAuditLogManager(models.Manager):
    def get_queryset(self):
        return ImmutableAuditLogQuerySet(self.model, using=self._db)


class AuditLog(models.Model):
    """
    Cryptographically tamper-evident audit log of all sensitive G-10 actions.

    - Direct mutations & deletes (`save()` on existing, `.delete()`, `.update()`) raise `PermissionDenied`.
    - Authorized System Admin hard-deletions MUST go exclusively through
      `core.audit.delete_audit_log_entries()`, which enforces password re-entry, typed reason,
      System Settings toggle (`allow_audit_log_deletion`), and creates a permanent
      `AuditDeletionRecord`.
    """

    sequence_number = models.PositiveBigIntegerField(unique=True, db_index=True)
    timestamp = models.DateTimeField(default=timezone.now, db_index=True)

    # Actor snapshot (preserved even if a User record is later deactivated/removed)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="audit_log_entries",
    )
    actor_email = models.CharField(max_length=254, blank=True, db_index=True)
    actor_role = models.CharField(max_length=40, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=255, blank=True)

    # Event payload
    category = models.CharField(
        max_length=20,
        choices=AuditCategory.choices,
        default=AuditCategory.SECURITY,
        db_index=True,
    )
    action = models.CharField(max_length=60, db_index=True)
    target_model = models.CharField(max_length=80, blank=True, db_index=True)
    target_pk = models.CharField(max_length=64, blank=True)
    target_repr = models.CharField(max_length=255, blank=True)
    summary = models.TextField()
    metadata = models.JSONField(default=dict, blank=True)

    # Tamper-evident SHA-256 hash chain
    previous_hash = models.CharField(max_length=64, default="0" * 64)
    entry_hash = models.CharField(max_length=64, unique=True, db_index=True)

    objects = ImmutableAuditLogManager()
    # Internal manager reserved exclusively for `core.audit.delete_audit_log_entries`
    _privileged_manager = models.Manager()

    class Meta:
        ordering = ["-sequence_number", "-id"]
        verbose_name = "Immutable Audit Log"
        verbose_name_plural = "Immutable Audit Logs"

    def save(self, *args, **kwargs):
        from django.core.exceptions import PermissionDenied

        if self.pk is not None and not kwargs.get("force_insert", False):
            raise PermissionDenied("AuditLog records are strictly immutable and cannot be modified.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        from django.core.exceptions import PermissionDenied

        raise PermissionDenied("AuditLog records are strictly immutable and cannot be deleted.")

    def __str__(self) -> str:
        return f"#{self.sequence_number} [{self.category}:{self.action}] {self.summary[:80]}"


class ImmutableDeletionRecordQuerySet(models.QuerySet):
    """Prevents any ORM `.update()` or `.delete()` against permanent `AuditDeletionRecord`s."""

    def update(self, **kwargs):
        from django.core.exceptions import PermissionDenied

        raise PermissionDenied("AuditDeletionRecord entries are permanent and cannot be modified.")

    def delete(self):
        from django.core.exceptions import PermissionDenied

        raise PermissionDenied("AuditDeletionRecord entries are permanent and cannot be deleted.")


class ImmutableDeletionRecordManager(models.Manager):
    def get_queryset(self):
        return ImmutableDeletionRecordQuerySet(self.model, using=self._db)


class AuditDeletionRecord(models.Model):
    """
    Permanent, non-deletable record of every authorized System Admin audit log deletion.

    Captures who deleted logs, when, from which IP, why, how many entries were purged,
    and what date range or module filter was targeted. Cannot be deleted from UI or ORM.
    """

    deleted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="audit_deletion_records",
    )
    deleted_by_email = models.CharField(max_length=254, db_index=True)
    deleted_at = models.DateTimeField(default=timezone.now, db_index=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    reason = models.TextField()
    entries_deleted_count = models.PositiveIntegerField()
    scope_type = models.CharField(
        max_length=20,
        default="BULK",
        help_text="SINGLE, BULK, or FILTERED",
    )
    date_from = models.DateField(null=True, blank=True)
    date_to = models.DateField(null=True, blank=True)
    module_filter = models.CharField(max_length=40, blank=True, default="")
    target_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="audit_deletion_targets",
        help_text="User concerned when deleting Account Approval & Status logs for a specific user.",
    )
    target_user_email = models.CharField(max_length=254, blank=True, default="")
    search_filter = models.CharField(max_length=160, blank=True, default="")
    deleted_sequence_summary = models.CharField(max_length=255, blank=True, default="")
    exported_before_delete = models.BooleanField(default=False)

    objects = ImmutableDeletionRecordManager()

    class Meta:
        ordering = ["-deleted_at", "-id"]
        verbose_name = "Audit Deletion Record"
        verbose_name_plural = "Audit Deletion Records"

    def save(self, *args, **kwargs):
        from django.core.exceptions import PermissionDenied

        if self.pk is not None and not kwargs.get("force_insert", False):
            raise PermissionDenied("AuditDeletionRecord entries are permanent and cannot be modified.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        from django.core.exceptions import PermissionDenied

        raise PermissionDenied("AuditDeletionRecord entries are permanent and cannot be deleted.")

    def __str__(self) -> str:
        return (
            f"Deleted {self.entries_deleted_count} log(s) by {self.deleted_by_email} "
            f"on {self.deleted_at:%Y-%m-%d %H:%M}"
        )


# Re-export singleton System Settings & related models so Django discovers them under `core`
from core.system_settings_models import (  # noqa: E402,F401
    Loan50PctModeChoice,
    ModuleKey,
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
