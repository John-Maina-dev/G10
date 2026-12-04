"""
Corporate Governance Models for G-10 Self Help Group:
- Office Bearer Records (2-year renewable tenure read from `ConstitutionKey.OFFICER_TERM_YEARS`)
- AGM Elections (Nominations, Active Member Ballots / Tally, Declaration & 2-Year Induction)
- Officer Handover Records & Office-Specific Verification Checklists
- Audit Committee (Formed strictly by Chairperson, Approved by Members via majority vote)
- Audit Report Uploads & Structured Audit Findings Tracker
- Constitution Amendment Proposals (2/3 Vote -> Submission & Approval by Registrar of Societies -> Live Enactment)
"""

from datetime import date

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.urls import reverse
from django.utils import timezone

from core.constants import RecordSource
from core.models import (
    ConstitutionSetting,
    ConstitutionSettingHistory,
    check_two_thirds_majority,
    minimum_two_thirds_votes,
)
from core.validators import validate_safe_document_upload
from members.models import Member


# =============================================================================
# 1. Office Bearer Records (2-Year Tenure) & AGM Elections
# =============================================================================


class OfficeTitle(models.TextChoices):
    """Constitutional elected offices of G-10 Self Help Group."""

    CHAIRPERSON = "CHAIRPERSON", "Chairperson"
    SECRETARY = "SECRETARY", "Secretary"
    TREASURER = "TREASURER", "Treasurer"
    CHIEF_WHIP = "CHIEF_WHIP", "Chief Whip"


class TermStatus(models.TextChoices):
    ACTIVE = "ACTIVE", "Active Term"
    COMPLETED = "COMPLETED", "Term Completed"
    RESIGNED = "RESIGNED", "Resigned From Office"
    REMOVED = "REMOVED", "Removed From Office"
    DISSOLVED = "DISSOLVED", "Ended Upon Group Dissolution"


class AGMElectionStatus(models.TextChoices):
    NOMINATIONS_OPEN = "NOMINATIONS_OPEN", "Nominations Open"
    VOTING_OPEN = "VOTING_OPEN", "AGM Voting Open"
    RESULTS_DECLARED = "RESULTS_DECLARED", "Results Declared (Pending Induction)"
    INDUCTED = "INDUCTED", "Winners Inducted (Terms Active)"
    CANCELLED = "CANCELLED", "Cancelled"


class AGMElection(models.Model):
    """
    Annual General Meeting (AGM) election cycle for G-10 office bearers.

    Per constitution: officers serve a renewable term of `OFFICER_TERM_YEARS` (2 years)
    and are elected at the AGM (held no later than the 4th week of November).
    """

    election_code = models.CharField(max_length=30, unique=True, db_index=True)
    title = models.CharField(max_length=200)
    financial_year = models.PositiveIntegerField(db_index=True)
    agm_date = models.DateField(db_index=True)
    agm_meeting_reference = models.CharField(
        max_length=200,
        help_text="e.g., 7th Annual General Meeting — Kitale (Nov 2026).",
    )
    notice_sent_date = models.DateField(
        null=True,
        blank=True,
        help_text="Date 30-day AGM notice was issued to members.",
    )
    term_years = models.PositiveSmallIntegerField(
        default=2,
        help_text="Snapshotted from ConstitutionSetting.OFFICER_TERM_YEARS (default 2 years).",
    )
    status = models.CharField(
        max_length=25,
        choices=AGMElectionStatus.choices,
        default=AGMElectionStatus.NOMINATIONS_OPEN,
        db_index=True,
    )
    total_eligible_voters = models.PositiveIntegerField(default=0)
    presiding_officer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="presided_agm_elections",
    )
    declared_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="declared_agm_elections",
    )
    declared_at = models.DateTimeField(null=True, blank=True)
    inducted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="inducted_agm_elections",
    )
    inducted_at = models.DateTimeField(null=True, blank=True)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-agm_date", "-id"]
        verbose_name = "AGM Election"
        verbose_name_plural = "AGM Elections"

    def get_absolute_url(self) -> str:
        return reverse("governance:election_detail", kwargs={"pk": self.pk})

    @property
    def status_badge_class(self) -> str:
        return {
            AGMElectionStatus.NOMINATIONS_OPEN: "info text-dark",
            AGMElectionStatus.VOTING_OPEN: "warning text-dark",
            AGMElectionStatus.RESULTS_DECLARED: "primary",
            AGMElectionStatus.INDUCTED: "success",
            AGMElectionStatus.CANCELLED: "secondary",
        }.get(self.status, "secondary")

    def __str__(self) -> str:
        return f"{self.election_code} — {self.title} ({self.get_status_display()})"


class ElectionCandidate(models.Model):
    """Nominated active member contesting a constitutional office at an AGM election."""

    election = models.ForeignKey(
        AGMElection,
        on_delete=models.CASCADE,
        related_name="candidates",
    )
    office = models.CharField(
        max_length=20,
        choices=OfficeTitle.choices,
        db_index=True,
    )
    member = models.ForeignKey(
        Member,
        on_delete=models.PROTECT,
        related_name="election_candidacies",
    )
    nominated_by = models.ForeignKey(
        Member,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="election_nominations_made",
    )
    seconded_by = models.ForeignKey(
        Member,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="election_nominations_seconded",
    )
    manifesto = models.TextField(blank=True)
    votes_received = models.PositiveIntegerField(default=0)
    is_winner = models.BooleanField(default=False)
    nominated_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [("election", "office", "member")]
        ordering = ["office", "-votes_received", "member__full_name"]
        verbose_name = "Election Candidate"
        verbose_name_plural = "Election Candidates"

    def __str__(self) -> str:
        return f"{self.election.election_code} | {self.get_office_display()}: {self.member.full_name}"


class ElectionBallot(models.Model):
    """Individual active-member ballot cast for a constitutional office at an AGM election."""

    election = models.ForeignKey(
        AGMElection,
        on_delete=models.CASCADE,
        related_name="ballots",
    )
    office = models.CharField(
        max_length=20,
        choices=OfficeTitle.choices,
        db_index=True,
    )
    voter_member = models.ForeignKey(
        Member,
        on_delete=models.PROTECT,
        related_name="election_ballots_cast",
    )
    candidate = models.ForeignKey(
        ElectionCandidate,
        on_delete=models.CASCADE,
        related_name="ballots",
    )
    cast_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="cast_election_ballots",
    )
    cast_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [("election", "office", "voter_member")]
        ordering = ["-cast_at"]
        verbose_name = "Election Ballot"
        verbose_name_plural = "Election Ballots"

    def clean(self):
        super().clean()
        if self.candidate_id and (
            self.candidate.election_id != self.election_id or self.candidate.office != self.office
        ):
            raise ValidationError("Selected candidate does not match this election and office.")

    def __str__(self) -> str:
        return f"{self.election.election_code} | {self.get_office_display()} ballot by {self.voter_member.member_number}"


class OfficeBearerTerm(models.Model):
    """
    Official tenure record for a G-10 office bearer (default 2-year renewable term).

    Tracks start date, expected 2-year end date, re-election count, linked AGM election,
    and active/completed/resigned/removed status.
    """

    term_code = models.CharField(max_length=30, unique=True, db_index=True)
    office = models.CharField(
        max_length=20,
        choices=OfficeTitle.choices,
        db_index=True,
    )
    member = models.ForeignKey(
        Member,
        on_delete=models.PROTECT,
        related_name="office_bearer_terms",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="office_bearer_terms",
    )
    election = models.ForeignKey(
        AGMElection,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="inducted_terms",
    )
    term_number = models.PositiveSmallIntegerField(
        default=1,
        help_text="Sequential term count for this member in this office (1 = first term, 2 = re-elected, etc.).",
    )
    term_years = models.PositiveSmallIntegerField(
        default=2,
        help_text="Tenure duration in years read from ConstitutionSetting.OFFICER_TERM_YEARS.",
    )
    is_reelected = models.BooleanField(default=False)
    start_date = models.DateField(db_index=True)
    expected_end_date = models.DateField(db_index=True)
    actual_end_date = models.DateField(null=True, blank=True)
    status = models.CharField(
        max_length=20,
        choices=TermStatus.choices,
        default=TermStatus.ACTIVE,
        db_index=True,
    )
    end_reason = models.CharField(max_length=255, blank=True)
    notes = models.TextField(blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="recorded_office_terms",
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
        ordering = ["-start_date", "office", "-id"]
        verbose_name = "Office Bearer Term"
        verbose_name_plural = "Office Bearer Terms"

    def is_expired_as_of(self, as_of_date: date | None = None) -> bool:
        today = as_of_date or timezone.localdate()
        return self.status == TermStatus.ACTIVE and today > self.expected_end_date

    def is_due_for_election(self, as_of_date: date | None = None, warning_days: int = 60) -> bool:
        today = as_of_date or timezone.localdate()
        if self.status != TermStatus.ACTIVE:
            return False
        return (self.expected_end_date - today).days <= warning_days

    @property
    def days_remaining(self) -> int:
        if self.status != TermStatus.ACTIVE:
            return 0
        return (self.expected_end_date - timezone.localdate()).days

    @property
    def status_badge_class(self) -> str:
        return {
            TermStatus.ACTIVE: "success",
            TermStatus.COMPLETED: "secondary",
            TermStatus.RESIGNED: "warning text-dark",
            TermStatus.REMOVED: "danger",
            TermStatus.DISSOLVED: "dark",
        }.get(self.status, "secondary")

    def __str__(self) -> str:
        return (
            f"{self.term_code} — {self.get_office_display()}: {self.member.full_name} "
            f"({self.start_date} to {self.expected_end_date})"
        )


# =============================================================================
# 2. Officer Handover Records & Checklist Verification
# =============================================================================


class HandoverStatus(models.TextChoices):
    DRAFT = "DRAFT", "Draft Handover Checklist"
    OUTGOING_SIGNED = "OUTGOING_SIGNED", "Signed by Outgoing Officer"
    INCOMING_ACCEPTED = "INCOMING_ACCEPTED", "Accepted by Incoming Officer (Awaiting Witness)"
    COMPLETED = "COMPLETED", "Completed & Witnessed"


class OfficerHandover(models.Model):
    """
    Formal constitutional handover record between outgoing and incoming office bearers.

    Covers cashbook/bank instruments, petty cash float, minutes books, confidential Next of Kin
    register, collateral deeds, seal/stamp, and official files with multi-party sign-off.
    """

    handover_code = models.CharField(max_length=30, unique=True, db_index=True)
    office = models.CharField(max_length=20, choices=OfficeTitle.choices, db_index=True)
    election = models.ForeignKey(
        AGMElection,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="handovers",
    )
    outgoing_term = models.ForeignKey(
        OfficeBearerTerm,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="outgoing_handovers",
    )
    incoming_term = models.ForeignKey(
        OfficeBearerTerm,
        on_delete=models.PROTECT,
        related_name="incoming_handovers",
    )
    outgoing_member = models.ForeignKey(
        Member,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="handovers_given",
    )
    incoming_member = models.ForeignKey(
        Member,
        on_delete=models.PROTECT,
        related_name="handovers_received",
    )
    handover_date = models.DateField(default=timezone.localdate, db_index=True)
    status = models.CharField(
        max_length=25,
        choices=HandoverStatus.choices,
        default=HandoverStatus.DRAFT,
        db_index=True,
    )
    summary_notes = models.TextField(blank=True)
    financial_balances_snapshot = models.TextField(
        blank=True,
        help_text="Recorded bank, petty cash, and ledger balance confirmation at handover.",
    )
    documents_handed_over = models.TextField(
        blank=True,
        help_text="List of physical registers, cheque books, deeds, keys, and official files transferred.",
    )
    handover_document = models.FileField(
        upload_to="governance/handovers/",
        blank=True,
        null=True,
        validators=[validate_safe_document_upload],
        help_text="Uploaded signed handover report / inventory dossier (PDF/scan).",
    )

    # Multi-party sign-off trail
    outgoing_signed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="signed_outgoing_handovers",
    )
    outgoing_signed_at = models.DateTimeField(null=True, blank=True)

    incoming_signed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="accepted_incoming_handovers",
    )
    incoming_signed_at = models.DateTimeField(null=True, blank=True)

    witnessed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="witnessed_handovers",
    )
    witnessed_at = models.DateTimeField(null=True, blank=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_handovers",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-handover_date", "-id"]
        verbose_name = "Officer Handover Record"
        verbose_name_plural = "Officer Handover Records"

    def get_absolute_url(self) -> str:
        return reverse("governance:handover_detail", kwargs={"pk": self.pk})

    @property
    def all_checklist_items_verified(self) -> bool:
        items = list(self.checklist_items.all())
        return len(items) > 0 and all(item.is_verified for item in items)

    @property
    def status_badge_class(self) -> str:
        return {
            HandoverStatus.DRAFT: "secondary",
            HandoverStatus.OUTGOING_SIGNED: "info text-dark",
            HandoverStatus.INCOMING_ACCEPTED: "warning text-dark",
            HandoverStatus.COMPLETED: "success",
        }.get(self.status, "secondary")

    def __str__(self) -> str:
        return f"{self.handover_code} — {self.get_office_display()} Handover ({self.get_status_display()})"


class HandoverChecklistItem(models.Model):
    """Individual verifiable record, asset, or instrument transferred during an officer handover."""

    handover = models.ForeignKey(
        OfficerHandover,
        on_delete=models.CASCADE,
        related_name="checklist_items",
    )
    category = models.CharField(max_length=80, default="Official Records")
    item_name = models.CharField(max_length=200)
    condition_notes = models.CharField(max_length=255, blank=True)
    is_verified = models.BooleanField(default=False)
    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="verified_handover_items",
    )
    verified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["id"]
        verbose_name = "Handover Checklist Item"
        verbose_name_plural = "Handover Checklist Items"

    def __str__(self) -> str:
        return f"{self.handover.handover_code} — {self.item_name}"


# =============================================================================
# 3. Audit Committee (Formed by Chairperson & Approved by Members) + Reports & Findings
# =============================================================================


class AuditCommitteeStatus(models.TextChoices):
    PROPOSED = "PROPOSED", "Proposed by Chairperson (Awaiting Member Approval)"
    APPROVED_ACTIVE = "APPROVED_ACTIVE", "Approved by Members (Active)"
    REJECTED = "REJECTED", "Rejected by Members"
    DISSOLVED = "DISSOLVED", "Dissolved / Term Ended"


class AuditCommitteeRole(models.TextChoices):
    CHAIR = "CHAIR", "Audit Committee Chair"
    SECRETARY = "SECRETARY", "Audit Committee Secretary"
    MEMBER = "MEMBER", "Audit Committee Member"


class AuditCommitteeVoteDecision(models.TextChoices):
    APPROVE = "APPROVE", "Approve Committee"
    REJECT = "REJECT", "Reject Committee"


class AuditCommittee(models.Model):
    """
    Constitutional Audit Committee:
    - Formed strictly by the Chairperson (`can_form_audit_committee`).
    - Must be formally approved by members (>50% majority of active members via individual
      ballot votes or a recorded General Meeting approval vote) before becoming active.
    """

    committee_code = models.CharField(max_length=30, unique=True, db_index=True)
    name = models.CharField(max_length=200)
    financial_year = models.PositiveIntegerField(db_index=True)
    mandate = models.TextField(
        help_text="Scope of audit review (financial statements, bank reconciliations, loans, compliance).",
    )
    formed_date = models.DateField(default=timezone.localdate)
    formed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="formed_audit_committees",
        help_text="Chairperson who formed the Audit Committee.",
    )
    status = models.CharField(
        max_length=25,
        choices=AuditCommitteeStatus.choices,
        default=AuditCommitteeStatus.PROPOSED,
        db_index=True,
    )

    # Member Approval Metadata (supports individual votes OR General Meeting vote tally)
    approval_meeting_reference = models.CharField(max_length=200, blank=True)
    total_eligible_members = models.PositiveIntegerField(default=0)
    meeting_votes_in_favor = models.PositiveIntegerField(default=0)
    meeting_votes_against = models.PositiveIntegerField(default=0)
    approved_date = models.DateField(null=True, blank=True)
    approved_recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="recorded_audit_committee_approvals",
    )

    dissolved_date = models.DateField(null=True, blank=True)
    dissolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="dissolved_audit_committees",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-financial_year", "-formed_date", "-id"]
        verbose_name = "Audit Committee"
        verbose_name_plural = "Audit Committees"

    def get_absolute_url(self) -> str:
        return reverse("governance:audit_committee_detail", kwargs={"pk": self.pk})

    @property
    def approve_votes_count(self) -> int:
        return self.approval_votes.filter(decision=AuditCommitteeVoteDecision.APPROVE).count()

    @property
    def reject_votes_count(self) -> int:
        return self.approval_votes.filter(decision=AuditCommitteeVoteDecision.REJECT).count()

    @property
    def required_majority_votes(self) -> int:
        if self.total_eligible_members <= 0:
            return 1
        return (self.total_eligible_members // 2) + 1

    @property
    def status_badge_class(self) -> str:
        return {
            AuditCommitteeStatus.PROPOSED: "warning text-dark",
            AuditCommitteeStatus.APPROVED_ACTIVE: "success",
            AuditCommitteeStatus.REJECTED: "danger",
            AuditCommitteeStatus.DISSOLVED: "secondary",
        }.get(self.status, "secondary")

    def __str__(self) -> str:
        return f"{self.committee_code} — {self.name} (FY {self.financial_year})"


class AuditCommitteeMember(models.Model):
    """Member appointed by the Chairperson to serve on an Audit Committee."""

    committee = models.ForeignKey(
        AuditCommittee,
        on_delete=models.CASCADE,
        related_name="members",
    )
    member = models.ForeignKey(
        Member,
        on_delete=models.PROTECT,
        related_name="audit_committee_appointments",
    )
    role = models.CharField(
        max_length=20,
        choices=AuditCommitteeRole.choices,
        default=AuditCommitteeRole.MEMBER,
    )
    appointed_date = models.DateField(default=timezone.localdate)

    class Meta:
        unique_together = [("committee", "member")]
        ordering = ["id"]
        verbose_name = "Audit Committee Member"
        verbose_name_plural = "Audit Committee Members"

    def __str__(self) -> str:
        return f"{self.committee.committee_code} — {self.member.full_name} ({self.get_role_display()})"


class AuditCommitteeApprovalVote(models.Model):
    """Individual active-member vote approving or rejecting a Chairperson-formed Audit Committee."""

    committee = models.ForeignKey(
        AuditCommittee,
        on_delete=models.CASCADE,
        related_name="approval_votes",
    )
    voter_member = models.ForeignKey(
        Member,
        on_delete=models.PROTECT,
        related_name="audit_committee_votes",
    )
    decision = models.CharField(
        max_length=15,
        choices=AuditCommitteeVoteDecision.choices,
    )
    comment = models.CharField(max_length=255, blank=True)
    voted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="cast_audit_committee_votes",
    )
    voted_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [("committee", "voter_member")]
        ordering = ["-voted_at"]
        verbose_name = "Audit Committee Approval Vote"
        verbose_name_plural = "Audit Committee Approval Votes"

    def __str__(self) -> str:
        return f"{self.committee.committee_code} — {self.voter_member.member_number}: {self.decision}"


class AuditOpinion(models.TextChoices):
    UNQUALIFIED = "UNQUALIFIED", "Unqualified (Clean Opinion)"
    QUALIFIED = "QUALIFIED", "Qualified Opinion (Exceptions Noted)"
    ADVERSE = "ADVERSE", "Adverse Opinion"
    DISCLAIMER = "DISCLAIMER", "Disclaimer of Opinion"


class AuditReportStatus(models.TextChoices):
    SUBMITTED = "SUBMITTED", "Submitted"
    PRESENTED_TO_AGM = "PRESENTED_TO_AGM", "Presented at AGM"
    CLOSED = "CLOSED", "Closed (All Findings Resolved)"


class AuditReport(models.Model):
    """
    Uploaded Audit Report filed by the Group Auditor or an active member-approved Audit Committee.
    """

    report_code = models.CharField(max_length=30, unique=True, db_index=True)
    committee = models.ForeignKey(
        AuditCommittee,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="audit_reports",
    )
    financial_year = models.PositiveIntegerField(db_index=True)
    period_start = models.DateField()
    period_end = models.DateField()
    title = models.CharField(max_length=200)
    opinion = models.CharField(
        max_length=20,
        choices=AuditOpinion.choices,
        default=AuditOpinion.UNQUALIFIED,
    )
    executive_summary = models.TextField()
    report_file = models.FileField(
        upload_to="governance/audit_reports/",
        validators=[validate_safe_document_upload],
        help_text="Uploaded signed Audit Report (PDF/document).",
    )
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="submitted_audit_reports",
    )
    submitted_date = models.DateField(default=timezone.localdate, db_index=True)
    agm_presented_date = models.DateField(null=True, blank=True)
    agm_meeting_reference = models.CharField(max_length=200, blank=True)
    status = models.CharField(
        max_length=25,
        choices=AuditReportStatus.choices,
        default=AuditReportStatus.SUBMITTED,
        db_index=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-financial_year", "-submitted_date", "-id"]
        verbose_name = "Audit Report"
        verbose_name_plural = "Audit Reports"

    def get_absolute_url(self) -> str:
        return reverse("governance:audit_report_detail", kwargs={"pk": self.pk})

    @property
    def open_findings_count(self) -> int:
        return self.findings.exclude(status=FindingStatus.VERIFIED_CLOSED).count()

    @property
    def status_badge_class(self) -> str:
        return {
            AuditReportStatus.SUBMITTED: "primary",
            AuditReportStatus.PRESENTED_TO_AGM: "info text-dark",
            AuditReportStatus.CLOSED: "success",
        }.get(self.status, "secondary")

    @property
    def opinion_badge_class(self) -> str:
        return {
            AuditOpinion.UNQUALIFIED: "success",
            AuditOpinion.QUALIFIED: "warning text-dark",
            AuditOpinion.ADVERSE: "danger",
            AuditOpinion.DISCLAIMER: "dark",
        }.get(self.opinion, "secondary")

    def __str__(self) -> str:
        return f"{self.report_code} — {self.title} (FY {self.financial_year})"


class FindingSeverity(models.TextChoices):
    LOW = "LOW", "Low"
    MEDIUM = "MEDIUM", "Medium"
    HIGH = "HIGH", "High"
    CRITICAL = "CRITICAL", "Critical"


class FindingStatus(models.TextChoices):
    OPEN = "OPEN", "Open"
    IN_PROGRESS = "IN_PROGRESS", "Management Action In Progress"
    RESOLVED = "RESOLVED", "Resolved (Pending Audit Verification)"
    VERIFIED_CLOSED = "VERIFIED_CLOSED", "Verified & Closed by Auditor"


class AuditFinding(models.Model):
    """Structured audit finding, recommendation, management response & closure verification."""

    finding_code = models.CharField(max_length=30, unique=True, db_index=True)
    report = models.ForeignKey(
        AuditReport,
        on_delete=models.CASCADE,
        related_name="findings",
    )
    area = models.CharField(
        max_length=100,
        default="Banking & Signatories",
        help_text="e.g., Banking & Signatories, Loans & Collateral, Contributions, Welfare, Investments, Governance.",
    )
    title = models.CharField(max_length=200)
    severity = models.CharField(
        max_length=15,
        choices=FindingSeverity.choices,
        default=FindingSeverity.MEDIUM,
        db_index=True,
    )
    description = models.TextField()
    recommendation = models.TextField()
    responsible_officer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assigned_audit_findings",
    )
    due_date = models.DateField(null=True, blank=True)
    status = models.CharField(
        max_length=20,
        choices=FindingStatus.choices,
        default=FindingStatus.OPEN,
        db_index=True,
    )
    management_response = models.TextField(blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="verified_audit_findings",
    )
    verified_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="raised_audit_findings",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = "Audit Finding"
        verbose_name_plural = "Audit Findings"

    @property
    def severity_badge_class(self) -> str:
        return {
            FindingSeverity.LOW: "info text-dark",
            FindingSeverity.MEDIUM: "warning text-dark",
            FindingSeverity.HIGH: "danger",
            FindingSeverity.CRITICAL: "dark",
        }.get(self.severity, "secondary")

    @property
    def status_badge_class(self) -> str:
        return {
            FindingStatus.OPEN: "danger",
            FindingStatus.IN_PROGRESS: "warning text-dark",
            FindingStatus.RESOLVED: "info text-dark",
            FindingStatus.VERIFIED_CLOSED: "success",
        }.get(self.status, "secondary")

    def __str__(self) -> str:
        return f"{self.finding_code} — {self.title} [{self.get_severity_display()}]"


# =============================================================================
# 4. Constitution Amendment Tracking (2/3 Vote -> Registrar Submission -> Approval)
# =============================================================================


class AmendmentProposalStatus(models.TextChoices):
    DRAFT = "DRAFT", "Draft Proposal (Pending General Meeting Vote)"
    VOTED_PASSED = "VOTED_PASSED", "Passed 2/3 Vote (Pending Registrar Submission)"
    VOTED_REJECTED = "VOTED_REJECTED", "Failed 2/3 Majority Vote"
    SUBMITTED_TO_REGISTRAR = "SUBMITTED_TO_REGISTRAR", "Submitted to Registrar of Societies"
    REGISTRAR_APPROVED = "REGISTRAR_APPROVED", "Approved by Registrar & Enacted"
    REGISTRAR_REJECTED = "REGISTRAR_REJECTED", "Declined by Registrar of Societies"
    WITHDRAWN = "WITHDRAWN", "Withdrawn"


class ConstitutionAmendmentProposal(models.Model):
    """
    Full lifecycle constitutional amendment tracker:
    1. Draft proposed clause / setting amendment
    2. General Meeting 2/3 majority vote (`votes_in_favor * 3 >= total_eligible_members * 2`)
    3. Formal submission to the Registrar of Societies (Kenya) with filing receipt/document
    4. Registrar of Societies approval (automatically enacting any linked `ConstitutionSetting`!)
    """

    proposal_code = models.CharField(max_length=30, unique=True, db_index=True)
    title = models.CharField(max_length=200)
    clause_reference = models.CharField(
        max_length=120,
        help_text="Constitution section/clause being amended (e.g. Article 8 — Loans / Officers).",
    )
    target_setting = models.ForeignKey(
        ConstitutionSetting,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="amendment_proposals",
        help_text="Optional: link a live ConstitutionSetting to auto-update upon Registrar approval.",
    )
    current_text_or_value = models.TextField(blank=True)
    proposed_text_or_value = models.TextField(
        help_text="Proposed new clause text OR canonical new value for the linked ConstitutionSetting.",
    )
    rationale = models.TextField()
    proposed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="proposed_constitution_amendments",
    )
    proposed_date = models.DateField(default=timezone.localdate)
    status = models.CharField(
        max_length=30,
        choices=AmendmentProposalStatus.choices,
        default=AmendmentProposalStatus.DRAFT,
        db_index=True,
    )

    # Step 2: General Meeting 2/3 Vote Record
    meeting_reference = models.CharField(max_length=200, blank=True)
    vote_date = models.DateField(null=True, blank=True)
    total_eligible_members = models.PositiveIntegerField(null=True, blank=True)
    votes_in_favor = models.PositiveIntegerField(null=True, blank=True)
    votes_against = models.PositiveIntegerField(default=0)
    votes_abstained = models.PositiveIntegerField(default=0)
    vote_recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="recorded_amendment_votes",
    )

    # Step 3: Submission to Registrar of Societies
    registrar_submitted_date = models.DateField(null=True, blank=True)
    registrar_submission_reference = models.CharField(max_length=120, blank=True)
    registrar_submission_document = models.FileField(
        upload_to="governance/amendments/submissions/",
        blank=True,
        null=True,
        validators=[validate_safe_document_upload],
        help_text="Uploaded filing bundle / Form submitted to the Registrar of Societies.",
    )
    submitted_to_registrar_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="submitted_registrar_amendments",
    )

    # Step 4: Registrar of Societies Approval & Enactment
    registrar_approved = models.BooleanField(default=False)
    registrar_approval_reference = models.CharField(max_length=120, blank=True)
    registrar_approval_date = models.DateField(null=True, blank=True)
    registrar_approval_document = models.FileField(
        upload_to="governance/amendments/approvals/",
        blank=True,
        null=True,
        validators=[validate_safe_document_upload],
        help_text="Uploaded stamped approval letter/certificate from the Registrar of Societies.",
    )
    registrar_remarks = models.TextField(blank=True)
    enacted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="enacted_constitution_amendments",
    )
    applied_history_entry = models.OneToOneField(
        ConstitutionSettingHistory,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="governance_amendment_proposal",
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = "Constitution Amendment Proposal"
        verbose_name_plural = "Constitution Amendment Proposals"

    def get_absolute_url(self) -> str:
        return reverse("governance:amendment_detail", kwargs={"pk": self.pk})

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
            AmendmentProposalStatus.DRAFT: "secondary",
            AmendmentProposalStatus.VOTED_PASSED: "info text-dark",
            AmendmentProposalStatus.VOTED_REJECTED: "danger",
            AmendmentProposalStatus.SUBMITTED_TO_REGISTRAR: "warning text-dark",
            AmendmentProposalStatus.REGISTRAR_APPROVED: "success",
            AmendmentProposalStatus.REGISTRAR_REJECTED: "danger",
            AmendmentProposalStatus.WITHDRAWN: "secondary",
        }.get(self.status, "secondary")

    def __str__(self) -> str:
        return f"{self.proposal_code} — {self.title} ({self.get_status_display()})"

