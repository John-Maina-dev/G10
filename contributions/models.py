"""
Models for G-10 entry shares, monthly shares, welfare contributions,
per-member ledgers, numbered Treasurer receipts, arrears, and 3-month default flags.

All monetary fields use DecimalField(max_digits=14, decimal_places=2) and all
constitutional defaults are read dynamically from `core.ConstitutionSetting`.
"""

import calendar
from decimal import Decimal

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.urls import reverse
from django.utils import timezone

from core.constants import RecordSource
from members.models import Member, MembershipType


class EntryShareStatus(models.TextChoices):
    PENDING = "PENDING", "Pending"
    DEPOSIT_PAID = "DEPOSIT_PAID", "Deposit Paid"
    PARTIAL = "PARTIAL", "Partially Paid"
    COMPLETED = "COMPLETED", "Completed"
    OVERDUE = "OVERDUE", "Overdue"


class InstallmentType(models.TextChoices):
    DEPOSIT = "DEPOSIT", "Cash Deposit"
    INSTALLMENT = "INSTALLMENT", "Balance Installment"


class InstallmentStatus(models.TextChoices):
    PENDING = "PENDING", "Pending"
    PARTIAL = "PARTIAL", "Partially Paid"
    PAID = "PAID", "Paid"
    OVERDUE = "OVERDUE", "Overdue"


class MonthlyShareStatus(models.TextChoices):
    PENDING = "PENDING", "Pending"
    PARTIAL = "PARTIAL", "Partially Paid"
    PAID = "PAID", "Paid"
    DEFAULTED = "DEFAULTED", "Defaulted"
    EXCUSED = "EXCUSED", "Excused (Valid Reason)"


class WelfareStatus(models.TextChoices):
    PENDING = "PENDING", "Pending"
    PARTIAL = "PARTIAL", "Partially Paid"
    PAID = "PAID", "Paid"
    OVERDUE = "OVERDUE", "Overdue"


class PaymentMethod(models.TextChoices):
    BANK_DEPOSIT = "BANK_DEPOSIT", "I&M Bank Deposit"
    MPESA = "MPESA", "M-Pesa"
    EFT = "EFT", "Bank Transfer / EFT"
    CHEQUE = "CHEQUE", "Cheque"
    CASH = "CASH", "Cash"


class LedgerEntryType(models.TextChoices):
    ENTRY_SHARE_DEPOSIT = "ENTRY_SHARE_DEPOSIT", "Entry Share — Cash Deposit"
    ENTRY_SHARE_INSTALLMENT = "ENTRY_SHARE_INSTALLMENT", "Entry Share — Installment"
    MONTHLY_SHARE = "MONTHLY_SHARE", "Monthly Share Contribution"
    WELFARE = "WELFARE", "Monthly Welfare Contribution"
    DEFAULT_PENALTY_CHARGE = "DEFAULT_PENALTY_CHARGE", "Monthly Share Default Penalty"
    DEFAULT_PENALTY_PAYMENT = "DEFAULT_PENALTY_PAYMENT", "Default Penalty Payment"
    SHARE_ADJUSTMENT = "SHARE_ADJUSTMENT", "Share Adjustment / Deduction"
    LOAN_DISBURSEMENT = "LOAN_DISBURSEMENT", "Loan Disbursement"
    LOAN_PROCESSING_FEE = "LOAN_PROCESSING_FEE", "Loan Processing Fee"
    LOAN_TOP_UP_OFFSET = "LOAN_TOP_UP_OFFSET", "Top-Up Loan Offset"
    LOAN_REPAYMENT = "LOAN_REPAYMENT", "Loan Repayment"
    FINE_CHARGE = "FINE_CHARGE", "Constitutional Fine Charged"
    FINE_PAYMENT = "FINE_PAYMENT", "Constitutional Fine Payment"
    WELFARE_PAYOUT = "WELFARE_PAYOUT", "Welfare Claim Payout (Refundable Advance)"
    WELFARE_REFUND = "WELFARE_REFUND", "Welfare Advance Refund"
    INVESTMENT_CONTRIBUTION = "INVESTMENT_CONTRIBUTION", "Investment Project Contribution"
    INVESTMENT_PROFIT_PAYOUT = "INVESTMENT_PROFIT_PAYOUT", "Investment Profit Distribution"
    DIVIDEND_PAYOUT = "DIVIDEND_PAYOUT", "Annual Dividend Net Payout"
    EXIT_SHARE_REFUND = "EXIT_SHARE_REFUND", "Member Exit / Dissolution Share Refund"
    ADVANCE_CREDIT = "ADVANCE_CREDIT", "Member Advance Payment Credit"


# Ledger entry types that contribute to a member's official Share Capital balance.
# Welfare contributions and penalty charges/payments are strictly excluded.
SHARE_CAPITAL_ENTRY_TYPES: tuple[str, ...] = (
    LedgerEntryType.ENTRY_SHARE_DEPOSIT,
    LedgerEntryType.ENTRY_SHARE_INSTALLMENT,
    LedgerEntryType.MONTHLY_SHARE,
    LedgerEntryType.SHARE_ADJUSTMENT,
)


class EntryShareAccount(models.Model):
    """
    Tracks a member's constitutional entry share obligation:
    - Founding members: entry share paid within configured months of formation.
    - Joining members: upfront cash deposit + balance paid over configured months.
    """

    member = models.OneToOneField(
        Member,
        on_delete=models.CASCADE,
        related_name="entry_share_account",
    )
    membership_type = models.CharField(
        max_length=15,
        choices=MembershipType.choices,
    )
    total_required = models.DecimalField(max_digits=14, decimal_places=2)
    required_deposit = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal("0.00")
    )
    balance_required = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal("0.00")
    )
    start_date = models.DateField()
    due_date = models.DateField()

    deposit_paid = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal("0.00")
    )
    amount_paid = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal("0.00")
    )
    status = models.CharField(
        max_length=15,
        choices=EntryShareStatus.choices,
        default=EntryShareStatus.PENDING,
        db_index=True,
    )
    data_source = models.CharField(
        max_length=15,
        choices=RecordSource.choices,
        default=RecordSource.LIVE,
        db_index=True,
    )
    import_batch_id = models.PositiveIntegerField(null=True, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["member__member_number"]
        verbose_name = "Entry Share Account"
        verbose_name_plural = "Entry Share Accounts"

    @property
    def balance_outstanding(self) -> Decimal:
        remaining = self.total_required - self.amount_paid
        return remaining if remaining > Decimal("0.00") else Decimal("0.00")

    @property
    def is_deposit_met(self) -> bool:
        return self.deposit_paid >= self.required_deposit

    @property
    def is_completed(self) -> bool:
        return self.amount_paid >= self.total_required

    @property
    def progress_percentage(self) -> Decimal:
        if self.total_required <= Decimal("0.00"):
            return Decimal("100.00")
        pct = (self.amount_paid * Decimal("100")) / self.total_required
        return min(Decimal("100.00"), pct.quantize(Decimal("0.01")))

    def refresh_status(self, as_of_date=None) -> str:
        """Recalculate aggregate paid totals and status from child installments."""
        today = as_of_date or timezone.localdate()
        installments = list(self.installments.all())
        if installments:
            self.amount_paid = sum(
                (inst.amount_paid for inst in installments), Decimal("0.00")
            )
            self.deposit_paid = sum(
                (
                    inst.amount_paid
                    for inst in installments
                    if inst.installment_type == InstallmentType.DEPOSIT
                ),
                Decimal("0.00"),
            )

        if self.amount_paid >= self.total_required:
            self.status = EntryShareStatus.COMPLETED
        elif today > self.due_date:
            self.status = EntryShareStatus.OVERDUE
        elif self.required_deposit > Decimal("0.00") and self.deposit_paid >= self.required_deposit:
            self.status = (
                EntryShareStatus.PARTIAL
                if self.amount_paid > self.required_deposit
                else EntryShareStatus.DEPOSIT_PAID
            )
        elif self.amount_paid > Decimal("0.00"):
            self.status = EntryShareStatus.PARTIAL
        else:
            self.status = EntryShareStatus.PENDING
        return self.status

    def __str__(self) -> str:
        return f"Entry Share — {self.member.member_number} ({self.get_status_display()})"


class EntryShareInstallment(models.Model):
    """Individual scheduled deposit or monthly installment toward a member's entry share."""

    entry_account = models.ForeignKey(
        EntryShareAccount,
        on_delete=models.CASCADE,
        related_name="installments",
    )
    installment_number = models.PositiveSmallIntegerField(
        help_text="0 for upfront joining cash deposit; 1..N for scheduled installments.",
    )
    installment_type = models.CharField(
        max_length=15,
        choices=InstallmentType.choices,
        default=InstallmentType.INSTALLMENT,
    )
    due_date = models.DateField(db_index=True)
    amount_due = models.DecimalField(max_digits=14, decimal_places=2)
    amount_paid = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal("0.00")
    )
    paid_date = models.DateField(null=True, blank=True)
    status = models.CharField(
        max_length=15,
        choices=InstallmentStatus.choices,
        default=InstallmentStatus.PENDING,
        db_index=True,
    )

    class Meta:
        ordering = ["installment_number"]
        unique_together = [("entry_account", "installment_number")]
        verbose_name = "Entry Share Installment"
        verbose_name_plural = "Entry Share Installments"

    @property
    def balance_remaining(self) -> Decimal:
        rem = self.amount_due - self.amount_paid
        return rem if rem > Decimal("0.00") else Decimal("0.00")

    def refresh_status(self, as_of_date=None) -> str:
        today = as_of_date or timezone.localdate()
        if self.amount_paid >= self.amount_due:
            self.status = InstallmentStatus.PAID
        elif today > self.due_date:
            self.status = InstallmentStatus.OVERDUE
        elif self.amount_paid > Decimal("0.00"):
            self.status = InstallmentStatus.PARTIAL
        else:
            self.status = InstallmentStatus.PENDING
        return self.status

    def __str__(self) -> str:
        label = (
            "Cash Deposit"
            if self.installment_type == InstallmentType.DEPOSIT
            else f"Installment #{self.installment_number}"
        )
        return f"{self.entry_account.member.member_number} — {label} (due {self.due_date})"


class MonthlyShareContribution(models.Model):
    """
    Monthly share contribution obligation due before month end.

    Unpaid or partially paid obligations after month end (without valid excuse)
    automatically incur the constitutional default penalty.
    """

    member = models.ForeignKey(
        Member,
        on_delete=models.CASCADE,
        related_name="monthly_share_obligations",
    )
    year = models.PositiveIntegerField(db_index=True)
    month = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(12)],
        db_index=True,
    )
    due_date = models.DateField(db_index=True)
    amount_due = models.DecimalField(max_digits=14, decimal_places=2)
    amount_paid = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal("0.00")
    )
    penalty_amount = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal("0.00")
    )
    penalty_paid = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal("0.00")
    )
    penalty_applied_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(
        max_length=15,
        choices=MonthlyShareStatus.choices,
        default=MonthlyShareStatus.PENDING,
        db_index=True,
    )
    valid_reason_excuse = models.BooleanField(
        default=False,
        help_text="Approved valid reason excusing non-payment from default penalties & 3-month expulsion flag.",
    )
    excuse_note = models.TextField(blank=True)
    paid_date = models.DateField(null=True, blank=True)
    data_source = models.CharField(
        max_length=15,
        choices=RecordSource.choices,
        default=RecordSource.LIVE,
        db_index=True,
    )
    import_batch_id = models.PositiveIntegerField(null=True, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-year", "-month", "member__member_number"]
        unique_together = [("member", "year", "month")]
        indexes = [
            models.Index(fields=["member", "status"]),
            models.Index(fields=["due_date", "status"]),
            models.Index(fields=["year", "month", "status"]),
        ]
        verbose_name = "Monthly Share Contribution"
        verbose_name_plural = "Monthly Share Contributions"

    @property
    def period_label(self) -> str:
        return f"{calendar.month_abbr[self.month]} {self.year}"

    @property
    def period_code(self) -> str:
        return f"{self.year}-{self.month:02d}"

    @property
    def share_arrears(self) -> Decimal:
        if self.valid_reason_excuse:
            return Decimal("0.00")
        rem = self.amount_due - self.amount_paid
        return rem if rem > Decimal("0.00") else Decimal("0.00")

    @property
    def penalty_arrears(self) -> Decimal:
        rem = self.penalty_amount - self.penalty_paid
        return rem if rem > Decimal("0.00") else Decimal("0.00")

    @property
    def total_arrears(self) -> Decimal:
        return self.share_arrears + self.penalty_arrears

    @property
    def is_missed_without_valid_reason(self) -> bool:
        """True if past month-end, not paid in full, and not excused."""
        return (
            not self.valid_reason_excuse
            and self.amount_paid < self.amount_due
            and self.status == MonthlyShareStatus.DEFAULTED
        )

    def __str__(self) -> str:
        return f"{self.member.member_number} — Shares {self.period_label} ({self.get_status_display()})"


class WelfareContribution(models.Model):
    """Monthly welfare contribution obligation per member (tracked separately from shares)."""

    member = models.ForeignKey(
        Member,
        on_delete=models.CASCADE,
        related_name="welfare_contributions",
    )
    year = models.PositiveIntegerField(db_index=True)
    month = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(12)],
        db_index=True,
    )
    due_date = models.DateField(db_index=True)
    amount_due = models.DecimalField(max_digits=14, decimal_places=2)
    amount_paid = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal("0.00")
    )
    paid_date = models.DateField(null=True, blank=True)
    status = models.CharField(
        max_length=15,
        choices=WelfareStatus.choices,
        default=WelfareStatus.PENDING,
        db_index=True,
    )
    data_source = models.CharField(
        max_length=15,
        choices=RecordSource.choices,
        default=RecordSource.LIVE,
        db_index=True,
    )
    import_batch_id = models.PositiveIntegerField(null=True, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-year", "-month", "member__member_number"]
        unique_together = [("member", "year", "month")]
        indexes = [
            models.Index(fields=["member", "status"]),
            models.Index(fields=["due_date", "status"]),
            models.Index(fields=["year", "month"]),
        ]
        verbose_name = "Welfare Contribution"
        verbose_name_plural = "Welfare Contributions"

    @property
    def period_label(self) -> str:
        return f"{calendar.month_abbr[self.month]} {self.year}"

    @property
    def arrears_amount(self) -> Decimal:
        rem = self.amount_due - self.amount_paid
        return rem if rem > Decimal("0.00") else Decimal("0.00")

    def __str__(self) -> str:
        return f"{self.member.member_number} — Welfare {self.period_label} ({self.get_status_display()})"


class ContributionReceipt(models.Model):
    """
    Sequentially numbered Treasurer receipt backing printable PDF receipts.

    Format: `G10-RCT-YYYY-0001`
    """

    receipt_number = models.CharField(
        max_length=30,
        unique=True,
        db_index=True,
    )
    member = models.ForeignKey(
        Member,
        on_delete=models.PROTECT,
        related_name="contribution_receipts",
    )
    receipt_date = models.DateField(default=timezone.localdate, db_index=True)
    payment_method = models.CharField(
        max_length=20,
        choices=PaymentMethod.choices,
        default=PaymentMethod.BANK_DEPOSIT,
    )
    payment_reference = models.CharField(
        max_length=100,
        blank=True,
        help_text="Bank deposit slip number, M-Pesa transaction code, or cheque number.",
    )
    total_amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    issued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="issued_contribution_receipts",
    )
    notes = models.TextField(blank=True)
    data_source = models.CharField(
        max_length=15,
        choices=RecordSource.choices,
        default=RecordSource.LIVE,
        db_index=True,
    )
    import_batch_id = models.PositiveIntegerField(null=True, blank=True, db_index=True)
    backdate_reason = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-receipt_date", "-id"]
        indexes = [
            models.Index(fields=["member", "receipt_date"]),
        ]
        verbose_name = "Contribution Receipt"
        verbose_name_plural = "Contribution Receipts"

    def get_absolute_url(self) -> str:
        return reverse("contributions:receipt_detail", kwargs={"pk": self.pk})

    def __str__(self) -> str:
        return f"{self.receipt_number} — {self.member.member_number} (Ksh {self.total_amount:,.2f})"


class MemberLedgerEntry(models.Model):
    """
    Immutable per-member contribution ledger recording every share, welfare,
    and default-penalty transaction with exact `Decimal` amounts and effective dates.
    """

    member = models.ForeignKey(
        Member,
        on_delete=models.PROTECT,
        related_name="ledger_entries",
    )
    receipt = models.ForeignKey(
        ContributionReceipt,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="ledger_entries",
    )
    entry_type = models.CharField(
        max_length=30,
        choices=LedgerEntryType.choices,
        db_index=True,
    )
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    transaction_date = models.DateField(default=timezone.localdate, db_index=True)
    period_year = models.PositiveIntegerField(null=True, blank=True)
    period_month = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(12)],
    )
    entry_installment = models.ForeignKey(
        EntryShareInstallment,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="ledger_entries",
    )
    monthly_share = models.ForeignKey(
        MonthlyShareContribution,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="ledger_entries",
    )
    welfare_contribution = models.ForeignKey(
        WelfareContribution,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="ledger_entries",
    )
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="recorded_contribution_entries",
    )
    reference_code = models.CharField(
        max_length=50,
        blank=True,
        db_index=True,
        help_text="External or cross-module reference (e.g. Loan number or Repayment receipt).",
    )
    description = models.CharField(max_length=255)
    data_source = models.CharField(
        max_length=15,
        choices=RecordSource.choices,
        default=RecordSource.LIVE,
        db_index=True,
    )
    import_batch_id = models.PositiveIntegerField(null=True, blank=True, db_index=True)
    backdate_reason = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-transaction_date", "-id"]
        indexes = [
            models.Index(fields=["member", "transaction_date"]),
            models.Index(fields=["member", "entry_type"]),
            models.Index(fields=["entry_type", "transaction_date"]),
        ]
        verbose_name = "Member Ledger Entry"
        verbose_name_plural = "Member Ledger Entries"

    @property
    def is_share_capital(self) -> bool:
        return self.entry_type in SHARE_CAPITAL_ENTRY_TYPES

    @property
    def period_label(self) -> str:
        if self.period_year and self.period_month:
            return f"{calendar.month_abbr[self.period_month]} {self.period_year}"
        return "—"

    def __str__(self) -> str:
        return (
            f"{self.member.member_number} | {self.get_entry_type_display()} "
            f"| Ksh {self.amount:,.2f} ({self.transaction_date})"
        )


class MembershipDefaultFlag(models.Model):
    """
    Automatic compliance flag raised when a member misses the constitutional
    number of monthly share contributions (default: 3 months) without valid reason.
    """

    member = models.ForeignKey(
        Member,
        on_delete=models.CASCADE,
        related_name="default_flags",
    )
    missed_months_count = models.PositiveSmallIntegerField()
    missed_periods = models.CharField(
        max_length=255,
        help_text="Comma-separated YYYY-MM periods missed without valid reason.",
    )
    total_share_arrears = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal("0.00")
    )
    total_penalty_arrears = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal("0.00")
    )
    is_active = models.BooleanField(default=True, db_index=True)
    flagged_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="resolved_default_flags",
    )
    resolution_note = models.TextField(blank=True)

    class Meta:
        ordering = ["-is_active", "-flagged_at"]
        indexes = [
            models.Index(fields=["member", "is_active"]),
        ]
        verbose_name = "Membership Default Flag"
        verbose_name_plural = "Membership Default Flags"

    def __str__(self) -> str:
        state = "ACTIVE" if self.is_active else "RESOLVED"
        return (
            f"[{state}] {self.member.member_number} — "
            f"{self.missed_months_count} missed month(s) ({self.missed_periods})"
        )
