"""
Models for G-10 loans, full approval workflow state machine, status audit timeline,
collateral + lawyer's oath, unanimous member votes, amortization schedules,
repayments linked to the member ledger, and 5% compounded late penalty logs.

All monetary and rate fields strictly use `DecimalField`.
"""

from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Sum
from django.urls import reverse
from django.utils import timezone

from contributions.models import MemberLedgerEntry, PaymentMethod
from core.constants import RecordSource
from core.validators import validate_safe_document_upload
from members.models import Member

ZERO = Decimal("0.00")


class LoanType(models.TextChoices):
    """Constitutional G-10 loan categories."""

    EMERGENCY = "EMERGENCY", "Emergency Loan"
    SHORT_TERM = "SHORT_TERM", "Short-Term Loan"
    LONG_TERM_UNSECURED = "LONG_TERM_UNSECURED", "Long-Term Loan (Unsecured)"
    LONG_TERM_SECURED = "LONG_TERM_SECURED", "Long-Term Loan (Secured)"


class InterestMethod(models.TextChoices):
    """Supported interest calculation methods."""

    FLAT = "FLAT", "Flat Rate on Principal"
    REDUCING_BALANCE_EQUAL_PRINCIPAL = (
        "REDUCING_BALANCE_EQUAL_PRINCIPAL",
        "Reducing Balance (Equal Principal)",
    )
    REDUCING_BALANCE_EMI = (
        "REDUCING_BALANCE_EMI",
        "Reducing Balance (Equal Monthly Installment)",
    )


class LoanStatus(models.TextChoices):
    """Complete constitutional loan lifecycle statuses."""

    DRAFT = "DRAFT", "Draft"
    SUBMITTED = "SUBMITTED", "Submitted"
    VOTING = "VOTING", "Voting"
    APPROVED = "APPROVED", "Approved"
    REJECTED = "REJECTED", "Rejected"
    DISBURSED = "DISBURSED", "Disbursed"
    ACTIVE = "ACTIVE", "Active"
    CLEARED = "CLEARED", "Cleared"
    DEFAULTED = "DEFAULTED", "Defaulted"
    TOPPED_UP = "TOPPED_UP", "Offset by Top-Up"


# Statuses representing an open/live loan obligation
LIVE_LOAN_STATUSES: tuple[str, ...] = (
    LoanStatus.DISBURSED,
    LoanStatus.ACTIVE,
    LoanStatus.DEFAULTED,
)


class CollateralType(models.TextChoices):
    """Constitutionally permitted collateral instruments for secured long-term loans."""

    VEHICLE_LOGBOOK = "VEHICLE_LOGBOOK", "Vehicle Logbook"
    LAND_TITLE_DEED = "LAND_TITLE_DEED", "Land Title Deed"


class CollateralVerificationStatus(models.TextChoices):
    PENDING = "PENDING", "Pending Verification"
    VERIFIED = "VERIFIED", "Verified"
    REJECTED = "REJECTED", "Rejected"
    RELEASED = "RELEASED", "Released"


class VoteDecision(models.TextChoices):
    APPROVED = "APPROVED", "Approve"
    REJECTED = "REJECTED", "Reject"


class LoanInstallmentStatus(models.TextChoices):
    PENDING = "PENDING", "Pending"
    PARTIAL = "PARTIAL", "Partially Paid"
    PAID = "PAID", "Paid"
    OVERDUE = "OVERDUE", "Overdue"


class RepaymentSource(models.TextChoices):
    DIRECT_PAYMENT = "DIRECT_PAYMENT", "Direct Member Payment"
    TOP_UP_OFFSET = "TOP_UP_OFFSET", "Top-Up Loan Offset"
    DIVIDEND_OFFSET = "DIVIDEND_OFFSET", "Annual Dividend Arrears Offset"
    AGM_SHARE_DEDUCTION = "AGM_SHARE_DEDUCTION", "AGM >6-Month Arrears Share Deduction"


class LoanApplication(models.Model):
    """
    Loan application and full lifecycle dossier:
    Draft -> Submitted -> Voting -> Approved / Rejected -> Disbursed -> Active -> Cleared / Defaulted.
    """

    loan_number = models.CharField(max_length=30, unique=True, db_index=True)
    member = models.ForeignKey(
        Member,
        on_delete=models.PROTECT,
        related_name="loans",
    )
    loan_type = models.CharField(
        max_length=25,
        choices=LoanType.choices,
        db_index=True,
    )

    # Top-Up linkage
    is_top_up = models.BooleanField(default=False)
    previous_loan = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="top_up_loans",
        help_text="Existing active loan offset by this top-up loan.",
    )
    prior_paid_months = models.PositiveSmallIntegerField(
        default=0,
        help_text="Months already paid on the offset loan (counted toward 36-month total cap).",
    )

    # Application & Eligibility Snapshots (Decimal)
    application_date = models.DateField(default=timezone.localdate, db_index=True)
    backdated_shares_snapshot = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=ZERO,
        help_text="Member's shares backdated 3 months as of the application date.",
    )
    unsecured_limit_snapshot = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=ZERO,
        help_text="Unsecured long-term ceiling computed under the active 50% rule setting.",
    )
    interpretation_snapshot = models.CharField(max_length=40, blank=True)

    # Principal, Tenure, Rates & Fees
    requested_amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    approved_amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    tenure_months = models.PositiveSmallIntegerField(validators=[MinValueValidator(1)])
    interest_rate_pct = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        help_text="Applied interest rate (% flat for Emergency/Short-Term; % monthly for Long-Term).",
    )
    annual_interest_rate_pct = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        default=ZERO,
        help_text="Annual rate snapshot for Long-Term reducing balance loans (e.g. 15.00% p.a.).",
    )
    interest_method = models.CharField(
        max_length=35,
        choices=InterestMethod.choices,
        default=InterestMethod.FLAT,
    )
    processing_fee_rate_pct = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        default=ZERO,
    )
    processing_fee_amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=ZERO,
    )
    offset_amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=ZERO,
        help_text="Amount deducted at disbursement to offset the previous loan on a Top-Up.",
    )
    net_disbursed_amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=ZERO,
        help_text="Net cash paid to borrower (approved amount less processing fee and top-up offset).",
    )

    purpose = models.TextField()
    application_form_document = models.FileField(
        upload_to="loans/applications/",
        blank=True,
        null=True,
        validators=[validate_safe_document_upload],
        help_text="Optional signed loan application form scan.",
    )
    status = models.CharField(
        max_length=20,
        choices=LoanStatus.choices,
        default=LoanStatus.DRAFT,
        db_index=True,
    )

    # Lifecycle Timestamps & Disbursement Ledger Links
    submitted_at = models.DateTimeField(null=True, blank=True)
    voting_opened_at = models.DateTimeField(null=True, blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    rejected_at = models.DateTimeField(null=True, blank=True)
    disbursed_date = models.DateField(null=True, blank=True)
    disbursed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="disbursed_loans",
    )
    disbursement_method = models.CharField(
        max_length=20,
        choices=PaymentMethod.choices,
        default=PaymentMethod.EFT,
        blank=True,
    )
    disbursement_reference = models.CharField(
        max_length=100,
        blank=True,
        help_text="I&M Bank cheque number, EFT reference, or M-Pesa payout code.",
    )
    disbursement_ledger_entry = models.OneToOneField(
        MemberLedgerEntry,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="disbursed_loan_record",
    )
    processing_fee_ledger_entry = models.OneToOneField(
        MemberLedgerEntry,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="loan_processing_fee_record",
    )
    activated_at = models.DateTimeField(null=True, blank=True)
    defaulted_at = models.DateTimeField(null=True, blank=True)
    closed_date = models.DateField(null=True, blank=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_loans",
    )
    # Data Migration & Legacy Terms metadata
    data_source = models.CharField(
        max_length=15,
        choices=RecordSource.choices,
        default=RecordSource.LIVE,
        db_index=True,
    )
    import_batch_id = models.PositiveIntegerField(null=True, blank=True, db_index=True)
    is_legacy_terms = models.BooleanField(
        default=False,
        db_index=True,
        help_text="True if this imported loan carries historic rate/term/instalment rules rather than current settings.",
    )
    legacy_installment_amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Optional fixed historic monthly instalment amount preserved from paper/Excel records.",
    )
    opening_principal_balance = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    opening_interest_balance = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    opening_penalty_balance = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    collateral_note = models.CharField(
        max_length=255,
        blank=True,
        help_text="Summary note of historic collateral / logbook / title deed imported during migration.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-application_date", "-id"]
        indexes = [
            models.Index(fields=["member", "status"]),
            models.Index(fields=["status", "application_date"]),
            models.Index(fields=["loan_type", "status"]),
        ]
        verbose_name = "Loan Application"
        verbose_name_plural = "Loan Applications"

    def get_absolute_url(self) -> str:
        return reverse("loans:detail", kwargs={"pk": self.pk})

    @property
    def is_long_term(self) -> bool:
        return self.loan_type in {
            LoanType.LONG_TERM_UNSECURED,
            LoanType.LONG_TERM_SECURED,
        }

    @property
    def requires_collateral(self) -> bool:
        return self.loan_type == LoanType.LONG_TERM_SECURED

    @property
    def excludes_borrower_from_voting(self) -> bool:
        """
        Constitutional rule: For unsecured loans, the borrower is excluded from
        voting (approved by all other active members in absence of borrower).
        """
        return self.loan_type == LoanType.LONG_TERM_UNSECURED

    @property
    def is_live(self) -> bool:
        return self.status in LIVE_LOAN_STATUSES

    @property
    def combined_tenure_months(self) -> int:
        return self.prior_paid_months + self.tenure_months

    def _installment_summary(self) -> dict:
        """
        Compute installment totals with zero N+1 queries:
        1. Uses SQL-annotated fields if provided by queryset (`_ann_inst_count`).
        2. Uses `prefetch_related('installments')` cache if prefetched (0 extra SQL).
        3. Falls back to a SINGLE combined DB `aggregate()` query (never 7 separate queries).
        """
        if hasattr(self, "_ann_inst_count"):
            return {
                "count": int(self._ann_inst_count or 0),
                "principal_due": Decimal(self._ann_principal_due or ZERO).quantize(Decimal("0.01")),
                "interest_due": Decimal(self._ann_interest_due or ZERO).quantize(Decimal("0.01")),
                "penalty_accrued": Decimal(self._ann_penalty_accrued or ZERO).quantize(Decimal("0.01")),
                "principal_paid": Decimal(self._ann_principal_paid or ZERO).quantize(Decimal("0.01")),
                "interest_paid": Decimal(self._ann_interest_paid or ZERO).quantize(Decimal("0.01")),
                "penalty_paid": Decimal(self._ann_penalty_paid or ZERO).quantize(Decimal("0.01")),
                "paid_count": int(getattr(self, "_ann_paid_count", 0) or 0),
                "max_overdue": int(getattr(self, "_ann_max_overdue", 0) or 0),
            }

        prefetched = getattr(self, "_prefetched_objects_cache", None)
        if prefetched and "installments" in prefetched:
            insts = prefetched["installments"]
            return {
                "count": len(insts),
                "principal_due": sum((i.principal_due for i in insts), ZERO).quantize(Decimal("0.01")),
                "interest_due": sum((i.interest_due for i in insts), ZERO).quantize(Decimal("0.01")),
                "penalty_accrued": sum((i.penalty_accrued for i in insts), ZERO).quantize(Decimal("0.01")),
                "principal_paid": sum((i.principal_paid for i in insts), ZERO).quantize(Decimal("0.01")),
                "interest_paid": sum((i.interest_paid for i in insts), ZERO).quantize(Decimal("0.01")),
                "penalty_paid": sum((i.penalty_paid for i in insts), ZERO).quantize(Decimal("0.01")),
                "paid_count": sum(1 for i in insts if i.status == LoanInstallmentStatus.PAID),
                "max_overdue": max(
                    (i.months_overdue for i in insts if i.status != LoanInstallmentStatus.PAID),
                    default=0,
                ),
            }

        agg = self.installments.aggregate(
            cnt=models.Count("id"),
            p_due=Sum("principal_due"),
            i_due=Sum("interest_due"),
            pen_acc=Sum("penalty_accrued"),
            p_paid=Sum("principal_paid"),
            i_paid=Sum("interest_paid"),
            pen_paid=Sum("penalty_paid"),
            paid_cnt=models.Count("id", filter=models.Q(status=LoanInstallmentStatus.PAID)),
            max_ov=models.Max(
                "months_overdue",
                filter=~models.Q(status=LoanInstallmentStatus.PAID),
            ),
        )
        return {
            "count": int(agg["cnt"] or 0),
            "principal_due": Decimal(agg["p_due"] or ZERO).quantize(Decimal("0.01")),
            "interest_due": Decimal(agg["i_due"] or ZERO).quantize(Decimal("0.01")),
            "penalty_accrued": Decimal(agg["pen_acc"] or ZERO).quantize(Decimal("0.01")),
            "principal_paid": Decimal(agg["p_paid"] or ZERO).quantize(Decimal("0.01")),
            "interest_paid": Decimal(agg["i_paid"] or ZERO).quantize(Decimal("0.01")),
            "penalty_paid": Decimal(agg["pen_paid"] or ZERO).quantize(Decimal("0.01")),
            "paid_count": int(agg["paid_cnt"] or 0),
            "max_overdue": int(agg["max_ov"] or 0),
        }

    @property
    def total_scheduled_principal(self) -> Decimal:
        return self._installment_summary()["principal_due"]

    @property
    def total_scheduled_interest(self) -> Decimal:
        return self._installment_summary()["interest_due"]

    @property
    def total_penalties_accrued(self) -> Decimal:
        return self._installment_summary()["penalty_accrued"]

    @property
    def principal_repaid(self) -> Decimal:
        return self._installment_summary()["principal_paid"]

    @property
    def interest_repaid(self) -> Decimal:
        return self._installment_summary()["interest_paid"]

    @property
    def penalties_repaid(self) -> Decimal:
        return self._installment_summary()["penalty_paid"]

    @property
    def outstanding_principal(self) -> Decimal:
        s = self._installment_summary()
        if s["count"] == 0:
            return self.approved_amount if self.is_live else ZERO
        rem = s["principal_due"] - s["principal_paid"]
        return rem if rem > ZERO else ZERO

    @property
    def outstanding_interest(self) -> Decimal:
        s = self._installment_summary()
        rem = s["interest_due"] - s["interest_paid"]
        return rem if rem > ZERO else ZERO

    @property
    def outstanding_penalties(self) -> Decimal:
        s = self._installment_summary()
        rem = s["penalty_accrued"] - s["penalty_paid"]
        return rem if rem > ZERO else ZERO

    @property
    def total_outstanding(self) -> Decimal:
        s = self._installment_summary()
        prin = (
            (self.approved_amount if self.is_live else ZERO)
            if s["count"] == 0
            else max(ZERO, s["principal_due"] - s["principal_paid"])
        )
        intr = max(ZERO, s["interest_due"] - s["interest_paid"])
        pen = max(ZERO, s["penalty_accrued"] - s["penalty_paid"])
        return (prin + intr + pen).quantize(Decimal("0.01"))

    @property
    def principal_repaid_percentage(self) -> Decimal:
        if self.approved_amount <= ZERO:
            return ZERO
        pct = (self.principal_repaid * Decimal("100")) / self.approved_amount
        return pct.quantize(Decimal("0.01"))

    @property
    def paid_installments_count(self) -> int:
        return self._installment_summary()["paid_count"]

    @property
    def max_months_overdue(self) -> int:
        return self._installment_summary()["max_overdue"]

    @property
    def status_badge_class(self) -> str:
        return {
            LoanStatus.DRAFT: "secondary",
            LoanStatus.SUBMITTED: "info text-dark",
            LoanStatus.VOTING: "warning text-dark",
            LoanStatus.APPROVED: "success bg-opacity-75",
            LoanStatus.REJECTED: "danger",
            LoanStatus.DISBURSED: "primary bg-opacity-75",
            LoanStatus.ACTIVE: "primary",
            LoanStatus.CLEARED: "success",
            LoanStatus.DEFAULTED: "danger",
            LoanStatus.TOPPED_UP: "secondary",
        }.get(self.status, "secondary")

    def __str__(self) -> str:
        return f"{self.loan_number} — {self.member.member_number} ({self.get_loan_type_display()})"


class LoanStatusHistory(models.Model):
    """Immutable timestamped audit trail of every loan status transition."""

    loan = models.ForeignKey(
        LoanApplication,
        on_delete=models.CASCADE,
        related_name="status_history",
    )
    from_status = models.CharField(
        max_length=20,
        choices=LoanStatus.choices,
        blank=True,
    )
    to_status = models.CharField(
        max_length=20,
        choices=LoanStatus.choices,
    )
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="loan_status_transitions",
    )
    note = models.CharField(max_length=255, blank=True)
    changed_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["changed_at", "id"]
        verbose_name = "Loan Status History"
        verbose_name_plural = "Loan Status Histories"

    def __str__(self) -> str:
        src = self.from_status or "NEW"
        return f"{self.loan.loan_number}: {src} -> {self.to_status}"


class LoanCollateral(models.Model):
    """
    Collateral instrument for Secured Long-Term Loans.

    Requires either a Vehicle Logbook or Land Title Deed accompanied by a
    mandatory lawyer's written oath upload.
    """

    loan = models.ForeignKey(
        LoanApplication,
        on_delete=models.CASCADE,
        related_name="collaterals",
    )
    collateral_type = models.CharField(
        max_length=25,
        choices=CollateralType.choices,
    )
    document_number = models.CharField(
        max_length=100,
        help_text="Vehicle registration/logbook number or land title parcel number.",
    )
    owner_name = models.CharField(max_length=200)
    estimated_value = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    description = models.TextField(blank=True)
    collateral_document = models.FileField(
        upload_to="loans/collateral/",
        validators=[validate_safe_document_upload],
        help_text="Uploaded scan of Vehicle Logbook or Land Title Deed.",
    )
    lawyers_oath_document = models.FileField(
        upload_to="loans/lawyers_oaths/",
        validators=[validate_safe_document_upload],
        help_text="Mandatory lawyer's written oath / statutory affidavit upload.",
    )
    advocate_name = models.CharField(
        max_length=200,
        help_text="Name of advocate witnessing/administering the written oath.",
    )
    oath_date = models.DateField(default=timezone.localdate)
    verification_status = models.CharField(
        max_length=15,
        choices=CollateralVerificationStatus.choices,
        default=CollateralVerificationStatus.PENDING,
        db_index=True,
    )
    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="verified_collaterals",
    )
    verified_at = models.DateTimeField(null=True, blank=True)
    verification_notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Loan Collateral"
        verbose_name_plural = "Loan Collaterals"

    @property
    def is_complete_and_verified(self) -> bool:
        return (
            bool(self.collateral_document)
            and bool(self.lawyers_oath_document)
            and self.verification_status == CollateralVerificationStatus.VERIFIED
        )

    def __str__(self) -> str:
        return (
            f"{self.get_collateral_type_display()} ({self.document_number}) — "
            f"{self.loan.loan_number}"
        )


class LoanApprovalVote(models.Model):
    """
    Timestamped member vote (Approve/Reject with comment) on a loan in VOTING status.

    Constitution: approval requires ALL active members; for unsecured loans,
    the borrower is excluded from voting.
    """

    loan = models.ForeignKey(
        LoanApplication,
        on_delete=models.CASCADE,
        related_name="approval_votes",
    )
    voter = models.ForeignKey(
        Member,
        on_delete=models.PROTECT,
        related_name="loan_votes_cast",
    )
    decision = models.CharField(max_length=15, choices=VoteDecision.choices)
    comment = models.TextField(blank=True)
    voted_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["voted_at"]
        unique_together = [("loan", "voter")]
        verbose_name = "Loan Approval Vote"
        verbose_name_plural = "Loan Approval Votes"

    def __str__(self) -> str:
        return f"{self.loan.loan_number} | {self.voter.member_number}: {self.decision}"


class LoanInstallment(models.Model):
    """Individual scheduled installment row in a loan's repayment schedule."""

    loan = models.ForeignKey(
        LoanApplication,
        on_delete=models.CASCADE,
        related_name="installments",
    )
    installment_number = models.PositiveSmallIntegerField()
    due_date = models.DateField(db_index=True)
    opening_balance = models.DecimalField(max_digits=14, decimal_places=2)
    principal_due = models.DecimalField(max_digits=14, decimal_places=2)
    interest_due = models.DecimalField(max_digits=14, decimal_places=2)
    closing_balance = models.DecimalField(max_digits=14, decimal_places=2)
    penalty_accrued = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )

    principal_paid = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    interest_paid = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    penalty_paid = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    months_overdue = models.PositiveSmallIntegerField(default=0)
    status = models.CharField(
        max_length=15,
        choices=LoanInstallmentStatus.choices,
        default=LoanInstallmentStatus.PENDING,
        db_index=True,
    )
    paid_date = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ["installment_number"]
        unique_together = [("loan", "installment_number")]
        indexes = [
            models.Index(fields=["loan", "status"]),
            models.Index(fields=["status", "due_date"]),
        ]
        verbose_name = "Loan Installment"
        verbose_name_plural = "Loan Installments"

    @property
    def total_due(self) -> Decimal:
        return (self.principal_due + self.interest_due + self.penalty_accrued).quantize(
            Decimal("0.01")
        )

    @property
    def total_paid(self) -> Decimal:
        return (self.principal_paid + self.interest_paid + self.penalty_paid).quantize(
            Decimal("0.01")
        )

    @property
    def unpaid_principal(self) -> Decimal:
        rem = self.principal_due - self.principal_paid
        return rem if rem > ZERO else ZERO

    @property
    def unpaid_interest(self) -> Decimal:
        rem = self.interest_due - self.interest_paid
        return rem if rem > ZERO else ZERO

    @property
    def unpaid_penalty(self) -> Decimal:
        rem = self.penalty_accrued - self.penalty_paid
        return rem if rem > ZERO else ZERO

    @property
    def balance_remaining(self) -> Decimal:
        return (
            self.unpaid_principal + self.unpaid_interest + self.unpaid_penalty
        ).quantize(Decimal("0.01"))

    def __str__(self) -> str:
        return f"{self.loan.loan_number} — Inst #{self.installment_number} (due {self.due_date})"


class LoanRepayment(models.Model):
    """Recorded loan repayment allocated across penalties -> interest -> principal and linked to ledger."""

    receipt_number = models.CharField(max_length=30, unique=True, db_index=True)
    loan = models.ForeignKey(
        LoanApplication,
        on_delete=models.PROTECT,
        related_name="repayments",
    )
    payment_date = models.DateField(default=timezone.localdate, db_index=True)
    total_amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    principal_portion = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    interest_portion = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    penalty_portion = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    payment_method = models.CharField(
        max_length=20,
        choices=PaymentMethod.choices,
        default=PaymentMethod.BANK_DEPOSIT,
    )
    payment_reference = models.CharField(max_length=100, blank=True)
    source = models.CharField(
        max_length=25,
        choices=RepaymentSource.choices,
        default=RepaymentSource.DIRECT_PAYMENT,
    )
    ledger_entry = models.OneToOneField(
        MemberLedgerEntry,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="loan_repayment_record",
    )
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="recorded_loan_repayments",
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
        ordering = ["-payment_date", "-id"]
        verbose_name = "Loan Repayment"
        verbose_name_plural = "Loan Repayments"

    def __str__(self) -> str:
        return f"{self.receipt_number} — {self.loan.loan_number} (Ksh {self.total_amount:,.2f})"


class LoanPenaltyLog(models.Model):
    """
    Immutable per-month audit trail of 5% compounded late installment penalties.

    Each overdue month index (`1, 2, 3, ...`) compounds on top of the unpaid
    principal + unpaid interest + previously accrued unpaid penalties.
    """

    loan = models.ForeignKey(
        LoanApplication,
        on_delete=models.CASCADE,
        related_name="penalty_logs",
    )
    installment = models.ForeignKey(
        LoanInstallment,
        on_delete=models.CASCADE,
        related_name="penalty_logs",
    )
    penalty_month_index = models.PositiveSmallIntegerField(
        help_text="1st, 2nd, 3rd... overdue month for this installment (prevents duplicate charges).",
    )
    assessment_date = models.DateField(default=timezone.localdate)
    compounding_base = models.DecimalField(max_digits=14, decimal_places=2)
    rate_pct = models.DecimalField(max_digits=6, decimal_places=2)
    penalty_amount = models.DecimalField(max_digits=14, decimal_places=2)
    resulting_overdue_balance = models.DecimalField(max_digits=14, decimal_places=2)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="recorded_loan_penalties",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-assessment_date", "installment__installment_number", "penalty_month_index"]
        unique_together = [("installment", "penalty_month_index")]
        verbose_name = "Loan Penalty Log"
        verbose_name_plural = "Loan Penalty Logs"

    def __str__(self) -> str:
        return (
            f"{self.loan.loan_number} Inst #{self.installment.installment_number} "
            f"Month {self.penalty_month_index}: Ksh {self.penalty_amount:,.2f}"
        )
