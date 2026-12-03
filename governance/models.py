"""
Models for G-10 Governance:
- Regular Meeting Roll Call (powers the automatic 3-consecutive-missed-meetings exit trigger)
- Membership Exits (Resignation with 3-month notice via Secretary, Expulsion with 2/3 vote,
  Automatic triggers for 3 months unpaid shares / 3 missed meetings, Death with 100% refund
  less obligations & Next-of-Kin investment share vesting)
- Group Dissolution Calculator & AGM 2/3 + Registrar Approval Plan (proportional share &
  investment refunds)
- Official Member Certificates (dual-signed by Chairperson and Secretary, printable PDF)

All monetary fields strictly use `DecimalField(max_digits=14, decimal_places=2)`.
"""

from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.urls import reverse
from django.utils import timezone

from contributions.models import MemberLedgerEntry, MembershipDefaultFlag, PaymentMethod
from core.models import check_two_thirds_majority, minimum_two_thirds_votes
from core.validators import validate_safe_document_upload
from finance.models import ExpulsionRecommendation
from investments.models import InvestmentProject
from members.models import Member

ZERO = Decimal("0.00")


# =============================================================================
# 1. Regular Meeting Roll Call (Supports Automatic 3-Missed-Meetings Trigger)
# =============================================================================


class AttendanceStatus(models.TextChoices):
    PRESENT = "PRESENT", "Present"
    ABSENT_WITH_APOLOGY = "ABSENT_WITH_APOLOGY", "Absent With Apology"
    ABSENT_WITHOUT_APOLOGY = "ABSENT_WITHOUT_APOLOGY", "Absent Without Apology"


class RegularMeetingRollCall(models.Model):
    """
    Attendance entry for a regular monthly meeting (first Sunday of each month).

    Used to evaluate the constitutional automatic loss-of-membership trigger when
    a member misses 3 consecutive regular meetings (`CONSECUTIVE_ABSENCE_EXPULSION_COUNT`).
    """

    member = models.ForeignKey(
        Member,
        on_delete=models.CASCADE,
        related_name="meeting_roll_calls",
    )
    meeting_date = models.DateField(db_index=True)
    meeting_reference = models.CharField(
        max_length=150,
        help_text="e.g., Regular Meeting — First Sunday Nov 2026.",
    )
    status = models.CharField(
        max_length=25,
        choices=AttendanceStatus.choices,
        default=AttendanceStatus.PRESENT,
        db_index=True,
    )
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="recorded_roll_calls",
    )
    notes = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [("member", "meeting_date")]
        ordering = ["-meeting_date", "member__member_number"]
        verbose_name = "Regular Meeting Attendance"
        verbose_name_plural = "Regular Meeting Attendance"

    @property
    def is_absent(self) -> bool:
        return self.status != AttendanceStatus.PRESENT

    def __str__(self) -> str:
        return f"{self.member.member_number} | {self.meeting_date} — {self.get_status_display()}"


# =============================================================================
# 2. Membership Exits & Refund Settlements
# =============================================================================


class ExitType(models.TextChoices):
    RESIGNATION = "RESIGNATION", "Voluntary Resignation (3-Month Notice)"
    EXPULSION = "EXPULSION", "Expulsion (2/3 General Meeting Vote)"
    AUTO_SHARE_DEFAULT = "AUTO_SHARE_DEFAULT", "Automatic Trigger — 3 Months Unpaid Shares"
    AUTO_MEETING_ABSENCE = "AUTO_MEETING_ABSENCE", "Automatic Trigger — 3 Consecutive Missed Meetings"
    DEATH = "DEATH", "Death of Member (100% Less Obligations & NOK Vesting)"


class ExitStatus(models.TextChoices):
    NOTICE_PENDING = "NOTICE_PENDING", "Notice Period Running (3 Months)"
    TRIGGERED_REVIEW = "TRIGGERED_REVIEW", "Auto-Triggered (Pending Review)"
    APPROVED_FOR_SETTLEMENT = "APPROVED_FOR_SETTLEMENT", "Exit Confirmed (Pending Treasurer Refund)"
    SETTLED = "SETTLED", "Refund Settled & Closed"
    WITHDRAWN = "WITHDRAWN", "Withdrawn / Dismissed"


class MembershipExit(models.Model):
    """
    Unified constitutional membership exit dossier and financial refund settlement record.

    - Resignation: written letter received by Secretary, enforces 3-month notice period, 10% share deduction.
    - Expulsion: requires verified 2/3 majority vote record, 10% share deduction.
    - Automatic triggers: 3 months unpaid shares without valid reason OR 3 consecutive missed regular meetings.
    - Death: 100% shares less obligations paid to Next of Kin / Trustee, plus investment share vesting.
    """

    exit_code = models.CharField(max_length=30, unique=True, db_index=True)
    member = models.ForeignKey(
        Member,
        on_delete=models.PROTECT,
        related_name="exit_records",
    )
    exit_type = models.CharField(
        max_length=25,
        choices=ExitType.choices,
        db_index=True,
    )
    status = models.CharField(
        max_length=25,
        choices=ExitStatus.choices,
        default=ExitStatus.NOTICE_PENDING,
        db_index=True,
    )

    # Resignation 3-month notice via Secretary
    notice_date = models.DateField(null=True, blank=True)
    required_notice_months = models.PositiveSmallIntegerField(default=0)
    effective_date = models.DateField(null=True, blank=True, db_index=True)
    resignation_letter = models.FileField(
        upload_to="governance/resignations/",
        blank=True,
        null=True,
        validators=[validate_safe_document_upload],
        help_text="Written resignation letter submitted to the Secretary.",
    )
    received_by_secretary = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="received_resignation_notices",
    )
    secretary_acknowledged_at = models.DateTimeField(null=True, blank=True)

    # Expulsion 2/3 vote record (optionally linked to finance.ExpulsionRecommendation)
    expulsion_recommendation = models.ForeignKey(
        ExpulsionRecommendation,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="governance_exits",
    )
    meeting_reference = models.CharField(max_length=200, blank=True)
    vote_date = models.DateField(null=True, blank=True)
    total_eligible_members = models.PositiveIntegerField(null=True, blank=True)
    votes_in_favor = models.PositiveIntegerField(null=True, blank=True)
    votes_against = models.PositiveIntegerField(default=0)
    votes_abstained = models.PositiveIntegerField(default=0)

    # Automatic Trigger evidence
    default_flag = models.ForeignKey(
        MembershipDefaultFlag,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="triggered_exits",
    )
    trigger_summary = models.TextField(blank=True)

    # Death & Next-of-Kin Vesting details
    death_date = models.DateField(null=True, blank=True)
    death_certificate_ref = models.CharField(max_length=120, blank=True)
    investment_shares_vested = models.BooleanField(default=False)
    vested_investments_total = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )

    # Refund Calculator Snapshot (exact Decimal)
    gross_shares = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    exit_deduction_pct = models.DecimalField(max_digits=6, decimal_places=2, default=ZERO)
    exit_deduction_amount = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    outstanding_loans = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    unpaid_fines = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    share_penalty_arrears = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    welfare_advances_outstanding = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    total_obligations = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    net_refund_payable = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    member_deficit_owed = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)

    # Confirmation & Treasurer Settlement Audit
    reason_notes = models.TextField(blank=True)
    initiated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="initiated_membership_exits",
    )
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="confirmed_membership_exits",
    )
    confirmed_at = models.DateTimeField(null=True, blank=True)

    settled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="settled_membership_exits",
        help_text="Treasurer who executed the exit refund settlement.",
    )
    settled_date = models.DateField(null=True, blank=True)
    settled_at = models.DateTimeField(null=True, blank=True)
    payee_name = models.CharField(
        max_length=200,
        blank=True,
        help_text="Exiting member, or Next of Kin / Trustee upon death.",
    )
    payout_method = models.CharField(
        max_length=20,
        choices=PaymentMethod.choices,
        default=PaymentMethod.EFT,
        blank=True,
    )
    payout_reference = models.CharField(max_length=100, blank=True)
    share_closure_ledger_entry = models.OneToOneField(
        MemberLedgerEntry,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="exit_share_closure_record",
    )
    refund_ledger_entry = models.OneToOneField(
        MemberLedgerEntry,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="exit_refund_payout_record",
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = "Membership Exit"
        verbose_name_plural = "Membership Exits"

    def get_absolute_url(self) -> str:
        return reverse("governance:exit_detail", kwargs={"pk": self.pk})

    @property
    def meets_two_thirds_rule(self) -> bool:
        if self.total_eligible_members is None or self.votes_in_favor is None:
            return False
        return check_two_thirds_majority(self.votes_in_favor, self.total_eligible_members)

    @property
    def required_votes(self) -> int:
        if not self.total_eligible_members:
            return 0
        return minimum_two_thirds_votes(self.total_eligible_members)

    @property
    def status_badge_class(self) -> str:
        return {
            ExitStatus.NOTICE_PENDING: "info text-dark",
            ExitStatus.TRIGGERED_REVIEW: "warning text-dark",
            ExitStatus.APPROVED_FOR_SETTLEMENT: "primary",
            ExitStatus.SETTLED: "success",
            ExitStatus.WITHDRAWN: "secondary",
        }.get(self.status, "secondary")

    def __str__(self) -> str:
        return f"{self.exit_code} — {self.member.member_number} ({self.get_exit_type_display()})"


# =============================================================================
# 3. Group Dissolution Calculator & AGM 2/3 + Registrar Plan
# =============================================================================


class DissolutionStatus(models.TextChoices):
    DRAFT = "DRAFT", "Draft Dissolution Schedule"
    AGM_APPROVED = "AGM_APPROVED", "AGM 2/3 Passed (Pending Registrar Submission)"
    SUBMITTED_TO_REGISTRAR = "SUBMITTED_TO_REGISTRAR", "Submitted to Registrar of Societies"
    REGISTRAR_APPROVED = "REGISTRAR_APPROVED", "Registrar Approved (Ready to Settle)"
    EXECUTED = "EXECUTED", "Dissolution Settled & Completed"
    CANCELLED = "CANCELLED", "Cancelled"


class DissolutionPlan(models.Model):
    """
    Constitutional group dissolution plan & proportional share/investment refund calculator.

    Strict constitutional gates:
    - May ONLY be passed at an Annual General Meeting (AGM) by a 2/3 majority vote.
    - Requires formal Registrar of Societies approval before final execution.
    - Refunds member shares AND investment project holdings strictly in proportion.
    """

    plan_code = models.CharField(max_length=30, unique=True, db_index=True)
    title = models.CharField(max_length=200)
    as_of_date = models.DateField(default=timezone.localdate)
    status = models.CharField(
        max_length=25,
        choices=DissolutionStatus.choices,
        default=DissolutionStatus.DRAFT,
        db_index=True,
    )

    # AGM-Only 2/3 Majority Vote Record
    is_agm = models.BooleanField(
        default=True,
        help_text="Constitution: Dissolution may ONLY occur at an Annual General Meeting (AGM).",
    )
    agm_meeting_reference = models.CharField(max_length=200, blank=True)
    agm_date = models.DateField(null=True, blank=True)
    total_eligible_members = models.PositiveIntegerField(null=True, blank=True)
    votes_in_favor = models.PositiveIntegerField(null=True, blank=True)
    votes_against = models.PositiveIntegerField(default=0)
    votes_abstained = models.PositiveIntegerField(default=0)

    # Registrar of Societies Submission & Approval
    registrar_submitted_date = models.DateField(null=True, blank=True)
    registrar_submission_reference = models.CharField(max_length=150, blank=True)
    registrar_submission_document = models.FileField(
        upload_to="governance/dissolution/submissions/",
        blank=True,
        null=True,
        validators=[validate_safe_document_upload],
        help_text="Uploaded dissolution resolution & application submitted to the Registrar of Societies.",
    )
    registrar_approved = models.BooleanField(default=False)
    registrar_reference = models.CharField(max_length=150, blank=True)
    registrar_approval_date = models.DateField(null=True, blank=True)
    registrar_approval_document = models.FileField(
        upload_to="governance/dissolution/approvals/",
        blank=True,
        null=True,
        validators=[validate_safe_document_upload],
        help_text="Uploaded stamped dissolution approval letter from the Registrar of Societies.",
    )
    cancellation_reason = models.TextField(blank=True)
    cancelled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="cancelled_dissolution_plans",
    )
    cancelled_at = models.DateTimeField(null=True, blank=True)

    # Distributable Pools & Totals (exact Decimal)
    total_member_shares_basis = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    distributable_share_pool = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    total_investments_basis = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    distributable_investments_pool = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    total_obligations_deducted = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    total_net_payout = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_dissolution_plans",
    )
    executed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="executed_dissolution_plans",
    )
    executed_at = models.DateTimeField(null=True, blank=True)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = "Dissolution Plan"
        verbose_name_plural = "Dissolution Plans"

    def get_absolute_url(self) -> str:
        return reverse("governance:dissolution_detail", kwargs={"pk": self.pk})

    @property
    def meets_two_thirds_rule(self) -> bool:
        if not self.is_agm or self.total_eligible_members is None or self.votes_in_favor is None:
            return False
        return check_two_thirds_majority(self.votes_in_favor, self.total_eligible_members)

    @property
    def status_badge_class(self) -> str:
        return {
            DissolutionStatus.DRAFT: "warning text-dark",
            DissolutionStatus.AGM_APPROVED: "info text-dark",
            DissolutionStatus.SUBMITTED_TO_REGISTRAR: "warning text-dark",
            DissolutionStatus.REGISTRAR_APPROVED: "primary",
            DissolutionStatus.EXECUTED: "success",
            DissolutionStatus.CANCELLED: "secondary",
        }.get(self.status, "secondary")

    def __str__(self) -> str:
        return f"{self.plan_code} — {self.title} ({self.get_status_display()})"


class DissolutionProjectPool(models.Model):
    """Realized / distributable liquidation pool per InvestmentProject in a DissolutionPlan."""

    plan = models.ForeignKey(
        DissolutionPlan,
        on_delete=models.CASCADE,
        related_name="project_pools",
    )
    project = models.ForeignKey(
        InvestmentProject,
        on_delete=models.PROTECT,
        related_name="dissolution_pools",
    )
    total_contributed_basis = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    distributable_amount = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)

    class Meta:
        unique_together = [("plan", "project")]
        verbose_name = "Dissolution Project Pool"
        verbose_name_plural = "Dissolution Project Pools"

    def __str__(self) -> str:
        return f"{self.plan.plan_code} — {self.project.project_code}: Ksh {self.distributable_amount:,.2f}"


class DissolutionMemberPayout(models.Model):
    """Proportional share + investment dissolution payout row for each member / vested estate."""

    plan = models.ForeignKey(
        DissolutionPlan,
        on_delete=models.CASCADE,
        related_name="member_payouts",
    )
    member = models.ForeignKey(
        Member,
        on_delete=models.PROTECT,
        related_name="dissolution_payouts",
    )
    recipient_label = models.CharField(
        max_length=255,
        help_text="Member name, or vested Next of Kin / Trustee label for deceased members.",
    )
    member_shares_basis = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    share_proportion_pct = models.DecimalField(max_digits=7, decimal_places=4, default=ZERO)
    proportional_share_refund = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)

    member_investments_basis = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    proportional_investment_refund = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    gross_dissolution_refund = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    obligations_deducted = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    net_dissolution_payout = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    is_paid = models.BooleanField(default=False)
    paid_date = models.DateField(null=True, blank=True)
    ledger_entry = models.OneToOneField(
        MemberLedgerEntry,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="dissolution_payout_record",
    )

    class Meta:
        unique_together = [("plan", "member")]
        ordering = ["-gross_dissolution_refund", "member__member_number"]
        verbose_name = "Dissolution Member Payout"
        verbose_name_plural = "Dissolution Member Payouts"

    def __str__(self) -> str:
        return (
            f"{self.plan.plan_code} — {self.member.member_number}: "
            f"Net Ksh {self.net_dissolution_payout:,.2f}"
        )


# =============================================================================
# 4. Official Member Certificate (Dual-Signed by Chairperson and Secretary)
# =============================================================================


class CertificateStatus(models.TextChoices):
    PENDING_SIGNATURES = "PENDING_SIGNATURES", "Pending Signatures"
    PARTIALLY_SIGNED = "PARTIALLY_SIGNED", "Partially Signed (Awaiting Co-Signature)"
    ISSUED = "ISSUED", "Issued (Signed by Chairperson & Secretary)"
    REVOKED = "REVOKED", "Revoked"


class MemberCertificate(models.Model):
    """
    Official G-10 Self Help Group Membership Certificate signed by BOTH
    the Chairperson and the Secretary, downloadable as a landscape A4 PDF.
    """

    certificate_number = models.CharField(max_length=30, unique=True, db_index=True)
    member = models.ForeignKey(
        Member,
        on_delete=models.PROTECT,
        related_name="certificates",
    )
    issue_date = models.DateField(default=timezone.localdate)
    shares_snapshot = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    status = models.CharField(
        max_length=25,
        choices=CertificateStatus.choices,
        default=CertificateStatus.PENDING_SIGNATURES,
        db_index=True,
    )

    # Dual Officer Sign-Off (Chairperson + Secretary)
    chairperson_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="chair_signed_certificates",
    )
    chairperson_name = models.CharField(max_length=200, blank=True)
    chairperson_signed_at = models.DateTimeField(null=True, blank=True)

    secretary_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="secretary_signed_certificates",
    )
    secretary_name = models.CharField(max_length=200, blank=True)
    secretary_signed_at = models.DateTimeField(null=True, blank=True)

    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-issue_date", "-id"]
        verbose_name = "Member Certificate"
        verbose_name_plural = "Member Certificates"

    def get_absolute_url(self) -> str:
        return reverse("governance:certificate_detail", kwargs={"pk": self.pk})

    @property
    def is_chairperson_signed(self) -> bool:
        return self.chairperson_signed_at is not None

    @property
    def is_secretary_signed(self) -> bool:
        return self.secretary_signed_at is not None

    @property
    def is_fully_signed(self) -> bool:
        return self.is_chairperson_signed and self.is_secretary_signed

    @property
    def status_badge_class(self) -> str:
        return {
            CertificateStatus.PENDING_SIGNATURES: "secondary",
            CertificateStatus.PARTIALLY_SIGNED: "warning text-dark",
            CertificateStatus.ISSUED: "success",
            CertificateStatus.REVOKED: "danger",
        }.get(self.status, "secondary")

    def clean(self):
        super().clean()
        if self.status == CertificateStatus.ISSUED and not self.is_fully_signed:
            raise ValidationError(
                "A Member Certificate cannot be ISSUED until signed by BOTH Chairperson and Secretary."
            )

    def __str__(self) -> str:
        return f"{self.certificate_number} — {self.member.full_name} ({self.get_status_display()})"


# Re-export Corporate Governance models (Office Bearers, AGM Elections, Handovers,
# Audit Committees, Audit Reports & Findings, and Constitution Amendment Tracking)
from governance.leadership_models import (  # noqa: E402, F401
    AGMElection,
    AGMElectionStatus,
    AmendmentProposalStatus,
    AuditCommittee,
    AuditCommitteeApprovalVote,
    AuditCommitteeMember,
    AuditCommitteeRole,
    AuditCommitteeStatus,
    AuditCommitteeVoteDecision,
    AuditFinding,
    AuditOpinion,
    AuditReport,
    AuditReportStatus,
    ConstitutionAmendmentProposal,
    ElectionBallot,
    ElectionCandidate,
    FindingSeverity,
    FindingStatus,
    HandoverChecklistItem,
    HandoverStatus,
    OfficeBearerTerm,
    OfficerHandover,
    OfficeTitle,
    TermStatus,
)
