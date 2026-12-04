"""
Models for constitutional Fines (raised by Chief Whip, collected by Treasurer)
and Discipline Tracking:
- Loan arrears > 6 months flagged for AGM deduction from shares
- Member suspensions with reinstatement rules
- Expulsion recommendations requiring a 2/3 vote record

All monetary fields strictly use `DecimalField(max_digits=14, decimal_places=2)`
and every fine amount is read dynamically from `core.ConstitutionSetting`.
"""

from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.urls import reverse
from django.utils import timezone

from contributions.models import ContributionReceipt, MemberLedgerEntry, PaymentMethod
from core.constants import ConstitutionKey, RecordSource
from core.models import check_two_thirds_majority, minimum_two_thirds_votes
from loans.models import LoanApplication, LoanRepayment
from members.models import Member

ZERO = Decimal("0.00")


class FineType(models.TextChoices):
    """Constitutional fines whose Ksh amounts come exclusively from ConstitutionSetting."""

    LATENESS = "LATENESS", "Meeting Lateness"
    ABSENT_WITH_APOLOGY = "ABSENT_WITH_APOLOGY", "Absence With Apology"
    ABSENT_WITHOUT_APOLOGY = "ABSENT_WITHOUT_APOLOGY", "Absence Without Apology"
    DRUNK_AND_DISORDERLY = "DRUNK_AND_DISORDERLY", "Drunk and Disorderly"
    MONTHLY_SHARE_DEFAULT = "MONTHLY_SHARE_DEFAULT", "Monthly Share Default"


# Maps each FineType to its authoritative `ConstitutionKey`
FINE_TYPE_SETTING_KEY_MAP: dict[str, str] = {
    FineType.LATENESS: ConstitutionKey.FINE_LATENESS,
    FineType.ABSENT_WITH_APOLOGY: ConstitutionKey.FINE_ABSENT_WITH_APOLOGY,
    FineType.ABSENT_WITHOUT_APOLOGY: ConstitutionKey.FINE_ABSENT_WITHOUT_APOLOGY,
    FineType.DRUNK_AND_DISORDERLY: ConstitutionKey.FINE_DRUNK_AND_DISORDERLY,
    FineType.MONTHLY_SHARE_DEFAULT: ConstitutionKey.FINE_MONTHLY_SHARE_DEFAULT,
}


class FineStatus(models.TextChoices):
    UNPAID = "UNPAID", "Unpaid"
    PARTIAL = "PARTIAL", "Partially Paid"
    PAID = "PAID", "Paid"
    WAIVED = "WAIVED", "Waived"


class AGMArrearsFlagStatus(models.TextChoices):
    FLAGGED = "FLAGGED", "Flagged for AGM Share Deduction"
    DEDUCTED_AT_AGM = "DEDUCTED_AT_AGM", "Deducted from Shares at AGM"
    RESOLVED = "RESOLVED", "Resolved by Payment"


class SuspensionReason(models.TextChoices):
    SHARE_ARREARS = "SHARE_ARREARS", "Monthly Share Arrears"
    LOAN_DEFAULT = "LOAN_DEFAULT", "Loan Default / Prolonged Arrears"
    MISCONDUCT = "MISCONDUCT", "Disorderly Conduct / Misconduct"
    UNPAID_FINES = "UNPAID_FINES", "Unpaid Constitutional Fines"
    CONSECUTIVE_ABSENCES = "CONSECUTIVE_ABSENCES", "Consecutive Meeting Absences"
    OTHER = "OTHER", "Other Constitutional Breach"


class SuspensionStatus(models.TextChoices):
    ACTIVE = "ACTIVE", "Active Suspension"
    LIFTED = "LIFTED", "Lifted (Reinstated)"
    ESCALATED = "ESCALATED", "Escalated to Expulsion"


class ExpulsionGrounds(models.TextChoices):
    MISCONDUCT = "MISCONDUCT", "Gross Misconduct / Drunk & Disorderly"
    SHARE_DEFAULT_3MO = "SHARE_DEFAULT_3MO", "Non-Payment of Monthly Shares for 3 Months Without Valid Reason"
    CONSECUTIVE_ABSENCES_3X = "CONSECUTIVE_ABSENCES_3X", "Absence from 3 Consecutive Regular Meetings"
    PROLONGED_LOAN_DEFAULT = "PROLONGED_LOAN_DEFAULT", "Prolonged Loan Default (>6 Months)"


class ExpulsionStatus(models.TextChoices):
    RECOMMENDED = "RECOMMENDED", "Recommended (Pending 2/3 Vote)"
    PASSED = "PASSED", "2/3 Vote Passed (Ready to Enact)"
    FAILED = "FAILED", "2/3 Vote Failed (Dismissed)"
    ENACTED = "ENACTED", "Expulsion Enacted"


class Fine(models.Model):
    """
    Constitutional fine raised by the Chief Whip and collected by the Treasurer.

    Amount is snapshotted from `core.ConstitutionSetting` when raised so
    historical fines remain immutable even if future 2/3 amendments change rates.
    """

    fine_number = models.CharField(max_length=30, unique=True, db_index=True)
    member = models.ForeignKey(
        Member,
        on_delete=models.PROTECT,
        related_name="fines",
    )
    fine_type = models.CharField(
        max_length=30,
        choices=FineType.choices,
        db_index=True,
    )
    amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    amount_paid = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=ZERO,
    )
    incident_date = models.DateField(default=timezone.localdate, db_index=True)
    meeting_reference = models.CharField(
        max_length=150,
        blank=True,
        help_text="Meeting or period reference (e.g. Regular Meeting — Nov 2026).",
    )
    description = models.TextField(blank=True)
    status = models.CharField(
        max_length=15,
        choices=FineStatus.choices,
        default=FineStatus.UNPAID,
        db_index=True,
    )
    raised_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="raised_fines",
        help_text="Chief Whip who raised this fine.",
    )
    charge_ledger_entry = models.OneToOneField(
        MemberLedgerEntry,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="fine_charge_record",
    )
    paid_at = models.DateTimeField(null=True, blank=True)
    data_source = models.CharField(
        max_length=15,
        choices=RecordSource.choices,
        default=RecordSource.LIVE,
        db_index=True,
    )
    import_batch_id = models.PositiveIntegerField(null=True, blank=True, db_index=True)
    backdate_reason = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-incident_date", "-id"]
        indexes = [
            models.Index(fields=["member", "status"]),
            models.Index(fields=["status", "incident_date"]),
        ]
        verbose_name = "Constitutional Fine"
        verbose_name_plural = "Constitutional Fines"

    def get_absolute_url(self) -> str:
        return reverse("finance:fine_detail", kwargs={"pk": self.pk})

    @property
    def balance_outstanding(self) -> Decimal:
        if self.status == FineStatus.WAIVED:
            return ZERO
        rem = self.amount - self.amount_paid
        return rem if rem > ZERO else ZERO

    @property
    def status_badge_class(self) -> str:
        return {
            FineStatus.UNPAID: "danger",
            FineStatus.PARTIAL: "warning text-dark",
            FineStatus.PAID: "success",
            FineStatus.WAIVED: "secondary",
        }.get(self.status, "secondary")

    def __str__(self) -> str:
        return f"{self.fine_number} — {self.member.member_number} ({self.get_fine_type_display()}: Ksh {self.amount:,.2f})"


class FinePayment(models.Model):
    """Treasurer collection receipt for a constitutional fine, linked to MemberLedgerEntry."""

    receipt_number = models.CharField(max_length=30, unique=True, db_index=True)
    fine = models.ForeignKey(
        Fine,
        on_delete=models.PROTECT,
        related_name="payments",
    )
    amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    payment_date = models.DateField(default=timezone.localdate, db_index=True)
    payment_method = models.CharField(
        max_length=20,
        choices=PaymentMethod.choices,
        default=PaymentMethod.BANK_DEPOSIT,
    )
    payment_reference = models.CharField(max_length=100, blank=True)
    collected_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="collected_fine_payments",
        help_text="Treasurer who collected this payment.",
    )
    ledger_entry = models.OneToOneField(
        MemberLedgerEntry,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="fine_payment_record",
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
        verbose_name = "Fine Payment"
        verbose_name_plural = "Fine Payments"

    def __str__(self) -> str:
        return f"{self.receipt_number} — {self.fine.fine_number} (Ksh {self.amount:,.2f})"


class AGMArrearsFlag(models.Model):
    """
    Tracks loans with arrears exceeding the constitutional threshold (6 months),
    flagged for deduction from the member's shares at the Annual General Meeting.
    """

    member = models.ForeignKey(
        Member,
        on_delete=models.PROTECT,
        related_name="agm_arrears_flags",
    )
    loan = models.ForeignKey(
        LoanApplication,
        on_delete=models.PROTECT,
        related_name="agm_arrears_flags",
    )
    months_overdue = models.PositiveSmallIntegerField()
    arrears_amount = models.DecimalField(max_digits=14, decimal_places=2)
    member_shares_snapshot = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    deducted_amount = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    status = models.CharField(
        max_length=20,
        choices=AGMArrearsFlagStatus.choices,
        default=AGMArrearsFlagStatus.FLAGGED,
        db_index=True,
    )
    agm_reference = models.CharField(max_length=150, blank=True)
    agm_date = models.DateField(null=True, blank=True)
    share_deduction_ledger_entry = models.OneToOneField(
        MemberLedgerEntry,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="agm_share_deduction_flag",
    )
    loan_repayment = models.OneToOneField(
        LoanRepayment,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="agm_arrears_flag",
    )
    flagged_at = models.DateTimeField(auto_now_add=True)
    executed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="executed_agm_deductions",
    )
    executed_at = models.DateTimeField(null=True, blank=True)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["-flagged_at"]
        verbose_name = "AGM Loan Arrears Flag (>6 Months)"
        verbose_name_plural = "AGM Loan Arrears Flags (>6 Months)"

    @property
    def planned_deduction_amount(self) -> Decimal:
        """Maximum amount deductible from the member's available shares."""
        return min(self.arrears_amount, max(ZERO, self.member_shares_snapshot)).quantize(
            Decimal("0.01")
        )

    def __str__(self) -> str:
        return (
            f"{self.member.member_number} | {self.loan.loan_number} "
            f"({self.months_overdue}m overdue — {self.get_status_display()})"
        )


class MemberSuspension(models.Model):
    """
    Formal disciplinary suspension of a member.

    While ACTIVE, the member's status is `SUSPENDED` (blocking new loans and voting)
    until lifted under constitutional reinstatement rules or escalated to expulsion.
    """

    member = models.ForeignKey(
        Member,
        on_delete=models.PROTECT,
        related_name="suspensions",
    )
    reason_category = models.CharField(
        max_length=25,
        choices=SuspensionReason.choices,
    )
    reason_details = models.TextField()
    start_date = models.DateField(default=timezone.localdate)
    end_date = models.DateField(
        null=True,
        blank=True,
        help_text="Scheduled end date (leave blank for indefinite suspension pending clearance).",
    )
    reinstatement_conditions = models.TextField(
        blank=True,
        help_text="Conditions required before suspension may be lifted (e.g. clear all fines/arrears).",
    )
    require_fines_cleared = models.BooleanField(
        default=True,
        help_text="If checked, member must have Ksh 0.00 unpaid fines before reinstatement.",
    )
    status = models.CharField(
        max_length=15,
        choices=SuspensionStatus.choices,
        default=SuspensionStatus.ACTIVE,
        db_index=True,
    )
    issued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="issued_suspensions",
    )
    lifted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lifted_suspensions",
    )
    lifted_at = models.DateTimeField(null=True, blank=True)
    lift_notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-start_date", "-id"]
        verbose_name = "Member Suspension"
        verbose_name_plural = "Member Suspensions"

    def __str__(self) -> str:
        return f"Suspension — {self.member.member_number} ({self.get_status_display()})"


class ExpulsionRecommendation(models.Model):
    """
    Disciplinary expulsion recommendation requiring a verified 2/3 majority vote record.

    Upon enactment, sets member status to `EXPELLED` and snapshots the constitutional
    10% share deduction (`EXIT_SHARE_DEDUCTION_PCT`) for Treasurer exit refund settlement.
    """

    case_number = models.CharField(max_length=30, unique=True, db_index=True)
    member = models.ForeignKey(
        Member,
        on_delete=models.PROTECT,
        related_name="expulsion_recommendations",
    )
    grounds = models.CharField(max_length=30, choices=ExpulsionGrounds.choices)
    summary_of_charges = models.TextField()
    related_suspension = models.ForeignKey(
        MemberSuspension,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="expulsion_recommendations",
    )
    recommended_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="recommended_expulsions",
    )
    recommendation_date = models.DateField(default=timezone.localdate)
    status = models.CharField(
        max_length=15,
        choices=ExpulsionStatus.choices,
        default=ExpulsionStatus.RECOMMENDED,
        db_index=True,
    )

    # 2/3 Majority Vote Record
    meeting_reference = models.CharField(max_length=200, blank=True)
    vote_date = models.DateField(null=True, blank=True)
    total_eligible_members = models.PositiveIntegerField(null=True, blank=True)
    votes_for_expulsion = models.PositiveIntegerField(null=True, blank=True)
    votes_against = models.PositiveIntegerField(default=0)
    votes_abstained = models.PositiveIntegerField(default=0)
    vote_recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="recorded_expulsion_votes",
    )
    vote_recorded_at = models.DateTimeField(null=True, blank=True)
    vote_notes = models.TextField(blank=True)

    # Enactment & Constitutional 10% Deduction Preview
    enacted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="enacted_expulsions",
    )
    enacted_at = models.DateTimeField(null=True, blank=True)
    gross_shares_snapshot = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    exit_deduction_pct_snapshot = models.DecimalField(
        max_digits=6, decimal_places=2, default=ZERO
    )
    exit_deduction_amount = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    outstanding_obligations_snapshot = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    estimated_net_refund = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-recommendation_date", "-id"]
        verbose_name = "Expulsion Recommendation"
        verbose_name_plural = "Expulsion Recommendations"

    def get_absolute_url(self) -> str:
        return reverse("finance:expulsion_detail", kwargs={"pk": self.pk})

    @property
    def meets_two_thirds_rule(self) -> bool:
        if self.total_eligible_members is None or self.votes_for_expulsion is None:
            return False
        return check_two_thirds_majority(
            self.votes_for_expulsion, self.total_eligible_members
        )

    @property
    def required_votes(self) -> int:
        if not self.total_eligible_members:
            return 0
        return minimum_two_thirds_votes(self.total_eligible_members)

    @property
    def vote_percentage(self) -> Decimal:
        if not self.total_eligible_members or self.votes_for_expulsion is None:
            return ZERO
        pct = (Decimal(self.votes_for_expulsion) * Decimal("100")) / Decimal(
            self.total_eligible_members
        )
        return pct.quantize(Decimal("0.01"))

    def clean(self):
        super().clean()
        if self.total_eligible_members is not None and self.votes_for_expulsion is not None:
            if self.total_eligible_members <= 0:
                raise ValidationError(
                    {"total_eligible_members": "Eligible members must be at least 1."}
                )
            cast = self.votes_for_expulsion + self.votes_against + self.votes_abstained
            if cast > self.total_eligible_members:
                raise ValidationError(
                    "Total votes cast (for + against + abstained) cannot exceed eligible members."
                )

    def __str__(self) -> str:
        return f"{self.case_number} — {self.member.member_number} ({self.get_status_display()})"


# =============================================================================
# 5. Annual Dividend Engine (Pool = Penalties + Loan Interest, Arrears Offsets & Payouts)
# =============================================================================


class DividendCycleStatus(models.TextChoices):
    DRAFT = "DRAFT", "Draft Schedule (Pending AGM Approval)"
    APPROVED = "APPROVED", "Approved at AGM (Pending Payout)"
    PAID = "PAID", "Paid Out & Offsets Applied"
    CANCELLED = "CANCELLED", "Cancelled"


class DividendOffsetType(models.TextChoices):
    AGM_OVER6M_SHARE_DEDUCTION = (
        "AGM_OVER6M_SHARE_DEDUCTION",
        "AGM >6-Month Loan Arrears Share Deduction",
    )
    DIVIDEND_LOAN_OFFSET = "DIVIDEND_LOAN_OFFSET", "Dividend Offset — Loan Arrears"
    DIVIDEND_SHARE_ARREARS_OFFSET = (
        "DIVIDEND_SHARE_ARREARS_OFFSET",
        "Dividend Offset — Share & Penalty Arrears",
    )


class DividendCycle(models.Model):
    """
    Annual Dividend Schedule & Payout Cycle for a financial year.

    Constitutional rules:
    - Pool = realized penalties (loan late penalties + share default penalties + fines)
      + realized loan interest collected during the financial year.
    - Distributed proportionally based on each member's share contributions made in that year.
    - Before payout: >6-month loan arrears are deducted from shares at the AGM, and
      remaining loan & share arrears are offset against the member's gross dividend.
    """

    cycle_code = models.CharField(max_length=30, unique=True, db_index=True)
    financial_year = models.PositiveIntegerField(db_index=True)
    period_start = models.DateField()
    period_end = models.DateField()
    as_of_date = models.DateField(default=timezone.localdate)

    # Dividend Pool Breakdown (exact Decimal)
    loan_interest_pool = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    loan_penalties_pool = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    share_default_penalties_pool = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    fines_pool = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    total_penalties_pool = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    total_dividend_pool = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)

    # Basis & Schedule Totals
    total_year_share_contributions = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    total_gross_dividends = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    total_agm_share_deductions = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    total_loan_arrears_offset = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    total_share_arrears_offset = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    total_net_payout = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)

    status = models.CharField(
        max_length=15,
        choices=DividendCycleStatus.choices,
        default=DividendCycleStatus.DRAFT,
        db_index=True,
    )

    # Preparation, AGM Approval & Treasurer Payout Audit
    generated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="generated_dividend_cycles",
    )
    agm_meeting_reference = models.CharField(
        max_length=200,
        blank=True,
        help_text="AGM meeting title / minutes reference approving this dividend schedule.",
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_dividend_cycles",
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    approval_notes = models.TextField(blank=True)

    paid_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="paid_dividend_cycles",
        help_text="Treasurer who executed AGM deductions, arrears offsets & net dividend payouts.",
    )
    paid_at = models.DateTimeField(null=True, blank=True)
    payout_date = models.DateField(null=True, blank=True)
    payout_method = models.CharField(
        max_length=20,
        choices=PaymentMethod.choices,
        default=PaymentMethod.EFT,
        blank=True,
    )
    payout_reference = models.CharField(max_length=100, blank=True)
    payout_notes = models.TextField(blank=True)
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
        ordering = ["-financial_year", "-id"]
        verbose_name = "Annual Dividend Cycle"
        verbose_name_plural = "Annual Dividend Cycles"

    def get_absolute_url(self) -> str:
        return reverse("finance:dividend_detail", kwargs={"pk": self.pk})

    @property
    def total_offsets_applied(self) -> Decimal:
        return (self.total_loan_arrears_offset + self.total_share_arrears_offset).quantize(
            Decimal("0.01")
        )

    @property
    def status_badge_class(self) -> str:
        return {
            DividendCycleStatus.DRAFT: "warning text-dark",
            DividendCycleStatus.APPROVED: "primary",
            DividendCycleStatus.PAID: "success",
            DividendCycleStatus.CANCELLED: "secondary",
        }.get(self.status, "secondary")

    def __str__(self) -> str:
        return f"{self.cycle_code} — FY {self.financial_year} ({self.get_status_display()})"


class DividendAllocation(models.Model):
    """Per-member row in an Annual Dividend Schedule & Payout Record."""

    cycle = models.ForeignKey(
        DividendCycle,
        on_delete=models.CASCADE,
        related_name="allocations",
    )
    member = models.ForeignKey(
        Member,
        on_delete=models.PROTECT,
        related_name="dividend_allocations",
    )
    year_share_contributions = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    contribution_weight_pct = models.DecimalField(
        max_digits=7, decimal_places=4, default=ZERO
    )
    gross_dividend = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)

    # AGM >6-month share deduction & dividend arrears offsets
    agm_over6m_share_deduction = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=ZERO,
        help_text="Loan arrears >6 months deducted from member's shares at the AGM.",
    )
    loan_arrears_before_offset = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    share_arrears_before_offset = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    loan_arrears_offset = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    share_arrears_offset = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    net_payout_amount = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)

    # Payout Record Audit
    is_paid = models.BooleanField(default=False, db_index=True)
    paid_date = models.DateField(null=True, blank=True)
    payout_receipt_number = models.CharField(max_length=30, blank=True, db_index=True)
    payout_ledger_entry = models.OneToOneField(
        MemberLedgerEntry,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="dividend_payout_record",
    )
    notes = models.TextField(blank=True)

    class Meta:
        unique_together = [("cycle", "member")]
        ordering = ["-gross_dividend", "member__member_number"]
        verbose_name = "Dividend Schedule Allocation"
        verbose_name_plural = "Dividend Schedule Allocations"

    @property
    def total_dividend_offsets(self) -> Decimal:
        return (self.loan_arrears_offset + self.share_arrears_offset).quantize(Decimal("0.01"))

    def __str__(self) -> str:
        return (
            f"{self.cycle.cycle_code} — {self.member.member_number}: "
            f"Gross Ksh {self.gross_dividend:,.2f} / Net Ksh {self.net_payout_amount:,.2f}"
        )


class DividendOffsetRecord(models.Model):
    """Immutable audit record of each AGM share deduction or dividend arrears offset executed at payout."""

    allocation = models.ForeignKey(
        DividendAllocation,
        on_delete=models.CASCADE,
        related_name="offset_records",
    )
    offset_type = models.CharField(
        max_length=35,
        choices=DividendOffsetType.choices,
        db_index=True,
    )
    amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    loan = models.ForeignKey(
        LoanApplication,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="dividend_offset_records",
    )
    loan_repayment = models.ForeignKey(
        LoanRepayment,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="dividend_offset_records",
    )
    agm_arrears_flag = models.ForeignKey(
        AGMArrearsFlag,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="dividend_offset_records",
    )
    contribution_receipt = models.ForeignKey(
        ContributionReceipt,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="dividend_offset_records",
    )
    description = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]
        verbose_name = "Dividend Arrears Offset Record"
        verbose_name_plural = "Dividend Arrears Offset Records"

    def __str__(self) -> str:
        return f"{self.get_offset_type_display()} — Ksh {self.amount:,.2f}"


# Re-export General Ledger, Signatory Vouchers, Petty Cash & Bank Reconciliation models
from finance.accounting_models import (  # noqa: E402, F401
    AccountType,
    BankReconciliation,
    BankReconciliationItem,
    BankReconciliationItemType,
    BankReconciliationStatus,
    GLAccount,
    GLAccountCode,
    JournalEntry,
    JournalLine,
    MainBankSignatory,
    NormalBalance,
    OperatingTransaction,
    OperatingTransactionType,
    PaymentVoucher,
    PaymentVoucherApproval,
    PaymentVoucherStatus,
    PettyCashTransaction,
    PettyCashType,
    SignatorySeat,
    VoucherApprovalDecision,
)
