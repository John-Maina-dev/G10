"""
Double-Entry Accounting, Banking Signatories, Payment Vouchers, Petty Cash,
Operating Income/Expenses, and Bank Reconciliation models for G-10 Finance.

Re-exported in `finance.models` so Django migrations and ORM treat them as
first-class `finance` app models.
"""

from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Sum
from django.urls import reverse
from django.utils import timezone

from contributions.models import PaymentMethod
from core.constants import RecordSource
from core.validators import validate_safe_document_upload
from members.models import Member

ZERO = Decimal("0.00")


# =============================================================================
# 1. Chart of Accounts & Double-Entry General Ledger
# =============================================================================


class AccountType(models.TextChoices):
    ASSET = "ASSET", "Asset"
    LIABILITY = "LIABILITY", "Liability"
    EQUITY = "EQUITY", "Equity / Member Fund"
    INCOME = "INCOME", "Income / Revenue"
    EXPENSE = "EXPENSE", "Expense"


class NormalBalance(models.TextChoices):
    DEBIT = "DEBIT", "Debit"
    CREDIT = "CREDIT", "Credit"


class GLAccountCode:
    """Canonical Chart of Accounts codes for G-10 Self Help Group (Kitale, Kenya)."""

    # Assets (1000s)
    MAIN_BANK = "1010"
    MPESA_CLEARING = "1015"
    PROJECT_BANK = "1020"
    PETTY_CASH = "1030"
    LOANS_RECEIVABLE = "1100"
    WELFARE_ADVANCES_RECEIVABLE = "1120"

    # Liabilities (2000s)
    ACCOUNTS_PAYABLE = "2010"
    REFUNDS_PAYABLE = "2020"
    MEMBER_ADVANCES = "2030"

    # Equity & Member Funds (3000s)
    MEMBER_SHARE_CAPITAL = "3010"
    INVESTMENT_PROJECT_CAPITAL = "3020"
    WELFARE_FUND = "3030"
    DISTRIBUTIONS_PAID = "3040"
    RETAINED_EARNINGS = "3090"
    OPENING_BALANCE_EQUITY = "3095"

    # Income (4000s)
    LOAN_INTEREST_INCOME = "4010"
    LOAN_PROCESSING_FEE_INCOME = "4020"
    PENALTY_AND_FINE_INCOME = "4030"
    INVESTMENT_PROJECT_INCOME = "4040"
    EXIT_DEDUCTION_INCOME = "4050"
    OTHER_INCOME = "4090"

    # Expenses (5000s)
    ADMIN_MEETING_EXPENSE = "5010"
    BANK_CHARGES_EXPENSE = "5020"
    LEGAL_AUDIT_EXPENSE = "5030"
    INVESTMENT_PROJECT_EXPENSE = "5040"
    PETTY_CASH_OFFICE_EXPENSE = "5050"


class GLAccount(models.Model):
    """Chart of Accounts entry in the G-10 Double-Entry General Ledger."""

    code = models.CharField(max_length=20, unique=True, db_index=True)
    name = models.CharField(max_length=150)
    account_type = models.CharField(
        max_length=15,
        choices=AccountType.choices,
        db_index=True,
    )
    normal_balance = models.CharField(
        max_length=10,
        choices=NormalBalance.choices,
    )
    is_bank_account = models.BooleanField(default=False, db_index=True)
    is_system_account = models.BooleanField(default=True)
    is_active = models.BooleanField(default=True)
    description = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["code"]
        verbose_name = "GL Account"
        verbose_name_plural = "Chart of Accounts (GL)"

    @property
    def is_debit_normal(self) -> bool:
        return self.normal_balance == NormalBalance.DEBIT

    def __str__(self) -> str:
        return f"{self.code} — {self.name}"


class JournalEntry(models.Model):
    """
    Immutable double-entry General Ledger journal header.

    Every posted journal strictly obeys `sum(lines.debit) == sum(lines.credit) > 0`.
    """

    entry_number = models.CharField(max_length=30, unique=True, db_index=True)
    entry_date = models.DateField(default=timezone.localdate, db_index=True)
    description = models.CharField(max_length=255)
    source_module = models.CharField(max_length=40, db_index=True, default="finance")
    source_key = models.CharField(
        max_length=100,
        unique=True,
        null=True,
        blank=True,
        db_index=True,
        help_text="Idempotency key linking back to the originating module transaction.",
    )
    reference_code = models.CharField(max_length=60, blank=True, db_index=True)
    posted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="posted_journal_entries",
    )
    data_source = models.CharField(
        max_length=15,
        choices=RecordSource.choices,
        default=RecordSource.LIVE,
        db_index=True,
    )
    import_batch_id = models.PositiveIntegerField(null=True, blank=True, db_index=True)
    is_reversal = models.BooleanField(default=False, db_index=True)
    reverses_journal = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="reversals",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-entry_date", "-id"]
        verbose_name = "Journal Entry"
        verbose_name_plural = "Journal Entries"

    @property
    def total_debits(self) -> Decimal:
        val = self.lines.aggregate(t=Sum("debit"))["t"] or ZERO
        return Decimal(val).quantize(Decimal("0.01"))

    @property
    def total_credits(self) -> Decimal:
        val = self.lines.aggregate(t=Sum("credit"))["t"] or ZERO
        return Decimal(val).quantize(Decimal("0.01"))

    @property
    def is_balanced(self) -> bool:
        return self.total_debits == self.total_credits and self.total_debits > ZERO

    def __str__(self) -> str:
        return f"{self.entry_number} ({self.entry_date}) — {self.description}"


class JournalLine(models.Model):
    """Individual Debit or Credit posting line inside a `JournalEntry`."""

    journal = models.ForeignKey(
        JournalEntry,
        on_delete=models.CASCADE,
        related_name="lines",
    )
    account = models.ForeignKey(
        GLAccount,
        on_delete=models.PROTECT,
        related_name="journal_lines",
    )
    debit = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=ZERO,
        validators=[MinValueValidator(ZERO)],
    )
    credit = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=ZERO,
        validators=[MinValueValidator(ZERO)],
    )
    memo = models.CharField(max_length=255, blank=True)
    is_bank_reconciled = models.BooleanField(default=False, db_index=True)

    class Meta:
        ordering = ["id"]
        indexes = [
            models.Index(fields=["account", "journal"]),
        ]
        verbose_name = "Journal Line"
        verbose_name_plural = "Journal Lines"

    def clean(self):
        super().clean()
        if self.debit > ZERO and self.credit > ZERO:
            raise ValidationError("A journal line cannot have both positive debit and positive credit.")
        if self.debit <= ZERO and self.credit <= ZERO:
            raise ValidationError("A journal line must have either a positive debit or a positive credit.")

    def __str__(self) -> str:
        side = f"DR {self.debit:,.2f}" if self.debit > ZERO else f"CR {self.credit:,.2f}"
        return f"{self.account.code} | {side}"


# =============================================================================
# 2. Main Bank Signatories (Chairperson, Treasurer, Secretary & One Member; Any 3 Sign)
# =============================================================================


class SignatorySeat(models.TextChoices):
    CHAIRPERSON = "CHAIRPERSON", "Chairperson"
    TREASURER = "TREASURER", "Treasurer"
    SECRETARY = "SECRETARY", "Secretary"
    APPOINTED_MEMBER = "APPOINTED_MEMBER", "Appointed Member (4th Signatory)"


class MainBankSignatory(models.Model):
    """
    Constitutional I&M Bank Kitale main account signatory mandate.

    Exactly 4 seats: Chairperson, Treasurer, Secretary, and one appointed member;
    any 3 must sign to authorize payment vouchers.
    """

    seat = models.CharField(max_length=25, choices=SignatorySeat.choices, db_index=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="main_bank_signatory_appointments",
    )
    member = models.ForeignKey(
        Member,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="main_bank_signatory_appointments",
    )
    bank_mandate_reference = models.CharField(max_length=100, blank=True)
    appointed_date = models.DateField(default=timezone.localdate)
    appointed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="appointed_main_signatories",
    )
    is_active = models.BooleanField(default=True, db_index=True)
    removed_date = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-is_active", "seat", "-appointed_date"]
        verbose_name = "Main Bank Signatory"
        verbose_name_plural = "Main Bank Signatories"

    @property
    def display_name(self) -> str:
        return self.member.full_name if self.member else self.user.display_name

    def __str__(self) -> str:
        state = "Active" if self.is_active else "Inactive"
        return f"{self.get_seat_display()} — {self.display_name} ({state})"


class PaymentVoucherStatus(models.TextChoices):
    PENDING_APPROVAL = "PENDING_APPROVAL", "Pending 3-of-4 Signatory Approvals"
    APPROVED = "APPROVED", "Approved (3 Signatories Signed)"
    REJECTED = "REJECTED", "Rejected by Signatory"
    EXECUTED = "EXECUTED", "Executed & Posted to GL"
    CANCELLED = "CANCELLED", "Cancelled"


class VoucherApprovalDecision(models.TextChoices):
    APPROVED = "APPROVED", "Approve Payment"
    REJECTED = "REJECTED", "Reject Payment"


class PaymentVoucher(models.Model):
    """
    Bank payment instruction requiring 3-of-4 signatory approvals before Treasurer execution.
    """

    voucher_number = models.CharField(max_length=30, unique=True, db_index=True)
    voucher_date = models.DateField(default=timezone.localdate, db_index=True)
    payee_name = models.CharField(max_length=200)
    amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    bank_account = models.ForeignKey(
        GLAccount,
        on_delete=models.PROTECT,
        related_name="outgoing_payment_vouchers",
        help_text="Bank GL account being credited (default: 1010 Main I&M Bank Kitale).",
    )
    debit_account = models.ForeignKey(
        GLAccount,
        on_delete=models.PROTECT,
        related_name="debited_payment_vouchers",
        help_text="Expense, Asset, or Liability GL account being debited.",
    )
    payment_method = models.CharField(
        max_length=20,
        choices=PaymentMethod.choices,
        default=PaymentMethod.EFT,
    )
    payment_reference = models.CharField(max_length=100, blank=True)
    description = models.TextField()
    supporting_document = models.FileField(
        upload_to="finance/vouchers/",
        blank=True,
        null=True,
        validators=[validate_safe_document_upload],
    )
    required_approvals = models.PositiveSmallIntegerField(default=3)
    status = models.CharField(
        max_length=25,
        choices=PaymentVoucherStatus.choices,
        default=PaymentVoucherStatus.PENDING_APPROVAL,
        db_index=True,
    )

    initiated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="initiated_payment_vouchers",
    )
    executed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="executed_payment_vouchers",
        help_text="Treasurer who executed this 3-signatory approved payment.",
    )
    executed_date = models.DateField(null=True, blank=True)
    executed_at = models.DateTimeField(null=True, blank=True)
    journal_entry = models.OneToOneField(
        JournalEntry,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="payment_voucher_record",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-voucher_date", "-id"]
        indexes = [
            models.Index(fields=["status", "voucher_date"]),
        ]
        verbose_name = "Payment Voucher (3-of-4 Signatory)"
        verbose_name_plural = "Payment Vouchers (3-of-4 Signatory)"

    def get_absolute_url(self) -> str:
        return reverse("finance:voucher_detail", kwargs={"pk": self.pk})

    @property
    def approvals_count(self) -> int:
        return self.approvals.filter(decision=VoucherApprovalDecision.APPROVED).count()

    @property
    def approvals_remaining(self) -> int:
        rem = self.required_approvals - self.approvals_count
        return rem if rem > 0 else 0

    @property
    def status_badge_class(self) -> str:
        return {
            PaymentVoucherStatus.PENDING_APPROVAL: "warning text-dark",
            PaymentVoucherStatus.APPROVED: "primary",
            PaymentVoucherStatus.REJECTED: "danger",
            PaymentVoucherStatus.EXECUTED: "success",
            PaymentVoucherStatus.CANCELLED: "secondary",
        }.get(self.status, "secondary")

    def __str__(self) -> str:
        return f"{self.voucher_number} — {self.payee_name} (Ksh {self.amount:,.2f})"


class PaymentVoucherApproval(models.Model):
    """Individual signatory approval or rejection timestamped on a PaymentVoucher."""

    voucher = models.ForeignKey(
        PaymentVoucher,
        on_delete=models.CASCADE,
        related_name="approvals",
    )
    signatory = models.ForeignKey(
        MainBankSignatory,
        on_delete=models.PROTECT,
        related_name="voucher_approvals",
    )
    decision = models.CharField(
        max_length=15,
        choices=VoucherApprovalDecision.choices,
        default=VoucherApprovalDecision.APPROVED,
    )
    signed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="signed_voucher_approvals",
    )
    signed_at = models.DateTimeField(auto_now_add=True)
    comment = models.CharField(max_length=255, blank=True)

    class Meta:
        unique_together = [("voucher", "signatory")]
        ordering = ["signed_at"]
        verbose_name = "Payment Voucher Signatory Approval"
        verbose_name_plural = "Payment Voucher Signatory Approvals"

    def __str__(self) -> str:
        return f"{self.voucher.voucher_number} — {self.signatory.display_name}: {self.decision}"


# =============================================================================
# 3. Petty Cash Imprest & General Operating Income / Expenses
# =============================================================================


class PettyCashType(models.TextChoices):
    REPLENISHMENT = "REPLENISHMENT", "Float Replenishment (From Main Bank)"
    DISBURSEMENT = "DISBURSEMENT", "Petty Cash Expense Disbursement"
    RETURN_TO_BANK = "RETURN_TO_BANK", "Return Surplus Cash to Main Bank"


class PettyCashTransaction(models.Model):
    """Treasurer-managed petty cash imprest transaction posted automatically to GL `1030`."""

    transaction_code = models.CharField(max_length=30, unique=True, db_index=True)
    transaction_type = models.CharField(
        max_length=20,
        choices=PettyCashType.choices,
        db_index=True,
    )
    transaction_date = models.DateField(default=timezone.localdate, db_index=True)
    amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    payee_or_source = models.CharField(max_length=200)
    expense_account = models.ForeignKey(
        GLAccount,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="petty_cash_expenses",
        help_text="Target expense GL account for Disbursement entries (default: 5050).",
    )
    voucher_reference = models.CharField(max_length=100, blank=True)
    description = models.CharField(max_length=255)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="recorded_petty_cash_transactions",
    )
    journal_entry = models.OneToOneField(
        JournalEntry,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="petty_cash_record",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-transaction_date", "-id"]
        verbose_name = "Petty Cash Transaction"
        verbose_name_plural = "Petty Cash Transactions"

    def __str__(self) -> str:
        return f"{self.transaction_code} — {self.get_transaction_type_display()} (Ksh {self.amount:,.2f})"


class OperatingTransactionType(models.TextChoices):
    INCOME = "INCOME", "Operating Income"
    EXPENSE = "EXPENSE", "Operating Expense"


class OperatingTransaction(models.Model):
    """General group operating income (bank interest, grants) or expense posted directly to GL."""

    transaction_code = models.CharField(max_length=30, unique=True, db_index=True)
    transaction_type = models.CharField(
        max_length=10,
        choices=OperatingTransactionType.choices,
        db_index=True,
    )
    transaction_date = models.DateField(default=timezone.localdate, db_index=True)
    amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    bank_account = models.ForeignKey(
        GLAccount,
        on_delete=models.PROTECT,
        related_name="operating_bank_transactions",
    )
    category_account = models.ForeignKey(
        GLAccount,
        on_delete=models.PROTECT,
        related_name="operating_category_transactions",
        help_text="Income (40xx) or Expense (50xx) GL account.",
    )
    counterparty = models.CharField(max_length=200)
    payment_method = models.CharField(
        max_length=20,
        choices=PaymentMethod.choices,
        default=PaymentMethod.EFT,
    )
    payment_reference = models.CharField(max_length=100, blank=True)
    description = models.CharField(max_length=255)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="recorded_operating_transactions",
    )
    journal_entry = models.OneToOneField(
        JournalEntry,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="operating_transaction_record",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-transaction_date", "-id"]
        verbose_name = "Operating Income / Expense"
        verbose_name_plural = "Operating Income & Expenses"

    def __str__(self) -> str:
        return f"{self.transaction_code} — {self.counterparty} (Ksh {self.amount:,.2f})"


# =============================================================================
# 4. Bank Reconciliation (I&M Bank Kitale Statement vs. General Ledger Book)
# =============================================================================


class BankReconciliationStatus(models.TextChoices):
    DRAFT = "DRAFT", "In Progress (Variance Exists)"
    RECONCILED = "RECONCILED", "Reconciled (Zero Variance)"


class BankReconciliationItemType(models.TextChoices):
    DEPOSIT_IN_TRANSIT = "DEPOSIT_IN_TRANSIT", "Deposit in Transit (+ Bank Statement)"
    UNPRESENTED_CHEQUE = "UNPRESENTED_CHEQUE", "Unpresented Cheque / EFT (- Bank Statement)"
    BANK_CHARGE = "BANK_CHARGE", "Unrecorded Bank Charge (Post to GL)"
    BANK_INTEREST = "BANK_INTEREST", "Unrecorded Bank Interest (Post to GL)"


class BankReconciliation(models.Model):
    """Bank statement vs. General Ledger book balance reconciliation."""

    reconciliation_code = models.CharField(max_length=30, unique=True, db_index=True)
    bank_account = models.ForeignKey(
        GLAccount,
        on_delete=models.PROTECT,
        related_name="bank_reconciliations",
    )
    statement_date = models.DateField(db_index=True)
    statement_reference = models.CharField(max_length=120, blank=True)
    statement_closing_balance = models.DecimalField(max_digits=14, decimal_places=2)
    book_balance = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    deposits_in_transit_total = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    unpresented_cheques_total = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    adjusted_bank_balance = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    variance = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    status = models.CharField(
        max_length=15,
        choices=BankReconciliationStatus.choices,
        default=BankReconciliationStatus.DRAFT,
        db_index=True,
    )
    reconciled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="performed_bank_reconciliations",
    )
    reconciled_at = models.DateTimeField(null=True, blank=True)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-statement_date", "-id"]
        verbose_name = "Bank Reconciliation"
        verbose_name_plural = "Bank Reconciliations"

    def get_absolute_url(self) -> str:
        return reverse("finance:reconciliation_detail", kwargs={"pk": self.pk})

    @property
    def is_reconciled(self) -> bool:
        return self.variance == ZERO and self.status == BankReconciliationStatus.RECONCILED

    def __str__(self) -> str:
        return f"{self.reconciliation_code} — {self.bank_account.code} ({self.statement_date})"


class BankReconciliationItem(models.Model):
    """Individual reconciling item (deposit in transit, unpresented cheque, bank charge/interest)."""

    reconciliation = models.ForeignKey(
        BankReconciliation,
        on_delete=models.CASCADE,
        related_name="items",
    )
    item_type = models.CharField(max_length=25, choices=BankReconciliationItemType.choices)
    item_date = models.DateField(default=timezone.localdate)
    description = models.CharField(max_length=255)
    amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    posted_journal_entry = models.OneToOneField(
        JournalEntry,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="bank_reconciliation_item",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["item_date", "id"]
        verbose_name = "Bank Reconciliation Item"
        verbose_name_plural = "Bank Reconciliation Items"

    def __str__(self) -> str:
        return f"{self.get_item_type_display()} — Ksh {self.amount:,.2f}"

