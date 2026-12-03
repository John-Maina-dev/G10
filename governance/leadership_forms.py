"""Bootstrap 5 forms for G-10 Office Bearers, AGM Elections, Handovers, Audit Committees, Reports & Amendments."""

from django import forms
from django.utils import timezone

from accounts.models import User, UserRole
from core.constants import ConstitutionKey
from core.models import ConstitutionSetting
from core.services import get_int_setting
from core.validators import validate_safe_document_upload
from governance.leadership_models import (
    AuditCommittee,
    AuditCommitteeRole,
    AuditCommitteeStatus,
    AuditCommitteeVoteDecision,
    AuditOpinion,
    FindingSeverity,
    FindingStatus,
    OfficeBearerTerm,
    OfficeTitle,
    TermStatus,
)
from members.models import Member, MemberStatus


# =============================================================================
# 1. Office Bearer Terms & AGM Elections
# =============================================================================


class OfficeBearerTermForm(forms.Form):
    """Record a constitutional Office Bearer 2-year tenure directly."""

    office = forms.ChoiceField(
        choices=OfficeTitle.choices,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    member = forms.ModelChoiceField(
        queryset=Member.objects.none(),
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    start_date = forms.DateField(
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    notes = forms.CharField(
        required=False,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "Optional AGM minutes / induction notes"}
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["member"].queryset = Member.objects.filter(status=MemberStatus.ACTIVE).order_by("member_number")
        self.fields["start_date"].initial = self.initial.get("start_date", timezone.localdate())


class AGMElectionForm(forms.Form):
    """Open an AGM election cycle."""

    title = forms.CharField(
        max_length=200,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g., 2026 AGM Office Bearer Elections"}),
    )
    financial_year = forms.IntegerField(
        min_value=2019,
        max_value=2100,
        widget=forms.NumberInput(attrs={"class": "form-control"}),
    )
    agm_date = forms.DateField(
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    agm_meeting_reference = forms.CharField(
        max_length=200,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g., 7th Annual General Meeting — Kitale"}),
    )
    notice_sent_date = forms.DateField(
        required=False,
        help_text="Optional: must be at least AGM_NOTICE_DAYS (30 days) before AGM date if entered.",
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    notes = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 2}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        today = timezone.localdate()
        self.fields["financial_year"].initial = self.initial.get("financial_year", today.year)
        self.fields["agm_date"].initial = self.initial.get("agm_date", today)


class ElectionCandidateForm(forms.Form):
    """Nominate an active member for a constitutional office."""

    office = forms.ChoiceField(
        choices=OfficeTitle.choices,
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    member = forms.ModelChoiceField(
        queryset=Member.objects.none(),
        label="Candidate",
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    nominated_by = forms.ModelChoiceField(
        queryset=Member.objects.none(),
        required=False,
        label="Proposer",
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    seconded_by = forms.ModelChoiceField(
        queryset=Member.objects.none(),
        required=False,
        label="Seconder",
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    manifesto = forms.CharField(
        required=False,
        widget=forms.TextInput(attrs={"class": "form-control form-control-sm", "placeholder": "Brief manifesto / pledge"}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        active = Member.objects.filter(status=MemberStatus.ACTIVE).order_by("member_number")
        self.fields["member"].queryset = active
        self.fields["nominated_by"].queryset = active
        self.fields["seconded_by"].queryset = active


# =============================================================================
# 2. Officer Handovers
# =============================================================================


class OfficerHandoverCreateForm(forms.Form):
    """Create a formal officer handover dossier."""

    incoming_term = forms.ModelChoiceField(
        queryset=OfficeBearerTerm.objects.none(),
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    outgoing_term = forms.ModelChoiceField(
        queryset=OfficeBearerTerm.objects.none(),
        required=False,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    handover_date = forms.DateField(
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    financial_balances_snapshot = forms.CharField(
        required=False,
        widget=forms.Textarea(
            attrs={"class": "form-control", "rows": 2, "placeholder": "I&M Bank balance, Petty Cash balance, etc."}
        ),
    )
    documents_handed_over = forms.CharField(
        required=False,
        widget=forms.Textarea(
            attrs={"class": "form-control", "rows": 2, "placeholder": "Minutes books, seal, cheque books, deeds..."}
        ),
    )
    summary_notes = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 2}),
    )
    handover_document = forms.FileField(
        required=False,
        validators=[validate_safe_document_upload],
        widget=forms.ClearableFileInput(attrs={"class": "form-control"}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["incoming_term"].queryset = OfficeBearerTerm.objects.filter(
            status=TermStatus.ACTIVE
        ).select_related("member")
        self.fields["outgoing_term"].queryset = OfficeBearerTerm.objects.exclude(
            status=TermStatus.ACTIVE
        ).select_related("member")
        self.fields["handover_date"].initial = self.initial.get("handover_date", timezone.localdate())


# =============================================================================
# 3. Audit Committee (Chairperson Formed, Member Approved) & Audit Reports/Findings
# =============================================================================


class AuditCommitteeForm(forms.Form):
    """Chairperson-only form to constitute a proposed Audit Committee for member approval."""

    name = forms.CharField(
        max_length=200,
        initial="G-10 Annual Internal Audit Committee",
        widget=forms.TextInput(attrs={"class": "form-control"}),
    )
    financial_year = forms.IntegerField(
        min_value=2019,
        max_value=2100,
        widget=forms.NumberInput(attrs={"class": "form-control"}),
    )
    formed_date = forms.DateField(
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    mandate = forms.CharField(
        widget=forms.Textarea(
            attrs={
                "class": "form-control",
                "rows": 3,
                "placeholder": "Audit financial statements, I&M Bank reconciliations, loans, welfare & compliance.",
            }
        ),
    )
    committee_chair = forms.ModelChoiceField(
        queryset=Member.objects.none(),
        label="Proposed Audit Committee Chair",
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    committee_members = forms.ModelMultipleChoiceField(
        queryset=Member.objects.none(),
        required=False,
        label="Additional Audit Committee Members",
        widget=forms.SelectMultiple(attrs={"class": "form-select", "size": "4"}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        today = timezone.localdate()
        active = Member.objects.filter(status=MemberStatus.ACTIVE).order_by("member_number")
        self.fields["financial_year"].initial = self.initial.get("financial_year", today.year)
        self.fields["formed_date"].initial = self.initial.get("formed_date", today)
        self.fields["committee_chair"].queryset = active
        self.fields["committee_members"].queryset = active


class AuditCommitteeMeetingApprovalForm(forms.Form):
    """Record General Meeting majority member approval vote on a Chairperson-formed Audit Committee."""

    meeting_reference = forms.CharField(
        max_length=200,
        widget=forms.TextInput(attrs={"class": "form-control form-control-sm", "placeholder": "e.g., Regular Meeting — Oct 2026"}),
    )
    approved_date = forms.DateField(
        widget=forms.DateInput(attrs={"class": "form-control form-control-sm", "type": "date"}),
    )
    total_eligible_members = forms.IntegerField(
        min_value=1,
        widget=forms.NumberInput(attrs={"class": "form-control form-control-sm"}),
    )
    votes_in_favor = forms.IntegerField(
        min_value=0,
        widget=forms.NumberInput(attrs={"class": "form-control form-control-sm"}),
    )
    votes_against = forms.IntegerField(
        min_value=0,
        initial=0,
        required=False,
        widget=forms.NumberInput(attrs={"class": "form-control form-control-sm"}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["approved_date"].initial = timezone.localdate()
        self.fields["total_eligible_members"].initial = max(
            1, Member.objects.filter(status=MemberStatus.ACTIVE).count()
        )


class AuditCommitteeMemberVoteForm(forms.Form):
    """Individual active member vote approving/rejecting the proposed Audit Committee."""

    decision = forms.ChoiceField(
        choices=AuditCommitteeVoteDecision.choices,
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    comment = forms.CharField(
        required=False,
        max_length=255,
        widget=forms.TextInput(attrs={"class": "form-control form-control-sm", "placeholder": "Optional comment"}),
    )


class AuditReportUploadForm(forms.Form):
    """Upload a signed Audit Report (Auditor or active approved Audit Committee member)."""

    committee = forms.ModelChoiceField(
        queryset=AuditCommittee.objects.none(),
        required=False,
        label="Approved Audit Committee (optional)",
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    financial_year = forms.IntegerField(
        min_value=2019,
        max_value=2100,
        widget=forms.NumberInput(attrs={"class": "form-control"}),
    )
    period_start = forms.DateField(
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    period_end = forms.DateField(
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    title = forms.CharField(
        max_length=200,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g., FY 2026 Annual Financial & Compliance Audit Report"}),
    )
    opinion = forms.ChoiceField(
        choices=AuditOpinion.choices,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    executive_summary = forms.CharField(
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 3}),
    )
    report_file = forms.FileField(
        validators=[validate_safe_document_upload],
        widget=forms.ClearableFileInput(attrs={"class": "form-control"}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        today = timezone.localdate()
        self.fields["committee"].queryset = AuditCommittee.objects.filter(
            status=AuditCommitteeStatus.APPROVED_ACTIVE
        )
        self.fields["financial_year"].initial = today.year
        self.fields["period_start"].initial = today.replace(month=1, day=1)
        self.fields["period_end"].initial = today.replace(month=12, day=31)


class AuditFindingForm(forms.Form):
    """Log an audit finding and recommendation on an Audit Report."""

    area = forms.CharField(
        max_length=100,
        initial="Banking & Signatories",
        widget=forms.TextInput(attrs={"class": "form-control form-control-sm"}),
    )
    title = forms.CharField(
        max_length=200,
        widget=forms.TextInput(attrs={"class": "form-control form-control-sm", "placeholder": "Finding summary title"}),
    )
    severity = forms.ChoiceField(
        choices=FindingSeverity.choices,
        initial=FindingSeverity.MEDIUM,
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    responsible_officer = forms.ModelChoiceField(
        queryset=User.objects.none(),
        required=False,
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    due_date = forms.DateField(
        required=False,
        widget=forms.DateInput(attrs={"class": "form-control form-control-sm", "type": "date"}),
    )
    description = forms.CharField(
        widget=forms.Textarea(attrs={"class": "form-control form-control-sm", "rows": 2}),
    )
    recommendation = forms.CharField(
        widget=forms.Textarea(attrs={"class": "form-control form-control-sm", "rows": 2}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["responsible_officer"].queryset = User.objects.filter(
            is_active=True,
            role__in=[UserRole.CHAIRPERSON, UserRole.SECRETARY, UserRole.TREASURER, UserRole.CHIEF_WHIP],
        ).order_by("role", "first_name")


class AuditFindingUpdateForm(forms.Form):
    """Update audit finding status & management response (or verify closure)."""

    status = forms.ChoiceField(
        choices=FindingStatus.choices,
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
    )
    management_response = forms.CharField(
        required=False,
        widget=forms.TextInput(attrs={"class": "form-control form-control-sm", "placeholder": "Remediation / verification note"}),
    )


# =============================================================================
# 4. Constitution Amendment Proposals (2/3 Vote -> Registrar Submission & Approval)
# =============================================================================


class AmendmentProposalForm(forms.Form):
    """Draft a proposed constitutional amendment (clause text or live ConstitutionSetting)."""

    title = forms.CharField(
        max_length=200,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g., Expand Maximum Membership Limit to 15"}),
    )
    clause_reference = forms.CharField(
        max_length=120,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g., Constitution — Membership Clause 4"}),
    )
    target_setting = forms.ModelChoiceField(
        queryset=ConstitutionSetting.objects.none(),
        required=False,
        label="Linked Live Constitution Setting (optional — auto-updates on Registrar approval)",
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    current_text_or_value = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 2, "placeholder": "Auto-filled if linked to a setting"}),
    )
    proposed_text_or_value = forms.CharField(
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 2, "placeholder": "New canonical setting value (e.g. 15 or 20000.00) or proposed clause text"}),
    )
    rationale = forms.CharField(
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 3}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["target_setting"].queryset = ConstitutionSetting.objects.all().order_by("category", "label")


class AmendmentVoteForm(forms.Form):
    """Record General Meeting 2/3 majority vote on a proposed constitutional amendment."""

    meeting_reference = forms.CharField(
        max_length=200,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g., Special General Meeting / AGM 2026"}),
    )
    vote_date = forms.DateField(
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    total_eligible_members = forms.IntegerField(
        min_value=1,
        widget=forms.NumberInput(attrs={"class": "form-control"}),
    )
    votes_in_favor = forms.IntegerField(
        min_value=0,
        label="Votes IN FAVOR (>= 2/3 required)",
        widget=forms.NumberInput(attrs={"class": "form-control"}),
    )
    votes_against = forms.IntegerField(
        min_value=0,
        initial=0,
        required=False,
        widget=forms.NumberInput(attrs={"class": "form-control"}),
    )
    votes_abstained = forms.IntegerField(
        min_value=0,
        initial=0,
        required=False,
        widget=forms.NumberInput(attrs={"class": "form-control"}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["vote_date"].initial = timezone.localdate()
        self.fields["total_eligible_members"].initial = get_int_setting(ConstitutionKey.MAX_MEMBER_LIMIT)


class RegistrarSubmissionForm(forms.Form):
    """Record formal filing/submission to the Registrar of Societies (Kenya)."""

    registrar_submission_reference = forms.CharField(
        max_length=150,
        label="Registrar Filing / Receipt Reference",
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g., ROS/SOC/KIT/2026/0412"}),
    )
    registrar_submitted_date = forms.DateField(
        label="Date Submitted to Registrar",
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    registrar_submission_document = forms.FileField(
        required=False,
        validators=[validate_safe_document_upload],
        label="Filing Bundle / Receipt Upload (optional)",
        widget=forms.ClearableFileInput(attrs={"class": "form-control"}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["registrar_submitted_date"].initial = timezone.localdate()


class AmendmentRegistrarDecisionForm(forms.Form):
    """Record Registrar of Societies approval (auto-enacting setting) or rejection."""

    decision = forms.ChoiceField(
        choices=[("APPROVE", "Approved by Registrar of Societies"), ("REJECT", "Declined by Registrar of Societies")],
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    registrar_approval_reference = forms.CharField(
        max_length=120,
        required=False,
        label="Registrar Approval Reference",
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g., ROS/APP/2026/881"}),
    )
    registrar_approval_date = forms.DateField(
        label="Registrar Decision Date",
        widget=forms.DateInput(attrs={"class": "form-control", "type": "date"}),
    )
    registrar_approval_document = forms.FileField(
        required=False,
        validators=[validate_safe_document_upload],
        label="Stamped Registrar Approval Letter (optional)",
        widget=forms.ClearableFileInput(attrs={"class": "form-control"}),
    )
    registrar_remarks = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 2}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["registrar_approval_date"].initial = timezone.localdate()


class DissolutionCancelForm(forms.Form):
    """Cancel an unexecuted dissolution plan with recorded reason."""

    reason = forms.CharField(
        widget=forms.TextInput(
            attrs={"class": "form-control form-control-sm", "placeholder": "Reason for cancelling dissolution plan"}
        ),
    )

