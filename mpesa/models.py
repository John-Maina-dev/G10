"""
Models for Safaricom Daraja M-Pesa STK Push & C2B Paybill payments,
idempotent receipt tracking, unallocated C2B queue, and I&M Bank reconciliation.
"""

from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.urls import reverse

from members.models import Member

ZERO = Decimal("0.00")


class MpesaChannel(models.TextChoices):
    STK_PUSH = "STK_PUSH", "STK Push (Lipa na M-Pesa Online)"
    C2B_PAYBILL = "C2B_PAYBILL", "Direct Paybill / Till (C2B)"


class MpesaPurpose(models.TextChoices):
    MONTHLY_SHARE = "MONTHLY_SHARE", "Monthly Share Contribution"
    WELFARE = "WELFARE", "Monthly Welfare Contribution"
    ENTRY_SHARE = "ENTRY_SHARE", "Entry / Joining Share Installment"
    LOAN_REPAYMENT = "LOAN_REPAYMENT", "Loan Repayment"
    FINE = "FINE", "Fine / Penalty Payment"
    PROJECT = "PROJECT", "Investment Project Contribution"
    UNALLOCATED = "UNALLOCATED", "Unallocated C2B Payment"


class MpesaStatus(models.TextChoices):
    INITIATED = "INITIATED", "Initiated"
    PENDING = "PENDING", "Pending (Awaiting PIN)"
    SUCCESS = "SUCCESS", "Success"
    FAILED = "FAILED", "Failed"
    CANCELLED = "CANCELLED", "Cancelled by User"
    TIMEOUT = "TIMEOUT", "Timed Out"


class MpesaTransaction(models.Model):
    """
    Complete ledger of every M-Pesa STK Push and direct C2B Paybill transaction.

    Enforces strict idempotency via unique `mpesa_receipt_number` (when set) and
    `is_recorded`, links directly to the automatically created contribution receipt,
    loan repayment, fine payment, or investment contribution, and tracks I&M Bank
    reconciliation from the M-Pesa Clearing GL account (`1015`).
    """

    channel = models.CharField(
        max_length=20,
        choices=MpesaChannel.choices,
        default=MpesaChannel.STK_PUSH,
        db_index=True,
    )
    member = models.ForeignKey(
        Member,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="mpesa_transactions",
    )
    initiated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="initiated_mpesa_transactions",
    )
    purpose = models.CharField(
        max_length=30,
        choices=MpesaPurpose.choices,
        default=MpesaPurpose.MONTHLY_SHARE,
        db_index=True,
    )

    # Optional related constitutional obligations
    loan = models.ForeignKey(
        "loans.LoanApplication",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="mpesa_transactions",
    )
    fine = models.ForeignKey(
        "finance.Fine",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="mpesa_transactions",
    )
    project = models.ForeignKey(
        "investments.InvestmentProject",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="mpesa_transactions",
    )
    period_year = models.PositiveSmallIntegerField(null=True, blank=True)
    period_month = models.PositiveSmallIntegerField(null=True, blank=True)

    # Payment & Daraja Identifiers
    phone_number = models.CharField(max_length=20, db_index=True)
    account_reference = models.CharField(
        max_length=60,
        blank=True,
        db_index=True,
        help_text="Member number or BillRefNumber supplied to Safaricom.",
    )
    payer_name = models.CharField(max_length=150, blank=True, default="")
    amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("1.00"))],
        help_text="Requested (or C2B received) transaction amount in KES.",
    )
    amount_received = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Actual amount confirmed by Safaricom callback.",
    )
    advance_amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=ZERO,
        help_text="Surplus amount above obligation due applied as a flagged advance credit.",
    )
    amount_mismatch = models.BooleanField(default=False, db_index=True)
    is_advance_applied = models.BooleanField(default=False, db_index=True)

    merchant_request_id = models.CharField(max_length=100, blank=True, db_index=True)
    checkout_request_id = models.CharField(
        max_length=120,
        unique=True,
        null=True,
        blank=True,
        db_index=True,
    )
    mpesa_receipt_number = models.CharField(
        max_length=40,
        unique=True,
        null=True,
        blank=True,
        db_index=True,
        help_text="Unique Safaricom M-Pesa confirmation code (e.g. QJK82H7P0X).",
    )
    status = models.CharField(
        max_length=20,
        choices=MpesaStatus.choices,
        default=MpesaStatus.INITIATED,
        db_index=True,
    )
    result_code = models.CharField(max_length=30, blank=True, default="")
    result_description = models.TextField(blank=True, default="")
    transaction_date = models.DateTimeField(null=True, blank=True, db_index=True)

    # Automatic Accounting & Receipt Links
    is_recorded = models.BooleanField(default=False, db_index=True)
    recorded_at = models.DateTimeField(null=True, blank=True)
    recording_error = models.TextField(blank=True, default="")

    contribution_receipt = models.ForeignKey(
        "contributions.ContributionReceipt",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="mpesa_transactions",
    )
    loan_repayment = models.ForeignKey(
        "loans.LoanRepayment",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="mpesa_transactions",
    )
    fine_payment = models.ForeignKey(
        "finance.FinePayment",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="mpesa_transactions",
    )
    project_contribution = models.ForeignKey(
        "investments.ProjectMemberContribution",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="mpesa_transactions",
    )
    advance_ledger_entry = models.ForeignKey(
        "contributions.MemberLedgerEntry",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="mpesa_advance_transactions",
    )

    # C2B Unallocated Payments Queue
    is_unallocated = models.BooleanField(default=False, db_index=True)
    allocated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="allocated_mpesa_transactions",
    )
    allocated_at = models.DateTimeField(null=True, blank=True)

    # Reconciliation & Banking Sweep to Main I&M Bank Kitale Account (GL 1015 -> GL 1010)
    is_reconciled = models.BooleanField(default=False, db_index=True)
    reconciled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="reconciled_mpesa_transactions",
    )
    reconciled_at = models.DateTimeField(null=True, blank=True)
    bank_transfer_reference = models.CharField(max_length=80, blank=True, default="")
    reconciliation_journal = models.ForeignKey(
        "finance.JournalEntry",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="reconciled_mpesa_transactions",
    )

    is_sandbox = models.BooleanField(default=True, db_index=True)
    raw_callback_json = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["member", "status", "-created_at"]),
            models.Index(fields=["status", "is_reconciled", "-created_at"]),
            models.Index(fields=["is_unallocated", "-created_at"]),
        ]
        verbose_name = "M-Pesa Transaction"
        verbose_name_plural = "M-Pesa Transactions"

    @property
    def effective_amount(self) -> Decimal:
        return self.amount_received if self.amount_received is not None else self.amount

    @property
    def is_terminal(self) -> bool:
        return self.status in {
            MpesaStatus.SUCCESS,
            MpesaStatus.FAILED,
            MpesaStatus.CANCELLED,
            MpesaStatus.TIMEOUT,
        }

    @property
    def status_badge_class(self) -> str:
        return {
            MpesaStatus.INITIATED: "secondary",
            MpesaStatus.PENDING: "warning text-dark",
            MpesaStatus.SUCCESS: "success",
            MpesaStatus.FAILED: "danger",
            MpesaStatus.CANCELLED: "secondary",
            MpesaStatus.TIMEOUT: "dark",
        }.get(self.status, "secondary")

    @property
    def official_receipt_code(self) -> str:
        if self.contribution_receipt_id:
            return self.contribution_receipt.receipt_number
        if self.loan_repayment_id:
            return self.loan_repayment.receipt_number
        if self.fine_payment_id:
            return self.fine_payment.receipt_number
        if self.project_contribution_id:
            return self.project_contribution.receipt_number
        return self.mpesa_receipt_number or f"MPESA-{self.pk}"

    def get_absolute_url(self) -> str:
        return reverse("mpesa:status", args=[self.pk])

    def get_receipt_pdf_url(self) -> str:
        return reverse("mpesa:receipt_pdf", args=[self.pk])

    def __str__(self) -> str:
        code = self.mpesa_receipt_number or self.checkout_request_id or f"TX-{self.pk}"
        return f"M-Pesa {code} — Ksh {self.effective_amount:,.2f} ({self.get_status_display()})"

